"""Gate registry: the hard approval/resolution gates the engine enforces.

A gate is a named GateRecord on the SessionState plus a guardian predicate that
says whether the state is allowed to pass through it. The two gates mirror the
prose hard gates:

  - plan_approval : PLAN_READY -> APPROVED needs explicit user approval. The
    engine cannot infer approval from silence; `armed` once a plan is submitted,
    `passed` only when cli.approve records an explicit approver.
  - resolution    : RESOLUTION -> RESOLVED needs every stage PASSED and an
    explicit user confirmation (measurable: check ran; acceptance: user accepted).

Guardians return a list of human-readable blockers ([] == may pass). cli.py calls
the guardian before flipping `passed`, so an illegal pass is impossible.

Purity: everything here is PURE in the sense that matters for a gate — it reads
recorded state and (for the two content-binding guardians) a plan/observation's own
bytes via hashlib, but NEVER shells out, opens a socket, or talks to the network. The
subprocess-shaped cognition (the thinker review, the acceptance judge) lives in the
impure cli layer; a guardian only reads the RECORD that cognition left behind.
scripts/tests/ast_purity.py mechanizes this: it admits file I/O but rejects any
{subprocess, socket, urllib, requests, http} reach, and verify-agentctl asserts it
over this module.

Fail-open judge, fail-closed gate — the load-bearing asymmetry. The acceptance judge
(advisor.acceptance_judge) is fail-open: a disabled/errored/timed-out judge returns NO
verdict rather than a false pass, so it can never HANG or wrongly-block a coordination
step. Because the judge fails open, the gate must fail CLOSED: acceptance_review_blockers
treats a missing verdict as a blocker (no StageReview => blocked), so "the judge didn't
run" degrades to "not yet accepted", never to "accepted by default". The two directions
compose to: an unavailable judge stalls the pass safely instead of waving it through.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import re
import shlex
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from lib import config_root
from lib import hook_wiring
from lib import principle_provenance as pp
from lib.spawn_prompt_files import composed_prompt_files, skill_path

from . import advisor as _advisor
from . import delivery
from . import effort
from . import effort_segments
from . import resources as _resources
from . import runtime_host
from . import sub_plan
from .config import Thresholds
from .plan import (
    ORDER_COST_MARKER,
    ORDER_CUSTOMER_MARKER,
    ORDER_EXECUTOR_MARKER,
    PLANNING_COST_LABEL,
    PlanError,
    SEVERITY_BLOCKING,
    expected_order_anchor_ids,
    is_two_sided,
    names_check,
    negative_control_text,
    order_anchor_ids,
    planning_cost_line,
    understanding_cost_line,
    acceptance_requirement_bindings,
    change_tier,
    changed_parts,
    consumers,
    description_place,
    executor_side_digest,
    effects_place,
    entries_grants_sha256,
    grants_place,
    grants_sha256,
    load_order_draft,
    load_plan,
    load_plan_with_digest,
    moved_interfaces,
    order_place,
    is_legacy_review_id,
    is_unit_id,
    pair_binding,
    pair_content,
    review_currency_hash,
    pair_currency_hash,
    pair_currency_keys,
    plan_has_any_grants,
    plan_interface_digests,
    product_digest,
    reliance_set,
    review_pairs,
    review_units,
    split_pair_id,
    stage_above_threshold,
    stage_question_key,
    unit_currency_hash,
    unit_id,
    understanding_digest,
    understanding_parts,
    unit_node,
)
from .plan_resources import ENGINE_EXECUTED_ORIGINS
from .round_release import RoundReleaseCounter, compute_cross_axis_ceiling
from .stage_norm import StageNorm
from .state import CHALLENGE_OPEN, CONCERN_OPEN, EFFORT_FIRE_FINISHED_WORK, CriterionType, Node, PAIR_BINDING_KEYS, PAIR_CONTENT_KEYS, Route, SessionState, StageStatus, WeightClass
from .state import plan_review_concern_ids as _plan_review_concern_ids
from .state import plan_review_scope_for_stage as _plan_review_scope_for_stage
from .state import plan_review_scope_stage_index as _plan_review_scope_stage_index
from .state import PLAN_PRESENTATION_KIND_ESSENCE as _PLAN_PRESENTATION_KIND_ESSENCE
from .state import PLAN_PRESENTATION_KIND_REPLAN_DIFF as _PLAN_PRESENTATION_KIND_REPLAN_DIFF
from .state import PLAN_PRESENTATION_KIND_SUBPLAN as _PLAN_PRESENTATION_KIND_SUBPLAN
from .state import condition_decide_marker, estimate_correction_marker, subplan_receipt_path
from .state import Stage as _Stage
from .state import asserts_landing
from .state import is_settled, is_skipped
from .text_shape import PLACEHOLDER_SET as _PLACEHOLDER_SET
from .text_shape import normalize_string as _normalize_string

# Verdict vocabulary for the plan-review gate. `pass` clears it; `override` clears
# it only as the user's explicit deadlock escape (requires reviewer + note);
# anything else (`revise`, unknown) blocks.
_PLAN_REVIEW_PASS = "pass"
_PLAN_REVIEW_REVISE = "revise"
_PLAN_REVIEW_OVERRIDE = "override"
PLAN_REVIEW_VERDICTS = (_PLAN_REVIEW_PASS, _PLAN_REVIEW_REVISE, _PLAN_REVIEW_OVERRIDE)

# Verdict vocabulary for the acceptance-review gate — the same shape as plan-review:
# `pass` clears; `override` clears only as the user's explicit escape (reviewer + note);
# `revise`/unknown blocks. The cheap judge maps yes->pass, no->revise.
_STAGE_REVIEW_PASS = "pass"
_STAGE_REVIEW_REVISE = "revise"
_STAGE_REVIEW_OVERRIDE = "override"
STAGE_REVIEW_VERDICTS = (_STAGE_REVIEW_PASS, _STAGE_REVIEW_REVISE, _STAGE_REVIEW_OVERRIDE)

# Verdict vocabulary for the code-review gate — the same shape as acceptance-review:
# `pass` clears; `override` clears only as the user's explicit escape (reviewer + note);
# `revise`/unknown blocks.
_CODE_REVIEW_PASS = "pass"
_CODE_REVIEW_REVISE = "revise"
_CODE_REVIEW_OVERRIDE = "override"
CODE_REVIEW_VERDICTS = (_CODE_REVIEW_PASS, _CODE_REVIEW_REVISE, _CODE_REVIEW_OVERRIDE)


def plan_approval_blockers(state: SessionState) -> list[str]:
    out: list[str] = []
    if not state.plan_path:
        out.append("no plan artifact submitted")
    if not state.plan_verified:
        out.append("plan not verified (structure check failed or not run)")
    return out


def declined_issue_set(state: SessionState) -> set[str]:
    """The backlog issues the customer has declined in this session.

    The recorded `declined_issues`, plus the issue of every stage that is SKIPPED or still
    marked declined right now (a state written before the list existed holds the decline
    only on the stage)."""
    out = set(state.declined_issues)
    out.update(
        s.backlog_issue for s in state.stages
        if (is_skipped(s) or s.outcome.declined) and s.backlog_issue
    )
    return out


def declined_title_set(state: SessionState) -> set[str]:
    """Titles of the stages this session holds as declined (SKIPPED, or offered again and
    still marked) -- the identity of a declined stage that is no longer optional."""
    return {s.title for s in state.stages if s.outcome.declined or is_skipped(s)}


def is_declined_stage(
    stage: _Stage,
    declined_issues: "set[str] | frozenset[str]",
    declined_titles: "set[str] | frozenset[str]" = frozenset(),
) -> bool:
    """Whether `stage` is work the customer declined: the ONE identity rule.

    An optional stage is identified by its `backlog_issue`, never by its index (a replan
    renumbers). A stage that stopped being optional has no issue left to name -- the loader
    forbids one on a required stage -- so it is matched by title. A re-keyed issue or a
    renamed required stage is a different stage: the accepted limit of both halves.

    Every carry site, the agent-approval blocker and the autonomy boundary read the decline
    through this function, whether the session or the approval record holds it, so they
    cannot disagree about what a declined stage is."""
    if stage.optional:
        return stage.backlog_issue in declined_issues
    return stage.title in declined_titles


def declined_live_optional(doc_or_stages, declined_issues, declined_titles=()) -> list[int]:
    """Indices of the stages that are still live although the customer declined them.

    `doc_or_stages` is a plan document or a list of stages; a stage that is SKIPPED is not
    live. The issues and titles are plain collections, so a carrier other than the session
    (an order-level record) can be passed in without touching this rule; the identity
    itself is `is_declined_stage`'s."""
    stages = getattr(doc_or_stages, "stages", doc_or_stages)
    issues, titles = set(declined_issues), set(declined_titles)
    return sorted(
        s.index for s in stages if is_declined_stage(s, issues, titles) and not is_skipped(s)
    )


def declined_stage_entries(
    state: SessionState, prior_entries: "list[dict] | None" = None,
) -> list[dict]:
    """The `{"issue", "title"}` pairs a customer approval stamps on the order's record.

    One per issue in `state.declined_issues` whose stage title is known: from a SKIPPED
    stage of this session, else from `prior_entries` (the previous approval record), so an
    issue whose stage the plan no longer holds keeps its title. A title the approved plan
    holds as a live stage is dropped -- the customer just approved that stage, so the
    decline of it lapses with that choice."""
    titles = {e["issue"]: e["title"] for e in (prior_entries or [])}
    titles.update({
        s.backlog_issue: s.title for s in state.stages if is_skipped(s) and s.backlog_issue
    })
    live = {s.title for s in state.stages if not is_skipped(s)}
    return [
        {"issue": issue, "title": titles[issue]}
        for issue in sorted(set(state.declined_issues))
        if titles.get(issue) and titles[issue] not in live
    ]


def resolution_blockers(state: SessionState) -> list[str]:
    out: list[str] = []
    if not state.stages:
        out.append("no stages defined")
    unpassed = [s.index for s in state.stages if not is_settled(s)]
    if unpassed:
        out.append(f"stages not PASSED: {unpassed}")
    out.extend(_acceptance_review_resolution_blockers(state))
    return out


def acceptance_active(state: SessionState) -> bool:
    """Whether resolution requires a recorded plan-level AcceptanceReview.

    Scoped exactly like stage_review_active/code_review_active: chat/small-change
    sessions never pay this cost; SUBSTANTIVE sessions always do. AGENTCTL_ACCEPTANCE
    overrides in both directions ("1" forces on, "0" forces off). Deliberately its OWN
    env var rather than reusing AGENTCTL_STAGE_REVIEW — the per-stage judge gate and
    the plan-level acceptance gate are two distinct Defect-2 halves (control, repeated
    per stage; acceptance, once for the whole plan) and must be independently
    killable. Env-only reads, no file/subprocess I/O, so the gate stays pure."""
    env = os.environ.get("AGENTCTL_ACCEPTANCE")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def landing_gate_active(state: SessionState) -> bool:
    """Whether resolve requires the plan to assert landing (or carry a waiver).

    Scoped like acceptance_active: SUBSTANTIVE sessions always pay it, and so does any
    session whose plan names a delivery worktree — a branch that still has to reach
    trunk is the case the gate exists for, whatever the weight class was classified as.
    AGENTCTL_LANDING_GATE overrides in both directions ("1" forces on, "0" forces off);
    cmd_resolve logs a set value, so the override is never silent. Env-only reads, so the
    gate stays pure. Deliberately NOT part of resolution_blockers: verify-final and the
    Stop-hook guardian read that list, and neither can supply a resolve-time waiver."""
    env = os.environ.get("AGENTCTL_LANDING_GATE")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value or bool(state.delivery_worktree)


def resolution_ask_gate_active(state: SessionState) -> bool:
    """Whether resolve requires an answered `[resolution-ask]` AskUserQuestion that
    post-dates the session's verify-final stamp (the rating is asked only after final
    verification). SUBSTANTIVE sessions pay it; AGENTCTL_RESOLUTION_ASK_GATE overrides
    in both directions ("1" on, "0" off) and cmd_resolve logs a set value, so the
    override is never silent. Deliberately NOT part of resolution_blockers: it reads the
    session transcript, which the Stop-hook guardian and verify-final cannot supply."""
    env = os.environ.get("AGENTCTL_RESOLUTION_ASK_GATE")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def plan_asserts_landing(state: SessionState) -> bool:
    """Whether some stage or final_check of the session's plan asserts a landing: a landed
    check, or a final check of the kind `suite_record`."""
    return asserts_landing(state.stages, state.final_check)


def acceptance_staleness(review, doc, plan_digest: str,
                         state: SessionState | None = None) -> list[str] | None:
    """Whether `review` no longer describes the product `doc` (accepted at `plan_digest`)
    declares: `None` when it still does, else the requirement ids that went stale.

    A review that carries per-requirement bindings is stale only where a binding moved --
    an accepted requirement whose text, coverage entries or named deliverables changed --
    or where the plan declares a requirement the review never saw; a requirement the plan
    no longer declares stales nothing. A review without bindings (written before they
    existed) keeps the raw plan-digest comparison, and then every declared requirement is
    named. One function, read by the resolution gate and by `replan`, so the two cannot
    disagree about which acceptance a plan edit invalidated."""
    order = doc.meta.order
    declared = [r.id for r in order.requirements] if order is not None else []
    if review.requirement_bindings is None:
        if plan_digest_equivalent(state, review.plan_sha256 or "", plan_digest or ""):
            return None
        return declared
    current = acceptance_requirement_bindings(doc)
    stale = [rid for rid in declared
             if review.requirement_bindings.get(rid) != current.get(rid)]
    return stale or None


def acceptance_stale_requirements(state: SessionState) -> list[str] | None:
    """The requirement ids the session's recorded acceptance has gone stale for, by the
    resolution gate's own check (`_acceptance_review_check`) -- `None` when acceptance is
    inactive, absent, unreadable or current. A review without bindings that is stale names
    every requirement the plan declares; a stale review whose plan file is not the
    accepted version names none (the file's requirement ids cannot be trusted)."""
    status, _ids, _verdicted, stale_ids = _acceptance_review_check(state)
    if status != "stale":
        return None
    review = state.acceptance_review
    if (stale_ids or review is None or review.requirement_bindings is not None
            or not state.plan_path):
        return list(stale_ids)
    try:
        doc, _data, _digest = load_plan_with_digest(state.plan_path, strict=False)
    except (OSError, PlanError):
        return []
    order = doc.meta.order
    return [r.id for r in order.requirements] if order is not None else []


class _AcceptanceCheck(NamedTuple):
    status: str
    requirement_ids: list[str]
    verdicted: dict[str, str]
    stale_ids: list[str]


def _acceptance_review_check(state: SessionState) -> _AcceptanceCheck:
    """Shared guard chain behind both acceptance-review checks
    (_acceptance_review_resolution_blockers and failing_acceptance_requirements):
    resolves a status in {"inactive" (acceptance not active, or a linked child --
    `parent_link` -- whose acceptance is its parent's record-result), "no_review",
    "stale", "unreadable", "ok"} plus,
    only when "ok", the current plan's declared requirement ids and the review's
    recorded verdicts, and, only when "stale", the requirement ids that went stale
    (empty for a stale review of a plan that declares none, or of a plan file that is
    not the accepted version). Each early-out mirrors a distinct guard
    _acceptance_review_resolution_blockers already documents in full; this helper exists
    so the two callers never drift on WHICH guard fired."""
    if not acceptance_active(state) or state.parent_link is not None:
        # A linked child's acceptance is its parent's record-result on the stage it serves;
        # `accept` is a user-authority verb outside its own channel.
        return _AcceptanceCheck("inactive", [], {}, [])
    review = state.acceptance_review
    if review is None:
        return _AcceptanceCheck("no_review", [], {}, [])
    digest_moved = not plan_digest_equivalent(
        state, review.plan_sha256 or "", state.accepted_plan_digest or "")
    if digest_moved and review.requirement_bindings is None:
        return _AcceptanceCheck("stale", [], {}, [])
    doc = None
    file_digest = ""
    if state.plan_path:
        try:
            doc, _data, file_digest = load_plan_with_digest(state.plan_path, strict=False)
        except (OSError, PlanError):
            doc = None
    if doc is None:
        return _AcceptanceCheck("unreadable", [], {}, [])
    if not plan_digest_equivalent(state, file_digest, state.accepted_plan_digest or ""):
        # Bindings and requirement ids are read from this file: bytes the engine never
        # accepted cannot stand in for the version the review was recorded against. A
        # session with NO accepted digest has accepted none, so it fails closed here too.
        return _AcceptanceCheck("stale", [], {}, [])
    if digest_moved:
        stale = acceptance_staleness(review, doc, state.accepted_plan_digest or "", state)
        if stale is not None:
            return _AcceptanceCheck("stale", [], {}, stale)
    order = doc.meta.order
    requirement_ids = [r.id for r in order.requirements] if order is not None else []
    verdicted = {v.requirement_id: v.verdict for v in review.verdicts}
    return _AcceptanceCheck("ok", requirement_ids, verdicted, [])


def failing_acceptance_requirements(state: SessionState) -> list[str]:
    """The requirement ids an AcceptanceReview recorded as 'fail', or [] whenever
    there is nothing genuinely failing to report: acceptance inactive, no review
    recorded yet, a stale review, an unreadable plan, or missing (not yet
    verdicted) requirement ids. 'withdrawn' requirements are excluded — they are
    neither a delivery nor a customer rejection. Distinguishes the ONE
    resolution_blockers() cause that is a genuine difficulty (a customer rejection)
    from the other three, which are ordinary in-progress states that must keep their
    existing passive 'not ready yet' refusal — see cmd_verify_final's early-blockers
    branch."""
    status, requirement_ids, verdicted, _ = _acceptance_review_check(state)
    if status != "ok":
        return []
    missing = [rid for rid in requirement_ids if rid not in verdicted]
    if missing:
        return []
    return sorted(rid for rid, v in verdicted.items() if v not in ("pass", "withdrawn"))


def _acceptance_review_resolution_blockers(state: SessionState) -> list[str]:
    """Precondition guardian folded into resolution_blockers: the order's customer
    must have recorded a plan-level AcceptanceReview comparing the delivered PRODUCT
    against every declared requirement — the acceptance half of Defect 2 (control
    compares result with goal at every stage, repeatedly; acceptance compares product
    with order once, and is recorded). PURE: file I/O only (re-reading the plan via
    plan.load_plan, itself pure — see plan.py's own import list), never a
    subprocess/socket/network reach.

    Inactive (chat / small-change / AGENTCTL_ACCEPTANCE=0 / a linked child, `parent_link`,
    whose acceptance is its parent's record-result) => [] always. Active
    checks, in order:
      - a review must exist — else blocked (fail-CLOSED: an all-PASSED session with
        no acceptance is not resolved, only controlled);
      - review.plan_sha256 must equal state.accepted_plan_digest, or — for a review
        carrying per-requirement bindings — no accepted requirement's binding may
        have moved and the plan may declare no requirement the review lacks
        (`acceptance_staleness`): a control-only replan moves the digest and no
        binding. A stale review is treated as though absent (same blocker as the
        missing-review case, naming the stale requirement ids — the session's
        observable state is "no current acceptance" either way);
      - the CURRENT plan must be READABLE — an absent plan_path, or bytes that no
        longer load, means the order this review claims to have satisfied cannot be
        re-read, and the two checks below would then run against an empty requirement
        list and pass vacuously. Blocked instead: the gate refuses what it cannot
        check, rather than degrading into "an AcceptanceReview object exists";
      - every requirement id the CURRENT plan's [meta.order] declares must carry a
        verdict — read fresh rather than trusted from write time, though a matched
        digest above already implies the plan (and so the order) has not changed
        since the review was written. A plan that loads but declares no [meta.order]
        contributes no ids, and this check is then genuinely empty rather than
        degraded — an orderless plan has nothing to accept against, and only a
        non-substantive session forced active by AGENTCTL_ACCEPTANCE=1 can be in
        that position (the submission seam requires an order of every substantive
        plan);
      - every verdict must be 'pass' or 'withdrawn' — a single 'fail' blocks
        resolution outright; acceptance is the product-against-order check, and a
        failing requirement is not the engine's to wave through. 'withdrawn'
        requirements are neither deliveries nor failures: the customer retracted the
        requirement (its premise was flawed, or the work showed it was no longer
        wanted), so they neither block resolution nor count as delivered.

    Deliberately never reads state.acceptance_bypass: a bypass is a resolution
    OUTCOME the engine surfaces (verify-final), never a resolution PRECONDITION the
    engine evaluates — see AcceptanceBypass's docstring for why."""
    status, requirement_ids, verdicted, stale_ids = _acceptance_review_check(state)
    if status == "inactive":
        return []
    if status == "no_review":
        return [
            "no AcceptanceReview recorded — the order's customer must record "
            "acceptance (agentctl accept) before resolution"
        ]
    if status == "stale":
        which = (f"requirement id(s) {stale_ids} were accepted against deliverables "
                 "the currently accepted plan has since moved" if stale_ids else
                 "it was written against a different plan version than the one "
                 "currently accepted")
        return [
            f"no AcceptanceReview recorded — the recorded review is stale ({which}) "
            "and is treated as absent; re-run accept on the current plan"
        ]
    if status == "unreadable":
        return [
            "the accepted plan cannot be read "
            f"({state.plan_path or 'no plan_path on this session'}), so the order this "
            "AcceptanceReview claims to satisfy cannot be re-read; restore the plan file "
            "and re-run accept"
        ]
    missing = [rid for rid in requirement_ids if rid not in verdicted]
    if missing:
        return [
            f"AcceptanceReview omits declared requirement id(s) {missing} — every "
            "order requirement needs a verdict before resolution"
        ]
    failing = [rid for rid, v in verdicted.items() if v not in ("pass", "withdrawn")]
    if failing:
        return [
            f"AcceptanceReview carries a non-pass verdict on requirement id(s) "
            f"{sorted(failing)} — resolution is blocked until every requirement passes "
            "or is withdrawn"
        ]
    return []


def planless_replan_refusal(state: SessionState) -> str | None:
    """The reason a plan-less replan is refused at this node, or None at DIAGNOSING.
    Kept here, not in the replan phases: those must not refuse on a node condition
    (the plan-delivery hook derives its stamp nodes from `_cmd_replan`'s preconditions).
    That derivation does not see this check by design, not by evasion: a plan-less replan
    has no plan to deliver, so there is no stamp whose nodes it could change."""
    if state.node == Node.DIAGNOSING.value:
        return None
    msg = f"a plan-less replan closes a difficulty (node=DIAGNOSING); node={state.node}"
    if state.node == Node.BLOCKED.value:
        msg += "; the session is paused: run `agentctl unblock` first"
    return msg


def difficulty_blockers(state: SessionState) -> list[str]:
    """Precondition guardian for `replan` while in the DIAGNOSING sub-spine: the
    overcome-difficulty cycle (declaration -> investigation -> critique) must be
    complete before a plan may be re-normed. This is an INTERNAL command
    precondition, NOT a tool-intercepting gate — it is deliberately absent from
    GUARDIANS so verify-agentctl does not require a hook to cover it. [] == ok."""
    if state.node != Node.DIAGNOSING.value:
        return []  # replan outside the difficulty cycle (e.g. spawn REPLAN marker) is unconstrained
    d = state.difficulty
    if d is None:
        return ["difficulty cycle not started: run declare, then investigate, then critique"]
    missing: list[str] = []
    if d.declaration is None:
        missing.append("declaration (run: declare)")
    if d.investigation is None:
        missing.append("investigation (run: investigate)")
    if d.critique is None:
        missing.append("critique (run: critique)")
    if missing:
        return ["difficulty record incomplete — replan blocked until: " + ", ".join(missing)]
    # Shape enforcement: presence of the three sections is not enough — the record
    # must be well-formed. Mechanical shape only (non-empty fields, hypothesis count,
    # distinctness, anti-template); the engine never judges the *quality* of the content.
    shape: list[str] = []
    decl = d.declaration
    for label, value in (("expected", decl.expected), ("actual", decl.actual), ("mismatch", decl.mismatch)):
        if not (value or "").strip():
            shape.append(f"declaration.{label} is empty")
    good_hyps = [h for h in (d.investigation.hypotheses or []) if (h or "").strip()]
    if len(good_hyps) < 2:
        shape.append(f"investigation needs >=2 hypotheses (have {len(good_hyps)})")

    # Hypothesis distinctness: they must be pairwise distinct after normalization
    distinct_hyps = set(_normalize_string(h) for h in good_hyps)
    if len(distinct_hyps) < len(good_hyps):
        shape.append(f"investigation hypotheses must be distinct after normalization (have {len(good_hyps)}, but only {len(distinct_hyps)} distinct)")

    # Declaration anti-template: fields must not be placeholders and must be distinct
    normalized_decl = {
        "expected": _normalize_string(decl.expected),
        "actual": _normalize_string(decl.actual),
        "mismatch": _normalize_string(decl.mismatch),
    }

    for label, norm_value in normalized_decl.items():
        if norm_value in _PLACEHOLDER_SET:
            shape.append(f"declaration.{label} is a placeholder (must be a real observation: {norm_value!r})")

    # Check if expected == actual (normalized) and non-empty
    if normalized_decl["expected"] == normalized_decl["actual"] and normalized_decl["expected"]:
        shape.append("declaration fields must be distinct (expected and actual must differ)")

    if shape:
        return ["difficulty record under-specified — replan blocked: " + "; ".join(shape)]
    return []


def normalization_blockers(state: SessionState, *, pending_factor: str | None = None) -> list[str]:
    """Precondition guardian for `replan` at DIAGNOSING closure: a difficulty is a
    norm-failure, and because activity is constituted by reproduction, closing one
    REQUIRES re-norming the reproducible factor it exposed (re-norming). Like
    difficulty_blockers this is an INTERNAL command precondition — deliberately absent
    from GUARDIANS so verify-agentctl requires no hook. [] == may close.

    Scoped to the DIAGNOSING-closure path: [] outside DIAGNOSING, and [] while the
    difficulty cycle is still incomplete (difficulty_blockers owns that case — this
    gate never double-reports it). Once the cycle is complete, a Normalization record
    (a non-empty factor) is required; its absence blocks unless cmd_replan's explicit
    --normalization-waiver escape is taken (a one-off, non-reproducible factor). The
    LEVEL (note/leaf/principle) is payoff-gated cognition the gate never inspects.

    `pending_factor` lets `cmd_replan`'s own `--normalize-factor` satisfy this gate
    WITHOUT the caller having mutated `state.difficulty.normalization` first: that
    record is set only once this replan is past every refusal (see cmd_replan's
    single logging point), so a factor still pending at gate time must be judged on
    the argument, not on state this command deliberately hasn't written yet."""
    if state.node != Node.DIAGNOSING.value:
        return []
    d = state.difficulty
    if d is None or not d.complete():
        return []  # difficulty_blockers owns the incomplete-cycle case
    if pending_factor and pending_factor.strip():
        return []
    n = d.normalization
    if n is None or not (n.factor or "").strip():
        return ["difficulty closure requires re-norming — run: normalize (record the "
                "reproducible factor), or replan --normalization-waiver <reason> if the "
                "factor is genuinely one-off"]
    return []


def failure_address_blockers(state: SessionState) -> list[str]:
    """Precondition guardian for `replan` at DIAGNOSING closure: a difficulty is overcome
    by fixing its provision, and the fault-address is ambiguous until ROUTED — inadequate
    resource provision ('resource': material/tool) or inadequate normative
    provision ('normative': norm/method), or explicitly not_applicable. Two special
    cases of ONE act ('a norm is a resource too'), both reducing reflexively to knowledge — NOT an
    is/ought tag (ADR-0004 §R2). Like difficulty_blockers/normalization_blockers it is an
    INTERNAL command precondition — deliberately absent from GUARDIANS so verify-agentctl
    requires no hook. PURE: reads only the recorded Critique; no subprocess/socket/network.
    [] == ok.

    Scoped to the DIAGNOSING-closure path: [] outside DIAGNOSING, and [] while the
    difficulty cycle is still incomplete (difficulty_blockers owns that case). Once the
    cycle is complete, the routing must be DECIDED — a bare None (omission) blocks, while an
    EXPLICIT not_applicable is a legal opt-out that clears. The gate checks ONLY non-None:
    ANY recorded value clears, so a legacy record carrying an OLD is/ought value (the
    rejected v3 R2 typing) is grandfathered, never re-blocked. Bogus values never reach a
    persisted record — cmd_critique and the argparse `choices` reject them at write time."""
    if state.node != Node.DIAGNOSING.value:
        return []
    d = state.difficulty
    if d is None or not d.complete():
        return []  # difficulty_blockers owns the incomplete-cycle case
    fa = d.critique.failure_address
    if fa is None:
        return ["difficulty closure requires routing the fault — record the critique with "
                "--failure-address (resource: inadequate resource provision, "
                "material/tool | normative: inadequate normative provision, "
                "norm/method | not_applicable: routing does not apply)"]
    return []


def _nested_label(d) -> str:
    mismatch = (d.declaration.mismatch if d.declaration is not None else "").strip()
    head = f"{d.uid} (level {d.level}, origin {d.origin})"
    return f"{head}: {mismatch[:120]}" if mismatch else head


def difficulty_stack_blockers(state: SessionState) -> list[str]:
    """Precondition guardian for `replan` inside DIAGNOSING: a nested difficulty
    (`difficulty-open`) is a sub-cycle of the enclosing one, and replanning with one still
    open would clear the whole stack and re-norm the plan on an unfinished sub-record.
    INTERNAL command precondition -- absent from GUARDIANS like difficulty_blockers.
    [] outside DIAGNOSING and with an empty stack."""
    if state.node != Node.DIAGNOSING.value or not state.difficulty_stack:
        return []
    top = state.difficulty
    open_label = _nested_label(top) if top is not None else "(undeclared nested record)"
    return [
        f"a nested difficulty is still open: {open_label} -- finish it (declare -> "
        f"investigate -> critique -> normalize) and run difficulty-close before replan"
    ]


def normalization_waiver_blockers(state: SessionState, waiver: str | None) -> list[str]:
    """Refusal of a `replan --normalization-waiver` in the DIAGNOSING cycle while the open
    record names norm target(s) the closing plan must change: such a record closes on its
    real normalization, never on a waiver. [] == the waiver may be considered."""
    if waiver is None or state.node != Node.DIAGNOSING.value:
        return []
    d = state.difficulty
    if d is not None and d.norm_targets:
        return ["normalization waiver on a record carrying norm targets"]
    return []


def difficulty_close_blockers(state: SessionState) -> list[str]:
    """Precondition guardian for `difficulty-close`: the top (nested) record must be as
    complete as a record closing through `replan` has to be -- difficulty_blockers (the
    three sections, well-formed), a routed failure_address, and a recorded normalization.
    The waiver `normalize --normalization-waiver` stored on the record stands in for the
    normalization only while the record carries no norm targets; one that names a norm
    the closing plan must change is closed on its real record, as in `replan`.
    [] == may close."""
    if state.node != Node.DIAGNOSING.value:
        return [f"difficulty-close runs only in the DIAGNOSING cycle; node={state.node}"]
    if not state.difficulty_stack:
        return ["no nested difficulty is open -- the root difficulty closes with replan, "
                "not difficulty-close"]
    out = difficulty_blockers(state)
    if out:
        return out
    out = failure_address_blockers(state)
    if out:
        return out
    d = state.difficulty
    out = normalization_blockers(state)
    if not out:
        return []
    if not (d.normalization_waiver or "").strip():
        return out
    if d.norm_targets:
        return ["the nested difficulty names norm target(s) the closing plan must change; its "
                "--normalization-waiver is not accepted -- record the normalization with "
                "normalize --factor"]
    return []


