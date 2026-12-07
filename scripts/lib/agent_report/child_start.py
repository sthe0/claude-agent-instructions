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
                 entry; `n/a` where no transcript of the child is found or one cannot be decoded
  cost           the child's rows in the spawn-cost log (the parent accounting), split at the
                 entry PRORATED BY TIME (a row has no finer time, so the split is an estimate:
                 the share of the row's wall-clock before the entry); `n/a` where there is no
                 row or the child never entered execution
  planning       per sub-plan record, keyed by the session that holds it and the record's own
                 key (a nested frame's record, a child's own stage and the top-level stage of
                 the same number are separate rows; `reconstruction:` records are no sub-plan
                 and are skipped): the REVIEW cost -- every reviewer spawn of the sub-plan, a
                 round of any verdict, the plan reviewed whole, stage by stage or stage-scoped:
                 a row is tied to the record by the plan version its digest names, among the
                 versions the building session's history holds for the sub-plan's file -- and
                 the BUILDING cost: the spawn rows of the session that built the sub-plan inside
                 the span it was on the frame stack, or, for a child that built it, the part of
                 the child's rows before its execution entry; a spawn row is counted for one
                 record only

The budget of a figure is read per spawn row, from the ledger that booked it: `effort.refresh_spend`
books a row to the session whose plan file it names (`plan_path`, exact text), a linked
descendant's row to its nearest ancestor (`refresh_subtree_spend`), and
`effort_segments.book` adds it, whole, to the arming whose span covers its write time. This view
finds the booking session in the stored states and asks the same lookup the booking uses
(`effort_segments.booking_owner`, the only change in `effort_segments.py`) for the segment, and
prints the segment's budget and its source. The booking session is the one whose plan file the
row names (the live file, a path with a watermark, a frame's file, or a popped frame's file
between its push and one second after its pop, replayed from the history), never an ancestor of
the row's spawner; where two sessions share the path it is the spawner itself, else the one whose
ledger began latest before the row (also the rule for a row with no `spawner_session`); a row no
session's file names rolls up to the spawner's nearest ancestor. So a review a parent spawns on a
child's plan file for its own purposes is booked, and labelled, in the child's ledger: the engine
tells the role by whose plan file is reviewed. The view infers nothing from the kind of place or
the moment: a row no ledger takes in is labelled `not booked`. A figure over rows of several
budgets is `mixed` and carries the per-budget figures.

A spawn row a planning record counts is shown once: in the planning row, and in the child's row
only as `planning_claimed_usd` (a row split at the entry gives the record its before-entry
share and keeps the rest). The tool calls and the cost are cut at the entry's timestamp, the
counts of `start_counts` by position in the history; the history timestamps carry whole seconds.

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
import copy
import glob
import json
import sys
from pathlib import Path

import transcript_read
from agentctl import effort, effort_segments
from agentctl.child_start import NO_LINKED_CHILD_KEY, entry_position, execution_entry
from lib import config_root
from lib.agent_report.common import SPAWN_COST_LOG, parse_ts_utc, read_jsonl_rows

BUDGET_STAGE = f"{effort_segments.STAGE_PREFIX.rstrip(':')} task estimate"
BUDGET_PLANNING = f"{effort_segments.PLANNING} budget"
BUDGET_NOT_BOOKED = "not booked"
RECONSTRUCTION_PREFIX = "reconstruction:"
PLAN_FILE_EVENTS = {"submit_plan": "plan", "replan": "plan",
                    "plan_review": "target", "plan_pair_review": "target"}
NOTE_CLAIMED = ("A spawn row a planning record counts is shown once, in the planning rows; the "
                "child's cost leaves it out and names it as planning_claimed_usd.")
NOTE_SPLIT = ("A child that builds its sub-plan and executes in one run has the spawn row of that "
              "run split at its execution entry, prorated by time (an estimate): the before-entry "
              "share is the record's building cost, the rest stays in the child's cost.")
NOTE_CUTS = ("Tool calls and cost are cut at the entry's timestamp, the plan-submission and "
             "review counts by position in the child's history; history timestamps carry whole "
             "seconds, so the cuts can differ by about one second of events (read from the code, "
             "not pinned by a test).")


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


def _is_review_row(row: dict) -> bool:
    return bool(row.get("plan_review")) or row.get("review_pair") is not None


def _tool_call_times(session: str):
    """Seconds of each `tool_use` block in the transcript(s) of `session`, once per block id (a
    block without one by its place); None when no transcript is found or any cannot be decoded
    (a count over part of a session's transcripts is not shown as known)."""
    paths = list(config_root.iter_transcripts(f"*/{glob.escape(session)}.jsonl"))
    seen, times = set(), []
    for path in paths:
        try:
            entries = list(transcript_read.iter_transcript(path))
        except (OSError, ValueError):
            return None
        for line_no, entry in enumerate(entries):
            message = entry.get("message") if isinstance(entry, dict) else None
            at = _seconds(entry.get("timestamp")) if isinstance(entry, dict) else None
            blocks = transcript_read.tool_use_blocks(message) if isinstance(message, dict) else ()
            for block_no, block in enumerate(blocks):
                key = block.get("id") or (str(path), line_no, block_no)
                if at is not None and key not in seen:
                    seen.add(key)
                    times.append(at)
    return times if paths else None


def _fraction_before(row: dict, entry: float | None) -> float:
    """The share of the row's wall-clock before `entry` (all of it for a child with no entry)."""
    if entry is None:
        return 1.0
    start, end = row["_start"], row["_end"]
    if end <= start:
        return 1.0 if entry >= end else 0.0
    return min(1.0, max(0.0, (entry - start) / (end - start)))


def _split_cost(rows: list[dict], entry: float | None, claimed: dict | None = None):
    """The cost of `rows` before and after `entry`, prorated by time, less what records claimed
    (the claim takes the before-entry share first)."""
    if not rows or entry is None:
        return None, None
    claimed = claimed or {}
    before = after = 0.0
    for row in rows:
        cost = _cost(row)
        share = cost * _fraction_before(row, entry)
        taken = claimed.get(row["_id"], 0.0)
        before += max(0.0, share - taken)
        after += (cost - share) - max(0.0, taken - share)
    return before, after


# --- the budget a spawn row was booked to -------------------------------------------------------

class Bookings:
    """Which session's ledger took a spawn row in, and under which arming, read from the stored
    states the way the engine booked it (see the module docstring)."""

    def __init__(self, states: list[dict]):
        self.states = {s["session_id"]: s for s in states}
        self._files = {sid: self._holdings(s) for sid, s in self.states.items()}
        self._ledgers: dict[str, dict] = {}

    @staticmethod
    def _holdings(state: dict) -> dict[str, list]:
        """Plan file -> the (start, end) windows in which the session's booking reads it: the
        live file, every path it holds a watermark for and every frame's file without bound;
        a file a popped frame built, from its push to its pop (replayed from the history: the
        pop drops the watermark of the frame's file, so stored state no longer tells which of
        that file's rows the engine took in)."""
        out: dict[str, list] = {}
        open_ends = []
        for path in [state.get("plan_path"), *(state.get("effort_spend_seen") or {})] + [
                f.get("plan_path") for f in state.get("plan_stack") or () if isinstance(f, dict)]:
            if isinstance(path, str):
                out.setdefault(path, []).append((None, None))
        for event in state.get("history") or ():
            if not isinstance(event, dict):
                continue
            if event.get("event") == "push_subplan" and isinstance(event.get("child_plan"), str):
                window = [_seconds(event.get("ts")), None, event["child_plan"]]
                open_ends.append(window)
            elif event.get("event") == "pop_subplan" and open_ends:
                window = open_ends.pop()
                window[1] = (_seconds(event.get("ts")) or 0.0) + 1.0
                out.setdefault(window[2], []).append((window[0], window[1]))
        for window in open_ends:
            out.setdefault(window[2], []).append((window[0], None))
        return out

    def _ledger(self, session: str) -> dict:
        if session not in self._ledgers:
            self._ledgers[session] = copy.deepcopy(self.states[session].get("effort_segments") or {})
        return self._ledgers[session]

    def _floor_ok(self, session: str, at: float) -> bool:
        floor = self._ledger(session).get("session_floor")
        return floor is None or at >= floor

    def ancestors(self, session) -> list[str]:
        """The linked parents of `session`, nearest first (a cycle ends the walk)."""
        out = []
        while isinstance(session, str) and session in self.states:
            link = self.states[session].get("parent_link")
            session = link.get("parent_session") if isinstance(link, dict) else None
            if not isinstance(session, str) or session in out:
                break
            out.append(session)
        return out

    def booker(self, row: dict, at: float) -> str | None:
        """The session whose ledger booked `row`: the session whose plan file the row names, never
        an ancestor of the row's spawner (a descendant's row is booked by the roll-up, not by
        path); several such sessions (a restarted session on one plan file) -> the spawner itself,
        else the one whose ledger began latest before the row; none -> the spawner's nearest
        ancestor, which books a descendant's rows by `spawner_session`; none -> nobody."""
        spawner = row.get("spawner_session")
        above = self.ancestors(spawner)
        path = row.get("plan_path")
        found = [sid for sid, files in self._files.items()
                 if sid not in above and self._floor_ok(sid, at) and any(
                     (start is None or at >= start) and (end is None or at < end)
                     for start, end in files.get(path, ()))]
        if found:
            if spawner in found:
                return spawner
            return max(found, key=lambda sid: (self._ledger(sid).get("session_floor") or 0.0, sid))
        return next((sid for sid in above if self._floor_ok(sid, at)), None)

    def label(self, row: dict) -> str:
        at = effort.row_written_at(row)
        session = self.booker(row, at)
        arming = effort_segments.booking_owner(self._ledger(session), at)[0] if session else None
        if arming is None:
            return BUDGET_NOT_BOOKED
        segment = arming["segment"]
        base = (BUDGET_PLANNING if segment == effort_segments.PLANNING
                else BUDGET_STAGE if segment.startswith(effort_segments.STAGE_PREFIX)
                else f"{segment} budget")
        return f"{base}, {arming.get('budget_source')}"


def _by_budget(rows: list[dict], entry: float | None, claimed: dict | None = None) -> dict:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["_budget"], []).append(row)
    out = {}
    for label, group in sorted(groups.items()):
        before, after = _split_cost(group, entry, claimed)
        out[label] = {"usd": sum(_cost(r) - (claimed or {}).get(r["_id"], 0.0) for r in group),
                      "before_entry_usd": before, "after_entry_usd": after}
    return out


