#!/usr/bin/env python3
"""PreToolUse hook: make the agentctl plan-approval gate non-skippable.

This file translates Claude Code's event for the rule in lib/rules/plan_gate.py, which
says which file changes a session may make, and writes the rule's answer back.

DENY is signaled with the PreToolUse permissionDecision JSON on stdout:
  {"hookSpecificOutput": {"hookEventName": "PreToolUse",
   "permissionDecision": "deny", "permissionDecisionReason": "..."}}

Always exits 0 — a hook crash must never wedge the workflow. Any unexpected error,
missing/corrupt state, or non-production path falls through to allow.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import hook_telemetry  # noqa: E402
from lib.rules import plan_gate  # noqa: E402
from lib.rules.event import REFUSE, FileChange, Host  # noqa: E402
# agentctl/plan_edit.py and the tests take these names from this file.
from lib.rules.plan_gate import (  # noqa: E402,F401
    OWN_SESSION_ENV, diagnosing_plan_write_ok, driven_engine_session, foreign_plan_owner,
    gate_decision, has_own_contour_signal, linked_decision, recursion_depth,
)


def deny_with(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    tool_name = payload.get("tool_name", "")
    if tool_name not in ("Edit", "Write"):
        return 0

    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path") or ""
    session_id = payload.get("session_id") or None

    decision = plan_gate.decide(FileChange((file_path,), session_id), Host())
    # A change the rule cannot judge is allowed: Claude Code never sends an edit without
    # a path or a session, and this gate has always let such a call through.
    if decision.verdict == REFUSE:
        deny_with(decision.reason)
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-state-gate"))