def file_norm_digest(path: str) -> str | None:
    """sha256 of a norm file's bytes; None when it is missing or unreadable (a deleted
    norm file has moved, which is all `renorm` bookkeeping asks of it)."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


PRESCRIPTION_SCHEMAS = frozenset({"leaf/v1", "principle/v1"})
# Keys that tools write without changing what a regularity claims: promote and the picture step
# (induced_from), the temporal-frontmatter tooling, and the grounding judge's stamps -- including
# grounding_unjudged, the marker a fail-open judge leaves when it could not judge the link.
REGULARITY_PROVENANCE_KEYS = frozenset({
    "induced_from", "created", "last_verified",
    "grounding_judged", "grounding_override", "grounding_unjudged",
})
STEP_HINTS = {
    "file": "the rule file is gone: restore it at this path -- no replan retargets or drops an "
            "open obligation, so a renamed rule is brought back to this path first",
    "picture": "write the experience leaf (or case) that records the instance and cite it in the "
               "induced_from of a regularity the rule is grounded in",
    "condition": "refine or add the regularity: change a grounded regularity's claim or a cited "
                 "experience or case's description, or ground the rule in a further regularity",
    "prescription": "rebuild the prescription: edit the rule file",
}


def _grounding():
    from . import grounding
    return grounding


def regularity_digest(text: str) -> str:
    """sha256 of a regularity's text without its provenance and stamp keys (each with its
    continuation lines), so recording a picture or restamping a ground never reads as a change
    of what the regularity claims."""
    front = pp.FRONTMATTER.match(text)
    if front is None:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    kept: list[str] = []
    skipping = False
    for line in front.group(1).split("\n"):
        if line[:1].isspace() or line.startswith("-"):
            if skipping:
                continue
        else:
            skipping = line.partition(":")[0].strip() in REGULARITY_PROVENANCE_KEYS
            if skipping:
                continue
        kept.append(line)
    body = text[:front.start(1)] + "\n".join(kept) + text[front.end(1):]
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _memory_root(path: Path) -> tuple[Path, str] | None:
    """The memory root a leaf file sits in and its tier: a `.claude/agent-memory` ancestor is
    project (checked first, since project memory may hold a `leaves/` dir of its own), else the
    nearest `leaves/` dir is global."""
    rel = pp.PROJECT_MEMORY_REL.parts
    for parent in path.parents:
        if parent.parts[-len(rel):] == rel:
            return parent, "project"
    for parent in path.parents:
        if parent.name == "leaves":
            return parent, "global"
    return None


def snapshot_tiers(target: str) -> tuple[str, ...]:
    """The tiers whose regularities a target's snapshot reads: a project-tier target's own
    first, then the global ones it falls back to."""
    where = _memory_root(Path(target))
    return _grounding().fallback_tiers(where[1] if where else "global")


SNAPSHOT_AREAS = ("experience", "case")


def _ref_text(leaf) -> str:
    return ("project:" if leaf.tier == "project" else "") + f"{leaf.area}:{leaf.slug}"


def knowledge_digest(leaf) -> str:
    """What a ground states: a regularity's claim, or an experience or case's description of the
    instance (never its lessons, which are norms and whose edit changes no ground)."""
    if leaf.area == "regularity":
        return regularity_digest(leaf.text)
    from . import grounding_judge
    return hashlib.sha256(grounding_judge.case_ground(leaf)["statement"].encode("utf-8")).hexdigest()


def _load_tiers(target: str):
    """(corpus, target tier, tiers read) for a target inside a memory root, else None."""
    where = _memory_root(Path(target))
    if where is None:
        return None
    root, tier = where
    tiers = snapshot_tiers(target)
    global_root = root if tier == "global" else _grounding().engine_leaves_root()
    project_root = root if tier == "project" and "project" in tiers else None
    return pp.load_corpus(global_root, project_root), tier, tiers


def _tier_regularities(target: str) -> dict:
    loaded = _load_tiers(target)
    if loaded is None:
        return {}
    corpus, _tier, tiers = loaded
    return {_ref_text(leaf): leaf for leaf in corpus.items
            if leaf.area == "regularity" and leaf.tier in tiers}


def snapshot_regularities(target: str) -> dict:
    """{regularity ref: regularity_digest} over every regularity of `snapshot_tiers(target)`."""
    return {ref: regularity_digest(leaf.text) for ref, leaf in _tier_regularities(target).items()}


def _read_induced(text: str) -> list[str] | None:
    """The refs of `induced_from`; None when the field cannot be parsed."""
    try:
        return pp.read_induced(text)
    except ValueError:
        return None


def _current_grounds(target: str):
    """(corpus, {ref: regularity leaf}) the target's file cites now; (None, {}) when unreadable."""
    try:
        text = Path(target).read_text(encoding="utf-8")
    except OSError:
        return None, {}
    loaded = _load_tiers(target)
    if loaded is None:
        return None, {}
    corpus, tier, _tiers = loaded
    return corpus, pp.knowledge_grounds(text, corpus, tier)


def prescription_snapshot(target: str) -> dict | None:
    """What a prescription file (leaf/v1 or principle/v1) rests on when a critique routes a fault
    to it: its grounds and every regularity of the snapshot tiers with the experience refs it
    held. None for any other target."""
    try:
        text = Path(target).read_text(encoding="utf-8")
    except OSError:
        return None
    if _grounding().schema_of(text) not in PRESCRIPTION_SCHEMAS or _memory_root(Path(target)) is None:
        return None
    leaves = _tier_regularities(target)
    digests = snapshot_regularities(target)
    _corpus, grounded = _current_grounds(target)
    induced = {ref: _read_induced(leaves[ref].text) for ref in digests if ref in leaves}
    snapshot = {
        "grounded_in": sorted(grounded),
        "regularities": digests,
        "sources": {ref: refs or [] for ref, refs in induced.items()},
    }
    snapshot["grounds"] = {ref: knowledge_digest(leaf) for ref, leaf in grounded.items()
                           if leaf.area in SNAPSHOT_AREAS}
    unparsed = sorted(ref for ref, refs in induced.items() if refs is None)
    if unparsed:
        snapshot["unparsed"] = unparsed
    return snapshot


def known_sources(entry: dict) -> frozenset:
    """Every experience or case ref the snapshot's regularities already held. Refs compare as
    written in `induced_from`: the same leaf spelled differently across tiers (`e3` against
    `project:experience:e3`) reads as a new ref."""
    sources = (entry.get("prescription") or {}).get("sources", {})
    return frozenset(item for refs in sources.values() for item in refs)


def condition_met(entry: dict, grounds=None) -> bool:
    """A regularity joined the rule's grounds, or a grounded regularity's claim changed -- judged on
    the ground files, never on provenance fields (`regularity_digest` leaves them out)."""
    snap = entry.get("prescription") or {}
    _corpus, grounded = grounds if grounds is not None else _current_grounds(entry["target"])
    joined = set(grounded) - set(snap.get("grounded_in", []))
    changed = {ref for ref, leaf in grounded.items() if leaf.area == "regularity"
               and snap.get("regularities", {}).get(ref) != regularity_digest(leaf.text)}
    recorded = snap.get("grounds", {})
    changed |= {ref for ref, leaf in grounded.items() if leaf.area in SNAPSHOT_AREAS
                and ref in recorded and recorded[ref] != knowledge_digest(leaf)}
    return bool(joined or changed)


def _picture_met(entry: dict, grounds) -> bool:
    corpus, grounded = grounds
    known = known_sources(entry)
    unparsed = set((entry.get("prescription") or {}).get("unparsed", []))
    return any(item not in known
               and pp.resolve_source(item, corpus, leaf.tier) in pp.EXPERIENCE_SOURCE_KINDS
               for ref, leaf in grounded.items() if leaf.area == "regularity" and ref not in unparsed
               for item in _read_induced(leaf.text) or [])


def refutation_steps_missing(entry: dict) -> list[str]:
    """The steps of closing a refuted prescription still undone, in order: the picture (a new
    experience or case enters a grounded regularity), the condition (the ground itself changed),
    the prescription (the rule file differs from its baseline). A rule file that is gone leaves
    one step: the file itself, which only restoring it clears."""
    if not entry.get("prescription"):
        return []
    if file_norm_digest(entry["target"]) is None:
        return ["file"]
    grounds = _current_grounds(entry["target"])
    missing = []
    if not _picture_met(entry, grounds):
        missing.append("picture")
    if not condition_met(entry, grounds):
        missing.append("condition")
    if file_norm_digest(entry["target"]) == entry.get("baseline"):
        missing.append("prescription")
    return missing


def missing_step_message(entry: dict, missing: list[str]) -> str:
    steps = "; ".join(f"{step} missing ({STEP_HINTS[step]})" for step in missing)
    return f"norm target {entry['target']} is a refuted prescription: {steps}"


def renorm_record(target: str, baseline, stage: int, depth: int, prescription=None) -> dict:
    record = {"target": target, "baseline": baseline, "stage": stage, "depth": depth}
    if prescription is not None:
        record["prescription"] = prescription
    return record


def renorm_admission_open(entry: dict, missing=None) -> bool:
    """Whether an obligation stays open although its rule file was edited: a prescription whose
    refutation steps are not all done, a vanished rule file included. `missing` is the steps
    already computed for `entry`, so a caller that holds them does not load the grounds again."""
    if not entry.get("prescription"):
        return False
    return bool(refutation_steps_missing(entry) if missing is None else missing)


def _open_steps(entry: dict) -> list[str] | None:
    """None when the obligation is closed; else the refutation steps still undone ([] for an
    unedited target that is not a prescription). Loads the grounds once per entry."""
    missing = refutation_steps_missing(entry) if entry.get("prescription") else []
    if renorm_admission_open(entry, missing):
        return missing
    if file_norm_digest(entry.get("target", "")) == entry.get("baseline"):
        return missing
    return None


def _renorm_open(entry: dict) -> bool:
    return _open_steps(entry) is not None


def _open_renorm_blocker(entry: dict, fallback: str, missing: list[str]) -> str:
    if entry.get("prescription"):
        return missing_step_message(entry, missing)
    return fallback


def stage_norm_digest(stage) -> str:
    """The index-free norm digest of one stage (`StageNorm.norm_digest`) -- what a
    `stage:<n>` norm target is snapshotted and compared by."""
    return StageNorm.from_stage(stage).norm_digest()


def _is_installing(target: str, installing_plan_path: str | None) -> bool:
    """Whether `target` is the very file the replan is installing as the plan."""
    return bool(installing_plan_path) and os.path.realpath(target) == os.path.realpath(
        installing_plan_path)


NORM_TARGET_PARENT = "parent"
NORM_TARGET_KIND_PARENT = "parent_norm"


def _record_file_targets(state: SessionState) -> list[dict]:
    d = state.difficulty
    if d is None:
        return []
    return [t for t in d.norm_targets if t.get("kind") == "file"]


def _stages_naming(new_plan, target: str) -> list[int]:
    return sorted(s.index for s in new_plan.stages if target in s.renorms)


def normative_edit_blockers(state: SessionState, new_plan, pending_indices,
                            installing_plan_path: str | None = None) -> list[str]:
    """Closure precondition of a DIAGNOSING replan whose difficulty record carries norm
    targets: the corrected plan must actually be the re-norming the critique named.
    Keyed on the record carrying targets, not on its failure_address label -- a record
    that inherited targets from a closed nested difficulty is bound the same way. [] when
    the record has no targets and outside DIAGNOSING.

    One blocker per `stage:<n>` target while ANY stage of `new_plan` still has the
    snapshotted index-free norm digest (keyed on the norm, so a stage merely shifted by an
    inserted neighbour still blocks); one per file target no stage names in `renorms`; one
    per file target whose bytes are still the baseline and whose `renorms` references all
    sit on stages the replan does not leave pending (a reference on a carried-forward
    PASSED stage is no consequence, that stage never runs again). A parent norm target
    blocks until the session's `parent_link.norm_digest` differs from its baseline: no
    replan of this session edits the parent stage's norm, but once the parent fixed it
    and the resumed child's handoff was refreshed, the replan may close the difficulty.

    `pending_indices` is the set of `new_plan` stage indices this replan does NOT carry
    forward as PASSED -- supplied by the caller, which owns the carry decision.
    `installing_plan_path` is the file the replan installs as the plan: a file target that
    is that file is no norm, its bytes move with the replan itself."""
    if state.node != Node.DIAGNOSING.value:
        return []
    d = state.difficulty
    if d is None or not d.norm_targets:
        return []
    pending = set(pending_indices)
    digests = {s.index: stage_norm_digest(s) for s in new_plan.stages}
    out: list[str] = []
    for t in d.norm_targets:
        target, baseline = t.get("target", ""), t.get("baseline")
        if t.get("kind") == "stage":
            if any(dg == baseline for dg in digests.values()):
                out.append(
                    f"norm target {target}: no stage of the corrected plan has a norm "
                    f"other than the one the critique named -- edit that stage's "
                    f"norm (title, result image, criterion, method, means, ...), "
                    f"not just its place in the plan"
                )
            continue
        if t.get("kind") == NORM_TARGET_KIND_PARENT:
            if (state.parent_link or {}).get("norm_digest") not in (None, baseline):
                continue
            out.append(
                f"norm target {target}: the fault was handed back to the parent stage, "
                f"whose norm this session cannot edit -- end the session with `REPLAN:` "
                f"and let the parent's dispatch verify the record; a replan here closes "
                f"it only after the parent fixes the norm and re-dispatches this child"
            )
            continue
        if _is_installing(target, installing_plan_path):
            out.append(
                f"norm target {target}: is the plan file this replan installs, whose bytes "
                f"move with the replan itself -- name a plan norm as `stage:<n>`"
            )
            continue
        naming = _stages_naming(new_plan, target)
        if not naming:
            out.append(
                f"norm target {target}: no stage of the corrected plan lists it in "
                f"`renorms` -- add a re-norming stage that edits it and names it there "
                f"(also list it in that stage's output_artifacts)"
            )
        elif file_norm_digest(target) == baseline and not any(i in pending for i in naming):
            out.append(
                f"norm target {target}: still unedited, and the only stage(s) naming it in "
                f"`renorms` ({', '.join(str(i) for i in naming)}) are carried forward as "
                f"PASSED and will not run again -- name it on a stage this replan leaves "
                f"pending"
            )
        elif (t.get("prescription")
              and renorm_admission_open(t, missing := refutation_steps_missing(t))
              and not any(i in pending for i in naming)):
            out.append(
                f"{missing_step_message(t, missing)}; the only stage(s) "
                f"naming it in `renorms` ({', '.join(str(i) for i in naming)}) are carried "
                f"forward as PASSED and will not run again -- name it on a stage this replan "
                f"leaves pending"
            )
    return out


def _open_with_steps(state: SessionState) -> list[tuple[dict, list[str]]]:
    return [(e, steps) for e in state.pending_renorms if (steps := _open_steps(e)) is not None]


def open_renorms(state: SessionState) -> list[dict]:
    """The obligations in `state.pending_renorms` whose file still has its baseline bytes, or
    that are a prescription whose refutation is not closed (`renorm_admission_open`). A moved
    one is otherwise discharged: the observable is the file's digest, never the path's
    class or who edited it."""
    return [e for e, _steps in _open_with_steps(state)]


def renorm_retention_blockers(state: SessionState, new_plan, pending_indices,
                              installing_plan_path: str | None = None) -> list[str]:
    """An obligation outlives the replan that admitted it: every later replan (of any
    kind) must keep each still-open target of THIS plan frame named in `renorms` of a
    stage it leaves pending. Obligations bound at another plan depth are not judged here
    -- their stage indices belong to a different plan. An obligation whose file is the
    plan being installed is refused whether or not its bytes moved: the replan itself
    moves them, so the digest says nothing about a norm edit."""
    pending = set(pending_indices)
    depth = len(state.plan_stack)
    out: list[str] = []
    for e in state.pending_renorms:
        if e.get("depth", 0) != depth:
            continue
        if _is_installing(e["target"], installing_plan_path):
            out.append(
                f"open norm-edit obligation {e['target']}: is the plan file this replan "
                f"installs, whose bytes move with the replan itself"
            )
            continue
        missing = _open_steps(e)
        if missing is None:
            continue
        naming = _stages_naming(new_plan, e["target"])
        if not any(i in pending for i in naming):
            out.append(_open_renorm_blocker(e, (
                f"open norm-edit obligation {e['target']}: the plan must keep naming it in "
                f"`renorms` of a stage that is still to run (it was bound to stage "
                f"{e.get('stage')}); a reference on a carried-forward PASSED stage does "
                f"not count"
            ), missing))
    return out


def bound_renorms(state: SessionState, new_plan, pending_indices) -> list[dict]:
    """`state.pending_renorms` as it stands after a replan that passed both gates:
    moved obligations discharged, open ones rebound to the lowest-index pending stage
    naming them, and the closing record's unedited file targets admitted. Pure."""
    pending = set(pending_indices)
    depth = len(state.plan_stack)
    out: list[dict] = []
    seen: set[str] = set()
    for e in open_renorms(state):
        entry = dict(e)
        if entry.get("depth", 0) == depth:
            naming = [i for i in _stages_naming(new_plan, e["target"]) if i in pending]
            if naming:
                entry["stage"] = naming[0]
        out.append(entry)
        seen.add(entry["target"])
    if state.node == Node.DIAGNOSING.value:
        for t in _record_file_targets(state):
            target = t["target"]
            if target in seen or not _renorm_open(t):
                continue
            naming = [i for i in _stages_naming(new_plan, target) if i in pending]
            if not naming:
                continue
            out.append(renorm_record(target, t["baseline"], naming[0], depth, t.get("prescription")))
            seen.add(target)
    return out


def pending_renorm_stage_blockers(state: SessionState, stage_index: int) -> list[str]:
    """record-result PASS gate: a stage bound to a still-open obligation does not pass
    while the norm file it was to edit has its baseline bytes."""
    depth = len(state.plan_stack)
    return [
        _open_renorm_blocker(e, (
            f"stage {stage_index} is bound to norm target {e['target']}, which still has its "
            f"baseline bytes -- edit it (the re-norming act), then record the result"), steps)
        for e, steps in _open_with_steps(state)
        if e.get("depth", 0) == depth and e.get("stage") == stage_index
    ]


def pending_renorm_final_blockers(state: SessionState) -> list[str]:
    """verify-final / resolve gate: no open norm-edit obligation of THIS plan frame may
    remain. A parent frame's obligation is not this frame's to close -- a service
    sub-plan could otherwise never resolve and pop back to the stage that owes the edit;
    the parent's own verify-final / resolve judge it once it is the live frame again."""
    depth = len(state.plan_stack)
    return [
        _open_renorm_blocker(e, (
            f"norm target {e['target']} (bound to stage {e.get('stage')}) was named by a "
            f"normative critique and its file still has its baseline bytes -- edit it, "
            f"the re-norming act that closes the difficulty"), steps)
        for e, steps in _open_with_steps(state)
        if e.get("depth", 0) == depth
    ]


ESCALATION_OPEN = "open"
ESCALATION_CLOSED = "closed"
ESCALATION_UNADOPTED = "unadopted"


def rec_field(rec, name: str):
    """A difficulty record's field, whether it is a live `Difficulty` or the dict a closed
    record was filed as."""
    return rec.get(name) if isinstance(rec, dict) else getattr(rec, name, None)


def with_descendants(records):
    for rec in records:
        yield rec
        yield from with_descendants(rec_field(rec, "children") or [])


def live_difficulty_records(state: SessionState) -> list:
    """The records a session has not closed: the stack's suspended ancestors and the open one."""
    return [r for r in (*state.difficulty_stack, state.difficulty) if r is not None]


def escalation_records(state: SessionState) -> Iterator:
    """The top-level difficulty records of `state`, live or closed -- the ones that can be
    escalations in their own right. A nested record closed into its parent by
    `difficulty-close` has all its norm targets moved onto the parent, which carries the
    link from then on; the closed record keeps its own `escalated_to`, but it is the same
    escalation, so descendants are not walked (however many were closed into one parent)."""
    yield from live_difficulty_records(state)
    yield from state.closed_difficulties


def escalation_counterpart(parent_state: SessionState, child_uid: str,
                           child_session: str | None = None) -> str | None:
    """`open` / `closed` when `parent_state` holds the difficulty opened for the child's
    difficulty `child_uid` (its `escalated_from` names it), else None. Only the parent's
    live records are open; everything filed under them or in `closed_difficulties` is closed."""
    def holds(rec) -> bool:
        link = rec_field(rec, "escalated_from") or {}
        return link.get("child_uid") == child_uid and (
            child_session is None or link.get("child_session") == child_session)

    live = live_difficulty_records(parent_state)
    if any(holds(r) for r in live):
        return ESCALATION_OPEN
    below = [c for r in live for c in (rec_field(r, "children") or [])]
    if any(holds(r) for r in with_descendants([*below, *parent_state.closed_difficulties])):
        return ESCALATION_CLOSED
    return None


def escalations_filed_since(parent_state: SessionState, child: SessionState,
                            since: float) -> list[dict]:
    """The `child` escalations routed to `parent_state`'s session whose first routing
    (`filed_at`) falls no earlier than the whole second `since` falls in, each with whether
    `parent_state` holds a counterpart (`adopted`, and `counterpart` as
    `escalation_counterpart` gives it). Only the top-level records are read
    (`escalation_records`), closed ones included, whatever norm they were routed against; a
    record without a filing time is read as older than any run and is not listed. A child
    whose parent link names another session lists nothing."""
    if (child.parent_link or {}).get("parent_session") != parent_state.session_id:
        return []
    floor = int(since)
    filed: list[dict] = []
    for rec in escalation_records(child):
        link = rec_field(rec, "escalated_to") or {}
        stamp = rec_field(rec, "filed_at") or ""
        if link.get("parent_session") != parent_state.session_id or not stamp:
            continue
        try:
            second = int(dt.datetime.fromisoformat(stamp).timestamp())
        except ValueError:
            continue
        if second < floor:
            continue
        uid = rec_field(rec, "uid")
        counterpart = escalation_counterpart(parent_state, uid, child.session_id)
        filed.append({"child_session": child.session_id, "child_uid": uid, "filed_at": stamp,
                      "stage_index": link.get("stage_index"),
                      "norm_digest": link.get("norm_digest"),
                      "adopted": counterpart is not None, "counterpart": counterpart})
    return filed


def escalation_status(child_difficulty, parent_state: SessionState | None,
                      child_session: str | None = None) -> str | None:
    """Where a child's parent-norm escalation stands on the parent's side, derived on read
    from the parent's own state (the parent never writes the child's, so the child's record
    cannot be closed by it): `open` -- the parent holds a difficulty for it and is working
    it; `closed` -- that difficulty is closed; `unadopted` -- the parent holds none. None for
    a record that is no escalation. `parent_state` None (no readable parent record) holds
    no counterpart, hence `unadopted`."""
    if not rec_field(child_difficulty, "escalated_to"):
        return None
    if parent_state is None:
        return ESCALATION_UNADOPTED
    return escalation_counterpart(
        parent_state, rec_field(child_difficulty, "uid"), child_session) or ESCALATION_UNADOPTED


def verify_escalation_record(stage, rec) -> tuple[dict | None, str]:
    """`(escalation, "")` when the child difficulty `rec` is routed to `stage`'s current norm
    of the parent -- a `parent` norm target whose baseline is the stage's current norm digest
    and a declaration stating expected, actual and mismatch -- else `(None, reason)`. The one
    predicate behind the dispatch route, `adopt-escalation` and the `escalation_orphans` gate,
    so what the gate lists is exactly what the command adopts."""
    current = stage_norm_digest(stage)
    targets = [t for t in rec_field(rec, "norm_targets") or []
               if t.get("target") == NORM_TARGET_PARENT and t.get("kind") == NORM_TARGET_KIND_PARENT]
    if not targets:
        return None, "names no parent norm target"
    if not rec_field(rec, "escalated_to"):
        return None, "carries no escalated_to link"
    if not any(t.get("baseline") == current for t in targets):
        return None, (f"parent norm target is stale: its baseline is not stage "
                      f"{stage.index}'s current norm digest")
    decl = rec_field(rec, "declaration")
    if decl is None or not all((rec_field(decl, f) or "").strip()
                               for f in ("expected", "actual", "mismatch")):
        return None, "declaration lacks expected, actual or mismatch"
    decl = _stating_declaration(rec) or decl
    return {"child_uid": rec_field(rec, "uid"), "stage_index": stage.index, "norm_digest": current,
            "declaration": {f: rec_field(decl, f) for f in ("expected", "actual", "mismatch")}}, ""


def _stating_declaration(rec):
    """The declaration of the latest closed descendant of `rec` that itself escalated to the
    parent (it keeps its own `escalated_to`) and states a complete one: a nested record closed
    into `rec` hands `rec` its norm targets and link, but the mismatch it stated stays its own."""
    for desc in reversed(list(with_descendants(rec_field(rec, "children") or []))):
        decl = rec_field(desc, "declaration")
        if rec_field(desc, "escalated_to") and decl is not None and all(
                (rec_field(decl, f) or "").strip() for f in ("expected", "actual", "mismatch")):
            return decl
    return None


def child_escalations(stage, child: SessionState,
                      parent_state: SessionState | None = None) -> tuple[list[dict], str]:
    """The verified escalations among `child`'s live difficulty records (the open one first,
    then the suspended ancestors, innermost first), each as `verify_escalation_record`
    returns it plus `child_session`; with none, `([], reason)` naming the first record's
    refusal. A suspended record is a legitimate escalation: the child opened a new
    difficulty over it after routing it to the parent's norm.

    With `parent_state`, a record the child has filed in `closed_difficulties` also counts
    while that session holds no counterpart for it: a withdrawn start files the open record
    there (`refresh_resumed_child_link`), and an escalation the parent never adopted must not
    vanish from the parent's view with it. An adopted one is the parent's own difficulty and
    is not read again."""
    live = [r for r in (child.difficulty, *reversed(child.difficulty_stack)) if r is not None]
    if parent_state is not None:
        live += [r for r in reversed(child.closed_difficulties)
                 if rec_field(r, "escalated_to")
                 and escalation_counterpart(parent_state, rec_field(r, "uid"),
                                            child.session_id) is None]
    if not live:
        return [], "holds no open difficulty"
    found: list[dict] = []
    first_reason = ""
    for rec in live:
        verified, reason = verify_escalation_record(stage, rec)
        if verified is None:
            first_reason = first_reason or reason
            continue
        found.append({"child_session": child.session_id, **verified})
    return found, ("" if found else first_reason)


def escalation_orphans(state: SessionState, children) -> list[dict]:
    """The linked children's escalations addressed to this session that it has not adopted.
    `children` are the states of the sessions linked to it. Only a record `adopt-escalation`
    would adopt is listed (`child_escalations`): an escalation whose norm digest no longer
    matches its stage's current norm is left out, the stage was replanned since, and a
    blocker nobody can discharge would only strand the session. A child closed by
    `close-child` as superseded adds none: its escalation went with the child."""
    orphans: list[dict] = []
    for child in children:
        if child.node == Node.CLOSED.value:
            continue
        link = child.parent_link or {}
        if link.get("parent_session") != state.session_id:
            continue
        try:
            stage = state.stage(link.get("stage_index"))
        except KeyError:
            continue
        found, _ = child_escalations(stage, child, state)
        orphans.extend({k: v for k, v in e.items() if k != "declaration"} for e in found
                       if escalation_counterpart(state, e["child_uid"], child.session_id) is None)
    return orphans


def escalation_orphan_blockers(orphans: list[dict]) -> list[str]:
    return [
        f"child session {o['child_session']} escalated its difficulty {o['child_uid']} to "
        f"the norm of stage {o['stage_index']} and this session never adopted it -- run "
        f"`adopt-escalation --child {o['child_session']}` to open its counterpart"
        for o in orphans
    ]


def plan_review_active(state: SessionState) -> bool:
    """Whether the thinker-review gate applies to this session.

    Scoped by weight class alone: chat and small-change sessions never pay the
    review cost; SUBSTANTIVE sessions always do. AGENTCTL_PLAN_REVIEW overrides in
    both directions ("1" forces on, "0" forces off). Deliberately NOT routed
    through advisor.resolve_enabled: the advisor is an optional cost knob and its
    kill switch (AGENTCTL_ADVISOR=0 / advisor-mode=off) must not silently defeat a
    mandatory review gate — the gate's only off switch is its own env var.
    Env-only reads, no file/subprocess I/O, so the gate stays pure."""
    env = os.environ.get("AGENTCTL_PLAN_REVIEW")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def _file_sha256(path: str | None) -> str | None:
    """sha256 of a file's bytes, or None when there is nothing readable to hash.

    Shared read for every content-identity check in this module; they differ only
    in what they DO with None — `_plan_review_content_stale` fails open,
    `_binds_across_path_change` fails closed — so each keeps its own posture at
    the call site. Mirrors cli._plan_file_sha256, which cannot be imported here
    (circular); the empty-string sentinel there is that caller's convention."""
    if not path:
        return None
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def plan_digest_equivalent(state: SessionState | None, a: str | None, b: str | None) -> bool:
    """Whether root digests `a` and `b` name the same plan: equal, or linked by a chain of
    `state.plan_conversions` (the single-file and hypertext forms of one plan, in either
    direction and across a revert). A record bound to one form stays bound through the
    conversion; an edit made after it matches no link and re-blocks. `state=None` is plain
    equality, for a caller that holds no session."""
    if not a or not b:
        return a == b
    if a == b:
        return True
    return b in _conversion_component(state, a)


def _conversion_component(state: SessionState | None, digest: str) -> set[str]:
    """`digest` and every root digest linked to it by `state.plan_conversions`."""
    reached = {digest}
    if state is None:
        return reached
    grew = True
    while grew:
        grew = False
        for link in state.plan_conversions:
            ends = {link.old_digest, link.new_digest}
            if ends & reached and not ends <= reached:
                reached |= ends
                grew = True
    return reached


def plan_lineage_root(state: SessionState | None, digest: str) -> str:
    """One stable digest for every form of a plan: the old digest of the earliest
    conversion linking `digest`, else `digest` itself. For a store that compares digests
    by equality (the task accumulator's last-counted version)."""
    if state is None or not digest:
        return digest
    component = _conversion_component(state, digest)
    for link in state.plan_conversions:
        if link.old_digest in component:
            return link.old_digest
    return digest


def _plan_review_content_stale(pr, target_plan: str, state: SessionState | None = None) -> str | None:
    # #16: the coordinator edits plans in place, so a same-path binding is not a
    # content binding — recompute the plan's sha256 and reject a drift. Fail-open:
    # an unreadable target degrades to the path-only binding above, never wedging
    # the gate on a transient read error.
    if not pr.plan_sha256:
        return None
    current = _file_sha256(target_plan)
    if current is None or plan_digest_equivalent(state, current, pr.plan_sha256):
        return None
    return (
        "thinker review is stale — the plan content at "
        f"{target_plan!r} changed since it was reviewed; re-run plan-review"
    )


def _risk_acceptance_stale(ra, doc) -> bool:
    """Mirrors how the review the acceptance answers would itself judge staleness
    at that scope: a moved order/meta always invalidates; a moved stage invalidates
    only an acceptance scoped to that stage — a whole-plan concern's acceptance
    survives an unrelated stage edit, exactly as the whole-plan review's own
    verdict does (see _plan_review_blockers_coverage)."""
    meta_moved, moved_stages = changed_parts(doc, {"meta": ra.meta_digest, "stages": ra.stage_keys})
    if meta_moved:
        return True
    stage_index = _plan_review_scope_stage_index(ra.scope)
    return stage_index is not None and stage_index in moved_stages


def _risk_acceptance_superseded(ra, state: SessionState) -> bool:
    """True for a non-stale acceptance whose concern id survived a plan edit but
    whose text at that id no longer matches what was actually accepted — a
    rephrased/replaced concern at the same id, distinct from `_risk_acceptance_stale`
    (which drops an acceptance whose plan VERSION moved; this instead flags one
    whose version is current but whose concern PROSE moved under it)."""
    review = state.plan_stage_reviews.get(ra.scope) if ra.scope else state.plan_review
    if review is None:
        return True
    ids = _plan_review_concern_ids(review)
    if ra.concern_id not in ids:
        return True
    current_text = review.concerns[ids.index(ra.concern_id)]
    return _normalize_string(current_text) != _normalize_string(ra.concern_text)


def _concern_discharged(scope: str, concern_id: str, concern_text: str, state: SessionState, doc) -> bool:
    return any(
        ra.scope == scope
        and ra.concern_id == concern_id
        and ra.concern_text
        and _normalize_string(ra.concern_text) == _normalize_string(concern_text)
        and not _risk_acceptance_stale(ra, doc)
        for ra in state.risk_acceptances
    )


UNDERSTANDING_TOKEN = "understanding:"


