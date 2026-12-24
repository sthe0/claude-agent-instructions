#!/usr/bin/env python3
"""PreToolUse hook (matcher: AskUserQuestion): deny a plan-approval-node ask
until the plan has actually been SHOWN to the user — not merely submitted, not
merely registered as a presentation receipt, but landed as a completed turn's
final text message. On positive verification it also STAMPS a delivery
receipt (agentctl/delivery.py) that cmd_approve requires before it will record
approval at all.

Two failures this hook now guards against (2026-07-01..02 "Я не вижу плана",
and the finding that motivated this extension):

1. SAME-TURN ask (the original defect): a plan-approval ask fired in the very
   turn the plan was submitted. The primary observable is the session
   transcript's latest turn-boundary (a real user prompt OR a `queued_command`
   attachment entry — the shape a background task-notification uses to open a
   new turn without firing UserPromptSubmit); the legacy last_user_prompt_ts/
   plan_submitted_ts state-timestamp pair is a fallback for when the
   transcript is unavailable. This check is UNCHANGED below.

2. NEVER-SHOWN ask (this extension's reason to exist): the same-turn check
   alone cannot tell "shown in an earlier turn" from "NEVER shown" — both are
   byte-identical to it (turn_start_ts > plan_submitted_ts in both cases), and
   both ALLOW. THE TRAP: the transcript faithfully RECORDS assistant text that
   was never RENDERED — an assistant message can carry [text, tool_use] in one
   entry's content blocks, and that leading text is pre-tool-call text the
   harness may never show. A naive substring search over the transcript would
   therefore ALLOW the very bypass this check exists to kill. So delivery is
   provable only via lib.transcript_turns.delivered_final_texts: TERMINAL
   POSITION, at BLOCK granularity (not entry granularity), in a COMPLETED
   turn, with the landing strictly AFTER the presentation receipt's
   presented_ts (so a re-registration of already-delivered bytes cannot
   substitute for a fresh delivery — see _receipt_stale_reason and the
   post-dating loop in gate_decision).

NORMALIZED MATCH: the delivered-text comparison in _delivery_observed is a
two-tier check — exact substring first, then (only if that fails) a
normalized substring via text_shape.normalize_for_match: casefold, collapse
whitespace, and DROP every Unicode format character (category Cf). The
whitespace tiers cover incidental newline/casefold drift; the Cf tier covers
what a live session hit — a registered rendering of 7629 chars against a
delivered 7627, differing by one U+00AD SOFT HYPHEN the client had inserted
mid-word plus a trailing newline, which failed BOTH tiers and denied a
delivery that had happened. Nobody who authors the text can see such a
character, so no amount of care avoids it. Genuinely missing CONTENT (a
dropped word/line) still fails both tiers and still denies — normalization
tolerates reformatting, not omission.

The three reserved markers identify the requested action, never a user's
decision. For a live gate, check the exact presentation and persist proof
BEFORE forwarding its marked question. A confirmed delivery may be reused
only for the same presentation. A storage failure can then be retried
without losing an answer. AGENTCTL_DELIVERY_PREFLIGHT=0 restores permissive
handling of missing evidence by the hook. The engine still requires proof.

Unmarked questions keep the semantic classifier at PLAN_READY. If that
classifier is unavailable, unrelated questions pass through. The hook can
still observe an essence independently of classification. Post-approval
observation of ordinary questions never blocks. Unbound and unreadable
sessions have no enforceable gate here.

DENY is signaled with the PreToolUse permissionDecision JSON on stdout:
  {"hookSpecificOutput": {"hookEventName": "PreToolUse",
   "permissionDecision": "deny", "permissionDecisionReason": "..."}}

Always exits 0 — a hook crash must never wedge the workflow.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import hook_telemetry  # noqa: E402
from lib import judge_ledger  # noqa: E402

# judge_ledger itself must import cleanly above for this to record anything —
# it is stdlib-only (see its own module docstring) and is what every other
# import failure here needs a working ledger to be recorded against.
try:
    from agentctl import advisor as _advisor  # noqa: E402
    from agentctl import delivery as _delivery  # noqa: E402
    from agentctl import gates as _gates  # noqa: E402
    from agentctl.state import PLAN_PRESENTATION_KIND_ESSENCE as _KIND_ESSENCE  # noqa: E402
    from agentctl.state import PLAN_PRESENTATION_KIND_ORDER as _KIND_ORDER  # noqa: E402
    from agentctl.state import PLAN_PRESENTATION_KIND_REPLAN_DIFF as _KIND_REPLAN_DIFF  # noqa: E402
    from agentctl.state import ORDER_AGREE_MARKER_PREFIX  # noqa: E402
    from agentctl.state import PLAN_PRESENTATION_KIND_SUBPLAN as _KIND_SUBPLAN  # noqa: E402
    from agentctl.state import SUBPLAN_MARKER_PREFIX  # noqa: E402
    from agentctl.state import order_agree_marker  # noqa: E402
    from agentctl.state import PlanPresentation as _PlanPresentation  # noqa: E402
    from agentctl.state import SessionState as _SessionState  # noqa: E402
    from agentctl.state import SHOW_FULL_PLAN_MARKER  # noqa: E402
    from agentctl.state import AUTHORIZE_REPLAN_MARKER  # noqa: E402
    # Imported directly rather than through a gates.py re-export (the route
    # _normalize_string takes): gates.py has no use of its own for this
    # normalizer, and a re-export exists to spare a module a second import,
    # not to become the address of everything text_shape holds.
    from agentctl import text_shape as _text_shape  # noqa: E402
    from lib import config_root  # noqa: E402
    from lib import engine_session_binding  # noqa: E402
    from lib import judge_budget  # noqa: E402
    from lib.host_llm import JUDGE_CHILD_ENV_VAR  # noqa: E402
    from lib.ask_text import flat_text  # noqa: E402
    from lib.transcript_turns import (  # noqa: E402
        delivered_final_texts,
        has_marker_option,
        latest_turn_start,
    )
except BaseException as exc:
    judge_ledger.import_failed("plan_delivery", f"{type(exc).__name__}: {exc}")
    raise

resolve_state_path = config_root.resolve_agentctl_state_file

# The only node this gate concerns itself with: the plan-approval hard gate.
GATED_NODE = "PLAN_READY"

# Nodes at which a presented essence can be re-presented before a replan (the
# premise gate refuses present-plan only after its blockers clear, and a changed
# plan must be re-presented BEFORE replan, while the node is still APPROVED...
# DIAGNOSING). Outside GATED_NODE ordinary asks are observation-only.
# Explicit replan and order markers have their own presentation. A replan
# has no node precondition, so
# the set is listed, not derived.
STAMP_NODES = (GATED_NODE, "APPROVED", "PARTITIONED", "EXECUTING", "VERIFYING", "DIAGNOSING")

# Safe-by-default kill-switch: unset or any value other than "0" leaves the
# classifier enabled, matching every other semantic judge's env convention.
_APPROVAL_ASK_KILLSWITCH_ENV = "CLAUDE_APPROVAL_ASK_SEMANTIC"

# This hook's own whole-invocation judge budget — owned here rather than read
# off advisor._APPROVAL_ASK_TIMEOUT_S, mirroring how every sibling hook
# (_JUDGE_BUDGET_S, _ASK_JUDGE_BUDGET_S, _TURN_JUDGE_BUDGET_S) owns its budget
# independently of the judge function's own internal default.
#
# lib/judge_latency.py's ceiling rule, `ceil(max) + 1` over the merged n=64
# population (max 19.14s), is 21s — but this constant is no longer pinned to
# that ceiling by equality (it was, at 13s, and the population moved past it:
# a fresh n=32 sample taken after production started timing out ran
# 14.12-19.14s, entirely above the first sample's 11.42s max). 30s instead:
# this hook now joins the `>=` shape every OTHER single-call hook in this repo
# already uses (e.g. outage_escalation's ceiling of 27 under a budget of 30),
# which is what gives them slack over a ceiling computed from a population that
# has already been observed to move by ~70% within one day. The `>=` rule
# itself is enforced by
# test_a_single_call_hooks_budget_is_never_what_truncates_its_call in
# scripts/tests/test_judge_latency.py.
_APPROVAL_ASK_JUDGE_BUDGET_S = 30

# Below this remaining budget a judge call cannot plausibly finish and would
# only spend the wait on a guaranteed timeout; stop judging and fail open
# instead, exactly like every other unreachable-judge path in this hook. This
# is lib/judge_latency.py's floor rule, `ceil(p90)` over the merged n=64
# population — comfortably above the fastest run observed (5.88s), which is
# what makes a call started with exactly the floor left reachable rather than
# doomed.
_APPROVAL_ASK_JUDGE_MIN_CALL_S = 18

# SHOW_FULL_PLAN_MARKER is defined in agentctl.state (imported above) — the
# coordinator embeds it in a "show the full plan" option's label (or
# description). Stage 4/5 renderings are dialogue-language prose, so a
# natural-language keyword match ("покажи план" / "show the plan") would break
# the moment the dialogue is not the language it was written against. An ASCII
# bracketed literal is stable across every dialogue language and trivially
# greppable in coordinator prompts/skills; the surrounding option
# label/description text is free-form.

_SAME_TURN_REASON = (
    "the plan was submitted this same turn — it cannot have rendered to the "
    "user yet (pre-tool-call text may never render); deliver the plan as this "
    "turn's FINAL text message and ask for approval next turn"
)
_NO_RECEIPT_REASON = (
    "no plan presentation is recorded for this plan — the plan must be shown "
    "to the user (present-plan --kind essence) before it can be approved"
)
_NOT_DELIVERED_REASON = (
    "the essence was registered but has not landed as a completed turn's "
    "final message since it was registered — arm the timer FIRST, then emit "
    "the rendering as this turn's FINAL text message, then ask for approval "
    "next turn"
)
_NO_MARKER_REASON = (
    f"this ask has no option carrying the {SHOW_FULL_PLAN_MARKER!r} marker — "
    "an ask at the plan-approval node must always offer to show the full "
    "plan; add an option whose label (or description) embeds the marker"
)


def load_gate_fields(path: Path) -> tuple[str | None, float | None, float | None] | None:
    """Return (node, plan_submitted_ts, last_user_prompt_ts). None on unreadable/
    corrupt state or a missing/non-string node, so main() falls through to allow."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    node = data.get("node")
    if not isinstance(node, str):
        return None
    plan_ts = data.get("plan_submitted_ts")
    plan_ts = plan_ts if isinstance(plan_ts, (int, float)) else None
    prompt_ts = data.get("last_user_prompt_ts")
    prompt_ts = prompt_ts if isinstance(prompt_ts, (int, float)) else None
    return node, plan_ts, prompt_ts


