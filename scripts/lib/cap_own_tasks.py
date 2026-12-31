#!/usr/bin/env python3
"""cap-run.sh --own-tasks: bound a command's own process tree, not the user's whole count.

Difficulty removed: cap-run.sh's count-based cap is the user's whole task count at start
plus a fixed headroom, so other sessions' later growth consumes the run's headroom and
decides its fate (the R2 landing failure: pytest died with ~1179 "can't start new thread"
while the gate's own tree was nowhere near its headroom). In --own-tasks mode the bound is
the started tree's own task count: every tick the soft RLIMIT_NPROC of each process in
the tree is re-set to (the user's other tasks now) + budget + SLACK, so the kernel keeps
the tree bounded at budget + SLACK while others grow, and the tree is killed if its own
count ever exceeds budget + SLACK.

RLIMIT_NPROC is checked at fork/clone against the real UID's whole task count, using the
forking process's own soft limit (kernel 5.4 counts per real UID; see
memory-global/leaves/fanout-trial-under-cap.md), so raising that soft limit as others grow
keeps the tree's own headroom constant. The supervisor never raises a hard limit, never a
soft limit already in force above it, and touches only PIDs in the tree it started. A
nested --own-tasks cap-run found in the tree is left to bound its own subtree: re-setting
those PIDs from above would raise the very bound the nested supervisor keeps tightening.
The nested subtree still counts toward this supervisor's own kill decision.

The soft limit is only re-derived every PERIOD_S: other tasks EXITTING within one tick
transiently widen the tree's bound by that drop until the next tick re-tightens it (the
tree is still killed at that tick if it grew past budget + SLACK). Other tasks growing
never widens it — the kernel refuses the tree's own forks at budget + SLACK as set.

Guards asked for with --cpu-cores, --min-free-memory-gb, --min-free-disk-gb, --max-read-gb
and --max-written-gb are read on the same ticks. The tree is ended when it uses more
processors on average than it may, when it has had more read from the storage or written to
it than it may, or when the machine has been short of memory or of disk for FLOOR_GRACE_S.
Such a tree is ended with GUARD_EXIT and a line that says why: that end is neither a limit
of time nor a fault of the tree that a test found. A measure the supervisor cannot take is
never read as ``enough``: the tree is ended once that has lasted FLOOR_GRACE_S too, and so
it is when the supervisor itself stops working. The guard holds nothing of the machine and
keeps its numbers in memory only, so every way out of the supervisor leaves nothing to give
back. A line by which the supervisor says that nothing was started ends as no other line of
its own does, so a command that was started is not read as one that was refused.

Where the kernel does not offer per-process limit adjustment, cap-run.sh keeps its
count-based cap instead of handing off here (norm: away from Linux, or without
resource.prlimit, the count-based cap stays).
"""
from __future__ import annotations

import math
import os
import re
import resource
import signal
import subprocess
import sys
import time

PERIOD_S = 0.5  # the tick norm: the supervisor never sleeps longer between re-sets
SLACK = 128     # the documented overshoot over the budget the bound allows
TREE_KILL_EXIT = 137  # 128 + SIGKILL: the tree was killed, not exited
KILL_GRACE_S = 10
GUARD_EXIT = 193  # above 128 + any signal: a guard ended the tree, not a signal or a limit of time
GUARD_PREFIX = "cap-run.sh: guard:"
NOTHING_STARTED = "nothing is started"  # how the line by which the supervisor says it started nothing ends
RATE_WINDOW_S = 5  # the span over which the tree's use of the processors is read
FLOOR_GRACE_S = 3  # how long the machine may stay short, or a measure stay untaken, before the tree is ended
TICKS_PER_SECOND = os.sysconf("SC_CLK_TCK")
GUARDS = {"--cpu-cores": "cpu_cores", "--min-free-memory-gb": "min_free_memory_gb",
          "--min-free-disk-gb": "min_free_disk_gb", "--max-read-gb": "max_read_gb",
          "--max-written-gb": "max_written_gb", "--guard-dir": "guard_dir"}