def understanding_challenged(state: SessionState, stable_id: str, text: str, restates: str = "") -> bool:
    """Whether a reviewer's `understanding:` concern has been taken up as a challenge to the
    agreed order, by its own id or by the id it re-raises. Such a concern blocks the agreement
    gate instead of the plan review. Only that one token is ever excluded."""
    if (not state.order_challenges
            or _concern_part_token(text, after_marker=True) != UNDERSTANDING_TOKEN):
        return False
    return (stable_id in {c.id for c in state.order_challenges}
            or challenge_for_restatement(state, restates) is not None)


def challenge_for_restatement(state: SessionState, restates: str):
    """The recorded challenge a chain of `re:` restatements starting at `restates` leads to,
    or None."""
    by_id = {c.id: c for c in state.order_challenges}
    seen: set[str] = set()
    current = restates
    while current and current not in seen:
        if current in by_id:
            return by_id[current]
        seen.add(current)
        entry = state.concern_ledger.get(current)
        current = entry.restates if entry is not None else ""
    return None


def _entry_understanding_challenged(state: SessionState, entry) -> bool:
    return understanding_challenged(state, entry.id, entry.text, entry.restates)


def _review_concern_challenged(state: SessionState, pr, index: int) -> bool:
    # A whole-plan record keeps its ledger ids in `stable_ids`; its `concern_ids` are the local c<n>.
    stable = getattr(pr, "stable_ids", None) or []
    ids = stable if len(stable) == len(pr.concerns) else _plan_review_concern_ids(pr)
    entry = state.concern_ledger.get(ids[index])
    return understanding_challenged(
        state, ids[index], pr.concerns[index], entry.restates if entry is not None else "")


def concern_unresolved(entry, state: SessionState, doc) -> bool:
    """Whether a ledger entry is still open and no risk acceptance discharges it."""
    return entry.status == CONCERN_OPEN and not _concern_discharged(
        entry.scope, entry.local_id, entry.text, state, doc)


def _plan_review_verdict_blockers(pr, *, state: SessionState | None = None, doc=None) -> list[str]:
    if pr.verdict == _PLAN_REVIEW_PASS:
        # CONTRACT INVERSION (reviewer-attested binding): plan_sha256 is now the
        # digest the REVIEWER attested via --plan-digest, not an engine auto-
        # compute. An EMPTY hash on the pass path means the reviewer supplied no
        # proof it read the plan — so a sibling-session reviewer that could not
        # read the plan cannot bind a pass; block and let the difficulty surface.
        # The override branch below is NOT reached by this — the deadlock escape
        # stays attestation-free.
        if not pr.plan_sha256:
            return [
                "thinker review is not attested — the reviewer supplied no "
                "plan-digest proving it read the plan; re-run plan-review with "
                "--plan-digest"
            ]
        return []
    if pr.verdict == _PLAN_REVIEW_OVERRIDE:
        missing = []
        if not (pr.reviewer or "").strip():
            missing.append("reviewer")
        if not (pr.note or "").strip():
            missing.append("note")
        if missing:
            return ["thinker review override requires a non-empty " + " and ".join(missing) + " (the user's explicit escape reason)"]
        return []
    default = [f"thinker review verdict is {pr.verdict!r} — plan blocked until a passing review (or an explicit override) is recorded"]
    # A revise verdict clears only when EVERY concern is discharged — an empty
    # concerns list must never vacuously discharge (nothing to check is not the
    # same as everything checked out), and with no state/doc to check acceptances
    # against, discharge cannot be established at all.
    if pr.verdict != _PLAN_REVIEW_REVISE or not pr.concerns or state is None or doc is None:
        return default
    ids = _plan_review_concern_ids(pr)
    # A freshly-classified record always partitions every concern id into exactly
    # one bucket (even when they all land in the same one), so the two lists sum
    # to len(concerns); a legacy record predating this classification leaves both
    # default-empty, summing to 0 (< len(concerns) whenever concerns is non-empty).
    # Checking the sum rather than "are both lists empty?" also gets the edge case
    # right: a fresh record where EVERY concern happens to be out-of-scope must
    # still read as classified, not be mistaken for an unclassified legacy one.
    classified = len(pr.in_scope_concern_ids) + len(pr.out_of_scope_concern_ids) >= len(pr.concerns)
    blocking_ids = set(pr.in_scope_concern_ids) if classified else set(ids)
    relevant = [(cid, text, i) for i, (cid, text) in enumerate(zip(ids, pr.concerns))
                if cid in blocking_ids]
    relevant = [r for r in relevant if not _review_concern_challenged(state, pr, r[2])]
    unfinished = [e for e in _open_prior_concerns(pr, state, doc)
                  if not _entry_understanding_challenged(state, e)]
    if unfinished:
        held = ", ".join(e.id for e in unfinished)
        default = [
            f"{default[0]}; earlier blocking concern(s) still open: {held} — fix the part "
            "each names, or `risk-accept --concern-id <id>` one you accept"
        ]
    if not relevant:
        return default if unfinished else []
    relevant = [r for r in relevant if concern_is_blocking(pr, r[2])]
    if not relevant:
        return default if unfinished else []
    if not unfinished and all(
        _concern_discharged(pr.scope, cid, text, state, doc) for cid, text, _ in relevant
    ):
        return []
    return default


def _open_prior_concerns(pr, state: SessionState, doc) -> list:
    """Ledger entries for blocking concerns an EARLIER record on `pr`'s scope raised that nothing has
    discharged. Each scope keeps only its latest record, so a later revise whose own
    concerns are all advisory must not make the gate forget a blocker it never
    answered: the ledger is where such a blocker is still found."""
    index = _plan_review_scope_stage_index(pr.scope) if pr.scope else None
    ledger_scope = _plan_review_scope_for_stage(index) if index is not None else pr.scope
    return [
        e for e in state.concern_ledger.values()
        if e.scope == ledger_scope and e.record_seq != pr.record_seq
        and concern_unresolved(e, state, doc)
    ]


def _stale_path_blocker(reviewed_path: str | None, target_plan: str | None) -> str:
    return (
        "thinker review is stale — it examined "
        f"{reviewed_path!r} but the target plan is {target_plan!r}; re-run plan-review on the current plan"
    )


def _binds_across_path_change(pr, target_plan: str | None, state: SessionState | None = None) -> bool:
    """Whether a review recorded at a DIFFERENT path still binds `target_plan`:
    only when the two files are byte-identical, i.e. the plan was renamed rather
    than replaced (#195).

    Fails CLOSED where `_plan_review_content_stale` fails open — a missing
    attestation or an unreadable target leaves the mismatch stale. The fail-open
    default is right for a same-path binding (a transient read error must not
    wedge the gate on a plan whose path the reviewer did name) and wrong here,
    where content identity is the ONLY thing standing in for a path the reviewer
    never saw. Hashing the bytes of the single read also leaves no window for the
    file to change between the readability check and the comparison.

    What makes `pr.plan_sha256` usable as that stand-in is the recorder's refusal
    to store a digest it could not confirm against the reviewer's own target (see
    cli.cmd_plan_review): an unverified attestation here would bind any plan whose
    bytes a caller can hash."""
    if not pr.plan_sha256:
        return False
    current = _file_sha256(target_plan)
    return current is not None and plan_digest_equivalent(state, current, pr.plan_sha256)


_NO_REVIEW_BLOCKER = "no thinker review recorded — run: plan-review (thinker verdict required before this plan is approved/applied)"
_NO_REVIEW_BLOCKER_PAIRWISE = (
    "no thinker review recorded — run scripts/plan-review-topological.py then plan-review-compose "
    "(pairwise review is the required route for a SPAWN-route session; its composed pass is the "
    "thinker verdict this plan needs before it is approved/applied)"
)


class PlanShape(NamedTuple):
    stages: int
    edges: int
    all_small: bool


def plan_shape(doc) -> PlanShape:
    """Stage count, reliance-edge count and whether every stage is `small` — read only
    from fields every stage carries, so no stage kind or prose length moves it. Edges
    are `reliance_set` edges, not review pairs (no `base-<s>` coverage pairs)."""
    stages = list(doc.stages)
    edges = sum(len(reliance_set(doc, s.index)) for s in stages)
    return PlanShape(len(stages), edges, all(s.actor.cost_tier == "small" for s in stages))


def whole_plan_by_shape(doc) -> bool:
    """Whether the plan's shape alone gives it one whole-plan review: one stage, every
    stage small, or fewer reliance edges than the `review-pairwise-min-edges` row. A
    missing or non-integer row never says whole-plan. Route-independent."""
    stages, edges, all_small = plan_shape(doc)
    if stages <= 1 or all_small:
        return True
    try:
        return edges < Thresholds().review_pairwise_min_edges
    except (KeyError, ValueError, OSError):
        return False


def _whole_plan_reader_context_overhead_chars() -> int | None:
    """The reader-context overhead of a whole-plan thinker review: the size of the files
    the spawner composes into a thinker's system prompt (`lib.spawn_prompt_files`, the
    same list `spawn-specialist.py` appends), in bytes, an upper bound on characters.
    The brief scaffold and the question list are not counted, so the estimate can
    under-estimate; that only moves which review the directive asks for, because the gate
    never discards a pair record newer than the latest whole-plan pass
    (`_honours_pair_records`). None when a file cannot be read — the caller then reads
    pairs."""
    try:
        return sum(path.stat().st_size for path in composed_prompt_files(skill_path("thinker")))
    except OSError:
        return None


def _uses_pair_review(state: SessionState | None, doc) -> bool:
    """True on a SPAWN route whose review runs pairwise for this plan (a plan that did
    not load, `doc=None`, reads as pairs); False on any other route."""
    if state is None or state.route != Route.SPAWN.value:
        return False
    return doc is None or pairwise_review_route(state, doc)


def pairwise_review_route(state: SessionState | None, doc=None) -> bool:
    """Whether plan review runs pairwise for this session — the one predicate the
    `submit_plan` directive and the blocker message both read, so trigger and gate
    never name different routes. On a spawn route, decided in this order: the plan
    does not load -> pairs; its whole-plan rendering plus the reader-context overhead
    (unreadable -> pairs) is over the dispatch prompt ceiling -> pairs;
    `whole_plan_by_shape` -> whole-plan review; otherwise pairs. `doc=None` loads
    `state.plan_path`."""
    if state is None or state.route != Route.SPAWN.value:
        return False
    if doc is None:
        try:
            doc = load_plan(state.plan_path) if state.plan_path else None
        except (OSError, PlanError):
            doc = None
    if doc is None:
        return True
    from .render import dispatch_ceiling_chars, render_plan_md
    overhead = _whole_plan_reader_context_overhead_chars()
    if overhead is None or len(render_plan_md(doc)) + overhead > dispatch_ceiling_chars():
        return True
    return not whole_plan_by_shape(doc)


def _no_review_blocker(state: SessionState | None, doc=None) -> str:
    """`doc` is the plan the caller already loaded; None means it did not load, which
    the route predicate reads as pairs, so it is not loaded a second time here."""
    return _NO_REVIEW_BLOCKER_PAIRWISE if _uses_pair_review(state, doc) else _NO_REVIEW_BLOCKER


def _plan_review_blockers_whole(pr, target_plan: str | None, *, state: SessionState | None = None, doc=None) -> list[str]:
    if pr is None:
        return [_no_review_blocker(state, doc)]
    if not target_plan:
        return [_stale_path_blocker(pr.plan_path, target_plan)]
    if pr.plan_path != target_plan:
        # Content identity IS the binding on this branch, so it subsumes the
        # drift check the same-path branch runs — reaching for that check here
        # would only re-read the file to re-confirm the hash just compared.
        if not _binds_across_path_change(pr, target_plan, state):
            return [_stale_path_blocker(pr.plan_path, target_plan)]
    else:
        stale = _plan_review_content_stale(pr, target_plan, state)
        if stale:
            return [stale]
    return _plan_review_verdict_blockers(pr, state=state, doc=doc)


def _plan_review_baseline(pr) -> dict:
    return {
        "meta": pr.reviewed_meta_digest, "stages": pr.reviewed_stage_keys,
        "interfaces": pr.reviewed_interface_keys,
    }


#: Matches a LEADING structural part token (`meta:`, `order:`, `stage:<n>`) a
#: reviewer typed into a `--concern` string, optionally after an already-parsed
#: `cut:`/`add:` remedy prefix (`_REMEDY_TAG_PREFIX_RE`) — anchored at the start
#: of the string, exactly like that remedy prefix, so the bare English word
#: "order" or "meta" appearing anywhere in ordinary prose never counts as naming
#: a part. This parses an explicit PROTOCOL token the engine itself defines
#: (`plan_review_scope_for_stage`, plus the `meta:`/`order:` tags below), not
#: free-text meaning — the permitted case under
#: regex-not-for-semantic-classification.md, not the forbidden one.
_PLAN_REVIEW_PART_TOKEN_RE = re.compile(
    r"^\s*(?:(?:cut|add):\s*)?([A-Za-z]+:\d*)"
)

#: The same token, additionally accepted right after the reviewer's `C<n>:` marker
#: (`blocking: C1: stage:3 ...`). Only the topological pair/unit path asks for it, and only
#: while the delta rule applies (a pass on a row with changed parts).
_PLAN_REVIEW_MARKED_PART_TOKEN_RE = re.compile(
    r"^\s*(?:[Cc][1-4]:\s*)?(?:(?:cut|add):\s*)?([A-Za-z]+:\d*)"
)


def _same_part(token: str, part_name: str) -> bool:
    """Two part tokens name the same part: stage tokens by parsed index
    (`stage:01` == `stage:1`), anything else by exact spelling."""
    a = _plan_review_scope_stage_index(token)
    b = _plan_review_scope_stage_index(part_name)
    if a is not None and b is not None:
        return a == b
    return token == part_name


def _concern_names_part(text: str, part_name: str) -> bool:
    m = _PLAN_REVIEW_PART_TOKEN_RE.match(text)
    return m is not None and _same_part(m.group(1), part_name)


#: The two structural tokens that always name a part OUTSIDE any stage's scope —
#: a stage-scoped reviewer never examined the order or the plan's meta. Distinct
#: from a `stage:<n>` token (checked separately, since only a DIFFERENT stage's
#: number is out-of-scope) and from an arbitrary word-colon prefix like `Risk:`/
#: `Note:`, which _PLAN_REVIEW_PART_TOKEN_RE also matches syntactically but which
#: names no engine-defined part.
_PLAN_REVIEW_RECOGNIZED_NON_STAGE_PREFIXES = ("meta:", "order:", UNDERSTANDING_TOKEN)


def _concern_part_token(text: str, *, after_marker: bool = False) -> "str | None":
    """The concern's leading structural part token, if it is one the engine
    actually defines (`meta:`, `order:`, or a valid `stage:<n>`) — None for an
    untagged concern or one with an unrecognized word-colon prefix (`Risk:`,
    `Note:`, ...), which _PLAN_REVIEW_PART_TOKEN_RE matches syntactically but
    which is not a structural part name, so classify_concerns must not treat it
    as naming (and thus being out-of-scope for) any particular part."""
    regex = _PLAN_REVIEW_MARKED_PART_TOKEN_RE if after_marker else _PLAN_REVIEW_PART_TOKEN_RE
    m = regex.match(_normalize_string(text))
    if m is None:
        return None
    token = m.group(1)
    if token in _PLAN_REVIEW_RECOGNIZED_NON_STAGE_PREFIXES:
        return token
    if _plan_review_scope_stage_index(token) is not None:
        return token
    return None


def classify_concerns(scope: str, ids: list[str], concerns: list[str]) -> "tuple[list[str], list[str]]":
    """Partition each concern id by whether its concern text's leading
    structural part token matches the review's own `scope`.

    Whole-plan scope ("") means everything is in-scope by definition — a
    whole-plan reviewer's remit covers every part. For a stage scope, a concern
    naming a DIFFERENT stage, or `meta:`/`order:`, is out-of-scope (that
    reviewer never examined those parts); an own-stage-tagged concern, or one
    with no recognized part token at all (untagged, or an ad-hoc `Risk:`/
    `Note:` prefix), stays in-scope — an unclassifiable concern defaults to
    blocking, not to being silently waived.

    A stage token compares by its PARSED index, not its raw spelling — `scope`
    itself may carry a non-canonical form (`cmd_plan_review` accepts whatever
    `--scope` string the caller typed, e.g. `stage:01`), so `stage:01` and
    `stage:1` must classify identically regardless of which side (or both)
    wrote the padded form.
    """
    if not scope:
        return list(ids), []
    in_scope: list[str] = []
    out_of_scope: list[str] = []
    for cid, text in zip(ids, concerns):
        token = _concern_part_token(text)
        if token is None:
            in_scope.append(cid)
            continue
        if _same_part(token, scope):
            in_scope.append(cid)
        else:
            out_of_scope.append(cid)
    return in_scope, out_of_scope


EFFECTIVE_BLOCKING = "blocking"
EFFECTIVE_ADVISORY = "advisory"


def effective_concern_severity(
    severity: str, parts, *, has_prev: bool, changed, open_parts,
    restates_dispositioned: bool, new_evidence: bool,
    after_pass_on_changed: bool = False, restates_open: bool = False,
) -> str:
    """The severity a reviewer-written concern is recorded with: `blocking`, or
    `advisory` when the freeze rules apply, or `note` as written.

    A `blocking` concern is downgraded to advisory when (a) every part it names is
    unchanged since the scope's previous record and none of them carries an open blocker
    from an earlier record — a finished part is frozen, an unfixed one is not — or (b)
    it restates (`re:<id>`) a concern already dispositioned (risk-accepted, or closed by
    a later pass/override) and brings no new regression command; a part that still
    carries an open blocker keeps its concern blocking under either rule. A first review (no
    previous record), a concern naming no part, and `new_evidence` (a regression command
    the scope has not seen, or run-demonstrated evidence) downgrade nothing. `parts` are
    the part tokens the concern names; `changed` the ones whose digest moved since the
    scope's previous record; `open_parts` the ones carrying an undischarged blocker.

    `after_pass_on_changed` — the scope's previous record is a pass and some of its parts
    changed since: the review judges the delta, so a blocking concern stays blocking only
    when it names a changed part, sits on a part with an open blocker, or `restates_open`
    — it re-raises an open blocker. One naming no part at all is downgraded here, where
    the rule above would keep it blocking."""
    if severity != SEVERITY_BLOCKING:
        return severity
    if after_pass_on_changed and has_prev and not new_evidence:
        if restates_open or any(p in open_parts for p in parts):
            return EFFECTIVE_BLOCKING
        if not any(p in changed for p in parts):
            return EFFECTIVE_ADVISORY
    if not has_prev or not parts or new_evidence:
        return EFFECTIVE_BLOCKING
    if any(p in open_parts for p in parts):
        return EFFECTIVE_BLOCKING
    if restates_dispositioned or not any(p in changed for p in parts):
        return EFFECTIVE_ADVISORY
    return EFFECTIVE_BLOCKING


def concern_is_blocking(pr, index: int) -> bool:
    """Whether concern `index` of a PlanReview/PlanPairReview blocks. A legacy record
    carries no effective severities and every concern of it blocks."""
    eff = pr.effective_severities
    return index >= len(eff) or eff[index] == EFFECTIVE_BLOCKING


def plan_review_prior_pass(state: SessionState, scope: str, target_plan: str | None):
    """The recorded terminal PASS binding `scope` (state.plan_review_passes), if
    it still binds `target_plan` — same path, or the same bytes across a rename
    (`_binds_across_path_change`), mirroring how every other staleness check in
    this module treats path drift. A stage scope with no pass of its own falls
    back to the whole-plan pass (`scope == ""`): a whole-plan PASS already
    covered every stage, so a stage-scoped revise is bound by the same terminal
    rule, not a loophole around it. None when no pass binds this scope at all
    this approval cycle, or when the recorded one no longer binds the target —
    both are treated as "no terminal pass in force", so cli.cmd_plan_review falls
    back to today's unconditional record-and-overwrite behaviour."""
    prior = state.plan_review_passes.get(scope)
    if prior is None and scope:
        prior = state.plan_review_passes.get("")
    if prior is None or not target_plan:
        return None
    if prior.plan_path != target_plan and not _binds_across_path_change(prior, target_plan, state):
        return None
    return prior


def pair_status(state: SessionState, doc, plan_path: str, pair: str) -> str:
    """Whether review id `pair` — a pair `<b>-<s>` or a unit `unit:<node>` — has been
    reviewed, and with what verdict: the one currency rule every consumer of a
    `PlanPairReview` calls, so what makes a record count cannot drift between them.

    `missing` — no record, or one computed against a different plan path. A legacy
    id (`plan-<s>`, `base-plan`, `unit:plan`) with a record is `stale:legacy`, never
    current. A unit is `stale:unit` when its stored `unit_norm` differs from
    `plan.unit_currency_hash`. A content-keyed pair compares its stored
    `PAIR_CONTENT_KEYS` with a fresh `plan.pair_content`, the first that moved giving
    `stale:<key without _norm>` (`edge`, `base`, `service_iface`, `service`); a
    pair record written before the content digests is judged by `plan.pair_currency_keys`
    against `plan.pair_binding` (`stale:<key sans _digest/_key>`). With all current the
    verdict is reported — `current` for a pass, `override`, or `revise`. Raises
    ValueError for an id `doc` does not have."""
    record = state.plan_pair_reviews.get(pair)
    if record is None or record.plan_path != plan_path:
        return "missing"
    if is_legacy_review_id(pair):
        return "stale:legacy"
    stale = _pair_staleness(record, doc, plan_path, pair)
    if stale:
        if record.held and not is_unit_id(pair) and record.held == review_currency_hash(doc, pair):
            return "held"
        return stale
    if record.verdict == _PLAN_REVIEW_PASS or _revise_only_challenged(state, record):
        return "current"
    return record.verdict


def _revise_only_challenged(state: SessionState, record) -> bool:
    """Whether a `revise` record blocks on nothing but `understanding:` concerns the agreement
    gate has taken up as challenges."""
    if record.verdict != _PLAN_REVIEW_REVISE or not state.order_challenges:
        return False
    blocking = [i for i in range(len(record.concerns)) if concern_is_blocking(record, i)]
    return bool(blocking) and all(_review_concern_challenged(state, record, i) for i in blocking)


def _pair_staleness(record, doc, plan_path: str, pair: str) -> str:
    """The `stale:<part>` reason `record` no longer matches `doc`, or "" when it does.
    A legacy pair record (no content digests) whose stored file digest still equals the
    bytes at `plan_path` is current whatever its render-derived binding says: the plan
    it reviewed is the plan on disk, only the renderer moved."""
    if is_unit_id(pair):
        return "stale:unit" if record.unit_norm != unit_currency_hash(doc, pair) else ""
    if record.is_content_keyed:
        fresh_content = pair_content(doc, pair)
        stored_content = record.content()
        for key in PAIR_CONTENT_KEYS:
            if stored_content[key] != fresh_content[key]:
                return "stale:" + key.removesuffix("_norm")
        return ""
    if record.plan_sha256 and _file_sha256(plan_path) == record.plan_sha256:
        return ""
    fresh = pair_binding(doc, pair)
    stored = record.binding()
    for key in pair_currency_keys(doc, pair):
        if stored[key] != fresh[key]:
            return "stale:" + key.removesuffix("_digest").removesuffix("_key")
    return ""


PAIR_SATISFIED = ("current", "override", "held")


def pair_binding_hash(doc, pair: str) -> str:
    """sha256 of `pair`'s seven-digest binding, joined in `PAIR_BINDING_KEYS` order —
    the value a whole-plan record keeps per pair in `reviewed_pair_bindings`."""
    binding = pair_binding(doc, pair)
    text = "\n".join(f"{key}={binding[key]}" for key in PAIR_BINDING_KEYS)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pair_baseline_bindings(doc) -> "dict[str, str]":
    return {pid: pair_binding_hash(doc, pid) for pid in review_pairs(doc)}


def pair_baseline_currency(doc) -> "dict[str, str]":
    return {pid: pair_currency_hash(doc, pid) for pid in review_pairs(doc)}


def unit_baseline_currency(doc) -> "dict[str, str]":
    return {uid: unit_currency_hash(doc, uid) for uid in review_units(doc)}


def pair_depths(doc) -> "dict[int | str, int]":
    """Depth of every unit node (`base` and each stage) in the graph whose edges are
    the review pairs (b -> s): a node no pair serves is a root at 0, any other is 1 +
    the depth of the deepest base that relies on it. Raises PlanError naming the
    cycle when the graph has one."""
    edges = [split_pair_id(pid) for pid in review_pairs(doc)]
    bases_of: "dict[int | str, list[int | str]]" = {}
    for b, s in edges:
        bases_of.setdefault(s, []).append(b)
        bases_of.setdefault(b, [])
    for uid in review_units(doc):
        bases_of.setdefault(unit_node(uid), [])
    depths: "dict[int | str, int]" = {}
    visiting: list = []

    def depth(node):
        if node in depths:
            return depths[node]
        if node in visiting:
            cycle = visiting[visiting.index(node):] + [node]
            raise PlanError("review pair graph has a cycle: " + " -> ".join(str(n) for n in cycle))
        visiting.append(node)
        value = 1 + max((depth(b) for b in bases_of[node]), default=-1)
        visiting.pop()
        depths[node] = value
        return value

    for node in bases_of:
        depth(node)
    return depths


def pair_prereqs(
    doc, pair: str, depths: "dict[int | str, int] | None" = None,
    pairs: "tuple[str, ...] | None" = None,
) -> "list[str]":
    """Every shallower pair whose service is one of `pair`'s two endpoints, in
    `review_pairs` order — the pairs that settle what `pair`'s briefs are
    relied on for. A caller walking every pair passes `depths` and `pairs` so
    neither is recomputed per call."""
    depths = depths if depths is not None else pair_depths(doc)
    pairs = pairs if pairs is not None else review_pairs(doc)
    b, s = split_pair_id(pair)
    prereqs = []
    for pid in pairs:
        other_b, other_s = split_pair_id(pid)
        if other_s in (b, s) and depths[other_b] < depths[b]:
            prereqs.append(pid)
    return prereqs


def pair_walk(state: SessionState, doc, plan_path: str) -> "list[dict]":
    """One row per review unit and pair — `pair` (the id), `kind` (`unit`/`pair`),
    `base`, `service`, `level`, `status`, `ready`, `waiting` — units first (in
    `review_units` order), then pairs (in `review_pairs` order). A unit's level is
    its depth; a pair's level is its SERVICE's depth (so the service's unit is
    reviewed before the pair and the base's unit at an earlier level), pushed one
    past its deepest prerequisite pair when that shares the depth (two bases of
    one service) — a level's rows share no input and may run in one batch.
    Readiness is advisory: a row is ready once every prerequisite — the units of a
    unit's bases, the units of both a pair's ends, and the shallower pairs
    `pair_prereqs` names — is current or override."""
    depths = pair_depths(doc)
    units = review_units(doc)
    pairs = review_pairs(doc)
    status = {rid: pair_status(state, doc, plan_path, rid) for rid in units + pairs}
    edges = [split_pair_id(pid) for pid in pairs]
    pair_levels: "dict[str, int]" = {}

    def pair_level(pid: str) -> int:
        # Prerequisites have a strictly shallower base, so the recursion is well-founded.
        if pid not in pair_levels:
            service = split_pair_id(pid)[1]
            pair_levels[pid] = max(
                [depths[service]]
                + [pair_level(q) + 1 for q in pair_prereqs(doc, pid, depths, pairs)]
            )
        return pair_levels[pid]

    rows = []
    for uid in units:
        node = unit_node(uid)
        bases = {unit_id(b) for b, s in edges if s == node}
        waiting = [u for u in units if u in bases and status[u] not in PAIR_SATISFIED]
        rows.append({
            "pair": uid, "kind": "unit", "base": str(node), "service": "",
            "level": depths[node], "status": status[uid], "ready": not waiting,
            "waiting": waiting, **_carry_marks(state, uid, status[uid]),
        })
    for pid in pairs:
        b, s = split_pair_id(pid)
        waiting = [u for u in (unit_id(b), unit_id(s)) if status[u] not in PAIR_SATISFIED]
        waiting += [p for p in pair_prereqs(doc, pid, depths, pairs) if status[p] not in PAIR_SATISFIED]
        rows.append({
            "pair": pid, "kind": "pair", "base": str(b), "service": str(s),
            "level": pair_level(pid), "status": status[pid], "ready": not waiting,
            "waiting": waiting, **_carry_marks(state, pid, status[pid]),
        })
    return rows


def _carry_marks(state: SessionState, rid: str, status: str) -> dict:
    """The `held` / `carried` flags of a walk row, present only on a row that has one — a
    row of a plan nothing was carried onto keeps its keys as they were."""
    record = state.plan_pair_reviews.get(rid)
    marks = {}
    if status == "held":
        marks["held"] = True
    if record is not None and record.carried_tier is not None:
        marks["carried"] = True
    return marks


def has_pair_records_for(state: SessionState, target_plan: "str | None") -> bool:
    """Whether a PAIR record (legacy ids included) exists for `target_plan`. A unit
    record alone never counts: it must not switch a plan onto the coverage route."""
    return bool(target_plan) and any(
        record.plan_path == target_plan
        for pid, record in state.plan_pair_reviews.items() if not is_unit_id(pid)
    )


def _revised_since(state: SessionState, plan_path: str, rid: str, baseline) -> bool:
    record = state.plan_pair_reviews.get(rid)
    return (
        record is not None and record.plan_path == plan_path
        and record.verdict == _PLAN_REVIEW_REVISE and record.record_seq > baseline.record_seq
    )


def walk_stale_units(state: SessionState, doc, plan_path: str, baseline) -> "list[str]":
    """The walk-stale units in `review_units` order: a unit whose currency hash
    differs from `baseline`'s recorded one or that the baseline never recorded (every
    unit when it recorded none: a baseline written before units existed), and a unit
    not current/override whose own latest record is a revise written after the
    baseline."""
    units = review_units(doc)
    currency = baseline.reviewed_unit_currency if baseline is not None else None
    if not currency:
        return list(units)
    stale = []
    for uid in units:
        if currency.get(uid) != unit_currency_hash(doc, uid):
            stale.append(uid)
        elif (pair_status(state, doc, plan_path, uid) not in PAIR_SATISFIED
              and _revised_since(state, plan_path, uid, baseline)):
            stale.append(uid)
    return stale


def walk_stale_pairs(state: SessionState, doc, plan_path: str, baseline) -> "list[str]":
    """The walk-stale set of pairs in `review_pairs` order: a pair whose content
    currency hash (`plan.pair_currency_hash` — only the evidence the reviewer was
    shown) differs from the one `baseline` (a whole-plan record) recorded, a pair the
    baseline never recorded (every pair when it recorded no content-keyed currency),
    and a pair not current/override whose own latest record is a revise written
    after the baseline."""
    pairs = review_pairs(doc)
    currency = (baseline.reviewed_pair_currency if baseline is not None else None) or {}
    stale = []
    for pid in pairs:
        if currency.get(pid) != pair_currency_hash(doc, pid):
            stale.append(pid)
        elif (pair_status(state, doc, plan_path, pid) not in PAIR_SATISFIED
              and _revised_since(state, plan_path, pid, baseline)):
            stale.append(pid)
    return stale


