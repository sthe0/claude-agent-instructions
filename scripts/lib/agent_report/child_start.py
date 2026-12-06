#!/usr/bin/env python3
"""Per child: when it entered execution, what its planning before that cost, per stage.

Difficulty removed: a linked child's planning (plan submissions, pair reviews, tool calls and
the spend of both) before it began executing was not told apart from its execution, and the
cost of building and reviewing a stage's sub-plan was booked to no stage. Each dispatch's run in
the parent's `effort_child_runs` records the child's execution entry, the link flags the
dispatch was made with and the plan submissions and pair reviews the child's history held
before that entry (`agentctl/child_start.py`); this view prints them beside what only the
ledgers can tell:

  tool calls     the `tool_call` events the telemetry importer wrote from the child's
                 transcript, counted before and after the entry; `n/a` where the record holds
                 none for the child
  cost           the child's row in the spawn-cost log (the parent accounting), split at the
                 entry in proportion to the row's duration; `n/a` where there is no row or the
                 child never entered execution
  planning       per (parent, stage): the building cost -- the spawn rows of the session that
                 built the sub-plan inside the span it was on the frame stack, or the child
                 that built it -- and the review cost, the spawn rows whose plan hash a review
                 record of the sub-plan names; the stage-keyed sub-plan records are stage 17's

Spawn-cost rows are the only cost source: the main session's own tokens are not split. A child
dispatched twice appears once per run, with the same per-child figures.

  --format text|json   (default text)
  --cost-log PATH      the spawn-cost log (default ~/.local/log/claude-spawn-costs.jsonl)
  --session ID         only the runs and sub-plans of this parent session
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lib import config_root
from lib.agent_report.common import SPAWN_COST_LOG, parse_ts_utc, read_jsonl_rows
from lib.telemetry import store

TOOL_CALL_KIND = "tool_call"


def _load_states() -> list[dict]:
    states = []
    for path in sorted(config_root.agentctl_state_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("session_id"), str):
            states.append(data)
    return states


def _seconds(value):
    """Epoch seconds of an ISO timestamp (naive read as UTC), None when absent or malformed."""
    try:
        return parse_ts_utc(value).timestamp() if isinstance(value, str) else None
    except ValueError:
        return None


def _spawn_rows(path: Path) -> list[dict]:
    rows = []
    for row in read_jsonl_rows(path, warn=False):
        if row.get("event", "spawn") != "spawn":
            continue
        end = _seconds(row.get("ts"))
        if end is None:
            continue
        duration = row.get("duration_ms")
        row = dict(row)
        row["_end"] = end
        row["_start"] = end - duration / 1000.0 if isinstance(duration, (int, float)) else end
        rows.append(row)
    return rows


def _cost(row: dict) -> float:
    value = row.get("cost_usd")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _tool_call_times(conn, session: str):
    """Seconds of each tool call the record holds for `session`; None without a record."""
    if conn is None:
        return None
    try:
        rows = conn.execute("SELECT time FROM events WHERE session_id = ? AND kind = ?",
                            (session, TOOL_CALL_KIND)).fetchall()
    except Exception:
        return None
    times = [_seconds(r[0]) for r in rows]
    return [t for t in times if t is not None] or None


def _split_cost(rows: list[dict], entry: float | None):
    """The cost of `rows` before and after `entry`, in proportion to each row's duration."""
    if not rows or entry is None:
        return None, None
    before = after = 0.0
    for row in rows:
        cost, start, end = _cost(row), row["_start"], row["_end"]
        if end <= start:
            fraction = 1.0 if entry >= end else 0.0
        else:
            fraction = min(1.0, max(0.0, (entry - start) / (end - start)))
        before += cost * fraction
        after += cost * (1.0 - fraction)
    return before, after


def child_rows(states: list[dict], spawn: list[dict], conn, only: str | None) -> tuple[list, list]:
    children, unlinked = [], []
    for state in states:
        parent = state["session_id"]
        if only and parent != only:
            continue
        for run in state.get("effort_child_runs") or ():
            if not isinstance(run, dict):
                continue
            flags = run.get("link_flags")
            child = run.get("child_session")
            if not child:
                unlinked.append({"parent": parent, "stage_index": run.get("stage_index"),
                                 "link_flags": flags})
                continue
            entry = _seconds(run.get("execution_entry"))
            calls = _tool_call_times(conn, child)
            cost_rows = [r for r in spawn if r.get("child_session_id") == child]
            before, after = _split_cost(cost_rows, entry)
            children.append({
                "parent": parent, "stage_index": run.get("stage_index"), "child_session": child,
                "execution_entry": run.get("execution_entry"),
                "link_flags": flags, "start_counts": run.get("start_counts"),
                "tool_calls_before_entry": (sum(t < entry for t in calls)
                                            if calls is not None and entry is not None else None),
                "tool_calls_after_entry": (sum(t >= entry for t in calls)
                                           if calls is not None and entry is not None else None),
                "cost_usd": sum(_cost(r) for r in cost_rows) if cost_rows else None,
                "cost_before_entry_usd": before, "cost_after_entry_usd": after,
            })
    return children, unlinked


