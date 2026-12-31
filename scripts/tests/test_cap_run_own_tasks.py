"""cap-run.sh --own-tasks: the run's own process tree is the cap, still bounded, and a
cap-caused thread failure is UNAVAILABLE naming the cap.

The two process tests run small budgets (64) so a red or green run takes seconds, and
both the spawner and the runaway probe are self-limited and killed at the end of each
test. The classification tests are pure: synthetic SuiteRuns through the gate's own
classify/derive_status.

The guard tests take each guard on a tree that breaks its bound. Most run the
supervisor inside the test's own process, with its tick, grace and rate window
shortened so the same decisions come in a second; the rest go through cap-run.sh to
pin the guards it hands over.
"""
import errno
import fcntl
import os
import pathlib
import resource
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

import pytest

from lib import cap_own_tasks as cap
from lib import suite_gate as gate

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1]
CAP_RUN = SCRIPTS_DIR / "cap-run.sh"
BUDGET = 64
SLACK = 128  # cap_own_tasks.SLACK: the documented overshoot
SELF_LIMIT = 2000  # the runaway template gives up on its own here


@contextmanager
def _process_tests_lock():
    """Serialize the process tests against each other, also under xdist: a test's
    spawner or count measurement running while another caps a tree would make the
    other's bound depend on this suite's own timing, not on the cap."""
    lock = pathlib.Path(tempfile.gettempdir()) / "cgmi-cap-run-own-tasks.lock"
    with open(lock, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)

WAIT_GO = """\
import os, sys, time
go = sys.argv[1]
deadline = time.time() + 300
while not os.path.exists(go):
    if time.time() > deadline:
        sys.exit(3)
    time.sleep(0.05)
os.execv(sys.argv[2], sys.argv[2:])
"""

SPAWNER = """\
import sys, threading, time
want, out = int(sys.argv[1]), sys.argv[2]
def hold():
    time.sleep(3600)
for _ in range(want):
    threading.Thread(target=hold, daemon=True).start()
while True:
    with open(out, "w") as fh:
        fh.write(str(threading.active_count()))
    time.sleep(0.2)
"""

# Threads that all start: passes only while the run keeps its own headroom.
START_THREADS = """\
import threading
def test_threads_start():
    started = [threading.Thread(target=lambda: None) for _ in range(40)]
    for t in started:
        t.start()
    for t in started:
        t.join()
"""

# A runaway that appends its live count every 16 threads, self-limited well past the
# bound, so the peak survives whatever stops it.
RUNAWAY = """\
import os, sys, threading, time
counts = sys.argv[1]
threading.stack_size(64 * 1024)
def hold():
    time.sleep(3600)
n = 0
def append():
    with open(counts, "a") as fh:
        fh.write(f"{n}\\n")
try:
    while n < 2000:
        threading.Thread(target=hold, daemon=True).start()
        n += 1
        if n % 16 == 0:
            append()
    append()
except RuntimeError:
    append()
    sys.exit(0)
"""


def _user_tasks():
    out = subprocess.run(["ps", "-u", str(os.getuid()), "-o", "nlwp="],
                          capture_output=True, text=True, check=True).stdout
    return sum(int(line) for line in out.split())


