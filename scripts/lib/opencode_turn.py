"""The turn an OpenCode session is in, held between the events that make it up.

OpenCode announces a turn piece by piece: the user's message, each tool call, each text of
the agent. The end-of-turn rule asks about all of it at once, so the bridge notes every
piece here as it passes. One small file per session holds the user's message, the agent's
texts and, for each call, only the answers the rule needs: no argument, output or
attachment of a call is written down.

A turn that could not be noted in full is worse than none, because the rule would judge
what is left of it. So a failed write takes the whole record away, and nothing is added to
a session whose opening message was not seen; the turn then counts as unknown.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Callable

import long_job_detect
import timer_arm_detect
from lib import opencode_events as oe
from lib.rules.event import SATISFYING_SKILLS

SHELL_COMMAND_IN = {"shell": "command", "execute": "code"}
_SKILL_NAMED_IN = {"skill": "id", "subagent": "agent"}


def record_path(transcript: Path) -> Path:
    """The record of the session whose shadow transcript is ``transcript``."""
    return transcript.with_name(f"{transcript.stem}.turn.json")


def note(path: Path, event: str, data: dict) -> None:
    """Add what one event brings to the turn. An event that brings nothing changes nothing."""
    if event == "session.prompt":
        text = (data.get("prompt") or {}).get("text") or ""
        if text.strip():
            _change(path, lambda _: {"said_by_user": text, "calls": [], "texts": {}})
    elif event == "tool.execute.before":
        # A list, not a table by id: the id comes from the model's provider, which may give two calls the same.
        given = data.get("input")
        call = {"id": data.get("id"), **_facts_of_call(data["tool"], given if isinstance(given, dict) else {})}
        _change(path, lambda turn: turn and {**turn, "calls": [*turn["calls"], call]})
    elif event == oe.TEXT_EVENT:
        text = data.get("text")
        if isinstance(text, str) and text.strip():
            message, ordinal = data.get("assistantMessageID"), data.get("ordinal")
            key = f"unnamed:{uuid.uuid4().hex}" if message is None or ordinal is None else f"{message}:{ordinal}"
            # A text announced again keeps its first wording and its place.
            _change(path, lambda turn: turn if turn is None or key in turn["texts"] else {
                **turn, "texts": {**turn["texts"], key: text}})


def forget_call(path: Path, call_id: str | None) -> None:
    """Take a refused call out of the turn: it did not happen."""
    if call_id is not None:
        _change(path, lambda turn: turn and {
            **turn, "calls": [call for call in turn["calls"] if call["id"] != call_id]})


def read(path: Path) -> dict | None:
    """``{"said_by_user", "calls", "texts"}`` of the current turn, or None when it is not known."""
    try:
        turn = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(turn, dict) or not isinstance(turn.get("said_by_user"), str):
        return None
    if not isinstance(turn.get("calls"), list) or not isinstance(turn.get("texts"), dict):
        return None
    return turn


def _facts_of_call(tool: str, args: dict) -> dict:
    command = str(args.get(SHELL_COMMAND_IN.get(tool)) or "")
    waiting = tool == "shell" and args.get("background") is True
    return {
        "asked": tool == "question",
        "long_job": bool(long_job_detect.detect(command)),
        "waiting": waiting,
        "sleeping": waiting and timer_arm_detect.sleeps(command),
        "skill": _satisfying_skill(args.get(_SKILL_NAMED_IN.get(tool))),
    }


def _satisfying_skill(name) -> str | None:
    return name if isinstance(name, str) and name in SATISFYING_SKILLS else None


def _change(path: Path, change: Callable[[dict | None], dict | None]) -> None:
    try:
        with oe.transcript_lock(path):
            before = read(path)
            after = change(before)
            if after is not None and after != before:
                oe.atomic_write(str(path), json.dumps(after).encode("utf-8"))
    except BaseException:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