def _plan_review_regression_evidence(prior_pass, review, doc) -> bool:
    """Whether a post-pass `revise` review carries run-demonstrated evidence
    sufficient to overturn `prior_pass` (a whole-plan or stage-scoped PASS
    recorded earlier this approval cycle — see `state.plan_review_passes`).

    Two independent conditions, both required:
      1. `review.regression_command` was actually RUN and exited non-zero
         (`regression_exit` non-None and non-zero) — a command that never ran,
         or that came back green, proves nothing about the plan having
         regressed and is refused as evidence (see PlanReview.regression_command's
         docstring).
      2. At least one of `review.concerns` names, via the `_concern_names_part`
         structural token match, a part (`meta:`/`order:`, or `stage:<n>`) that
         `changed_parts` reports as changed since `prior_pass` was recorded —
         reusing the SAME staleness machinery `_plan_review_blockers_coverage`/
         `plan_review_delta` already use. Without this, a red regression command
         on an UNRELATED part of the plan could overturn a pass that never
         claimed anything about that part.

    Only an IN-SCOPE concern (`review.in_scope_concern_ids`, already computed
    by the caller via `classify_concerns` before this runs) counts toward
    condition 2 — a stage-scoped reviewer's regression command is presumed to
    exercise only its own scope, so an out-of-scope concern naming a changed
    part elsewhere proves nothing about a regression THIS review witnessed.

    `doc` may be None (an unloadable target plan) — a change-since-pass claim
    cannot be established against no plan at all, so this returns False rather
    than guessing."""
    if review.regression_exit is None or review.regression_exit == 0:
        return False
    if doc is None or not review.concerns:
        return False
    meta_moved, moved_stages = changed_parts(doc, _plan_review_baseline(prior_pass))
    changed_names: set[str] = set()
    if meta_moved:
        changed_names.add("meta:")
        changed_names.add("order:")
    changed_names.update(_plan_review_scope_for_stage(i) for i in moved_stages)
    if not changed_names:
        return False
    in_scope_ids = set(review.in_scope_concern_ids)
    for cid, concern in zip(_plan_review_concern_ids(review), review.concerns):
        if cid not in in_scope_ids:
            continue
        text = _normalize_string(concern)
        if any(_concern_names_part(text, name) for name in changed_names):
            return True
    return False


def plan_review_scope_moved_since_pass(prior_pass, doc, scope: str) -> bool:
    """Whether `scope`'s OWN part (the whole plan's meta/order for `""`, or one
    stage for `"stage:<n>"`) is among the parts `changed_parts` reports as moved
    since `prior_pass` was recorded — the same staleness computation
    `_plan_review_regression_evidence` runs, but asking about ONE scope rather
    than searching every concern for a name match.

    cli.cmd_plan_review's post-pass-unevidenced branch uses this to decide
    whether to record the revise at its own scope (`state.plan_stage_reviews`/
    `state.plan_review`): recording matters only when THIS scope's coverage is
    actually what `_plan_review_blockers_coverage` will demand next — a
    stage-scoped revise at an UNMOVED stage has nothing to cover (the loop over
    `moved_stages` never reaches it), so leaving the prior pass as the sole
    record there is correct, not an oversight (test_stage_scoped_revise_after_
    whole_plan_pass_is_terminal). A moved scope with no record would otherwise
    make `risk-accept`/`override` at that scope find nothing to discharge
    (test_risk_accept_scope_stage_clears_the_gate_end_to_end).

    `doc is None` (unloadable target) answers False, same fail-closed default
    as `_plan_review_regression_evidence` — a change-since-pass claim cannot be
    established against no plan at all."""
    if doc is None:
        return False
    meta_moved, moved_stages = changed_parts(doc, _plan_review_baseline(prior_pass))
    if not scope:
        return meta_moved
    stage_index = _plan_review_scope_stage_index(scope)
    return stage_index is not None and stage_index in moved_stages


#: Leading structural remedy prefix a reviewer may type onto a `--concern` string
#: — "cut" to propose narrowing scope, "add" to propose adding it. Descriptive
#: telemetry only (PlanReview.remedy_tags docstring): the engine holds no
#: preference between the two.
_REMEDY_TAG_PREFIX_RE = re.compile(r"^\s*(cut|add):\s*")


def _remedy_tag_for_concern(concern: str) -> str:
    m = _REMEDY_TAG_PREFIX_RE.match(concern or "")
    return m.group(1) if m else ""


class _ReviewScope(NamedTuple):
    meta_moved: bool
    moved: "set[int]"
    reliant: "dict[int, list[int]]"

    @property
    def stages(self) -> "set[int]":
        return self.moved | set(self.reliant)


def review_scope(doc, whole) -> _ReviewScope:
    """The one computation of what a refinement owes review, against the whole-plan
    record `whole` (None reads as an empty baseline): the stages whose own key moved,
    and `{consumer: [moved suppliers whose interface moved]}` for every direct consumer
    of such a supplier -- a consumer that is itself moved included, since its own
    pass is of no use if it was written against the supplier's earlier interface. A
    baseline recording no interface for a moved stage cannot show it unchanged
    (`plan.moved_interfaces`), so its consumers are in. `plan_review_delta` reports this
    scope and the blockers enforce it; neither recomputes it."""
    baseline = (
        _plan_review_baseline(whole) if whole is not None
        else {"meta": "", "stages": {}, "interfaces": {}}
    )
    meta_moved, moved = changed_parts(doc, baseline)
    if meta_moved:
        return _ReviewScope(True, moved, {})
    reliant: dict[int, list[int]] = {}
    for supplier in sorted(moved_interfaces(doc, baseline["interfaces"], moved)):
        for consumer in sorted(consumers(doc, supplier)):
            reliant.setdefault(consumer, []).append(supplier)
    return _ReviewScope(False, moved, reliant)


def _interface_unseen(doc, stage_review, suppliers) -> bool:
    """Whether `stage_review` did not record some supplier's interface as it is now (a
    record from before interfaces were kept records none, so it never has)."""
    seen = {str(k): v for k, v in stage_review.reviewed_interface_keys.items()}
    current = plan_interface_digests(doc, set(suppliers))
    return any(seen.get(str(m)) != current[m] for m in suppliers)


class _PairRoute(NamedTuple):
    walk_stale: "list[str]"
    status: "dict[str, str]"
    discharged: bool
    scope: _ReviewScope
    error: str = ""


def _pair_route(state: SessionState, doc, plan_path: "str | None") -> "_PairRoute | None":
    """The pair-driven coverage route's one decision: the walk-stale set W, each
    member's `pair_status`, whether the all-or-nothing rule holds (every member
    current or override) and the stages that moved since the whole-plan baseline.
    None when the route does not apply — no baseline, no pair record for
    `plan_path`, a baseline that does not bind it, a moved meta/order or a
    baseline verdict that still blocks; `error` is set (and nothing discharged)
    when the pairs cannot be enumerated."""
    whole = state.plan_review
    if whole is None or not has_pair_records_for(state, plan_path):
        return None
    if whole.plan_path != plan_path and not _binds_across_path_change(whole, plan_path, state):
        return None
    scope = review_scope(doc, whole)
    if scope.meta_moved or _plan_review_verdict_blockers(whole, state=state, doc=doc):
        return None
    try:
        walk_stale = (
            walk_stale_units(state, doc, plan_path, whole)
            + walk_stale_pairs(state, doc, plan_path, whole)
        )
    except PlanError as exc:
        return _PairRoute([], {}, False, scope, str(exc))
    status = {pid: pair_status(state, doc, plan_path, pid) for pid in walk_stale}
    return _PairRoute(
        walk_stale, status, all(s in PAIR_SATISFIED for s in status.values()), scope,
    )


def _plan_review_blockers_coverage(state: SessionState, target_plan: str, doc) -> list[str]:
    """The whole-plan review covers everything it passed on the day its recorded
    keys still match; a moved stage owes its own stage-scoped pass at the CURRENT
    key. A moved meta/order always demands a fresh whole-plan review — a
    stage-scoped reviewer never saw the order, so it cannot re-cover a meta
    change no matter how current its own stage's key is.

    When a pair record exists for `target_plan`, the walk-stale set W
    (`walk_stale_pairs`) is computed whatever `changed_parts` reports: every moved
    stage's obligation discharges via pairs only if EVERY pair of W is current or
    override, and each uncovered member of W adds a blocker naming its pair. W holds
    unit records (`unit:base`, `unit:<n>`) beside the pairs, and an uncovered unit
    adds a blocker naming it exactly as an uncovered pair does, so a stage no pair
    names is still held to a review.

    A path that differs is excused by byte identity and by nothing weaker: the
    recorded meta/stage keys this function decides staleness by cover only what
    `plan_meta_digest`/`plan_stage_digests` hash, so a DIFFERENT file agreeing on
    those still differs freely in `task_id`, `final_check`, `delivery_worktree`
    and `external_research` — hence the same `_binds_across_path_change` check
    `_plan_review_blockers_whole` applies, not a weaker "some keys were
    recorded" test."""
    whole = state.plan_review
    if whole is None:
        return [_no_review_blocker(state, doc)]
    if whole.plan_path != target_plan and not _binds_across_path_change(whole, target_plan, state):
        return [_stale_path_blocker(whole.plan_path, target_plan)]
    scope = review_scope(doc, whole)
    if scope.meta_moved:
        return [
            "thinker review is stale — the plan's meta/order changed since it was "
            "reviewed; re-run plan-review"
        ]
    blockers = _plan_review_verdict_blockers(whole, state=state, doc=doc)
    if blockers:
        return blockers
    if not has_pair_records_for(state, target_plan):
        for index in sorted(scope.stages):
            blockers = _stage_route_gaps(state, target_plan, doc, index, scope.reliant.get(index, ()))
            if blockers:
                return blockers
        return []
    route = _pair_route(state, doc, target_plan)
    assert route is not None, "the inline checks above are exactly _pair_route's applicability conditions"
    if route.error:
        return [f"review pairs cannot be enumerated for this plan: {route.error}"]
    # a stage's own stage:<n> pass covers the pairs touching that stage
    stage_gaps = {index: _stage_route_gaps(state, target_plan, doc, index, scope.reliant.get(index, ()))
                  for index in sorted(scope.stages)}
    blockers = []
    if not route.discharged:
        blockers = next((b for b in stage_gaps.values() if b), [])
    for pid in route.walk_stale:
        if route.status[pid] in PAIR_SATISFIED:
            continue
        ends = (unit_node(pid),) if is_unit_id(pid) else split_pair_id(pid)
        scoped_ends = [x for x in ends if x in scope.stages]
        if scoped_ends and all(not stage_gaps[x] for x in scoped_ends):
            continue
        kind = "unit" if is_unit_id(pid) else "pair"
        blockers.append(
            f"review {kind} {pid} is {route.status[pid]} and is not covered by a stage-scoped "
            f"pass — run: plan-review-topological.py --pairs {pid}"
        )
    return blockers


def _stage_route_gaps(
    state: SessionState, target_plan: str, doc, index: int, relied_on: "tuple | list" = (),
) -> list[str]:
    """What keeps in-scope stage `index` from being covered by its own `stage:<n>`
    review at its current key; [] when that stage-scoped pass stands. `relied_on` are
    the suppliers whose declared product moved (`review_scope().reliant[index]`): the
    pass must also have recorded each of their interfaces as they are now."""
    scope = _plan_review_scope_for_stage(index)
    spr = state.plan_stage_reviews.get(scope)
    if spr is None or (spr.plan_path != target_plan
                       and not _binds_across_path_change(spr, target_plan, state)):
        if relied_on:
            return [
                f"stage {index} relies on stage(s) {sorted(relied_on)} whose declared product "
                f"changed since the whole-plan review; needs its own pass — run: "
                f"plan-review --scope {scope}"
            ]
        return [
            f"stage {index} changed since the whole-plan review; needs its own "
            f"pass — run: plan-review --scope {scope}"
        ]
    if relied_on and _interface_unseen(doc, spr, relied_on):
        return [
            f"thinker review for stage {index} predates the changed declared product of "
            f"stage(s) {sorted(relied_on)}; re-run plan-review --scope {scope}"
        ]
    stage_meta_moved, stage_moved = changed_parts(doc, _plan_review_baseline(spr))
    if stage_meta_moved:
        return [
            f"thinker review for stage {index} is stale — the plan's meta/order "
            "changed since it was reviewed; re-run plan-review (a stage-scoped "
            "review cannot cover a meta change)"
        ]
    if index in stage_moved:
        return [
            f"thinker review is stale — stage {index} changed again since "
            f"{scope!r} was reviewed; re-run plan-review --scope {scope}"
        ]
    return _plan_review_verdict_blockers(spr, state=state, doc=doc)


def pair_discharged_stages(state: SessionState, doc, plan_path: str) -> "list[str]":
    """The `stage:<n>` scopes that show no blocker only because every pair of the
    walk-stale set is current or override, not because of their own stage-scoped
    pass. Empty unless the coverage route is pair-driven and reachable."""
    route = _pair_route(state, doc, plan_path)
    if route is None or not route.discharged:
        return []
    return [
        _plan_review_scope_for_stage(index) for index in sorted(route.scope.stages)
        if _stage_route_gaps(state, plan_path, doc, index, route.scope.reliant.get(index, ()))
    ]


#: Message substituted for whatever `plan_review_blockers` would otherwise return once
#: the round-release fires (see `plan_review_round_release_active`). Names the two
#: decisions the ORDER, not the engine, must resolve — a scope/risk question is the
#: customer's to answer, so this never clears the block by itself; it only stops
#: demanding a further review and routes to an explicit choice instead.
#: Every act it names must be EXECUTABLE from this state: `approve` is not (the release
#: keeps the blockers non-empty by design) and neither is `risk-accept` once a
#: resubmission has staled the acceptances — a directive whose exits all bounce is the
#: livelock this plan exists to remove. Hence `plan-review --verdict override`, the one
#: existing act that both records the decision and opens the gate WITHOUT a further
#: review. But it is not the only executable exit: `_round_release_wrap` only ever
#: substitutes this message when `blockers` is already non-empty (`if not blockers:
#: return blockers`), so a FRESH whole-plan review that comes back `pass` never reaches
#: this message at all — it clears `plan_review_blockers` the same way it always has,
#: at any round count (see `test_a_recorded_pass_still_clears_regardless_of_rounds`).
#: An earlier revision of this message named `override` as if it were the only way
#: forward, which made an honest passing review look, once recorded, like it had been
#: an override — this message now says so explicitly rather than leaving that exit
#: for the reader to infer from the code.
#:
#: The exits are listed in the order to try them — the reflection exit (an
#: overcome-difficulty cycle on why the loop did not converge) first, the fresh pass
#: second, the override last — because the override is the one that ends the loop
#: without addressing it; an agent-authored override is admitted only with the
#: reflection exit's record (`cli._plan_review_override_refusal`).
_PLAN_REVIEW_ROUND_RELEASE_MESSAGE = (
    "review round budget exhausted at round {rounds} (active review rounds count "
    "against config.md's effort-replan-absolute threshold, reused) — no further thinker review is required, but the "
    "decision is the coordinator's and must be recorded. Three exits, all executable from this "
    "state, in the order to try them: (1) the reflection exit — run the overcome-difficulty "
    "cycle on why the review loop did not converge (declare, investigate, critique naming "
    "differences_to_remove, then normalize with a real factor, not a waiver), then act on "
    "that critique: revise the plan, or split or cut its scope; (2) run a fresh whole-plan "
    "thinker review and record plan-review --verdict "
    "pass — this clears the gate exactly as an on-budget pass always does, because it "
    "is an honest pass, not an override — on a plan too large for one reviewer, run "
    "plan-review-topological.py over its pairs and then plan-review-compose; or (3) last, "
    "go ahead with the plan as it stands, without a further review, by running "
    "plan-review --verdict override --reviewer <you> --note <why it is acceptable> — an "
    "agent-authored override is admitted only with the reflection exit's record: a "
    "complete difficulty record declared after this release, with differences_to_remove "
    "and a real normalization, which the override then consumes. To cut scope instead, edit the plan and "
    "re-apply it by the route your state allows — `submit-plan` before approval, "
    "`replan --plan <edited>` after it — but the budget does not refill, so cutting "
    "scope does not by itself open this gate; `approve` still answers to every other "
    "gate as well"
)

#: Terminal-pass variant of the message above, substituted instead whenever
#: `state.plan_review_passes` is non-empty — a whole-plan or stage pass was
#: already recorded this approval cycle, which makes it terminal (see
#: `_plan_review_regression_evidence`). "Run a fresh whole-plan thinker review"
#: is dropped as an exit here on purpose: an on-budget pass ALWAYS still clears
#: the gate directly (`_round_release_wrap` never substitutes when blockers is
#: already empty), so this message is only ever reached with blockers non-empty
#: while a pass stands recorded — i.e. an unevidenced post-pass revise, or a
#: revise that genuinely overturned the pass with regression evidence. Neither
#: is fixed by spending a further review round; only override or a scope edit
#: is.
_PLAN_REVIEW_ROUND_RELEASE_MESSAGE_POST_PASS = (
    "review round budget exhausted at round {rounds} (active review rounds count "
    "against config.md's effort-replan-absolute threshold, reused) — a whole-plan or stage thinker PASS was already "
    "recorded this approval cycle, and a recorded pass is terminal: 'run a fresh "
    "whole-plan thinker review' is no longer an exit, because an on-budget pass would have "
    "cleared the gate directly rather than reaching this message at all. The decision "
    "is the coordinator's and must be recorded. Two exits, both executable from this state, "
    "in the order to try them: (1) the reflection exit — run the overcome-difficulty cycle "
    "on why the review loop did not converge (declare, investigate, critique naming "
    "differences_to_remove, then normalize with a real factor, not a waiver), then act on "
    "that critique by editing the plan as the concern proposes (cut or add) and "
    "re-applying it by the route your state allows; or (2) last, go ahead with the plan as "
    "it stands, without a further review, by running plan-review --verdict override "
    "--reviewer <you> --note <why it is acceptable> — an agent-authored override is "
    "admitted only with the reflection exit's record: a complete difficulty record "
    "declared after this release, with differences_to_remove and a real normalization, "
    "which the override then consumes. Re-apply an edited plan by the route your state "
    "allows — `submit-plan` before approval, `replan --plan <edited>` after it — but the "
    "budget does not refill, so editing the plan does not by itself open this gate; "
    "`approve` still answers to every other gate as well"
)


#: The plan-review axis's round-release valve (see `round_release.RoundReleaseCounter`)
#: — one instance per axis, all three sharing the same threshold accessor
#: (`Thresholds.effort_replan_absolute`) and comparison, differing only in WHERE their
#: round count lives.
#:
#: Keep the local non-convergence count as a floor. A CLI command
#: supplies the task window on load and after every counter change.
#: A bare legacy state without the live window conservatively uses the total.
_PLAN_REVIEW_ROUND_COUNTER = RoundReleaseCounter(
    name="plan_review",
    getter=lambda state: max(state.plan_review_rounds,
                             getattr(state, "review_window_rounds", getattr(state, "review_rounds", 0))),
)
_CODE_REVIEW_ROUND_COUNTER = RoundReleaseCounter(
    name="code_review", getter=lambda state: state.code_review_rounds,
)
_PLAN_ENUMERATE_ROUND_COUNTER = RoundReleaseCounter(
    name="plan_enumerate", getter=lambda bag: bag.get("enumerate_pass"),
)


def plan_review_round_release_active(state: SessionState | None, thr: Thresholds | None = None) -> bool:
    """True once the plan-review round count has reached the threshold this
    stage reuses rather than duplicating — config.md's `effort-replan-absolute`. The count is
    the larger of local and open task rounds (see `_PLAN_REVIEW_ROUND_COUNTER`). Past this
    point `plan_review_blockers` stops demanding another review pass and routes to the user
    instead (see `_PLAN_REVIEW_ROUND_RELEASE_MESSAGE`).

    The count spans BOTH review loops, since both are the same difficulty wearing two
    costumes: `cmd_submit_plan` advances it per PLAN_READY resubmission before approval,
    and `cmd_plan_review` advances it per plan VERSION reviewed after approval — the
    `replan` loop, which is where review cycles overwhelmingly recur. It resets at
    `approve` and at `replan` respectively (see `state.plan_review_counted_digest`).

    "A review actually happened" is carried by the count itself — `cmd_submit_plan`
    advances it only while a review record stands, `cmd_plan_review` only when recording
    one — and deliberately NOT re-derived here from the records still on file. Re-deriving
    it reads a PAST event off a PRESENT record, and the two diverge exactly when a
    stage-scoped review is staled by the same edit that answers it: three spent rounds
    would then look like none.

    Delegates to `_PLAN_REVIEW_ROUND_COUNTER` (see `round_release.RoundReleaseCounter`);
    kept as a standalone function because it is part of this module's public surface
    (imported directly by cli.py and the test suite)."""
    return _PLAN_REVIEW_ROUND_COUNTER.release_active(state, thr)


def review_booked_minutes(state: SessionState) -> float:
    """Active minutes booked on the session so far — the quantity the minutes trigger
    measures a cycle's elapsed time against."""
    return float((state.effort_actuals or {}).get(effort.ACTUAL_MINUTES_KEY) or 0.0)


def review_trigger(state: SessionState | None, thr: Thresholds | None = None) -> dict | None:
    """The review-cost trigger the session has crossed, or None. Pure: reads the counters
    `cli` keeps on the state and the three config.md rows, writes nothing.

    Three triggers, checked in this order: `cycle_acts` (counted review acts in the open
    pre-approval cycle), `cycle_minutes` (booked active minutes since the cycle's anchor),
    `stage_streak` (consecutive non-passing counted reviews of one stage's own record).
    `cycle_minutes` is retired except while a migrated window arming is open: planning's
    wall-clock is judged by the planning arming's own budget (`effort`), not by this row.
    A row that is missing or not an integer disarms its trigger. A trigger that already
    fired on this evidence (`review_trigger_spent`) stays quiet: the acts trigger counts
    the acts since its last fire, the streak trigger fires again only on a larger value,
    the minutes trigger once per anchor (`review_trigger_spent["cycle_minutes"]` holds the
    anchor it fired on).

    The result is `{trigger, value, threshold, stage}` — `stage` is the stage key for a
    streak and None otherwise."""
    if state is None:
        return None
    if thr is None:
        try:
            thr = Thresholds()
        except (OSError, UnicodeDecodeError):
            return None
    spent = state.review_trigger_spent or {}
    if state.review_cycle_open:
        acts_row = thr.review_cycle_acts()
        acts_since_fire = state.review_cycle_acts - spent.get("cycle_acts", 0)
        if acts_row is not None and acts_since_fire >= acts_row:
            return {"trigger": "cycle_acts", "value": acts_since_fire,
                    "threshold": acts_row, "stage": None}
        minutes_row = thr.review_cycle_active_minutes()
        anchor = state.review_cycle_minutes_anchor
        window_open = effort_segments.window_arming(state.effort_segments) is not None
        if (window_open and minutes_row is not None and anchor is not None
                and spent.get("cycle_minutes") != anchor):
            elapsed = round(review_booked_minutes(state) - anchor, 3)
            if elapsed >= minutes_row:
                return {"trigger": "cycle_minutes", "value": elapsed,
                        "threshold": minutes_row, "stage": None}
    streak_row = thr.review_stage_nonpass_streak()
    if streak_row is not None:
        for stage_key in sorted(state.review_stage_streaks or {}):
            value = state.review_stage_streaks[stage_key]
            if value >= streak_row and value > spent.get(f"stage_streak:{stage_key}", -1):
                return {"trigger": "stage_streak", "value": value,
                        "threshold": streak_row, "stage": stage_key}
    return None


def cross_axis_friction_release_active(state: SessionState | None, thr: Thresholds | None = None) -> bool:
    """True once the SUM of plan-review + plan-enumerate + code-review round counts
    reaches the shared threshold (config.md's `effort-replan-absolute`)
    — even when no single axis has individually reached it.

    Exists because the per-axis valves (`plan_review_round_release_active`,
    `code_review_round_release_active`) each hold an independent budget against their
    own scale: a session can spend 2 rounds on plan-review plus 2 on code-review — 4
    total, past the threshold — with neither individual valve firing. Real session
    baa1daea reached 5+ combined rounds with no valve firing at all. This predicate
    closes that gap by reading the counts together, via
    `round_release.compute_cross_axis_ceiling`.

    The plan-enumerate count is the premise bag's `enumerate_pass`, which no engine
    path advances for a new plan (the standalone enumerator is retired, so its own
    per-axis valve and release message are gone too); a legacy bag that already holds
    passes keeps contributing them. It is read from `state.plugins.get("premise")`
    rather than a duplicate SessionState field, so this module never writes to
    premise-owned state; `state.plugins` defaults to `{}`, so a missing "premise" key
    degrades to 0 rather than an error."""
    if state is None:
        return False
    bag = state.plugins.get("premise")
    values = (
        _PLAN_REVIEW_ROUND_COUNTER.value(state),
        _CODE_REVIEW_ROUND_COUNTER.value(state),
        _PLAN_ENUMERATE_ROUND_COUNTER.value(bag),
    )
    return compute_cross_axis_ceiling(values, thr)


def _round_release_wrap(
    blockers: list[str], state: SessionState, counter: RoundReleaseCounter, message_template: str,
) -> list[str]:
    """Shared outermost-substitution behavior for a round-release valve, reused by
    `plan_review_blockers` and `code_review_blockers`: once EITHER this axis's own
    counter or the combined cross-axis ceiling has fired, every blocker the caller
    would otherwise return collapses into the ONE routing message `message_template`
    names — never a partial substitution, and never both a solo and a cross-axis
    message at once.

    When the axis fires alone, this reproduces exactly what the pre-cross-axis code
    did (`message_template.format(rounds=counter.value(state))`) — the byte-identical
    backward-compat path. When only the COMBINED ceiling fired (this axis's own count
    is still under threshold), the message gets one extra sentence naming that so a
    reader is not told "round budget exhausted" for a round count that, read alone,
    is not exhausted."""
    if not blockers:
        return blockers
    solo = counter.release_active(state)
    cross = cross_axis_friction_release_active(state)
    if not (solo or cross):
        return blockers
    message = message_template.format(rounds=counter.value(state))
    if not solo:
        message += (
            " (released by the COMBINED cross-axis friction ceiling, not this axis alone "
            "— see cross_axis_friction_release_active)"
        )
    return [message]


def _honours_pair_records(state: SessionState, target_plan: "str | None", doc) -> bool:
    """Whether the pair records for `target_plan` count at the gate. On a SPAWN plan
    that is whole-plan by shape, the latest whole-plan record (a pass clears, a revise
    blocks) supersedes the pair and unit records older than it, but a pair or unit
    record newer than it still counts; with no whole-plan record, or on another route
    or shape, every pair record counts. The ceiling clause of `pairwise_review_route`
    steers the directive only and is not read here."""
    if not has_pair_records_for(state, target_plan):
        return False
    whole = state.plan_review
    if state.route != Route.SPAWN.value or whole is None or not whole_plan_by_shape(doc):
        return True
    return any(
        record.plan_path == target_plan and record.record_seq > whole.record_seq
        for record in state.plan_pair_reviews.values()
    )


def condition_change_blockers(state: SessionState) -> list[str]:
    """A `changed` decision (`condition-decide`) rewrote the text of a binding condition this
    session raised an objection to; a plan review recorded at or before it judged the plan against
    the earlier text, and the digests of the plan do not move with a decision. [] when no decision
    changed a text, no review is recorded (the review gate's own message says so), or a review of
    any kind was recorded after the last such decision."""
    if not state.condition_changes:
        return []
    reviews = [state.plan_review, *state.plan_stage_reviews.values(), *state.plan_pair_reviews.values()]
    recorded = [r.record_seq for r in reviews if r is not None]
    through = max(state.condition_changes.values())
    if not recorded or max(recorded) > through:
        return []
    return [f"the text of a binding condition was changed after the last plan review was recorded "
            f"(objection {', '.join(sorted(state.condition_changes))}): review the plan again "
            f"(`plan-review`) so that a review judges it against the new text"]


def plan_review_blockers(state: SessionState, target_plan: str | None) -> list[str]:
    """Precondition guardian for `approve` and every `replan`: a thinker review with
    a passing (or user-overridden) verdict, BOUND to the exact plan version being
    approved/applied, must have been recorded. This is an INTERNAL command
    precondition mirroring difficulty_blockers — deliberately absent from GUARDIANS
    so verify-agentctl requires no new hook to cover it. [] == may pass.

    Inactive (chat / small-change / AGENTCTL_PLAN_REVIEW=0) => [] always: the gate
    is byte-identical to absent for non-substantive sessions.

    With no stage-scoped review recorded (state.plan_stage_reviews empty), this
    reduces to the whole-plan-only check `_plan_review_blockers_whole` ran alone —
    same branches, same messages, as before stage-scoped reviews existed at all;
    `doc` (schema 28, for accepted-risk discharge) is still loaded and threaded
    through on this path, but no branch below it depends on the load having
    succeeded. Once a stage-scoped review exists, or a pair review is recorded for
    the evaluated plan path, coverage is delegated to
    `_plan_review_blockers_coverage`, which checks the whole-plan record's own
    attestation/verdict directly (`_plan_review_verdict_blockers`) rather than via
    `_plan_review_blockers_whole` — the byte-hash staleness check in that helper
    would trip on any unrelated edit and defeat per-stage coverage. Staleness there
    is decided by `changed_parts` against the recorded meta/stage keys; once pair
    records exist for the plan it is no longer decided by that alone — the walk-stale
    set (`walk_stale_pairs`, per-pair bindings recorded in `reviewed_pair_bindings`)
    can discharge a moved stage's obligation, and adds a blocker per uncovered pair.

    Round release wraps the OUTERMOST result: whatever combination of "no review",
    "stale", or "verdict blocked" branches produced a non-empty list, past the round
    threshold (this axis's own, or the combined cross-axis ceiling — see
    `_round_release_wrap`) every one of them collapses to the single routing
    message — the review requirement is released as one event, not per sub-reason."""
    if not plan_review_active(state):
        return []
    if changed := condition_change_blockers(state):
        return changed
    doc = None
    if target_plan:
        try:
            doc = load_plan(target_plan)
        except (OSError, PlanError):
            doc = None
    coverage_route = doc is not None and (
        bool(state.plan_stage_reviews)
        or _honours_pair_records(state, target_plan, doc)
        or (state.plan_review is not None and (state.plan_review.carried_tier or 0) >= 2)
    )
    if not coverage_route:
        blockers = _plan_review_blockers_whole(state.plan_review, target_plan, state=state, doc=doc)
    else:
        blockers = _plan_review_blockers_coverage(state, target_plan, doc)
    template = (
        _PLAN_REVIEW_ROUND_RELEASE_MESSAGE_POST_PASS
        if state.plan_review_passes
        else _PLAN_REVIEW_ROUND_RELEASE_MESSAGE
    )
    return _round_release_wrap(blockers, state, _PLAN_REVIEW_ROUND_COUNTER, template)


def plan_review_delta(state: SessionState, doc) -> "tuple[bool, set[int]]":
    """What a reviewer still needs to look at in `doc`, independent of any
    verdict/attestation check: (whole_plan_needed, stage indices still needing
    their own pass). No whole-plan review yet recorded reads the same as one
    whose meta/order moved — both mean "review the whole thing". Backs the
    read-only `plan-review-delta` command in place of a raw digest dump.

    The gate `_plan_review_blockers_coverage` enforces the same scope -- both read
    `review_scope` -- but is not this function: it additionally binds each review to
    `target_plan` (a path check this function has no parameter for), fails fast
    on the first uncovered part instead of enumerating all of them, and folds
    in the verdict/attestation check this function deliberately excludes.

    The stage scope is the stages whose own key moved plus the direct consumers of
    every moved stage whose INTERFACE moved: a consumer relied on the declared
    product, so a changed product is a changed reliance even though the consumer's
    own key did not move. See `plan_review_delta_detail` for which supplier put a
    consumer in scope."""
    whole_plan, needing, _ = plan_review_delta_detail(state, doc)
    return whole_plan, needing


def plan_review_delta_detail(state: SessionState, doc) -> "tuple[bool, set[int], dict[int, list[int]]]":
    """`plan_review_delta` plus `{consumer: [moved suppliers whose interface moved]}`
    for the stages in the scope only because of that reliance (any pass of their own
    is current but predates the supplier's interface), so a reviewer sees why each is
    there.

    A baseline that records no interface digest for a moved stage cannot show its
    interface unchanged, so its consumers are in scope (`plan.moved_interfaces`). A
    consumer's own `stage:<n>` record -- a moved consumer's included -- stands for it
    only if it also recorded each such supplier's interface as it is now."""
    scope = review_scope(doc, state.plan_review)
    if scope.meta_moved:
        return True, set(), {}
    needing: set[int] = set()
    for index in scope.moved:
        spr = state.plan_stage_reviews.get(_plan_review_scope_for_stage(index))
        if spr is None:
            needing.add(index)
            continue
        stage_meta_moved, stage_moved = changed_parts(doc, _plan_review_baseline(spr))
        if stage_meta_moved or index in stage_moved:
            needing.add(index)
    consumer_of: dict[int, list[int]] = {}
    for consumer, suppliers in scope.reliant.items():
        if consumer in needing:
            continue
        spr = state.plan_stage_reviews.get(_plan_review_scope_for_stage(consumer))
        if spr is not None:
            stage_meta_moved, stage_moved = changed_parts(doc, _plan_review_baseline(spr))
            if (not stage_meta_moved and consumer not in stage_moved
                    and not _interface_unseen(doc, spr, suppliers)):
                continue
        needing.add(consumer)
        consumer_of[consumer] = suppliers
    return False, needing, consumer_of


