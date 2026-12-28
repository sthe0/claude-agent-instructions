"""A plan is not approved in the turn that submitted it: the user has not seen it yet.

Two observers know where a turn ends. The marks are the times a host leaves beside the engine
session, the end of a turn and a message of the user (agentctl/turn_mark.py): the engine reads
them on any host. The session log knows where the current turn started: only a hook is given it.
A mark can be missing and a log can show an old turn, so where both speak, one saying "the same
turn" is enough to refuse.
"""
from __future__ import annotations

from typing import NamedTuple

SAME_TURN, LATER_TURN, NOT_KNOWN = "same turn", "later turn", "not known"

REFUSAL = (
    "the plan was submitted this same turn — it cannot have rendered to the "
    "user yet (pre-tool-call text may never render); deliver the plan as this "
    "turn's FINAL text message and ask for approval next turn"
)
PLAIN_WORDS_EXIT = (
    ". If the user has seen the plan, they can answer in plain words, and the agent records "
    "that answer with `agentctl confirm-delivery`"
)
ENGINE_REFUSAL = (
    "the plan was submitted in this same turn, so the user cannot have answered it yet — "
    "approval needs a new message from the user after the plan was shown, or `confirm-delivery "
    "--by <who> --note <their words> --escape-reason <reason>`, which records the word of a "
    "person who saw the plan; the agent cannot give that word itself"
)
ENGINE_NOT_KNOWN = (
    "the engine could not tell whether the plan was submitted in this same turn: the session "
    "has no turn marks, or no time of submission. An approval counts only as the user's answer "
    "to the plan they were shown"
)


class TurnMarks(NamedTuple):
    turn_end: float | None = None
    user_message: float | None = None


NO_MARKS = TurnMarks()


def turn_by_marks(plan_submitted_ts: float | None, marks: TurnMarks) -> str:
    if plan_submitted_ts is None or marks == NO_MARKS:
        return NOT_KNOWN
    if marks.user_message is not None and marks.user_message > plan_submitted_ts:
        return LATER_TURN
    if marks.turn_end is not None and marks.turn_end >= plan_submitted_ts:
        return LATER_TURN
    return SAME_TURN


def same_turn_by_log(
    plan_submitted_ts: float,
    last_user_prompt_ts: float | None,
    turn_start_ts: float | None,
) -> bool:
    """`last_user_prompt_ts` stands in for the start of the turn when there is no log."""
    if turn_start_ts is not None:
        return plan_submitted_ts >= turn_start_ts
    if last_user_prompt_ts is not None:
        return plan_submitted_ts >= last_user_prompt_ts
    return False


def refusal(
    plan_submitted_ts: float,
    last_user_prompt_ts: float | None,
    turn_start_ts: float | None,
    marks: TurnMarks,
) -> str | None:
    """The refusal of an approval question asked now, or None."""
    by_log = same_turn_by_log(plan_submitted_ts, last_user_prompt_ts, turn_start_ts)
    by_marks = turn_by_marks(plan_submitted_ts, marks)
    if by_marks == SAME_TURN and not by_log:
        return REFUSAL + PLAIN_WORDS_EXIT
    if by_marks == LATER_TURN and turn_start_ts is None:
        return None
    return REFUSAL if by_log else None
