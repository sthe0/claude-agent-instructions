"""Pin the machine-wide worker-slot limiter (scripts/lib/test_slots.py) and its use by _xdist_auto.

Every test uses a private slot directory; none touches the machine's, and the only processes a
test signals are the holders it started itself.
"""
from __future__ import annotations

import collections
import errno
import json
import os
import queue
import signal
import subprocess
import sys
import textwrap
import threading
import time
import types
import warnings
from pathlib import Path

import pytest

import _xdist_auto
from lib import test_slots

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = SCRIPTS_DIR / "tests"
CAP_RUN = SCRIPTS_DIR / "cap-run.sh"

HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, sys.argv[1])
    from lib import test_slots
    limits = test_slots.Limits(8, 4, test_slots.Path(sys.argv[2]))
    holder = test_slots.acquire(int(sys.argv[3]), limits=limits, poll_s=0.05,
                                on_wait=lambda held: print("waiting", flush=True))
    print(f"acquired {holder.count} {holder.wait_s:.3f}", flush=True)
    time.sleep(float(sys.argv[4]))
""")


@pytest.fixture
def slot_dir(tmp_path, monkeypatch):
    path = tmp_path / "slots"
    monkeypatch.setenv(test_slots.DIR_ENV, str(path))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    return path


def limits(path, total=8, per_run=4):
    return test_slots.Limits(total, per_run, path)


def _readline(proc, seconds=30):
    """The next stdout line of ``proc``, failing the test instead of hanging when none comes."""
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
    try:
        return lines.get(timeout=seconds)
    except queue.Empty:
        pytest.fail(f"pid {proc.pid} printed no line within {seconds} s")


def _wait_for(predicate, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    return predicate()


class Holders:
    """Holder processes this test starts; only they are ever killed."""

    def __init__(self, directory):
        self.directory = directory
        self.procs = []

    def start(self, want, hold_s=60, *, owner=None):
        env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
        if owner is not None:
            env[test_slots.OWNER_ENV] = owner
        proc = subprocess.Popen(
            [sys.executable, "-c", HOLDER, str(SCRIPTS_DIR), str(self.directory), str(want), str(hold_s)],
            stdout=subprocess.PIPE, text=True, env=env)
        self.procs.append(proc)
        return proc

    def close(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            # The reader is closed at the end of the process, when its output is at its end
            # and no reader of the test is left on it; one dropped open is reported
            # where the test ends.
            proc.stdout.close()


@pytest.fixture
def holders(slot_dir):
    started = Holders(slot_dir)
    yield started
    started.close()


def _pids(directory):
    return {pid for _, pid in test_slots.held(directory)}


# ── who holds what ────────────────────────────────────────────────────────

def test_held_reads_granted_flocks_on_slot_files_only(tmp_path):
    directory = tmp_path / "slots"
    directory.mkdir()
    for name in ("slot-0", "slot-1", "queue"):
        (directory / name).write_text("", encoding="utf-8")
    key = {name: test_slots._file_key(os.stat(directory / name)) for name in ("slot-0", "slot-1", "queue")}

    def row(n, kind, pid, name, waiter=False):
        major, minor, ino = key[name]
        arrow = "-> " if waiter else ""
        return f"{n}: {arrow}{kind}  ADVISORY  WRITE {pid} {major:02x}:{minor:02x}:{ino} 0 EOF"

    locks = tmp_path / "locks"
    locks.write_text("\n".join([
        row(1, "FLOCK", 111, "slot-1"),
        row(1, "FLOCK", 222, "slot-1", waiter=True),
        row(2, "POSIX", 333, "slot-0"),
        row(3, "FLOCK", 444, "queue"),
        row(4, "FLOCK", 555, "slot-0"),
    ]) + "\n", encoding="utf-8")
    assert test_slots.held(directory, str(locks)) == [("slot-0", 555), ("slot-1", 111)]


def test_a_slot_seen_twice_in_one_torn_read_counts_once(tmp_path):
    directory = tmp_path / "slots"
    directory.mkdir()
    (directory / "slot-0").write_text("", encoding="utf-8")
    major, minor, ino = test_slots._file_key(os.stat(directory / "slot-0"))
    dev = f"{major:02x}:{minor:02x}:{ino}"
    locks = tmp_path / "locks"
    locks.write_text(f"1: FLOCK  ADVISORY  WRITE 111 {dev} 0 EOF\n"
                     f"9: FLOCK  ADVISORY  WRITE 222 {dev} 0 EOF\n", encoding="utf-8")
    assert test_slots.held(directory, str(locks)) == [("slot-0", 222)]


SLOT_A, SLOT_B = (8, 1, 10), (8, 1, 11)


def scripted_lock_table(monkeypatch, reads):
    """Make each read of /proc/locks return the next of `reads`, counting the reads made."""
    pending, made = iter(reads), []

    def read(path):
        made.append(path)
        return next(pending)
    monkeypatch.setattr(test_slots, "_lock_table", read)
    return made


def test_a_read_that_skipped_a_row_is_replaced_by_two_agreeing_reads(monkeypatch):
    full = [(111, SLOT_A), (222, SLOT_B)]
    made = scripted_lock_table(monkeypatch, [[(111, SLOT_A)], full, full])
    assert test_slots._slot_locks({SLOT_A: "slot-0", SLOT_B: "slot-1"}, "locks") == set(full)
    assert len(made) == 3


def test_reads_that_never_agree_report_every_lock_any_of_them_saw(monkeypatch):
    reads = [[(111, SLOT_A)], [(222, SLOT_B)]] * test_slots.STABLE_READS_MAX
    made = scripted_lock_table(monkeypatch, reads)
    assert test_slots._slot_locks({SLOT_A: "slot-0", SLOT_B: "slot-1"}, "locks") == {(111, SLOT_A), (222, SLOT_B)}
    assert len(made) == test_slots.STABLE_READS_MAX


def test_held_sees_this_process_holding_real_slots(slot_dir):
    with test_slots.acquire(2, limits=limits(slot_dir)) as holder:
        assert test_slots.held(slot_dir) == [("slot-0", os.getpid()), ("slot-1", os.getpid())]
        assert holder.slots == ("slot-0", "slot-1") and holder.source == test_slots.ACQUIRED
    assert test_slots.held(slot_dir) == []


def test_the_held_cli_reports_json(slot_dir):
    with test_slots.acquire(3, limits=limits(slot_dir)):
        proc = subprocess.run([sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "held", "--json",
                               "--dir", str(slot_dir)], capture_output=True, text=True)
    assert proc.returncode == 0 and '"held": 3' in proc.stdout
    status = json.loads(proc.stdout)
    assert {row["owner"] for row in status["holders"]} == {test_slots.owner_id()}
    assert status["waiting"] == []


def test_group_by_task_or_host_without_exposing_its_name(monkeypatch, tmp_path):
    owner = test_slots.owner_id
    a = {"CLAUDE_CODE_SESSION_ID": "first-harness", "AGENTCTL_HARNESS_SESSION_ID": "other-harness"}
    assert owner(a) == owner({"CLAUDE_CODE_SESSION_ID": "first-harness"})
    assert owner(dict(a, AGENTCTL_RUNTIME_HOST="opencode")) == owner({"AGENTCTL_HARNESS_SESSION_ID": "other-harness"})
    assert owner(dict(a, CORE_TEST_OWNER="one task")) == owner({"CORE_TEST_OWNER": "one task"})
    assert "one task" not in owner({"CORE_TEST_OWNER": "one task"})
    assert owner({"CODEX_THREAD_ID": "t1"}) != owner({"CODEX_THREAD_ID": "t2"})
    previous = owner({})
    monkeypatch.chdir(tmp_path)
    assert owner({}) != previous


def test_session_gets_a_turn_before_a_repeat_without_starving_head(holders, slot_dir):
    # One task may use all eight workers while alone.
    a = holders.start(4, owner="batch")
    assert _readline(a).startswith("acquired 4")
    b = holders.start(4, owner="batch")
    assert _readline(b).startswith("acquired 4")
    repeat = holders.start(4, owner="batch")
    assert _readline(repeat).strip() == "waiting"
    other = holders.start(4, owner="neighbour")
    assert _readline(other).strip() == "waiting"
    snapshot = test_slots._snapshot(slot_dir, limits(slot_dir))
    assert [r["pid"] for r in snapshot["waiting"]] == [repeat.pid, other.pid]
    assert snapshot["waiting"][0]["owner"] != snapshot["waiting"][1]["owner"]
    assert "neighbour" not in json.dumps(snapshot)
    b.kill()
    b.wait()
    assert _readline(other).startswith("acquired 4")
    assert _pids(slot_dir) == {a.pid, other.pid}
    third = holders.start(4, owner="newcomer")
    assert _readline(third).strip() == "waiting"
    other.kill()
    other.wait()
    assert _readline(repeat).startswith("acquired 4")
    assert _pids(slot_dir) == {a.pid, repeat.pid}


def test_dead_waiter_does_not_block_the_next_grant(holders, slot_dir):
    first = holders.start(4)
    assert _readline(first).startswith("acquired 4")
    second = holders.start(4)
    assert _readline(second).startswith("acquired 4")
    dead = holders.start(4)
    assert _readline(dead).strip() == "waiting"
    dead.kill()
    dead.wait()
    assert test_slots._snapshot(slot_dir, limits(slot_dir))["waiting"] == []
    assert list(slot_dir.glob("wait-v1-*"))  # outstanding, unlocked and untouched by inspection
    first.kill()
    first.wait()
    next_run = holders.start(4)
    assert _readline(next_run).startswith("acquired 4")
    assert not list(slot_dir.glob("wait-v1-*"))


def test_short_priority_is_bounded_and_respects_the_exclusive_barrier():
    def entry(start, owner, kind="normal", total=8):
        return test_slots._Request(start, str(start), 1, owner, 1 if kind == "short" else 4, total, kind)

    head, other, short = entry(1, "busy"), entry(2, "free"), entry(3, "new", "short")
    busy = collections.Counter(busy=4)
    assert test_slots._next([head, other, short], busy, {}) == short
    assert test_slots._next([head, other], busy, {"protected": head.nonce}) == head
    assert test_slots._next([head, short], busy, {"protected": head.nonce}) == short
    state = {"protected": head.nonce, "short_for": head.nonce}
    assert test_slots._next([head, other, short], busy, state) == head
    assert test_slots._next([head, entry(2, "x", "exclusive"), short], busy, {}) == head
    assert test_slots._next([head, entry(2, "x", "short", 16)], busy, {}) == head
    assert test_slots._next([head, other], collections.Counter(), {"last": "busy"}) == other
    assert test_slots._next([head, other], collections.Counter(), {}) == head


def test_short_reserve_exists_on_contention_and_returns_to_the_pool(slot_dir, monkeypatch):
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 16)
    monkeypatch.setenv(test_slots.OWNER_ENV, "batch")
    budget = test_slots.limits_from_rows({}, os.environ)
    with test_slots.acquire(5, limits=budget, adaptive=True):
        with test_slots._waiting(slot_dir, test_slots.owner_id(), 5, 10, "auto") as repeat:
            monkeypatch.setenv(test_slots.OWNER_ENV, "second")
            with test_slots.acquire(5, limits=budget, adaptive=True) as second:
                assert second.count == 4 and test_slots._available(slot_dir, 10) == 1
                # The repeat has yielded one turn. Exactly one timed check
                # can still take the reserved slot before that repeat.
                with test_slots._waiting(slot_dir, "b" * 16, 1, 10, "short") as short:
                    state = json.loads((slot_dir / "queue").read_bytes())
                    assert state["protected"] == repeat.nonce
                    assert test_slots._next([repeat, short], test_slots._occupied(slot_dir), state) == short
                with (slot_dir / test_slots.SHORT_LEASE).open("w") as lease:
                    with test_slots.acquire(1, limits=budget, _short_lease=lease.fileno()):
                        assert test_slots._available(slot_dir, 10) == 0
        with test_slots.acquire(5, limits=budget, adaptive=True) as unconstrained:
            assert unconstrained.count == 5 and test_slots._available(slot_dir, 10) == 0


def test_sustained_steal_changes_future_auto_grants_only(slot_dir, monkeypatch):
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 16)
    ticks = iter([(1000, 100), (2000, 300), (3000, 520), (4000, 550), None])
    monkeypatch.setattr(test_slots, "_cpu_ticks", lambda: next(ticks))
    clock = [0]
    monkeypatch.setattr(test_slots, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    budget = test_slots.limits_from_rows({}, os.environ)
    assert (budget.total, budget.per_run) == (10, 5)
    with test_slots.acquire(5, limits=budget, adaptive=True) as running:
        clock[0] = 15
        with test_slots.acquire(5, limits=budget, adaptive=True) as second:
            assert second.count == 5  # one high sample is insufficient
        clock[0] = 30
        with test_slots.acquire(3, limits=budget, adaptive=True) as third:
            assert running.count == 5 and third.count == 3
            info = test_slots._snapshot(slot_dir, budget)
            assert (info["effective_total"], info["effective_per_run"], info["steal_pct"]) == (8, 4, 20.0)
    with test_slots.acquire(5, limits=budget, adaptive=True) as smaller:
        assert smaller.count == 4
    with test_slots.acquire(5, limits=budget) as fixed:
        assert fixed.count == 5
    clock[0] = 45
    with test_slots.acquire(5, limits=budget, adaptive=True) as recovered:
        assert recovered.count == 5
    clock[0] = 60
    with test_slots.acquire(5, limits=budget, adaptive=True) as unreadable:
        assert unreadable.count == 5
    assert test_slots._snapshot(slot_dir, budget)["steal_pct"] == 0.0


def test_stale_samples_and_pinned_limits_do_not_reduce_grants(slot_dir, monkeypatch):
    data = [[0, 100, 0], [15, 200, 19], [30, 300, 41]]
    assert test_slots._steal(data, 30) == 0.19
    for now in (29, 151):
        assert test_slots._steal(data, now) == 0.0
    assert test_slots._steal(data[:2] + [[30, 15, 10]], 30) == 0.0
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 16)
    budget = test_slots.limits_from_rows({test_slots.TOTAL_KEY: "9", test_slots.PER_RUN_KEY: "5"}, os.environ)
    assert test_slots._budget(budget, .45) == (9, 5)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 1)
    assert test_slots._budget(test_slots.limits_from_rows({}, os.environ), .9) == (1, 1)
    assert test_slots._snapshot(slot_dir, budget)["waiting"] == [] and not slot_dir.exists()
    slot_dir.mkdir()
    for invalid in ("{", "[]", '{"samples":[[0,0,"bad"]]}', '{"samples":[[NaN,0,1]]}'):
        (slot_dir / "queue").write_text(invalid)
        with test_slots.acquire(5, limits=budget, adaptive=True) as acquired:
            assert acquired.count == 5


# ── acquisition ───────────────────────────────────────────────────────────

def test_a_run_takes_at_most_its_per_run_share(slot_dir):
    with test_slots.acquire(12, limits=limits(slot_dir)) as holder:
        assert holder.count == 4 and len(test_slots.held(slot_dir)) == 4


@pytest.mark.parametrize("cap,want,busy,adaptive,grant,seconds", [
    (4, 12, 4, True, 4, 0), (4, 12, 5, True, 3, 300),
    (4, 4, 6, True, 2, 600), (4, 12, 7, True, None, 660),
    (4, 4, 5, False, None, 660), (4, 4, 6, False, None, 660),
    (4, 3, 6, True, None, 660), (6, 6, 4, True, 4, 600),
    (6, 6, 5, True, None, 660),
])
def test_only_large_automatic_requests_can_start_up_to_two_short_after_waiting(
        slot_dir, monkeypatch, cap, want, busy, adaptive, grant, seconds):
    elapsed = 0.0

    def clock():
        return elapsed

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(test_slots, "time", types.SimpleNamespace(monotonic=clock, sleep=advance))
    budget = test_slots.Limits(8, cap, slot_dir, max_wait_s=660)
    with test_slots.acquire(busy, limits=limits(slot_dir, per_run=8)):
        def reserve():
            return test_slots.acquire(want, limits=budget, adaptive=adaptive, poll_s=60, clock=clock)

        if grant is None:
            with pytest.raises(test_slots.SlotWaitExpired):
                reserve()
            assert elapsed == seconds
        else:
            with reserve() as holder:
                assert holder.wait_s == seconds
                assert holder.count == len(holder.fds) == grant
                assert test_slots._available(slot_dir, 8) == 0
        assert test_slots._available(slot_dir, 8) == 8 - busy


def test_serial_tail_returns_all_but_one_slot_to_the_queue(slot_dir):
    budget = test_slots.Limits(4, 4, slot_dir, max_wait_s=2)
    with test_slots.acquire(4, limits=budget) as holder:
        first = holder.fds[0]
        holder.release_spares()
        holder.release_spares()
        assert holder.fds == (first,) and holder.slots == ("slot-0",) and holder.count == 1
        with test_slots.acquire(3, limits=budget) as other:
            assert other.slots == ("slot-1", "slot-2", "slot-3")
            assert test_slots._available(slot_dir, 4) == 0
        assert test_slots.held(slot_dir) == [("slot-0", os.getpid())]
    assert test_slots.held(slot_dir) == []


def test_serial_tail_cannot_change_an_inherited_reservation(slot_dir, monkeypatch):
    monkeypatch.setenv(test_slots.HELD_ENV, "4")
    with test_slots.acquire(4, limits=limits(slot_dir)) as holder:
        holder.release_spares()
        assert holder.count == 4 and holder.source == test_slots.INHERITED and not holder.fds


def test_the_wait_message_names_the_share_the_run_waits_for(tmp_path):
    text = test_slots.describe_wait(12, limits(tmp_path), [("slot-0", 7), ("slot-1", 7), ("slot-2", 9)])
    assert text.startswith("test slots: waiting for 4 of 8 ") and text.endswith("(3 held by pid 7, 9)")


def test_two_runs_share_eight_slots_and_a_third_waits_until_a_holder_dies(holders, slot_dir):
    first = holders.start(4)
    assert _wait_for(lambda: len(test_slots.held(slot_dir)) == 4, 15)
    second = holders.start(4)
    assert _wait_for(lambda: len(test_slots.held(slot_dir)) == 8, 15)
    third = holders.start(4)
    assert _readline(third).strip() == "waiting"
    time.sleep(1.0)
    assert len(test_slots.held(slot_dir)) == 8 and third.pid not in _pids(slot_dir)
    os.kill(first.pid, signal.SIGKILL)
    first.wait()
    line = _readline(third).split()
    assert line[:2] == ["acquired", "4"] and float(line[2]) >= 1.0
    assert _wait_for(lambda: _pids(slot_dir) == {second.pid, third.pid}, 5)
    assert len(test_slots.held(slot_dir)) == 8


def test_only_a_bounded_check_can_fill_the_last_idle_slot(holders, slot_dir):
    a = holders.start(4)
    assert _readline(a).startswith("acquired 4")
    b = holders.start(3)
    assert _readline(b).startswith("acquired 3")
    large = holders.start(4)
    assert _readline(large).strip() == "waiting"
    ordinary = holders.start(1)
    assert _readline(ordinary).strip() == "waiting"
    # Give the real CLI the same private eight-slot pool as the holders.
    code = textwrap.dedent("""
        import sys
        sys.path.insert(0, sys.argv[1])
        from lib import test_slots as ts
        directory = ts.Path(sys.argv[2])
        ts.configured = lambda *a: ts.Limits(8, 4, directory, 10)
        sys.exit(ts.main(sys.argv[3:]))
    """)
    child = "import os; print(os.environ['CORE_TEST_SLOTS_HELD'], flush=True); input(); raise SystemExit(7)"
    short = subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS_DIR), str(slot_dir),
                              "run", "--slots", "1", "--short-timeout-s", "30", "--", sys.executable, "-c", child],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    holders.procs.append(short)
    try:
        assert _readline(short).strip() == "1"
        assert _wait_for(lambda: len(test_slots.held(slot_dir)) == 8, 5)
        assert ordinary.pid not in _pids(slot_dir) and large.pid not in _pids(slot_dir)
        a.kill()
        a.wait()
        assert _readline(large).startswith("acquired 4")
        assert len(test_slots.held(slot_dir)) == 8 and ordinary.pid not in _pids(slot_dir)
        short.stdin.write("\n")
        short.stdin.flush()
        assert short.wait(timeout=10) == 7
        assert _readline(ordinary).startswith("acquired 1")
    finally:
        short.stdin.close()


def test_borrowing_requires_an_active_matching_offer_one_free_slot_and_one_lease(slot_dir):
    with test_slots.acquire(7, limits=limits(slot_dir, per_run=8)) as busy:
        first, second = [test_slots._open_lock_file(slot_dir / test_slots.SHORT_LEASE) for _ in range(2)]
        try:
            assert test_slots._borrow_last(slot_dir, 8, first) is None
            with test_slots._offer_last(slot_dir, 8):
                assert test_slots._borrow_last(slot_dir, 9, first) is None
                name, fd = test_slots._borrow_last(slot_dir, 8, first)
                try:
                    assert name not in busy.slots and test_slots._available(slot_dir, 8) == 0
                finally:
                    os.close(fd)
                assert test_slots._borrow_last(slot_dir, 8, second) is None  # the first job retains its lease
            assert test_slots._borrow_last(slot_dir, 8, first) is None  # stale window
            busy.release_spares()
            with test_slots._offer_last(slot_dir, 8):
                assert test_slots._borrow_last(slot_dir, 8, first) is None  # capacity changed
        finally:
            os.close(first)
            os.close(second)


def test_exclusive_wait_never_lends_a_slot(slot_dir):
    with test_slots.acquire(7, limits=limits(slot_dir, per_run=8)):
        lease = test_slots._open_lock_file(slot_dir / test_slots.SHORT_LEASE)
        try:
            def waiting(_):
                assert test_slots._borrow_last(slot_dir, 8, lease) is None
                raise InterruptedError()
            with pytest.raises(InterruptedError):
                test_slots.acquire(8, limits=limits(slot_dir), exclusive=True, on_wait=waiting)
        finally:
            os.close(lease)


def test_short_run_respects_explicit_queue_and_wait_limit(slot_dir, tmp_path):
    directory = tmp_path / "legacy"
    directory.mkdir()
    owner = test_slots._open_lock_file(directory / test_slots.QUEUE_FILE)
    try:
        assert test_slots._try_lock(owner)
        proc = subprocess.run([sys.executable, str(SCRIPTS_DIR / "lib/test_slots.py"),
                               "run", "--slots", "1", "--short-timeout-s", "10",
                               "--dir", str(directory), "--max-wait", "0", "--", "false"],
                              capture_output=True, text=True, timeout=10)
        assert proc.returncode == 2 and "slot" in proc.stderr, proc.stderr
        assert not slot_dir.exists() and test_slots._available(directory, 1) == 1
    finally:
        os.close(owner)


def test_short_deadline_is_enforced_even_on_an_empty_queue(slot_dir):
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib/test_slots.py"), "run", "--slots", "1",
         "--short-timeout-s", "2", "--", "/bin/sh", "-c", "trap '' TERM; exec /bin/sleep 45"],
        capture_output=True, text=True, timeout=15)
    assert proc.returncode in (-signal.SIGKILL, 137), proc.stderr
    assert test_slots._available(slot_dir, 1) == 1


def test_a_killed_holder_frees_its_slots_without_any_cleanup(holders, slot_dir):
    proc = holders.start(4)
    assert _wait_for(lambda: len(test_slots.held(slot_dir)) == 4, 15)
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait()
    assert test_slots.held(slot_dir) == []
    with test_slots.acquire(4, limits=limits(slot_dir), poll_s=0.01) as holder:
        assert holder.wait_s < 1.0


def test_smaller_budget_counts_busy_slots_above_its_own_range(slot_dir):
    with test_slots.acquire(4, limits=limits(slot_dir)) as low:
        with test_slots.acquire(4, limits=limits(slot_dir)):
            low.release()
            assert test_slots._available(slot_dir, total=4) == 0
            assert test_slots._available(slot_dir, total=6) == 2
    with test_slots.acquire(2, limits=limits(slot_dir, 4, 2)) as holder:
        assert holder.count == 2


def test_launcher_limits_old_checkouts_without_their_own_conftest(slot_dir, tmp_path, monkeypatch):
    pytest.importorskip("xdist")
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER_COUNT", raising=False)
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    project = tmp_path / "old"
    project.mkdir()
    (project / "test_old.py").write_text(
        "import os\ndef test_count():\n"
        "    assert os.environ['PYTEST_XDIST_WORKER_COUNT'] == os.environ['CORE_TEST_SLOTS_HELD']\n")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib/test_slots.py"), "pytest", "--", "-q", "-n", "8", "--maxprocesses", "2",
         "-p", "no:cacheprovider", "test_old.py"], cwd=project, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0 and "1 passed" in proc.stdout, proc.stdout + proc.stderr
    assert not test_slots.held(slot_dir)


def test_a_run_under_the_held_marker_takes_nothing(slot_dir, monkeypatch):
    monkeypatch.setenv(test_slots.HELD_ENV, "3")
    holder = test_slots.acquire(4, limits=limits(slot_dir))
    assert (holder.count, holder.source, holder.wait_s) == (3, test_slots.INHERITED, 0.0)
    assert not slot_dir.exists() or test_slots.held(slot_dir) == []


def test_controller_reserves_before_import_and_old_controller_inherits(slot_dir, tmp_path, monkeypatch):
    """An old checkout can still read its own fixed settings but cannot reserve a second time."""
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    project = tmp_path / "old"
    project.mkdir()
    (project / "config.md").write_text("| `test-slots-total` | `12` |\n| `test-slots-per-run` | `12` |\n")
    (project / "controller.py").write_text(textwrap.dedent("""
        import os, sys
        from pathlib import Path
        assert sys.argv[1:] == ["-n", "1", "two words"]
        grant = int(os.environ["CORE_TEST_SLOTS_HELD"])
        assert grant == int(os.environ["PYTEST_XDIST_AUTO_NUM_WORKERS"])
        sys.path.insert(0, os.environ["TEST_SCRIPTS"])
        from lib import test_slots as slots
        limits = slots.configured(Path("config.md"))
        with slots.acquire(12, limits=limits) as old:
            assert old.source == slots.INHERITED and old.count == grant
            assert slots._available(limits.directory, grant) == 0
            assert slots._available(limits.directory, grant + 1) == 1
        print(grant)
        sys.exit(7)
    """))
    env = dict(os.environ, TEST_SCRIPTS=str(SCRIPTS_DIR))
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib/test_slots.py"), "run", "--slots", "999", "--",
         sys.executable, "controller.py", "-n", "1", "two words"],
        cwd=project, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 7, proc.stdout + proc.stderr
    assert int(proc.stdout) == test_slots.configured().per_run
    assert test_slots._available(slot_dir, 1) == 1


@pytest.mark.parametrize("args", [
    ["run", "--"], ["run", "--slots", "0", "--", "false"],
    ["run", "--all", "--short-timeout-s", "10", "--", "true"],
    ["run", "--slots", "2", "--short-timeout-s", "10", "--", "true"],
    ["run", "--short-timeout-s", "10", "--", "true"],
    ["pytest", "--short-timeout-s", "1", "--", "-q"],
    ["pytest", "--short-timeout-s", "31", "--", "-q"],
])
def test_controller_rejects_bad_requests_before_acquiring(slot_dir, args):
    with pytest.raises(SystemExit):
        test_slots.main(args)
    assert not slot_dir.exists()


def test_short_pytest_caps_workers_and_refuses_to_launch_without_a_timeout(slot_dir, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    monkeypatch.setattr(test_slots.importlib.util, "find_spec", lambda name: object())
    args = ["pytest", "--short-timeout-s", "15", "--", "-n", "8", "one.py"]
    monkeypatch.setattr(test_slots.shutil, "which", lambda *a, **kw: None)
    with pytest.raises(SystemExit, match="system timeout"):
        test_slots.main(args)
    assert not slot_dir.exists()

    def check(program, argv, env):
        assert program == "/bin/timeout"
        assert argv[1:4] == ["--kill-after=1", "--", "14"]
        assert argv[-2:] == ["--maxprocesses", "1"]
        assert env[test_slots.HELD_ENV] == env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "1"
        assert test_slots._available(slot_dir, 4) == 3
        raise FileNotFoundError(program)

    monkeypatch.setattr(test_slots.shutil, "which", lambda *a, **kw: "/bin/timeout")
    monkeypatch.setattr(os, "execvpe", check)
    with pytest.raises(FileNotFoundError):
        test_slots.main(args)
    assert test_slots._available(slot_dir, 4) == 4


def test_controller_nested_in_worker_gets_one_and_releases_on_exec_failure(
    slot_dir, monkeypatch,
):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw2")

    def fail(program, argv, env):
        assert program == "older" and argv == ["older", "--slots", "20"]
        assert env[test_slots.HELD_ENV] == "1"
        assert test_slots._available(slot_dir, 1) == 0
        raise FileNotFoundError(program)

    monkeypatch.setattr(os, "execvpe", fail)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    with pytest.raises(FileNotFoundError):
        test_slots.main(["run", "--", "older", "--slots", "20"])
    assert test_slots._available(slot_dir, 1) == 1


def test_a_child_of_a_holder_inherits_without_the_marker(slot_dir):
    with test_slots.acquire(2, limits=limits(slot_dir)):
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); from lib import test_slots; "
             "print(test_slots.inherited(sys.argv[2], env={}))", str(SCRIPTS_DIR), str(slot_dir)],
            capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV})
    assert proc.stdout.strip() == "2", proc.stderr
    assert test_slots.inherited(slot_dir, env={}) is None, "the holder itself is not its own ancestor"


def test_without_proc_locks_only_the_marker_says_a_run_holds_slots(slot_dir):
    with test_slots.acquire(2, limits=limits(slot_dir)):
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); from lib import test_slots; "
             "print(test_slots.inherited(sys.argv[2], env={}, locks_path=sys.argv[3]), "
             "test_slots.inherited(sys.argv[2], env={test_slots.HELD_ENV: '2'}, locks_path=sys.argv[3]))",
             str(SCRIPTS_DIR), str(slot_dir), str(slot_dir / "no-proc-locks")],
            capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV})
    assert proc.stdout.split() == ["None", "2"], proc.stderr


def test_a_wait_past_the_limit_raises_naming_the_holders_and_reports_while_it_waits(slot_dir, monkeypatch):
    reports, times = [], []
    whole = limits(slot_dir)
    with test_slots.acquire(4, limits=whole), test_slots.acquire(4, limits=whole):
        monkeypatch.setattr(test_slots, "report_slot_wait", times.append)
        bounded = test_slots.Limits(8, 4, slot_dir, max_wait_s=1)
        started = time.monotonic()
        with pytest.raises(test_slots.SlotWaitExpired) as caught:
            test_slots.acquire(4, limits=bounded, poll_s=0.05, on_wait=reports.append, report_s=0.3)
    assert 1.0 <= time.monotonic() - started < 10
    assert times == [caught.value.waited_s]
    assert {pid for _, pid in caught.value.holders} == {os.getpid()}
    assert f"held by pid {os.getpid()}" in str(caught.value)
    assert len(reports) >= 2 and all(len(r) == 8 for r in reports), "the report repeats while the run waits"
    assert test_slots.held(slot_dir) == [], "an expired wait keeps no slot"


def test_the_wait_limit_and_report_interval_defaults():
    assert test_slots.DEFAULT_MAX_WAIT_S == test_slots.configured().max_wait_s == 14400
    assert test_slots.WAIT_REPORT_S == 60


GATE = textwrap.dedent("""
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from lib import suite_gate, test_slots
    holder = test_slots.acquire(4, limits=test_slots.Limits(8, 4, test_slots.Path(sys.argv[2])))
    child = ("import os, sys, time\\n"
             "open(sys.argv[2], 'w').write(str(os.getpid()))\\n"
             "deadline = time.time() + 60\\n"
             "while not os.path.exists(sys.argv[1]) and time.time() < deadline:\\n"
             "    time.sleep(0.05)\\n")
    suite_gate.run_group([sys.executable, "-c", child, sys.argv[3], sys.argv[4]], cwd=None,
                         env=dict(os.environ), timeout_s=120, pass_fds=holder.fds)
