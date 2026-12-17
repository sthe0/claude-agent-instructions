"""Read the counter database on demand. No scan of transcripts or the event archive."""
from __future__ import annotations

import hashlib
import json
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from functools import lru_cache

from lib import opencode_cost, transcript_cost
from lib.telemetry import phases
from . import db

UNKNOWN = "unknown"
DIMENSIONS = ("model", "task", "phase", "role", "route")
TOKENS = ("input", "output", "cache_read", "cache_write")


def _timeline(conn):
    # Resolve at report time. A delayed command or spawn fixes earlier usage
    # without replaying that usage or rewriting a winning message.
    @lru_cache(maxsize=256)
    def points(session):
        times, values = [], []
        task = epoch = None
        for row in conn.execute("""
            SELECT ts, task, epoch, node, kind FROM jobs
            WHERE (session=? OR engine=?) AND kind IN ('command','end') ORDER BY ts, rowid
            """, (session, session)):
            if row["kind"] == "end":
                task = epoch = None
            elif row["epoch"] or (row["task"] and row["task"] != task):
                task, epoch = row["task"], row["epoch"]
            times.append(row["ts"])
            values.append((task, epoch, phases.NODE_PHASE.get(row["node"], phases.OTHER)))
        return times, values

    def lookup(session, ts):
        times, values = points(session)
        i = bisect_right(times, ts) - 1
        return values[i] if i >= 0 else (None, None, phases.OTHER)
    return lookup


def _dispatches(conn):
    @lru_cache(maxsize=512)
    def fetch(child):
        return list(conn.execute("SELECT task, cost, ts, duration_ms FROM spawns WHERE child=? ORDER BY ts",
                                 (child,))) if child else []

    def match(child, ts):
        rows = fetch(child)
        if not rows:
            return None
        # The dispatch ledger timestamps completion to the second. Resolve
        # resumed children by their intervals, leaving ambiguous resets open.
        exact = [r for r in rows if r["duration_ms"] is not None
                 and r["ts"] - r["duration_ms"] - 1000 <= ts <= r["ts"] + 1000]
        if len(exact) == 1:
            return exact[0]
        return rows[0] if len(rows) == 1 and rows[0]["duration_ms"] is None else None
    return match


def _totals(counter):
    result = dict(counter)
    n = counter["input"] + counter["cache_read"] + counter["cache_write"]
    result["cache_read_share"] = round(counter["cache_read"] / n, 5) if n else None
    result["reported_usd"] = round(counter["reported_usd"], 8) if counter["reported"] else None
    result["estimated_usd"] = round(counter["estimated_usd"], 8) if counter["priced"] else None
    return result


def _resources(conn, start, end):
    rows = conn.execute("""
        SELECT kind, name, outcome, count(*) AS runs, sum(duration_s) AS duration_s,
               sum(cpu_s) AS cpu_s, sum(own_cpu_s) AS own_cpu_s, sum(wait_s) AS wait_s,
               max(rss_mib) AS peak_process_mib, max(child_rss_mib) AS peak_child_mib,
               max(slots) AS max_slots, max(disk_mib) AS peak_disk_mib, sum(build_s) AS build_s,
               sum(ran) AS ran, sum(reused) AS reused, sum(saved_test_s) AS saved_test_s,
               sum(predicted) AS predicted, sum(discrepancies) AS discrepancies
        FROM jobs WHERE ts BETWEEN ? AND ? GROUP BY kind,name,outcome ORDER BY cpu_s DESC,kind,name,outcome
        """, (start, end))
    result = []
    for row in rows:
        rec = {k: round(v, 5) if isinstance(v, float) else v for k, v in dict(row).items() if v is not None}
        result.append(rec)
    return result


