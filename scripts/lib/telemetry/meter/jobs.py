"""Normalize completion records. The same suite can surface in the journal and a Git record."""
from __future__ import annotations

import hashlib
import json

from . import activity
from .ingest import label, number, stamp

TEXT = ("session", "engine", "task", "epoch", "kind", "name", "node", "outcome")
NUMBERS = ("duration_s", "cpu_s", "own_cpu_s", "rss_mib", "child_rss_mib", "wait_s",
           "slots", "disk_mib", "build_s", "ran", "reused", "saved_test_s", "predicted", "discrepancies")


def record(conn, obj, stats):
    key = label(obj.get("run_id") or obj.get("id"))
    ts = number(obj.get("ts_ms"))
    if not key or ts is None or obj.get("kind") not in ("suite", "command", "pytest", "check", "end"):
        stats["invalid"] += 1
        return
    row = (key, ts, *(label(obj.get(k)) for k in TEXT), *(number(obj.get(k)) for k in NUMBERS))
    placeholders = ",".join("?" for _ in row)
    cur = conn.execute(f"INSERT OR IGNORE INTO jobs VALUES({placeholders})", row)
    stats["jobs"] += cur.rowcount


def suite(conn, raw, stats):
    try:
        job = json.loads(raw)
        started = job.get("timeout_started_at")
        sha = job.get("sandbox_core_sha") or job.get("candidate_sha") or job.get("tip_sha")
        if not started or not sha:
            return
        result = job.get("results") or {}
        duration = number(job.get("duration_s"))
        finish = stamp(job.get("ran_at")) or stamp(started)
        if not finish:
            return
        record(conn, dict(run_id=activity.suite_id(sha, started), ts_ms=finish, kind="suite",
                          name="pytest", outcome=str(job.get("pytest_exit")), duration_s=duration,
                          cpu_s=job.get("cpu_s"), wait_s=job.get("slot_wait_s"), slots=job.get("slots_held"),
                          disk_mib=job.get("peak_disk_mb"), build_s=job.get("build_s"),
                          ran=result.get("ran"), reused=result.get("reused"),
                          saved_test_s=result.get("reused_test_s")), stats)
    except (ValueError, AttributeError, TypeError, RecursionError, OverflowError):
        stats["invalid"] += 1


def opencode(conn, obj, raw, ts, stats):
    """The integration has already priced and combined the root and its native subagents."""
    if obj.get("host") != "opencode" or "root_cost_usd" not in obj:
        return
    tokens = obj.get("tokens") or {}
    models = obj.get("models")
    model = label(models[0]) if isinstance(models, list) and len(models) == 1 else None
    if not isinstance(tokens, dict):
        tokens = {}
    counts = [number(tokens.get(k)) for k in ("input", "output", "cache_read", "cache_write", "reasoning")]
    cur = conn.execute("INSERT OR IGNORE INTO host_usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
        hashlib.sha256(raw).hexdigest(), ts, label(obj.get("root_session_id") or obj.get("session")),
        label(obj.get("task_id")), "root", model, *counts, number(obj.get("root_cost_usd"))))
    stats["opencode"] += cur.rowcount