def review_delta(state: SessionState, doc, target_plan: "str | None" = None) -> dict:
    """What a reviewer still needs to look at, projected into the fields a
    caller renders straight into text: `scopes` (the `--scope <token>` string
    per stage still needing its own pass), `render_command` (the
    `plan-render` invocation covering exactly those parts), and
    `record_scope_args` (one `--scope <token>` argument string per entry in
    `scopes`, so a caller can emit one `plan-review ... --scope stage:<n>`
    instruction per stage rather than a single instruction that implies
    whole-plan coverage).

    `doc` may be None (an unloadable target plan) — returns the whole-plan
    fallback shape (`whole_plan=True`, no stages/scopes) rather than raising,
    so every caller gets this handling for free instead of hand-building its
    own fallback dict."""
    plan_path = target_plan or state.plan_path
    quoted_plan_path = shlex.quote(plan_path) if plan_path else plan_path
    if doc is None:
        return {
            "whole_plan": True,
            "stages": [],
            "scopes": [],
            "render_command": f"agentctl plan-render --plan {quoted_plan_path}",
            "record_scope_args": [],
        }
    whole_plan, stages = plan_review_delta(state, doc)
    stage_list = sorted(stages)
    scopes = [] if whole_plan else [_plan_review_scope_for_stage(i) for i in stage_list]
    if whole_plan or not stage_list:
        render_command = f"agentctl plan-render --plan {quoted_plan_path}"
    else:
        render_command = (
            f"agentctl plan-render --plan {quoted_plan_path} "
            f"--stage {','.join(str(i) for i in stage_list)}"
        )
    return {
        "whole_plan": whole_plan,
        "stages": stage_list,
        "scopes": scopes,
        "render_command": render_command,
        "record_scope_args": [f"--scope {scope}" for scope in scopes],
    }


def pairs_hint_for(state: SessionState, doc, plan_path: "str | None") -> "list[str]":
    """The walk-stale set W of `doc` in `review_pairs` order, for the scoped
    `plan-review-topological.py --pairs` rerun; [] when no whole-plan baseline or
    pair record exists to scope against, or the pairs cannot be enumerated."""
    route = _pair_route(state, doc, plan_path)
    return route.walk_stale if route is not None else []


def plan_presentation_active(state: SessionState) -> bool:
    """Whether the plan-presentation gate applies to this session.

    Scoped exactly like plan_review_active: SUBSTANTIVE sessions always pay it;
    chat/small-change never do. AGENTCTL_PLAN_PRESENTATION overrides in both
    directions ("1" forces on, "0" forces off). Deliberately NOT routed through
    advisor.resolve_enabled — see plan_review_active's docstring for why a
    mandatory gate must not share an optional cost knob's kill switch. Env-only
    reads, no file/subprocess I/O, so this predicate itself stays pure (the
    guardian it gates is not fully pure — see plan_presentation_blockers)."""
    env = os.environ.get("AGENTCTL_PLAN_PRESENTATION")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def _order_review_binds(review, digest: str) -> bool:
    return review.understanding_sha256 == digest


def order_review_blockers(state: SessionState, path: str | None) -> list[str]:
    """Why the order understanding at `path` has no standing review ([] == it has one).

    The standing review is the LAST one recorded against the draft's current
    understanding digest: a pass clears the gate, an override clears it only when its
    reviewer is not one whose `revise` of the same understanding it overrides and it
    carries a note, and a revise blocks. A review recorded against an earlier
    understanding binds nothing — editing the activity, a requirement or a proposal
    moves the digest and leaves every earlier verdict behind."""
    if not path:
        return ["no order draft to review: order-submit a draft first"]
    try:
        doc, _ = load_order_draft(path)
    except (OSError, PlanError) as exc:
        return [f"order draft {path!r} cannot be read: {exc}"]
    digest = understanding_digest(doc)
    bound = [r for r in state.order_reviews if _order_review_binds(r, digest)]
    if not bound:
        return [
            f"no order review is bound to the current understanding ({digest[:12]}) of "
            f"{path!r}; run plan-review --scope order --target {path} --verdict pass|revise"
        ]
    last = bound[-1]
    judged_as = (last.criterion_type or "").strip()
    now = order_criterion_type(state, doc)
    if judged_as and judged_as != now:
        return [
            f"the order review judged the order as a {judged_as!r} criterion, but its criterion "
            f"type is now {now!r}: review the draft again"
        ]
    if last.verdict == _PLAN_REVIEW_PASS:
        return []
    if last.verdict == _PLAN_REVIEW_OVERRIDE:
        reviewer = (last.reviewer or "").strip()
        if not reviewer or not (last.note or "").strip():
            return ["the order review override needs a non-empty reviewer and note"]
        if any(r.verdict == _PLAN_REVIEW_REVISE and (r.reviewer or "").strip() == reviewer
               for r in bound):
            return [
                f"the order review override must come from a distinct reviewer: {reviewer!r} "
                "issued the 'revise' it would override"
            ]
        return []
    return [
        f"the last order review of the current understanding ({digest[:12]}) is "
        f"{last.verdict!r} by {last.reviewer!r}: revise the draft and review it again, or "
        "override with a distinct reviewer and a note"
    ]


ANSWER_HOOK_BASENAME = "hook-ask-answer-record.py"


def answer_hook_registered() -> bool:
    """Whether the answer-record hook is wired for this session: in the settings chain it loads
    on claude, as a parity-table row behind the gate bridge on opencode. Only a definite yes
    counts: an UNKNOWN probe cannot promise that agreement evidence will exist."""
    try:
        return runtime_host.hook_wired(ANSWER_HOOK_BASENAME, "PostToolUse", "AskUserQuestion")
    except Exception:
        return False


def order_agreement_active(state: SessionState, doc=None) -> bool:
    """Whether the order-agreement gate applies: an armed substantive session working at the
    top of its plan stack. A declared `parent_norm` without a `parent_link` does not deactivate
    it; only arming (set once, by classify) and a pushed sub-plan frame do."""
    return (
        state.order_agreement_armed
        and state.weight_class == WeightClass.SUBSTANTIVE.value
        and not state.plan_stack
    )


def _agreement_divergence(agreed: "dict[str, str]", current: "dict[str, str]") -> list[str]:
    """Every part of the understanding that differs between the agreed and the current one,
    including parts that exist on one side only (an id whose text changed differs the same way)."""
    return sorted(name for name in set(agreed) | set(current) if agreed.get(name) != current.get(name))


def order_agreement_blockers(state: SessionState, doc) -> list[str]:
    """Why the plan may not move on under the agreement gate ([] == it may): the user has
    agreed no order understanding, the plan's understanding differs from the agreed one in a
    named part, or a reviewer's challenge to the agreed order is still open. Inert unless the
    gate is active for this session."""
    if not order_agreement_active(state, doc):
        return []
    agreement = state.order_agreement
    if agreement is None:
        return [
            "no agreed order understanding — the user has not agreed this session's order: "
            "order-submit the draft, plan-review --scope order, present-plan --kind order, "
            "then put the agreement ask to the user and run order-agree"
        ]
    blockers = []
    if doc is not None:
        differing = _agreement_divergence(agreement.parts, understanding_parts(doc))
        if differing:
            blockers.append(
                f"understanding diverges from the agreed one ({agreement.understanding_sha256[:12]}): "
                f"{', '.join(differing)} differ — restore them, or order-submit the new "
                "understanding, have it reviewed and presented, and run order-agree again"
            )
    for challenge in state.order_challenges:
        if challenge.status == CHALLENGE_OPEN:
            blockers.append(
                f"open challenge {challenge.id} to the agreed order, raised by "
                f"{challenge.reviewer or 'a reviewer'}: {challenge.text[:200]} — the user "
                "dismisses it (order-challenge-dismiss) or agrees a changed understanding"
            )
    return blockers


def _plan_presentation_for(state: SessionState, kind: str):
    """The most-recently-recorded PlanPresentation for `kind`, or None.

    cmd_present_plan supersedes rather than appends, so at most one match
    exists per kind — but the supersede KEY differs by kind (see
    cli._record_plan_presentation's docstring): essence/full supersede on
    (plan_path, kind), which is equivalent to kind-alone in practice because
    both always present state.plan_path (one plan per session); replan_diff
    supersedes on kind alone explicitly, because its target varies across
    replan attempts against different candidate plan files. Either way this
    scan only ever needs the last match; last-wins mirrors _stage_review_for
    regardless."""
    match = [p for p in state.plan_presentations if p.kind == kind]
    return match[-1] if match else None


QUESTION_KIND_BINDING_CONDITIONS = "binding_conditions"
BINDING_CONDITIONS_QUESTION = (
    "Does the user bind this order with any conditions of their own? "
    "Answer 'has conditions' or 'none'."
)
QUESTION_DISPOSITION_ESCALATED = "escalated"
BINDING_CONDITIONS_YES = "has conditions"
BINDING_CONDITIONS_NONE = "none"
QUESTION_KIND_TEXTS = {QUESTION_KIND_BINDING_CONDITIONS: BINDING_CONDITIONS_QUESTION}


def order_criterion_type(state: SessionState, doc) -> str:
    """The criterion type of the order in `doc`: the customer side's own for a new-form order,
    the session's field for an old-form one."""
    order = doc.meta.order if doc is not None else None
    if is_two_sided(order):
        return order.customer_side.criterion_type
    return state.overall_criterion_type


def _binding_conditions_problems(state: SessionState, order) -> list[str]:
    """The binding-conditions question of a new-form order: recorded under its kind with the
    engine's fixed text (compared by exact equality, so a re-worded question is not the one),
    disposed with an answer that is `has conditions` exactly when the draft carries at least one
    binding_condition record — whatever that record's decision part says — and `none` otherwise."""
    bag = state.plugins.get("premise") or {}
    asked = [q for q in bag.get("questions", [])
             if q.get("kind", "") == QUESTION_KIND_BINDING_CONDITIONS]
    if not asked:
        return ["the binding-conditions question is not recorded: question-raise --kind "
                "binding_conditions, put it to the user and dispose it with their answer"]
    question = asked[-1]
    if question.get("question", "") != BINDING_CONDITIONS_QUESTION:
        return ["the recorded binding-conditions question is not the engine's text"]
    if (question.get("disposition", "open") != QUESTION_DISPOSITION_ESCALATED
            or not (question.get("answer") or "").strip()):
        return ["the binding-conditions question is not answered by the user: put it to them, "
                "record question-research first (question-dispose to 'escalated' requires it), then "
                f"question-dispose it as {QUESTION_DISPOSITION_ESCALATED!r} with their answer "
                "(only the user's answer closes it)"]
    expected = BINDING_CONDITIONS_YES if order.binding_conditions else BINDING_CONDITIONS_NONE
    if question["answer"].strip() != expected:
        return [f"the binding-conditions answer {question['answer'].strip()!r} disagrees with the "
                f"draft, which carries {len(order.binding_conditions)} binding_condition record(s): "
                f"the answer is {expected!r}"]
    return []


def agreed_before_migration(state: SessionState, digest: str) -> bool:
    """Whether `digest` is the very understanding the user agreed before this session's migration
    instant: such an order predates the planning estimate and budget and is never asked for one
    again just to be put to the user."""
    agreed = state.order_agreement
    migrated = state.effort_migrated
    return (agreed is not None and bool(migrated) and agreed.at < migrated["instant"]
            and agreed.understanding_sha256 == digest)


def _section_bounds(lines: list[str], start: int, starts: list[int]) -> tuple[int, int]:
    """The line range after the marker at `start`, up to the next marker line in `starts` (or the end)."""
    later = [i for i in starts if i > start]
    return start + 1, min(later) if later else len(lines)


def _sides_placement_problems(order, lines: list[str], at: dict[str, int]) -> list[str]:
    """Where each side's content sits: the customer section is not empty and names every
    acceptance check and binding condition of the customer side (the user agrees them there);
    the executor section carries every `[R1]` / `[P1]` / `[K1]` anchor of the order, and no
    anchor sits anywhere else — before the customer marker, in the customer or in the cost section."""
    starts = sorted(i for i in at.values() if i >= 0)
    first, end = _section_bounds(lines, at["customer"], starts)
    customer = lines[first:end]
    executor_first, executor_end = _section_bounds(lines, at["executor"], starts)
    executor = lines[executor_first:executor_end]
    problems = []
    if not any(customer):
        problems.append("the customer section is empty")
    for what, ids in (("acceptance check(s)", [c.id for c in order.customer_side.checks]),
                      ("binding condition(s)", [b.id for b in order.binding_conditions])):
        unnamed = [i for i in ids if not any(names_check(line, i) for line in customer)]
        if unnamed:
            problems.append(f"the customer section does not name its {what}: " + ", ".join(unnamed))
    misplaced = order_anchor_ids("\n".join(lines[:executor_first] + lines[executor_end:]))
    if misplaced:
        problems.append("the executor side's anchors sit outside the executor section: "
                        + ", ".join(sorted(misplaced)))
    absent = expected_order_anchor_ids(order) - order_anchor_ids("\n".join(executor))
    if absent:
        problems.append("the executor section does not carry the anchor(s): " + ", ".join(sorted(absent)))
    return problems


def _planning_budget_problems(state: SessionState, doc, lines: list[str], cost_at: int) -> list[str]:
    """The planning cost beside a new-form order: the figure shown is the draft's own budget
    record, `*(none)*` where it has none (whether a record is required is `order-submit`'s and
    `present-plan`'s own rule, which an order renewed after the plan's first approval is exempt
    from). The budget lies outside the understanding digest, so a draft of the very understanding
    already agreed may neither carry another figure than the agreed one nor drop its record."""
    digest = understanding_digest(doc)
    budget = doc.meta.order.planning_budget
    problems = []
    agreement = state.order_agreement
    bound = agreement.planning_budget if agreement is not None else None
    if bound is not None and agreement.understanding_sha256 == digest:
        shown_budget = (budget.active_minutes, budget.usd) if budget is not None else None
        if shown_budget != (bound.get("active_minutes"), bound.get("usd")):
            problems.append("the draft's planning budget is missing or differs from the one agreed for "
                            "this very understanding: restore it, or change the understanding and "
                            "agree it anew")
    if cost_at < 0:
        return problems + ["the rendering carries no planning-cost section beside the order"]
    shown = (budget.active_minutes, budget.usd) if budget is not None else (0, 0)
    figure = planning_cost_line(PLANNING_COST_LABEL, *shown)
    if figure in lines[:cost_at]:
        problems.append("the planning cost figure is inside the order's text")
    if figure not in lines[cost_at:]:
        problems.append(f"the planning cost figure does not equal the budget record: expected {figure!r}")
    return problems


def understanding_estimate_line(state: SessionState) -> str | None:
    """The understanding estimate of the session as the cost section prints it, from the session's
    latest understanding segment (open, or closed by the agreement: its figure, source and author
    outlive both and survive a renewal); None for a session that opened no such segment — a session
    begun before the segment existed, a chat or small-change one — which has no estimate to show."""
    armings = [a for a in state.effort_segments.get("armings") or ()
               if a["segment"] == effort_segments.UNDERSTANDING and a.get("budget")]
    if not armings:
        return None
    last = armings[-1]
    budget = last["budget"]
    return understanding_cost_line(budget.get(effort_segments.SCALE_MINUTES), budget.get(effort_segments.SCALE_USD),
                                   last["budget_source"], effort_segments.arming_author(last))


def _understanding_estimate_problems(state: SessionState, lines: list[str], cost_at: int) -> list[str]:
    """The understanding estimate sits in the cost section beside the planning budget, with its
    source and author, exactly as the session's understanding segment records it. It is shown and
    not agreed apart, so no budget record and no question stand behind it. A missing cost section
    is the planning check's finding and is not said twice."""
    figure = understanding_estimate_line(state)
    if figure is None or cost_at < 0:
        return []
    if figure in lines[:cost_at]:
        return ["the understanding estimate is inside the order's text: move the line "
                f"{figure!r} below the {ORDER_COST_MARKER!r} marker, beside the planning budget"]
    if figure not in lines[cost_at:]:
        return ["the cost section does not show the understanding estimate with its source and "
                f"author: add the line {figure!r} beside the planning budget"]
    return []


def order_rendering_problems(state: SessionState, doc, text: str) -> list[str]:
    """Why the registered rendering `text` of a new-form order may not be put to the user ([] ==
    it may): each marker a whole line occurring once, the customer side first and the cost after
    both sides; each side's content under its own marker; the planning cost with the figure of the
    budget record and the understanding estimate with its source and author; and the
    binding-conditions question recorded and answered consistently with the draft's records.
    Structure only — what the sides say is the reviewer's. An old-form order has none of this."""
    order = doc.meta.order if doc is not None else None
    if not is_two_sided(order):
        return []
    lines = [line.strip() for line in text.splitlines()]
    markers = {"customer": ORDER_CUSTOMER_MARKER, "executor": ORDER_EXECUTOR_MARKER,
               "cost": ORDER_COST_MARKER}
    at = {name: lines.index(marker) if marker in lines else -1 for name, marker in markers.items()}
    problems = [f"the {name} marker occurs {lines.count(marker)} times: it must occur once"
                for name, marker in markers.items() if lines.count(marker) > 1]
    if at["customer"] < 0:
        problems.append("the rendering carries no customer-side reconstruction marker")
    if at["executor"] < 0:
        problems.append("the rendering carries no executor-side marker (the agent's professional "
                        "understanding, shown and not agreed)")
    if at["customer"] >= 0 and at["executor"] >= 0:
        if at["customer"] > at["executor"]:
            problems.append("the customer side must come before the executor side")
        elif not problems:
            problems += _sides_placement_problems(order, lines, at)
    if 0 <= at["cost"] < max(at["customer"], at["executor"]):
        problems.append("the planning cost must come after both sides, outside the order's text")
    problems += _planning_budget_problems(state, doc, lines, at["cost"])
    problems += _understanding_estimate_problems(state, lines, at["cost"])
    problems += _reagreement_problems(state, doc, lines, at)
    problems += _binding_conditions_problems(state, order)
    return problems


def _reagreement_problems(state: SessionState, doc, lines: list[str], at: dict[str, int]) -> list[str]:
    """The four grounds `order-submit` recorded with a second draft stand in the rendering the user
    answers, each line as the engine renders it, with the draft's goal and done criterion: what the
    user agrees to is what was presented, so `order-agree` reads the grounds from the record and
    not from flags given after the answer, and a replan is released only against a goal and a done
    criterion the user was shown. A draft submitted with no grounds (a first agreement) has none to
    show. A line inside the executor section (from its marker to the cost marker, or the end)
    does not count: what is shown there is the agent's, not what the user answers."""
    record = state.order_draft_reagreement
    if not record:
        return []
    from .render import reagreement_lines
    start = at["executor"]
    end = at["cost"] if at["cost"] > start else len(lines)
    shown = lines if start < 0 else lines[:start] + lines[end:]
    missing = [line for line in reagreement_lines(record, doc) if line and line not in shown]
    if not missing:
        return []
    return ["the rendering does not carry the re-agreement grounds the draft was submitted with: add "
            "these lines (data.order_reagreement_block of order-submit) to the rendering, outside the "
            "executor section: " + " | ".join(missing)]


def order_presentation_stale_reason(state: SessionState, receipt) -> str | None:
    """Why an order receipt no longer stands for the submitted understanding (None ==
    it does): it must name the submitted draft, its bytes, and carry the understanding
    digest that order-submit recorded and the draft still has; for a new-form order the
    structure of the registered rendering must still hold against the draft and the session."""
    stale = _receipt_binding_blocker(receipt, state.order_draft_path, "order presentation", state)
    if stale is not None:
        return stale
    try:
        doc, _ = load_order_draft(state.order_draft_path)
    except (OSError, PlanError) as exc:
        return f"order presentation is stale — the draft cannot be read: {exc}"
    digest = understanding_digest(doc)
    if receipt.understanding_sha256 != digest or state.order_draft_sha256 != digest:
        return (
            "order presentation is stale — the receipt, the submitted draft and the "
            "draft's current understanding are not the same digest; re-run order-submit "
            "and present-plan --kind order"
        )
    problems = order_rendering_problems(state, doc, receipt.rendering_text or "")
    if problems:
        return ("order presentation is stale — its rendering no longer satisfies the order "
                "presentation checks: " + "; ".join(problems))
    return None


DELIVERY_HOOK_BASENAME = "hook-plan-delivery-gate.py"

_NO_STAMP_GENERIC = (
    "no delivery proof recorded — the plan was presented but nothing "
    "confirms it reached the user; either let the delivery hook verify "
    "the turn's transcript, or run confirm-delivery --by <you> "
    "--note <why> --escape-reason <" +
    "|".join(delivery.DELIVERY_ESCAPE_REASONS) + "> as the escape"
)


def _no_stamp_blocker(probe) -> str:
    """The no-delivery-proof refusal, diagnosed when the diagnosis is certain.

    The generic text above offers a first remedy — "let the delivery hook verify
    the turn's transcript" — that is unreachable in precisely the situation that
    most often triggers this branch: the hook is not registered in the root this
    session loads from, so it never ran and never could. A gate demanding proof
    whose only producer is absent, while suggesting you wait for that producer,
    is why this whole task exists.

    So on this branch only, ask whether the hook is wired. WIRED or UNKNOWN keep
    today's wording byte-for-byte — then the generic refusal is the honest one,
    and an UNKNOWN dressed up as a diagnosis would be a confident claim from
    evidence that does not support it. Any exception degrades to the same
    wording: a gate that raised because a settings file is odd would be a worse
    failure than the message it was improving.

    The VERDICT never changes here. This function decides what the gate SAYS.
    """
    try:
        wiring = probe(DELIVERY_HOOK_BASENAME)
    except Exception:
        return _NO_STAMP_GENERIC
    if getattr(wiring, "status", None) != hook_wiring.ABSENT:
        return _NO_STAMP_GENERIC
    # The scope comes from the probe, not from this sentence: how far an ABSENT
    # reaches depends on whether the project member was read, which only the
    # probe knows.
    return (
        "no delivery proof recorded — " + DELIVERY_HOOK_BASENAME + " is not "
        f"registered in {wiring.absence_scope()}, so no "
        "automated proof can come from that evidence domain; either run this "
        "task under claude-task / claude-agent, where the hook IS wired, or run "
        "confirm-delivery --by <you> --note <why> --escape-reason " +
        delivery.ESCAPE_HOOK_NOT_INSTALLED + " as the escape"
    )


def _receipt_binding_blocker(receipt, target_plan: str | None, label: str,
                             state: SessionState | None = None) -> str | None:
    """Shared receipt-side staleness check for the plan-presentation family:
    the receipt must name the exact plan path AND content currently in play.
    Fails OPEN on missing observables (mirrors plan_review_blockers's `if
    pr.plan_sha256:` legacy-degradation guard). `label` names the presentation
    kind in the message only (e.g. "plan presentation", "replan-diff
    presentation"). The delivery hook also calls this binding check directly.
    None == the receipt is still current."""
    if not target_plan or receipt.plan_path != target_plan:
        return (
            f"{label} is stale — it presented "
            f"{receipt.plan_path!r} but the target plan is {target_plan!r}; "
            "re-run present-plan on the current plan"
        )
    if receipt.plan_sha256:
        current = _file_sha256(target_plan)
        if current is not None and not plan_digest_equivalent(state, current, receipt.plan_sha256):
            return (
                f"{label} is stale — the plan content at "
                f"{target_plan!r} changed since it was presented; re-run present-plan"
            )
    return None


def delivery_stamp_blocker(state: SessionState, receipt, probe) -> list[str]:
    """Shared delivery-proof check for the plan-presentation family: the
    receipt must additionally be PROVEN DELIVERED (a delivery stamp exists,
    bound to the exact receipt). Fails CLOSED — see plan_presentation_blockers'
    docstring for the full fail-open/fail-closed rationale. [] == delivered."""
    state_file = config_root.resolve_agentctl_state_file(state.session_id)
    stamp = delivery.read_stamp(state_file, kind=receipt.kind) if state_file is not None else None
    if stamp is None:
        return [_no_stamp_blocker(probe if probe is not None else hook_wiring.probe)]
    changed = delivery.changed_fields(stamp, receipt)
    if changed:
        return [
            "delivery proof is stale — it verified a different plan/rendering "
            f"than the current presentation receipt (changed: {', '.join(changed)}); "
            "re-present and re-verify "
            "(or confirm-delivery --by <you> --note <why> --escape-reason "
            "<" + "|".join(delivery.DELIVERY_ESCAPE_REASONS) + ">)"
        ]
    if stamp.source == delivery.SOURCE_HOOK:
        return []
    if stamp.source == delivery.SOURCE_OVERRIDE:
        missing = []
        if not (stamp.by or "").strip():
            missing.append("by")
        if not (stamp.note or "").strip():
            missing.append("note")
        if missing:
            return [
                "delivery override requires a non-empty " + " and ".join(missing) +
                " (the user's explicit escape reason) — re-run confirm-delivery"
            ]
        return []
    if stamp.source == delivery.SOURCE_CHANNEL:
        if delivery.has_answered_channel_delivery(
                state.history, kind=receipt.kind, sha256=stamp.rendering_sha256,
                plan_sha256=stamp.plan_sha256):
            return []
        return [
            "delivery stamp claims the channel source but the engine recorded no answered "
            "channel delivery of these bytes — present-plan again so the engine delivers "
            "them, or confirm-delivery --by <you> --note <why> --escape-reason <reason>"
        ]
    return [f"delivery stamp source is {stamp.source!r} — expected 'hook', 'override' or 'channel'"]


def plan_presentation_blockers(
    state: SessionState,
    target_plan: str | None,
    *,
    probe=None,
    store=None,
) -> list[str]:
    """Precondition guardian for `approve`: the plan must have been PRESENTED to
    the user (a receipt exists, bound to the exact plan version) AND that
    presentation must be PROVEN DELIVERED (a delivery stamp exists, bound to the
    exact receipt). This is an INTERNAL command precondition mirroring
    plan_review_blockers/acceptance_review_blockers — the third instance of that
    charter — deliberately absent from GUARDIANS (its (state, target_plan)
    signature does not fit the one-argument `guardian(state)` GUARDIANS
    dispatches), so verify-agentctl's guardian-hook-coverage rule does not apply
    to it. [] == may pass.

    Not fully pure like the rest of this module: the DELIVERY half reads the
    session's own delivery-stamp sidecar via delivery.read_stamp (file I/O
    only — no subprocess/socket/network, so ast_purity's admitted-reach set
    still holds).

    Inactive (chat / small-change / AGENTCTL_PLAN_PRESENTATION=0) => [] always.
    RECEIPT-side checks fail OPEN on missing observables, mirroring
    plan_review_blockers:
      - no essence-kind receipt at all -> blocker naming `present-plan --kind
        essence` (a `full` receipt never substitutes — an essence rendering is
        always required; `full` is the additional, stage-enumerated form for
        stages that need it, not a replacement);
      - receipt.plan_path != target_plan -> stale (wrong plan version);
      - receipt.plan_sha256 != current sha256 of target_plan -> stale content;
        fail-open on OSError / empty stored hash (mirrors plan_review_blockers's
        `if pr.plan_sha256:` legacy-degradation guard).

    DELIVERY fails CLOSED — the one deliberate departure from the surrounding
    fail-open discipline, matching the module docstring's "fail-open judge,
    fail-closed gate" asymmetry: absence of proof that a POSITIVE EVENT
    (delivery) occurred is not the same kind of ambiguity as a missing-but-
    possibly-true fact (a transient read error on an existing review), so it
    degrades to "not yet delivered", never "delivered by default". Admissible
    ONLY because cmd_confirm_delivery is a reachable, audit-logged, per-plan-
    version escape (see its own docstring) — without that escape a disabled/
    uninstalled delivery hook would brick every substantive session at
    PLAN_READY forever, the exact bypass-trainer shape the fail-closed design
    must avoid. A missing, stale, superseded, or UNREADABLE stamp all block
    identically (delivery.read_stamp already collapses every unreadable/corrupt
    case to None) — this gate never distinguishes "corrupt sidecar" from
    "never verified", because both mean the same thing here: no usable proof.

    `probe` is a seam, defaulting to hook_wiring.probe: on the no-stamp branch
    the refusal is diagnosed against the ACTIVE harness root (see
    _no_stamp_blocker). It is injectable so a test can pin which answer it gets
    — without that, the two pre-existing assertions on this branch would consult
    whatever root the test machine happens to run under and mean different
    things on different machines. It is consulted ONLY on the branch already
    about to block, so the added filesystem read is off every passing path."""
    if not plan_presentation_active(state):
        return []
    unplanned = unplanned_stage_blockers(state, target_plan, store=store)
    if unplanned:
        return unplanned
    receipt = _plan_presentation_for(state, _PLAN_PRESENTATION_KIND_ESSENCE)
    if receipt is None:
        return [
            "no plan presentation recorded — run: present-plan --kind essence "
            "(the plan must be shown to the user before it can be approved)"
        ]
    stale = _receipt_binding_blocker(receipt, target_plan, "plan presentation", state)
    if stale is not None:
        return [stale]
    return delivery_stamp_blocker(state, receipt, probe)


def subplan_presentation_blockers(state: SessionState, stage: int, live_digest: str,
                                  *, probe=None) -> list[str]:
    """The sub-plan counterpart of `plan_presentation_blockers`: the sub-plan of `stage` must have
    been presented (a receipt for it exists), the receipt must be bound to the sub-plan as it
    stands (`live_digest`), and the presentation must be proven delivered, which fails closed the
    same way. [] == may be approved."""
    path = subplan_receipt_path(stage)
    receipt = next((r for r in reversed(state.plan_presentations)
                    if r.kind == _PLAN_PRESENTATION_KIND_SUBPLAN and r.plan_path == path), None)
    if receipt is None:
        return [f"stage {stage}'s sub-plan was not presented to the user: run "
                f"present-plan --kind subplan --stage {stage}"]
    if receipt.understanding_sha256 != live_digest:
        return [f"stage {stage}'s sub-plan changed since it was presented: present it again "
                f"(present-plan --kind subplan --stage {stage})"]
    delivered = delivery_stamp_blocker(state, receipt, probe)
    if delivered:
        return [f"the presentation of stage {stage}'s sub-plan has no delivery stamp: "
                f"{delivered[0]}"]
    return []


METHOD_REVIEW_WAY = sub_plan.METHOD_REVIEW_WAY


def unplanned_stage_blockers(state: SessionState, target_plan: str | None, *, store=None) -> list[str]:
    """A plan is not shown for approval while a stage above the line (`plan.stage_above_threshold`)
    has neither a sub-plan record nor the decided-later mark: the user would approve a stage
    whose resources and permissions nobody stated. A stage below the line is asked for neither,
    an old-form stage is never above it, and a stage already finished is not shown again."""
    if not target_plan:
        return []
    try:
        doc = load_plan(target_plan)
    except (OSError, PlanError):
        return []
    thr = Thresholds()
    children = sub_plan.linked_children(state, store)
    out: list[str] = []
    for stage in doc.stages:
        live = next((s for s in state.stages if s.index == stage.index), None)
        if live is not None and live.outcome.status != StageStatus.PENDING.value:
            continue
        if not stage_above_threshold(stage, thr) or sub_plan.is_decided_later(stage):
            continue
        try:
            record = sub_plan.read(state, stage.index, store, children)
        except sub_plan.SubPlanError:
            continue
        if record is None:
            out.append(
                f"stage {stage.index} is above the size line and has neither a sub-plan nor the "
                f"decided-later mark: record its sub-plan (push-subplan, or the child's contour) "
                f"or mark it `lazy = true` before the plan is presented")
            continue
        estimate = record.estimate
        if estimate is None or not estimate.basis.strip() or not estimate.confirmer:
            out.append(
                f"stage {stage.index} is above the size line and its sub-plan has no estimate "
                f"confirmed by its executor with a basis: the executor states the figure and its "
                f"basis in the record before the plan is presented")
        if not sub_plan.method_review_recorded(record):
            out.append(
                f"stage {stage.index} is above the size line and its sub-plan has no method review "
                f"for the sub-plan as it stands before the plan is presented; {METHOD_REVIEW_WAY}")
    return out