""")


def test_slots_stay_held_by_a_running_pytest_after_its_gate_is_killed(slot_dir, tmp_path, monkeypatch):
    release, pid_file = tmp_path / "release", tmp_path / "child.pid"
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    gate = subprocess.Popen([sys.executable, "-c", GATE, str(SCRIPTS_DIR), str(slot_dir), str(release), str(pid_file)],
                            env=env)
    child_pid = None
    try:
        assert _wait_for(lambda: pid_file.is_file() and pid_file.read_text() and len(test_slots.held(slot_dir)) == 4, 30)
        child_pid = int(pid_file.read_text())
        os.kill(gate.pid, signal.SIGKILL)
        gate.wait()
        time.sleep(0.5)
        assert len(test_slots.held(slot_dir)) == 4, "the fake pytest still holds the slots"
        assert _pids(slot_dir) == {child_pid}, "the report names the live holder, not the dead gate"
        monkeypatch.setattr(test_slots, "_ancestors", lambda pid: {child_pid})
        assert test_slots.inherited(slot_dir, env={}) == 4, "a nested run finds its holding ancestor"
        release.write_text("", encoding="utf-8")
        assert _wait_for(lambda: test_slots.held(slot_dir) == [], 30), "the slots are freed when the child exits"
    finally:
        if gate.poll() is None:
            gate.kill()
            gate.wait()
        if child_pid is not None and not release.exists():
            os.kill(child_pid, signal.SIGKILL)


def test_the_slot_dir_must_be_a_directory_of_this_user(tmp_path, monkeypatch):
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(OSError):
        test_slots.acquire(1, limits=limits(link))


@pytest.mark.parametrize("cpus, total, per_run", [(1, 1, 1), (2, 1, 1), (4, 2, 1), (6, 4, 2),
                                                 (8, 5, 2), (12, 8, 4), (24, 16, 8)])
def test_auto_slots_follow_available_cpus(monkeypatch, tmp_path, cpus, total, per_run):
    monkeypatch.delenv(test_slots.DIR_ENV, raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: cpus)
    configured = test_slots.configured()
    assert (configured.total, configured.per_run) == (total, per_run)
    assert configured == test_slots.configured(tmp_path / "missing.md")
    assert configured.directory == Path(f"/tmp/core-test-slots-{os.getuid()}")


def test_affinity_and_quota_are_checked_again_for_each_run(monkeypatch):
    monkeypatch.setattr(os, "process_cpu_count", lambda: 24, raising=False)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(12)), raising=False)
    monkeypatch.setattr(test_slots, "_cgroup_cpus", lambda: None)
    assert test_slots.configured().per_run == 4
    monkeypatch.setattr(test_slots, "_cgroup_cpus", lambda: 6)
    assert test_slots.configured().per_run == 2
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0}, raising=False)
    assert test_slots.configured().total == 1


def test_cgroup_v2_reads_the_tightest_ancestor_and_floors_fractional_cpus(tmp_path):
    mount = tmp_path / "unified"
    group = mount / "parent" / "leaf"
    group.mkdir(parents=True)
    (tmp_path / "cgroup").write_text("0::/parent/leaf\n")
    (tmp_path / "mountinfo").write_text(f"1 0 0:1 / {mount} ro - cgroup2 cgroup rw\n")
    (mount / "cpu.max").write_text("500000 100000")
    (group.parent / "cpu.max").write_text("275000 100000")
    (group / "cpu.max").write_text("max 100000")
    assert test_slots._cgroup_cpus(tmp_path) == 2
    (group / "cpu.max").write_text("50000 100000")
    assert test_slots._cgroup_cpus(tmp_path) == 1
    (group / "cpu.max").write_text("malformed")
    (group.parent / "cpu.max").write_text("0 0")
    assert test_slots._cgroup_cpus(tmp_path) == 5


def test_cgroup_v1_respects_the_mounted_subtree_and_unlimited_quota(tmp_path):
    mount = tmp_path / "cpu,cpuacct"
    leaf = mount / "leaf"
    leaf.mkdir(parents=True)
    (tmp_path / "cgroup").write_text("8:cpu,cpuacct:/host/leaf\n0::/user.slice\n")
    (tmp_path / "mountinfo").write_text(f"1 0 0:1 /host {mount} ro - cgroup cgroup rw,cpu,cpuacct\n")
    (leaf / "cpu.cfs_quota_us").write_text("-1")
    (leaf / "cpu.cfs_period_us").write_text("100000")
    assert test_slots._cgroup_cpus(tmp_path) is None
    (mount / "cpu.cfs_quota_us").write_text("600000")
    (mount / "cpu.cfs_period_us").write_text("100000")
    assert test_slots._cgroup_cpus(tmp_path) == 6
    (tmp_path / "cgroup").write_text("8:cpu,cpuacct:/\n")
    assert test_slots._cgroup_cpus(tmp_path) == 6


def test_unknown_cpu_count_and_missing_proc_still_allow_one_worker(tmp_path, monkeypatch):
    assert test_slots._cgroup_cpus(tmp_path) is None
    monkeypatch.setattr(test_slots, "_cgroup_cpus", lambda: None)
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    monkeypatch.delattr(os, "process_cpu_count", raising=False)
    monkeypatch.delattr(os, "sched_getaffinity", raising=False)
    assert test_slots.available_cpus() == 1


def test_explicit_limits_are_bounded_by_available_cpus_and_total(tmp_path, monkeypatch):
    config = tmp_path / "config.md"
    config.write_text("| `test-slots-total` | `5` |\n| `test-slots-per-run` | `7` |\n")
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 12)
    limits = test_slots.configured(config)
    assert (limits.total, limits.per_run) == (5, 5)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 2)
    limits = test_slots.configured(config)
    assert (limits.total, limits.per_run) == (2, 2)


def test_the_dir_override_and_bad_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 12)
    config = tmp_path / "config.md"
    config.write_text("| `test-slots-total` | `x` |\n| `test-slots-per-run` | `2` |\n"
                      "| `test-slots-dir` | `/tmp/s-<uid>` |\n", encoding="utf-8")
    assert test_slots.configured(config, env={}) == test_slots.Limits(8, 2, Path(f"/tmp/s-{os.getuid()}"))
    assert test_slots.configured(config, env={test_slots.DIR_ENV: str(tmp_path)}).directory == tmp_path


# ── _xdist_auto takes slots ───────────────────────────────────────────────

class ExplicitConfig:
    """A pytest Config of an explicit `-n N` run of one file, enough for _xdist_auto.pytest_configure."""

    def __init__(self, n):
        self.args = ["test_x.py"]
        self.invocation_params = types.SimpleNamespace(args=("-n", str(n)))
        self.option = types.SimpleNamespace(numprocesses=n, dist="load", tx=["popen"] * n, maxprocesses=None)
        self.pluginmanager = types.SimpleNamespace(hasplugin=lambda name: name == "xdist")
        self.cleanups = []

    def getoption(self, name, default=None):
        return getattr(self.option, name, default)

    def add_cleanup(self, fn):
        self.cleanups.append(fn)


@pytest.mark.parametrize("argv,expected", [
    (("-n", "5"), 5), (("--numprocesses=5",), 5), (("-nauto",), 4),
    (("-n", "auto", "--maxprocesses=5"), 4), (("--numprocesses", "logical"), 4),
])
def test_xdist_expansion_preserves_the_difference_between_auto_and_fixed(slot_dir, monkeypatch, argv, expected):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 16)
    monkeypatch.setattr(test_slots, "_pressure", lambda *a: 0.20)
    config = ExplicitConfig(5)
    config.invocation_params.args = argv
    try:
        _xdist_auto.pytest_configure(config)
        assert config.option.numprocesses == expected
        assert len(test_slots.held(slot_dir)) == expected
    finally:
        for cleanup in config.cleanups:
            cleanup()


def test_an_explicit_n_above_the_share_runs_with_the_per_run_share(slot_dir, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    share = test_slots.configured().per_run
    config = ExplicitConfig(share + 4)
    _xdist_auto.pytest_configure(config)
    assert config.option.numprocesses == share and config.option.tx == ["popen"] * share
    assert len(test_slots.held(slot_dir)) == share and os.environ[test_slots.HELD_ENV] == str(share)
    for cleanup in config.cleanups:
        cleanup()
    assert test_slots.held(slot_dir) == [] and test_slots.HELD_ENV not in os.environ


def test_a_parallel_run_that_waits_past_the_limit_stops_with_a_usage_error(slot_dir, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)

    def expired(*args, **kwargs):
        raise test_slots.SlotWaitExpired(14400, [("slot-0", 4242)])

    monkeypatch.setattr(test_slots, "acquire", expired)
    with pytest.raises(pytest.UsageError, match="held by pid 4242"):
        _xdist_auto.pytest_configure(ExplicitConfig(12))


@pytest.mark.parametrize("workers, maximum, expected", [(6, None, 2), (12, 2, 2), (3, None, 1)])
def test_nested_explicit_run_respects_its_own_cpus_and_maxprocesses(slot_dir, monkeypatch, workers, maximum, expected):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: workers)
    monkeypatch.setenv(test_slots.HELD_ENV, "8")
    config = ExplicitConfig(24)
    config.option.maxprocesses = maximum
    config.pluginmanager.hasplugin = lambda name: name == "xdist.plugin"
    _xdist_auto.pytest_configure(config)
    assert config.option.numprocesses == expected and config.option.tx == ["popen"] * expected
    assert not slot_dir.exists() and not config.cleanups


def test_nested_pytest_cannot_multiply_a_worker_reservation(slot_dir, monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw2")
    monkeypatch.setenv(test_slots.HELD_ENV, "4")
    worker = ExplicitConfig(0)
    worker.workerinput = {}
    _xdist_auto.pytest_configure(worker)
    assert os.environ[test_slots.HELD_ENV] == "1"
    nested = ExplicitConfig(9)
    _xdist_auto.pytest_configure(nested)
    assert nested.option.numprocesses == 1 and nested.option.tx == ["popen"]
    with test_slots.pool_workers(6) as count:
        assert count == 1
    assert not slot_dir.exists()


def test_cpu_pool_uses_the_same_queue_and_releases_on_error(slot_dir, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 6)
    with pytest.raises(RuntimeError):
        with test_slots.pool_workers(6) as count:
            assert count == len(test_slots.held(slot_dir)) == 2
            raise RuntimeError()
    assert not test_slots.held(slot_dir)


def test_a_serial_run_takes_no_slot(slot_dir, monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    config = ExplicitConfig(0)
    _xdist_auto.pytest_configure(config)
    assert config.cleanups == [] and not slot_dir.exists()


def test_a_nested_parallel_pytest_inside_a_holding_run_does_not_acquire(slot_dir, tmp_path):
    # This process holds every slot, so a nested run that tried to acquire would wait until the
    # cap's timeout; one that sees its holding ancestor runs at once with its 2 workers.
    project = tmp_path / "proj"
    project.mkdir()
    (project / "conftest.py").write_text(
        "from _xdist_auto import pytest_configure  # noqa: F401\n", encoding="utf-8")
    (project / "test_a.py").write_text("def test_a():\n    pass\n\ndef test_b():\n    pass\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k != test_slots.HELD_ENV and not k.startswith("PYTEST_") and k != "PYTHONPATH"}
    env.update(PYTHONPATH=str(TESTS_DIR), CORE_TEST_SLOTS_DIR=str(slot_dir))
    whole = limits(slot_dir)
    with test_slots.acquire(4, limits=whole), test_slots.acquire(4, limits=whole):
        assert len(test_slots.held(slot_dir)) == 8
        proc = subprocess.run(
            ["bash", str(CAP_RUN), "--timeout", "60", "--",
             sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider", str(project)],
            capture_output=True, text=True, env=env, cwd=project, timeout=90)
    assert proc.returncode == 0 and "2 passed" in proc.stdout, proc.stdout + proc.stderr
    assert "waiting" not in proc.stderr


# ── the exclusive run wrapper ─────────────────────────────────────────────

SQUATTER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, sys.argv[1])
    from lib import test_slots
    limits = test_slots.Limits(int(sys.argv[3]), int(sys.argv[4]), test_slots.Path(sys.argv[2]))
    holder = test_slots.acquire(int(sys.argv[5]), limits=limits, poll_s=0.05,
                                on_wait=lambda held: print("waiting", flush=True))
    print(f"acquired {holder.count}", flush=True)
    time.sleep(float(sys.argv[6]))
""")


