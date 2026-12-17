"""An idle profile consumes no polling CPU. Only the lock owner ever runs a collection."""
from __future__ import annotations

import fcntl
import json
import os
import resource
import select
import signal
import stat
import sys
import time

from ..locks import lock
from . import PERIOD, activity, db
from .collect import Budget, CPU_S, MIB, WALL_S, collect

MEMORY = 128 * MIB
LATE = 2 * PERIOD


class _Timeout(BaseException):
    """Unwind transactions, even through tolerant per-line decoders."""


def _expired(signum, frame):
    raise _Timeout("cpu" if signum == signal.SIGPROF else "wall")


def _limits():
    os.umask(0o077)
    try:
        os.nice(max(0, 15 - os.nice(0)))
    except OSError:
        pass
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    allowed = min(v for v in (MEMORY, soft, hard) if v != resource.RLIM_INFINITY)
    resource.setrlimit(resource.RLIMIT_AS, (allowed, allowed))


def tick(initialize=False):
    """One bounded run with space to checkpoint before the process timers intervene."""
    budget = Budget(cpu_s=CPU_S - 0.35, wall_s=WALL_S - 3)
    old_cpu = signal.signal(signal.SIGPROF, _expired)
    old_wall = signal.signal(signal.SIGALRM, _expired)
    try:
        signal.setitimer(signal.ITIMER_PROF, CPU_S - 0.1)
        signal.setitimer(signal.ITIMER_REAL, WALL_S - 0.5)
        return collect(initialize=initialize, budget=budget)
    except _Timeout as exc:
        return {**budget.summary(), "limit": str(exc), "interrupted": True}
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGPROF, old_cpu)
        signal.signal(signal.SIGALRM, old_wall)


def _last(root):
    try:
        data = json.loads((root / "worker.json").read_bytes())
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def _save(root, state):
    tmp = root / ".worker.tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(state, out, sort_keys=True)
    os.replace(tmp, root / "worker.json")


def _busy(root):
    with lock(root / "worker.lock") as free:
        return not free


def status():
    result = db.status()
    root = db.root()
    enabled = activity.enabled()
    running = _busy(db.private_dir()) if root.exists() else False
    state = _last(root)
    result.update(enabled=enabled, running=running, worker=state, period_s=PERIOD)
    now = time.time()
    warnings = []
    if enabled and not running:
        warnings.append("worker_absent")
    if state.get("error"):
        warnings.append("last_run_failed")
    if enabled and now - state.get("started", now) > LATE:
        warnings.append("worker_late")
    recent = result.get("recent", [])
    queue = result.get("queue") or {}
    oldest = queue.get("oldest")
    result["lag_s"] = round(max(0, now - oldest), 2) if oldest else 0
    if len(recent) >= 3:
        samples = [v.get("queue", {}) for v in recent[:3]]
        if (all(s.get("oldest") and row["started"] - s["oldest"] >= LATE
                for s, row in zip(samples[:2], recent[:2]))
                and samples[0]["bytes"] > samples[1]["bytes"] > samples[2]["bytes"]):
            warnings.append("overdue_queue_growing")
    result["warnings"] = warnings
    return result


def enable():
    from .wake import ensure_running
    if not activity.allowed():
        raise ValueError("meter blocked by environment")
    root = db.private_dir()
    switch = root / "enabled"
    os.close(os.open(switch, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600))
    if not activity.enabled():
        raise ValueError("invalid meter marker")
    return {"enabled": True, "started": ensure_running(), "period_s": PERIOD}


def disable():
    root = db.private_dir()
    (root / "enabled").unlink(missing_ok=True)
    # Wake the sleeper without relying on a pid, which could already have been reused.
    try:
        fd = os.open(root / "notify", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if stat.S_ISFIFO(os.fstat(fd).st_mode):
                os.write(fd, b".")
        finally:
            os.close(fd)
    except OSError:
        pass
    return {"enabled": False, "finishing": _busy(root)}


def _serve(root, notify):
    last = _last(root)
    delay = min(PERIOD, max(0, last.get("started", 0) + PERIOD - time.time()))
    due = time.monotonic() + delay
    while activity.enabled():
        wait = due - time.monotonic()
        if wait > 0:
            if select.select([notify], [], [], wait)[0]:
                os.read(notify, 4096)
            continue
        due = time.monotonic() + PERIOD
        state = {"started": time.time(), "pid": os.getpid()}
        _save(root, state)
        try:
            state["result"] = tick(initialize=True)
        except Exception as exc:
            state["error"] = type(exc).__name__
        state["finished"] = time.time()
        _save(root, state)


def main(fd):
    _limits()
    root = db.private_dir()
    if not os.path.samestat(os.fstat(fd), (root / "worker.lock").lstat()):
        raise ValueError("worker descriptor belongs to another profile")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.set_inheritable(fd, False)
    path = root / "notify"
    try:
        os.mkfifo(path, 0o600)
    except FileExistsError:
        if not stat.S_ISFIFO(path.lstat().st_mode):
            raise ValueError("invalid meter wake pipe")
    notify = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        _serve(root, notify)
    finally:
        os.close(notify)
        os.close(fd)


if __name__ == "__main__":
    main(int(sys.argv[1]))