def planning_dispatch_refusal(stage, entry: dict, record) -> str | None:
    """The one test both dispatch blockers apply to `dispatch --subplan-only`: only a spawned
    decided-later stage whose sub-plan the user has not approved for its live digest is let
    through to be planned. None when it is; else the reason it is refused. An in-thread stage
    has no child to plan it, and an old-form stage has no sub-plan record: neither is planned."""
    if stage.place is None:
        return (f"dispatch --subplan-only plans a decided-later stage of a plan with sub-plans; "
                f"stage {stage.index} is an old-form stage with no sub-plan record")
    if not sub_plan.is_decided_later(stage):
        return (f"dispatch --subplan-only plans a decided-later stage; stage {stage.index} is "
                f"not marked decided-later (`lazy = true`)")
    if not stage.is_spawn():
        return (f"dispatch --subplan-only starts a planning child; stage {stage.index} is "
                f"in-thread, so its sub-plan is built in this session (push-subplan), not "
                f"through a dispatch")
    if sub_plan.subplan_approval_problem(entry, record) is None:
        return (f"dispatch --subplan-only plans a sub-plan the user has not approved; stage "
                f"{stage.index}'s sub-plan is approved as it stands: dispatch the stage itself")
    return None


def _planning_dispatch_blockers(state: SessionState, stage, record, subplan_only: bool) -> list[str] | None:
    """What both start guards answer for `dispatch --subplan-only`: None when the start is not a
    planning dispatch (the guard then applies its own rule), else the reasons it is refused."""
    if not subplan_only:
        return None
    reason = planning_dispatch_refusal(stage, sub_plan.approval_entry(state, stage.index), record)
    return [reason] if reason else []


def decided_later_dispatch_blockers(state: SessionState, stage, record, *,
                                    subplan_only: bool = False) -> list[str]:
    """A decided-later stage starts (spawned or in-thread) only on the user's approval of its
    presented sub-plan for the sub-plan as it stands. Old-form stages are not decided later."""
    entry = sub_plan.approval_entry(state, stage.index)
    planning = _planning_dispatch_blockers(state, stage, record, subplan_only)
    if planning is not None:
        return planning
    if stage.place is None or not sub_plan.is_decided_later(stage):
        return []
    problem = sub_plan.subplan_approval_problem(
        entry, record, child_way=CHILD_OWN_SUBPLAN_HAS_NO_WAY if state.parent_link else None)
    if problem is None:
        return []
    return [f"stage {stage.index} is decided later and cannot start: {problem}"]


def user_plan_approval_way(state: SessionState) -> str:
    """The verbs by which the user approves the plan from the node `state` is in: `approve` is
    legal only from PLAN_READY, so every later node goes through `replan` first."""
    if state.node == Node.PLAN_READY.value:
        return "`approve --by user`"
    return "`replan`, then `approve --by user`"


#: The one way a linked child can take for a request its own approval does not cover: its
#: channel (`agentctl-own.py`) runs neither `approve --by user` nor `approve-resources`.
CHILD_REPORTS_THE_REQUEST = ("report the request to your parent (a `PERMISSION-REQUEST:` marker "
                             "naming it), who obtains the user's approval")

#: A `PERMISSION-REQUEST:` return ends in `resolve-permission`, which writes a grant and never the
#: user's approval of a sub-plan, so it is not the report for one. The parent's dispatch answers a
#: child's `PLAN-READY:` with the generic `await_plan_approval` directive, which names no sub-plan
#: verb; only a `--subplan-only` dispatch with a sub-plan on record reaches
#: `await_subplan_approval`. The root session itself has to choose `present-plan --kind subplan`
#: and `approve-subplan` and dispatch the stage again, and the fresh child's own record
#: (`sub_plan.record_carried_by`, read by `child_approval_blockers`) has to carry the approved digest.
CHILD_REPORTS_THE_SUBPLAN = ("report it to your parent (a `PLAN-READY:` marker naming the stage), "
                             "who has the sub-plan presented to the user for approval")

#: The sub-plan of a stage of a child's own plan has no approval path yet: `approve-subplan` is
#: refused to a linked child and no other verb of the user carries it.
CHILD_OWN_SUBPLAN_HAS_NO_WAY = ("no verb yet lets the user approve the sub-plan of a stage of your "
                                "own plan: report the stage to your parent (an `ESCALATE:` marker) "
                                "and do not start it")


#: The user's decision on an estimate is taken in the root session: `estimate-correct --by <user>`
#: is refused to a linked child, whose channel has no verb of the user.
CHILD_ESCALATES_THE_ESTIMATE = ("report it to your parent (an `ESCALATE:` marker naming the stage "
                                "and the figure): the user's decision is taken in the root session")


def estimate_dispatch_blockers(state: SessionState, stage, record, *,
                               subplan_only: bool = False) -> list[str]:
    """A stage above the size line starts (spawned or in-thread) only with no figure held for the
    user; a decided-later stage also needs its estimate confirmed with a basis and agreed by the
    parent, and its method review recorded. A stage below the line and an old-form stage have
    none of these: they keep their size-class tier price. Separate from the user's approval of the
    sub-plan, which lifts none of these and none lifts it."""
    planning = _planning_dispatch_blockers(state, stage, record, subplan_only)
    if planning is not None:
        return planning
    if stage.place is None or not stage_above_threshold(stage, Thresholds()):
        return []
    copy = sub_plan.estimate_copy(state, stage.index)
    held = copy.get("held")
    if held:
        way = (CHILD_ESCALATES_THE_ESTIMATE if state.parent_link
               else f"the user decides it: `estimate-correct --stage {stage.index} "
                    f"{sub_plan.figure_args(held)} --basis '<why>' --by <their name>` on their "
                    f"answer choosing the option marked "
                    f"{estimate_correction_marker(stage.index, held.get('minutes'), held.get('usd'))}")
        return [f"stage {stage.index} cannot start: its figure {held.get('minutes')} min / "
                f"{held.get('usd')} usd is held past the allowed overrun and not decided; {way}"]
    if not sub_plan.is_decided_later(stage):
        return []
    out: list[str] = []
    estimate = record.estimate if record is not None else None
    if estimate is None or not estimate.basis.strip() or not estimate.confirmer:
        out.append(f"stage {stage.index} is decided later and cannot start: its executor has not "
                   f"confirmed an estimate with a basis in the sub-plan record")
    elif not copy.get("agreed"):
        way = (CHILD_REPORTS_THE_REQUEST if state.parent_link
               else f"the stage's resource approval agrees it (`approve-stage-resources --stage "
                    f"{stage.index}`, or `approve-resources` for the user)")
        out.append(f"stage {stage.index} is decided later and cannot start: its estimate is "
                   f"confirmed but not agreed; {way}")
    if record is None or not sub_plan.method_review_recorded(record):
        out.append(f"stage {stage.index} is decided later and cannot start: no method review of "
                   f"its sub-plan as it stands is recorded; {METHOD_REVIEW_WAY}")
    return out


def parent_resource_dispatch_blockers(state: SessionState, stage, record, *,
                                      subplan_only: bool = False) -> list[str]:
    """A stage above the line starts only while the parent's approval of its resources and
    permissions is set and was given for the request as it stands."""
    planning = _planning_dispatch_blockers(state, stage, record, subplan_only)
    if planning is not None:
        return planning
    if stage.place is None or not stage_above_threshold(stage, Thresholds()):
        return []
    approved = sub_plan.approval_entry(state, stage.index).get("parent_resource_approval")
    if not approved and state.parent_link:
        return [f"stage {stage.index} cannot start: its resources and permissions are not approved: "
                f"`approve-stage-resources --stage {stage.index}` approves a request inside what the "
                f"permissions in force for the parent stage cover (or the set the parent approved), "
                f"from any node; a request outside them is not yours to approve: "
                f"{CHILD_REPORTS_THE_REQUEST}"]
    if not approved:
        return [f"stage {stage.index} cannot start: the parent has not approved its resources and "
                f"permissions: the user approves the plan ({user_plan_approval_way(state)}), or has the stage's "
                f"sub-plan presented (present-plan --kind subplan --stage {stage.index}) and runs "
                f"`approve-resources --stage {stage.index} --by <their name>`; the agent's "
                f"approve-stage-resources then works inside that set"]
    live = sub_plan.resource_request_digest(record.resource_request if record else [])
    if live != approved and state.parent_link:
        return [f"stage {stage.index} cannot start: its resource request changed since it was "
                f"approved: `approve-stage-resources --stage {stage.index}` re-approves it inside "
                f"the bound; a request outside it is not yours to approve: "
                f"{CHILD_REPORTS_THE_REQUEST}"]
    if live != approved:
        return [f"stage {stage.index} cannot start: its resource request changed since the parent "
                f"approved it: `approve-stage-resources --stage {stage.index}` re-approves it inside "
                f"the set the user approved; a request outside it needs the user: "
                f"{user_plan_approval_way(state)}, or the stage's sub-plan presented "
                f"(present-plan --kind subplan --stage {stage.index}) and "
                f"`approve-resources --stage {stage.index} --by <their name>`"]
    return []


def stage_start_blockers(state: SessionState, stage, *, store=None,
                         subplan_only: bool = False) -> list[str]:
    """Why a stage may not start: the two start guards over the stage's live sub-plan. The one
    call every way of starting a stage makes (dispatch, and next-stage for an in-thread stage),
    so a start through one verb is no looser than through the other."""
    try:
        record = sub_plan.read(state, stage.index, store)
    except sub_plan.SubPlanError as exc:
        return [f"the sub-plan record of stage {stage.index} cannot be read: {exc}"]
    return list(dict.fromkeys(
        decided_later_dispatch_blockers(state, stage, record, subplan_only=subplan_only)
        + estimate_dispatch_blockers(state, stage, record, subplan_only=subplan_only)
        + parent_resource_dispatch_blockers(state, stage, record, subplan_only=subplan_only)))


def recorded_pass_blockers(state: SessionState, stage, *, store=None) -> list[str]:
    """Why a stage may not be recorded as passed: it was dispatched only to be planned and its
    work was never started, or the start guards refuse it as they would a start now. A stage of an
    old-form plan has neither. Each reason names the verb that goes on."""
    if stage.place is None:
        return []
    if sub_plan.approval_entry(state, stage.index).get("planning"):
        on = (f"; {CHILD_OWN_SUBPLAN_HAS_NO_WAY}" if state.parent_link
              else f", or present its sub-plan (present-plan --kind subplan --stage {stage.index}), "
                   f"have the user `approve-subplan`, and dispatch the stage itself")
        return [f"stage {stage.index} was dispatched only to plan it (dispatch --subplan-only): its "
                f"work has not been done and cannot be recorded as passed. Plan it again with "
                f"`dispatch --subplan-only`{on}"]
    return stage_start_blockers(state, stage, store=store)


def child_approval_blockers(child: SessionState, parent: SessionState | None) -> list[str]:
    """Why a linked child may not approve its own plan (`approve --by agent`): its parent's
    stage is being planned (a planning dispatch is no work dispatch, whatever the digest says),
    or the parent's stage is decided later and the user has not approved this sub-plan as it
    stands. A child whose parent's state cannot be read has no copy to check and is refused:
    an unreadable parent is not an approval."""
    link = child.parent_link or {}
    if not link:
        return []
    index = link.get("stage_index")
    if parent is None:
        return [f"the state of the parent session {link.get('parent_session') or '(not recorded)'} "
                f"cannot be read, so the parent's approval of stage {index} cannot be checked: "
                f"report this to your parent, who restores its state (agentctl status --session "
                f"<parent>) and dispatches the stage again"]
    entry = sub_plan.approval_entry(parent, index)
    if entry.get("planning"):
        return [f"the parent dispatched stage {index} only to plan it (dispatch --subplan-only): "
                f"a planning child does not approve its plan; the parent dispatches the stage "
                f"itself once the user has approved the sub-plan"]
    stage = next((s for s in parent.stages if s.index == index), None)
    if stage is None or stage.place is None or not sub_plan.is_decided_later(stage):
        return []
    raw = child.sub_plan_records.get(sub_plan.record_key(index))
    record = sub_plan.SubPlanRecord.from_dict(raw) if raw else None
    problem = sub_plan.subplan_approval_problem(entry, record, child_way=CHILD_REPORTS_THE_SUBPLAN)
    return [f"stage {index} is decided later and its sub-plan cannot be approved by the child: "
            f"{problem}"] if problem else []


def grants_approval_blockers(
    state: SessionState, target_plan: str | None, *, entries: dict | None = None,
) -> list[str]:
    """Precondition guardian for `approve`: when the target plan grants ANYTHING
    (plan_has_any_grants), the essence presentation receipt that plan_presentation_
    blockers already required must ALSO carry a grants_sha256 matching the plan's
    CURRENT effective (declared+derived) grant set — so a materialization-layer
    change (grants.py's derivation rules) or an out-of-band plan edit between
    present-plan and approve is never silently carried forward as already-reviewed.
    Piggybacks on plan_presentation_blockers' own receipt (never queries a second
    one) and never duplicates ITS blockers — a missing/stale/undelivered receipt is
    plan_presentation_blockers' job to name, so this function fails open (returns
    []) whenever that receipt is missing or already stale, trusting the sibling
    guardian to report it. Fails OPEN on a plan that does not load and on a plan
    that grants nothing at all (a grants_sha256 comparison is meaningless with no
    grants to bind). [] == may pass.

    `entries` are the materialized grant entries the caller will bind: the receipt is
    checked against their hash, so the set checked is the set bound even if the
    repository's `origin/HEAD` moves between two reads."""
    if not plan_presentation_active(state):
        return []
    if not target_plan:
        return []
    try:
        doc = load_plan(target_plan)
    except (OSError, PlanError):
        return []
    if not plan_has_any_grants(doc):
        return []
    receipt = _plan_presentation_for(state, _PLAN_PRESENTATION_KIND_ESSENCE)
    if receipt is None:
        return []  # plan_presentation_blockers already names this
    if _receipt_binding_blocker(receipt, target_plan, "plan presentation", state) is not None:
        return []  # ditto -- stale receipt already blocked elsewhere
    current = entries_grants_sha256(entries) if entries is not None else grants_sha256(doc)
    if getattr(receipt, "grants_sha256", None) != current:
        return [
            "the plan's grant set changed since it was presented (or the "
            "presentation predates the grants model) — re-run present-plan so "
            "the grants block reflects the current effective grant set"
        ]
    return []


def protected_grant_blockers(state: SessionState, target_plan: str | None) -> list[str]:
    """Precondition guardian for `approve`, for the user and the agent path alike: a
    plan whose effective grants cover a protected action (`protected_actions`) is
    approved only once the user accepted that action (`accept-protected-grant`) for
    THIS grant set — the acceptance is bound to the plan's `grants_sha256` and the
    entry id, so a later change to the grants asks again. Fails OPEN on a plan that
    does not load and on one with no protected hit. [] == may pass."""
    if not target_plan:
        return []
    try:
        doc = load_plan(target_plan)
    except (OSError, PlanError):
        return []
    from .protected_actions import protected_grant_hits
    entry_ids = sorted({entry_id for _stage, _rule, entry_id in protected_grant_hits(doc)})
    if not entry_ids:
        return []
    current = grants_sha256(doc)
    accepted = {a.entry_id for a in state.protected_grant_acceptances if a.grants_sha256 == current}
    return [
        f"the plan's grants cover the protected action {entry_id!r} and the user has not accepted "
        f"it for this grant set — accept-protected-grant --session <id> --id {entry_id} --note "
        "<why> (a user decision), or narrow the grant"
        for entry_id in entry_ids if entry_id not in accepted
    ]


def replan_authorization_active(state: SessionState) -> bool:
    """Whether the replan-authorization gate applies to this session.

    Scoped exactly like plan_presentation_active: SUBSTANTIVE sessions always
    pay it; chat/small-change never do. AGENTCTL_REPLAN_AUTHORIZATION overrides
    in both directions ("1" forces on, "0" forces off). Env-only reads, no
    file/subprocess I/O, so this predicate itself stays pure (the guardian it
    gates is not fully pure — see replan_authorization_blockers)."""
    env = os.environ.get("AGENTCTL_REPLAN_AUTHORIZATION")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


#: Highest change tier (`plan.change_tier`) whose replan needs no replan_diff presentation.
REPLAN_AUTHORIZATION_WAIVED_MAX_TIER = 1


def replan_authorization_waived_by_tier(change_tier: "int | None") -> bool:
    return change_tier is not None and change_tier <= REPLAN_AUTHORIZATION_WAIVED_MAX_TIER


def replan_authorization_blockers(
    state: SessionState,
    target_plan: str | None,
    *,
    diff_kind: str,
    probe=None,
    change_tier: "int | None" = None,
) -> list[str]:
    """Precondition guardian for `replan` outside the DIAGNOSING difficulty
    cycle: a non-substantive edit (refinement or no_change) to an ALREADY
    APPROVED plan must have been PRESENTED to the user as a diff rendering
    (a replan_diff receipt exists, bound to the exact proposed plan bytes) AND
    that presentation must be PROVEN DELIVERED — the third instance of the
    plan-presentation/plan-review charter (see state.py's module comment on
    PlanPresentation), extending it rather than duplicating it. An approved
    plan must not change without the user any more than it must not be
    executed without the user; this is the write-side twin of
    plan_presentation_blockers' read-side gate. [] == may pass.

    Deliberately absent from GUARDIANS for the same signature reason as
    plan_presentation_blockers and difficulty_blockers.

    Five conditions return [] unconditionally, checked in this order:
      - the gate is inactive (chat/small-change/AGENTCTL_REPLAN_AUTHORIZATION=0);
      - state.node is DIAGNOSING AND the difficulty cycle is complete (self-
        contained: this function calls difficulty_blockers itself rather than
        trusting the caller's ordering, so its correctness never depends on
        cmd_replan calling this after checking DIAGNOSING);
      - `change_tier` is 0 or 1 (bookkeeping, final venue — an edit that changes nothing
        the user approved or a reviewer judged, so there is no diff worth presenting;
        the caller discloses the waiver in history and the next directive);
      - diff_kind == 'substantive' (a substantive edit is unaffected — it
        already carries its own, pre-existing scope-change approval discipline
        outside this gate's charter);
      - the proposed plan's current sha256 equals state.accepted_plan_digest
        (byte-identical to what was last accepted — nothing to authorize).

    Otherwise the receipt/delivery checks mirror plan_presentation_blockers
    exactly, reusing its shared helpers: a missing replan_diff receipt blocks
    naming `present-plan --kind replan_diff --plan <target>`; a stale one
    blocks via _receipt_binding_blocker labelled 'replan-diff presentation'
    (never the word 'delivery' — see that helper's docstring); then
    delivery_stamp_blocker applies the identical fail-CLOSED delivery
    discipline, including the SOURCE_OVERRIDE by/note requirement and the
    _no_stamp_blocker hook-wiring diagnosis."""
    if not replan_authorization_active(state):
        return []
    if state.node == Node.DIAGNOSING.value and not difficulty_blockers(state):
        return []
    if replan_authorization_waived_by_tier(change_tier):
        return []
    if diff_kind == "substantive":
        return []
    if target_plan:
        current_digest = _file_sha256(target_plan)
        if current_digest is not None and plan_digest_equivalent(
                state, current_digest, state.accepted_plan_digest):
            return []

    receipt = _plan_presentation_for(state, _PLAN_PRESENTATION_KIND_REPLAN_DIFF)
    if receipt is None:
        return [
            "no replan-diff presentation recorded — run: present-plan --kind "
            f"replan_diff --plan {target_plan!r} (a non-substantive edit to an "
            "approved plan must be shown to the user before it takes effect)"
        ]
    stale = _receipt_binding_blocker(receipt, target_plan, "replan-diff presentation", state)
    if stale is not None:
        return [stale]
    return delivery_stamp_blocker(state, receipt, probe)


def stage_review_active(state: SessionState) -> bool:
    """Whether the acceptance-review judge gate applies to this session.

    Scoped exactly like plan_review_active: chat/small-change sessions never pay the
    judge cost; SUBSTANTIVE sessions always do. AGENTCTL_STAGE_REVIEW overrides in both
    directions ("1" forces on, "0" forces off). Deliberately NOT routed through
    advisor.resolve_enabled — the advisor is an optional cost knob whose kill switch
    must not silently defeat a mandatory gate; the gate's only off switch is its own
    env var. Env-only reads, no file/subprocess I/O, so the gate stays pure."""
    env = os.environ.get("AGENTCTL_STAGE_REVIEW")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def other_active_stages(state: SessionState, candidate: int | None) -> list[int]:
    """The ACTIVE stages of the live frame besides `candidate`. A parent of a sub-plan lives in its
    frame, so an unfolded parent is never among them."""
    return [s.index for s in state.stages
            if s.outcome.status == StageStatus.ACTIVE.value and s.index != candidate]


def effort_active(state: SessionState) -> bool:
    """Whether a firing `effort.divergence()` may ACT (transition the session into
    DIAGNOSING) — never whether effort.py accounts. arm/rederive/refresh_spend run
    unconditionally at their call sites regardless of this flag; only the fire sites in
    cli.py read it, exactly like stage_review_active gates its judge, not the
    accumulation it reads. AGENTCTL_EFFORT overrides in both directions ("1" forces on,
    "0" forces off); the weight_class fallback mirrors the sibling gates above for
    convention only — a session that never called cmd_approve never armed (effort.py's
    ARMED-ONLY), so this fallback is moot in practice but kept for the same reason the
    others have it: an explicit escape hatch that doesn't depend on inferring intent
    from the absence of a var."""
    env = os.environ.get("AGENTCTL_EFFORT")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def open_fire_record(state: SessionState) -> dict | None:
    """The un-acknowledged fire holding this session, latest first. A segment's fire holds while
    its arming is open; of the records naming no arming (the replans scale, schema 61) only the
    last one counts. A finished-work record holds nothing."""
    armings = {a["arming_id"]: a for a in state.effort_segments.get("armings") or []}
    legacy_seen = False
    for fire in reversed(state.effort_fires):
        arming_id = fire.get("arming_id")
        if not arming_id:
            if legacy_seen:
                continue
            legacy_seen = True
        if fire.get("ack") is not None or fire.get("disposition") == EFFORT_FIRE_FINISHED_WORK:
            continue
        arming = armings.get(arming_id) if arming_id else None
        if arming is not None and arming["closed_at"] is not None:
            continue
        return fire
    return None


def effort_fire_blockers(state: SessionState) -> list[str]:
    """INTERNAL command precondition, NOT a tool-intercepting gate (absent from
    GUARDIANS, like difficulty_blockers/normalization_blockers above) — [] == ok.

    The two existing fire sites in cli.py (_diagnose_effort_divergence,
    _diagnose_venue_refusal) already force the session into DIAGNOSING synchronously
    on a PASSING record-result/verify-final. What they do NOT close: a session that
    reaches DIAGNOSING via a FAILING branch gets the fire data bolted onto an
    unrelated failure Directive as a side-note (data["effort_divergence"]), and
    cmd_dispatch itself never looks at state.effort_fires at all — a still-executing
    session can be re-dispatched into another stage with the fire sitting unread.
    This gate closes both: while `open_fire_record` names a fire with no "ack" key
    (appended only by `agentctl fire-acknowledge`), dispatch/replan/submit_plan, a passing
    record-result and every self-approval and self-grant refuse — converting the notification from a state flag a session
    can silently ignore into a synchronous precondition the coordinator's own next
    action is blocked on, without disturbing effort_fires' append-only audit trail."""
    if not effort_active(state):
        return []
    last = open_fire_record(state)
    if last is None:
        return []
    return [
        f"unacknowledged effort-divergence fire (scale={last.get('scale')!r}, "
        f"multiple={last.get('multiple')!r}) — run `agentctl fire-acknowledge` first"
    ]


#: The reopen axis's own round-release valve. `getter` is the identity because the
#: count arrives as a plain int read from the cross-session task accumulator by
#: cli.py — this module may not touch the filesystem (AST-purity contract), and the
#: count cannot live on SessionState because `cmd_reset` replaces it (see
#: task_accumulator.AXES). Same threshold as every other axis: `effort-replan-absolute`.
_RESOLVED_REENTRY_COUNTER = RoundReleaseCounter(
    name="resolved_reentry", getter=lambda count: count,
)

_RESOLVED_REENTRY_REASON_MESSAGE = (
    "this reset would re-open task {task!r}, which already reached RESOLVED — "
    "pass `--reopen-reason '<what the confirmed resolution turned out to miss>'` to "
    "record why the closed order is being re-entered. Re-opening a resolved task is a "
    "difficulty signal (CLAUDE.md § When the work is stuck), not routine re-arming: "
    "RESOLVED has no outgoing edge but `pop_subplan`, so reset is the ONLY way back in "
    "and it discards the effort baseline, the replan count and every round-release "
    "counter with it. If this is a NEW task, pass a different `--task` instead."
)

_RESOLVED_REENTRY_CEILING_MESSAGE = (
    "task {task!r} has already been re-opened {rounds} times after resolution — at "
    "config.md's `effort-replan-absolute` this stops being a reason to record and "
    "becomes a decision to put to the user. Ask, via AskUserQuestion, whether this "
    "order still warrants continuing at all (CLAUDE.md § When the work is stuck, "
    "\"Two re-entry signals\"), then re-run this reset with "
    "`--reopen-user-decision '<the answer they gave>'` alongside `--reopen-reason` — "
    "the decision does not replace the reason, it answers a different question (who "
    "authorized another lap, not what the last one missed)."
)


def resolved_reentry_blockers(
    prior_node: str | None,
    *,
    task_id: str,
    same_task: bool,
    reopen_count: int,
    reason: str = "",
    user_decision: str = "",
    thr: Thresholds | None = None,
) -> list[str]:
    """Precondition for `cmd_reset` re-entering a task that already RESOLVED. [] == ok.

    PURE, and takes plain data rather than a SessionState + a store: `reopen_count`
    comes from the cross-session task accumulator, whose read is a filesystem seam this
    module may not cross (`ast_purity.py`). Same shape as `effort.refresh_spend(state,
    rows, path)` — the caller reads, the pure module decides.

    Fires only on a re-entry of the SAME order (`same_task`): resetting a resolved
    session onto a DIFFERENT `--task` is the ordinary "one task ≈ one session" re-arm
    and must stay free. That is also why `--force` is not an escape here — it answers a
    different question (discard a LIVE prior task), and a gate whose escape is a flag
    that means something else teaches the coordinator to reach for `--force` reflexively.

    Two rungs, in this order:
      * at/past the threshold (`_RESOLVED_REENTRY_COUNTER`), a recorded reason is no
        longer ENOUGH — the blocker directs an explicit user decision, discharged by
        `--reopen-user-decision`. This is the round_release release-active shape:
        repeated friction on one axis stops being self-served and goes to the user.
        Not enough, but still owed: the second rung below still runs, so the highest-
        friction reopens carry BOTH a reason and a decision. They answer different
        questions — what the last lap missed, and who authorized another one.
      * below it, the reopen is permitted once a reason is supplied.

    Both messages name an act that is EXECUTABLE from the blocked state (a flag on the
    very command that just refused). A refusal whose exits all bounce is the livelock
    this gate exists to remove, and an undocumented dead end is what gets bypassed by
    hand-editing state.json."""
    if prior_node != Node.RESOLVED.value or not same_task:
        return []
    count = int(reopen_count or 0)
    if _RESOLVED_REENTRY_COUNTER.release_active(count, thr) and not (user_decision or "").strip():
        return [_RESOLVED_REENTRY_CEILING_MESSAGE.format(task=task_id, rounds=count)]
    if not (reason or "").strip():
        return [_RESOLVED_REENTRY_REASON_MESSAGE.format(task=task_id)]
    return []


#: The DIAGNOSING-replan axis's own round-release valve. `getter` is the identity for
#: the same reason as `_RESOLVED_REENTRY_COUNTER`: the count arrives as a plain int
#: read from the cross-session task accumulator's `replan_count` field by cli.py —
#: this module may not touch the filesystem (AST-purity contract). Same threshold as
#: every other axis: `effort-replan-absolute`. This is also the exact field
#: effort.py's `effective_deltas()` reads for the REPLANS effort-divergence scale
#: (GitHub #201) — extending this valve to zero on `continue`/`rescope` is what stops
#: that scale's unbounded re-fire, not a #201-specific branch.
_DIAGNOSING_REPLAN_COUNTER = RoundReleaseCounter(
    name="diagnosing_replan", getter=lambda count: count,
)

_DIAGNOSING_REPLAN_CEILING_MESSAGE = (
    "this task has been replanned {rounds} times out of DIAGNOSING — at config.md's "
    "`effort-replan-absolute` this stops being routine refinement and becomes a "
    "decision the order's customer must make (CLAUDE.md § When the work is stuck). "
    "Ask, via AskUserQuestion, whether this order still warrants continuing, rescoping, "
    "or stopping, then re-run `agentctl replan` with `--renegotiation-decision "
    "{{continue,rescope,abandon}} --renegotiated-by <customer id, must match "
    "[meta.order].customer_id> --renegotiation-note <what they decided and why>`."
)


def diagnosing_replan_round_release_active(replan_count: int, thr: Thresholds | None = None) -> bool:
    """True once the task's cross-session `replan_count` has reached the
    threshold this axis reuses rather than duplicating — config.md's
    `effort-replan-absolute`. Past this point `diagnosing_replan_blockers` stops
    letting `agentctl replan` proceed silently from DIAGNOSING and routes to an
    explicit customer decision instead (see `_DIAGNOSING_REPLAN_CEILING_MESSAGE`).

    Delegates to `_DIAGNOSING_REPLAN_COUNTER` (see `round_release.RoundReleaseCounter`);
    kept as a standalone function for the same reason as
    `plan_review_round_release_active` / `resolved_reentry_blockers`'s counter: it is
    part of this module's public surface (imported directly by cli.py and the test
    suite)."""
    return _DIAGNOSING_REPLAN_COUNTER.release_active(replan_count, thr)


def diagnosing_replan_blockers(state: SessionState, *, task_replan_count: int) -> list[str]:
    """Precondition for `agentctl replan` while `state.node == DIAGNOSING`: once the
    task's cross-session replan count reaches the `effort-replan-absolute` threshold, a further
    replan is refused until the customer has made an explicit renegotiation decision.
    [] == ok.

    PURE and takes a plain int rather than reading the cross-session task accumulator
    itself — same shape as `resolved_reentry_blockers`'s `reopen_count`, for the same
    reason: the accumulator read is a filesystem seam this module may not cross
    (`ast_purity.py`).

    Never blocks the first, second, or ordinary third replan — only the point CLAUDE.md
    already names in prose ("Two re-entry signals warrant a direct user question").
    Carries no third, record-based clearing clause: the only way this stops firing is
    the LIVE `task_replan_count` itself dropping back under threshold, which happens
    when `continue`/`rescope` zeroes the cross-session accumulator (mirroring
    `task-reset`) — so `diagnosing_replan_round_release_active` alone, reading the live
    counter on every call, is sufficient. A historical "already decided" record cannot
    distinguish that from a new, independent cycle to the threshold landing on the same
    threshold value again."""
    if state is None or state.node != Node.DIAGNOSING.value:
        return []
    count = int(task_replan_count or 0)
    if not diagnosing_replan_round_release_active(count):
        return []
    return [_DIAGNOSING_REPLAN_CEILING_MESSAGE.format(rounds=count)]


def _stage_review_for(state: SessionState, stage_index: int):
    """The most-recently-recorded StageReview for `stage_index`, or None. Last-wins so
    a manual override recorded after a judge verdict supersedes it."""
    match = [r for r in state.stage_reviews if r.stage_index == stage_index]
    return match[-1] if match else None