def _start_squatter(holders, slot_dir, want, hold_s=60):
    """A process that takes ``want`` slots of the directory and sleeps; the fixture reaps it."""
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    proc = subprocess.Popen(
        [sys.executable, "-c", SQUATTER, str(SCRIPTS_DIR), str(slot_dir),
         str(want), str(want), str(want), str(hold_s)],
        stdout=subprocess.PIPE, text=True, env=env)
    holders.procs.append(proc)
    return proc


def test_an_exclusive_acquire_takes_the_whole_directory_past_the_per_run_share(slot_dir):
    whole = limits(slot_dir, total=8, per_run=4)
    with test_slots.acquire(8, limits=whole, exclusive=True) as holder:
        assert holder.count == 8 and len(test_slots.held(slot_dir)) == 8
    assert test_slots.held(slot_dir) == []
    with test_slots.acquire(8, limits=whole) as holder:
        assert holder.count == 4 and len(test_slots.held(slot_dir)) == 4


def test_run_all_holds_every_slot_while_the_child_runs_and_returns_its_exit_code(slot_dir):
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    total = test_slots.configured(env=env).total
    child = (f"import os, sys\n"
              f"assert os.environ[{test_slots.HELD_ENV!r}] == {str(total)!r}, os.environ[{test_slots.HELD_ENV!r}]\n"
              f"sys.exit(7)\n")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "run", "--all",
         "--dir", str(slot_dir), "--max-wait", "30", "--", sys.executable, "-c", child],
        capture_output=True, text=True, env=env, timeout=90)
    assert proc.returncode == 7, proc.stdout + proc.stderr
    assert test_slots.held(slot_dir) == [], proc.stderr


