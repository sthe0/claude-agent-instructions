"""One append at a command boundary. This module is safe to import from a hook."""
from __future__ import annotations

import hashlib
import json
import os
import resource
import sys
import time
import uuid
from datetime import datetime, timezone

from lib import config_root


def directory():
    return config_root.telemetry_dir() / "meter"


def allowed() -> bool:
    """Keep local overrides, tests and synthetic runs isolated."""
    if os.environ.get("AGENTCTL_METER", "").strip().lower() == "off":
        return False
    if any(os.environ.get(k) for k in ("PYTEST_CURRENT_TEST", "AGENT_TELEMETRY_TEST", "AGENTCTL_TELEMETRY_DB",
                                       "AGENTCTL_TELEMETRY_SPOOL", "AGENTCTL_TELEMETRY_SYNTHETIC")):
        return False
    return True


def enabled() -> bool:
    """Only an explicit opt-in in this profile."""
    if not allowed():
        return False
    try:
        root = directory()
        switch = root / "enabled"
        return (switch.is_file() and not switch.is_symlink() and not root.is_symlink()
                and root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077)
    except OSError:
        return False


def session():
    from lib.engine_session_binding import harness_session_id
    return harness_session_id() or os.environ.get("AGENTCTL_OWN_SESSION")


def emit(kind, **fields):
    """Emit only small whitelisted fields. Never expose a command, prompt, output or error text."""
    try:
        if not enabled():
            return
        now = datetime.now(timezone.utc)
        path = directory() / ("activity-" + now.strftime("%Y%m%d") + ".jsonl")
        row = dict(id=uuid.uuid4().hex, kind=kind, ts_ms=time.time_ns() // 1_000_000, **fields)
        raw = b"\n" + json.dumps(row, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(raw) > 4096:
            return
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
    except Exception:
        pass


def _usage():
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    unit = 1024**2 if sys.platform == "darwin" else 1024
    return (own.ru_utime + own.ru_stime, children.ru_utime + children.ru_stime,
            round(own.ru_maxrss / unit, 2), round(children.ru_maxrss / unit, 2))


def start():
    try:
        if enabled():
            return time.monotonic(), *_usage()[:2]
    except Exception:
        pass
    return None


def finish(mark, kind, **fields):
    if mark is None:
        return
    try:
        own, child, rss, child_rss = _usage()
        emit(kind, duration_s=round(time.monotonic() - mark[0], 4), cpu_s=round(own - mark[1] + child - mark[2], 5),
             own_cpu_s=round(own - mark[1], 5), rss_mib=rss, child_rss_mib=child_rss, **fields)
    except Exception:
        pass


def command(mark, args, harness, state, directive):
    if mark is None:
        return
    try:
        engine = getattr(args, "session", None)
        if not engine:
            return
        opened = args.command in ("start", "reset") and directive.ok and directive.action != "continue"
        epoch = (getattr(args, "continue_epoch", None) or uuid.uuid4().hex) if opened else None
        task = getattr(state, "task_id", None) if getattr(state, "session_id", None) == engine else None
        finish(mark, "command", name=args.command, session=harness or engine, engine=engine, task=task,
               epoch=epoch, node=directive.node, outcome="ok" if directive.ok else "failed")
    except Exception:
        pass


def verification(state, entry):
    try:
        if not enabled():
            return
        stats = entry.pytest_stats
        emit("check", session=session() or state.session_id, engine=state.session_id, task=state.task_id,
             name=entry.check_id, outcome=entry.decision, duration_s=round(entry.duration_s, 4),
             cpu_s=stats.get("cpu_s"), wait_s=stats.get("wait_s"), ran=stats.get("ran"),
             reused=stats.get("reused"), predicted=stats.get("predicted"), discrepancies=stats.get("discrepancies"))
    except Exception:
        pass


def suite_id(sha, started_at):
    return "suite-" + hashlib.sha256(f"{sha}/{started_at}".encode()).hexdigest()


def suite(run):
    try:
        if not enabled():
            return
        emit("suite", run_id=suite_id(run.sandbox_core_sha, run.timeout_started_at),
             session=session(), name="pytest", outcome="timeout" if run.timed_out else str(run.pytest_exit),
             duration_s=run.duration_s, cpu_s=run.cpu_s, child_rss_mib=_usage()[3],
             wait_s=run.slot_wait_s, slots=run.slots_held, disk_mib=run.peak_disk_mb,
             build_s=run.build_s, ran=len(run.ran_tests) if run.reuse_active else None,
             reused=len(run.reused), saved_test_s=run.reused_test_s)
    except Exception:
        pass