def _judge_bypass_for(state: SessionState, stage_index: int, kind: str, observation_sha256: str | None = None):
    """The most-recently-recorded JudgeBypass for `stage_index`/`kind`. When
    `observation_sha256` is given, only a bypass recorded for that EXACT observation
    counts — used by acceptance_review_blockers so a fail_open bypass from a prior
    (superseded) observation cannot authorize a pass of a different one."""
    matches = [b for b in state.judge_bypassed if b.stage_index == stage_index and b.kind == kind]
    if observation_sha256 is not None:
        matches = [b for b in matches if b.observation_sha256 == observation_sha256]
    return matches[-1] if matches else None


def standing_revise_bound_to(state: SessionState, stage_index: int, observation_sha256: str) -> bool:
    """True iff the most-recently-recorded StageReview for `stage_index` binds to
    `observation_sha256` (its own hash is empty — legacy — or matches exactly) AND
    its verdict is neither `pass` nor `override` — i.e. a real "no" already stands
    against this exact observation. Shared by acceptance_review_blockers (a
    standing revise must outrank a later fail_open bypass) and by the fail-open
    recording site in cli.py (a fail_open bypass must never even be RECORDED
    against an observation a standing revise already covers — recording one
    anyway would be redundant at best and misleading in any surface that lists
    bypasses without also checking for a standing review)."""
    review = _stage_review_for(state, stage_index)
    review_binds = review is not None and (
        not review.observation_sha256 or review.observation_sha256 == observation_sha256
    )
    return review_binds and review.verdict not in (_STAGE_REVIEW_PASS, _STAGE_REVIEW_OVERRIDE)


def acceptance_review_blockers(state: SessionState, stage: "_Stage") -> list[str]:
    """Precondition guardian for `record-result --status passed` on an acceptance_review
    stage: a recorded StageReview with a passing (or user-overridden) verdict, BOUND to
    the exact observation bytes being recorded, must exist — OR a `fail_open` JudgeBypass
    bound to that same observation (the judge call itself failed, which is not
    evidence against the observation, so it must not block indefinitely). An INTERNAL
    command precondition mirroring plan_review_blockers — deliberately ABSENT from
    GUARDIANS so verify-agentctl requires no new hook. PURE: reads ONLY the recorded
    StageReview/JudgeBypass and hashes the observation's own bytes; never a
    subprocess/socket/network reach. [] == ok.

    Inactive (chat / small-change / AGENTCTL_STAGE_REVIEW=0) => [] always. Active checks:
      - a fail_open bypass bound to the current observation authorizes the pass outright
        UNLESS a standing `revise` (or other non-pass/override) StageReview is ALSO bound
        to that same observation — a real "no" from an earlier judge call must never be
        overridable by a later call's mere INABILITY to answer (a None verdict is not
        evidence against the observation, but it is not evidence FOR it either; it cannot
        outrank a verdict that already IS evidence against it);
      - else a review must exist — else the gate is unmet (fail-CLOSED: a judge call that
        never happened, or one whose result was neither recorded nor bypassed, blocks);
      - it must be bound to the observation being recorded (observation_sha256 == the
        sha256 of stage.criterion.observation) — a verdict granted to a different
        observation is stale; empty stored hash degrades to verdict-only (legacy);
      - the verdict must be `pass`, or `override` with a non-empty reviewer AND note
        (the explicit user escape); `revise`/unknown blocks."""
    if not stage_review_active(state):
        return []
    observation = getattr(stage.criterion, "observation", "") or ""
    expected = hashlib.sha256(observation.encode("utf-8")).hexdigest()
    review = _stage_review_for(state, stage.index)
    standing_revise = standing_revise_bound_to(state, stage.index, expected)
    if not standing_revise and _judge_bypass_for(state, stage.index, "fail_open", expected) is not None:
        return []
    if review is None:
        return [
            "no acceptance judge verdict recorded — the cheap judge produced no verdict "
            "(disabled/errored/timed out) or none was recorded; an acceptance pass is "
            "blocked until a passing verdict (or an explicit override) binds to the observation"
        ]
    if review.observation_sha256 and review.observation_sha256 != expected:
        return [
            "acceptance judge verdict is stale — it judged a different observation than the "
            "one being recorded; re-judge the current observation"
        ]
    if review.verdict == _STAGE_REVIEW_PASS:
        return []
    if review.verdict == _STAGE_REVIEW_OVERRIDE:
        missing = []
        if not (review.reviewer or "").strip():
            missing.append("reviewer")
        if not (review.note or "").strip():
            missing.append("note")
        if missing:
            return ["acceptance override requires a non-empty " + " and ".join(missing) + " (the user's explicit escape reason)"]
        return []
    return [f"acceptance judge verdict is {review.verdict!r} — pass blocked until a passing verdict (or an explicit override) is recorded"]


#: Message substituted for whatever `code_review_blockers` would otherwise return once
#: the round-release fires (see `code_review_round_release_active`). Mirrors
#: `_PLAN_REVIEW_ROUND_RELEASE_MESSAGE` — item A / GitHub issue #96: this axis
#: previously had NO round-release valve at all, so a stuck revise/re-review loop was
#: unbounded. Names the one act executable from this state that both records the
#: user's decision and opens the gate: `code-review --verdict override`.
_CODE_REVIEW_ROUND_RELEASE_MESSAGE = (
    "code review round budget exhausted at round {rounds} (config.md's "
    "effort-replan-absolute threshold, reused) — no further code-reviewer pass is required, but the "
    "decision is the coordinator's and must be recorded: to accept the code as it stands, run "
    "code-review --verdict override --reviewer <you> --note <why it is acceptable>; "
    "to request changes instead, address them and re-run code-review — the budget does "
    "not refill, so a re-review does not by itself open this gate; record-result still "
    "answers to every other gate as well"
)


def code_review_round_release_active(state: SessionState | None, thr: Thresholds | None = None) -> bool:
    """True once `state.code_review_rounds` has reached the shared threshold —
    config.md's `effort-replan-absolute`. Past this point `code_review_blockers` stops
    demanding another code-reviewer pass and routes to the user instead (see
    `_CODE_REVIEW_ROUND_RELEASE_MESSAGE`). Mirrors `plan_review_round_release_active`;
    closes the item A / GitHub issue #96 gap (this axis previously had no valve at all).
    Delegates to `_CODE_REVIEW_ROUND_COUNTER` (see `round_release.RoundReleaseCounter`)."""
    return _CODE_REVIEW_ROUND_COUNTER.release_active(state, thr)


def code_review_active(state: SessionState) -> bool:
    """Whether the code-reviewer gate applies to this session.

    Scoped exactly like stage_review_active: chat/small-change sessions never pay the
    reviewer cost; SUBSTANTIVE sessions always do. AGENTCTL_CODE_REVIEW overrides in both
    directions ("1" forces on, "0" forces off). Deliberately NOT routed through
    advisor.resolve_enabled — the advisor is an optional cost knob whose kill switch
    must not silently defeat a mandatory gate; the gate's only off switch is its own
    env var. Env-only reads, no file/subprocess I/O, so the gate stays pure."""
    env = os.environ.get("AGENTCTL_CODE_REVIEW")
    if env == "1":
        return True
    if env == "0":
        return False
    return state.weight_class == WeightClass.SUBSTANTIVE.value


def _code_review_for(state: SessionState, stage_index: int):
    """The most-recently-recorded CodeReview for `stage_index`, or None. Last-wins so
    a manual override recorded after a code-reviewer verdict supersedes it."""
    match = [r for r in state.code_reviews if r.stage_index == stage_index]
    return match[-1] if match else None


def code_review_blockers(
    state: SessionState, stage: "_Stage", expected_code_sha256: str | None = None
) -> list[str]:
    """Precondition guardian for `record-result --status passed` on a needs_control()
    (spawn:developer) stage: a recorded CodeReview with a passing (or user-overridden)
    verdict must exist. An INTERNAL command precondition mirroring
    acceptance_review_blockers — deliberately ABSENT from GUARDIANS so verify-agentctl
    requires no new hook. PURE: reads only the recorded CodeReview and compares two
    caller-supplied digests; never a subprocess/socket/network reach — gates.py cannot
    recompute a git sha itself. [] == ok.

    Inactive (chat / small-change / AGENTCTL_CODE_REVIEW=0) => [] always. Active checks:
      - a review must exist — else the gate is unmet (fail-CLOSED, mirroring
        acceptance_review_blockers: no CodeReview => blocked, never a default pass);
      - if BOTH the recorded review.code_sha256 and the caller-supplied
        `expected_code_sha256` (the record-result --code-ref value, when the cli layer
        passes one through) are non-empty and they differ, the verdict is stale — it
        reviewed a different code revision than the one now being recorded; either side
        empty degrades to verdict-only (legacy / unbound review);
      - the verdict must be `pass`, or `override` with a non-empty reviewer AND note
        (the explicit user escape); `revise`/unknown blocks.

    Round release wraps the OUTERMOST result (see `_round_release_wrap`): past this
    axis's own round threshold, or the combined cross-axis ceiling, whatever the
    checks above produced collapses to the single routing message — item A / GitHub
    issue #96: this axis previously had no round-release valve at all."""
    if not code_review_active(state):
        return []
    blockers = _code_review_verdict_blockers(state, stage, expected_code_sha256)
    return _round_release_wrap(blockers, state, _CODE_REVIEW_ROUND_COUNTER, _CODE_REVIEW_ROUND_RELEASE_MESSAGE)


def _code_review_verdict_blockers(
    state: SessionState, stage: "_Stage", expected_code_sha256: str | None,
) -> list[str]:
    """The verdict/staleness checks `code_review_blockers` runs once the gate is
    active — split out so the round-release wrap in the caller sees one outermost
    result regardless of which branch below produced it."""
    review = _code_review_for(state, stage.index)
    if review is None:
        return [
            "no code-reviewer verdict recorded — spawn the `code-reviewer` specialization "
            "to review this stage's diff, then record with `agentctl code-review`; a "
            "spawn:developer stage cannot be recorded passed until a passing verdict "
            "(or an explicit override) exists"
        ]
    if review.code_sha256 and expected_code_sha256 and review.code_sha256 != expected_code_sha256:
        return [
            "code-reviewer verdict is stale — it reviewed a different code revision than "
            "the one being recorded; re-run code-review on the current diff"
        ]
    if review.verdict == _CODE_REVIEW_PASS:
        return []
    if review.verdict == _CODE_REVIEW_OVERRIDE:
        missing = []
        if not (review.reviewer or "").strip():
            missing.append("reviewer")
        if not (review.note or "").strip():
            missing.append("note")
        if missing:
            return ["code-review override requires a non-empty " + " and ".join(missing) + " (the user's explicit escape reason)"]
        return []
    return [f"code-reviewer verdict is {review.verdict!r} — pass blocked until a passing verdict (or an explicit override) is recorded"]


def _landed_sort_key(landed) -> tuple:
    """Fixed-shape, orderable stand-in for a `LandedSpec | None` inside a
    `sorted(...)`-built tuple. `LandedSpec` is a plain dataclass with no
    `__lt__`, so embedding it directly would raise TypeError the moment two
    stages/final_checks tie on every earlier field and `sorted` falls back to
    comparing it. The sentinel ("", "", -1, "") sorts before any real spec, whose
    `delivered_stage` is always >= 1 (R5)."""
    if landed is None:
        return ("", "", -1, "")
    return (landed.target, landed.remote, landed.delivered_stage, landed.provider)


def _suite_record_stage(spec) -> int:
    """The stage a `suite_record` check reads, or -1 for a check of any other
    kind: always an int, so that it orders inside a `sorted(...)`-built tuple."""
    return -1 if spec is None else spec.delivered_stage


def _refs_projection(subject) -> tuple:
    """The subject's two structural ref projections (material_refs/knowledge_refs) as
    ONE surface component — or the EMPTY tuple when the stage declares neither, so a
    plan written before these fields existed reproduces its schema-23 surface exactly
    (the declared-only rule the verify_venue_at_final component follows, for the same
    reason: an absent field must be indistinguishable from a field that never existed).

    Grouped rather than spliced as two components because two independently conditional
    splices collide: (material_refs=["x"], knowledge_refs=[]) and (material_refs=[],
    knowledge_refs=["x"]) would flatten to the same single component. Rendered as a
    STRING rather than a nested tuple for a second reason, this one about the `sorted`
    in `_operative_surface`: with two conditional components of DIFFERENT types, two
    stages tying on every unconditional field — one declaring only verify_venue_at_final,
    the other only refs — reach a str-vs-tuple comparison and raise TypeError. Any third
    conditional component must likewise be a string.

    Each list is SORTED: re-ordering the same refs is not a re-selection, so a shuffle
    must not satisfy the CHANGE half.

    Entries are STRIPPED but NOT passed through `_normalize_string`, which is the one
    place this component departs from every other string component in the surface. A ref
    is a structural identifier — a path, or a `path:Symbol` — not prose, and it belongs
    with the landed payload's `target`/`remote` rather than with `material`: `Stage` and
    `stage` are two symbols, and a tree tracks `Gates.py` and `gates.py` as two files
    whatever the host filesystem folds. Casefolding them would make a genuine re-selection
    between two case-distinct referents invisible to the CHANGE half, blocking the replan
    that stage 4 exists to admit. Surrounding whitespace is the only authoring artifact of
    a TOML list entry, so it is the only thing normalized away; interior whitespace is left
    alone, since a ref has no legitimate reason to carry it and collapsing it would silently
    equate two identifiers that differ. This also matches how `plan.py::stage_carry_key`
    already compares the same two lists (raw, at :1057) — one field, one identity rule."""
    if not (subject.material_refs or subject.knowledge_refs):
        return ()
    return (
        repr(
            (
                tuple(sorted(r.strip() for r in subject.material_refs)),
                tuple(sorted(r.strip() for r in subject.knowledge_refs)),
            )
        ),
    )


def _operative_surface(doc) -> tuple:
    """The plan's operative surface: what the engine executes or dispatches on,
    as opposed to its prose (title/goal/done_criterion/expected_result_image/
    material/knowledge/conditions/invariants/principle) — the latter is
    deliberately excluded so no amount of narrative rewriting can satisfy the
    CHANGE half below. That exclusion is why a re-SELECTED material enters here
    only through its typed projection: `material_refs`/`knowledge_refs` cannot be
    reworded, only re-declared, so admitting them makes a re-selection observable
    without making the CHANGE half satisfiable by prose (defect 4). Admitting the
    `material` prose itself would restore the blocker's appearance while destroying
    the guarantee. The residual is that a projection is a DECLARATION: appending a
    path satisfies the gate without any re-selection having happened, and the
    projection is coarse enough that two different transformations of one file look
    alike. Per stage: means, method, procedure, verify_command, expected_exit, the
    declared check venue/kind and its landed payload, the executor, and the two ref
    projections. Plan level: repo_root, delivery_worktree and every final_check's
    (command, expected_exit, venue, kind, landed payload).
    Every string component passes through `_normalize_string` so a whitespace-
    or-case-only rephrasing does not register as a change; expected_exit stays
    a literal int comparison. `target`/`remote` inside a landed payload are
    compared raw (git ref names are case-sensitive)."""
    stage_surface = sorted(
        (
            _normalize_string(s.means.means),
            _normalize_string(s.means.method),
            _normalize_string(s.criterion.verify_command or ""),
            s.criterion.expected_exit,
            _normalize_string(s.criterion.verify_venue),
            _normalize_string(s.actor.executor),
            _normalize_string(s.criterion.verify_kind),
            _landed_sort_key(s.criterion.landed),
            # Declared-only (not `... or ""`), so an absent field reproduces the
            # schema-23 operative surface exactly — uniform with the plan.py keys.
            *((_normalize_string(s.criterion.verify_venue_at_final),)
              if s.criterion.verify_venue_at_final else ()),
            # The sequence of operations, beside the `means`/`method` cluster it belongs
            # to and NOT with the excluded prose: it is the one field an executor may
            # replace on his own authority, so a replan that removes a difficulty by
            # re-sequencing has changed something real and must be able to say so here.
            # A string, per the typing constraint `_refs_projection` documents above, and
            # a TAGGED one for the reason `plan.procedure_place` records: two conditional
            # components of the same type collide, so an untagged procedure would compare
            # equal to a `verify_venue_at_final` carrying the same word.
            *(("procedure:" + _normalize_string(s.means.procedure),)
              if s.means.procedure else ()),
            *_refs_projection(s.subject),
        )
        for s in doc.stages
    )
    final_check_surface = sorted(
        (
            _normalize_string(fc.command),
            fc.expected_exit,
            _normalize_string(fc.venue),
            _normalize_string(fc.kind),
            _landed_sort_key(fc.landed),
            _suite_record_stage(fc.suite_record),
        )
        for fc in doc.meta.final_check
    )
    meta_surface = (
        _normalize_string(doc.meta.repo_root or ""),
        _normalize_string(doc.meta.delivery_worktree or ""),
        final_check_surface,
    )
    return (stage_surface, meta_surface)


def _semantic_invariants_coverage(
    item: str,
    norm_haystack: str,
    *,
    runner=None,
) -> bool:
    """Check whether one critique invariant is semantically covered by the plan text.

    Runs the casefold+whitespace-normalized substring check as a fast prefilter: a
    literal match short-circuits at zero cost.  On prefilter miss, invokes the model
    judge with advisor._INVARIANTS_JUDGE_PROMPT, following the judge_binary_ask
    template (fail-open on every error path):

      AGENTCTL_ADVISOR=0 AND no explicit runner  → False  (substring result, no model)
      timeout / crash / unparseable response     → True   (fail open, do not block)
      model says YES                             → True   (covered)
      model says NO                              → False  (not covered)

    When AGENTCTL_ADVISOR=0 and no runner is provided, the function falls back to the
    substring result rather than fail-open so that the test suite's per-suite
    advisor-isolation fixture (conftest._advisor_off_by_default) does not silently
    open the gate for every test that calls this indirectly through cli.py.
    Tests that exercise the semantic path inject an explicit runner.

    Per memory-global/leaves/regex-not-for-semantic-classification.md: a substring
    check driving a hard block on natural-language meaning determinizes perception at
    the wrong level; the correct shape is a high-recall prefilter + model-judged
    decision + fail-open on every error (perception boundary).
    """
    norm_item = _normalize_string(item)
    if norm_item in norm_haystack:
        return True  # fast path: literal substring match, no model call

    # When no runner is supplied, respect the advisor kill-switch: skip the model
    # call and return the substring result (False) so the gate is unchanged.
    if runner is None:
        if os.environ.get("AGENTCTL_ADVISOR") == "0":
            return False
        runner = _advisor.subprocess_runner

    try:
        prompt = _advisor._INVARIANTS_JUDGE_PROMPT.format(
            invariant=item, plan_text=norm_haystack
        )
        argv = _advisor._prompt_argv(_advisor.HOST_CLAUDE, _advisor._JUDGE_COMPLEXITY)
        result = runner(argv, timeout=_advisor._ADVISOR_TIMEOUT_S, stdin=prompt)
        if result.returncode != 0:
            return True  # non-zero exit — fail open
        lines = [
            ln.strip() for ln in (result.stdout or "").splitlines() if ln.strip()
        ]
        if not lines:
            return True  # no output — fail open
        if lines[0].upper().startswith("YES"):
            return True
        if lines[0].upper().startswith("NO"):
            return False
        return True  # unparseable — fail open
    except Exception:
        return True  # crash — fail open


def replan_coverage_blockers(
    old_doc, new_doc, critique, *, tier: int | None = None, cost_tier_window=None,
) -> list[str]:
    """Verify the critique's similarities/differences split is COVERED by the
    corrected plan — the dataflow, NOT the cognitive item->field mapping (that
    stays prose: the gate never decides WHICH stage an item belongs to).

      - PRESERVE: every declared similarity (critique.invariants_to_preserve) must
        appear as a substring of the new plan's conditions + invariants text;
        missing => a blocker naming the item.
      - CHANGE: if any difference is declared (critique.differences_to_remove is
        non-empty), the plan's operative surface (`_operative_surface`: per-stage
        means/method/verify_command/expected_exit/verify_venue/executor and the
        material_refs/knowledge_refs projections, plus [meta] repo_root/
        delivery_worktree/final_check) must differ from the old plan's — proof
        something the engine executes or dispatches on was re-selected to remove
        the difference; unchanged => one blocker. A means/method-only diff is one
        member of that surface, not the whole of it: a correction that instead
        lives entirely in verify_command, a final_check, a re-selected material
        or [meta] also satisfies this half.

    A tier-0 replan (`tier == 0`: no stage field moved, the bytes are no_change) has
    nothing to carry into a stage and nothing to change, so it owes neither half; a
    replan with no known tier (`tier=None`) is checked as before. For a difficulty
    opened by a spend or wall-clock effort fire, `cost_tier_window` names the fire's
    window stages and a `cost_tier` move on one of them meets the CHANGE half. Every
    blocker text names `--coverage-waiver`, the way through when the plan is unchanged
    by design.

    Declared-item-scoped: empty lists pass vacuously, so a critique that records no
    split (or, via the cmd_replan guard, a replan with no difficulty present)
    behaves exactly as before. Coverage is checked via `_semantic_invariants_coverage`:
    a casefold+whitespace-normalized substring match is tried first (fast path, zero
    cost); on miss, a model judge decides semantically so honest paraphrases pass
    without blocking the replan (see that function's docstring for fail-open detail).

    Unlike the two hard gates this takes PlanDocs, not just state — it is therefore
    NOT registered in GUARDIANS and is called directly from cmd_replan."""
    out: list[str] = []
    if critique is None or tier == 0:
        return out
    haystack = " \n ".join(
        part
        for s in new_doc.stages
        for part in (s.conditions or "", s.subject.invariants or "")
    )
    norm_haystack = _normalize_string(haystack)
    for item in critique.invariants_to_preserve:
        if not (item or "").strip():
            continue
        if not _semantic_invariants_coverage(item, norm_haystack):
            out.append(
                f"similarity to preserve not carried into any stage conditions/invariants: {item!r} "
                "(or pass --coverage-waiver '<reason>')"
            )
    diffs = [d for d in critique.differences_to_remove if (d or "").strip()]
    if diffs and not _cost_tier_moved(old_doc, new_doc, cost_tier_window):
        if _operative_surface(old_doc) == _operative_surface(new_doc):
            out.append(
                "differences_to_remove is non-empty but the plan's operative surface "
                "(means/method, verify_command/expected_exit/verify_venue, executor, "
                "material_refs/knowledge_refs, final_check, [meta] repo_root/"
                "delivery_worktree) did not change — a difference cannot be "
                "removed without changing what the engine executes or "
                "dispatches on; if the plan is unchanged by design, pass "
                "--coverage-waiver '<reason>'"
            )
    return out


def _cost_tier_moved(old_doc, new_doc, window) -> bool:
    """Whether a stage of the effort fire's window (`window`: its stage indices, None
    when the difficulty is not an effort fire's) declares a different `cost_tier` in
    the new plan. For a spend or wall-clock fire the difference to remove is a
    mis-sized stage, and re-tiering it is the correction that stage's operative
    surface does not hold."""
    if not window:
        return False
    old_tiers = {s.index: s.actor.cost_tier for s in old_doc.stages}
    return any(
        s.index in window and s.index in old_tiers and s.actor.cost_tier != old_tiers[s.index]
        for s in new_doc.stages
    )


# --- binding conditions: the objection route (`replan --breaks-condition`, `condition-decide`) ---
#
# Difficulty removed: a session bound by a condition could make a replan that breaks it acceptable
# by itself. The pure rules of that route live here, beside the replan classifier, so that the verbs
# (`replan`, `condition-decide`) and the stage-9 executor-side check read one predicate; the CLI
# modules mint objections, read the decision rows and save state.

#: A decision with one of these values lets a replan that names the condition proceed; `kept`
#: leaves the condition and the refusal, and only `withdrawn` frees the condition from check 13.
LIFTING_VALUES = ("changed", "withdrawn")


class ConditionBreak(NamedTuple):
    """The verdict on the objections one replan raised or reopened: the ids of those lifted by a
    decision, the pending ones (no decision names them), the ones a `kept` decision answered, and
    the refusal texts (empty when nothing stands in the way)."""
    lifted: tuple[str, ...]
    pending: tuple[dict, ...]
    kept: tuple[dict, ...]
    blockers: tuple[str, ...]


def _decision_rows(decisions) -> list:
    return [sub_plan.SetterDecision.from_dict(d) if isinstance(d, dict) else d for d in decisions]


def objection_decision(objection: dict, decisions):
    """The decision that names `objection`, or None while it stands undecided. A decision answers
    one objection only (it names the objection's id)."""
    named = [d for d in _decision_rows(decisions) if d.objection == objection.get("id")]
    return named[-1] if named else None


def objection_lifted(objection: dict, decisions) -> bool:
    """Whether the setter's level decided this very objection to a change or a withdrawal: the
    decision names the objection's id. A decision on another objection to the same condition, and a
    `kept` one, lift nothing."""
    return any(d.objection == objection.get("id") and d.value in LIFTING_VALUES
               for d in _decision_rows(decisions))


def current_condition_text(condition: dict, decisions) -> tuple[str, int]:
    """The text of the binding condition `condition` as it stands now, and its version: the text
    stated with the condition is version 1; the latest `changed` decision on it carries the
    version after the one it replaces. The one reader of a changed text: everything that shows or
    compares a condition's text goes through it."""
    changed = [d for d in _decision_rows(decisions)
               if d.condition == condition.get("id") and d.value == "changed" and d.new_text]
    if not changed:
        return str(condition.get("text", "")), 1
    latest = max(changed, key=lambda d: d.version)
    return latest.new_text, latest.version


def kept_agreed_conditions(agreement) -> tuple[dict, ...]:
    """The binding conditions of `agreement` (an OrderAgreement, or None) the user kept at
    agreement: a dropped one binds nothing. The one place that applies a `drop`, for the replan
    check and for the planning a spawn hands on (which reads the `keep` decisions again, only to
    show them beside the rows)."""
    if agreement is None:
        return ()
    dropped = {d["id"] for d in agreement.binding_decisions if d.get("decision") == "drop"}
    return tuple(c for c in agreement.binding_conditions if c["id"] not in dropped)


def with_current_text(conditions, decisions) -> tuple[dict, ...]:
    """`conditions` with each text replaced by `current_condition_text`, and the version added to
    a condition that has been changed (a text still at version 1 carries none)."""
    out = []
    for condition in conditions or ():
        text, version = current_condition_text(condition, decisions)
        row = dict(condition, text=text)
        if version > 1:
            row["version"] = version
        out.append(row)
    return tuple(out)


def condition_break_blockers(objections, decisions, *, who: str) -> ConditionBreak:
    """Whether the replan that named `objections` (one per condition it breaks, each minted or
    reopened by the caller) may proceed: refused until `who` (the level that set the conditions)
    has decided each one, by a decision naming that objection (never another one on the same
    condition). After a `kept` decision the way on is a replan that keeps the condition, or a new
    objection from a later replan; a second decision for the same objection is refused by
    `condition-decide`."""
    lifted, pending, kept = [], [], []
    for objection in objections:
        if objection_lifted(objection, decisions):
            lifted.append(objection["id"])
        elif objection_decision(objection, decisions) is not None:
            kept.append(objection)
        else:
            pending.append(objection)
    blockers: list[str] = []
    for objection in pending:
        blockers.append(
            f"condition {objection['condition']} cannot be broken until {who} decides objection "
            f"{objection['id']}: `condition-decide --objection {objection['id']} --value "
            f"changed --new-text <text>` or `--value withdrawn` lifts it")
    for objection in kept:
        blockers.append(
            f"the setter level kept condition {objection['condition']} (objection "
            f"{objection['id']}, now closed; it takes no second decision): revise the replan so the "
            f"plan keeps the condition and leave --breaks-condition out, or run the replan again "
            f"naming the condition, which raises a new objection for {who} to decide")
    return ConditionBreak(tuple(lifted), tuple(pending), tuple(kept), tuple(blockers))


def condition_decider_blockers(*, objection: dict, value: str, decider_session: str,
                               decider_stack: int, by_user: bool) -> list[str]:
    """Why a session may not decide `objection` ([] == it may). The deciding level keeps its
    decision in its own session: only that session decides, whoever answers (a user's `--by
    <name>` is the party's answer, not a way past the level), an agent only while its running plan
    is the deciding level's own or one above it (a session below it is the one that raised the
    objection), and the root level's decision is the user's. An objection to a condition inherited
    from above is decided by the level that set it, not by the nearer one."""
    site = objection.get("site") or {}
    owner = site.get("owner", "")
    if owner != decider_session:
        return [f"objection {objection['id']!r} is decided by the level that set the condition "
                f"{objection['condition']!r}, which keeps its decisions in session {owner!r}: run "
                f"`condition-decide` there"]
    if site.get("key") is None:
        if by_user:
            return []
        return [f"the condition {objection['condition']!r} was set at the root level, so only the "
                f"user decides the objection: put it to the user and run `condition-decide --by "
                f"<name>` once their answer choosing the option marked "
                f"{condition_decide_marker(objection['id'], value)!r} is recorded"]
    if decider_stack > int(site.get("depth") or 0):
        return [f"this session runs a plan below the level that set condition "
                f"{objection['condition']!r} (its plan stack is {decider_stack} deep, the setter's "
                f"plan runs at {site.get('depth')}). Way on: let the frame's work resolve without "
                f"breaking the condition (replan keeping it: leave --breaks-condition out), "
                f"`pop-subplan` back to the setter's plan, and run `condition-decide` there; the "
                f"objection stays on record"]
    return []


#: The places a renormalization may not reach, as (dotted path on the stage, what the
#: author is losing by editing it). Each is a NORM: the requirement on the way of acting,
#: how the result is judged, the image it is judged against. Named individually rather
#: than as "everything but the procedure" so the message can say WHICH norm was touched;
#: the residual check below is what makes the list's incompleteness harmless.
_RENORM_PROTECTED = (
    ("means.method", "the requirement on the way of acting"),
    ("means.means", "the instruments the plan fixed"),
    ("subject.result", "the result image the stage is judged against"),
    ("criterion.criterion_type", "how the result is judged"),
    ("criterion.done_criterion", "the done criterion"),
    ("criterion.verify_command", "the check that decides the stage"),
    ("criterion.expected_exit", "the exit code the check is read against"),
    ("criterion.verify_venue", "the tree the check observes"),
    ("criterion.verify_kind", "the kind of check"),
    ("criterion.verify_venue_at_final", "the tree the final check observes"),
    ("criterion.negative_control", "the known-bad input the check must reject"),
    ("criterion.negative_control_waiver", "the stated reason the check has no negative control"),
)

#: The leaves of a stage that describe it inside the root order (class (b) of a replan): what the
#: stage is for and how its result is accepted, and the size the description carries. One tuple,
#: the only place a stage-description field is named for routing.
STAGE_DESCRIPTION_LEAVES = (
    "title", "subject.result", "criterion.done_criterion", "criterion.criterion_type",
    "criterion.verify_command", "criterion.expected_exit", "criterion.verify_kind",
    "criterion.verify_venue", "criterion.verify_venue_at_final", "criterion.negative_control",
    "criterion.negative_control_waiver", "place", "binding_conditions",
    "binding_conditions_stated", "declared_size", "size_flags", "expected_minutes",
)
#: The leaves of a stage that state the executor's method: the means, the way of acting, the
#: procedure, who acts (`actor.executor`) and the conditions of acting (class (c): the executor's
#: to change, never the customer's). The stage description's leaves above are the root order's.
STAGE_METHOD_LEAVES = ("means.means", "means.method", "means.procedure", "actor.executor", "conditions")


class ReplanClasses(NamedTuple):
    """What a replan's diff touches, by who decides it. `product`: the names of the root product
    moved (class (a): the plan's goal and done criterion, every understanding part); `executor_side`:
    the executor side of a two-sided order moved (class (a')); `description`: stage-description
    leaves moved (class (b)); `method`: method leaves of the plan's stages moved (class (c)). It reads
    plan files only: the method a sub-plan record states (`meta.sub_plan`) is never read here, and
    `sub_plan.method_moved` reads it separately, where a replan re-stamps the user's approval."""
    product: tuple[str, ...] = ()
    executor_side: bool = False
    description: tuple[str, ...] = ()
    method: tuple[str, ...] = ()

    @property
    def restamps(self) -> bool:
        """A method change carries the user's sub-plan approval over only when no product or
        description change goes with it: beside one, the approver is another, so nothing is
        re-stamped."""
        return not self.product and not self.description