def test_run_all_waits_behind_a_squatter_and_runs_once_it_releases(holders, slot_dir, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    total = test_slots.configured(env=env).total
    squatter = _start_squatter(holders, slot_dir, total)
    assert _readline(squatter).strip() == f"acquired {total}"
    marker = tmp_path / "ran"
    run = subprocess.Popen(
        [sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "run", "--all",
         "--dir", str(slot_dir), "--max-wait", "60", "--",
         sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        time.sleep(1.0)
        assert not marker.exists(), "the child ran while the directory was held"
        os.kill(squatter.pid, signal.SIGKILL)
        squatter.wait()
        assert run.wait(timeout=60) == 0, "the run does not exit 0 after the squatter releases"
        assert marker.exists(), "the child did not run after the wait"
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
        run.stdout.close()
        run.stderr.close()


def test_run_all_expiry_returns_two_names_the_holder_and_runs_nothing(holders, slot_dir, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    total = test_slots.configured(env=env).total
    squatter = _start_squatter(holders, slot_dir, total)
    assert _readline(squatter).strip() == f"acquired {total}"
    marker = tmp_path / "ran"
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "run", "--all",
         "--dir", str(slot_dir), "--max-wait", "1", "--",
         sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')"],
        capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert f"held by pid {squatter.pid}" in proc.stderr, proc.stderr
    assert not marker.exists(), "the child ran although the wait expired"


@pytest.mark.parametrize("launch", [["--all"], ["--slots", "1"]], ids=["all", "one-slot"])
def test_an_expired_wait_is_the_one_report_of_a_run_the_launcher_did_not_start(
    holders, slot_dir, launch,
):
    """No command was started, so the output of the command is the launcher's own: the one report
    of a run that was not started, and no other line. The error stream names the holders."""
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    total = test_slots.configured(env=env).total
    squatter = _start_squatter(holders, slot_dir, total)
    assert _readline(squatter).strip() == f"acquired {total}"
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "run", *launch,
         "--dir", str(slot_dir), "--max-wait", "1", "--", "true"],
        capture_output=True, text=True, env=env, timeout=60)
    why = f"no test slots came free within 1 s (held by pid {squatter.pid})"
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert proc.stdout == json.dumps({test_slots.NOT_STARTED: why}) + "\n", proc.stdout
    assert why in proc.stderr, proc.stderr


class _Command:
    """What the launcher asks of the command it started; no process stands behind it."""

    def __init__(self, code=0, error=None):
        self.code, self.error, self.signals = code, error, []

    def wait(self):
        if self.error is not None:
            raise self.error
        return self.code

    def send_signal(self, signum):
        self.signals.append(signum)


def _exclusive_run(slot_dir) -> int:
    """`run --all` of this very process on the directory of the test, for a command that never runs."""
    return test_slots.main(["run", "--all", "--dir", str(slot_dir), "--max-wait", "1", "--", "python3", "-c", "pass"])


def _signal_handlers():
    return [signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)]


def _descriptors_on(directory) -> "list[int]":
    """Descriptors this process has open on the files of ``directory``."""
    found = []
    for name in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{name}").startswith(str(directory) + "/"):
                found.append(int(name))
        except OSError:
            pass  # the descriptor closed between the listing and the look
    return found


@pytest.mark.parametrize("failure", ["no-space", "permission", "foreign"])
def test_run_all_that_could_not_take_the_slots_is_a_run_that_was_not_started(
    tmp_path, slot_dir, monkeypatch, capsys, failure,
):
    """The command gets no process when the machine cannot give the slots, and the run ends as
    one that was not started: the code of such a run and its one report, on every way of failing.
    Before, the error left the launcher with a traceback and the code of a rejection."""
    reasons = {"no-space": "the slots could not be taken: [Errno 28] No space left on device",
               "permission": "the slots could not be taken: [Errno 13] Permission denied",
               "foreign": "the slots could not be taken: slot directory"}
    if failure == "no-space":
        # The machine has no room for the line that names the holder of a slot just granted.
        real = os.write

        def write(fd, data):
            if os.fsencode(data).splitlines()[:1] == [str(os.getpid()).encode()]:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(fd, data)

        monkeypatch.setattr(os, "write", write)
    elif failure == "permission":
        def refuse(path):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

        monkeypatch.setattr(test_slots, "_open_lock_file", refuse)
    else:
        (tmp_path / "elsewhere").mkdir()
        slot_dir.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert _exclusive_run(slot_dir) == 2
    out, err = capsys.readouterr()
    why = json.loads(out)[test_slots.NOT_STARTED]
    assert out == json.dumps({test_slots.NOT_STARTED: why}) + "\n", out
    assert why.startswith(reasons[failure]), why
    assert why in err and err.strip() == why, err
    assert test_slots.held(slot_dir) == []


def test_run_all_whose_command_could_not_be_started_gives_the_slots_back_and_says_so(slot_dir, monkeypatch, capsys):
    """The slots were taken and the command got no process. They are given back and the run is one
    that was not started. Before, they stayed taken until the process ended."""
    def refuse(*args, **kwargs):
        raise OSError(errno.EAGAIN, "Resource temporarily unavailable")

    monkeypatch.setattr(test_slots.subprocess, "Popen", refuse)
    assert _exclusive_run(slot_dir) == 2
    out, err = capsys.readouterr()
    why = "the command could not be started: [Errno 11] Resource temporarily unavailable"
    assert out == json.dumps({test_slots.NOT_STARTED: why}) + "\n", out
    assert why in err, err
    assert test_slots.held(slot_dir) == [] and _descriptors_on(slot_dir) == []


@pytest.mark.parametrize("code", [0, 1])
def test_run_all_returns_the_code_of_its_command_though_a_slot_stays_open(slot_dir, monkeypatch, capsys, code):
    """A command that ran keeps its own exit code, the code of a rejection included, when one of
    the slots it ran under cannot be given back: the other slots are given back, the one that
    stayed is named on the error stream, and the run is not one that was not started."""
    taken = {}

    def start(argv, **kwargs):
        taken["first"] = kwargs["pass_fds"][0]
        return _Command(code)

    real = os.close

    def close(fd):
        # Only the slot of the command is kept; the descriptors closed while the slots are
        # taken, before any command exists, close as always.
        if fd == taken.get("first"):
            raise OSError(errno.EIO, "Input/output error")
        real(fd)

    monkeypatch.setattr(test_slots.subprocess, "Popen", start)
    monkeypatch.setattr(os, "close", close)
    handlers = _signal_handlers()
    try:
        assert _exclusive_run(slot_dir) == code
    finally:
        real(taken["first"])
    out, err = capsys.readouterr()
    assert out == "" and test_slots.NOT_STARTED not in err, out + err
    assert "the slots could not be given back: [Errno 5] Input/output error" in err, err
    assert _signal_handlers() == handlers
    assert test_slots.held(slot_dir) == [] and _descriptors_on(slot_dir) == []


def test_run_all_whose_command_ran_and_whose_end_was_not_read_is_no_run_that_was_not_started(
    slot_dir, monkeypatch, capsys,
):
    """The command ran and its end could not be read: that is no verdict on it and no run that
    was not started. The launcher ends with the code of a run that gave no verdict, prints no
    report, and gives the slots back."""
    monkeypatch.setattr(test_slots.subprocess, "Popen",
                        lambda *args, **kwargs: _Command(error=OSError(errno.ECHILD, "No child processes")))
    handlers = _signal_handlers()
    assert _exclusive_run(slot_dir) == 2
    out, err = capsys.readouterr()
    assert out == "", out
    assert "the command was started and its end could not be read: [Errno 10] No child processes" in err, err
    assert _signal_handlers() == handlers
    assert test_slots.held(slot_dir) == []


def test_run_all_interrupted_while_its_command_runs_gives_the_slots_back(slot_dir, monkeypatch, capsys):
    """An interruption that reaches the launcher while its command runs keeps its course: the
    signal handlers are those of before, the slots are free, and the error of a slot that cannot
    be given back does not take the place of the interruption."""
    monkeypatch.setattr(test_slots.subprocess, "Popen",
                        lambda *args, **kwargs: _Command(error=KeyboardInterrupt()))
    release = test_slots.Holder.release

    def give_back_then_fail(holder):
        release(holder)
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(test_slots.Holder, "release", give_back_then_fail)
    handlers = _signal_handlers()
    with pytest.raises(KeyboardInterrupt):
        _exclusive_run(slot_dir)
    out, err = capsys.readouterr()
    assert out == "" and "the slots could not be given back" in err, err
    assert _signal_handlers() == handlers
    assert test_slots.held(slot_dir) == []


_SHAPES = {
    # shape of a directory: the slots the process tree holds, then those another process holds
    "whole": lambda total: (range(total), ()),
    "none": lambda total: ((), range(total)),
    "part": lambda total: (range(2), range(2, total)),
    "shifted": lambda total: (range(1, total + 1), (0,)),
    "larger": lambda total: (range(total + 1), ()),
    "other-above": lambda total: (range(total), (total,)),
    "empty": lambda total: ((), ()),
}


@pytest.mark.parametrize("announced", ["one", "whole"])
@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_run_all_inside_a_tree_that_holds_slots_judges_who_holds_the_pool(
    slot_dir, monkeypatch, capsys, shape, announced,
):
    """``run --all`` is started inside a process tree that announced a reservation. It takes no slot
    a second time, and its command is alone only when that tree holds as many slots as the pool has
    and no other process holds one. A directory can serve two limits, so a slot above the limit of
    this checkout is counted too. Else the command is not started and the reason names who holds
    what; the announcement alone decides nothing."""
    total = test_slots.configured().total
    tree, others = _SHAPES[shape](total)
    count = total if announced == "whole" else 1
    monkeypatch.setenv(test_slots.HELD_ENV, str(count))
    monkeypatch.setattr(test_slots, "_ancestors", lambda pid: {1111})
    monkeypatch.setattr(test_slots, "_holder_pids", lambda directory, locks_path: {
        f"slot-{i}": {1111 if i in tree else 2222} for i in (*tree, *others)})
    taken, started = [], []

    def take(*args, **kwargs):
        taken.append(1)
        raise AssertionError("a slot was taken a second time")

    monkeypatch.setattr(test_slots, "_take", take)
    monkeypatch.setattr(test_slots.subprocess, "Popen",
                        lambda *args, **kwargs: started.append(1) or _Command(0))
    alone = not others and len(tree) >= total
    assert _exclusive_run(slot_dir) == (0 if alone else 2)
    out, err = capsys.readouterr()
    assert taken == []
    if alone:
        assert out == "" and err == "" and len(started) == 1
        return
    assert started == []
    if others:
        noun = "test slots" if len(others) != 1 else "test slot"
        why = f"the command cannot run alone: another process holds {len(others)} {noun} of this directory"
    else:
        why = ("the command cannot run alone: the launcher is started inside a process tree that "
               f"holds {len(tree)} of the {total} test slots (it announced {count})")
    assert out == json.dumps({test_slots.NOT_STARTED: why}) + "\n", out
    assert why in err, err


def _refuse_second_take(monkeypatch, started: list) -> None:
    """Fail the test if the launcher takes a slot a second time, and count each command it starts."""

    def take(*args, **kwargs):
        raise AssertionError("a slot was taken a second time")

    monkeypatch.setattr(test_slots, "_take", take)
    monkeypatch.setattr(test_slots.subprocess, "Popen",
                        lambda *args, **kwargs: started.append(1) or _Command(0))


def test_run_all_inside_a_tree_whose_slots_are_held_by_two_processes_of_it_runs(
    slot_dir, monkeypatch, capsys,
):
    """A reservation is announced, and every slot of the directory is held by one or another
    process of the launcher's own tree and by none of any other process. The pool is the tree's
    whole the same: the launcher takes none a second time and starts its command, which runs
    alone."""
    total = test_slots.configured().total
    monkeypatch.setenv(test_slots.HELD_ENV, "1")
    monkeypatch.setattr(test_slots, "_ancestors", lambda pid: {1111, 2222})
    monkeypatch.setattr(test_slots, "_holder_pids", lambda directory, locks_path: {
        f"slot-{i}": {1111 if i % 2 else 2222} for i in range(total)})
    started = []
    _refuse_second_take(monkeypatch, started)
    assert _exclusive_run(slot_dir) == 0
    assert started == [1]
    assert capsys.readouterr() == ("", "")


def test_run_all_inside_a_tree_whose_holders_cannot_be_read_is_not_started(slot_dir, monkeypatch, capsys):
    """A reservation is announced, and the table of locks that names who holds a slot cannot be
    read. Who holds what is then unknown, and the announcement is not taken for the pool: the
    launcher takes nothing, starts no command and says that the tree holds none of the slots."""
    total = test_slots.configured().total
    real = test_slots._lock_table
    monkeypatch.setenv(test_slots.HELD_ENV, "3")
    monkeypatch.setattr(test_slots, "_lock_table",
                        lambda path: real(str(slot_dir / "no-lock-table")))
    started = []
    _refuse_second_take(monkeypatch, started)
    why = (f"the command cannot run alone: the launcher is started inside a process tree that "
           f"holds 0 of the {total} test slots (it announced 3)")
    assert _exclusive_run(slot_dir) == 2
    out, err = capsys.readouterr()
    assert (started, out) == ([], json.dumps({test_slots.NOT_STARTED: why}) + "\n"), out
    assert why in err, err


def test_run_all_inside_a_tree_whose_pool_is_shared_with_another_process_is_not_started(
    holders, slot_dir, tmp_path,
):
    """With real locks: another process holds one slot of the directory, and this process, which
    starts the launcher, holds as many as the pool has. The launcher takes no slot a second time
    and finds that its command would not be alone, so the command is not started. Once the other
    process is gone the command runs, but not while this process holds a slot less than the pool
    has: what it announced for its tree is then true and is too few."""
    # The other process takes its slot before this process takes its own: a process started here
    # while this one holds slots finds the slots of its ancestor and takes none.
    env = {k: v for k, v in os.environ.items() if k != test_slots.HELD_ENV}
    total = test_slots.configured(env=env).total
    command = [sys.executable, "-c", f"open({str(tmp_path / 'ran')!r}, 'w').write('ran')"]
    launcher = [sys.executable, str(SCRIPTS_DIR / "lib" / "test_slots.py"), "run", "--all",
                "--dir", str(slot_dir), "--max-wait", "1", "--"]
    other = subprocess.Popen(
        [sys.executable, "-c", SQUATTER, str(SCRIPTS_DIR), str(slot_dir),
         str(total + 1), str(total + 1), "1", "60"],
        stdout=subprocess.PIPE, text=True, env=env)
    holders.procs.append(other)
    assert _readline(other).strip() == "acquired 1"
    with test_slots.acquire(total, limits=test_slots.Limits(total + 1, total + 1, slot_dir),
                            exclusive=True):
        assert {pid for _, pid in test_slots.held(slot_dir)} == {os.getpid(), other.pid}
        shared = subprocess.run([*launcher, *command], capture_output=True, text=True, env=env, timeout=60)
        assert other.poll() is None, "the other process ended before the launcher read the pool"
    why = "the command cannot run alone: another process holds 1 test slot of this directory"
    assert shared.returncode == 2, shared.stdout + shared.stderr
    assert shared.stdout == json.dumps({test_slots.NOT_STARTED: why}) + "\n", shared.stdout
    assert not (tmp_path / "ran").exists(), "the command ran while another process held a slot"
    other.kill()
    other.wait()
    with test_slots.acquire(total, limits=test_slots.Limits(total + 1, total + 1, slot_dir),
                            exclusive=True):
        alone = subprocess.run([*launcher, *command], capture_output=True, text=True, env=env, timeout=60)
        assert alone.returncode == 0, alone.stdout + alone.stderr
        assert (tmp_path / "ran").exists()
        # The launcher took nothing and released nothing: the pool is as this process left it.
        left = test_slots.held(slot_dir)
        assert {pid for _, pid in left} == {os.getpid()}, left
        assert len(left) == total, left
    # This process then holds one slot less than the pool has and no other process holds one.
    part = [sys.executable, "-c", f"open({str(tmp_path / 'ran-part')!r}, 'w').write('ran')"]
    with test_slots.acquire(total - 1, limits=test_slots.Limits(total + 1, total + 1, slot_dir),
                            exclusive=True):
        short = subprocess.run([*launcher, *part], capture_output=True, text=True, env=env, timeout=60)
    why = (f"the command cannot run alone: the launcher is started inside a process tree that "
           f"holds {total - 1} of the {total} test slots (it announced {total - 1})")
    assert short.returncode == 2, short.stdout + short.stderr
    assert short.stdout == json.dumps({test_slots.NOT_STARTED: why}) + "\n", short.stdout
    assert not (tmp_path / "ran-part").exists(), "the command ran while its tree held a slot too few"


@pytest.mark.parametrize("stopped", ["queue", "clock", "holder"])
def test_an_acquisition_that_fails_after_its_slots_were_granted_takes_no_slot_with_it(
    slot_dir, monkeypatch, stopped,
):
    """The slots are granted before the acquisition can still fail: the descriptor of the queue
    file does not close, the clock of the grant fails, or the line that names the holder cannot be
    written. On each way out the slots and the queue file are closed, though the close of one slot
    fails, and the error raised is the one that stopped the acquisition."""
    whole = limits(slot_dir, total=8, per_run=4)
    clocks = []

    def clock():
        clocks.append(1)
        if stopped == "clock" and len(clocks) == 2:
            raise OSError(errno.EIO, "Input/output error")
        return 1.0

    real_close, real_write = os.close, os.write
    left = []

    def close(fd):
        try:
            path = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            path = ""
        if (stopped == "queue" and path == str(slot_dir / test_slots.QUEUE_FILE)) or (
                stopped == "holder" and path == str(slot_dir / "slot-2")):
            left.append(fd)
            raise OSError(errno.EIO, "Input/output error")
        real_close(fd)

    def write(fd, data):
        if os.fsencode(data).splitlines()[:1] == [str(os.getpid()).encode()]:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_write(fd, data)

    monkeypatch.setattr(os, "close", close)
    if stopped == "holder":
        monkeypatch.setattr(os, "write", write)
    try:
        with pytest.raises(OSError) as raised:
            test_slots.acquire(8, limits=whole, exclusive=True, clock=clock)
        assert raised.value.errno == (errno.ENOSPC if stopped == "holder" else errno.EIO)
        assert len(left) == (0 if stopped == "clock" else 1), left
        if stopped == "holder":
            notes = getattr(raised.value, "__notes__", [])
            assert notes == ["a descriptor of the slots could not be closed: [Errno 5] Input/output error"], notes
    finally:
        for fd in left:
            real_close(fd)
    assert _descriptors_on(slot_dir) == []


def test_a_directory_read_to_its_first_open_descriptor_is_closed_at_the_match(tmp_path, monkeypatch):
    """The scan of the descriptors a process has open ends with the first one it looks for, and the
    listing it leaves is closed there: one dropped unread would be reported where it is destroyed,
    which the telemetry tests take for an error."""
    reported = []
    monkeypatch.setattr(sys, "unraisablehook", reported.append)
    target = tmp_path / "held"
    descriptor = os.open(target, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            found = test_slots._live_pids_with_open(test_slots._file_key(os.fstat(descriptor)))
    finally:
        os.close(descriptor)
    assert found == {os.getpid()}
    assert reported == []
