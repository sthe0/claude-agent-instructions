"""Only persist identifiers, counters and timing. A message wins across files and passes."""
from __future__ import annotations

import hashlib
import json
import math

from lib.telemetry import phases, tokens


def label(value):
    return value[:256] if isinstance(value, str) and value else None


def number(value):
    if type(value) in (float, int) and 0 <= value < 2**62 and math.isfinite(value):
        return value
    return None


def stamp(value):
    return phases._ms(value)


def single_model(obj):
    models = obj.get("models")
    return label(models[0]) if isinstance(models, list) and len(models) == 1 else None


def _message(db, src, obj, offset, stats):
    if obj.get("type") != "assistant":
        return
    usage = tokens._usage(obj)
    if usage is None:
        if isinstance(obj.get("message"), dict) and obj["message"].get("usage"):
            stats["missing_message_id"] += 1
        return
    mid, model, counts = usage
    if not any(counts.values()):
        return
    if not all(number(v) is not None for v in counts.values()):
        raise ValueError("invalid usage")
    rank = tokens._line_rank(obj, src.owner, tokens.UNKNOWN_RANK, src.key, offset)
    values = (mid, rank[0], src.owner, "agent-tool" if src.kind == "subagent" else "root",
              label(model), counts["input_tokens"], counts["output_tokens"], counts["cache_read_tokens"],
              counts["cache_write_tokens"], *rank[1:])
    cursor = db.execute("""
        INSERT INTO usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(mid) DO UPDATE SET
          ts=excluded.ts, session=excluded.session, role=excluded.role, model=excluded.model,
          input=excluded.input, output=excluded.output, cache_read=excluded.cache_read,
          cache_write=excluded.cache_write, copy=excluded.copy, started=excluded.started,
          source=excluded.source, offset=excluded.offset
        WHERE (excluded.ts,excluded.copy,excluded.started,excluded.source,excluded.offset)
              < (usage.ts,usage.copy,usage.started,usage.source,usage.offset)
        """, values)
    stats["usage_lines"] += 1
    stats["winners"] += cursor.rowcount


def consume(db, src, raw, offset, now_ms, stats, active=None):
    if not raw.strip():
        return
    try:
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("not a JSON object")
        if obj.get("test") is True:
            stats["test_lines"] += 1
            return
        if active is not None and len(active) < 2048:
            owner = None
            if src.kind in ("gate", "decision", "activity"):
                owner = label(obj.get("session"))
            elif src.kind == "subagent":
                owner = src.owner
            if owner and owner != "unknown":
                active[owner] = now_ms / 1000
        ts = stamp(obj.get("ts")) if src.kind in ("spawn", "judge", "quality") else None
        if src.kind in ("activity", "quality"):
            from . import jobs
            if src.kind == "activity":
                jobs.record(db, obj, stats)
            else:
                jobs.opencode(db, obj, raw, ts or now_ms, stats)
            return
        if src.kind in ("transcript", "subagent"):
            _message(db, src, obj, offset, stats)
        elif src.kind == "spawn" and obj.get("event", "spawn") == "spawn":
            # Use the dispatch delta. The running session total includes earlier resumes.
            inserted = db.execute("INSERT OR IGNORE INTO spawns VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                hashlib.sha256(raw).hexdigest(), ts or now_ms, label(obj.get("session_id") or obj.get("spawner_session")),
                label(obj.get("child_session_id")), label(obj.get("task_id")), label(obj.get("kind")),
                number(obj.get("cost_usd")), number(obj.get("duration_ms")), label(obj.get("outcome_class")),
                single_model(obj), label(obj.get("host"))))
            stats["spawns"] += inserted.rowcount
        elif src.kind == "judge" and obj.get("kind") == "call":
            usage = obj.get("usage")
            if not isinstance(usage, dict):
                stats["judge_without_usage"] += 1
                return
            values = [int(usage.get(key) or 0) for key in ("input_tokens", "output_tokens",
                                                           "cache_read_input_tokens", "cache_creation_input_tokens")]
            if not all(number(v) is not None for v in values):
                raise ValueError("invalid judge usage")
            mid = "judge:" + hashlib.sha256(raw).hexdigest()
            inserted = db.execute("INSERT OR IGNORE INTO usage VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                  (mid, ts or now_ms, label(obj.get("source")), "judge", label(obj.get("model")),
                                   *values, 0, 0, src.key, offset))
            stats["judges"] += inserted.rowcount
        elif src.kind in ("gate", "decision"):
            stats[src.kind] += 1
            if src.kind == "decision" and obj.get("decision") == "silent":
                stats["silent"] += 1
    except (ValueError, TypeError, OverflowError, RecursionError, OSError):
        stats["invalid"] += 1