def _in_leaves(path: str, leaves: tuple[str, ...]) -> bool:
    return any(path == leaf or path.startswith(leaf + ".") for leaf in leaves)


def classify_replan(old, new, change=None) -> ReplanClasses:
    """The classes of the change that turns plan `old` into `new` (`change`: the `change_tier`
    result the caller already holds). Pure; `old` None (no baseline) gives no class, as the tier
    gives none."""
    if old is None or new is None:
        return ReplanClasses()
    product = [name for name, was, now in (("goal", old.meta.goal, new.meta.goal),
                                           ("done_criterion", old.meta.done_criterion,
                                            new.meta.done_criterion)) if was != now]
    product += _agreement_divergence(understanding_parts(old), understanding_parts(new))
    change = change if change is not None else change_tier(old, new)
    # A stage describes itself inside the root order only when the order is two-sided (the plan's
    # form follows the order's, read from the form mark); an old-form plan's stage is the plan's own.
    described = is_two_sided(new.meta.order)
    description = [f"stage {i} {path}" for i, sc in change.stages.items() if described
                   for path, _ in sc.moved if _in_leaves(path, STAGE_DESCRIPTION_LEAVES)]
    description += ["stage set"] if described and "stages" in change.meta else []
    method = [f"stage {i} {path}" for i, sc in change.stages.items()
              for path, _ in sc.moved if _in_leaves(path, STAGE_METHOD_LEAVES)]
    return ReplanClasses(
        product=tuple(product),
        executor_side=executor_side_digest(old) != executor_side_digest(new),
        description=tuple(description), method=tuple(method))


def _reagreed_product(state: SessionState, new) -> bool:
    """Whether the user re-agreed exactly the product `new` carries: the session's CURRENT agreement
    holds a four-ground record bound to its `product_digest`. An earlier agreement of the same
    product, since replaced by another, releases nothing."""
    agreement = state.order_agreement
    return (agreement is not None and bool(agreement.reagreement)
            and agreement.reagreement.get("product_sha256") == product_digest(new))


def _executor_side_recorded(state: SessionState, new) -> bool:
    """Whether the executor side `new` carries is the one the user was shown at agreement or the
    latest one `order-executor-revise` recorded (an earlier revision is not a way back)."""
    digest = executor_side_digest(new)
    agreement = state.order_agreement
    latest = state.executor_side_revisions[-1].get("executor_side_sha256") \
        if state.executor_side_revisions else None
    return digest in (agreement.executor_side_sha256 if agreement is not None else None, latest)


def replan_routing_blockers(state: SessionState, old, new, change=None, *,
                            product_only: bool = False,
                            classes: ReplanClasses | None = None) -> list[str]:
    """Where the replan's change must be decided before it is applied ([] == it may be): a root
    product change needs the user's re-agreement of exactly that product (the four-ground record
    `order-submit` took and `order-agree` stored with the agreement), and an executor-side change needs `order-executor-revise`'s record. A
    description change and a method change are no business of the order; they follow the approval
    rule of the plan they change. `product_only`: before approval, where only the root product is
    routed. Inert unless the order-agreement gate applies (an armed substantive root with an
    agreed order) and `new` states an order. `classes`: the classification the caller already holds;
    it must be `classify_replan(old, new, change)` of this very call (a classification of another
    pair or change routes the wrong class), and it is computed here when absent."""
    if (old is None or new is None or new.meta.order is None or state.order_agreement is None
            or not order_agreement_active(state)):
        return []
    if classes is None:
        classes = classify_replan(old, new, change)
    if classes.product and not _reagreed_product(state, new):
        return [
            f"the replan changes the root product ({', '.join(classes.product)}): that is the "
            "user's to agree, not a plan edit — put the changed order in a draft whose goal and "
            "done_criterion are the plan's, order-submit it with the four grounds (--reagree-changes, "
            "--reagree-why, --reagree-earlier-plan, --reagree-difficulty), have it reviewed, put the "
            "rendering carrying them (data.order_reagreement_block) to the user, and run order-agree "
            "on their answer; then replan again"]
    if classes.executor_side and not product_only and not _executor_side_recorded(state, new):
        return [
            "the replan changes the executor side of the agreed order: record the revision with "
            "`order-executor-revise --plan <the revised draft> --why <text>` (it needs no new "
            "agreement and leaves the agreed digest as it is); then replan again"]
    return []


def _dotted(obj, dotted: str):
    for part in dotted.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def renormalization_blockers(old_doc, new_doc) -> list[str]:
    """Why `new_doc` is not a renormalization of `old_doc`. [] == it is one.

    A RENORMALIZATION is the executor exercising the authority `Means.procedure` gives
    him: he replaces the SEQUENCE of operations proposed for meeting the stage's
    requirement, on his own reading of the code, without the review and approval a
    replan re-arms. What he may not do under that authority is edit the requirement
    itself, the criterion that decides the stage, the image the result is compared
    against, or the goal every stage-8 observation is compared to — those are the
    customer's and the planner's, and reaching them under a light path would make the
    approval a formality anyone could route around.

    So the verdict is not "did anything change" but "is the procedure the ONLY thing
    that changed". Two halves:

    * NAMED refusals (`_RENORM_PROTECTED` plus the meta surface), so the message can
      tell the author which norm he touched and what it costs to move it properly.
    * Two RESIDUAL totality checks, one per side, which are what make this gate honest
      rather than a list someone must remember to extend. Per stage: the old stage is
      copied, ONLY its `means.procedure` is set to the new value, and
      `_renorm_stage_residual` of that transplant must equal the new stage's. Per plan:
      `_meta_place(old) == _meta_place(new)` over every field of `plan.PlanMeta`. Each
      residual is pinned by a test that goes red when a field is added and not covered
      (test_renormalization.py), because both are hand-written membership lists and a
      universal claim no code establishes is exactly the substitution this engine's own
      docstrings name as costing a claim its universality.
      The stage residual is also the answer to whether the light path can re-select
      `material_refs` or `knowledge_refs` and walk around the coverage gate stage 4
      built: it cannot, because those refs are inside `plan.stage_question_key` (via
      `plan.knowledge_place`), which the residual carries.

    Pure — dataclass reads and two digests, no I/O, in keeping with this module."""
    out: list[str] = []
    old_by_index = {s.index: s for s in old_doc.stages}
    new_by_index = {s.index: s for s in new_doc.stages}
    if set(old_by_index) != set(new_by_index):
        # Adding or dropping a stage is a re-decomposition of the work, not a
        # re-sequencing inside it — and with the stage sets unequal the per-stage
        # comparison below has nothing to say, so this returns rather than accumulates.
        return [
            "a renormalization may not add or remove a stage: "
            f"{sorted(old_by_index)} -> {sorted(new_by_index)}. Replacing the SEQUENCE "
            "of operations inside a stage is the executor's; re-cutting the work into "
            "stages is the plan's — replan without --renormalize"
        ]
    for index in sorted(new_by_index):
        old_stage, new_stage = old_by_index[index], new_by_index[index]
        for dotted, what in _RENORM_PROTECTED:
            if _dotted(old_stage, dotted) != _dotted(new_stage, dotted):
                out.append(
                    f"stage {index}: a renormalization may not edit `{dotted}` — that is "
                    f"{what}, not the sequence of operations proposed for meeting it. "
                    f"Drop --renormalize and replan it through the review and approval "
                    f"it is owed"
                )
        transplant = copy.deepcopy(old_stage)
        transplant.means.procedure = new_stage.means.procedure
        if _renorm_stage_residual(transplant) != _renorm_stage_residual(new_stage):
            out.append(
                f"stage {index}: something other than `means.procedure` changed — a "
                f"renormalization is an edit the new sequence alone accounts for, and "
                f"this one does not. Replan without --renormalize"
            )
    for dotted, what in (
        ("goal", "the goal every stage's observation is compared against"),
        ("done_criterion", "the plan's done criterion"),
        ("repo_root", "the tree the plan is authored against"),
        ("delivery_worktree", "the tree the work is delivered in"),
    ):
        if _dotted(old_doc.meta, dotted) != _dotted(new_doc.meta, dotted):
            out.append(
                f"[meta] a renormalization may not edit `{dotted}` — that is {what}. "
                f"Replan without --renormalize"
            )
    if _final_check_surface(old_doc.meta) != _final_check_surface(new_doc.meta):
        out.append(
            "[meta] a renormalization may not edit `final_check` — that is how the whole "
            "plan is judged. Replan without --renormalize"
        )
    if order_place(old_doc.meta) != order_place(new_doc.meta):
        out.append(
            "[meta] a renormalization may not edit `[meta.order]` — the order is the "
            "customer's, and nothing an executor does to his own sequence changes it. "
            "Replan without --renormalize"
        )
    if _meta_place(old_doc.meta) != _meta_place(new_doc.meta):
        out.append(
            "[meta] something outside the sequence of operations changed in the plan's "
            "[meta] table — a renormalization is an edit the new sequence alone accounts "
            "for, and this one does not. Replan without --renormalize"
        )
    return out


def _renorm_stage_residual(stage) -> tuple:
    """A stage's WHOLE definition as a comparable value — the per-stage residual.

    `plan.stage_question_key` is most of it, and would have been all of it but for its
    own scope: that key answers whether a disposed Question still targets the same
    bytes, and a Question.target may only name a stage field the plan's author writes
    as an activity element. The engine-consumed fields below fall outside that and are
    spliced on here, because a renormalization is defined by what it does NOT touch:

    * `actor.cost_tier` — the dispatch budget label and the effort-divergence estimate's
      input. Re-tiering a stage from `small` to `large` under the light path would move
      the norm the divergence trigger reads a stage's overrun against.
    * `actor.guard_exempt_paths` — files whose settings-guard deny the spawned child
      is exempted from at dispatch. Same footing as `grants`: declaring one under the
      light path would widen the child's write surface past what the plan's approval saw.
    * `output_artifacts` — the paths the verify-command reachability lint reads as
      produced-by-this-plan. Re-declaring them changes which green a check can reach.
    * `grants` (via `plan.grants_place`) — the declared permission surface a spawned
      child is authorized to touch. Widening it under the light path would let an
      executor grant himself Bash/Edit/add_dir access the plan's own approval never
      saw, through a channel meant only for re-sequencing operations.
    * `effects` (via `plan.effects_place`) — the stage's declared `[[stage.effects]]`
      script-effect trust claims: which scripts, pinned to which bytes, resolve this
      stage's calls. Same footing as `grants`: altering which script identities are
      trusted under the light path would let an executor move that trust surface
      through a channel meant only for re-sequencing operations.
    * `ephemeral_artifacts_waiver` — the submission-time waiver for a declared
      `output_artifacts` entry that legitimately resolves under a scratch root. Same
      footing as `actor.cost_tier`: no Question.target names it, but re-declaring it
      under the light path would move which `output_artifacts` entries the ephemeral-
      artifacts check is trusted to skip.
    * `place`, `binding_conditions`, `declared_size`, `size_flags`, `expected_minutes` (via
      `plan.description_place`) and `binding_conditions_stated` — the stage description a
      sub-plan is built against: where the stage is carried out, what binds it, how large it
      is, how long it is expected to take, and whether the plan stated its binding
      conditions at all. No Question.target names them, but each decides whether the
      stage is dispatched to be planned or built, so an edit under the light path would
      move that decision past an approval that saw the other description.
    * `optional` / `backlog_issue` — whether the customer may decline the stage at
      approval, and the backlog issue it traces to in place of an order requirement.
      Either one changes what the stage IS to the customer; flipping a required stage
      to optional under the light path would let it be declined without an approval
      that saw it offered as declinable.
    * `renorms` — the norm files a re-norming stage edits. Same footing again: it binds a
      normative critique to its consequence, and moving it under the light path would
      re-route which stage owns an open norm-edit obligation.
    * `principle.grounding_override` — the reason a stage keeps a principle source the
      grounding judge found defective. It exempts the stage from that refusal, so adding
      or editing one under the light path would admit a source the approval never saw.

    Deliberately outside, and the only things outside: `index` (the key both sides are
    matched ON, so a change there is an added/removed stage, refused above), and the
    mutable execution RECORD `outcome` (including `outcome.declined`, the customer's
    decline already recorded against the stage) / `criterion.observation` / `control` —
    a plan doc loaded from TOML carries the defaults for those, and the live state's
    copies are what this path exists to leave alone.

    Hand-written, like every membership list of this family, and pinned the same way:
    `test_the_stage_residual_exhausts_the_stage_s_field_set` goes red when a field is
    added to `Stage` and to neither the key nor the splices above."""
    return (
        stage_question_key(stage),
        stage.actor.cost_tier,
        tuple(stage.actor.guard_exempt_paths),
        tuple(stage.output_artifacts),
        *grants_place(stage),
        *effects_place(stage),
        stage.ephemeral_artifacts_waiver,
        stage.optional,
        stage.backlog_issue,
        stage.branch,
        tuple(stage.renorms),
        stage.principle.grounding_override if stage.principle else "",
        *description_place(stage),
        stage.binding_conditions_stated,
    )


def _meta_place(meta) -> tuple:
    """Every field of `plan.PlanMeta`, normalized into a comparable value — the plan-level
    residual, and the reason the named [meta] refusals above may stay a short list.

    Without it the meta side is a bare enumeration, and an enumeration is exactly what a
    light path must not rest on: `weight_class` was outside the named four, so an offered
    plan re-declaring a substantive session's plan as `small_change` — the grade the whole
    approval spine keys on — passed as "a re-sequencing". So the totality claim is made
    here and the named rows keep only the job they are good at, naming the norm.

    Hand-written, but for a narrower reason than `plan.order_place`'s: ten of these fifteen
    fields (`task_id` through `branch`) are plain scalars or optional strings,
    already hashable and comparable as `meta.X` with no transformation at all — a
    `dataclasses.fields` derivation could emit those as-is. Only five actually need custom
    handling: `final_check` and `order` are themselves compound structures, routed through
    `_final_check_surface`/`order_place` for the same reason those helpers exist,
    `assumptions` and `resource_requests` are lists, flattened inline to tuples of their fields,
    and `sub_plan` is the executor's record, compared by the digest the parent's and the
    user's approvals already bind to (`sub_plan.approval_digest`). The list
    stays hand-written regardless, because a derived walk would still have to dispatch
    `final_check`/`order` away from the plain fields, and because the totality claim needs
    its own pin either way: `test_the_meta_residual_exhausts_plan_meta_s_field_set` goes
    red the day a field is added to PlanMeta and not listed here.

    `final_check` rides through `_final_check_surface`, so a label-only edit is caught by
    neither this nor the named refusal above — labels are how a check is spoken about,
    not what it checks, and the operative surface is deliberately what both compare."""
    return (
        meta.task_id,
        meta.goal,
        meta.done_criterion,
        meta.criterion_type,
        meta.weight_class,
        meta.external_research,
        meta.repo_root,
        meta.delivery_worktree,
        meta.landing_waiver,
        meta.branch,
        _final_check_surface(meta),
        order_place(meta),
        tuple((a.id, a.text, a.basis, a.risk, a.stage) for a in meta.assumptions),
        tuple(
            (r.kind, r.stage, r.consult_ref, tuple(r.allow), tuple(r.add_dirs))
            for r in meta.resource_requests
        ),
        sub_plan.approval_digest(meta.sub_plan) if meta.sub_plan is not None else "",
    )


def _final_check_surface(meta) -> tuple:
    """Every final_check as a comparable tuple, in declaration order.

    Order is kept (unlike `_operative_surface`, which sorts): there the question is
    whether the SET of checks was re-selected, here it is whether the [meta] block was
    edited at all, and re-ordering the plan's final checks is an edit."""
    return tuple(
        (fc.command, fc.expected_exit, fc.venue, fc.kind, _landed_sort_key(fc.landed),
         _suite_record_stage(fc.suite_record))
        for fc in meta.final_check
    )


# gate name -> guardian predicate
GUARDIANS = {
    "plan_approval": plan_approval_blockers,
    "resolution": resolution_blockers,
}


def blockers(state: SessionState, gate_name: str) -> list[str]:
    guardian = GUARDIANS.get(gate_name)
    if guardian is None:
        return [f"unknown gate {gate_name!r}"]
    return guardian(state)


# --- Unit 2: the autonomy boundary -------------------------------------------------

AUTONOMY_REASON_NO_VERSION = "no user-approved version for this order"
AUTONOMY_REASON_ORDER_CHANGED = "the order itself changed since the user's approval"
AUTONOMY_REASON_OPEN_FIRE = "open spend/wall-clock fire owed to the user"
AUTONOMY_REASON_DECLINED_STAGE = (
    "a stage the customer declined at their approval is live in this plan"
)


def _identity_key(identity) -> str:
    return json.dumps(list(identity), sort_keys=True)


def _resource_name(data: dict) -> str:
    if data["kind"] == "vcs_ref":
        return f"vcs_ref({data['remote']}, {data['ref']}, {data['op']})"
    fields = ", ".join(str(v) for k, v in data.items() if k != "kind")
    return f"{data['kind']}({fields})"


def stage_first_verdict_keys(approved_plan_sha256: str, changed: list[dict]) -> dict[int, str]:
    """The first-verdict key of each stage's own changed unresolved commands, for the
    stage-scoped passes of a review that owes several stages. A command with no stage (a
    final_check) has none."""
    from . import order_approvals as _oa

    by_stage: dict[int, list] = {}
    for item in changed:
        if item.get("stage") is not None:
            by_stage.setdefault(item["stage"], []).append(item["identity"])
    return {index: _oa.first_thinker_verdict_key(approved_plan_sha256, identities)
            for index, identities in by_stage.items()}


def every_stage_vouched(stage_keys: dict[int, str], changed: list[dict],
                        first_verdicts: dict | None, *, skip: "int | None" = None) -> bool:
    """Whether every stage holding a changed command (but `skip`) has its own passing first
    verdict, recorded at that stage's scope, and no changed command sits outside every
    stage: a reviewer of one stage never vouches for another stage's command."""
    if not changed or any(item.get("stage") is None for item in changed):
        return False
    for index, key in stage_keys.items():
        if index == skip:
            continue
        verdict = (first_verdicts or {}).get(key)
        if not (isinstance(verdict, dict) and verdict.get("verdict") == "pass"
                and verdict.get("scope") in (_plan_review_scope_for_stage(index),
                                             f"topo:unit:{index}")):
            return False
    return True


def autonomy_boundary(ledger_snapshot: dict, resolved_plan, first_verdicts: dict | None = None,
                      *, protected: list[str] | None = None,
                      live_optional=None) -> dict:
    """Whether the coordinator may approve `resolved_plan` (a `plan_resources.
    BoundaryView`) on the user's behalf, given the order's ledger snapshot: the same
    order, no resource outside what the user approved for it, no changed command of
    unknown effect without a first passing thinker review, no open fire owed to the
    user, and no stage live that the user declined at that approval.
    Pure: every input is a stored value; the reference is the last USER-approved
    version, never the previous plan.

    `live_optional` is the plan's stages the caller holds as still on offer (a
    `BoundaryView` carries no stages); the decline is read from the approval record, by
    `is_declined_stage`'s identity (issue while optional, title once required), so a
    session that never saw the decline cannot lose it."""
    from . import order_approvals as _oa

    last = _oa.latest_user_approved_of(ledger_snapshot)
    out = {
        "eligible": False, "reason": AUTONOMY_REASON_NO_VERSION,
        "reasons": [AUTONOMY_REASON_NO_VERSION],
        "order_changed": False, "extra_resources": [], "unresolved_changed_commands": [],
        "thinker_pass": None, "open_effort_fire": bool(ledger_snapshot.get("open_effort_fires")),
        "first_verdict_key": None, "first_verdict_stage_keys": {}, "declined_live_optional": [],
    }
    if last is None:
        return out
    reasons: list[str] = []
    out["order_changed"] = resolved_plan.order_sha256 != ledger_snapshot.get("order_sha256")
    if out["order_changed"]:
        reasons.append(AUTONOMY_REASON_ORDER_CHANGED)
    if out["open_effort_fire"]:
        reasons.append(AUTONOMY_REASON_OPEN_FIRE)

    stages = list(live_optional or [])
    out["declined_live_optional"] = declined_live_optional(
        stages, _oa.declined_issues_of(last), _oa.declined_titles_of(last))
    if out["declined_live_optional"]:
        names = {s.index: s.backlog_issue or s.title for s in stages}
        reasons.append(
            AUTONOMY_REASON_DECLINED_STAGE + ": " + ", ".join(
                f"stage {i} ({names[i]})" for i in out["declined_live_optional"]
            )
        )

    approved = _oa.boundary_resources_of(ledger_snapshot)
    seen: set[str] = set()
    for requested in resolved_plan.resources:
        if any(a.covers(requested, protected=protected) for a in approved):
            continue
        data = _resources.resource_to_dict(requested)
        name = _resource_name(data)
        if name in seen:
            continue
        seen.add(name)
        out["extra_resources"].append({
            **data, "name": name,
            "reason": f"{name} is outside the resource set the user approved for this order",
        })
    if out["extra_resources"]:
        reasons.append(
            "resource outside the set the user approved for this order: "
            + ", ".join(e["name"] for e in out["extra_resources"])
        )

    approved_ids = {_identity_key(i) for i in (last.get("unresolved_identities") or [])}
    engine_changed = False
    for item in resolved_plan.unresolved:
        if _identity_key(item["identity"]) in approved_ids:
            continue
        needs_user = item["origin"] not in ENGINE_EXECUTED_ORIGINS
        out["unresolved_changed_commands"].append({**item, "needs_user": needs_user})
        engine_changed = engine_changed or not needs_user
    user_owned = [c["source"] for c in out["unresolved_changed_commands"] if c["needs_user"]]
    if user_owned:
        reasons.append(
            "a changed unresolved command outside the engine-executed fixed texts (a declared "
            "rule or a derived output-artifact rule) goes to the user: " + ", ".join(user_owned)
        )
    if engine_changed:
        key = _oa.first_thinker_verdict_key(
            last["plan_sha256"], [c["identity"] for c in out["unresolved_changed_commands"]],
        )
        out["first_verdict_key"] = key
        verdict = (first_verdicts or {}).get(key)
        out["first_verdict_stage_keys"] = stage_first_verdict_keys(
            last["plan_sha256"], out["unresolved_changed_commands"])
        # A first revise at the whole key or at any stage's key is never superseded by a
        # later pass at the other: only an all-pass record vouches.
        recorded = [(first_verdicts or {}).get(k) for k in (key, *out["first_verdict_stage_keys"].values())]
        first_revised = any(isinstance(v, dict) and v.get("verdict") != "pass" for v in recorded)
        out["thinker_pass"] = not first_revised and (
            bool(isinstance(verdict, dict) and verdict.get("verdict") == "pass")
            or every_stage_vouched(
                out["first_verdict_stage_keys"], out["unresolved_changed_commands"], first_verdicts))
        if not out["thinker_pass"]:
            reasons.append(
                "a changed unresolved engine-executed command has no first passing thinker review: "
                + ", ".join(c["source"] for c in out["unresolved_changed_commands"] if not c["needs_user"])
            )
    out["reasons"] = reasons
    out["eligible"] = not reasons
    out["reason"] = reasons[0] if reasons else "inside the boundary the user approved for this order"
    return out


# --- the parent-norm basis -----------------------------------------------------------
#
# A child session linked to a parent stage by the norm handoff may self-approve a plan
# that serves that stage's norm: the parent stage's own approval is the boundary, held in
# the child's state as `parent_link`, in place of an order-approvals ledger record.

PARENT_NORM_BASIS = "parent_norm"
PARENT_NORM_NOT_LINKED = "not-linked"
PARENT_NORM_DIGEST_MISMATCH = "parent-norm-digest-mismatch"
PARENT_NORM_ACCEPTANCE_REVIEW = "parent-acceptance-review"
PARENT_NORM_CHECK_DROPPED = "parent-check-dropped"
PARENT_NORM_RESOURCE_NOT_IN_HANDOFF = "resource-not-in-handoff"
PARENT_NORM_UNRESOLVED_NOT_IN_HANDOFF = "unresolved-not-in-handoff"
PARENT_NORM_DEPTH_OVER_CAP = "depth-over-cap"

_PARENT_NORM_REASON_TEXT = {
    PARENT_NORM_NOT_LINKED: "the session has no adopted norm handoff, so there is no parent stage to serve",
    PARENT_NORM_DIGEST_MISMATCH: "the plan's parent_norm is not the norm digest of the adopted handoff",
    PARENT_NORM_ACCEPTANCE_REVIEW: (
        "the parent stage is decided by the user's acceptance, not by a check the child can run"
    ),
    PARENT_NORM_CHECK_DROPPED: (
        "no final_check carries the parent stage's verify_command, byte-for-byte after "
        "stripping surrounding whitespace, with the parent's expected_exit"
    ),
    PARENT_NORM_RESOURCE_NOT_IN_HANDOFF: "a resource of the plan is not covered by a handoff grant",
    PARENT_NORM_UNRESOLVED_NOT_IN_HANDOFF: (
        "a grant or engine-executed command of the plan cannot be resolved to a resource and the "
        "handoff does not carry the identical unresolved text"
    ),
    PARENT_NORM_DEPTH_OVER_CAP: "the child's recursion depth is over the cap",
}


def _held_wildcard_rules(held_unresolved) -> list[str]:
    """The `Bash(<prefix>:*)` rules among the handoff's unresolved entries, from their
    `("wildcard-tail", rule)` identities."""
    return [identity[1] for identity in held_unresolved
            if len(identity) == 2 and identity[0] == "wildcard-tail"]


def _check_text(origin: str, source: str) -> str | None:
    """The command text a plan element asks the engine to run, or None for an element
    that is not one: an engine-executed fixed text is its own command, a declared exact
    `Bash(<command>)` rule is the command inside it."""
    if origin in ENGINE_EXECUTED_ORIGINS:
        return source
    if origin == "declared":
        from . import grants as _grants
        parsed = _grants.rule_program_and_arg(source)
        if parsed and parsed[0] == "Bash" and not parsed[1].endswith(":*"):
            return parsed[1]
    return None


def _parent_check_texts(norm: dict) -> set[str]:
    """The command texts the parent stage's norm itself holds: its `verify_command` and the
    negative control its check-definition place declares (the pair's first element; the
    tagged `verify_reads` element is a list of paths, not a command). A child plan copying one of them
    into any engine-executed element (a stage's `verify_command`, `negative_control`, or a
    `final_check`) runs what the parent already approved."""
    texts = {(norm.get("verify_command") or "").strip(),
             (negative_control_text(norm.get("negative_control_place")) or "").strip()}
    texts.discard("")
    return texts


def parent_norm_boundary(parent_link: dict | None, order_parent_norm: str | None,
                         final_checks, resources, held_resources, *,
                         unresolved, held_unresolved, max_depth: int,
                         protected: list[str] | None = None,
                         resource_origins=None) -> dict:
    """Whether a linked child may approve its own plan on the parent-norm basis.

    Pure: every input is a stored value. `parent_link` is the adopted handoff
    (`SessionState.parent_link`); `final_checks` the plan's `(command, expected_exit)`
    pairs; `resources` the plan's typed resources (`BoundaryView.resources`);
    `held_resources` the resources the handoff's grant entries resolve to; `unresolved`
    the plan's unresolved items (`BoundaryView.unresolved`: identity, origin, source) and
    `held_unresolved` the identities of the handoff's own unresolved grant entries. An
    unresolved item is covered only by an identical identity in the handoff, or, when it
    is an engine-executed text (a stage's `verify_command` or `negative_control`, a
    `final_check`) that is the parent's own `verify_command` or declared negative control
    (`_parent_check_texts`), because it is the norm itself, or when its command text (an engine-executed fixed text or a declared
    exact Bash rule) is covered, segment by segment, by a `Bash(<prefix>:*)` rule the
    handoff holds (`grants.bash_command_covered_by_rules`, the matcher the harness-side
    cover uses): the parent's wildcard already authorizes that command, whichever rule
    of the handoff it is, unless that rule itself covers a protected action
    (`protected_actions.wildcard_hits`, the probe `approve` holds the grants to): such a
    wildcard stands in for no check, which the handoff must carry as the identical
    text. Every other engine-executed fixed text the engine cannot resolve is refused
    unless the handoff carries it. `resource_origins` is the plan's `(resource, origin, source)` tags
    (`BoundaryView.resource_origins`): a resource that every one of its origins produces
    from a covered engine-executed text is not charged either, unless no approval could
    cover it (it is, contains or lies under a protected root or surface); without the tags
    every resource is charged. Every failing condition is reported, not only
    the first; a session with no link reports only `not-linked`, as the conditions that
    read the link have nothing to read.

    The result carries the shape `autonomy_boundary` returns (its callers render it
    alike), plus `basis`."""
    reasons: list[str] = []
    extra: list[dict] = []
    unresolved_uncovered: list[dict] = []
    if parent_link is None:
        reasons.append(PARENT_NORM_NOT_LINKED)
    else:
        norm = parent_link.get("norm") or {}
        if (order_parent_norm or "") != parent_link.get("norm_digest"):
            reasons.append(PARENT_NORM_DIGEST_MISMATCH)
        if norm.get("criterion_type") != CriterionType.MEASURABLE.value:
            reasons.append(PARENT_NORM_ACCEPTANCE_REVIEW)
        verify = (norm.get("verify_command") or "").strip()
        expected_exit = norm.get("expected_exit")
        carried = bool(verify) and any(
            (command or "").strip() == verify and exit_code == expected_exit
            for command, exit_code in final_checks
        )
        if not carried:
            reasons.append(PARENT_NORM_CHECK_DROPPED)
        from . import grants as _grants
        from . import order_approvals as _oa
        from . import protected_actions as _protected_actions
        held_wildcards = [rule for rule in _held_wildcard_rules(held_unresolved)
                          if not _protected_actions.wildcard_hits([rule])]

        def text_covered(origin: str, source: str) -> bool:
            text = _check_text(origin, source)
            return text is not None and _grants.bash_command_covered_by_rules(held_wildcards, text)

        def only_from_covered_checks(requested) -> bool:
            origins = [(o, s) for r, o, s in resource_origins or () if r == requested]
            return (bool(origins)
                    and all(o in ENGINE_EXECUTED_ORIGINS and text_covered(o, s) for o, s in origins)
                    and requested.covers(requested, protected=protected))

        seen: set[str] = set()
        for requested in resources:
            data = _resources.resource_to_dict(requested)
            if data["kind"] == "specialist":
                continue
            if any(held.covers(requested, protected=protected) for held in held_resources):
                continue
            if only_from_covered_checks(requested):
                continue
            name = _resource_name(data)
            if name in seen:
                continue
            seen.add(name)
            extra.append({**data, "name": name,
                          "reason": f"{name} is not covered by a grant of the parent's handoff"})
        if extra:
            reasons.append(PARENT_NORM_RESOURCE_NOT_IN_HANDOFF)
        held_identities = [list(identity) for identity in held_unresolved]
        norm_texts = _parent_check_texts(norm)
        for item in unresolved:
            is_the_norm = (item.get("origin") in ENGINE_EXECUTED_ORIGINS
                           and (item.get("source") or "").strip() in norm_texts)
            if (is_the_norm or list(item["identity"]) in held_identities
                    or text_covered(item.get("origin") or "", item.get("source") or "")):
                continue
            unresolved_uncovered.append({**item, "needs_user": True})
        if unresolved_uncovered:
            reasons.append(PARENT_NORM_UNRESOLVED_NOT_IN_HANDOFF)
        depth = parent_link.get("depth")
        if not isinstance(depth, int) or isinstance(depth, bool) or depth > max_depth:
            reasons.append(PARENT_NORM_DEPTH_OVER_CAP)
    return {
        "eligible": not reasons, "basis": PARENT_NORM_BASIS,
        "reason": (f"{reasons[0]}: {_PARENT_NORM_REASON_TEXT[reasons[0]]}" if reasons
                   else "inside the norm and grants of the parent stage this session was handed"),
        "reasons": reasons,
        "reason_texts": [f"{r}: {_PARENT_NORM_REASON_TEXT[r]}" for r in reasons],
        "order_changed": False, "extra_resources": extra,
        "unresolved_changed_commands": unresolved_uncovered,
        "thinker_pass": None, "open_effort_fire": False,
        "first_verdict_key": None, "declined_live_optional": [],
    }
