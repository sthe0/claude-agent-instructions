"""One append at a command boundary. This module is safe to import from a hook."""
from __future__ import annotations

import contextlib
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
        if kind in ("pytest", "suite"):
            from lib.test_slots import owner_id
            fields["slot_owner"] = owner_id()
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


def _read_waits(sock, start, end, timings):
    spans = []
    for _ in range(64):
        try:
            raw = sock.recv(128)
        except BlockingIOError:
            break
        try:
            left, right = json.loads(raw)
            if start - 1 <= left <= right <= end and right >= start:
                spans.append((max(start, left), right))
        except (ValueError, TypeError):
            continue
    if spans:
        # Two controllers can wait at the same time. Count the union once.
        cursor, total = start, 0.0
        for left, right in sorted(spans):
            total += max(0.0, right - max(cursor, left))
            cursor = max(cursor, right)
        timings.update(slot_wait_s=round(total, 6), slot_samples=len(spans))


@contextlib.contextmanager
def watch_check(timings):
    """One private Linux datagram address per shell. No files, reader thread or polling.

    Nested wrappers usually close inherited descriptors. They pass the random
    address through the environment instead. Missing samples stay unknown.
    """
    sock = env = None
    try:
        if sys.platform == "linux" and enabled():
            import socket
            from lib.test_slots import WAIT_PROBE_ENV

            token = uuid.uuid4().hex
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.setblocking(False)
            sock.bind("\0core-check-" + token)
            env = {**os.environ, WAIT_PROBE_ENV: token}
    except Exception:
        pass
    start = time.monotonic()
    try:
        yield env
    finally:
        end = time.monotonic()
        timings["shell_s"] = round(end - start, 6)
        if sock is not None:
            with contextlib.suppress(Exception):
                with sock:
                    _read_waits(sock, start, end, timings)


def _reuse_fields(group, misses, mode="", fallback=""):
    """Keep unknown labels, exception names and arbitrary command data out of the signal."""
    fields = {}
    if isinstance(group, str) and len(group) == 24 and all(c in "0123456789abcdef" for c in group):
        fields["reuse_group"] = group
    if isinstance(misses, dict):
        counts = {k: v for k, v in misses.items() if k in ("mandatory", "no_candidate", "unmatched_key", "executed_hit")
                  and type(v) is int and v > 0}
        if counts:
            fields["reuse_misses"] = counts
    if fallback:
        known = ("dirty", "blocked", "isolation_unavailable", "changed_while_waiting", "incomplete_or_changed",
                 "disabled", "environment", "unsupported_command", "different_repository", "negative_control",
                 "not_cacheable", "identity_unavailable", "data_shadow", "nonzero_expected")
        fields["reuse_status"] = fallback if fallback in known else "other"
    elif mode in ("isolated", "shadow"):
        fields["reuse_status"] = mode
    return fields


def verification(state, entry):
    try:
        if not enabled():
            return
        stats = entry.pytest_stats
        timing = getattr(entry, "timings", {})
        emit("check", session=session() or state.session_id, engine=state.session_id, task=state.task_id,
             name=entry.check_id, outcome=entry.decision, duration_s=round(entry.duration_s, 4),
             cpu_s=stats.get("cpu_s"), wait_s=timing.get("slot_wait_s"), ran=stats.get("ran"),
             schedule_s=timing.get("schedule_s"), execution_s=timing.get("execution_s"),
             cache_s=timing.get("cache_s"), reuse_lock_s=timing.get("reuse_lock_s"),
             reused=stats.get("reused"), predicted=stats.get("predicted"), discrepancies=stats.get("discrepancies"),
             **_reuse_fields(stats.get("reuse_group"), stats.get("reuse_misses"), stats.get("mode"), stats.get("fallback")))
    except Exception:
        pass


def suite_id(sha, started_at):
    return "suite-" + hashlib.sha256(f"{sha}/{started_at}".encode()).hexdigest()


def suite(run, *, purpose="external", reuse_requested=None):
    try:
        if not enabled():
            return
        sha = run.sandbox_core_sha
        revision = sha if len(sha) in (40, 64) and all(c in "0123456789abcdef" for c in sha) else None
        if purpose not in ("candidate", "baseline", "rerun", "verify", "midtask", "selection", "control"):
            purpose = "external"
        emit("suite", run_id=suite_id(run.sandbox_core_sha, run.timeout_started_at),
             revision=revision, purpose=purpose, reuse_requested=reuse_requested is True,
             session=session(), name="pytest", outcome="timeout" if run.timed_out else str(run.pytest_exit),
             duration_s=run.duration_s, cpu_s=run.cpu_s, child_rss_mib=_usage()[3],
             wait_s=run.slot_wait_s, slots=run.slots_held, disk_mib=run.peak_disk_mb,
             disk_sample_incomplete=getattr(run, "disk_sample_incomplete", False),
             build_s=run.build_s, ran=len(run.ran_tests) if run.reuse_active else None,
             reused=len(run.reused), saved_test_s=run.reused_test_s,
             **_reuse_fields(getattr(run, "reuse_group", ""), getattr(run, "reuse_misses", None)))
    except Exception:
        pass
