#!/usr/bin/env python3
"""PreToolUse hook: keep canon checkouts read-only from a live agent session.

Translates Claude Code's event for lib/rules/canon_guard.py and writes its answer.

A call whose required argument is absent, mistyped, or a relative file path is REFUSED, not allowed: the
hook cannot tell what it writes (docs/operations/hook-unparsable-input-inventory.toml). A payload that is
not a JSON object, a command whose answer depends on a relative `cwd`, and any error inside the rule are
allowed. Always exits 0 — a hook crash must never wedge the workflow.

DENY is signaled with the PreToolUse permissionDecision JSON on stdout (mirrors
hook-guard-destructive-rm.py):
  {"hookSpecificOutput": {"hookEventName": "PreToolUse",
   "permissionDecision": "deny", "permissionDecisionReason": "..."}}
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import hook_telemetry  # noqa: E402
from lib.rules import canon_guard  # noqa: E402
from lib.rules.event import CANNOT_JUDGE, REFUSE, CommandRun, FileChange, Host  # noqa: E402


def _unreadable_msg(field: str) -> str:
    return (
        f"canon-readonly: `{field}` of this call is absent, not the type the tool requires, or a relative "
        f"path, so the hook cannot tell whether it writes into canon. Claude Code never sends such a call; "
        f"it is refused instead of allowed."
    )


def decide(payload: dict) -> str | None:
    """Return a deny reason, or None to allow."""
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return _unreadable_msg("tool_input")

    if payload.get("tool_name", "") == "Bash":
        field = "command"
        command = tool_input.get("command")
        if not isinstance(command, str):
            command = None
        # os.getcwd() raises in a deleted directory, which must not turn the refusal of a
        # call without a command into an allowed one.
        cwd = payload.get("cwd") or (None if command is None else os.getcwd())
        event = CommandRun(command, cwd)
    else:
        field = "file_path"
        file_path = tool_input.get("file_path")
        event = FileChange((file_path if isinstance(file_path, str) else "",), payload.get("session_id"))

    decision = canon_guard.decide(event, Host())
    if decision.verdict == CANNOT_JUDGE and decision.missing != ("cwd",):
        return _unreadable_msg(field)
    return decision.reason if decision.verdict == REFUSE else None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0

    try:
        reason = decide(payload)
    except Exception:
        return 0

    if reason:
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }))
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-guard-canon-readonly"))
