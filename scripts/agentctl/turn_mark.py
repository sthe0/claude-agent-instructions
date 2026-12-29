"""The turn marks of a session: when a turn last ended and when the user last wrote.

They stand in `<session>.turn.json` beside the state file, so that the engine can tell the turn
that submitted a plan from a later one on a host whose session log it cannot read
(lib/rules/plan_turn.py). A host writes them through its hooks, one mark at a time. A file that
cannot be read is the same as no marks, and a mark that cannot be written changes no answer.
"""
from __future__ import annotations

import fcntl
import math
import os
from pathlib import Path

from lib import config_root, engine_session_binding
from lib.rules.plan_turn import TurnMarks

from . import delivery

_TURN_END = "turn_end_ts"
_USER_MESSAGE = "user_message_ts"


def path_for(state_file: Path) -> Path:
    return state_file.with_suffix(".turn.json")


def read(state_file: Path) -> TurnMarks:
    data = delivery._read(path_for(state_file))
    return TurnMarks(_time(data.get(_TURN_END)), _time(data.get(_USER_MESSAGE)))


def _time(value: object) -> float | None:
    usable = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if usable else None


def record_turn_end(harness_session: str, now: float) -> None:
    _record(harness_session, _TURN_END, now)


def record_user_message(harness_session: str, now: float) -> None:
    _record(harness_session, _USER_MESSAGE, now)


def _record(harness_session: str, field: str, now: float) -> None:
    """Mark every open engine session the conversation drives, or its own when it is bound to
    none. A closed child's state directory takes no new file."""
    for session in engine_session_binding.driven_sessions(harness_session) or [harness_session]:
        state_file = config_root.resolve_agentctl_state_file(session)
        if state_file is None or delivery._read(state_file).get("node") == "CLOSED":
            continue
        try:
            _write(path_for(state_file), field, now)
        except OSError:
            pass


def _write(target: Path, field: str, now: float) -> None:
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        delivery._publish(target, delivery._read(target) | {field: now})
    finally:
        os.close(directory)


def delete(state_file: Path) -> None:
    try:
        path_for(state_file).unlink()
    except OSError:
        pass
