"""The child start: what a dispatch's run records of the child's entry into execution.

Difficulty removed: a linked child's planning before it executes (plan submissions, pair
reviews, tool calls, the spend of both) was not told apart from its execution, so the cost of a
stage's planning could be neither read per child nor compared with the cost of the work. A run
in the parent's `effort_child_runs` now carries the child's execution entry -- the timestamp of
the first history event with which the child began carrying out its stage -- the link flags the
dispatch was made with, and the counts the child's history holds before that entry. The tool
calls and the cost are cut at the same timestamp by `agent-report.py child_start`.

Pure and stdlib-only: the dispatcher and the report read the same history the same way.
"""
from __future__ import annotations

# A child begins executing with the first of these: the approved-sub-plan start, or the
# ordinary move into its first stage.
ENTRY_EVENTS = ("start_approved", "next_stage")
SUBMISSION_EVENT = "submit_plan"
REVIEW_EVENT = "plan_review"
# The scope prefix `state.plan_review_pair_scope` gives a review of one pair of stages.
REVIEW_PAIR_SCOPE_PREFIX = "topo:"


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
    """The plan submissions and the pair reviews `history` holds before the execution entry (all
    of it for a child that never entered). Cut by position, not by clock: history timestamps
    carry whole seconds, so events of the entry's own second are told apart by their order."""
    position = entry_position(history)
    before = list(history or ())[:position] if position is not None else list(history or ())
    events = [e for e in before if isinstance(e, dict)]
    return {
        "plan_submissions": sum(e.get("event") == SUBMISSION_EVENT for e in events),
        "review_pairs": sum(
            e.get("event") == REVIEW_EVENT and str(e.get("scope") or "").startswith(REVIEW_PAIR_SCOPE_PREFIX)
            for e in events),
    }


def note_child_start(run: dict, child_history) -> None:
    """Write the child's start record into its run: the execution entry, the counts before it,
    and the `linked` flag. A re-dispatch of the same child rewrites it from the history now."""
    run["execution_entry"] = execution_entry(child_history)
    run["start_counts"] = start_counts(child_history)
    flags = dict(run.get("link_flags") or {})
    flags["linked"] = True
    run["link_flags"] = flags


def switched_off_run(stage_index: int, now: float, dispatcher_pid: int, flags: dict) -> dict:
    """The run a dispatch made with the contour switch off leaves: closed where it began, with
    no child, so it adds no minutes to `child_run_intervals` and no open run for the prompt hook
    to leave a gap to."""
    return {"child_session": None, "stage_index": stage_index, "started": now, "ended": now,
            "dispatcher_pid": dispatcher_pid, "link_flags": dict(flags)}