def _budget_text(labels) -> str:
    labels = sorted(set(labels))
    if not labels:
        return "n/a"
    return labels[0] if len(labels) == 1 else "mixed: " + " + ".join(labels)


def _kept_reason(run: dict) -> str:
    flags = run.get("link_flags") if isinstance(run.get("link_flags"), dict) else {}
    if run.get("resumed_child"):
        return "resumed_child"
    if flags.get("linking_enabled") is False:
        return "contour_switch_off"
    return "no_linked_child"


def child_rows(states: list[dict], spawn: list[dict], only: str | None,
               claimed: dict | None = None) -> tuple[list, list]:
    """One row per child and the dispatches that left no child. What a planning record counted
    of a spawn row (`claimed`: row id -> USD) is left out of the child's cost and summed apart."""
    claimed = claimed or {}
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
            own = [r for r in spawn if r.get("child_session_id") == child]
            by_budget = _by_budget(own, entry, claimed)
            before, after = _split_cost(own, entry, claimed)
            known = calls is not None and entry is not None
            children.append({
                "parent": parent, "stage_index": run.get("stage_index"), "child_session": child,
                "budget": _budget_text(by_budget),
                "execution_entry": run.get("execution_entry"),
                "link_flags": flags, "start_counts": run.get("start_counts"),
                "tool_calls_before_entry": sum(t < entry for t in calls) if known else None,
                "tool_calls_after_entry": sum(t >= entry for t in calls) if known else None,
                "cost_usd": sum(f["usd"] for f in by_budget.values()) if own else None,
                "cost_by_budget": by_budget,
                "planning_claimed_usd": sum(claimed.get(r["_id"], 0.0) for r in own),
                "cost_before_entry_usd": before, "cost_after_entry_usd": after,
                "cost_split": "prorated_by_time",
                "later_dispatches": sum(1 for r in runs if r.get("resumed_child") == child),
            })
    return children, kept


