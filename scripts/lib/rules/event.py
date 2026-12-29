"""The host-neutral form a hook rule takes and returns.

A rule module is entered through `decide(event, host)`. The hook file translates its
host's event into one of the events below, and the Decision into the host's answer.

A field is None when the host's event did not carry the fact. A rule that needs the
fact answers `cannot_judge` with its name; turn_end names the one kept exception."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

ALLOW = "allow"
REMIND = "remind"
CANNOT_JUDGE = "cannot-judge"
REFUSE = "refuse"

_BY_WEIGHT = (ALLOW, REMIND, CANNOT_JUDGE, REFUSE)

# Skills whose use in a turn satisfies the self-improvement discipline.
SATISFYING_SKILLS = frozenset({"self-improvement", "overcome-difficulty"})


@dataclass(frozen=True)
class CommandRun:
    """A command about to run."""

    command: str | None
    cwd: str | None


@dataclass(frozen=True)
class FileChange:
    """Files about to be changed by one action of a session."""

    paths: tuple[str, ...]
    session_id: str | None


@dataclass(frozen=True)
class TurnEnd:
    """An agent's turn that has ended and is about to hand control back."""

    said_by_user: str | None
    """The message that opened the turn."""
    said_by_agent: str | None
    """The agent's own text since that message."""
    skills_used: frozenset[str] | None
    """The Core skills used in the turn."""
    asked_user: bool | None
    """Whether the agent asked through the host's question tool."""
    started_long_job: bool | None
    armed_wake_up: bool | None
    """Whether something will call the agent back when that job ends."""
    sought_closure: bool | None
    """Whether the turn already asked the user to close, or scheduled that question."""
    repeated_stop: bool | None
    """Whether the host is stopping again after a turn-end refusal."""
    session_id: str | None
    conversation: str | None
    """What stays the same across the stops of one conversation. An adapter gives this
    and session_id as text or None, never as another type the host reported."""


@dataclass(frozen=True)
class Host:
    """The names of a host's actions and rules that a refusal text mentions.

    `scheduled_job` is None on a host that has no scheduler: a text then advises none,
    and leaves out the caveat about scheduled wake-ups with it."""

    question_tool: str = "ask-the-user action"
    background_waiter: str = "background command"
    scheduled_job: str | None = "scheduled job"
    wake_up_caveat: str = "a scheduled wake-up does not count"
    escalation_rule: str = "The escalation rule"


@dataclass(frozen=True)
class Decision:
    verdict: str
    reason: str = ""
    missing: tuple[str, ...] = ()


def allow() -> Decision:
    return Decision(ALLOW)


def refuse(reason: str) -> Decision:
    return Decision(REFUSE, reason=reason)


def remind(reason: str) -> Decision:
    return Decision(REMIND, reason=reason)


def cannot_judge(missing: Iterable[str]) -> Decision:
    return Decision(CANNOT_JUDGE, missing=tuple(missing))


def strictest(decisions: Iterable[Decision]) -> Decision:
    """The answer for one event that touches several files: what forbids one of them
    forbids the event. Among equals the first wins."""
    return max(decisions, key=lambda d: _BY_WEIGHT.index(d.verdict), default=allow())