def _stat_fields(pid: int) -> "list[bytes] | None":
    """Fields of /proc/<pid>/stat after the closing paren of comm, each as the file has it,
    or None when the process is gone."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            stat = fh.read()
    except OSError:
        return None
    rparen = stat.rfind(b")")
    if rparen < 0:
        return None
    return stat[rparen + 2:].split()


def scan_procs() -> "tuple[dict[int, tuple[int, int, int, int]], int]":
    """({pid: (ppid, threads, processor ticks, time of start)} over this user's processes,
    this user's task count). A process's ticks are its own and those of the children it has
    waited for, so a child that lived and ended between two ticks is counted with the parent.
    The time of start counts the kernel's ticks since the machine started: together with the
    number of a process it tells whether a process seen before is the one seen now."""
    uid = os.getuid()
    procs: dict[int, tuple[int, int, int, int]] = {}
    total = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return procs, total
    for name in names:
        if not name.isdigit():
            continue
        try:
            if os.stat(f"/proc/{name}").st_uid != uid:
                continue
            fields = _stat_fields(int(name))
        except OSError:
            continue
        if fields is None or len(fields) < 20:
            continue
        own, waited = int(fields[11]) + int(fields[12]), int(fields[13]) + int(fields[14])
        procs[int(name)] = (int(fields[1]), int(fields[17]), own + waited, int(fields[19]))
        total += int(fields[17])
    return procs, total


def tree_pids(root: int, procs: "dict[int, tuple[int, int, int, int]]") -> set[int]:
    """PIDs of the whole tree rooted at root (root included while it lives)."""
    tree = {root}
    frontier = [root]
    while frontier:
        nxt = []
        for pid in frontier:
            for child, (ppid, *_) in procs.items():
                if ppid == pid and child not in tree:
                    tree.add(child)
                    nxt.append(child)
        frontier = nxt
    return tree


def nproc_limits(pid: int) -> tuple[int, int] | None:
    """(soft, hard) RLIMIT_NPROC of pid, or None when it is gone."""
    try:
        with open(f"/proc/{pid}/limits", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("Max processes"):
                    parts = line.split()
                    soft, hard = parts[2], parts[3]

                    def parse(value: str) -> int:
                        return resource.RLIM_INFINITY if value == "unlimited" else int(value)

                    return parse(soft), parse(hard)
    except (OSError, ValueError, IndexError):
        return None
    return None


def set_soft(pid: int, target: int) -> None:
    """Set pid's soft RLIMIT_NPROC to target, clamped to its own hard limit; skips gone pids."""
    limits = nproc_limits(pid)
    if limits is None:
        return
    _, hard = limits
    if hard != resource.RLIM_INFINITY:
        target = min(target, hard)
    try:
        resource.prlimit(pid, resource.RLIMIT_NPROC, (target, hard))
    except (OSError, OverflowError):
        pass  # the pid died or is not ours: never a reason to stop supervising


def own_tasks() -> int:
    """This supervisor's own task count (excluded from both the tree and the others)."""
    fields = _stat_fields(os.getpid())
    return int(fields[17]) if fields and len(fields) >= 18 else 1


def _is_own_tasks_supervisor(pid: int) -> bool:
    """True when pid runs this module: a nested --own-tasks cap that bounds its subtree."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return b"cap_own_tasks.py" in fh.read()
    except OSError:
        return False


def delegated_pids(tree: set[int], procs: "dict[int, tuple[int, int, int, int]]") -> set[int]:
    """Tree pids a nested own-tasks supervisor bounds itself; their soft limit must not
    be re-set from here, or the outer tick would raise the inner bound between the
    inner supervisor's own re-sets."""
    delegated: set[int] = set()
    for pid in tree:
        if pid in procs and _is_own_tasks_supervisor(pid):
            delegated |= tree_pids(pid, procs)
    return delegated


def _as_exit_code(returncode: int) -> int:
    """A child killed by a signal reports 128 + signal, not a negative number."""
    return 128 - returncode if returncode < 0 else returncode


def available_memory_gb() -> float:
    """Memory the machine can give before it runs short, in GiB; raises what the file raises."""
    with open("/proc/meminfo", encoding="ascii") as stream:
        fields = dict(re.findall(r"^(\w+):\s+(\d+) kB$", stream.read(), re.M))
    return int(fields["MemAvailable"]) / 2**20


def free_disk_gb(where: str) -> float:
    """Disk left for this user at ``where``, in GiB; raises what the filesystem answers."""
    stat = os.statvfs(where)
    return stat.f_bavail * stat.f_frsize / 1024**3


def _moved_bytes(pid: int) -> "tuple[int, int] | None":
    """(read, written): bytes the process made the storage move, or None when it cannot be read."""
    try:
        with open(f"/proc/{pid}/io", encoding="ascii") as stream:
            fields = dict(re.findall(r"^(read_bytes|write_bytes):\s+(\d+)$", stream.read(), re.M))
        return int(fields["read_bytes"]), int(fields["write_bytes"])
    except (OSError, ValueError, KeyError):
        return None


def _ended(pid: int) -> bool:
    """Whether the process has ended — waiting to be waited for, or gone altogether. It can
    move nothing more, and the count of what it moved cannot be read then: the kernel hands
    it to the parent's own count when the parent has waited for it."""
    fields = _stat_fields(pid)
    # Each field comes as the file has it, a run of bytes; an empty read is of no process.
    return not fields or fields[0] in (b"Z", b"X")


def _amount(gb: float) -> str:
    """A size for a guard's line: in GiB, in MiB while it is under one, in KiB under that."""
    if gb >= 1:
        return f"{gb:.1f} GiB"
    return f"{gb * 1024:.0f} MiB" if gb >= 1 / 1024 else f"{gb * 1024**2:.0f} KiB"


class Guard:
    """What the run may take from the machine while it lives, read on the supervisor's ticks.

    ``cpu_cores`` bounds the processors the tree uses, on average over ``RATE_WINDOW_S``.
    ``max_read_gb`` and ``max_written_gb`` bound the bytes the tree has had read from the
    storage and written to it. The two floors are what the machine keeps while the run goes
    on, in GiB. The tree's own use past a bound ends it at once. The machine being short of
    memory or of disk, or a measure the supervisor cannot take, ends it once that has lasted
    ``FLOOR_GRACE_S``: what could not be measured is never read as ``enough``. The tree's
    use is the sum over the processes seen on the tick: the kernel moves what a waited-for
    child used into its parent's own count, so that use is counted with the parent, and a
    kept count for a process since gone would count it twice."""

    def __init__(self, cpu_cores: "float | None" = None, min_free_memory_gb: "float | None" = None,
                 min_free_disk_gb: "float | None" = None, max_read_gb: "float | None" = None,
                 max_written_gb: "float | None" = None, guard_dir: "str | None" = None):
        self.cpu_cores, self.max_read_gb, self.max_written_gb = cpu_cores, max_read_gb, max_written_gb
        self.min_free_memory_gb, self.min_free_disk_gb = min_free_memory_gb, min_free_disk_gb
        self.guard_dir = guard_dir or "."
        self._marks: list[tuple[float, int]] = []  # (when, processor ticks the tree had used)
        self._short = 0  # ticks in a row with the machine short or a measure untaken
        self.unseen = self.io_unseen = False  # the tree's processes, or a process's bytes, not read
        self.rate = self.peak = self.used = 0
        self.read_bytes = self.write_bytes = self.read_peak = self.write_peak = self.unread = 0
        self.floor_unread = 0  # the readings of the machine's memory and disk that could not be taken

    def read(self, tree: set[int], procs: dict) -> None:
        """Count what the tree has used of the processors and made the storage move, over the
        processes seen on this tick. The rate is read once the window is full, so the first
        ticks of a run end it for nothing."""
        live = tree & procs.keys()
        self.unseen = not live
        now, self.used = time.monotonic(), sum(procs[pid][2] for pid in live)
        self._marks.append((now, self.used))
        if len(self._marks) > int(RATE_WINDOW_S / PERIOD_S):
            first = self._marks.pop(0)
            self.rate = max(0.0, (self.used - first[1]) / (now - first[0]) / TICKS_PER_SECOND)
            self.peak = max(self.peak, self.rate)
        moved = {pid: _moved_bytes(pid) for pid in live}
        # A process that has ended and is not yet waited for, or is no more, moves nothing
        # more and cannot be asked what it moved: that is not a reading that failed.
        failed = {pid for pid, value in moved.items() if value is None and not _ended(pid)}
        self.unread += len(failed)
        self.io_unseen = bool(failed)
        self.read_bytes = sum(value[0] for value in moved.values() if value is not None)
        self.write_bytes = sum(value[1] for value in moved.values() if value is not None)
        self.read_peak = max(self.read_peak, self.read_bytes)
        self.write_peak = max(self.write_peak, self.write_bytes)

    def _lack(self) -> "str | None":
        """What the machine is short of on this tick, or what could not be measured, or None."""
        if self.unseen:
            return "the processes of the tree cannot be seen"
        if self.io_unseen:
            return "the bytes a process of the tree makes the storage move cannot be read"
        floors = ((self.min_free_memory_gb, available_memory_gb, "memory"),
                  (self.min_free_disk_gb, lambda: free_disk_gb(self.guard_dir), "disk"))
        for floor, read, what in floors:
            if floor is None:
                continue
            try:
                had = read()
            except (OSError, ValueError, KeyError) as error:
                self.floor_unread += 1
                return f"how much {what} is free cannot be read: {error}"
            if had < floor:
                return f"{had:.1f} GiB of {what} is free where the run needs {floor:g} GiB"
        return None

    def ended(self) -> "str | None":
        """Why the tree is ended on this tick, or None while the run may go on."""
        own = None
        if self.cpu_cores is not None and self.rate > self.cpu_cores:
            own = (f"the tree used {self.rate:.1f} processors on average over the last "
                   f"{RATE_WINDOW_S} seconds where it may use {self.cpu_cores:g}")
        elif self.max_read_gb is not None and self.read_bytes / 1024**3 > self.max_read_gb:
            own = (f"the tree had {_amount(self.read_bytes / 1024**3)} read from the storage "
                   f"where it may read {_amount(self.max_read_gb)}")
        elif self.max_written_gb is not None and self.write_bytes / 1024**3 > self.max_written_gb:
            own = (f"the tree wrote {_amount(self.write_bytes / 1024**3)} to the storage "
                   f"where it may write {_amount(self.max_written_gb)}")
        if own is not None:
            return own
        lack = self._lack()
        self._short = self._short + 1 if lack else 0
        return lack if self._short * PERIOD_S >= FLOOR_GRACE_S else None

    def report(self) -> None:
        """Say what the tree took, for the log of the run."""
        print(f"cap-run.sh: own-tasks: the tree used up to {self.peak:.1f} processors on average "
              f"and {self.used / TICKS_PER_SECOND:.1f} processor seconds; its processes seen "
              f"together had at most {_amount(self.read_peak / 1024**3)} read from the storage "
              f"and {_amount(self.write_peak / 1024**3)} written to it; "
              f"{self.unread} reading(s) of what a process moved failed and "
              f"{self.floor_unread} of the floors", file=sys.stderr, flush=True)


def _kill_tree(child: subprocess.Popen, known: "dict[int, int] | None" = None) -> None:
    """End the tree the child roots and wait for the leader's own end. The tree is read again
    at kill time. ``known`` is the tree as the supervisor last saw it, each process with the
    time it started: one of those is signalled only while it still shows that time, so the
    number of a process that ended and was given to another is never signalled. Nothing is
    signalled for a child already reaped: its PID may be another's now, and a tree outlives
    its leader only by leaving it."""
    if child.poll() is not None:
        return
    try:
        pids = tree_pids(child.pid, scan_procs()[0])
    except Exception:  # noqa: BLE001 - unreadable now, the tree is still to be ended
        pids = {child.pid}  # the leader: not reaped, so its number is still its own
    pids |= {pid for pid, started in (known or {}).items() if _same_process(pid, started)}
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    child.wait()


def _same_process(pid: int, started: int) -> bool:
    """Whether pid is still the process that started at ``started``. The number of a process
    says nothing on its own once that process may have ended and its number been given
    to another; unreadable now is read as not the same."""
    try:
        fields = _stat_fields(pid)
        return len(fields) >= 20 and int(fields[19]) == started
    except (TypeError, ValueError):
        return False


def supervise(child: subprocess.Popen, budget: int, guard: "Guard | None" = None) -> int:
    """Keep the tree bounded while it lives; the child's exit code, TREE_KILL_EXIT when the tree
    passed its budget of tasks, or GUARD_EXIT when a guard ended it. A supervisor that
    cannot go on watching ends the tree rather than leave it to run on its own."""
    known: "list[dict[int, int]]" = [{}]  # the tree as the supervisor last saw it
    try:
        return _watch(child, budget, guard, known)
    except Exception as error:  # noqa: BLE001 - what broke matters less than the tree it watched
        alive = child.poll() is None
        try:
            _kill_tree(child, known[0])
        except Exception:  # noqa: BLE001 - the leader's end is the least that can be had
            child.kill()
            child.wait()
        try:
            print(f"{GUARD_PREFIX} the supervisor failed: {error!r}", file=sys.stderr, flush=True)
        except OSError:
            pass  # what failed may be the very stream that would say so; the tree was ended first
        return GUARD_EXIT if alive else _as_exit_code(child.returncode)


def _watch(child: subprocess.Popen, budget: int, guard: "Guard | None",
           known: "list[dict[int, int]]") -> int:
    """The supervisor's loop, from the child's start to its end. The tree as last seen, each
    process with the time it started, is kept in ``known`` for whoever ends the tree."""
    while True:
        if child.poll() is not None:
            if guard is not None:
                guard.report()
            return _as_exit_code(child.returncode)
        procs, total = scan_procs()
        tree = tree_pids(child.pid, procs)
        seen = {pid: procs[pid][3] for pid in tree if pid in procs}
        # What an earlier tick saw and this one shows nowhere is kept while it is still the
        # same process: a scan that could read nothing of /proc does not erase the tree as
        # last seen. A process the scan shows outside the tree has left it and is let go.
        kept = {pid: started for pid, started in known[0].items()
                if pid not in seen and pid not in procs and _same_process(pid, started)}
        known[0] = {**kept, **seen}
        tree_tasks = sum(procs[pid][1] for pid in tree if pid in procs)
        mine = own_tasks()
        others = max(total - tree_tasks - mine, 0)
        soft, _ = resource.getrlimit(resource.RLIMIT_NPROC)
        # The soft limit already in force (a nested cap-run's bound) is the ceiling.
        target = others + budget + SLACK
        if soft != resource.RLIM_INFINITY:
            target = min(target, soft)
        for pid in tree - delegated_pids(tree, procs):
            set_soft(pid, target)
        passed = None
        if guard is not None:
            guard.read(tree, procs)
            passed = guard.ended()
            if passed is not None:
                guard.report()
                print(f"{GUARD_PREFIX} {passed}", file=sys.stderr, flush=True)
        if tree_tasks > budget + SLACK:
            print(f"cap-run.sh: own-tasks {budget}: the tree reached {tree_tasks} tasks "
                  f"(budget + slack {budget + SLACK}); killing the tree", file=sys.stderr, flush=True)
            _kill_tree(child, known[0])
            return TREE_KILL_EXIT
        if passed is not None:
            _kill_tree(child, known[0])
            return GUARD_EXIT
        time.sleep(PERIOD_S)


def initial_soft(budget: int) -> int:
    """The soft limit the child starts with: others now + budget + slack, nested-clamped."""
    _, total = scan_procs()
    others = max(total - own_tasks(), 0)
    soft, _ = resource.getrlimit(resource.RLIMIT_NPROC)
    target = others + budget + SLACK
    if soft != resource.RLIM_INFINITY:
        target = min(target, soft)
    return target


def _guard(asked: dict[str, str]) -> "Guard | None":
    """The guards as asked, each size a finite number of processors or of GiB, not below
    zero; None asks for none. What is not such a number raises ValueError: a value that
    is no number, or one without an end, can bound nothing."""
    if not asked:
        return None
    sizes: dict[str, object] = {}
    for name, value in asked.items():
        if name == "guard_dir":
            sizes[name] = value
            continue
        size = float(value)  # ValueError: not a number
        if not math.isfinite(size) or size < 0:
            raise ValueError(f"{name} is {value!r}")
        sizes[name] = size
    return Guard(**sizes)


def _refused(why: str) -> int:
    """The exit of a refusal, having said why nothing was started. Every line by which the supervisor
    says that it started nothing ends as this one does: a reader asks for that ending and for the
    code of a refusal before it reads a command as one that was not started."""
    print(f"cap_own_tasks: {why}; {NOTHING_STARTED}", file=sys.stderr, flush=True)
    return 2


def main() -> int:
    args = sys.argv[1:]
    budget = secs = None
    guards: dict[str, str] = {}
    cmd: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "--own-tasks" and i + 1 < len(args):
            budget = int(args[i + 1])
            i += 2
        elif args[i] in GUARDS and i + 1 < len(args):
            guards[GUARDS[args[i]]] = args[i + 1]
            i += 2
        elif args[i] == "--timeout" and i + 1 < len(args):
            secs = int(args[i + 1])
            i += 2
        elif args[i] == "--":
            cmd = args[i + 1:]
            break
        else:
            return _refused(f"unexpected argument {args[i]!r}")
    if not cmd or budget is None or budget <= 0:
        return _refused("the command to run is missing, or the budget of its tasks is no positive number")
    try:
        guard = _guard(guards)
    except ValueError:
        return _refused("a guard's size must be a number")
    if secs is None:
        secs = 3600

    target = initial_soft(budget)
    env = dict(os.environ)
    # CAP_RUN_NPROC is the start snapshot; the supervisor keeps moving the soft limit
    # after it. CAP_RUN_OWN_TASKS marks a run capped in --own-tasks mode so a consumer
    # keying on "my soft limit equals CAP_RUN_NPROC" (the count-mode contract) still
    # knows it is capped when the two no longer match.
    env["CAP_RUN_NPROC"] = str(target)
    env["CAP_RUN_OWN_TASKS"] = str(budget)

    def child_limits() -> None:
        # target is already clamped to the supervisor's own soft limit, which cannot
        # exceed the hard limit the child inherits, so no second clamp is needed.
        _, hard = resource.getrlimit(resource.RLIMIT_NPROC)
        resource.setrlimit(resource.RLIMIT_NPROC, (target, hard))

    # The same wall-clock contract as cap-run.sh's timeout leg, and --foreground so a
    # group kill from a supervising runner reaches the whole tree.
    if _have_timeout():
        argv = ["timeout", "--foreground", "-k", str(KILL_GRACE_S), str(secs), *cmd]
    else:
        print("cap_own_tasks: 'timeout' not found; running without a time limit", file=sys.stderr)
        argv = cmd
    child = subprocess.Popen(argv, preexec_fn=child_limits, env=env)
    return supervise(child, budget, guard)


def _have_timeout() -> bool:
    from shutil import which
    return which("timeout") is not None


if __name__ == "__main__":
    sys.exit(main())