# --- the planning rows ------------------------------------------------------------------------

def _history_second(state: dict, position):
    history = state.get("history") or ()
    if isinstance(position, int) and 0 <= position < len(history) and isinstance(history[position], dict):
        return _seconds(history[position].get("ts"))
    return None


def _own_events(history, lo: int, hi: int):
    """The events of `history[lo:hi]` outside every frame pushed and popped inside that span (a
    nested frame's plan is another record's)."""
    depth = 0
    for event in list(history)[lo:hi]:
        kind = event.get("event") if isinstance(event, dict) else None
        if kind == "push_subplan":
            depth += 1
        elif kind == "pop_subplan":
            depth = max(0, depth - 1)
        elif depth == 0 and isinstance(event, dict):
            yield event


def _versions(events, extra_files=()) -> set:
    """The plan versions the history names for the sub-plan's file(s): the digests `submit_plan`,
    `replan` and the reviews recorded, the file(s) being those the submissions and replans name."""
    events = list(events)
    files = {e["plan"] for e in events if e.get("event") in ("submit_plan", "replan")
             and isinstance(e.get("plan"), str)} | set(extra_files)
    return {e["plan_sha256"] for e in events
            if e.get("event") in PLAN_FILE_EVENTS and e.get(PLAN_FILE_EVENTS[e["event"]]) in files
            and isinstance(e.get("plan_sha256"), str)}


