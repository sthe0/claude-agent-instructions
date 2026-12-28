"""The host-neutral form a hook rule takes and returns.

A rule module is entered through `decide(event, host)`. The hook file translates its
host's event into one of the events below, and the Decision into the host's answer.

A field is None when the host's event did not carry the fact. A rule that needs the
fact then answers `cannot_judge` with its name; it never reads None as "no"."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

ALLOW = "allow"
REMIND = "remind"
CANNOT_JUDGE = "cannot-judge"
REFUSE = "refuse"

_BY_WEIGHT = (ALLOW, REMIND, CANNOT_JUDGE, REFUSE)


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
class Host:
    """The names of a host's actions that a refusal text mentions."""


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
