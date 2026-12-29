"""OpenCode's events in the form the host-neutral rules take.

The gate bridge asks three Core rules directly: it turns OpenCode's own event into the
rule's event here and hands it to `opencode-rule.py`. The hook files of the same rules
translate Claude Code's payload and are not run for OpenCode.
"""
from __future__ import annotations

from dataclasses import asdict

from lib import opencode_events as oe
from lib.opencode_turn import SHELL_COMMAND_IN
from lib.rules.event import CommandRun, FileChange, Host, TurnEnd

PLAN_GATE = "plan_gate"
CANON_GUARD = "canon_guard"
TURN_END = "turn_end"

RULE_OF_HOOK = {
    "hook-state-gate.py": PLAN_GATE,
    "hook-guard-canon-readonly.py": CANON_GUARD,
    "hook-turn-end-gate.py": TURN_END,
}

HOST = Host(
    question_tool="OpenCode `question` call",
    background_waiter="shell(background:true)",
    scheduled_job=None,
    escalation_rule="CLAUDE.md § Escalation",
)

_FILE_TOOLS = frozenset({"write", "edit", *oe.EDITOR_TOOLS})


def file_change(data: dict, session: str | None) -> FileChange:
    if data["tool"] not in _FILE_TOOLS:
        raise ValueError(f"no rule event is known for a call of the tool {data['tool']!r}")
    return FileChange((_path(data["input"].get("path"), data.get("cwd")),), session)


def action(data: dict, session: str | None) -> CommandRun | FileChange:
    tool, args, directory = data["tool"], data["input"], data.get("cwd") or None
    if tool not in SHELL_COMMAND_IN:
        return file_change(data, session)
    if tool == "shell" and args.get("workdir") is not None:
        directory = _path(args["workdir"], directory)
    return CommandRun(args.get(SHELL_COMMAND_IN[tool]), directory)


def turn_end(data: dict, session: str | None, turn: dict | None) -> TurnEnd:
    """``turn`` is what `opencode_turn.read` answered: None leaves everything the turn held unknown."""
    stopped = {"repeated_stop": bool(data.get("stop_hook_active")), "session_id": session, "conversation": session}
    if turn is None:
        return TurnEnd(said_by_user=None, said_by_agent=None, skills_used=None, asked_user=None,
                       started_long_job=None, armed_wake_up=None, sought_closure=None, **stopped)
    calls = turn["calls"]
    asked = any(call["asked"] for call in calls)
    return TurnEnd(
        said_by_user=turn["said_by_user"],
        said_by_agent="\n".join(turn["texts"].values()),
        skills_used=frozenset(call["skill"] for call in calls if call["skill"]),
        asked_user=asked,
        started_long_job=any(call["long_job"] for call in calls),
        armed_wake_up=any(call["waiting"] for call in calls),
        sought_closure=asked or any(call["sleeping"] for call in calls),
        **stopped,
    )


def rule_event(rule: str, data: dict, session: str | None, turn: dict | None) -> CommandRun | FileChange | TurnEnd:
    if rule == TURN_END:
        return turn_end(data, session, turn)
    return file_change(data, session) if rule == PLAN_GATE else action(data, session)


def dump(event: CommandRun | FileChange | TurnEnd) -> dict:
    fields = asdict(event)
    if fields.get("skills_used") is not None:
        fields["skills_used"] = sorted(fields["skills_used"])
    return fields


def load(rule: str, fields: dict) -> CommandRun | FileChange | TurnEnd:
    if rule == TURN_END:
        skills = fields["skills_used"]
        return TurnEnd(**{**fields, "skills_used": None if skills is None else frozenset(skills)})
    if "command" in fields:
        return CommandRun(**fields)
    return FileChange(**{**fields, "paths": tuple(fields["paths"])})


def _path(given: str | None, directory: str | None) -> str:
    try:
        return oe.resolve_path(given, directory or "") or ""
    except oe.UnknownDirectory:
        return given or ""
