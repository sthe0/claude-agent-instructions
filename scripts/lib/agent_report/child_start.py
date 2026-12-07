#!/usr/bin/env python3
"""Per child: when it entered execution, what its planning before that cost, per stage.

Report side of the child start: `agentctl/child_start.py` writes the record this view reads.

Difficulty removed: a linked child's planning (plan submissions, pair reviews, tool calls and
the spend of both) before it began executing was not told apart from its execution, and the
cost of building and reviewing a stage's sub-plan was booked to no stage. Each dispatch's run in
the parent's `effort_child_runs` records the child's execution entry, the link flags the
dispatch was made with and the plan submissions and pair reviews the child's history held
before that entry; this view prints them beside what only the ledgers can tell:

  tool calls     the `tool_use` blocks of the child's transcript, counted before and after the
                 entry; `n/a` where no transcript of the child is found
  cost           the child's row in the spawn-cost log (the parent accounting), split at the
                 entry PRORATED BY TIME (the row has no finer time, so the split is an estimate:
                 the share of the row's wall-clock before the entry); `n/a` where there is no
                 row or the child never entered execution
  planning       per sub-plan record, keyed by the session that holds it and the record's own
                 key (a nested frame's record, a child's own stage and the top-level stage of
                 the same number are separate rows; `reconstruction:` records are no sub-plan
                 and are skipped): the building cost -- the spawn rows of the session that
                 built the sub-plan inside the span it was on the frame stack, or the child
                 that built it -- and the review cost, the spawn rows of the holding or
                 building session whose plan hash a review record of the sub-plan names; a
                 spawn row is counted for one record only

Which budget each figure measures (effort ledger: `effort_segments.book` adds a cost row, whole,
to the arming whose span covers its write time, so a spawn's row lands in the budget that was
current when it returned): the child's figures are the stage's TASK ESTIMATE, before and after
the entry alike -- the entry splits the figure in this view, not in the ledger -- except those of
a planning-only dispatch (`link_flags.planning_only`), which return before the stage is entered
and are booked to the PLANNING budget; the planning figures (sub-plan building and review) are
the PLANNING budget for a record a child built in its own session, and the stage TASK ESTIMATE
for a record built in a pushed frame (`push-subplan` needs the parent EXECUTING and opens no
planning arming under a frame, so the rows book to the parent's stage). A child dispatched more than once (a planning-only run, then a resumed
one) has each spawn row labelled by the dispatch under which it was written, and the row
carries `cost_by_budget`; its `budget` is then `mixed`. Every row and line carries its budget.

A spawn row a planning record counts is shown once: in the planning row, and in the child's row
only as `planning_claimed_usd`. The reverse case is stated in the output's notes: a child that
builds and executes in one run has no row a record claims, so its planning cost is in the
child's prorated before-entry figure. The tool calls and the cost are cut at the entry's
timestamp, the counts of `start_counts` by position in the history; timestamps carry whole
seconds, so the two cuts can differ by up to one second of events.

One row per child, not per run: a dispatch that left no child of its own (the switch off, an
unlinked spawn, a resumed session an earlier run holds) is listed apart, with its reason, and
carries no figure; its run is never a child's effort. Spawn-cost rows are the only cost source:
the main session's own tokens are not split.

  --format text|json   (default text)
  --cost-log PATH      the spawn-cost log (default ~/.local/log/claude-spawn-costs.jsonl)
  --session ID         only the runs and sub-plans of this parent session
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
from pathlib import Path

import transcript_read
from agentctl import effort_segments
from agentctl.child_start import NO_LINKED_CHILD_KEY, execution_entry
from lib import config_root
from lib.agent_report.common import SPAWN_COST_LOG, parse_ts_utc, read_jsonl_rows

BUDGET_STAGE = f"{effort_segments.STAGE_PREFIX.rstrip(':')} task estimate"
BUDGET_PLANNING = f"{effort_segments.PLANNING} budget"
RECONSTRUCTION_PREFIX = "reconstruction:"
NOTE_CLAIMED = ("A spawn row a planning record counts is shown once, in the planning rows; the "
                "child's cost leaves it out and names it as planning_claimed_usd.")
NOTE_ONE_RUN = ("A child that builds its sub-plan and executes in one run shows building $0: its "
                "spawn row ends after the entry, so no record claims it, and the planning cost "
                "sits in the child's prorated before-entry figure.")
NOTE_CUTS = ("Tool calls and cost are cut at the entry's timestamp, the plan-submission and "
             "review counts by position in the child's history; history timestamps carry whole "
             "seconds, so the two cuts can differ by up to one second of events.")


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
    for index, row in enumerate(rows):
        row["_id"] = index
    return rows


def _cost(row: dict) -> float:
    value = row.get("cost_usd")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _tool_call_times(session: str):
    """Seconds of each `tool_use` block in the transcript(s) of `session`, once per block id (a
    block without one by its place); None when no transcript is found or readable."""
    paths = config_root.iter_transcripts(f"*/{glob.escape(session)}.jsonl")
    seen, times, readable = set(), [], False
    for path in paths:
        try:
            entries = list(transcript_read.iter_transcript(path))
        except (OSError, ValueError):
            continue
        readable = True
        for line_no, entry in enumerate(entries):
            message = entry.get("message") if isinstance(entry, dict) else None
            at = _seconds(entry.get("timestamp")) if isinstance(entry, dict) else None
            for block_no, block in enumerate(transcript_read.tool_use_blocks(message) if isinstance(message, dict) else ()):
                key = block.get("id") or (str(path), line_no, block_no)
                if at is not None and key not in seen:
                    seen.add(key)
                    times.append(at)
    return times if readable else None


def _split_cost(rows: list[dict], entry: float | None):
    """The cost of `rows` before and after `entry`, prorated by time: each row's share of
    wall-clock before the entry."""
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


def _run_budget(run: dict) -> str:
    flags = run.get("link_flags") if isinstance(run.get("link_flags"), dict) else {}
    return BUDGET_PLANNING if flags.get("planning_only") else BUDGET_STAGE


def _row_budget(row: dict, dispatches: list[dict]) -> str:
    """The budget `row` was booked under: that of the child's latest dispatch begun before the
    row was written (a row is written when its spawn returns, inside the dispatch that made it)."""
    budget = _run_budget(dispatches[0])
    for run in dispatches:
        started = run.get("started")
        if isinstance(started, (int, float)) and started <= row["_end"]:
            budget = _run_budget(run)
    return budget


def _by_budget(rows: list[dict], dispatches: list[dict], entry: float | None) -> dict:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(_row_budget(row, dispatches), []).append(row)
    out = {}
    for label, group in sorted(groups.items()):
        before, after = _split_cost(group, entry)
        out[label] = {"usd": sum(_cost(r) for r in group),
                      "before_entry_usd": before, "after_entry_usd": after}
    return out


def _kept_reason(run: dict) -> str:
    flags = run.get("link_flags") if isinstance(run.get("link_flags"), dict) else {}
    if run.get("resumed_child"):
        return "resumed_child"
    if flags.get("linking_enabled") is False:
        return "contour_switch_off"
    return "no_linked_child"


def child_rows(states: list[dict], spawn: list[dict], only: str | None,
               claimed: set | frozenset = frozenset()) -> tuple[list, list]:
    """One row per child and the dispatches that left no child. A spawn row in `claimed` (a
    planning record counted it) is left out of the child's cost and summed apart."""
    children, kept = [], []
    for state in states:
        parent = state["session_id"]
        if only and parent != only:
            continue
        runs = [r for r in state.get("effort_child_runs") or () if isinstance(r, dict)]
        listed = set()
        for run in runs:
            flags = run.get("link_flags")
            child = run.get("child_session")
            if not child:
                if run.get("ended") is not None or run.get(NO_LINKED_CHILD_KEY):
                    kept.append({"parent": parent, "stage_index": run.get("stage_index"),
                                 "reason": _kept_reason(run), "resumed_child": run.get("resumed_child"),
                                 "link_flags": flags})
                continue
            if child in listed:
                continue
            listed.add(child)
            entry = _seconds(run.get("execution_entry"))
            calls = _tool_call_times(child)
            dispatches = sorted([r for r in runs if child in (r.get("child_session"), r.get("resumed_child"))],
                                key=lambda r: r.get("started") if isinstance(r.get("started"), (int, float)) else 0.0)
            own = [r for r in spawn if r.get("child_session_id") == child]
            cost_rows = [r for r in own if r["_id"] not in claimed]
            claimed_usd = sum(_cost(r) for r in own if r["_id"] in claimed)
            by_budget = _by_budget(cost_rows, dispatches, entry)
            before, after = _split_cost(cost_rows, entry)
            if not cost_rows and own and entry is not None:
                before = after = 0.0
            budgets = list(by_budget) or [_run_budget(run)]
            known = calls is not None and entry is not None
            children.append({
                "parent": parent, "stage_index": run.get("stage_index"), "child_session": child,
                "budget": budgets[0] if len(budgets) == 1 else "mixed: " + " + ".join(budgets),
                "execution_entry": run.get("execution_entry"),
                "link_flags": flags, "start_counts": run.get("start_counts"),
                "tool_calls_before_entry": sum(t < entry for t in calls) if known else None,
                "tool_calls_after_entry": sum(t >= entry for t in calls) if known else None,
                "cost_usd": sum(_cost(r) for r in cost_rows) if own else None,
                "cost_by_budget": by_budget, "planning_claimed_usd": claimed_usd,
                "cost_before_entry_usd": before, "cost_after_entry_usd": after,
                "cost_split": "prorated_by_time",
                "later_dispatches": sum(1 for r in runs if r.get("resumed_child") == child),
            })
    return children, kept