def _load_session_state(path: Path) -> _SessionState | None:
    """Full SessionState reconstruction — needed for plan_presentations,
    plan_path and weight_class, none of which load_gate_fields carries. This
    hook must import agentctl.delivery regardless (it is delivery.py's SOLE
    writer, per Stage 2/3's design); reading state through the same agentctl
    import family, rather than a second hand-rolled JSON reader, is then the
    cheaper consistency — the same choice hook-state-gate.py already made for
    its own heavier (gates.difficulty_blockers) path. Any read/parse/schema
    error -> None, same fail-open posture as load_gate_fields."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _SessionState.from_dict(data)
    except Exception:
        return None


def _receipt_stale_reason(state: _SessionState) -> str | None:
    """Check receipt binding without probing a proof we have yet to publish."""
    receipt = _gates._plan_presentation_for(state, _KIND_ESSENCE)
    if receipt is None:
        return _NO_RECEIPT_REASON
    return _gates._receipt_binding_blocker(receipt, state.plan_path, "plan presentation", state)


def _has_show_full_plan_option(tool_input: dict) -> bool:
    return has_marker_option(tool_input, SHOW_FULL_PLAN_MARKER)


def _same_turn_denied(
    plan_submitted_ts: float | None,
    last_user_prompt_ts: float | None,
    turn_start_ts: float | None,
) -> bool:
    """The same-turn predicate, shared by gate_decision (which must still deny
    on it) and decide() (which uses it to skip a judge call whose verdict
    gate_decision would discard anyway — see decide()'s own comment on this).
    plan_submitted_ts is None is deliberately NOT handled here: both callers
    already have their own no-plan-yet early-out ahead of this check."""
    if turn_start_ts is not None:
        return plan_submitted_ts >= turn_start_ts
    if last_user_prompt_ts is not None:
        return plan_submitted_ts >= last_user_prompt_ts
    return False


def _delivery_observed(
    receipt: _PlanPresentation | None,
    receipt_stale_reason: str | None,
    delivered_texts: list[tuple[str, float | None]] | None,
) -> bool:
    """Did the registered rendering LAND in a delivered final text, after the
    receipt registered it? The positive observation, and nothing else.

    Every input here is gathered independently of which ask is in flight, which
    is why this is a module-level function called ABOVE gate_decision's
    is_approval_ask short-circuit rather than a loop inside the approval-ask
    branch (see the module docstring's SCOPE paragraph).

    False on each of the three ways the observation is unavailable or negative,
    and they are not the same kind of thing: receipt is None and
    delivered_texts is None are MISSING observables, while a
    receipt_stale_reason is an observed negative — a receipt bound to a plan
    version other than the current one must never be certified, however
    convincingly its bytes appear in the transcript. All three return False
    because "not observed" and "observed absent" are both grounds not to
    certify; only the DENY verdict needs to tell them apart, and gate_decision
    keeps doing that.
    """
    if receipt is None or receipt_stale_reason is not None or delivered_texts is None:
        return False
    degraded_match = False
    for text, ts in delivered_texts:
        matched = receipt.rendering_text in text
        if not matched:
            # Tier 2: incidental whitespace/newline/casefold drift, and
            # invisible Cf characters inserted or dropped by the rendering
            # pipeline, must not trigger _NOT_DELIVERED_REASON —
            # normalize_for_match removes only things a reader cannot read, so
            # genuinely missing CONTENT (a dropped word/line) still fails this
            # tier too.
            matched = (
                _text_shape.normalize_for_match(receipt.rendering_text)
                in _text_shape.normalize_for_match(text)
            )
        if not matched:
            continue
        if ts is None:
            # The delivery landed but its own timestamp couldn't be parsed —
            # a missing observable on the DELIVERY side only (presented_ts
            # itself is a required PlanPresentation field and can never be
            # missing). Degrade to the match tier already established above
            # rather than wedging.
            degraded_match = True
            continue
        if ts > receipt.presented_ts:
            return True
    return degraded_match


def gate_decision(
    node: str,
    plan_submitted_ts: float | None,
    last_user_prompt_ts: float | None,
    turn_start_ts: float | None = None,
    *,
    presentation_active: bool = False,
    receipt: _PlanPresentation | None = None,
    receipt_stale_reason: str | None = None,
    delivered_texts: list[tuple[str, float | None]] | None = None,
    has_show_full_plan_option: bool = False,
    is_approval_ask: bool,
) -> tuple[str, str, bool]:
    """Pure decision. Returns ("allow"|"deny", reason, delivery_verified).

    is_approval_ask is required (no default): main() is the only production
    caller, and it always computes it via the classifier before calling in.
    False short-circuits to an allow — the classifier fails open toward "not
    the approval ask", so an absent/slow/malformed call can only widen what
    passes through, never deny a question the user needed answered. It does
    NOT short-circuit the certificate: _delivery_observed has already run by
    then, and its result rides out on that allow, because what the transcript
    shows has nothing to do with which ask is in flight.

    ALLOW != VERIFIED: delivery_verified is True ONLY when this call actually
    observed the rendering land (present — exact, or normalized for
    whitespace/newline/casefold drift and invisible Cf characters — in a
    delivered_final_texts entry that either post-dates the receipt's
    presented_ts, or — degraded — has an unparsable landing timestamp; see
    _delivery_observed). It is False on every deny, and on every fail-open
    allow that had no observation to carry (wrong node, no plan yet,
    presentation inactive, no receipt, stale receipt, unreadable transcript).
    main() must stamp iff delivery_verified, never merely
    `decision == "allow"` — the core allows for node != PLAN_READY and for
    plan_submitted_ts is None, and stamping on either would manufacture proof
    of a delivery that was never observed, for a plan the session may not even
    have.

    The same-turn check (unchanged from before this extension) runs first and
    can only DENY; the presentation/delivery checks below are ADDITIVE — they
    can add a further DENY but never relax the same-turn one.
    """
    if node not in STAMP_NODES:
        return "allow", "", False
    if plan_submitted_ts is None:
        return "allow", "", False

    if node != GATED_NODE:
        # Observe-only: nothing is denied outside the approval node.
        if not presentation_active:
            return "allow", "", False
        return "allow", "", _delivery_observed(receipt, receipt_stale_reason, delivered_texts)

    if _same_turn_denied(plan_submitted_ts, last_user_prompt_ts, turn_start_ts):
        return "deny", _SAME_TURN_REASON, False
    # Both turn_start_ts and last_user_prompt_ts missing: the same-turn check
    # itself has no observable, but delivered_texts below is an INDEPENDENT
    # observable (it re-reads the transcript on its own traversal), so we do
    # not fail open here — we fall through and let it decide.

    if not presentation_active:
        return "allow", "", False

    observed = _delivery_observed(receipt, receipt_stale_reason, delivered_texts)

    if not is_approval_ask:
        return "allow", "", observed
    if receipt is None:
        return "deny", _NO_RECEIPT_REASON, False
    if receipt_stale_reason is not None:
        return "deny", receipt_stale_reason, False
    if not has_show_full_plan_option:
        return "deny", _NO_MARKER_REASON, False
    if delivered_texts is None:
        # Transcript unreadable/absent: a missing observable, not an observed
        # negative — fail open, and (per the docstring above) do NOT stamp.
        return "allow", "", False

    if observed:
        return "allow", "", True
    return "deny", _NOT_DELIVERED_REASON, False


def deny_with(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }))


def _preflight() -> bool:
    return os.environ.get("AGENTCTL_DELIVERY_PREFLIGHT") != "0"


def _marked_kind(tool_input: dict) -> str:
    if has_marker_option(tool_input, ORDER_AGREE_MARKER_PREFIX):
        return _KIND_ORDER
    if has_marker_option(tool_input, AUTHORIZE_REPLAN_MARKER):
        return _KIND_REPLAN_DIFF
    if has_marker_option(tool_input, SUBPLAN_MARKER_PREFIX):
        return _KIND_SUBPLAN
    return _KIND_ESSENCE if _has_show_full_plan_option(tool_input) else ""


def _already_stamped(state_file: Path, receipt: _PlanPresentation) -> bool:
    return _delivery.matches(_delivery.read_stamp(state_file, kind=receipt.kind), receipt)


def _is_current(state: _SessionState, receipt: _PlanPresentation) -> bool:
    """Whether `receipt` is still the live one of its kind. Sub-plans have one per stage, told
    apart by the receipt's path."""
    if receipt.kind == _KIND_SUBPLAN:
        return receipt in state.plan_presentations
    return _gates._plan_presentation_for(state, receipt.kind) == receipt


def _stamp_delivery(state_file: Path, receipt: _PlanPresentation) -> bool:
    """Certify only an observation. Verify that the exact proof can be read back."""
    try:
        # A concurrent re-presentation must not lose its newer proof.
        current = _load_session_state(state_file)
        if current is None or not _is_current(current, receipt):
            return False
        if (_already_stamped(state_file, receipt)
                and not _gates.delivery_stamp_blocker(current, receipt, None)):
            return True  # preserve an existing human or channel confirmation
        _delivery.write_stamp(state_file, _delivery.bound_stamp(
            receipt, verified_ts=time.time(), source=_delivery.SOURCE_HOOK))
        return _already_stamped(state_file, receipt)
    except Exception:
        return False


def decide(payload: dict) -> tuple[str, str, Path | None, _PlanPresentation | None]:
    """Returns (decision, reason, state_file_path, receipt-to-stamp).

    Open the budget before reading the session and transcript. A matching
    existing proof wins as well as a fresh observation, without re-stamping.
    """
    budget = judge_budget.JudgeBudget(
        _APPROVAL_ASK_JUDGE_BUDGET_S, _APPROVAL_ASK_JUDGE_MIN_CALL_S, clock=time.monotonic
    )
    if payload.get("tool_name") != "AskUserQuestion":
        return "allow", "", None, None
    # The harness session may drive several engine sessions; the delivered bytes belong to
    # the one whose registered essence they are, so each candidate (most recently driven
    # first) is decided in turn and the first that verifies the delivery wins. Without a
    # verifying candidate the most recently driven session decides, as the production-edit
    # gate does. A harness session with nothing bound is its own engine session.
    harness = payload.get("session_id") or ""
    try:
        candidates = engine_session_binding.driven_sessions(harness)
    except Exception:
        candidates = []
    first: tuple[str, str, Path | None, _PlanPresentation | None] | None = None
    ask_judged: dict[str, bool] = {}
    for candidate in candidates or [harness]:
        result = _decide_session(payload, candidate, budget, ask_judged)
        if result[3] is not None or ask_judged.get("proved"):
            return result
        # A missing or unrelated recent session must not hide an older live
        # marked action. A later positive match still wins.
        if (first is None or (_preflight() and _marked_kind(payload.get("tool_input") or {})
                              and result[0] == "deny" and first[0] != "deny")):
            first = result
    assert first is not None
    return first


def _judge_approval_ask(payload: dict, budget: judge_budget.JudgeBudget) -> bool:
    ask_text = flat_text(payload.get("tool_input") or {})
    # Skipping the call on a False prefilter is safe because
    # judge_approval_ask runs this same prefilter internally
    # as its own second gate: the skip reproduces the same
    # False verdict that call would have returned anyway
    # (though not, when the kill-switch is set, the same
    # ledger record).
    prefilter_fired = _advisor.approval_ask_prefilter(ask_text)
    judge_ledger.entered("approval_ask", prefilter_fired=prefilter_fired)
    if not prefilter_fired:
        return False
    remaining_before_call, call_timeout = budget.remaining_and_timeout(
        _APPROVAL_ASK_JUDGE_BUDGET_S
    )
    if call_timeout is None:
        judge_ledger.decided(
            "approval_ask", stage="budget", verdict=False,
            reason="budget exhausted before call (fail-open)",
            remaining=remaining_before_call, threshold=None,
            ceiling=_APPROVAL_ASK_JUDGE_BUDGET_S,
        )
        return False
    is_approval_ask, _reason = _advisor.judge_approval_ask(
        ask_text,
        _advisor.subprocess_runner,
        enabled=os.environ.get(_APPROVAL_ASK_KILLSWITCH_ENV) != "0",
        timeout=call_timeout,
        remaining=remaining_before_call,
        ceiling=_APPROVAL_ASK_JUDGE_BUDGET_S,
    )
    return is_approval_ask


def _decide_session(
    payload: dict, session_id: str, budget: judge_budget.JudgeBudget, ask_judged: dict[str, bool],
) -> tuple[str, str, Path | None, _PlanPresentation | None]:
    """`decide` for one engine session. `ask_judged` carries the ask-text verdict across
    candidates, so the judge is called once per ask whichever session is decided."""
    sp = resolve_state_path(session_id)
    if sp is None:
        return "allow", "", None, None
    fields = load_gate_fields(sp)
    if fields is None:
        return "allow", "", sp, None
    node, plan_ts, prompt_ts = fields

    tool_input = payload.get("tool_input") or {}
    kind = _marked_kind(tool_input)
    other = kind in (_KIND_ORDER, _KIND_REPLAN_DIFF, _KIND_SUBPLAN)
    if not other and (node not in STAMP_NODES or plan_ts is None):
        return "allow", "", sp, None
    if kind == _KIND_ESSENCE and _preflight() and node != GATED_NODE:
        # A previous task's delivery cannot answer a newer plan approval.
        return "allow", "", sp, None

    raw = payload.get("transcript_path")
    path = Path(raw) if isinstance(raw, str) and raw else None
    turn = latest_turn_start(path) if path and node == GATED_NODE and plan_ts is not None else None
    if node == GATED_NODE and plan_ts is not None and _same_turn_denied(plan_ts, prompt_ts, turn):
        return "deny", _SAME_TURN_REASON, sp, None
    state = _load_session_state(sp)
    if state is None or (not other and not _gates.plan_presentation_active(state)):
        return "allow", "", sp, None
    if kind == _KIND_SUBPLAN:
        return "allow", "", sp, _subplan_receipt_verified(state, tool_input, path)

    guarded = bool(kind and _preflight() and (
        (kind == _KIND_ESSENCE and node == GATED_NODE)
        or (kind == _KIND_REPLAN_DIFF and _gates.replan_authorization_active(state))
        or (kind == _KIND_ORDER and (state.order_draft_path or _gates.order_agreement_active(state)))))
    receipt = _gates._plan_presentation_for(state, kind or _KIND_ESSENCE)
    if guarded or other:
        reason = _marked_problem(state, receipt, kind, tool_input)
        if reason:
            return ("deny", reason, sp, None) if guarded else ("allow", "", sp, None)
        assert receipt is not None
        prior = _delivery.read_stamp(sp, kind=kind)
        if (_delivery.matches(prior, receipt)
                and not _gates.delivery_stamp_blocker(state, receipt, None)):
            ask_judged["proved"] = True
            return "allow", "", sp, None
        texts = delivered_final_texts(path, since=receipt.presented_ts) if path else None
        if _delivery_observed(receipt, None, texts):
            return "allow", "", sp, receipt
        if guarded:
            reason = _NOT_DELIVERED_REASON.replace("the essence", "the " + kind)
            if texts is None:
                reason = "delivery transcript unavailable, retry verification before asking. " + reason
            return "deny", reason, sp, None
        return "allow", "", sp, None

    # Post-approval observation of ordinary asks needs neither judge nor
    # another transcript scan after the receipt has been certified.
    observe_only = node != GATED_NODE
    if observe_only and (receipt is None or _already_stamped(sp, receipt)):
        return "allow", "", sp, None
    if not observe_only and "verdict" not in ask_judged:
        ask_judged["verdict"] = _judge_approval_ask(payload, budget)
    stale = _receipt_stale_reason(state) if receipt else None
    texts = (delivered_final_texts(path, since=receipt.presented_ts)
             if path and receipt and not stale else None)
    decision, reason, verified = gate_decision(
        node, plan_ts, prompt_ts, turn, presentation_active=True,
        receipt=receipt, receipt_stale_reason=stale, delivered_texts=texts,
        has_show_full_plan_option=kind == _KIND_ESSENCE,
        is_approval_ask=not observe_only and ask_judged["verdict"])
    return decision, reason, sp, receipt if verified else None


def _marked_problem(state: _SessionState, receipt: _PlanPresentation | None,
                    kind: str, tool_input: dict) -> str | None:
    if receipt is None:
        if kind == _KIND_ESSENCE:
            return _NO_RECEIPT_REASON
        return f"no {kind} presentation recorded, run present-plan --kind {kind} before asking"
    if kind == _KIND_ORDER:
        digest = receipt.understanding_sha256
        if not digest or not has_marker_option(tool_input, order_agree_marker(digest)):
            return "order-agree marker does not match the presented understanding"
        return _gates.order_presentation_stale_reason(state, receipt)
    if kind == _KIND_REPLAN_DIFF:
        return _gates._receipt_binding_blocker(
            receipt, receipt.plan_path, "replan-diff presentation", state)
    return _receipt_stale_reason(state) or "; ".join(
        _gates.grants_approval_blockers(state, state.plan_path)) or None


def _subplan_receipt_verified(
    state: _SessionState, tool_input: dict, transcript: Path | None,
) -> _PlanPresentation | None:
    """The sub-plan receipt to stamp, or None. It is keyed by the ask's own marker: an option
    must carry the `[subplan:<stage>:<digest>]` anchor of the very sub-plan a receipt is bound
    to, and that receipt's rendering must have landed as a completed turn's final text after it
    was registered. Whether the sub-plan is still the one presented is `approve-subplan`'s
    check, as it reads the live record. Never denies — only certifies."""
    for receipt in reversed(state.plan_presentations):
        if receipt.kind != _KIND_SUBPLAN or not receipt.understanding_sha256:
            continue
        stage = receipt.plan_path.partition(":")[2]
        marker = f"{SUBPLAN_MARKER_PREFIX}{stage}:{receipt.understanding_sha256[:12]}]"
        if not has_marker_option(tool_input, marker):
            continue
        texts = (delivered_final_texts(transcript, since=receipt.presented_ts)
                 if transcript else None)
        if _delivery_observed(receipt, None, texts):
            return receipt
    return None


def main() -> int:
    if os.environ.get(JUDGE_CHILD_ENV_VAR):
        return 0  # a sandboxed judge subprocess, not a real user turn — allow, no opinion
    judge_ledger.hook_start("plan_delivery")
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    judge_ledger.source_from_payload(payload)

    try:
        decision, reason, sp, verified_receipt = decide(payload)
        if decision == "allow" and verified_receipt is not None:
            assert sp is not None
            if (not _stamp_delivery(sp, verified_receipt) and _preflight()
                    and _marked_kind(payload.get("tool_input") or {})):
                decision = "deny"
                reason = ("could not save delivery proof or the presentation changed. "
                          "Check storage and retry the same ask for the current rendering.")
        has_directive = decision == "deny"
        judge_ledger.final(has_directive=has_directive)
        emit_ok = True
        try:
            if has_directive:
                deny_with(reason)
        except Exception:
            emit_ok = False
        judge_ledger.emitted(ok=emit_ok, had_directive=has_directive)
    except Exception as exc:
        judge_ledger.discarded(reason=repr(exc))
        return 0  # fail-open — a hook must never wedge the ask
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-plan-delivery-gate"))