def _level_of(key: str):
    head, sep, _ = key.partition(":")
    return int(head) if sep and head.isdigit() else None


def _records(states: list[dict], only: str | None):
    for state in sorted(states, key=lambda s: s["session_id"]):
        link = state.get("parent_link") if isinstance(state.get("parent_link"), dict) else {}
        if only and only not in (state["session_id"], link.get("parent_session")):
            continue
        records = state.get("sub_plan_records") or {}
        for key in sorted(records, key=str):
            record = records[key]
            if (isinstance(record, dict) and record.get("stage") is not None
                    and not str(key).startswith(RECONSTRUCTION_PREFIX)):
                yield state, link, str(key), record


def _built(by_session: dict, record: dict, state: dict) -> dict:
    """Where the record was built: the building session, its history, and the span of that history
    the sub-plan was built in, with the plan versions and the files that span names."""
    place = record.get("building_place") if isinstance(record.get("building_place"), dict) else {}
    session = place.get("session") or None
    built_in = by_session.get(session) or (state if session == state["session_id"] else {})
    history = built_in.get("history") or []
    pushed, popped = place.get("pushed"), place.get("popped")
    if pushed is not None:
        end = popped if popped is not None else len(history)
        events = list(_own_events(history, pushed + 1, end))
        push = history[pushed] if 0 <= pushed < len(history) and isinstance(history[pushed], dict) else {}
        extra = [push["child_plan"]] if isinstance(push.get("child_plan"), str) else []
        window = (_history_second(built_in, pushed),
                  _history_second(built_in, popped) if popped is not None else None)
        return {"session": session, "frame": True, "window": window, "history": history,
                "versions": _versions(events, extra)}
    entry = entry_position(history)
    events = list(_own_events(history, 0, entry if entry is not None else len(history)))
    return {"session": session, "frame": False, "window": None, "history": history,
            "versions": _versions(events), "entry": _seconds(execution_entry(history))}


