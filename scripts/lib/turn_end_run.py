"""One run of the end-of-turn rule: how long its judges may take, and what is recorded about the run.

Every program that puts a finished turn to `lib/rules/turn_end.py` runs it through here, so
the limits have one place and the judge ledger and the engine see each of them alike."""
from __future__ import annotations

import json
import sys
import time
from typing import Callable

from agentctl import turn_mark
from lib import judge_budget, judge_ledger
from lib.rules import turn_end

# Whole-invocation deadline covering ALL judge calls one run makes, and the
# registration that must accommodate it (install-reminder-hooks.sh: this budget
# plus interpreter-start headroom). Larger than the single-judge gates' because
# this one invocation runs up to FOUR judges; before the first of these existed
# the hook was registered at 5s and called every judge with advisor's 8s
# default, under every one of these judges' own fastest measured runs — so
# every verdict was computed after the hook was already dead, or never
# computed at all.
#
# The height is a judgement (how long a turn end may be held); what is
# machine-checked against lib/judge_latency.py is the size inequality
# `required_budget_s("hook-turn-end-gate.py")` — the three earlier judges at
# their medians plus the last judge's floor plus one second of non-judge
# head-room — so the fourth judge is structurally REACHABLE on a typical turn
# rather than starved by the three ahead of it.
#
# This constant is sized ABOVE that median-based minimum, on the worst-case-safe
# posture: it must hold even when the three earlier judges each run their own
# full per-call ceiling rather than their median, which is the only way to
# guarantee the fourth judge is never converted from a timeout into a budget
# SKIP (a call dropped for want of remaining budget, recorded as
# `stage="budget"`, and indistinguishable from a healthy verdict in every
# timeout statistic). Concretely: ceil(feedback's ceiling) + ceil(binary_ask's
# ceiling) + ceil(silent_closure's ceiling) + outage's floor + head-room =
# 212 + 25 + 36 + 26 + 1 = 300, which leaves exactly outage's own floor uneaten
# in the worst case (300 - 212 - 25 - 36 = 27 >= 26). It is deliberately NOT the
# sum of the four per-call ceilings (212 + 25 + 36 + 55 = 328 before head-room):
# a budget covering four simultaneous worst cases including the outage tail
# would hold the turn boundary even longer to buy a co-occurrence never
# observed. silent_closure's own ceiling (36) is driven by a single outlier
# observation in its latency sample (34.78s, a genuine model call, not a
# fabricated fail-open) — see lib/judge_latency.py's row comment.
#
# 300 itself is a fixed whole-gate worst-case wait, not a derived minimum: the
# 2026-09-28 cap decision (samples/judge-latency/field-cap-decision.json) set
# it directly (a 300 s ceiling; an occasional 5-minute wait is acceptable) after
# merging field-inputs-sample.json's 32 real calls per judge into
# feedback_signal, binary_ask and deferring_disposition's rows with zero
# outliers excluded (exclude nothing). feedback_signal's cap (212) is
# the remainder of 300 after the other four terms; binary_ask's cap (25) is
# its merged row's own `call_ceiling_s`.
TURN_JUDGE_BUDGET_S = 300

# Per-judge ceiling and floor, one pair per call site. They are NOT one shared
# pair: these four judges answer different prompts and their measured latencies
# differ (lib/judge_latency.py), so a shared ceiling would either truncate the
# slow judge or let the fast one hold budget it cannot use, and a shared floor
# would skip a call the remainder could in fact have carried. Ceiling is at
# least that judge's `ceil(max) + 1`, floor its `ceil(p90)` — both computed per
# row, and the test-suite asserts each constant is `>=` (ceiling) or `==`
# (floor) what the rule computes. The ceilings carry the same `>=` slack shape
# ca7c7e0 established for hook-plan-delivery-gate.py rather than sitting at
# equality: a constant pinned by equality to a computed ceiling has no
# head-room at all against a population already observed to move twice.
TURN_FEEDBACK_CALL_CAP_S = 212
TURN_FEEDBACK_MIN_CALL_S = 18
TURN_BINARY_ASK_CALL_CAP_S = 25
TURN_BINARY_ASK_MIN_CALL_S = 19
TURN_SILENT_CLOSURE_CALL_CAP_S = 36
TURN_SILENT_CLOSURE_MIN_CALL_S = 7
TURN_OUTAGE_CALL_CAP_S = 55
TURN_OUTAGE_MIN_CALL_S = 26

# The budget object's OWN floor, a fallback only: every judge call names its
# judge's floor, so this is reached solely by a future call site that forgets to.
# It is the smallest of the four deliberately — the least restrictive value. A
# fallback that skipped a call the remainder could in fact have carried would be
# an invisible recall loss, while one that admits a slightly-too-small call is
# still bounded by that call's own timeout. silent_closure's floor (7) is now the
# smallest, not feedback_signal's (18) as before.
TURN_JUDGE_MIN_CALL_S = TURN_SILENT_CLOSURE_MIN_CALL_S


def open_budget() -> judge_budget.JudgeBudget:
    return judge_budget.JudgeBudget(TURN_JUDGE_BUDGET_S, TURN_JUDGE_MIN_CALL_S, clock=time.monotonic)


def limits(budget: judge_budget.JudgeBudget) -> turn_end.Limits:
    return turn_end.Limits(
        budget=budget,
        feedback_signal=turn_end.JudgeLimit(TURN_FEEDBACK_CALL_CAP_S, TURN_FEEDBACK_MIN_CALL_S),
        binary_ask=turn_end.JudgeLimit(TURN_BINARY_ASK_CALL_CAP_S, TURN_BINARY_ASK_MIN_CALL_S),
        silent_closure=turn_end.JudgeLimit(TURN_SILENT_CLOSURE_CALL_CAP_S, TURN_SILENT_CLOSURE_MIN_CALL_S),
        outage_escalation=turn_end.JudgeLimit(TURN_OUTAGE_CALL_CAP_S, TURN_OUTAGE_MIN_CALL_S),
    )


def run(decide: Callable[[dict, judge_budget.JudgeBudget], "dict | None"]) -> int:
    """Read the event from stdin, print the refusal `decide` gives, record the run. Always 0.

    The event names its session in `session_id`; everything else in it is for `decide`.
    The caller has already left if it runs inside a judge's own subprocess."""
    judge_ledger.hook_start("turn_end")
    # Opened first, before stdin is even read, so the deadline honestly covers
    # reading the turn too — not only the judge calls. Under its own try,
    # matching every other step below.
    try:
        budget = open_budget()
    except Exception:
        return 0  # fail-open — a hook must never wedge the session
    try:
        event = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(event, dict):
        return 0
    judge_ledger.source_from_payload(event)
    try:
        directive = decide(event, budget)
        has_directive = directive is not None
        judge_ledger.final(has_directive=has_directive)
        emit_ok = True
        try:
            if has_directive:
                print(json.dumps(directive, ensure_ascii=True))
        except Exception:
            emit_ok = False
        judge_ledger.emitted(ok=emit_ok, had_directive=has_directive)
    except Exception as exc:
        judge_ledger.discarded(reason=repr(exc))
        return 0  # fail-open — a hook must never wedge the session
    if not has_directive:
        try:
            turn_mark.record_turn_end(event.get("session_id") or "", time.time())
        except Exception:
            pass
    return 0