def _history_second(state: dict, position):
    history = state.get("history") or ()
    if isinstance(position, int) and 0 <= position < len(history) and isinstance(history[position], dict):
        return _seconds(history[position].get("ts"))
    return None


def _review_hashes(record: dict) -> set:
    return {r["plan_sha256"] for r in record.get("reviews") or ()
            if isinstance(r, dict) and r.get("plan_sha256")}


def _level_of(key: str):
    head, sep, _ = key.partition(":")
    return int(head) if sep and head.isdigit() else None


def planning_rows(states: list[dict], spawn: list[dict], only: str | None) -> tuple[list, set]:
    """The planning rows and the ids of the spawn rows they count."""
    out, claimed = [], set()
    by_session = {s["session_id"]: s for s in states}
    for state in sorted(states, key=lambda s: s["session_id"]):
        holder = state["session_id"]
        link = state.get("parent_link") if isinstance(state.get("parent_link"), dict) else {}
        if only and only not in (holder, link.get("parent_session")):
            continue
        records = state.get("sub_plan_records") or {}
        for key in sorted(records, key=str):
            record = records[key]
            if (not isinstance(record, dict) or record.get("stage") is None
                    or str(key).startswith(RECONSTRUCTION_PREFIX)):
                continue
            place = record.get("building_place") if isinstance(record.get("building_place"), dict) else {}
            session = place.get("session") or None
            hashes = _review_hashes(record)
            reviewers = {holder, session}
            reviews = [r for r in spawn if r.get("plan_sha256") in hashes
                       and r.get("spawner_session") in reviewers and r["_id"] not in claimed] if hashes else []
            if "pushed" in place and "popped" in place:
                built_in = by_session.get(session) or state
                start, end = _history_second(built_in, place["pushed"]), _history_second(built_in, place["popped"])
                building = [r for r in spawn if r.get("spawner_session") == session
                            and not r.get("plan_sha256") and r["_id"] not in claimed
                            and start is not None and end is not None and start <= r["_end"] <= end]
            else:
                cut = _seconds(execution_entry((by_session.get(session) or {}).get("history")))
                building = [r for r in spawn if r.get("child_session_id") == session
                            and r["_id"] not in claimed
                            and (cut is None or r["_end"] <= cut)] if session else []
            claimed.update(r["_id"] for r in reviews + building)
            out.append({
                "session": holder, "record_key": str(key), "level": _level_of(str(key)),
                "stage_index": record["stage"],
                "parent_session": link.get("parent_session"), "parent_stage": link.get("stage_index"),
                "budget": BUDGET_STAGE if "pushed" in place else BUDGET_PLANNING,
                "building_session": session,
                "building_usd": sum(_cost(r) for r in building), "building_spawns": len(building),
                "review_usd": sum(_cost(r) for r in reviews), "review_spawns": len(reviews),
            })
    return out, claimed