def planning_rows(states: list[dict], spawn: list[dict], only: str | None) -> tuple[list, dict]:
    """The planning rows and what they claimed (spawn row id -> USD). Reviews are claimed for
    every record first (each row by the first record in key order), then building rows, the frame
    pushed latest first so a nested frame's rows are not taken by the frame around it."""
    by_session = {s["session_id"]: s for s in states}
    claimed: dict[int, float] = {}
    entries = []
    for state, link, key, record in _records(states, only):
        built = _built(by_session, record, state)
        digests = built["versions"] | {r["plan_sha256"] for r in record.get("reviews") or ()
                                       if isinstance(r, dict) and isinstance(r.get("plan_sha256"), str)}
        reviews = [r for r in spawn if _is_review_row(r) and r.get("plan_sha256") in digests
                   and r["_id"] not in claimed] if digests else []
        claimed.update({r["_id"]: _cost(r) for r in reviews})
        entries.append((state, link, key, record, built, reviews))
    buildings: dict[int, list] = {}
    innermost_first = sorted(
        range(len(entries)),
        key=lambda i: -(entries[i][4]["window"][0] or 0.0) if entries[i][4]["frame"] else 0.0)
    for index in innermost_first:
        built = entries[index][4]
        session = built["session"]
        if built["frame"]:
            start, end = built["window"]
            building = [(r, _cost(r)) for r in spawn
                        if session and r.get("spawner_session") == session and not _is_review_row(r)
                        and r["_id"] not in claimed and start is not None
                        and start <= r["_end"] < (end + 1.0 if end is not None else float("inf"))]
        else:
            building = [(r, _cost(r) * _fraction_before(r, built["entry"])) for r in spawn
                        if session and session in (r.get("child_session_id"), r.get("spawner_session"))
                        and not _is_review_row(r)
                        and r["_id"] not in claimed and _fraction_before(r, built["entry"]) > 0.0]
        claimed.update({r["_id"]: usd for r, usd in building})
        buildings[index] = building
    out = []
    for index, (state, link, key, record, built, reviews) in enumerate(entries):
        session = built["session"]
        building = buildings[index]
        rows = [r for r, _ in building]
        out.append({
            "session": state["session_id"], "record_key": key, "level": _level_of(key),
            "stage_index": record["stage"],
            "parent_session": link.get("parent_session"), "parent_stage": link.get("stage_index"),
            "budget": _budget_text(r["_budget"] for r in rows + reviews),
            "cost_by_budget": _planning_by_budget(building, reviews),
            "building_session": session,
            "building_usd": sum(usd for _, usd in building), "building_spawns": len(building),
            "review_usd": sum(_cost(r) for r in reviews), "review_spawns": len(reviews),
        })
    return out, claimed


def _planning_by_budget(building, reviews) -> dict:
    out: dict[str, dict] = {}
    for label_rows, field in (([(r, usd) for r, usd in building], "building_usd"),
                              ([(r, _cost(r)) for r in reviews], "review_usd")):
        for row, usd in label_rows:
            figures = out.setdefault(row["_budget"], {"building_usd": 0.0, "review_usd": 0.0})
            figures[field] += usd
    return dict(sorted(out.items()))


def build_payload(cost_log: Path, only: str | None = None) -> dict:
    states, spawn = _load_states(), _spawn_rows(cost_log)
    bookings = Bookings(states)
    for row in spawn:
        row["_budget"] = bookings.label(row)
    planning, claimed = planning_rows(states, spawn, only)
    children, kept = child_rows(states, spawn, only, claimed)
    rule = ("the budget and its source of the segment the engine booked the spawn row to "
            f"(`{BUDGET_NOT_BOOKED}` where no ledger took it in)")
    return {"budgets": {"child": rule, "planning": rule},
            "children": children, "unlinked_dispatches": kept, "planning": planning,
            "notes": [NOTE_CLAIMED, NOTE_SPLIT, NOTE_CUTS]}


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
        by_budget = "".join(
            f"; {label}: building {_usd(f['building_usd'])}, review {_usd(f['review_usd'])}"
            for label, f in p["cost_by_budget"].items())
        lines.append(
            f"  {p['session']} record {p['record_key']} (stage {p['stage_index']}{of}) [{p['budget']}]: "
            f"building {_usd(p['building_usd'])} "
            f"({p['building_spawns']} spawns, by {p['building_session'] or 'n/a'}), "
            f"review {_usd(p['review_usd'])} ({p['review_spawns']} spawns){by_budget}")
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