def _history_second(state: dict, position):
    history = state.get("history") or ()
    if isinstance(position, int) and 0 <= position < len(history) and isinstance(history[position], dict):
        return _seconds(history[position].get("ts"))
    return None


def _review_hashes(record: dict) -> set:
    return {r["plan_sha256"] for r in record.get("reviews") or ()
            if isinstance(r, dict) and r.get("plan_sha256")}


def planning_rows(states: list[dict], spawn: list[dict], only: str | None) -> list:
    out = []
    by_session = {s["session_id"]: s for s in states}
    for state in states:
        link = state.get("parent_link") if isinstance(state.get("parent_link"), dict) else {}
        parent = link.get("parent_session") or state["session_id"]
        if only and parent != only:
            continue
        for record in (state.get("sub_plan_records") or {}).values():
            if not isinstance(record, dict) or record.get("stage") is None:
                continue
            place = record.get("building_place") if isinstance(record.get("building_place"), dict) else {}
            session = place.get("session")
            hashes = _review_hashes(record)
            reviews = [r for r in spawn if r.get("plan_sha256") in hashes] if hashes else []
            if "pushed" in place and "popped" in place:
                holder = by_session.get(session) or state
                start, end = _history_second(holder, place["pushed"]), _history_second(holder, place["popped"])
                building = [r for r in spawn if r.get("spawner_session") == session
                            and r.get("plan_sha256") not in hashes
                            and start is not None and end is not None and start <= r["_end"] <= end]
            else:
                cut = _seconds(next((e.get("ts") for e in (by_session.get(session) or {}).get("history") or ()
                                     if isinstance(e, dict) and e.get("event") in ("start_approved", "next_stage")),
                                    None))
                building = [r for r in spawn if r.get("child_session_id") == session
                            and (cut is None or r["_end"] <= cut)] if session else []
            out.append({
                "parent": parent, "stage_index": record["stage"], "building_session": session,
                "building_usd": sum(_cost(r) for r in building), "building_spawns": len(building),
                "review_usd": sum(_cost(r) for r in reviews), "review_spawns": len(reviews),
            })
    return sorted(out, key=lambda r: (str(r["parent"]), r["stage_index"]))


def build_payload(cost_log: Path, only: str | None = None) -> dict:
    states, spawn = _load_states(), _spawn_rows(cost_log)
    conn = store.open_readonly()
    try:
        children, unlinked = child_rows(states, spawn, conn, only)
    finally:
        if conn is not None:
            conn.close()
    return {"children": children, "unlinked_dispatches": unlinked,
            "planning": planning_rows(states, spawn, only)}


def _usd(value) -> str:
    return "n/a" if value is None else f"${value:.2f}"


def _num(value) -> str:
    return "n/a" if value is None else str(value)


def render_text(payload: dict) -> str:
    lines = ["Children"]
    for c in payload["children"]:
        counts = c["start_counts"] or {}
        flags = c["link_flags"] or {}
        lines.append(
            f"  {c['parent']} stage {c['stage_index']} child {c['child_session']}: "
            f"entry {c['execution_entry'] or 'none'}; "
            f"plan submissions {_num(counts.get('plan_submissions'))}, "
            f"review pairs {_num(counts.get('review_pairs'))}; "
            f"tool calls {_num(c['tool_calls_before_entry'])} before / {_num(c['tool_calls_after_entry'])} after; "
            f"cost {_usd(c['cost_before_entry_usd'])} before / {_usd(c['cost_after_entry_usd'])} after; "
            f"flags {json.dumps(flags, sort_keys=True)}")
    lines.append("Dispatches with the contour switch off")
    for u in payload["unlinked_dispatches"]:
        lines.append(f"  {u['parent']} stage {u['stage_index']}: flags {json.dumps(u['link_flags'], sort_keys=True)}")
    lines.append("Planning cost per stage")
    for p in payload["planning"]:
        lines.append(
            f"  {p['parent']} stage {p['stage_index']}: building {_usd(p['building_usd'])} "
            f"({p['building_spawns']} spawns, by {p['building_session'] or 'n/a'}), "
            f"review {_usd(p['review_usd'])} ({p['review_spawns']} spawns)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-report.py child_start", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--cost-log", type=Path, default=SPAWN_COST_LOG)
    parser.add_argument("--session", default=None)
    args = parser.parse_args(argv)
    payload = build_payload(args.cost_log, args.session)
    print(json.dumps(payload, indent=2, sort_keys=True) if args.format == "json" else render_text(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
