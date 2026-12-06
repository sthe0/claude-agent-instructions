"""The child start: what a dispatch's run records of the child's entry into execution.

Difficulty removed: a linked child's planning before it executes (plan submissions, pair
reviews, tool calls, the spend of both) was not told apart from its execution, so the cost of a
stage's planning could be neither read per child nor compared with the cost of the work. A run
in the parent's `effort_child_runs` now carries the child's execution entry -- the timestamp of
the first history event with which the child began carrying out its stage -- the link flags the
dispatch was made with, and the counts the child's history holds before that entry. The tool
calls and the cost are cut at the same timestamp by `agent-report.py child_start`.

This is the engine side, which writes the record; `lib/agent_report/child_start.py` is the
report that reads it. The dispatcher and the report read a history the same way.
"""
from __future__ import annotations

from .state import plan_review_pair_scope

# A child begins executing with the first of these: the approved-sub-plan start, or the
# ordinary move into its first stage.
ENTRY_EVENTS = ("start_approved", "next_stage")
SUBMISSION_EVENT = "submit_plan"
REVIEW_EVENT = "plan_review"
# The run key of a dispatch that left no linked child of its own.
NO_LINKED_CHILD_KEY = "no_linked_child"


def link_flags(*, linking_enabled: bool, planning_only: bool, approved_subplan: bool,
               linked: bool = False) -> dict:
    """The state of the link around one dispatch: the contour switch, whether the dispatch only
    plans, whether the stage holds a sub-plan the user approved (the child then starts executing
    at once), and whether a linked child was found for the run."""
    return {"linking_enabled": bool(linking_enabled), "planning_only": bool(planning_only),
            "approved_subplan": bool(approved_subplan), "linked": bool(linked)}


def entry_position(history) -> int | None:
    """The position of the child's execution entry in `history`, None when it has none."""
    for position, event in enumerate(history or ()):
        if isinstance(event, dict) and event.get("event") in ENTRY_EVENTS:
            return position
    return None


def execution_entry(history) -> str | None:
    """The timestamp of the child's execution entry as its history carries it, None when the
    child never entered execution or the event has no timestamp."""
    position = entry_position(history)
    if position is None:
        return None
    ts = history[position].get("ts")
    return ts if isinstance(ts, str) else None


def start_counts(history) -> dict:
    """The accepted plan submissions and the pair reviews `history` holds before the execution
    entry (all of it for a child that never entered). A submission the engine refused (it logs
    `verified=False`) is not counted. Cut by position, not by clock: history timestamps carry
    whole seconds, so events of the entry's own second are told apart by their order."""
    position = entry_position(history)
    before = list(history or ())[:position] if position is not None else list(history or ())
    events = [e for e in before if isinstance(e, dict)]
    return {
        "plan_submissions": sum(e.get("event") == SUBMISSION_EVENT and e.get("verified") is not False
                                for e in events),
        "review_pairs": sum(
            e.get("event") == REVIEW_EVENT and plan_review_pair_scope(str(e.get("scope") or "")) is not None
            for e in events),
    }


def note_child_start(run: dict, child_history) -> None:
    """Write the child's start record into its run: the execution entry, the counts before it,
    and the `linked` flag, from the history as it is now. Called again on the run that holds
    the child when a later dispatch resumes the same session (`cli_dispatch._end_child_run`)."""
    run["execution_entry"] = execution_entry(child_history)
    run["start_counts"] = start_counts(child_history)
    flags = dict(run.get("link_flags") or {})
    flags["linked"] = True
    run["link_flags"] = flags


def kept_run(run: dict, *, resumed_child: str | None = None) -> None:
    """Close `run` where it began and mark it as having no linked child: a dispatch that left
    no child of its own (the switch was off, the spawn was unlinked, or it resumed a session an
    earlier run already holds). It stays in `effort_child_runs` so the report can show the
    dispatch beside its stage, and it adds no minutes to `child_run_intervals` and no open run
    for the prompt hook to leave a gap to; `NO_LINKED_CHILD_KEY` tells readers that count a
    run as a child's effort to skip it. `resumed_child` names the earlier-held session."""
    run["ended"] = run["started"]
    run[NO_LINKED_CHILD_KEY] = True
    if resumed_child:
        run["resumed_child"] = resumed_child


def switched_off_run(stage_index: int, now: float, dispatcher_pid: int, flags: dict) -> dict:
    """The run a dispatch made with the contour switch off leaves (see `kept_run`)."""
    run = {"child_session": None, "stage_index": stage_index, "started": now, "ended": now,
           "dispatcher_pid": dispatcher_pid, "link_flags": dict(flags)}
    kept_run(run)
    return run


def is_kept_run(run) -> bool:
    return isinstance(run, dict) and bool(run.get(NO_LINKED_CHILD_KEY))