def test_other_tasks_growth_keeps_headroom(tmp_path):
    """Other same-user tasks appearing AFTER the cap was computed must not stop the
    run's own threads: the own-tree cap keeps the run's headroom while others grow."""
    with _process_tests_lock():
        go = tmp_path / "go"
        waiter = tmp_path / "wait_go.py"
        waiter.write_text(WAIT_GO, encoding="utf-8")
        test = tmp_path / "test_start.py"
        test.write_text(START_THREADS, encoding="utf-8")
        spawner = tmp_path / "spawner.py"
        spawner.write_text(SPAWNER, encoding="utf-8")
        hb = tmp_path / "spawner.txt"
        argv = [str(CAP_RUN), "--extra-tasks", "4096", "--own-tasks", str(BUDGET),
                "--timeout", "180", "--",
                sys.executable, str(waiter), str(go),
                sys.executable, "-m", "pytest", str(test), "-q", "-p", "no:cacheprovider"]
        capped = subprocess.Popen(argv, cwd=str(tmp_path), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        proc = None
        try:
            # The capped run is up and waiting: its cap was computed before any load.
            load = 2 * BUDGET
            proc = subprocess.Popen([sys.executable, str(spawner), str(load), str(hb)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            alive, deadline = 0, time.time() + 60
            while alive < load and time.time() < deadline:
                try:
                    alive = int(hb.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    alive = 0
                if alive < load:
                    time.sleep(0.2)
            assert alive >= load, f"spawner never held {load} threads ({alive})"
            time.sleep(1.0)  # two supervisor periods: the cap has seen the load
            go.write_text("go", encoding="utf-8")
            out, err = capped.communicate(timeout=180)
            assert capped.returncode == 0, f"pytest failed under load: rc={capped.returncode}\n{out}\n{err}"
            assert "can't start new thread" not in out + err
        finally:
            if proc is not None:
                proc.kill()
                proc.wait()
            if capped.poll() is None:
                capped.kill()


def test_runaway_stopped_within_overshoot(tmp_path):
    """A runaway inside the own-tree cap is stopped at at most budget + SLACK tasks, by
    the kernel at fork time or by a whole-tree kill — never past the overshoot."""
    with _process_tests_lock():
        runaway = tmp_path / "runaway.py"
        runaway.write_text(RUNAWAY, encoding="utf-8")
        counts = tmp_path / "counts"
        argv = [str(CAP_RUN), "--extra-tasks", "4096", "--own-tasks", str(BUDGET),
                "--timeout", "180", "--", sys.executable, str(runaway), str(counts)]
        done = subprocess.run(argv, cwd=str(tmp_path), capture_output=True, text=True, timeout=240)
        values = [int(v) for v in counts.read_text(encoding="utf-8").splitlines()]
        peak = max(values) if values else 0
        assert peak > 0, "the runaway never reported a thread count"
        assert peak <= BUDGET + SLACK, (
            f"runaway ran to {peak} tasks, past budget+slack {BUDGET + SLACK}")
        stopped_by_kill = done.returncode in (-9, 137) and "own-tasks" in done.stderr
        stopped_by_refusal = done.returncode == 0 and peak < SELF_LIMIT
        assert stopped_by_kill or stopped_by_refusal, (
            f"the runaway was stopped some other way: rc={done.returncode}\n{done.stderr[-500:]}")


def test_default_contract_unchanged():
    """Without --own-tasks the contract is exactly what it was: the machine-wide cap is
    set to the user's task count plus the headroom and exported as CAP_RUN_NPROC, the
    child sees it as its own soft RLIMIT_NPROC, and the hard limit is not touched."""
    with _process_tests_lock():
        hard_before = resource.getrlimit(resource.RLIMIT_NPROC)[1]
        # One probe reads the live count and the cap at the same moment, so the window
        # between cap-run's own count and the check is milliseconds, not a second ps run.
        probe = (
            "import os, resource, subprocess; "
            "live = sum(int(x) for x in subprocess.run("
            "['ps', '-u', str(os.getuid()), '-o', 'nlwp='], capture_output=True, text=True"
            ").stdout.split()); "
            "print(resource.getrlimit(resource.RLIMIT_NPROC)[0], os.environ['CAP_RUN_NPROC'], live)")
        done = subprocess.run(
            [str(CAP_RUN), "--extra-tasks", "512", "--",
             sys.executable, "-c", probe],
            capture_output=True, text=True, timeout=60, check=True)
        soft_seen, cap_run_nproc, live = (int(v) for v in done.stdout.split())
        assert soft_seen == cap_run_nproc, "CAP_RUN_NPROC and the child's soft limit disagree"
        # The 64-task slack is other workers' churn in the milliseconds between
        # cap-run's count and the probe's own.
        assert live <= cap_run_nproc <= live + 512 + 64, (
            f"cap {cap_run_nproc} is not the live task count {live} plus the 512 headroom")
        assert resource.getrlimit(resource.RLIMIT_NPROC)[1] == hard_before, "hard limit moved"

        bad = subprocess.run(
            [str(CAP_RUN), "--own-tasks", "not-a-number", "--", "true"],
            capture_output=True, text=True, timeout=60)
        assert bad.returncode == 2, "an invalid --own-tasks value must be a usage error"


def test_cap_thread_errors_unavailable_naming_cap():
    """A run whose own threads the cap refused classifies UNAVAILABLE with a
    'process-cap' reason and no counted failures, whatever its exit code; without the
    markers the same run is still FAIL with counted ids."""
    log = "RuntimeError: can't start new thread\nuncaught exception:\n" \
          'what() -> "thread constructor failed: Resource temporarily unavailable"'
    for exit_code in (1, -6):
        run = gate.SuiteRun(pytest_exit=exit_code,
                            failures=("tests/test_x.py::test_x",),
                            sandbox_core_sha="sha", log_tail=log)
        ids, reason = gate.classify(run, "sha")
        assert reason.startswith("process-cap"), reason
        assert ids == (), "a cap-caused thread error must not count failed tests"
        assert gate.derive_status(ids, reason) == gate.UNAVAILABLE
        observed = gate.observe(run, "sha")
        assert observed.reason.startswith("process-cap")
        assert not observed.failed and not observed.unfinished

    clean = gate.SuiteRun(pytest_exit=1, failures=("tests/test_x.py::test_x",),
                         sandbox_core_sha="sha", log_tail="assert 0 == 1")
    ids, reason = gate.classify(clean, "sha")
    assert ids and not reason
    assert gate.derive_status(ids, reason) == gate.FAIL

    exit_zero = gate.SuiteRun(pytest_exit=0, log_tail=log, sandbox_core_sha="sha")
    assert gate.classify(exit_zero, "sha") == ((), "")
    assert gate.derive_status(*gate.classify(exit_zero, "sha")) == gate.PASS


def test_own_tasks_mode_exports_its_own_cap_marker():
    """--own-tasks mode exports CAP_RUN_OWN_TASKS so a consumer keying on "my soft limit
    equals CAP_RUN_NPROC" (the count-mode contract) still knows it runs capped once the
    supervisor has moved the soft limit past that snapshot.

    The count-mode legs are hermetic against ambient inheritance: the suite gate runs
    this file under the own-tasks wrapper, which exports CAP_RUN_OWN_TASKS to the whole
    pytest tree, so an inherited value must not masquerade as a count-mode export - and
    count mode must not scrub an inherited marker either, because nested consumers (the
    reaper's capped-detection) key on it."""
    probe = ("import os, resource; print(os.environ.get('CAP_RUN_OWN_TASKS', ''), "
             "os.environ.get('CAP_RUN_NPROC', ''), "
             "resource.getrlimit(resource.RLIMIT_NPROC)[0])")
    done = subprocess.run(
        [str(CAP_RUN), "--own-tasks", "512", "--timeout", "60", "--",
         sys.executable, "-c", probe],
        capture_output=True, text=True, timeout=60, check=True)
    own_var, nproc_var, soft = done.stdout.split()
    assert own_var == "512", "the own-tasks budget is not exported as CAP_RUN_OWN_TASKS"
    # The snapshot is the starting soft limit, but the supervisor re-sets the soft from
    # its first tick on, so by probe time machine churn may have moved it a little;
    # that movement is exactly why this mode exports its own marker.
    assert abs(int(nproc_var) - int(soft)) <= 64, (
        f"CAP_RUN_NPROC {nproc_var} is not around the soft limit {soft} the child sees")

    # Count mode must not export its own marker. Observe that hermetically: strip any
    # ambient CAP_RUN_OWN_TASKS (the own-tasks wrapper exports it to the whole pytest
    # tree) from the probe's environment, so inheritance cannot masquerade as a
    # count-mode export.
    count_probe = "import os; print(os.environ.get('CAP_RUN_OWN_TASKS', ''))"
    hermetic_env = {k: v for k, v in os.environ.items() if k != "CAP_RUN_OWN_TASKS"}
    plain = subprocess.run(
        [str(CAP_RUN), "--extra-tasks", "512", "--", sys.executable, "-c", count_probe],
        capture_output=True, text=True, timeout=60, check=True, env=hermetic_env)
    assert plain.stdout.strip() == "", "count mode must not export CAP_RUN_OWN_TASKS"

    # Count mode must not scrub an inherited marker either: a count-mode run nested in
    # an own-tasks-capped tree passes the ambient marker through untouched, so a
    # consumer keying on it still detects the capped run. The ambient value is pinned
    # here rather than relying on this pytest run itself being wrapped.
    passthrough_env = dict(os.environ, CAP_RUN_OWN_TASKS="512")
    pinned = subprocess.run(
        [str(CAP_RUN), "--extra-tasks", "512", "--", sys.executable, "-c", count_probe],
        capture_output=True, text=True, timeout=60, check=True, env=passthrough_env)
    assert pinned.stdout.strip() == "512", (
        "count mode must pass an ambient CAP_RUN_OWN_TASKS through to the child")


def test_nested_own_tasks_bound_is_not_raised_from_above(tmp_path):
    """An outer --own-tasks supervisor must not re-set the soft limit of a nested
    --own-tasks cap's subtree: between the outer's raise and the inner's next re-set,
    the inner bound would not be in force. The inner subtree's soft limit moves only
    as the inner cap moves it."""
    with _process_tests_lock():
        probe = tmp_path / "probe.py"
        probe.write_text(
            "import resource, time\n"
            "def soft():\n"
            "    return resource.getrlimit(resource.RLIMIT_NPROC)[0]\n"
            "before = soft()\n"
            "time.sleep(1.5)  # three outer supervisor ticks\n"
            "print(before, soft())\n", encoding="utf-8")
        argv = [str(CAP_RUN), "--own-tasks", "4096", "--timeout", "120", "--",
                str(CAP_RUN), "--own-tasks", str(BUDGET), "--timeout", "120", "--",
                sys.executable, str(probe)]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=180)
        assert done.returncode == 0, f"nested cap-run failed: rc={done.returncode}\n{done.stderr[-500:]}"
        before, after = (int(v) for v in done.stdout.split())
        # The inner supervisor may itself re-tighten or track machine churn; what must
        # never happen is a jump toward the outer's bound (others + 4096 + 128, some
        # 4096 above the inner's). The allowance is churn, not the outer's budget.
        assert after <= before + 256, (
            f"the outer raised the nested bound from {before} to {after}")


def test_delegated_pids_covers_the_nested_supervisors_subtree(monkeypatch):
    """delegated_pids finds the whole subtree of every nested own-tasks supervisor in
    the tree: those pids' bounds belong to the inner supervisor, not this one."""
    from lib import cap_own_tasks
    procs = {100: (1, 1), 200: (100, 1), 300: (200, 1), 400: (100, 1)}
    monkeypatch.setattr(cap_own_tasks, "_is_own_tasks_supervisor", lambda pid: pid == 200)
    tree = cap_own_tasks.tree_pids(100, procs)
    assert cap_own_tasks.delegated_pids(tree, procs) == {200, 300}


def test_pytest_argv_emits_own_tasks_headroom(tmp_path):
    """pytest_argv keeps its call shape and spends extra_tasks twice: as the machine-wide
    headroom and as the run's own-tree budget; without extra_tasks neither flag appears."""
    argv = gate.pytest_argv(tmp_path, [], 100, 512)
    assert argv[argv.index("--extra-tasks") + 1] == "512"
    assert argv[argv.index("--own-tasks") + 1] == "512"
    plain = gate.pytest_argv(tmp_path, [], 100)
    assert not any(a in ("--extra-tasks", "--own-tasks") for a in plain)
    assert plain == [argv[0], "--timeout", argv[argv.index("--timeout") + 1],
                     "--"] + argv[argv.index("--") + 1:]


SLEEPS = """\
import sys, time
time.sleep(float(sys.argv[1]))
"""

BUSY = """\
import sys, threading, time
end = time.monotonic() + float(sys.argv[1])
def busy():
    while time.monotonic() < end:
        pass
threads = [threading.Thread(target=busy) for _ in range(2)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
"""


def _run(monkeypatch, *args):
    """The supervisor run in this process, its tick, grace and rate window shortened so the
    same decisions come in a second. What it printed goes to the test's capture of the output."""
    monkeypatch.setattr(cap, "PERIOD_S", 0.1)
    monkeypatch.setattr(cap, "FLOOR_GRACE_S", 0.5)
    monkeypatch.setattr(cap, "RATE_WINDOW_S", 1)
    monkeypatch.setattr(sys, "argv", ["cap_own_tasks.py", "--own-tasks", "64", "--timeout", "30", *args])
    return cap.main()


@pytest.mark.parametrize("cores, exit_code, past", [
    pytest.param("0.5", cap.GUARD_EXIT, True, id="past-its-bound"),
    pytest.param("8", 0, False, id="within-its-bound"),
])
def test_a_tree_using_more_processors_than_it_may_is_ended(tmp_path, monkeypatch, capsys, cores, exit_code, past):
    """The use of the processors is an average over the rate window, so the first ticks of a
    run end it for nothing. Past its bound the tree is ended with the guard's exit and a line
    that says so; within it the command ends on its own. Either way the log says what the tree
    took at most."""
    busy = tmp_path / "busy.py"
    busy.write_text(BUSY, encoding="utf-8")
    code = _run(monkeypatch, "--cpu-cores", cores, "--", sys.executable, str(busy), "1.5")
    err = capsys.readouterr().err
    assert code == exit_code, err
    if past:
        assert f"{cap.GUARD_PREFIX} the tree used" in err and "where it may use 0.5" in err, err
    else:
        assert cap.GUARD_PREFIX not in err, err
    assert "the tree used up to" in err and "processor seconds" in err, err


@pytest.mark.parametrize("guard, short_of", [
    pytest.param(("--min-free-memory-gb", "100000000"), "memory", id="memory"),
    pytest.param(("--min-free-disk-gb", "100000000"), "disk", id="disk"),
])
def test_a_machine_short_of_what_the_run_needs_ends_the_tree_after_the_grace(tmp_path, monkeypatch, capsys,
                                                                            guard, short_of):
    """The floors are read on every tick. A machine short of one for the grace ends the run,
    and the line says how much was free and how much the run needs. The machine's reading
    is held at nothing for the test."""
    sleeps = tmp_path / "sleeps.py"
    sleeps.write_text(SLEEPS, encoding="utf-8")
    reading = {"memory": "available_memory_gb", "disk": "free_disk_gb"}[short_of]
    monkeypatch.setattr(cap, reading, lambda *_: 0.0)
    code = _run(monkeypatch, *guard, "--", sys.executable, str(sleeps), "5")
    err = capsys.readouterr().err
    assert code == cap.GUARD_EXIT, err
    assert f"{cap.GUARD_PREFIX} 0.0 GiB of {short_of} is free where the run needs 1e+08 GiB" in err, err


def test_a_shortage_shorter_than_the_grace_ends_nothing(tmp_path, monkeypatch, capsys):
    """The grace is what tells a machine short for a moment from one short for good."""
    sleeps = tmp_path / "sleeps.py"
    sleeps.write_text(SLEEPS, encoding="utf-8")
    readings = iter([0.0, 0.0])
    monkeypatch.setattr(cap, "available_memory_gb", lambda: next(readings, 1000.0))
    code = _run(monkeypatch, "--min-free-memory-gb", "1", "--", sys.executable, str(sleeps), "1.2")
    err = capsys.readouterr().err
    assert (code, cap.GUARD_PREFIX in err) == (0, False), err


def _refuses(*_args):
    raise OSError("refused")


def _breaks_after(limit, error):
    """Around a reading of the machine or of /proc: one that answers as the real one does
    ``limit`` times and raises ``error`` after."""
    def wrap(real):
        calls = []

        def read(*args):
            calls.append(1)
            if len(calls) > limit:
                raise error("it broke")
            return real(*args)

        return read

    return wrap


@pytest.mark.parametrize("break_it, unreadable", [
    pytest.param(lambda monkeypatch: monkeypatch.setattr(cap, "available_memory_gb", _refuses),
                 "how much memory is free cannot be read", id="memory"),
    pytest.param(lambda monkeypatch: monkeypatch.setattr(cap, "free_disk_gb", _refuses),
                 "how much disk is free cannot be read", id="disk"),
])
def test_what_cannot_be_read_is_never_taken_as_enough(tmp_path, monkeypatch, capsys, break_it, unreadable):
    """A measure the supervisor cannot take is not read as within the bound: a run whose
    free memory or free disk cannot be read for the grace is ended like one that went past
    a bound."""
    sleeps = tmp_path / "sleeps.py"
    sleeps.write_text(SLEEPS, encoding="utf-8")
    break_it(monkeypatch)
    code = _run(monkeypatch, "--min-free-memory-gb", "1", "--min-free-disk-gb", "1", "--",
                sys.executable, str(sleeps), "5")
    err = capsys.readouterr().err
    assert code == cap.GUARD_EXIT, err
    assert f"{cap.GUARD_PREFIX} {unreadable}" in err, err


def _hold_child(monkeypatch):
    """The child of the run, kept for the test by a wrapper around the supervisor."""
    held, real = [], cap.supervise

    def supervise(child, budget, guard=None):
        held.append(child)
        return real(child, budget, guard)

    monkeypatch.setattr(cap, "supervise", supervise)
    return held


def _limited(monkeypatch):
    """The processes the run set the limit on, read from its own calls. The limits as they stand
    prove nothing here: a supervisor of a run around the whole test may move the limit of any
    process of its tree, this test's own processes included, and that is not the work of the run
    under test."""
    limited, real = [], cap.set_soft

    def set_soft(pid, target):
        limited.append(pid)
        real(pid, target)

    monkeypatch.setattr(cap, "set_soft", set_soft)
    return limited


@pytest.mark.parametrize("failed, exit_code, seconds", [
    pytest.param(1, 0, "1.2", id="one-reading"),
    pytest.param(60, cap.GUARD_EXIT, "5", id="every-reading"),
])
def test_a_live_process_of_the_tree_whose_bytes_cannot_be_read_ends_the_run_after_the_grace(
        tmp_path, monkeypatch, capsys, failed, exit_code, seconds):
    """The bytes the tree moved are read from each of its processes: a count made only of
    what could be read would pass over one that cannot be. One failed reading is nothing;
    the grace of them ends the run."""
    sleeps = tmp_path / "sleeps.py"
    sleeps.write_text(SLEEPS, encoding="utf-8")
    held = _hold_child(monkeypatch)
    real, left = cap._moved_bytes, [failed]

    def moved(pid):
        if pid != held[0].pid and left[0]:
            left[0] -= 1
            return None
        return real(pid)

    monkeypatch.setattr(cap, "_moved_bytes", moved)
    code = _run(monkeypatch, "--min-free-memory-gb", "1", "--", sys.executable, str(sleeps), seconds)
    err = capsys.readouterr().err
    assert code == exit_code, err
    if exit_code:
        assert f"{cap.GUARD_PREFIX} the bytes a process of the tree makes the storage " in err, err


LEAVES_UNWAITED = """\
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "pass"])  # ends at once and is never waited for
time.sleep(float(sys.argv[1]))
"""


def test_a_process_that_ended_and_is_not_waited_for_yet_is_no_reading_that_failed(tmp_path, monkeypatch, capsys):
    """The kernel lets nothing be read of what a process that ended and was not yet waited
    for moved. Such a process moves nothing more, and its count is its parent's own once
    the parent has waited: it is no reading that failed, and it must not end the run."""
    leaves = tmp_path / "leaves.py"
    leaves.write_text(LEAVES_UNWAITED, encoding="utf-8")
    code = _run(monkeypatch, "--min-free-memory-gb", "1", "--", sys.executable, str(leaves), "1.5")
    err = capsys.readouterr().err
    assert (code, cap.GUARD_PREFIX in err) == (0, False), err
    assert "0 reading(s) of what a process moved failed and 0 of the floors" in err, err


WRITES = """\
import os, sys, time
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, b"x" * 4096)
os.fsync(fd)
os.close(fd)
with open(sys.argv[2], "w"):
    pass
time.sleep(0.5)
"""

WAITS = """\
import os, re, subprocess, sys, time
def written(pid):
    with open(f"/proc/{pid}/io", encoding="ascii") as stream:
        return int(re.search(r"^write_bytes:\\s+(\\d+)$", stream.read(), re.M)[1])
target, moves, done = sys.argv[1:]
before = written(os.getpid())
child = subprocess.Popen([sys.executable, moves, target, done])
while not os.path.exists(done):
    time.sleep(0.02)
own = written(child.pid)
child.wait()
print(own, written(os.getpid()) - before, flush=True)
time.sleep(1.5)
"""


def test_what_a_waited_child_moved_is_counted_with_its_parent_once(tmp_path):
    """The kernel hands a waited-for child's count to the parent. The guard sums what the
    processes seen on a tick show, so what a child since gone moved is counted a second time
    nowhere, and reading the same tree twice counts it once."""
    moves, target, done = tmp_path / "moves.py", tmp_path / "target", tmp_path / "done"
    moves.write_text(WRITES, encoding="utf-8")
    parent = subprocess.Popen([sys.executable, "-c", WAITS, str(target), str(moves), str(done)],
                              stdout=subprocess.PIPE, text=True)
    try:
        child_own, handed = (int(value) for value in parent.stdout.readline().split())
        assert 0 < child_own == handed
        guard = cap.Guard()
        seen = []
        for _ in range(2):
            guard.read({parent.pid}, cap.scan_procs()[0])
            seen.append(guard.write_bytes)
            time.sleep(0.05)
        assert seen[0] >= handed and seen[0] == seen[1]
    finally:
        parent.stdout.close()
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=10)


def _lost_after(limit, error):
    """Around the reading of /proc: one that answers as the real one does ``limit`` times and
    after that raises ``error``, or shows no process at all when ``error`` is None. What it
    last answered is kept for the test."""

    def wrap(real):
        calls, last = [], []

        def scan():
            calls.append(1)
            if len(calls) > limit:
                if error is None:
                    return {}, 0
                raise error("it broke")
            answer = real()
            last.append(answer[0])
            return answer

        return scan, last

    return wrap


def _kept(real):
    """The reading of /proc as it is, with what it last answered kept for the test."""
    last = []

    def scan():
        answer = real()
        last.append(answer[0])
        return answer

    return scan, last


def _running(pid, started):
    """Whether the process that started at ``started`` under ``pid`` still runs."""
    return cap._same_process(pid, started) and not cap._ended(pid)


def _as_seen(leader, procs):
    """The tree under ``leader`` as a reading of /proc saw it: each process with the time
    it started."""
    return {pid: procs[pid][3] for pid in cap.tree_pids(leader, procs) if pid in procs}


def _outlived(tree):
    """Whether a process of ``tree`` (each process with the time it started) still runs a
    moment after the run ended."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_running(pid, started) for pid, started in tree.items()):
        time.sleep(0.05)
    return any(_running(pid, started) for pid, started in tree.items())


@pytest.mark.parametrize("lost, refused, why", [
    pytest.param(True, False, "the processes of the tree cannot be seen", id="a-scan-that-shows-nothing"),
    pytest.param(False, True, "the supervisor failed", id="a-scan-that-refuses"),
    pytest.param(False, False, "the supervisor failed", id="a-part-of-the-supervisor-that-breaks"),
])
def test_a_tree_lost_sight_of_is_still_ended_whole(tmp_path, monkeypatch, capsys, lost, refused, why):
    """The supervisor reads /proc again when it ends the tree, and that reading may fail
    too. What it saw of the tree before is kept, each process with the time it started, and
    ended with the leader: a tree seen and then lost leaves none of its processes behind,
    whether the loss is why it is ended or the supervisor itself stops working."""
    sleeps = tmp_path / "sleeps.py"
    sleeps.write_text(SLEEPS, encoding="utf-8")
    held = _hold_child(monkeypatch)
    if lost or refused:
        scan, last = _lost_after(4, OSError if refused else None)(cap.scan_procs)
    else:
        scan, last = _kept(cap.scan_procs)
        monkeypatch.setattr(cap, "own_tasks", _breaks_after(4, RuntimeError)(cap.own_tasks))
    monkeypatch.setattr(cap, "scan_procs", scan)
    code = _run(monkeypatch, "--min-free-memory-gb", "1", "--", sys.executable, str(sleeps), "5")
    err = capsys.readouterr().err
    assert code == cap.GUARD_EXIT, err
    assert f"{cap.GUARD_PREFIX} {why}" in err, err
    was = _as_seen(held[0].pid, last[-1])
    assert len(was) > 1, "the command was never seen"
    assert not _outlived(was), "a process of the tree outlived the run"


class _Child:
    """A child of the run for a model: of the number 416, running until it is waited for, or
    already collected when ``returncode`` is not None."""

    pid = 416

    def __init__(self, returncode=None):
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def wait(self):
        self.returncode = -9
        return self.returncode


def test_a_tree_the_supervisor_never_saw_is_ended_by_its_leader_and_says_so(monkeypatch, capsys):
    """What was never seen cannot be ended by its number. When no reading of /proc shows
    a process, the run is ended after the grace with that reason and only its leader is
    signalled. This is a model: in a real run what the leader started would be left
    going, with no limit of time left to end it."""
    signals = []
    monkeypatch.setattr(cap, "scan_procs", lambda: ({}, 0))
    monkeypatch.setattr(cap.os, "kill", lambda pid, _sig: signals.append(pid))
    monkeypatch.setattr(cap, "set_soft", lambda pid, target: None)
    monkeypatch.setattr(cap.time, "sleep", lambda seconds: None)
    code = cap._watch(_Child(), 64, cap.Guard(min_free_memory_gb=1.0), [{}])
    err = capsys.readouterr().err
    assert (code, signals) == (cap.GUARD_EXIT, [416]), err
    assert f"{cap.GUARD_PREFIX} the processes of the tree cannot be seen" in err, err


_FIELDS = [b"S"] + [b"0"] * 18 + [b"777"]  # a process's fields, ending with the time it started


@pytest.mark.parametrize("collected, fields, signalled", [
    pytest.param(None, None, [416], id="gone"),
    pytest.param(None, _FIELDS, [416, 418], id="the-same-process"),
    pytest.param(None, _FIELDS[:-1] + [b"999"], [416], id="another-process-under-that-number"),
    pytest.param(0, _FIELDS, [], id="the-leader-already-collected"),
])
def test_what_was_seen_before_is_signalled_while_it_is_the_same_process(monkeypatch, collected, fields,
                                                                         signalled):
    """A process the supervisor saw before is signalled when the tree is ended only while it
    is still the process it saw: its number may have been given to another since. A leader
    already collected ends the matter, for the same reason."""
    signals = []
    monkeypatch.setattr(cap, "scan_procs", lambda: ({}, 0))
    monkeypatch.setattr(cap.os, "kill", lambda pid, _sig: signals.append(pid))
    monkeypatch.setattr(cap, "_stat_fields", lambda pid: fields)
    cap._kill_tree(_Child(collected), {418: 777})
    assert sorted(signals) == signalled


class _Full:
    """A stream with no room left: every writing of it fails as it does on a full disk."""

    @staticmethod
    def write(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")

    @staticmethod
    def flush():
        pass


@pytest.mark.parametrize("cores, seconds, exit_code", [
    pytest.param("0.5", "2.5", cap.GUARD_EXIT, id="a-tree-still-running"),
    pytest.param("8", "0.3", 0, id="a-tree-that-ended-on-its-own"),
])
def test_a_log_that_takes_nothing_ends_the_tree_all_the_same(tmp_path, monkeypatch, cores, seconds, exit_code):
    """The lines of the supervisor go to the log of the run. A log that takes nothing fails
    the supervisor while it writes: with the tree still running that ends it, as any
    other failing of the supervisor does, and a tree that had ended on its own keeps
    its own end."""
    busy = tmp_path / "busy.py"
    busy.write_text(BUSY, encoding="utf-8")
    held = _hold_child(monkeypatch)
    scan, last = _kept(cap.scan_procs)
    monkeypatch.setattr(cap, "scan_procs", scan)
    monkeypatch.setattr(sys, "stderr", _Full())
    code = _run(monkeypatch, "--cpu-cores", cores, "--", sys.executable, str(busy), seconds)
    assert code == exit_code
    if exit_code:
        was = _as_seen(held[0].pid, last[-1])
        assert was and not _outlived(was), "a process of the tree outlived the run"


def test_what_the_tree_had_read_or_written_past_its_bound_ends_it_at_once():
    """The bytes are a total of the run so far, not a rate: past its bound the tree is
    ended at once, with no grace."""
    guard = cap.Guard(max_read_gb=0.0)
    guard.read_bytes = 4096
    assert guard.ended() == "the tree had 4 KiB read from the storage where it may read 0 KiB"
    guard = cap.Guard(max_written_gb=0.5)
    guard.write_bytes = 2**30
    assert guard.ended() == "the tree wrote 1.0 GiB to the storage where it may write 512 MiB"


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "-1", "x", ""])
def test_a_guard_that_is_no_size_starts_nothing(tmp_path, monkeypatch, value):
    """A guard's size is a finite number, not below zero. Anything else bounds nothing and
    must not be read as no bound at all: the run is refused before it starts."""
    marker = tmp_path / "started"
    code = _run(monkeypatch, "--cpu-cores", value, "--", sys.executable, "-c",
                f"open({str(marker)!r}, 'w').close()")
    assert (code, marker.exists()) == (2, False)


WRITES_THEN_WAITS = """\
import sys, time
with open(sys.argv[1], "wb") as out:
    out.write(b"x" * 65536)
time.sleep(10)
"""


def test_cap_run_hands_the_guards_to_the_supervisor(tmp_path):
    """cap-run.sh takes the guards with their values from its own command line and hands
    them to the supervisor, which reads them: a tree that wrote where it may write
    nothing is ended with the guard's exit and the line that says why."""
    writes = tmp_path / "writes.py"
    writes.write_text(WRITES_THEN_WAITS, encoding="utf-8")
    done = subprocess.run([str(CAP_RUN), "--own-tasks", "64", "--max-written-gb", "0", "--timeout", "60", "--",
                           sys.executable, str(writes), str(tmp_path / "out")],
                          capture_output=True, text=True, timeout=120)
    tail = done.stderr[-500:]
    assert done.returncode == cap.GUARD_EXIT, tail
    assert f"{cap.GUARD_PREFIX} the tree wrote" in tail, tail
    assert "where it may write 0 KiB" in tail, tail


@pytest.mark.parametrize("guards, exit_code, said", [
    pytest.param((), 7, "keeping the count-based cap", id="no-guard"),
    pytest.param(("--max-written-gb", "1"), 2, "nothing is started", id="a-guard"),
])
def test_what_becomes_of_a_run_where_the_supervisor_cannot_run(tmp_path, guards, exit_code, said):
    """Where the supervisor cannot run, a run that asked for guards is refused before it
    starts, for those guards would not be read. A run without them keeps the cap of the
    whole count, as before, and ends as its command does."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "python3").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "python3").chmod(0o755)
    marker = tmp_path / "started"
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}")
    done = subprocess.run([str(CAP_RUN), "--own-tasks", "64", *guards, "--", "sh", "-c",
                           f"touch {marker}; exit 7"], capture_output=True, text=True, timeout=120, env=env)
    tail = done.stderr[-500:]
    assert (done.returncode, marker.exists()) == (exit_code, exit_code == 7), tail
    assert said in tail, tail


@pytest.mark.parametrize("asked", [
    pytest.param(["--max-written-gb", "1"], id="a-guard-without-the-supervisor"),
    pytest.param(["--own-tasks", "64", "--max-written-gb", "nan"], id="a-guard-that-is-no-size"),
])
def test_cap_run_refuses_what_bounds_nothing_before_anything_starts(tmp_path, asked):
    """A guard is read by the own-tasks supervisor alone, so without it there is nothing
    to keep one; and a size that is no number bounds nothing. Either is refused with
    the usage's exit before the command starts."""
    marker = tmp_path / "started"
    done = subprocess.run([str(CAP_RUN), *asked, "--timeout", "60", "--", "sh", "-c",
                            f"touch {marker}; exit 7"], capture_output=True, text=True, timeout=120)
    assert (done.returncode, marker.exists()) == (2, False), done.stderr[-500:]
    if asked[0] == "--own-tasks":  # refused by the supervisor itself, which says so at the end of its line
        assert done.stderr.splitlines() == [f"cap_own_tasks: a guard's size must be a number; {cap.NOTHING_STARTED}"]


@pytest.mark.parametrize("args, why", [
    pytest.param(["--own-tasks", "64", "--cpu-cores", "nan", "--", "true"], "a guard's size must be a number",
                 id="a-guard-that-is-no-size"),
    pytest.param(["--own-tasks", "64", "--unknown"], "unexpected argument '--unknown'", id="an-argument-that-is-no-option"),
    pytest.param(["--own-tasks", "64"], "the command to run is missing, or the budget of its tasks is no positive number",
                 id="no-command"),
    pytest.param([], "the command to run is missing, or the budget of its tasks is no positive number", id="no-budget"),
])
def test_the_supervisor_refuses_in_one_line_that_ends_by_saying_nothing_is_started(capsys, monkeypatch, args, why):
    """Whoever runs a command under the supervisor and must not run a tree that was started a
    second time asks for this ending and for the code of a refusal before reading a command as one
    that was refused."""
    monkeypatch.setattr(sys, "argv", ["cap_own_tasks.py", *args])
    assert cap.main() == 2
    assert capsys.readouterr().err == f"cap_own_tasks: {why}; {cap.NOTHING_STARTED}\n"


def test_a_tree_that_was_started_and_ended_with_the_code_of_a_refusal_ends_with_the_line_of_what_it_took(tmp_path):
    """A tree that was started and ended with exit 2 without a line of its own is no command that
    was refused: the supervisor's line of what it took is the whole of the log and does not end as
    a refusal does."""
    done = subprocess.run([str(CAP_RUN), "--own-tasks", "64", "--max-written-gb", "1", "--timeout", "60", "--",
                           "sh", "-c", "exit 2"], capture_output=True, text=True, timeout=120)
    lines = done.stderr.splitlines()
    assert done.returncode == 2, done.stderr
    assert len(lines) == 1 and lines[0].startswith("cap-run.sh: own-tasks: the tree used up to"), done.stderr
    assert not lines[0].endswith(cap.NOTHING_STARTED), done.stderr


def test_a_refusal_a_nested_launch_writes_after_the_line_of_what_the_tree_took_makes_no_refusal_of_the_tree(tmp_path):
    """A launch nested in a tree may write its own refusal after the supervisor wrote the line of
    what the tree took: the tree was started, and ended with the code of a refusal. The log then
    ends with a line that ends as a refusal does, and is yet not the one line of a refused command."""
    late = f"( sleep 1; {CAP_RUN} --own-tasks 64 --cpu-cores none -- true ) & exit 2"
    done = subprocess.run([str(CAP_RUN), "--own-tasks", "64", "--max-written-gb", "1", "--timeout", "60", "--",
                           "sh", "-c", late], capture_output=True, text=True, timeout=120)
    lines = done.stderr.splitlines()
    assert done.returncode == 2, done.stderr
    assert len(lines) == 2 and lines[0].startswith("cap-run.sh: own-tasks: the tree used up to"), done.stderr
    assert lines[1] == f"cap_own_tasks: a guard's size must be a number; {cap.NOTHING_STARTED}", done.stderr


@pytest.mark.parametrize("guards, script, seconds, exit_code, short", [
    pytest.param((), "busy", "0.4", 0, False, id="its-own-end"),
    pytest.param(("--cpu-cores", "0.5"), "busy", "3", cap.GUARD_EXIT, False, id="past-its-bound-of-processors"),
    pytest.param(("--min-free-memory-gb", "100000000"), "sleeps", "5", cap.GUARD_EXIT, True, id="short-of-memory"),
])
def test_no_exit_of_the_run_leaves_a_process_or_a_limit_behind(tmp_path, monkeypatch, capsys, guards, script,
                                                               seconds, exit_code, short):
    """However a run ends — on its own or by a guard — none of its processes is left running, and
    the limit the run works under is set on the processes of its tree alone: not on the one who
    started the run, nor on a process that is not the run's."""
    for name, text in (("busy", BUSY), ("sleeps", SLEEPS), ("stranger", SLEEPS)):
        (tmp_path / f"{name}.py").write_text(text, encoding="utf-8")
    if short:
        monkeypatch.setattr(cap, "available_memory_gb", lambda *_: 0.0)
    held, limited = _hold_child(monkeypatch), _limited(monkeypatch)
    scan, last = _kept(cap.scan_procs)
    monkeypatch.setattr(cap, "scan_procs", scan)
    stranger = subprocess.Popen([sys.executable, str(tmp_path / "stranger.py"), "30"])
    try:
        code = _run(monkeypatch, *guards, "--", sys.executable, str(tmp_path / f"{script}.py"), seconds)
        err = capsys.readouterr().err
        assert (code, stranger.poll()) == (exit_code, None), err
        assert held[0].pid in limited, "the limit was set on no process of the tree"
        assert {os.getpid(), stranger.pid}.isdisjoint(limited), "the limit was set on a process that is not the run's"
        seen = {}
        for procs in last:
            seen.update(_as_seen(held[0].pid, procs))
        assert seen and not _outlived(seen), "a process of the tree outlived the run"
    finally:
        stranger.kill()
        stranger.wait(timeout=10)
