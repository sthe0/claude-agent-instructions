#!/usr/bin/env python3
"""Ask one host-neutral rule about an OpenCode event.

    opencode-rule.py plan_gate|canon_guard|turn_end  < event.json

Run by the gate bridge in place of the hook file of that rule. Stdin is the rule's own
event (`lib/opencode_rules.py`, `dump`), not a hook payload. A refusal is printed in the
JSON a hook prints, which is what the bridge reads; silence allows. A failure exits 1,
which the bridge takes as no opinion, as it does for a hook.

Telemetry and the judge ledger keep the names of the hook files, so a rule is counted
under one name on every host.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import hook_telemetry, judge_ledger  # noqa: E402
from lib import opencode_rules as rules  # noqa: E402
from lib.host_llm import JUDGE_CHILD_ENV_VAR  # noqa: E402
from lib.opencode_events import HARNESS_SESSION_ENV  # noqa: E402
from lib.rules.event import CANNOT_JUDGE, REFUSE  # noqa: E402


def plan_gate() -> int:
    from lib.rules import plan_gate as rule

    decision = rule.decide(rules.load(rules.PLAN_GATE, json.load(sys.stdin)), rules.HOST)
    if decision.verdict == REFUSE:
        _deny_call(decision.reason)
    return 0


def canon_guard() -> int:
    from lib.rules import canon_guard as rule

    decision = rule.decide(rules.load(rules.CANON_GUARD, json.load(sys.stdin)), rules.HOST)
    if decision.verdict == REFUSE:
        _deny_call(decision.reason)
    elif decision.verdict == CANNOT_JUDGE and decision.missing != ("cwd",):
        _deny_call(f"canon-readonly: this call does not say {' or '.join(decision.missing)}, so it cannot be "
                   "told whether it writes into canon. It is refused instead of allowed.")
    return 0


def turn_end() -> int:
    if os.environ.get(JUDGE_CHILD_ENV_VAR):
        return 0  # a sandboxed judge subprocess, not a real user turn — allow, no opinion
    try:
        from agentctl import advisor
        from lib import turn_end_run
        from lib.rules import turn_end as rule
    except BaseException as exc:
        judge_ledger.import_failed("turn_end", f"{type(exc).__name__}: {exc}")
        raise

    def refusal(event: dict, budget) -> dict | None:
        decision = rule.decide(
            rules.load(rules.TURN_END, event), rules.HOST,
            model=advisor.subprocess_runner, binary_ask_judge=advisor.judge_binary_ask,
            load_state=rule.load_agentctl_state, limits=turn_end_run.limits(budget),
        )
        return {"decision": "block", "reason": decision.reason} if decision.verdict == REFUSE else None

    return turn_end_run.run(refusal)


def _deny_call(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))


ASK = {rules.PLAN_GATE: plan_gate, rules.CANON_GUARD: canon_guard, rules.TURN_END: turn_end}


def main(argv: list[str]) -> int:
    rule = argv[0]
    [hook] = [hook for hook, asked in rules.RULE_OF_HOOK.items() if asked == rule]
    event = "Stop" if rule == rules.TURN_END else "PreToolUse"
    session = os.environ.get(HARNESS_SESSION_ENV) or "unknown"
    return hook_telemetry.run(ASK[rule], mechanism=Path(hook).stem, subject=(event, session))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