def _spend(conn, start, end, prices, limit):
    total = Counter()
    groups = {k: defaultdict(Counter) for k in DIMENSIONS}
    point = _timeline(conn)
    dispatch = _dispatches(conn)

    def add(model, task, phase, role, route, amounts):
        if not task:
            amounts["unbound"] += 1
        total.update(amounts)
        for dim, key in zip(DIMENSIONS, (model, task, phase, role, route)):
            groups[dim][key or UNKNOWN].update(amounts)

    for row in conn.execute("SELECT * FROM usage WHERE ts BETWEEN ? AND ?", (start, end)):
        role, model, sid = row["role"], row["model"], row["session"]
        task, _, phase = point(sid, row["ts"])
        parent = dispatch(sid, row["ts"]) if role != "judge" else None
        if parent:
            role = "spawned-child" if role == "root" else role
            task = task or parent["task"]
        usage = {k: row[k] for k in TOKENS}
        amounts = Counter(usage)
        amounts["messages"] = 1
        if parent and parent["cost"] is not None:
            amounts["covered_by_dispatch"] = 1
        else:
            raw = {field: usage[key] for field, key in transcript_cost.USAGE_KEYS}
            amount = transcript_cost.estimate(raw, model, prices)
            if amount is None:
                amounts.update(unpriced=1, unpriced_tokens=sum(usage.values()))
            else:
                amounts.update(priced=1, estimated_usd=amount)
        add(model, task, phase, role, "judge" if role == "judge" else "claude-transcript", amounts)

    for row in conn.execute("SELECT * FROM spawns WHERE ts BETWEEN ? AND ?", (start, end)):
        task, _, phase = point(row["parent"], row["ts"])
        amounts = Counter(dispatches=1, duration_ms=row["duration_ms"] or 0)
        if row["cost"] is None:
            amounts["dispatches_without_cost"] += 1
        else:
            amounts.update(reported=1, reported_usd=row["cost"])
        host = row["host"] if "host" in row.keys() else None
        model = row["model"] if "model" in row.keys() else None
        route = f"{host}-dispatch" if host else "dispatch"
        add(model, row["task"] or task, phase, row["role"] or "spawned-child", route, amounts)

    for row in conn.execute("SELECT * FROM host_usage WHERE ts BETWEEN ? AND ?", (start, end)):
        amounts = Counter({k: row[k] or 0 for k in (*TOKENS, "reasoning")})
        amounts["host_summaries"] += 1
        if row["cost"] is not None:
            amounts.update(reported=1, reported_usd=row["cost"])
        else:
            amounts.update(unpriced=1, unpriced_tokens=sum(row[k] or 0 for k in (*TOKENS, "reasoning")))
        add(row["model"], row["task"], None, row["role"], "opencode", amounts)

    def order(pair):
        key, counts = pair
        return (-(counts["reported_usd"] + counts["estimated_usd"]), -sum(counts[k] for k in TOKENS), key)

    return {"totals": _totals(total),
            "by": {dim: [{"key": key, **_totals(values)} for key, values in sorted(rows.items(), key=order)[:limit]]
                   for dim, rows in groups.items()}}


def report(hours=24.0, limit=30, *, now=None):
    if not 0 < hours <= 8760 or not 1 <= limit <= 1000:
        raise ValueError("use 0 < hours <= 8760 and 1 <= limit <= 1000")
    end = int((time.time() if now is None else now) * 1000)
    start = end - int(hours * 3_600_000)
    prices = opencode_cost.load_prices()
    with db.connect() as conn:
        conn.execute("BEGIN")
        return {"from_ms": start, "to_ms": end, "collecting_since": db.get(conn, "since"),
                "queue": db.backlog(conn), "local_prices": len(prices), "builtin_prices": transcript_cost.PRICING_SHA,
                "local_price_version": hashlib.sha256(json.dumps(prices, sort_keys=True, default=str).encode()).hexdigest()[:12],
                **_spend(conn, start, end, prices, limit),
                "resources": _resources(conn, start, end),
                "notes": ["Reported costs come from clients. Unpriced activity is excluded from estimates.",
                          "Resource scopes can overlap. Command CPU includes waited-for children.",
                          "Saved test seconds use earlier durations and do not predict wall time."]}