def build_payload(cost_log: Path, only: str | None = None) -> dict:
    states, spawn = _load_states(), _spawn_rows(cost_log)
    planning, claimed = planning_rows(states, spawn, only)
    children, kept = child_rows(states, spawn, only, claimed)
    return {"budgets": {"child": f"{BUDGET_STAGE} (a dispatch that only plans: {BUDGET_PLANNING})",
                        "planning": f"{BUDGET_PLANNING} (a record built in a pushed frame: {BUDGET_STAGE})"},
            "children": children, "unlinked_dispatches": kept, "planning": planning,
            "notes": [NOTE_CLAIMED, NOTE_ONE_RUN, NOTE_CUTS]}


def _usd(value) -> str:
    return "n/a" if value is None else f"${value:.2f}"


def _num(value) -> str:
    return "n/a" if value is None else str(value)


def render_text(payload: dict) -> str:
    lines = [f"Children (one row per child, never per run; budget: {payload['budgets']['child']})"]
    for c in payload["children"]:
        counts = c["start_counts"] or {}
        flags = c["link_flags"] or {}
        later = f"; resumed in {c['later_dispatches']} later dispatch(es)" if c["later_dispatches"] else ""
        by_budget = "".join(f"; {label} {_usd(f['usd'])}" for label, f in c["cost_by_budget"].items())
        claimed = (f"; planning records claim {_usd(c['planning_claimed_usd'])} (listed below)"
                   if c["planning_claimed_usd"] else "")
        lines.append(
            f"  {c['parent']} stage {c['stage_index']} child {c['child_session']} [{c['budget']}]: "
            f"entry {c['execution_entry'] or 'none'}; "
            f"plan submissions {_num(counts.get('plan_submissions'))}, "
            f"review pairs {_num(counts.get('review_pairs'))}; "
            f"tool calls {_num(c['tool_calls_before_entry'])} before / {_num(c['tool_calls_after_entry'])} after; "
            f"cost {_usd(c['cost_usd'])} in all, prorated by time "
            f"{_usd(c['cost_before_entry_usd'])} before / {_usd(c['cost_after_entry_usd'])} after the entry"
            f"{by_budget}{claimed}; flags {json.dumps(flags, sort_keys=True)}{later}")
    lines.append("Dispatches that left no child of their own (no figures; never a child's effort)")
    for u in payload["unlinked_dispatches"]:
        resumed = f", resumed {u['resumed_child']}" if u["resumed_child"] else ""
        lines.append(f"  {u['parent']} stage {u['stage_index']}: {u['reason']}{resumed}; "
                     f"flags {json.dumps(u['link_flags'], sort_keys=True)}")
    lines.append(f"Planning cost per sub-plan record (budget: {payload['budgets']['planning']})")
    for p in payload["planning"]:
        of = f" of {p['parent_session']} stage {p['parent_stage']}" if p["parent_session"] else ""
        lines.append(
            f"  {p['session']} record {p['record_key']} (stage {p['stage_index']}{of}) [{p['budget']}]: "
            f"building {_usd(p['building_usd'])} "
            f"({p['building_spawns']} spawns, by {p['building_session'] or 'n/a'}), "
            f"review {_usd(p['review_usd'])} ({p['review_spawns']} spawns)")
    lines.append("Notes")
    lines.extend(f"  {note}" for note in payload["notes"])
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
