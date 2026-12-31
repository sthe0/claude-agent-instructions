#!/usr/bin/env python3
"""Machine-wide limit on concurrent pytest-xdist workers: a queue of runs, each holding N slots.

Difficulty removed: every suite run fanned out one worker per CPU, so two or three concurrent
runs (a landing gate, a reviewer's run, an interactive session's) oversubscribed the machine
and each other's timeouts expired. A run now takes worker slots before it fans out and waits
in a queue when they are taken.

A slot is an ``flock`` on ``slot-<i>`` in a directory at a fixed per-user path (config key
``test-slots-dir``; never derived from HOME or TMPDIR, which the suite gate redirects for its
sandbox). Slots are held by open file descriptors, so the kernel frees them when the holder
dies. Each waiting request announces itself with a locked ticket. The queue lock
serializes the choice of owner and the grant. Earlier clients use the same lock
and slots. Only a check with a hard deadline can borrow the last idle slot.

A process started inside a run that already holds slots never acquires again: the run says so
in ``CORE_TEST_SLOTS_HELD``, and an ancestor holding a slot (seen in /proc/locks) counts too,
for a nested pytest whose environment was scrubbed. Without that a run could wait on slots
its own process tree holds. The ancestor lookup is Linux-only (/proc/locks, /proc/<pid>/stat);
where /proc/locks is absent only the environment variable is consulted.

A run waits at most ``test-slots-max-wait-s`` for its slots, then ``acquire`` raises
``SlotWaitExpired`` naming the holders; while it waits it reports them every minute. A launcher
that waited in vain started no command: it ends with the code of a run that was not started, 2,
and prints the one report of such a run as its whole standard output. ``run --all`` ends the
same way whenever its command got no process, and gives the slots back on every way out: the
slots did not come free in time, could not be taken, or the command could not be started. A
command that was started and whose end could not be read also ends the launcher with 2, but
then the launcher prints no report: that run was started, and is started no second time.
Started inside a process tree that already holds test slots, ``run --all`` takes none a second
time: its command runs only when that tree holds as many slots as the pool has and no other
process holds one, and is not started otherwise.

  test_slots.py held [--dir DIR] [--json]
      Print who holds which slot (from /proc/locks). Read-only; exit 0.
  test_slots.py run --all [--dir DIR] [--max-wait S] -- <cmd...>
      Run <cmd> holding every slot of the directory, so other runs queue behind it
      instead of racing it. Exit 2 when its command was not started, with the reason, or
      when the command ran and its end could not be read. Started inside a run that holds
      slots already, it takes none again: the command runs only when that run holds the whole
      pool and no other process holds a slot.
  test_slots.py pytest -- -n auto scripts/tests
      Use this checkout's slot budget for pytest in the current directory, including old trees.
  test_slots.py run --slots 2 -- python3 older-controller.py
      Reserve CPU before importing another checkout. The command must honor the granted share.
  test_slots.py pytest --short-timeout-s 30 -- -n0 scripts/tests/test_example.py
      Reserve one slot for a bounded check, including while a larger request is blocked.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import dataclasses
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

TOTAL_KEY = "test-slots-total"
PER_RUN_KEY = "test-slots-per-run"
DIR_KEY = "test-slots-dir"
MAX_WAIT_KEY = "test-slots-max-wait-s"
DEFAULT_DIR = "/tmp/core-test-slots-<uid>"  # config.md: test-slots-dir
DEFAULT_MAX_WAIT_S = 14400  # config.md: test-slots-max-wait-s
WAIT_REPORT_S = 60.0
AUTO_REDUCE_AFTER_S = 300.0
AUTO_REDUCE_TWO_AFTER_S = 600.0

HELD_ENV = "CORE_TEST_SLOTS_HELD"
OWNER_ENV = "CORE_TEST_OWNER"
DIR_ENV = "CORE_TEST_SLOTS_DIR"
WAIT_PROBE_ENV = "CORE_VERIFY_WAIT_PROBE"
SLOT_PREFIX = "slot-"
QUEUE_FILE = "queue"
SHORT_LEASE = "short-lease"
SHORT_MAX_S = 30
POLL_S = 0.25
PROC_LOCKS = "/proc/locks"
SAMPLE_INTERVAL_S = 15
SAMPLE_EXPIRY_S = 120
STEAL_THRESHOLD = 0.10

ACQUIRED, INHERITED = "acquired", "inherited"


@dataclass(frozen=True)
class Limits:
    total: int
    per_run: int
    directory: Path
    max_wait_s: int = DEFAULT_MAX_WAIT_S
    auto_cpus: int = field(default=0, compare=False)
    auto_share: bool = field(default=False, compare=False)


class SlotWaitExpired(Exception):
    """No slots came free within the wait limit; ``holders`` are (slot, pid) at expiry."""

    def __init__(self, waited_s: float, holders: list[tuple[str, int]]):
        pids = ", ".join(str(p) for p in sorted({pid for _, pid in holders})) or "-"
        super().__init__(f"no test slots came free within {waited_s:.0f} s (held by pid {pids})")
        self.waited_s = waited_s
        self.holders = holders


def _positive(raw: str | None, default: int) -> int:
    try:
        value = int(raw or "")
    except ValueError:
        return default
    return value if value > 0 else default


def _cgroup_cpus(proc: Path = Path("/proc/self")) -> int | None:
    """Tightest visible CPU quota, including parents of the process's v1 or v2 group."""
    try:
        groups = (proc / "cgroup").read_text(errors="replace").splitlines()
        mounts = (proc / "mountinfo").read_text(errors="replace").splitlines()
    except OSError:
        return None
    member = {}
    for row in groups:
        fields = row.split(":", 2)
        if len(fields) != 3 or not fields[2].startswith("/") or ".." in Path(fields[2]).parts:
            continue
        if not fields[1]:
            member["cgroup2"] = Path(fields[2])
        elif "cpu" in fields[1].split(","):
            member["cgroup"] = Path(fields[2])
    quotas = []
    for row in mounts:
        left, _, right = row.partition(" - ")
        fields, fs = left.split(), right.split()
        if len(fields) < 5 or len(fs) < 3 or fs[0] not in member:
            continue
        if fs[0] == "cgroup" and "cpu" not in fs[2].split(","):
            continue
        root, mount = (Path(s.replace(r"\040", " ")) for s in fields[3:5])
        group = member[fs[0]]
        # A container can see '/' in /proc/self/cgroup with the host subdirectory
        # recorded as the mount root. Never walk above that mount.
        relative = group.relative_to(root) if group.is_relative_to(root) else group.relative_to("/")
        directory = mount / relative
        while True:
            try:
                if fs[0] == "cgroup2":
                    quota, period = (directory / "cpu.max").read_text().split()
                else:
                    quota = (directory / "cpu.cfs_quota_us").read_text()
                    period = (directory / "cpu.cfs_period_us").read_text()
                if int(quota) > 0 and int(period) > 0:
                    quotas.append(max(1, int(quota) // int(period)))
            except (OSError, ValueError):
                pass  # unlimited ("max"), absent controller or unreadable level
            if directory == mount:
                break
            directory = directory.parent
    return min(quotas, default=None)


def available_cpus() -> int:
    """Count CPUs usable by this run, rechecking affinity and the quota on every call."""
    counts = [getattr(os, "process_cpu_count", os.cpu_count)(), _cgroup_cpus()]
    try:
        counts.append(len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        pass
    return min((count for count in counts if count and count > 0), default=1)


def configured(config_path: str | Path | None = None, env: dict[str, str] | None = None) -> Limits:
    """Resolve auto or missing limits against this process's CPUs. Positive overrides still fit."""
    environ = os.environ if env is None else env
    scripts = str(Path(__file__).resolve().parents[1])
    if scripts not in sys.path:
        sys.path.append(scripts)
    try:
        from agentctl.config import parse_config_md

        rows = parse_config_md(Path(config_path) if config_path else None)
    except (ImportError, OSError):
        rows = {}
    return limits_from_rows(rows, environ)


def limits_from_rows(rows: dict, environ: dict) -> Limits:
    """Apply the CPU budget without loading any modules from a candidate checkout."""
    raw_dir = environ.get(DIR_ENV) or rows.get(DIR_KEY) or DEFAULT_DIR
    cpus = available_cpus()
    total = min(cpus, _positive(rows.get(TOTAL_KEY), max(1, 2 * cpus // 3)))
    per_run = min(total, _positive(rows.get(PER_RUN_KEY), max(1, cpus // 3)))
    return Limits(
        total=total,
        per_run=per_run,
        directory=Path(raw_dir.replace("<uid>", str(os.getuid()))),
        max_wait_s=_positive(rows.get(MAX_WAIT_KEY), DEFAULT_MAX_WAIT_S),
        auto_cpus=0 if _positive(rows.get(TOTAL_KEY), 0) else cpus,
        auto_share=not _positive(rows.get(PER_RUN_KEY), 0),
    )


# ── who holds what ────────────────────────────────────────────────────────

def _file_key(st: os.stat_result) -> tuple[int, int, int]:
    return os.major(st.st_dev), os.minor(st.st_dev), st.st_ino


def _lock_table(path: str = PROC_LOCKS) -> list[tuple[int, tuple[int, int, int]]]:
    """(pid, (major, minor, inode)) of every granted FLOCK in /proc/locks; waiters (``->``) excluded."""
    try:
        text = Path(path).read_text(encoding="ascii", errors="replace")
    except OSError:
        return []
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[1] == "->" or fields[1] != "FLOCK":
            continue
        dev = fields[5].split(":")
        try:
            rows.append((int(fields[4]), (int(dev[0], 16), int(dev[1], 16), int(dev[2]))))
        except (ValueError, IndexError):
            continue
    return rows


def _slot_files(directory: Path) -> dict[tuple[int, int, int], str]:
    found = {}
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return found
    for entry in entries:
        if entry.name.startswith(SLOT_PREFIX):
            try:
                found[_file_key(entry.stat(follow_symlinks=False))] = entry.name
            except OSError:
                continue
    return found


def _live_pids_with_open(key: tuple[int, int, int]) -> set[int]:
    """Pids of this user's processes that have the file ``key`` open (a scan of /proc/*/fd)."""
    uid, found = os.getuid(), set()
    try:
        proc_entries = [e for e in os.scandir("/proc") if e.name.isdigit()]
    except OSError:
        return found
    for entry in proc_entries:
        try:
            if entry.stat().st_uid != uid:
                continue
            # Closed at the match: a listing left open is warned of where it is dropped, and the
            # telemetry tests run with a warning as an error.
            with os.scandir(f"{entry.path}/fd") as opened:
                for fd in opened:
                    if _file_key(os.stat(fd.path)) == key:
                        found.add(int(entry.name))
                        break
        except OSError:
            continue
    return found


STABLE_READS_MAX = 5


def _slot_locks(files: dict[tuple[int, int, int], str], locks_path: str) -> set[tuple[int, tuple[int, int, int]]]:
    """The granted locks on ``files``, from reads of /proc/locks repeated until two agree.

    /proc/locks is the whole machine's table, served page by page: when another process takes
    or drops a lock between two pages, one read can skip a row that was there all along. Two
    consecutive reads that agree are taken as the table; past STABLE_READS_MAX reads the union
    of all of them is used, so a held slot is never reported free.
    """
    seen, previous = set(), None
    for _ in range(STABLE_READS_MAX):
        current = {(pid, key) for pid, key in _lock_table(locks_path) if key in files}
        if current == previous:
            return current
        seen |= current
        previous = current
    return seen


def _holder_pids(directory: str | Path, locks_path: str) -> dict[str, set[int]]:
    """Slot file name -> pids holding it.

    /proc/locks names the process that took an flock. A child that inherited the descriptor
    (``pass_fds``) keeps the lock after that process dies, so a taker that is gone is replaced
    by the live processes that have the slot file open; when none is found the dead pid stays.
    """
    files = _slot_files(Path(directory))
    taker = {files[key]: (pid, key) for pid, key in sorted(_slot_locks(files, locks_path))}
    holders = {}
    for name, (pid, key) in taker.items():
        holders[name] = {pid} if os.path.exists(f"/proc/{pid}") else (_live_pids_with_open(key) or {pid})
    return holders


def held(directory: str | Path, locks_path: str = PROC_LOCKS) -> list[tuple[str, int]]:
    """(slot file name, holder pid) for every held slot in ``directory``, one row per slot, sorted by name.

    /proc/locks is read in several syscalls, so a lock passed from one holder to the next
    between two reads can appear twice; the pid reported for such a slot is arbitrary.
    """
    return sorted((name, min(pids)) for name, pids in _holder_pids(directory, locks_path).items())


def _parent(pid: int) -> int:
    try:
        stat_line = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
        return int(stat_line.rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def _ancestors(pid: int) -> set[int]:
    found = set()
    pid = _parent(pid)
    while pid > 1 and pid not in found:
        found.add(pid)
        pid = _parent(pid)
    return found


def inherited(directory: str | Path, env: dict[str, str] | None = None, pid: int | None = None,
              locks_path: str = PROC_LOCKS) -> int | None:
    """The slot count this process already runs under, or None when it must acquire its own.

    ``CORE_TEST_SLOTS_HELD`` (set by a run for its process tree) wins; else, on Linux, the
    number of slots held by this process's ancestors. Without ``locks_path`` the environment
    variable is the only source.
    """
    environ = os.environ if env is None else env
    if environ.get(HELD_ENV):
        return _positive(environ.get(HELD_ENV), 1)
    if not os.path.exists(locks_path):
        return None
    ancestors = _ancestors(os.getpid() if pid is None else pid)
    count = sum(1 for pids in _holder_pids(directory, locks_path).values() if pids & ancestors)
    return count or None


def _held_in_tree(directory: str | Path, locks_path: str = PROC_LOCKS) -> tuple[int, int]:
    """Slots of ``directory`` held by this process's ancestors and by any other process, locks
    above a smaller checkout's limit among them: a directory can serve two limits."""
    ancestors = _ancestors(os.getpid())
    mine = others = 0
    for pids in _holder_pids(directory, locks_path).values():
        if pids & ancestors:
            mine += 1
        else:
            others += 1
    return mine, others


# ── acquisition ───────────────────────────────────────────────────────────

def _private_dir(directory: Path) -> Path:
    """Create the slot dir 0700, and refuse one that is a symlink or belongs to another user."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(directory)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(f"slot directory {directory} is not a directory owned by uid {os.getuid()}")
    return directory


def _open_lock_file(path: Path) -> int:
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def _try_lock(fd: int) -> bool:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _occupied(directory: Path) -> collections.Counter:
    """Count locks by owner, including locks above a smaller checkout's limit.

    Probe by flock to see locks outside this process's PID namespace. A released slot can only add
    capacity during the scan. Empty files from past runs count for nothing.
    """
    occupied = collections.Counter()
    with os.scandir(directory) as entries:
        for entry in entries:
            if not (entry.name.startswith(SLOT_PREFIX) and entry.name[len(SLOT_PREFIX):].isdigit()):
                continue
            fd = _open_lock_file(Path(entry.path))
            try:
                if not _try_lock(fd):
                    # The PID stays on line one for older observers. Legacy
                    # reservations count even when there is no owner tag.
                    lines = os.pread(fd, 96, 0).splitlines()
                    owner = lines[1].decode("ascii", "ignore") if len(lines) > 1 else ""
                    occupied[owner] += 1
            finally:
                os.close(fd)
    return occupied


def _available(directory: Path, total: int) -> int:
    return max(0, total - sum(_occupied(directory).values()))


def owner_id(env=None) -> str:
    """Keep the same task together across processes without exposing session IDs."""
    env = os.environ if env is None else env
    hosts = ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID")
    if env.get("AGENTCTL_RUNTIME_HOST") == "opencode":
        hosts = hosts[::-1]
    for key in (OWNER_ENV, *hosts, "AGENTCTL_OWN_SESSION", "CODEX_THREAD_ID", "OPENCODE_SESSION_ID", "TMUX_PANE"):
        if env.get(key):
            identity = (key, env[key])
            break
    else:
        try:
            identity = ("cwd", os.getcwd())
        except OSError:
            identity = ("sid", str(os.getsid(0)))
    return hashlib.sha256(os.fsencode("\0".join(identity))).hexdigest()[:16]


@dataclass(frozen=True, order=True)
class _Request:
    start_us: int
    nonce: str
    pid: int
    owner: str
    want: int
    total: int
    kind: str


_TICKET = re.compile(r"wait-v1-(\d+)-([0-9a-f]{16})-(\d+)-([0-9a-f]{16})-(\d+)-(\d+)-(normal|auto|short|exclusive)")


@contextlib.contextmanager
def _waiting(directory: Path, owner: str, want: int, total: int, kind: str):
    """Publish a locked inode. A killed waiter loses its place by closing the fd."""
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".enter-")
    path = Path(tmp)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        ticket = _Request(int(time.monotonic() * 1_000_000), os.urandom(8).hex(), os.getpid(), owner, want, total, kind)
        name = "wait-v1-" + "-".join(map(str, dataclasses.astuple(ticket)))
        path = path.rename(directory / name)
        yield ticket
    finally:
        try:
            path.unlink(missing_ok=True)
        finally:
            os.close(fd)


def _pending(directory: Path, *, prune: bool = False) -> list[_Request]:
    waiting = []
    with os.scandir(directory) as entries:
        for entry in entries:
            match = _TICKET.fullmatch(entry.name)
            if not match or not entry.is_file(follow_symlinks=False):
                continue
            try:
                fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                continue
            try:
                # Only the queue owner removes abandoned tickets. A concurrent
                # probe on a dead ticket can delay pruning by one poll.
                if _try_lock(fd):
                    if prune:
                        Path(entry.path).unlink(missing_ok=True)
                    continue
                start, nonce, pid, owner, want, total, kind = match.groups()
                waiting.append(_Request(int(start), nonce, int(pid), owner, int(want), int(total), kind))
            finally:
                os.close(fd)
    return sorted(waiting)


def _next(waiting: list[_Request], occupied: collections.Counter, state: dict) -> _Request:
    """Allow one turn for a neighbour and one bounded check per head, never across an exclusive."""
    first = waiting[0]
    if first.kind in ("exclusive", "short"):
        return first
    protected = first.nonce == state.get("protected")
    other = None
    for task in waiting[1:]:
        if task.kind == "exclusive":
            break
        if task.kind == "short":
            if task.total == first.total and first.nonce != state.get("short_for"):
                return task
            continue
        if protected or task.owner == first.owner or other is not None:
            continue
        if occupied[task.owner] < occupied[first.owner] or (
                state.get("last") == first.owner and occupied[task.owner] == occupied[first.owner]):
            other = task
    return other or first


def _cpu_ticks() -> tuple[int, int] | None:
    try:
        with open("/proc/stat", "rb") as stream:
            values = list(map(int, stream.readline().split()[1:9]))
        return sum(values), values[7]
    except (OSError, ValueError, IndexError):
        return None


def _steal(samples: list, now: float) -> float:
    """Require two consecutive intervals under pressure, ignoring stale or reset counters."""
    if len(samples) != 3 or not 0 <= now - samples[-1][0] <= SAMPLE_EXPIRY_S:
        return 0.0
    rates = []
    for (t, total, lost), (u, end, stolen) in zip(samples, samples[1:]):
        if not (SAMPLE_INTERVAL_S <= u - t <= SAMPLE_EXPIRY_S and end > total
                and 0 <= stolen - lost <= end - total):
            return 0.0
        rates.append((stolen - lost) / (end - total))
    return min(rates)


def _state(fd: int) -> dict:
    try:
        data = json.loads(os.pread(fd, 1024, 0) or b"{}")
        samples = data.get("samples", [])
        if isinstance(samples, list) and len(samples) <= 3 and all(
                isinstance(s, list) and len(s) == 3 and
                all(type(n) in (float, int) and 0 <= n < 2**80 for n in s) for s in samples):
            return data
    except (ValueError, AttributeError, OSError):
        pass
    return {}


def _save(fd: int, state: dict) -> None:
    # These are advisory hints. Actual capacity is determined only by live locks.
    try:
        raw = json.dumps(state, separators=(",", ":")).encode()
        if os.pwrite(fd, raw, 0) == len(raw):
            os.ftruncate(fd, len(raw))
    except OSError:
        pass


def _pressure(fd: int, state: dict, now: float) -> float:
    """One sample per interval under the queue lock, with no background process."""
    samples = state.get("samples", [])
    if samples and not 0 <= now - samples[-1][0] <= SAMPLE_EXPIRY_S:
        samples = []
    if not samples or now - samples[-1][0] >= SAMPLE_INTERVAL_S:
        ticks = _cpu_ticks()
        samples = [*samples[-2:], [now, *ticks]] if ticks else []
        state["samples"] = samples
        _save(fd, state)
    return _steal(samples, now)


def _budget(limits: Limits, steal: float) -> tuple[int, int]:
    if not limits.auto_cpus or steal < STEAL_THRESHOLD:
        return limits.total, limits.per_run
    # Leave an explicit reservation intact. For auto scale both fractions
    # together, with a floor at half of the CPU count visible to this process.
    cpus = max(1, int(limits.auto_cpus * (1 - min(steal, 0.5))))
    total = max(1, min(limits.total, 2 * cpus // 3))
    share = max(1, min(limits.per_run, cpus // 3)) if limits.auto_share else limits.per_run
    return total, min(share, total)


def _close_all(fds) -> "OSError | None":
    """Close each descriptor of ``fds``, whatever came of the one before it. The first that did
    not close is returned; a descriptor that stays open holds its slot until the process ends."""
    failed = None
    for fd in fds:
        try:
            os.close(fd)
        except OSError as error:
            failed = failed or error
    return failed


@dataclass
class Holder:
    """Slots held by this process until ``release`` (or the process's death)."""
    count: int
    source: str
    queued_at: float
    acquired_at: float
    slots: tuple[str, ...] = ()
    _fds: list[int] = field(default_factory=list, repr=False)

    @property
    def wait_s(self) -> float:
        return max(0.0, self.acquired_at - self.queued_at)

    @property
    def fds(self) -> tuple[int, ...]:
        """The slot descriptors, to hand to a child (``pass_fds``) that must keep the slots if this process dies."""
        return tuple(self._fds)

    def release_spares(self) -> None:
        """Once the workers have exited, keep one slot for serial work owned by this process."""
        if self.source != ACQUIRED or len(self._fds) <= 1:
            return
        while len(self._fds) > 1:
            os.close(self._fds.pop())
        self.slots = self.slots[:1]
        self.count = 1

    def release(self) -> None:
        """Close every slot. A descriptor that does not close is raised at the end, after the
        others are closed: one left open is no reason to hold the rest."""
        fds, self._fds = self._fds, []
        failed = _close_all(fds)
        if failed is not None:
            raise failed

    def __enter__(self) -> "Holder":
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def share(want: int, limits: Limits) -> int:
    """The slots a run asking for ``want`` takes: at least one, at most its per-run share."""
    return max(1, min(want, limits.per_run, limits.total))


@contextlib.contextmanager
def pool_workers(want: int):
    """Reserve workers for CPU-heavy test pools. An xdist worker owns just one slot."""
    if want <= 1 or os.environ.get("PYTEST_XDIST_WORKER") or os.environ.get(HELD_ENV):
        yield 1
        return
    limits = configured()
    with acquire(want, limits=limits, adaptive=True) as holder:
        # A scrubbed subprocess may still have an ancestor sharing its reservation.
        yield holder.count if holder.source == ACQUIRED else 1


def report_slot_wait(seconds: float) -> None:
    """Best-effort elapsed time for an enclosing check, including launchers and old worktrees.

    The limiter is also shipped in a standalone wheel. Keep the sender independent
    of the checkout and never import a candidate's telemetry code during startup.
    """
    token = os.environ.get(WAIT_PROBE_ENV)
    if not token or len(token) != 32 or not token.isalnum():
        return
    try:
        import socket
        end = time.monotonic()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
            sender.setblocking(False)
            sender.sendto(json.dumps([end - seconds, end]).encode(), "\0core-check-" + token)
    except Exception:
        pass


@contextlib.contextmanager
def _offer_last(directory: Path, total: int):
    """Advertise one idle slot only while the queue owner sleeps between capacity probes."""
    fd = None
    try:
        # No writes or new files in a pool that has never requested a short run.
        if (directory / SHORT_LEASE).exists():
            fd = _open_lock_file(directory / f"short-window-{total}")
            _try_lock(fd)  # a concurrent probe may cost one polling interval
    except OSError:
        pass  # the optional offer must never prevent an ordinary reservation
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)


def _borrow_last(directory: Path, total: int, lease: int) -> tuple[str, int] | None:
    """One borrower across all budgets. A different budget or a legacy owner never matches."""
    if not _try_lock(lease):
        return None
    window = None
    keep = False
    try:
        window = _open_lock_file(directory / f"short-window-{total}")
        # A file alone means nothing. Check a live offer on both sides of
        # taking a real slot. Recheck capacity in case another run exited.
        if _try_lock(window) or _available(directory, total) != 1:
            return None
        for i in range(total):
            name = f"{SLOT_PREFIX}{i}"
            fd = _open_lock_file(directory / name)
            try:
                if _try_lock(fd):
                    keep = _available(directory, total) == 0 and not _try_lock(window)
                    return (name, fd) if keep else None
            finally:
                if not keep:
                    os.close(fd)
    finally:
        if window is not None:
            os.close(window)
        if not keep:
            fcntl.flock(lease, fcntl.LOCK_UN)
    return None


class _Wait:
    """The deadline of one acquisition and its periodic report of the holders."""

    def __init__(self, directory: Path, max_wait_s: float, poll_s: float, on_wait, report_s: float):
        self.directory, self.poll_s, self.on_wait, self.report_s = directory, poll_s, on_wait, report_s
        self.started = time.monotonic()
        self.deadline = self.started + max_wait_s
        self.next_report: float | None = None

    def tick(self) -> None:
        """One poll interval of waiting: report when due, raise past the deadline, then sleep."""
        now = time.monotonic()
        if now >= self.deadline:
            report_slot_wait(now - self.started)
            raise SlotWaitExpired(now - self.started, held(self.directory))
        if self.on_wait is not None and (self.next_report is None or now >= self.next_report):
            self.on_wait(held(self.directory))
            self.next_report = now + self.report_s
        time.sleep(self.poll_s)


def _take(directory: Path, total: int, count: int) -> list[tuple[str, int]]:
    """Reserve a whole grant. Never wait with a partial allocation."""
    taken = []
    try:
        for i in range(total):
            name = f"{SLOT_PREFIX}{i}"
            fd = _open_lock_file(directory / name)
            try:
                if _try_lock(fd):
                    taken.append((name, fd))
                    fd = None
            finally:
                if fd is not None:
                    os.close(fd)
            if len(taken) == count:
                result, taken = taken, []
                return result
        return []
    finally:
        _close_all(fd for _, fd in taken)


def _grant(ticket: _Request, limits: Limits, busy: int, loss: float, waited: float,
           contended: bool = False) -> tuple[int, bool]:
    """Return a possible grant and whether an older short client can borrow one slot."""
    total, per_run = _budget(limits, loss)
    if ticket.kind == "exclusive":
        total = limits.total
    want = min(ticket.want, per_run) if ticket.kind == "auto" else ticket.want
    # A fixed request can still run by itself if the effective budget shrank.
    free = max(total, want) - busy
    if free >= want:
        # Leave one worker immediately available to a short check under
        # cross-session contention. With no backlog the whole pool is usable.
        if (contended and busy and ticket.kind == "auto" and limits.auto_cpus and limits.auto_share
                and free == want and want >= 3):
            return want - 1, False
        return want, False
    if ticket.kind == "auto" and want >= 4:
        if ((free == want - 1 and waited >= AUTO_REDUCE_AFTER_S)
                or (free == want - 2 and waited >= AUTO_REDUCE_TWO_AFTER_S)):
            return free, False
    offer = free == 1 and want >= 3 and ticket.kind != "exclusive" and total == limits.total
    return 0, offer


def _dispatch(directory: Path, queue_fd: int, limits: Limits, ticket: _Request,
              wait: _Wait, lease: int | None) -> list[tuple[str, int]]:
    """One scheduler polls capacity. Others sleep until the selected owner changes."""
    locked = False
    while True:
        if not locked:
            if not _try_lock(queue_fd):
                # Only older queue owners without a ticket need the window protocol.
                if ticket.kind == "short" and len(_pending(directory)) == 1:
                    borrowed = _borrow_last(directory, limits.total, lease)
                    if borrowed:
                        return [borrowed]
                wait.tick()
                continue
            locked = True
            state = _state(queue_fd)
        waiting = _pending(directory, prune=True)
        if ticket not in waiting:
            raise OSError("test slot queue ticket disappeared")
        occupied = _occupied(directory)
        now = time.monotonic()
        loss = _pressure(queue_fd, state, now) if limits.auto_cpus else 0.0
        if _next(waiting, occupied, state) != ticket:
            fcntl.flock(queue_fd, fcntl.LOCK_UN)
            locked = False
            wait.tick()
            continue
        contended = any(t.owner != ticket.owner and t.kind != "exclusive" for t in waiting)
        count, offer = _grant(ticket, limits, sum(occupied.values()), loss, now - wait.started, contended)
        if count:
            taken = _take(directory, limits.total, count)
            if taken:
                skipped = waiting[0].nonce if ticket != waiting[0] else None
                state.update(last=ticket.owner, protected=skipped,
                             short_for=skipped if ticket.kind == "short" else None)
                _save(queue_fd, state)
                return taken
        with _offer_last(directory, limits.total) if offer else contextlib.nullcontext():
            wait.tick()


def acquire(want: int, *, limits: Limits | None = None, poll_s: float = POLL_S,
            on_wait=None, report_s: float = WAIT_REPORT_S, clock=time.time,
            exclusive: bool = False, adaptive: bool = False, _short_lease: int | None = None) -> Holder:
    """Hold ``min(want, per_run, total)`` slots, waiting in the queue until they are free.

    An automatic runner can use a smaller grant under sustained CPU steal,
    to leave a slot for a bounded check or after a prolonged wait.
    A process that already runs under slots (``inherited``) gets a holder of that count that
    holds nothing. ``on_wait`` is called with the current holders when the run starts to wait
    and every ``report_s`` after; past ``limits.max_wait_s`` it raises ``SlotWaitExpired``.
    With ``exclusive`` the run takes every slot of the directory — ``min(want, total)``
    past the per-run share cap — so other runs queue behind it instead of racing it.
    """
    limits = limits or configured()
    queued_at = clock()
    already = inherited(limits.directory)
    if already is not None:
        return Holder(already, INHERITED, queued_at, queued_at)
    want = max(1, min(want, limits.total)) if exclusive else share(want, limits)
    directory = _private_dir(limits.directory)
    owner = owner_id()
    kind = ("exclusive" if exclusive else "short" if _short_lease is not None and want == 1
            else "auto" if adaptive else "normal")
    wait = _Wait(directory, limits.max_wait_s, poll_s, on_wait, report_s)
    taken = []
    queue_fd = _open_lock_file(directory / QUEUE_FILE)
    try:
        with _waiting(directory, owner, want, limits.total, kind) as ticket:
            taken = _dispatch(directory, queue_fd, limits, ticket, wait, _short_lease)
            for _, fd in taken:
                os.ftruncate(fd, 0)
                os.write(fd, f"{os.getpid()}\n{owner}\n".encode())
        holder = Holder(len(taken), ACQUIRED, queued_at, clock(),
                        tuple(name for name, _ in taken), [fd for _, fd in taken])
    except BaseException as error:
        # Every descriptor is closed, whatever came of the one before it, and the error that
        # stopped the acquisition is the one raised.
        failed = _close_all([queue_fd, *(fd for _, fd in taken)])
        if failed is not None:
            error.add_note(f"a descriptor of the slots could not be closed: {failed}")
        raise
    try:
        os.close(queue_fd)
    except OSError:
        # The descriptor of the queue file stays with this process to its end; the slots do not.
        _close_all(holder.fds)
        raise
    # Only a new reservation reports. A nested pytest may inherit the same
    # reservation from this module's run/pytest CLI or from an outer controller.
    report_slot_wait(holder.wait_s)
    return holder


def describe_wait(want: int, limits: Limits, holders: list[tuple[str, int]],
                   exclusive: bool = False) -> str:
    waiting = max(1, min(want, limits.total)) if exclusive else share(want, limits)
    pids = sorted({pid for _, pid in holders})
    return (f"test slots: waiting for {waiting} of {limits.total} in {limits.directory} "
            f"({len(holders)} held by pid {', '.join(map(str, pids)) or '-'})")


# ── CLI ───────────────────────────────────────────────────────────────────

def _snapshot(directory: Path, limits: Limits) -> dict:
    """Best-effort observation. Never create or rewrite pool files."""
    now = time.monotonic()
    waiting, loss = [], 0.0
    try:
        waiting = _pending(directory)
        fd = os.open(directory / QUEUE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            loss = _steal(_state(fd).get("samples", []), now)
        finally:
            os.close(fd)
    except OSError:
        pass
    total, per_run = _budget(limits, loss)
    return {"effective_total": total, "effective_per_run": per_run, "steal_pct": round(loss * 100, 2),
            "waiting": [{"pid": t.pid, "owner": t.owner, "kind": t.kind, "slots": t.want,
                         "wait_s": round(max(0.0, now - t.start_us / 1e6), 2)} for t in waiting]}


def _holder_owner(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            owner = os.pread(fd, 96, 0).splitlines()[1].decode("ascii", "ignore")
            return owner if re.fullmatch(r"[a-f0-9]{16}", owner) else ""
        finally:
            os.close(fd)
    except (OSError, IndexError):
        return ""


def _cmd_held(args: argparse.Namespace) -> int:
    limits = configured()
    directory = Path(args.dir) if args.dir else limits.directory
    rows = held(directory)
    snapshot = _snapshot(directory, limits)
    if args.json:
        print(json.dumps({"dir": str(directory), "total": limits.total, "per_run": limits.per_run, "held": len(rows),
                          "holders": [{"slot": s, "pid": p, "owner": _holder_owner(directory / s)}
                                      for s, p in rows], **snapshot}))
        return 0
    print(f"{len(rows)} of {limits.total} slots held in {directory}")
    if snapshot["effective_total"] != limits.total:
        print(f"  effective {snapshot['effective_total']} slots, {snapshot['effective_per_run']} per auto run"
              f" (sustained CPU steal {snapshot['steal_pct']}%)")
    for slot, pid in rows:
        print(f"  {slot} pid {pid}")
    for task in snapshot["waiting"]:
        print(f"  waiting {task['wait_s']}s pid {task['pid']} owner {task['owner']} "
              f"{task['kind']} {task['slots']} slots")
    return 0


NOT_STARTED = "not_started"


def _not_started(why) -> int:
    """End of a launch that was not started: its command got no process, because no slot came
    free in time, the slots could not be taken, or the command could not be started. The launcher
    itself writes the one report of such a run where the command would have written its output,
    so that who runs the launcher reads there that the machine could not take the command and
    needs no line of the error stream for it."""
    print(str(why), file=sys.stderr)
    print(json.dumps({NOT_STARTED: str(why)}), flush=True)
    return 2


def _give_back(holder: Holder) -> None:
    """Release the slots of a run that is ending. A descriptor that stays open is named on the
    error stream: the process lets it go as it ends, and the code of the run is not changed."""
    try:
        holder.release()
    except OSError as error:
        print(f"the slots could not be given back: {error}", file=sys.stderr)


def _cmd_run(args: argparse.Namespace, limits: Limits) -> int:
    """Run the command holding every slot of the directory; other runs queue behind it. A run
    whose command got no process is one that was not started, and ends with the code and the one
    report of such a run; the slots it had taken are given back. A command that ran keeps its
    own exit code, whatever came of giving the slots back. Inside a tree that holds slots already
    nothing is taken a second time: the command runs only when that tree holds the whole pool
    and no other process holds a slot."""

    def on_wait(current):
        print(describe_wait(limits.total, limits, current, exclusive=True),
              file=sys.stderr, flush=True)

    try:
        holder = acquire(limits.total, limits=limits, exclusive=True, on_wait=on_wait)
    except SlotWaitExpired as expired:
        return _not_started(expired)
    except OSError as error:
        return _not_started(f"the slots could not be taken: {error}")
    if holder.source == INHERITED:
        # No second acquisition is made inside a tree that already holds slots. The command is
        # alone only when no other process holds a slot of the directory and that tree holds as
        # many as the pool has, whatever count the tree announced; else it is not started.
        mine, others = _held_in_tree(limits.directory)
        if others:
            return _not_started(f"the command cannot run alone: another process holds "
                                f"{others} test slot{'s' if others != 1 else ''} of this directory")
        if mine < limits.total:
            return _not_started(f"the command cannot run alone: the launcher is started inside "
                                f"a process tree that holds {mine} of the {limits.total} test slots "
                                f"(it announced {holder.count})")
    env = dict(os.environ)
    env[HELD_ENV] = str(holder.count)
    try:
        child = subprocess.Popen(args.argv, env=env, pass_fds=holder.fds)
    except OSError as error:
        _give_back(holder)
        return _not_started(f"the command could not be started: {error}")

    def forward(signum, _frame):
        try:
            child.send_signal(signum)
        except ProcessLookupError:
            pass

    previous = {sig: signal.signal(sig, forward) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        return child.wait()
    except OSError as error:
        # The command was started; whether it passed or failed could not be read. That is no
        # verdict on it and no run that was not started, so nothing is printed as a report.
        print(f"the command was started and its end could not be read: {error}", file=sys.stderr)
        return 2
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _give_back(holder)


def _run_dispatch(args: argparse.Namespace) -> int:
    """Serve the run subcommand: --all takes every slot through the exclusive path,
    anything else is the slot-aware controller."""
    limits = None
    if args.all or args.dir is not None or args.max_wait is not None:
        base = configured() if args.all else configured(Path(__file__).resolve().parents[2] / "config.md")
        limits = dataclasses.replace(base, directory=Path(args.dir) if args.dir is not None else base.directory,
                                     max_wait_s=args.max_wait if args.max_wait is not None else base.max_wait_s)
    if args.all:
        return _cmd_run(args, limits)
    return _launch(args.argv, args.slots, pytest=False, short_timeout_s=args.short_timeout_s, limits=limits)


def _launch(argv: list[str], requested: int | None, *, pytest: bool,
            short_timeout_s: int | None = None, limits: Limits | None = None) -> int:
    """Resolve the launcher's config before importing the target. Keep the locks through exec."""
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv and not pytest:
        raise SystemExit("test_slots.py run requires a command after --")
    scripts = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(scripts))
    limits = limits or configured(scripts.parent / "config.md")
    want = 1 if os.environ.get("PYTEST_XDIST_WORKER") else share(requested or limits.per_run, limits)
    adaptive = requested is None
    if pytest:
        want = _pytest_request(argv, want)
        adaptive = pytest_auto(argv, default=adaptive)
    with contextlib.ExitStack() as stack:
        lease = None
        if short_timeout_s is not None:
            timeout = shutil.which("timeout", path=os.defpath)
            if not timeout:
                raise SystemExit("short checks require the system timeout utility")
            want = 1
            lease = _open_lock_file(_private_dir(limits.directory) / SHORT_LEASE)
            stack.callback(os.close, lease)
        try:
            holder = stack.enter_context(acquire(
                want, limits=limits, _short_lease=lease, adaptive=adaptive,
                on_wait=lambda held: print(describe_wait(want, limits, held), file=sys.stderr, flush=True)))
        except SlotWaitExpired as expired:
            return _not_started(expired)
        n = min(holder.count, want)
        env = dict(os.environ, CORE_TEST_SLOTS_HELD=str(n), PYTEST_XDIST_AUTO_NUM_WORKERS=str(n))
        if pytest:
            if (importlib.util.find_spec("xdist") is not None and "no:xdist" not in argv
                    and (not env.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") or "xdist.plugin" in argv)):
                argv = [*argv, "--maxprocesses", str(n)]
            argv = [sys.executable, "-m", "pytest", *argv]
        if short_timeout_s is not None:
            # The supervisor keeps both locks through exec. Bound even a
            # TERM-resistant foreground process group, including one admitted normally.
            argv = [timeout, "--kill-after=1", "--", str(short_timeout_s - 1), *argv]
            os.set_inheritable(lease, True)
        for fd in holder.fds:
            os.set_inheritable(fd, True)
        os.execvpe(argv[0], argv, env)


def _worker_options(argv):
    for i, flag in enumerate(argv):
        if flag == "--":
            break
        if flag in ("-n", "--numprocesses", "--maxprocesses"):
            value = argv[i + 1] if i + 1 < len(argv) else ""
        elif flag.startswith(("--maxprocesses=", "--numprocesses=")):
            value = flag.partition("=")[2]
        elif flag.startswith("-n"):
            value = flag[2:]
        else:
            continue
        yield flag.startswith("--maxprocesses"), value


def pytest_auto(argv, *, default: bool) -> bool:
    """xdist expands -n auto to an integer before pytest_configure."""
    try:
        opts = shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    except ValueError:
        return False
    for maximum, value in _worker_options([*opts, *argv]):
        if not maximum:
            default = value in ("auto", "logical")
    return default


def _pytest_request(argv: list[str], want: int) -> int:
    for _, value in _worker_options(argv):
        if value.isascii() and value.isdigit():
            want = min(want, max(1, int(value)))
    return want


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="test_slots.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    show = sub.add_parser("held", help="print who holds which slot")
    show.add_argument("--dir", default=None, help="slot directory (default: config.md test-slots-dir)")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=_cmd_held)
    run = sub.add_parser("run",
                         help="run a slot-aware controller under this checkout's budget, or take every slot with --all")
    run.add_argument("--all", action="store_true",
                     help="take every slot of the directory for the duration of the command")
    run.add_argument("--slots", type=int, help="requested share, capped at this checkout's per-run limit")
    run.add_argument("--dir", default=None, help="slot directory (default: config.md test-slots-dir)")
    run.add_argument("--max-wait", type=int, default=None,
                     help="seconds to wait for the slots (default: config.md test-slots-max-wait-s)")
    run.add_argument("argv", nargs=argparse.REMAINDER, help="the command to run, after a bare --")
    run.set_defaults(func=_run_dispatch)
    pytest_cmd = sub.add_parser("pytest", help="run pytest here under this checkout's adaptive CPU budget")
    for command in (run, pytest_cmd):
        command.add_argument("--short-timeout-s", type=int,
                             help="single-slot foreground check, hard limit of 2 to 30 seconds including 1s TERM grace")
    pytest_cmd.add_argument("pytest_args", nargs=argparse.REMAINDER)
    pytest_cmd.set_defaults(func=lambda args: _launch(args.pytest_args, None, pytest=True,
                                                     short_timeout_s=args.short_timeout_s))
    args = parser.parse_args(argv)
    if args.command in ("run", "pytest") and args.short_timeout_s is not None:
        if not 2 <= args.short_timeout_s <= SHORT_MAX_S:
            parser.error("--short-timeout-s must be between 2 and 30")
        if args.command == "run" and (args.all or args.slots != 1):
            parser.error("run --short-timeout-s requires --slots 1")
    if args.command == "run":
        if args.all and args.slots is not None:
            parser.error("--all and --slots are mutually exclusive")
        if args.slots is not None and args.slots < 1:
            parser.error("--slots must be positive")
        if args.all:
            cmd = list(args.argv)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            if not cmd:
                parser.error("run: a command is required after --")
            args.argv = cmd
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
