"""Approval, partition and stage-advance subcommands.

Moved verbatim from cli.py; see cli.py for the command table."""
from __future__ import annotations

import datetime as dt
import os
import time
from . import (
    advisor,
    answer_ledger,
    cli_dispatch,
    delivery,
    effort,
    forecast,
    gates,
    mandate as mandate_rules,
    norm_handoff,
    order_approvals,
    plan_resources,
    plugins,
    resources as _resources,
    sub_plan,
    task_accumulator,
    mandate_store,
)
from lib import ask_evidence, config_root
from .cli_order import _no_marked_answer_refusal
from .own_contour import OWN_SESSION_ENV
from .partition import render_section, render_units, verdict
from .directive import Directive
from .dispatch import Runner, venue_settings_digests
from .machine import transition
from .plan import (
    PlanError,
    is_two_sided,
    load_plan_with_digest,
    materialized_grant_entries,
    order_digest,
    entries_grants_sha256,
    stage_above_threshold,
)
from .config import Thresholds
from .state import (
    AGENT_ACTOR,
    CheckVenue,
    PLAN_PRESENTATION_KIND_ESSENCE,
    is_skipped,
    Partition,
    GateRecord,
    Node,
    StageStatus,
    is_settled,
    PartitionUnit,
    PARTITION_UNIT_MODES,
    SessionState,
    Stage,
    estimate_correction_marker,
)
from .store import StateStore
from . import effort_segments
import hashlib
import json
import sys
from pathlib import Path
from .cli_common import (
    _judge_and_refuse,
    _settle_agent_skipped_stages,
    _judge_order_agreement,
    REPO_ROOT,
    _write_plan_snapshot,
    _snapshot_approved_plan,
    _ORDER_EFFORT_SCALES,
    _ledgered_order_key,
    _order_actual,
    _flush_order_effort,
    _autonomy_for,
    _baseline_plan_for_tier,
    _frozen_edge_stages,
    _verdict_survives,
    _apply_refined_stage_fields,
    _sync_venue_from_plan,
    _log_gate,
    _with_advisories,
    _submission_advice,
    _submission_problems,
    _stage_order_context,
    _conditions_securing_required,
    _record_securing_firings,
    _adopt_order_identities,
    _carried_live_stage_blockers,
    _hand_on_after_approval,
    _select_stage_arming,
    _reprice_open_arming,
    _note_user_approved_tiers,
    _close_armings_at_user_approval,
    _open_armings_after_user_approval,
    _settle_at_agent_approval,
    _refresh_priced_stash,
    _switch_window,
    _apply_continuation_at_approval,
    _continuation_at_approval,
    _continuation_blockers,
    _require,
    _second_current_stage_refusal,
    _clear_since_user_decision,
    _enumeration_escape_counts,
    _note_round_release,
    _evaluate_review_trigger,
    _utcnow,
    _effort_now,
)


def _bind_approved_grants(state: SessionState, doc, entries: dict | None = None) -> None:
    """Bind the effective grant set of `doc` to the session at approval: the entries
    materialized once, and the hash of those entries. Dispatch reads the stored entries
    (`_stage_grant_entries`) after re-checking them against the hash; re-deriving them
    there made the grant set depend on the engine code and venue filesystem of the
    moment (#338). None/None when `doc` did not load, so a prior approval's binding is
    never carried over to unrelated bytes."""
    if doc is None:
        state.approved_grants_sha256 = None
        state.approved_grant_entries = None
        return
    if entries is None:
        entries = materialized_grant_entries(doc)
    state.approved_grant_entries = entries
    state.approved_grants_sha256 = entries_grants_sha256(entries)


def _stamp_accepted_plan_digest(state: SessionState, plan_path: str) -> None:
    """Record the sha256 of the ACCEPTED plan bytes on the session.

    Called from the three submission seams' commands and nowhere else, and only past every
    refusal path of the command that stamps — at approve that includes the plan_approval
    gate itself, which sits BELOW the seam — so state.accepted_plan_digest always names
    bytes the session actually took. Best-effort like its neighbours: an unreadable file
    leaves the previous digest in place rather than raising out of a command that has
    already decided to accept."""
    try:
        state.accepted_plan_digest = hashlib.sha256(Path(plan_path).read_bytes()).hexdigest()
    except OSError:
        return


def _refresh_caches_from_plan_path(
    state: SessionState,
    *,
    runner: Runner | None = None,
    advice: list[str] | None = None,
    baseline=None,
    store: StateStore | None = None,
    deterministic_only: bool = False,
) -> list[str]:
    """SUBMISSION SEAM (c). Re-load state.plan_path, validate it at submission grade, and
    — only if it is clean — refresh state.final_check plus each live stage's
    prose/criterion fields from those bytes. Returns the violation list; [] == refreshed.

    The seam's non-refusing channel is an OUT-PARAMETER rather than a second return value:
    the violation list is what this function's caller branches on, and advice must never
    become part of that decision. Pass a list to collect it; pass nothing (every caller
    that has no Directive to hang it on) and the seam behaves exactly as before.

    The seam is here rather than in `cmd_approve` directly because this is already the one
    place that re-reads plan_path at approve time, and a second read would let the two
    disagree. Nothing is mutated when the plan is dirty: the caller refuses with a
    Directive and the session keeps the state it had, so a rejected approve is not also a
    half-applied edit. The refusal must NOT be a raised PlanError — approve is where the
    plan_approval gate is armed, and an exception escaping there strands the session at
    PLAN_READY with no edge back.

    Approve snapshots and hashes plan_path, but the plan-review cycle answers a
    REVISE verdict by editing plan_path IN PLACE at PLAN_READY (deliberately
    plan-mutable — see hook-state-gate.py's PLAN_MUTABLE_NODES), so the copy
    cached at submit-plan can drift from the file approve is about to attest.
    Without this refresh, plan_snapshot_hash matches the edited bytes while
    dispatch/verify-final keep running the stale pre-review cache — the gate
    attests to a plan it never actually executes.

    Mutates each live stage IN PLACE via `_apply_refined_stage_fields`, which
    never touches `outcome` — an unchanged stage's Outcome therefore survives
    with no extra logic. A stage that is not carried (`stage_norm.stage_carried`: its
    full definition changed, or a direct supplier's interface did) is a different
    case: its recorded PASSED outcome no longer attests to the stage's current
    criterion or inputs, so it is reset to PENDING for re-verification. Carry is
    decided for every stage BEFORE `_apply_refined_stage_fields` mutates any —
    comparing after would compare a stage against itself post-copy, which always
    matches and would let a genuinely stale PASSED outcome survive unnoticed.

    An absent plan_path still returns [] — "there is nothing to refresh" is not a
    submission violation, and the plan_approval gate already refuses a session with no
    plan artifact. A plan_path that is set but no longer LOADS is different: it is a
    session whose approve is about to attest to bytes nobody can read, so it is reported
    as a violation rather than swallowed. The old silent return let approve pass on the
    stale pre-edit cache — the very "attests to a plan it never actually executes" failure
    this function's own docstring names."""
    if not state.plan_path:
        return []
    from .plan import PlanError, load_plan as _load
    try:
        refreshed = _load(state.plan_path)
    except (OSError, PlanError) as exc:
        return [f"cannot load the plan at {state.plan_path!r}: {exc}"]
    # `baseline` is the last approved plan: a finished stage's unchanged edge is frozen
    # against it, exactly as at replan, so approve judges the same exemption replan did.
    violations = _submission_problems(refreshed, runner, state.weight_class,
                                      _frozen_edge_stages(state, baseline, refreshed),
                                      state=state, baseline=baseline, plan_path=state.plan_path,
                                      conditions_securing_required=_conditions_securing_required(state),
                                      stage_order=_stage_order_context(state, store=store),
                                      deterministic_only=deterministic_only)
    if violations:
        return violations
    if advice is not None:
        advice.extend(_submission_advice(refreshed, runner, state.weight_class, state.plan_path))
    # Decided for every stage BEFORE any is mutated: a consumer's verdict depends on its
    # suppliers' pre-edit interfaces.
    carried = {rs.index: _verdict_survives(state.stages, refreshed.stages, rs.index)
               for rs in refreshed.stages}
    declined_issues = gates.declined_issue_set(state)
    declined_titles = gates.declined_title_set(state)
    rebuilt: list[Stage] = []
    for rs in refreshed.stages:
        try:
            cur = state.stage(rs.index)
        except KeyError:
            # An in-place edit may renumber or add a stage; the file is the plan, so the
            # session's stage list is rebuilt from it and a stage the file no longer has
            # leaves with it (an orphan SKIPPED stage would carry a decline for work that
            # is no longer there).
            rebuilt.append(rs)
            continue
        unchanged = carried[rs.index]
        _apply_refined_stage_fields(cur, rs)
        # One rule shared with the substantive-replan carry: a changed stage loses its
        # settled status, a declined one included, and is offered again for a fresh choice.
        if not unchanged and cur.outcome.status in (
            StageStatus.PASSED.value, StageStatus.SKIPPED.value,
        ):
            cur.outcome.status = StageStatus.PENDING.value
        rebuilt.append(cur)
    for s in rebuilt:
        s.outcome.declined = is_skipped(s) or (
            not is_settled(s) and gates.is_declined_stage(s, declined_issues, declined_titles))
    state.stages = rebuilt
    state.final_check = refreshed.meta.final_check
    _sync_venue_from_plan(state, refreshed)
    # The digest is NOT stamped here. A clean submission is not yet an accepted plan at this
    # seam: `cmd_approve` still has the plan_approval gate to compose, and a blocked approve
    # must not leave the session naming bytes it refused. The stamp is the caller's, placed
    # past that refusal.
    return []


def _review_cycle_close(state: SessionState) -> None:
    """Approval ends the pre-approval review cycle, its streaks and the fire's bookkeeping."""
    state.review_cycle_open = False
    state.review_cycle_sha = ""
    state.review_cycle_acts = 0
    state.review_cycle_minutes_anchor = None
    state.review_stage_streaks = {}
    state.review_trigger_spent = {}
    state.review_trigger_fire = None


def _skip_optional_problems(
    indices: list[int], doc: "PlanDoc | None", state: SessionState, *, by_agent: bool,
) -> list[str]:
    """Why `approve --skip-optional <indices>` cannot be honoured; [] when it can."""
    if by_agent:
        return ["--skip-optional is the customer's decision and cannot be made with --by agent"]
    if doc is None:
        return ["--skip-optional needs a loadable plan at plan_path"]
    by_index = {s.index: s for s in doc.stages}
    problems: list[str] = []
    for index in indices:
        stage = by_index.get(index)
        if stage is None:
            problems.append(f"stage {index} does not exist")
        elif not stage.optional:
            problems.append(f"stage {index} is not optional (only `optional = true` stages can be declined)")
    if problems:
        return problems
    return _stranded_dependency_problems(doc, state, set(indices))


def _stranded_dependency_problems(
    doc: "PlanDoc", state: SessionState, newly_declined: set[int],
) -> list[str]:
    """Stages that stay live but depend on a declined stage and so could never become ready.

    Declined = `newly_declined` plus every stage the session already holds SKIPPED. Run on
    every approve that has any declined stage, not only on `--skip-optional`: a replan can
    carry a SKIPPED stage forward and add a live optional stage that depends on it."""
    declined = newly_declined | {s.index for s in state.stages if is_skipped(s)}
    problems: list[str] = []
    for stage in doc.stages:
        stranded = sorted(d for d in stage.depends_on if d in declined)
        if stage.index not in declined and stranded:
            problems.append(
                f"stage {stage.index} depends on declined stage(s) {stranded} — decline it too "
                f"or keep them"
            )
    return problems


def _mandate_basis_problems(plan_path, plan_data: bytes | None, approver: str) -> list[str]:
    """Why the `mandate:<id>` approver may not approve the plan at `plan_path`, empty when it may.

    The approval is the mandate's, for one item its running cycle took: `plan_data` -- the bytes
    `cmd_approve` read once and snapshots -- is the item norm re-rendered from the inputs beside
    the plan, the cycle lock is held, the cycle's start event and the item's taken event name this
    plan's issue, directory and worktree, the worktree lies under the cycle's worktree root, the
    cycle's repo is the repo this engine runs from, and the mandate's gate is open. Never raises."""
    inputs_file, item_event, cycle_event = "norm.inputs.json", "item-taken", "cycle-start"
    mandate_id = approver[len(mandate_rules.mandate_approver("")):]
    mandate = mandate_store.load_mandate(mandate_id) if mandate_id else None
    if mandate is None:
        return [f"no mandate {mandate_id!r}"]
    plan = Path(plan_path or "")
    if plan_data is None:
        return [f"the plan and {inputs_file} cannot be read beside it"]
    try:
        plan_text = plan_data.decode("utf-8")
        inputs = json.loads((plan.parent / inputs_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"the plan and {inputs_file} cannot be read beside it"]
    if not isinstance(inputs, dict):
        return [f"{inputs_file} is not an object"]
    held, _pid = mandate_store.probe_cycle(mandate_id)
    if not held:
        return ["no cycle holds the mandate's lock"]
    events = mandate_store.read_events(mandate_id)
    starts = [e for e in events if e.get("event") == cycle_event]
    if not starts:
        return ["the cycle recorded no start"]
    start = starts[-1]
    detail = start.get("detail") or {}
    problems: list[str] = []
    cycle_id = inputs.get("cycle_id")
    if detail.get("cycle_id") != cycle_id:
        problems.append("the inputs name a cycle that is not the running one")
    if not detail.get("repo") or inputs.get("repo") != detail.get("repo"):
        problems.append("the inputs' repo is not the cycle's repo")
    elif os.path.realpath(detail["repo"]) != os.path.realpath(REPO_ROOT):
        problems.append("the cycle's repo is not the repo this engine runs from")
    root = detail.get("worktree_root")
    worktree = inputs.get("worktree")
    try:
        under_root = bool(root) and isinstance(worktree, str) and os.path.commonpath(
            [os.path.normpath(root), os.path.normpath(worktree)]) == os.path.normpath(root) \
            and os.path.normpath(worktree) != os.path.normpath(root)
    except ValueError:
        under_root = False
    if not under_root:
        problems.append("the inputs' worktree is not under the cycle's worktree root")
    taken = [
        e for e in events
        if e.get("event") == item_event
        and (e.get("detail") or {}).get("cycle_id") == cycle_id
        and (e.get("detail") or {}).get("issue") == inputs.get("issue")
        and (e.get("detail") or {}).get("item_dir") == str(plan.parent)
        and (e.get("detail") or {}).get("worktree") == worktree
    ]
    if not taken:
        problems.append("the cycle recorded no item taken for this issue, directory and worktree")
    now = mandate_store.utcnow()
    started_at = mandate_rules.parse_ts(start.get("ts"))
    elapsed = max(0.0, (now - started_at).total_seconds() / 60.0) if started_at else 0.0
    gate_result = mandate_rules.gate(mandate, now, mandate_store.spend_now(mandate_id, now), elapsed)
    return problems + mandate_rules.mandate_approval_problems(plan_text, inputs, mandate, gate_result)


def _parse_partition_units(
    raw_units: list[str], known_indices: set[int]
) -> tuple[list[PartitionUnit], list[str]]:
    """Parse repeatable ``--unit '<mode>|<stages csv>|<title>[|<ref>]'`` specs into
    typed PartitionUnit objects, validating against the loaded plan. Returns
    ``(units, errors)`` — a non-empty ``errors`` list means the caller must reject
    with a failing Directive and record nothing.

    Validation: mode ∈ PARTITION_UNIT_MODES; a non-empty title; ≥1 integer stage
    index; every stage index exists in ``known_indices``; stage sets pairwise
    disjoint across units (a stage belongs to at most one delivery unit — stages
    left uncovered stay on the default single-PR path). ``ref`` is optional and
    org-neutral (tracker key / issue URL / child session id, assigned at
    materialization)."""
    units: list[PartitionUnit] = []
    errors: list[str] = []
    seen_stages: dict[int, int] = {}  # stage index -> owning unit (1-based)
    for pos, spec in enumerate(raw_units, start=1):
        parts = spec.split("|")
        if len(parts) < 3:
            errors.append(
                f"unit {pos}: expected '<mode>|<stages csv>|<title>[|<ref>]', got {spec!r}"
            )
            continue
        mode = parts[0].strip()
        stages_field = parts[1].strip()
        title = parts[2].strip()
        ref = parts[3].strip() if len(parts) >= 4 and parts[3].strip() else None
        if mode not in PARTITION_UNIT_MODES:
            errors.append(
                f"unit {pos}: unknown mode {mode!r} (expected one of {', '.join(PARTITION_UNIT_MODES)})"
            )
        if not title:
            errors.append(f"unit {pos}: empty title")
        stages: list[int] = []
        for tok in [t.strip() for t in stages_field.split(",") if t.strip()]:
            try:
                stages.append(int(tok))
            except ValueError:
                errors.append(f"unit {pos}: non-integer stage index {tok!r}")
        if not stages:
            errors.append(f"unit {pos}: no stage indices given")
        for s in stages:
            if s not in known_indices:
                errors.append(f"unit {pos}: stage index {s} does not exist in the plan")
            elif s in seen_stages:
                errors.append(
                    f"unit {pos}: stage index {s} already assigned to unit {seen_stages[s]} "
                    "(units must be disjoint)"
                )
            else:
                seen_stages[s] = pos
        units.append(PartitionUnit(title=title, stages=stages, mode=mode, ref=ref))
    return units, errors


def _rekey_runtime_grants(state: SessionState, doc) -> None:
    """A runtime grant is keyed by stage INDEX but was granted for a stage IDENTIFIED
    by its title at grant time -- a replan can renumber stages (insert/remove before
    it) without changing what the grant was actually about. Called on every approve
    (fresh snapshot, fresh indices): for each stage index currently holding runtime
    grants, re-key each entry to whichever new-snapshot stage has the SAME title it
    was stamped with. Zero or several matches (title now shared or gone) drops the
    entry with a stderr note rather than guessing."""
    title_to_indices: dict[str, list[int]] = {}
    for s in doc.stages:
        title_to_indices.setdefault(s.title, []).append(s.index)
    rekeyed: dict[str, list[dict]] = {}
    for old_key, entries in state.runtime_grants.items():
        for entry in entries:
            title = entry.get("stage_title")
            matches = title_to_indices.get(title, []) if title else []
            if len(matches) != 1:
                print(
                    f"stage-grants: dropping runtime grant stamped for stage title "
                    f"{title!r} (was stage {old_key}) -- {len(matches)} stages now "
                    "match that title",
                    file=sys.stderr,
                )
                continue
            new_key = str(matches[0])
            rekeyed.setdefault(new_key, []).append(entry)
    state.runtime_grants = rekeyed


def presentation_blockers(state: SessionState, store: StateStore) -> list[str]:
    """Customer checks possible before delivery. Refresh only a scratch copy.
    Final approval reruns these, semantic checks and the delivery gate."""
    from copy import deepcopy
    preview = deepcopy(state)
    blockers = _refresh_caches_from_plan_path(
        preview, baseline=_baseline_plan_for_tier(store, state), deterministic_only=True)
    return (blockers + gates.blockers(preview, "plan_approval")
            + plugins.plugin_gate_blockers(preview, "plan_approval")
            # A protected action is a decision to present, still required at approve.
            + gates.grants_approval_blockers(preview, preview.plan_path))


def _approval_identity(state: SessionState, args, *, replay: bool) -> str | None:
    """Optional compare-and-set on customer approval. Never evidence of consent."""
    expected = getattr(args, "presentation_id", None)
    if expected is None:
        return None
    by = (args.by or "").strip()
    if not by or by.casefold() == AGENT_ACTOR or by.startswith(mandate_rules.MANDATE_BASIS + ":"):
        return "a presentation id can only accompany the customer's own approval"
    receipt = gates._plan_presentation_for(state, PLAN_PRESENTATION_KIND_ESSENCE)
    if receipt is None or delivery.presentation_id(receipt) != expected:
        return "presentation_id changed or missing, check the current essence and decision"
    if receipt.plan_path != state.plan_path:
        return "plan_path changed since presentation"
    try:
        doc, _, digest = load_plan_with_digest(state.plan_path)
    except (OSError, PlanError):
        return "the presented plan is unavailable"
    if digest != receipt.plan_sha256:
        return "plan_sha256 changed since presentation"
    if replay:
        action = next((h for h in reversed(state.history) if h.get("event") == "approve"), {})
        fields = {"by": args.by, "presentation_id": expected,
                  "skip_optional": sorted(set(getattr(args, "skip_optional", None) or []))}
        changed = [key for key, value in fields.items() if action.get(key) != value]
        if not state.approval.passed or state.approval.by != args.by or state.accepted_plan_digest != digest:
            changed.append("current approval")
        if state.approved_grants_sha256 != entries_grants_sha256(materialized_grant_entries(doc)):
            changed.append("grants")
        if gates.order_agreement_blockers(state, doc):
            changed.append("order")
        if changed:
            return "cannot replay approval, changed: " + ", ".join(changed)
    return None


def cmd_approve(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    # plan_presentation_blockers is fail-open on the RECEIPT side (mirrors
    # plan_review_blockers) but fail-CLOSED on the DELIVERY side: approval — the
    # irreversible act — cannot be recorded without proof the plan actually
    # reached the user, even if no live-turn ask ever fired. Admissible only
    # because confirm-delivery is a reachable, audit-logged escape (gates.py's
    # plan_presentation_blockers docstring has the full justification).
    state = _require(store, args.session)
    refusal = norm_handoff.started_refusal(state, "approve")
    if refusal is not None:
        return Directive(False, state.node, "noop", refusal)
    # Node guard: approve is only legal from PLAN_READY. Return a legible directive for
    # other nodes so the caller gets an actionable message instead of an uncaught
    # TransitionError bubbling from the transition table (#339).
    _POST_APPROVAL_NODES: frozenset[str] = frozenset({
        Node.APPROVED.value, Node.PARTITIONED.value, Node.EXECUTING.value,
        Node.VERIFYING.value, Node.RESOLUTION.value, Node.RESOLVED.value,
        Node.DIAGNOSING.value,
    })
    keyed = getattr(args, "presentation_id", None) is not None
    mismatch = _approval_identity(state, args, replay=state.node in _POST_APPROVAL_NODES)
    if mismatch:
        return Directive(False, state.node, "noop", mismatch)
    if state.node in _POST_APPROVAL_NODES:
        if keyed:
            return Directive(True, state.node, "no_action", "this approval is recorded",
                             data={"replayed": True, "presentation_id": args.presentation_id})
        return Directive(
            True, state.node, "no_action",
            f"plan is already approved (node={state.node}); nothing needs approving here",
        )
    if state.node != Node.PLAN_READY.value:
        return Directive(
            False, state.node, "submit_plan",
            f"cannot approve at node={state.node}; submit a plan first",
        )
    # Submission seam (c), BEFORE _log_gate: the coordinator may have edited plan_path in
    # place at plan-mutable PLAN_READY, so the bytes approve is about to attest to have
    # never been through submission validation. Refusing here — as a fix_plan Directive,
    # never a raised PlanError — keeps the gate row out of the log entirely rather than
    # writing a failed plan_approval for a plan that was never really put to the gate; the
    # coordinator fixes the file and re-runs approve from the same node.
    #
    # The whole REFRESH, not only its refusal, now precedes the gate, and that widening is
    # the contract rather than an accident of placement: every plan_approval blocker below
    # — core, plugin, review, presentation — is evaluated against the POST-refresh session,
    # so an in-place PLAN_READY edit can flip a blocker's verdict within a single approve
    # call. That is the intent (the gate must judge the bytes it is about to attest to, not
    # the pre-edit cache); a blocker that must instead see the cache as submitted has no
    # place on this gate. `test_plan_approval_blockers_see_the_refreshed_state` asserts it.
    echo_advice: list[str] = []
    # Entry-point fallback — see cmd_submit_plan's identical comment. cmd_approve is the
    # entry point (_refresh_caches_from_plan_path is a private single-caller helper), so
    # the runner is resolved here and threaded down.
    run = runner if runner is not None else advisor.subprocess_runner
    submission = _refresh_caches_from_plan_path(
        state, runner=run, advice=echo_advice,
        baseline=_baseline_plan_for_tier(store, state), store=store)
    if submission:
        return Directive(False, state.node, "fix_plan",
                         "cannot approve: the plan at plan_path does not meet submission "
                         "requirements (edit it and re-run approve)",
                         data={"problems": submission})
    # The continuation of every live stage is decided again against the approved plan, on the
    # bytes now in plan_path; a self-approval is refused for it only after the act has judged
    # the live segment (A19), see below.
    _continuation = _continuation_at_approval(state)
    # Read plan_path's bytes ONCE and derive `_approved_doc`, the digest stamped
    # below (seam (c)) and the snapshot written near the end of this function from
    # that SAME buffer -- three separate reads of the same file (`load_plan`, then
    # `_stamp_accepted_plan_digest`'s own read, then `_snapshot_approved_plan`'s own
    # read) used to leave a window for a concurrent edit to desynchronize the
    # digest, the snapshot and the doc this approval actually validated.
    _approved_doc = None
    _approved_data: bytes | None = None
    _approved_digest: str | None = None
    if state.plan_path:
        try:
            _approved_doc, _approved_data, _approved_digest = load_plan_with_digest(state.plan_path)
        except (OSError, PlanError):
            _approved_doc = None
    if keyed and (_approved_doc is None or _approved_digest != gates._plan_presentation_for(
            state, PLAN_PRESENTATION_KIND_ESSENCE).plan_sha256):
        return Directive(False, state.node, "noop", "plan_sha256 changed during approval")
    _approved_entries = materialized_grant_entries(_approved_doc) if _approved_doc is not None else None
    skip_optional = sorted(set(getattr(args, "skip_optional", None) or []))
    by_agent = bool(args.by and args.by.strip().casefold() == AGENT_ACTOR)
    if skip_optional:
        skip_problems = _skip_optional_problems(
            skip_optional, _approved_doc, state, by_agent=by_agent)
        if skip_problems:
            return Directive(False, state.node, "fix_plan",
                             "cannot approve: --skip-optional names stages that cannot be "
                             "declined (fix the indices and re-run approve)",
                             data={"problems": skip_problems})
    elif _approved_doc is not None and any(is_skipped(s) for s in state.stages):
        stranded_problems = _stranded_dependency_problems(_approved_doc, state, set())
        if stranded_problems:
            return Directive(False, state.node, "fix_plan",
                             "cannot approve: a live stage depends on a declined (SKIPPED) "
                             "stage and would never become ready (edit the plan and re-run "
                             "approve)",
                             data={"problems": stranded_problems})
    mandate_basis = (args.by or "").strip() \
        if (args.by or "").strip().startswith(mandate_rules.MANDATE_BASIS + ":") else ""
    review_blockers = [] if mandate_basis else gates.plan_review_blockers(state, state.plan_path)
    agreement_blockers = _judge_order_agreement(state, _approved_doc)
    blockers = (
        gates.blockers(state, "plan_approval")
        + agreement_blockers
        + plugins.plugin_gate_blockers(state, "plan_approval")
        + review_blockers
        + gates.protected_grant_blockers(state, state.plan_path)
    )
    if not by_agent and not mandate_basis:
        blockers = (
            blockers
            + gates.plan_presentation_blockers(state, state.plan_path, store=store)
            + gates.grants_approval_blockers(state, state.plan_path, entries=_approved_entries)
        )
    agent_autonomy: dict | None = None
    if not args.by or not args.by.strip():
        blockers = blockers + ["empty approver: --by must name who approved"]
    elif mandate_basis:
        blockers = blockers + [
            f"--by {args.by!r} refused: {problem}"
            for problem in _mandate_basis_problems(state.plan_path, _approved_data, mandate_basis)
        ]
    elif by_agent:
        # A stage the customer declined and that has since changed, been renumbered or
        # re-added (or stopped being optional) is live again; the resource boundary below
        # cannot see that, and `--skip-optional` is refused for the agent, so its approval
        # would dispatch work the customer turned down. Two lines of defence: the decline
        # keyed by the stage's issue, and the marker the stage itself carries. Only a
        # customer approval re-offers the choice.
        revived = sorted(
            {s.index for s in state.stages if s.outcome.declined and not is_skipped(s)}
            | set(gates.declined_live_optional(
                state.stages, gates.declined_issue_set(state), gates.declined_title_set(state)))
        )
        if revived:
            blockers = blockers + [
                f"--by {args.by!r} refused: stage(s) {revived} were declined by the customer "
                "and have changed since -- the customer must choose again (approve by the "
                "customer, with --skip-optional to keep them declined)"
            ]
        # The coordinator approves only inside the boundary the user approved for this
        # order (a ledger entry and an eligible verdict on the CURRENT bytes); it never
        # stamps the ledger, so its approval is never a later boundary.
        # A plan that declares a parent_norm is judged on that basis and needs no ledger.
        _declared_order = _approved_doc.meta.order if _approved_doc is not None else None
        _parent_norm_plan = bool(_declared_order is not None and _declared_order.parent_norm)
        if _approved_doc is not None and (
                _parent_norm_plan or _ledgered_order_key(state) is not None):
            agent_autonomy = _autonomy_for(state, _approved_doc)
        if agent_autonomy is None:
            blockers = blockers + [
                f"--by {args.by!r}: {gates.AUTONOMY_REASON_NO_VERSION} -- approval must be "
                "attributed to the customer"
            ]
        elif not agent_autonomy["eligible"]:
            blockers = blockers + [
                f"--by {args.by!r} refused: outside the approved boundary -- "
                + "; ".join(agent_autonomy.get("reason_texts") or agent_autonomy["reasons"])
            ]
    if by_agent and state.parent_link:
        blockers = blockers + gates.child_approval_blockers(
            state, _load_parent(store, state.parent_link))
    _second_current = _second_current_stage_refusal(state, state.current_stage)
    if _second_current is not None:
        return _second_current
    _identity_order = (
        order_digest(_approved_doc)
        if _approved_doc is not None and _approved_doc.meta.order is not None else None
    )
    if by_agent:
        _fire_refusal = _judge_and_refuse(
            state, store, args, effort_segments.ACT_APPROVE_BY_AGENT, "approve --by agent")
        if _fire_refusal is not None:
            return _fire_refusal
        if _continuation is not None and not _continuation.ok:
            return Directive(False, state.node, "await_user_approval",
                             "cannot approve --by agent: a live stage has no clean continuation in this plan",
                             data={"blockers": _continuation_blockers(_continuation)})
        blockers = blockers + _carried_live_stage_blockers(state, _identity_order)
    _log_gate(state, "plan_approval", blockers, passed=not blockers)
    if blockers:
        fired = _evaluate_review_trigger(state, store, review_blockers)
        if fired is not None:
            return fired
        # `enumeration_escapes` is LEGACY: the history of the retired enumeration gate,
        # reported only from a bag an earlier engine wrote.
        round_release = _note_round_release(state, review_blockers, store)
        return _with_advisories(
            Directive(False, state.node, "fix_plan", "cannot approve", data={
                "blockers": blockers,
                "enumeration_escapes": _enumeration_escape_counts(state, _approved_doc),
                "plan_review_round_release": round_release,
            }),
            echo_advice)
    # Seam (c)'s stamp, past BOTH of this command's refusals — the submission check above and
    # the plan_approval gate. The refresh helper that owns the seam cannot stamp it: it runs
    # before the gate by contract, so a blocked approve would leave the session carrying a
    # digest for bytes it did not approve.
    if _approved_digest is not None:
        # From the SAME buffer _approved_doc was parsed from, not a fresh re-read
        # of state.plan_path (the former `_stamp_accepted_plan_digest(state,
        # state.plan_path)`).
        state.accepted_plan_digest = _approved_digest
    else:
        # The single-buffer read above failed (OSError/PlanError) -- fall back to
        # the legacy best-effort re-read rather than leaving the digest stale.
        _stamp_accepted_plan_digest(state, state.plan_path)
    # Before arm: the effort estimate the window is armed against must not price work the
    # user just declined.
    for skipped_index in skip_optional:
        skipped = state.stage(skipped_index)
        skipped.outcome.status = StageStatus.SKIPPED.value
        skipped.outcome.declined = True
        skipped.outcome.actual = "declined at approval (optional stage)"
    for s in state.stages:
        if not is_skipped(s):
            s.outcome.declined = False
    if by_agent:
        _settle_agent_skipped_stages(state)
    previous = (
        order_approvals.latest_user_approved_record(order_digest(_approved_doc))
        if _approved_doc is not None and _approved_doc.meta.order is not None else None
    )
    if not by_agent and not mandate_basis:
        # The customer's own choice, made again: a stage left live is no longer declined; the
        # issues of stages no longer in the plan stay, so re-adding one is still the
        # customer's call. "Stay" includes the declines this session never saw: they are
        # read from the order's last approval record, or the same act would keep a decline
        # in the session that made it and erase it in any other.
        kept = {s.backlog_issue for s in state.stages if is_skipped(s) and s.backlog_issue}
        offered = {
            s.backlog_issue for s in state.stages
            if s.optional and s.backlog_issue and not is_skipped(s)
        }
        state.declined_issues = sorted(
            (set(state.declined_issues) | set(order_approvals.declined_issues_of(previous)) | kept)
            - offered)
    if skip_optional:
        state.log("skip_optional", by=args.by, stages=skip_optional)
    effort.arm(state, now=_effort_now(store, state))  # opens the effort-divergence window — see effort.py's ARMED-ONLY
    _approved_at = _utcnow()
    _apply_continuation_at_approval(state, _continuation)
    _closed_armings = [] if by_agent else _close_armings_at_user_approval(state, store, args, args.by, _approved_at)
    _adopt_order_identities(state, _identity_order, _approved_at)
    if by_agent:
        _settle_at_agent_approval(state, _approved_at)
        _refresh_priced_stash(state)
    else:
        _note_user_approved_tiers(state)
        _switch_window(state, store, args, args.by, effort_segments.ACT_APPROVE_BY_USER)
        _open_armings_after_user_approval(state, _closed_armings, _approved_at)
    _hand_on_after_approval(
        state, _approved_at,
        effort_segments.ACT_APPROVE_BY_AGENT if by_agent else effort_segments.ACT_APPROVE_BY_USER)
    # Fold this session's review-round counts into the cross-session task accumulator
    # (item B) BEFORE the reset-to-0 below — approval is the reset point, so this is
    # the last moment these session-local counts are readable.
    task_accumulator.add(
        state.task_id, "plan_review_rounds", state.plan_review_rounds,
        session_id=state.session_id, now=_utcnow(),
    )
    task_accumulator.add(
        state.task_id, "code_review_rounds", state.code_review_rounds,
        session_id=state.session_id, now=_utcnow(),
    )
    state.approval = GateRecord("plan_approval", armed=True, passed=True, by=args.by)
    _review_cycle_close(state)
    state.plan_review_rounds = 0
    state.review_release_difficulty_id = None
    # Cleared with the counter, not merely alongside it: the marker is what makes the
    # NEXT post-approval review count as round 1. Left carrying the approved plan's
    # digest, a first replan-time review of that same unedited plan would be read as
    # "already counted" and skipped.
    state.plan_review_counted_digest = ""
    # Reset alongside plan_review_rounds (item A) — approval starts a fresh execution
    # against the newly-approved plan, so friction spent reviewing code under the
    # PRIOR plan version should not count against this one.
    state.code_review_rounds = 0
    # Bind the approved grant set: stage-grants only returns DERIVED grants when a
    # live re-derivation still hashes to this value, so a materialization-layer
    # change after approval can never silently widen what a dispatched stage
    # receives without a fresh approve. None (rather than a stale prior digest) on
    # a plan that failed to load or grants nothing, matching grants_approval_
    # blockers' own fail-open reading of the same two conditions.
    _bind_approved_grants(state, _approved_doc, _approved_entries)
    state.venue_settings_at_approve = venue_settings_digests(state.resolve_check_venue(CheckVenue.DELIVERY.value))
    if _approved_doc is not None:
        _rekey_runtime_grants(state, _approved_doc)
    # Terminal-pass custody: a fresh approval cycle starts with no pass on
    # record for any scope — the same "current approval cycle" boundary
    # plan_review_rounds resets at, immediately above.
    state.plan_review_passes = {}
    state.node = transition(state.node, "approve")
    # Write from the SAME buffer already read above when available, so the
    # snapshot can never describe bytes other than the ones `_approved_doc` was
    # parsed from and `accepted_plan_digest` was just stamped from; only a session
    # whose single-buffer read failed falls back to `_snapshot_approved_plan`'s
    # own best-effort re-read.
    if _approved_data is not None and _approved_digest is not None:
        snap = _write_plan_snapshot(store, state, _approved_data, _approved_digest)
    else:
        snap = _snapshot_approved_plan(store, state)
    if snap:
        state.plan_snapshot_path, state.plan_snapshot_hash = snap
    if agent_autonomy is not None:
        parent_norm_basis = agent_autonomy.get("basis") == gates.PARENT_NORM_BASIS
        ledger_key = None if parent_norm_basis else _ledgered_order_key(state)
        approved = order_approvals.latest_user_approved_record(ledger_key) if ledger_key else None
        frozen = (approved or {}).get("effort_estimate") or {}
        if frozen:
            state.order_effort_frozen = {scale: float(value) for scale, value in frozen.items()}
            effort.rederive(state)
        state.log(
            "approve", by=args.by,
            **({"basis": gates.PARENT_NORM_BASIS} if parent_norm_basis else {}),
            extra_resources=[e["name"] for e in agent_autonomy["extra_resources"]],
            unresolved_changed_commands=[
                c["source"] for c in agent_autonomy["unresolved_changed_commands"]],
            active_overrides=[
                f"{name}={os.environ[name]}"
                for name in ("AGENTCTL_ORDER_APPROVALS_DIR", "AGENTCTL_TOOL_CONTRACTS")
                if os.environ.get(name)
            ],
        )
    elif mandate_basis:
        state.log("approve", by=args.by, basis=mandate_rules.MANDATE_BASIS)
    else:
        receipt = gates._plan_presentation_for(state, PLAN_PRESENTATION_KIND_ESSENCE)
        decision = {}
        if receipt and receipt.plan_path == state.plan_path and receipt.plan_sha256 == _approved_digest:
            decision = {"presentation_id": delivery.presentation_id(receipt),
                        "skip_optional": skip_optional}
        state.log("approve", by=args.by, **decision)
    _record_securing_firings(state, _approved_doc, _utcnow())
    if not mandate_basis:
        _clear_since_user_decision(state, args.by)
    # REQ4: stamp the order-approvals ledger for the CUSTOMER only -- never
    # AGENT_ACTOR (refused above, before this point is ever reached) and
    # never a non-customer --by (a reviewer, a delegate) whose approval does
    # not carry the customer's own authority to pre-grant resources. Gated on
    # a non-empty customer_id: an order-less plan (customer_id == "") can
    # never casefold-match any --by, so this is a no-op for every plan
    # authored before [meta.order] existed.
    by_customer = False
    no_customer_to_match = False
    if _approved_doc is not None:
        order = _approved_doc.meta.order
        customer_id = order.customer_id if order is not None else ""
        no_customer_to_match = not is_two_sided(order)
        by_customer = bool(customer_id and not mandate_basis
                           and args.by.strip().casefold() == customer_id.casefold())
        if by_customer:
            order_key = order_digest(_approved_doc)
            view = plan_resources.compute_boundary_view(
                _approved_doc, order_key,
                branch_resources={
                    int(idx): [_resources.resource_from_dict(d)
                               for d in entry["branch"]["resources"]]
                    for idx, entry in (_approved_entries or {}).items()
                })
            all_resources = view.resources
            all_unresolved = [item["identity"] for item in view.unresolved]
            all_stage_effects: list = []
            for sr in plan_resources.compute_plan_resources(_approved_doc):
                all_stage_effects.extend(e.to_dict() for e in sr.stage_effects)
            armed_estimate = {
                scale: float((state.effort_estimate or {}).get(scale) or 0.0)
                for scale in effort.RATIO_SCALES
            }
            armed_estimate = _agree_figures_and_freeze_task_estimate(state, store, armed_estimate)
            order_approvals.record_approval(
                order_key,
                plan_sha256=_approved_digest or "",
                resources=all_resources,
                unresolved_identities=all_unresolved,
                stage_effects=all_stage_effects,
                by=args.by,
                at=dt.datetime.now(dt.timezone.utc).isoformat(),
                effort_estimate=armed_estimate,
                declined_issues=sorted(state.declined_issues),
                declined_stages=gates.declined_stage_entries(
                    state, order_approvals.declined_stages_of(previous)),
            )
            state.order_effort_frozen = armed_estimate
            actual_now = _order_actual(state, store=store)
            state.order_effort_flushed = {
                scale: actual_now[scale] for scale, _ in _ORDER_EFFORT_SCALES
            }
            state.order_effort_base = {}
        else:
            _flush_order_effort(state, store=store)
    # A mandate approval is the user's standing authority for the item its cycle took (the
    # mandate checks above bound the plan), so it records the approved set a child of the
    # stage is later checked against, as the user's own approval does; the agent's does not.
    _write_stage_approvals(
        state, store, by_agent=by_agent,
        by_user=by_customer or bool(mandate_basis) or (no_customer_to_match and not by_agent))
    store.save(state)
    return _with_advisories(Directive(
        True, state.node, "partition",
        "approved; assess partition (M1–M4) before execution",
    ), echo_advice)


def cmd_partition(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    if state.node != Node.APPROVED.value:
        return Directive(
            False, state.node, "noop",
            f"partition runs after approval, before execution; node={state.node} is not APPROVED",
        )
    known = {s.index for s in state.stages}
    units, unit_errors = _parse_partition_units(getattr(args, "unit", None) or [], known)
    if unit_errors:
        return Directive(
            False, state.node, "fix_units",
            "invalid partition units — nothing recorded", data={"errors": unit_errors},
        )
    m1 = bool(getattr(args, "m1", False))
    m2 = bool(getattr(args, "m2", False))
    m3 = bool(getattr(args, "m3", False))
    m4 = bool(getattr(args, "m4", False))
    m3_severe = bool(getattr(args, "m3_severe", False))
    m4_severe = bool(getattr(args, "m4_severe", False))
    v = verdict(m1, m2, m3, m4, m3_severe, m4_severe)
    state.partition = Partition(
        m1=m1, m2=m2, m3=m3, m4=m4, m3_severe=m3_severe, m4_severe=m4_severe,
        verdict=v, units=units,
    )
    stage_depends = {s.index: s.depends_on for s in state.stages}
    section = render_section(m1, m2, m3, m4, m3_severe, m4_severe, v,
                            units=units, stage_depends=stage_depends)
    state.node = transition(state.node, "partition")
    state.log("partition", verdict=v, m1=m1, m2=m2, m3=m3, m4=m4, units=len(units))
    store.save(state)
    action = "surface_partition" if v in ("recommended", "possible") else "next_stage"
    detail = (
        f"partition verdict: {v}; surface to the user before implementation"
        if v in ("recommended", "possible")
        else f"partition verdict: {v}; ship as one PR — advance to first stage"
    )
    return Directive(
        True, state.node, action, detail,
        data={"verdict": v, "section": section},
    )


def cmd_partition_units(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Record (or re-record) the per-unit delivery routing AFTER the verdict is
    surfaced — the user's structure decision (subtickets vs several PRs vs one)
    arrives once they have seen the M1–M4 verdict. Allowed only at PARTITIONED (just
    after `partition`) or EXECUTING (mid-flight structure change); replaces the whole
    units list with the parsed `--unit` specs and leaves the verdict + node
    untouched.

    Re-recording at EXECUTING replaces the list WITHOUT validating against
    already-PASSED stages — a documented limitation, not a check."""
    state = _require(store, args.session)
    if state.node not in (Node.PARTITIONED.value, Node.EXECUTING.value):
        return Directive(
            False, state.node, "noop",
            "partition-units runs after the partition verdict is surfaced; "
            f"node={state.node} is neither PARTITIONED nor EXECUTING",
        )
    if state.partition is None:
        return Directive(
            False, state.node, "partition",
            "no partition assessment recorded yet — run `partition` first",
        )
    known = {s.index for s in state.stages}
    units, unit_errors = _parse_partition_units(getattr(args, "unit", None) or [], known)
    if unit_errors:
        return Directive(
            False, state.node, "fix_units",
            "invalid partition units — the recorded list is unchanged",
            data={"errors": unit_errors},
        )
    state.partition.units = units
    stage_depends = {s.index: s.depends_on for s in state.stages}
    block = render_units(units, stage_depends)
    state.log("partition_units", units=len(units))
    store.save(state)
    return Directive(
        True, state.node, "continue",
        f"recorded {len(units)} delivery unit(s)",
        data={"units_block": block},
    )


def cmd_next_stage(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    ready = state.ready_stages()
    if not ready:
        # #17: a substantive replan whose stage carry-keys were unchanged (e.g. a
        # control-criterion-only change) carries every PASSED outcome forward, so a
        # re-approval lands the session at PARTITIONED with no PENDING stage left to
        # start — the intended next step (final verification) had no edge from here.
        # Fire it only under the exact guard that makes VERIFYING the faithful node
        # (every stage already PASSED); a genuine dependency problem (a non-ready,
        # non-PASSED stage) must NOT be silently finalized, so it keeps the prior
        # non-ok directive below.
        if state.node == Node.PARTITIONED.value and state.all_stages_settled():
            state.node = transition(state.node, "finalize_partitioned")
            state.log("finalize_partitioned")
            store.save(state)
            return Directive(
                True, state.node, "verify_final",
                "all stages already passed (a replan preserved them); advanced to "
                "final verification — run verify-final",
            )
        return Directive(False, state.node, "verify_final", "no ready stages; run verify-final if all passed")
    stage = ready[0]
    second_current = _second_current_stage_refusal(state, stage.index)
    if second_current is not None:
        return second_current
    if not stage.is_spawn():
        blockers = gates.stage_start_blockers(state, stage, store=store)
        if blockers:
            return Directive(
                False, state.node, "await_user_approval",
                "next-stage refused: " + "; ".join(blockers),
                data={"blockers": blockers})
    # pick the entry edge into EXECUTING from the current node
    if state.node == Node.PARTITIONED.value:
        event = "execute_approved"
    elif state.node == Node.ROUTED.value:
        event = "execute_small"
    elif state.node == Node.VERIFYING.value:
        event = "next_stage"
    elif state.node == Node.EXECUTING.value and state.active_stage() is None:
        # cmd_pop_subplan restores the parent at EXECUTING with no ACTIVE stage
        # (the originating stage was marked PASSED directly, bypassing the
        # record_result "verify" edge) and its own Directive tells the caller
        # to "run next-stage to continue" — so this node must be a legal entry
        # here too, not just VERIFYING. No edge to cross: already EXECUTING.
        event = None
    else:
        return Directive(False, state.node, "blocked", f"cannot start a stage from node={state.node}")
    if event is not None:
        state.node = transition(state.node, event)
    stage.outcome.status = StageStatus.ACTIVE.value
    state.current_stage = stage.index
    _select_stage_arming(state, stage, _utcnow())
    state.log("next_stage", stage=stage.index, executor=stage.actor.executor)
    store.save(state)
    action = "dispatch" if stage.is_spawn() else "execute_in_thread"
    if action == "dispatch":
        # #13: the directive must be unambiguous that `agentctl dispatch` IS the
        # spawn (synchronous, blocking) — a generic detail invited coordinators
        # to spawn manually and then feed dispatch a second, duplicate spawn.
        detail = (
            f"stage {stage.index} active: {stage.title} — spawning "
            f"{stage.actor.executor} now via agentctl dispatch (synchronous, "
            "blocking); do NOT spawn manually with spawn-specialist.py or claude -p"
        )
    else:
        detail = f"stage {stage.index} active: {stage.title}"
    return Directive(
        True, state.node, action, detail,
        data={"stage": stage.index, "executor": stage.actor.executor,
              "expected_result_image": stage.subject.result, **forecast.data(state)},
    )


def _load_parent(store: StateStore, parent_link: dict) -> SessionState | None:
    """The parent session a linked child runs under, or None when it cannot be read."""
    parent_id = (parent_link or {}).get("parent_session")
    if not parent_id:
        return None
    try:
        return store.load(parent_id)
    except Exception:
        return None


def _stage_record(state: SessionState, store: StateStore, stage: Stage):
    try:
        return sub_plan.read(state, stage.index, store)
    except sub_plan.SubPlanError:
        return None


def _approved_set(state: SessionState, store: StateStore, stage: Stage) -> dict | None:
    """The set of resources and permissions an agent may approve this stage's request inside: what
    the user approved for the stage's sub-plan (decided-later), what the parent approved for the
    stage this session runs under (a linked child), or what the user approved for the stage at the
    root. None when no set was approved."""
    entry = sub_plan.approval_entry(state, stage.index)
    if sub_plan.is_decided_later(stage):
        return entry.get("user_subplan_set")
    if state.parent_link:
        parent = _load_parent(store, state.parent_link)
        if parent is None:
            return None
        parent_entry = sub_plan.approval_entry(parent, state.parent_link.get("stage_index"))
        return parent_entry.get("approved") or parent_entry.get("user_subplan_set")
    return entry.get("approved")


def _outside_parent_permissions(state: SessionState, store: StateStore, rows) -> list[str]:
    """Why a linked child's request is not inside the permissions already in force for the parent
    stage it runs under -- the bound of a child whose parent stage recorded no approved set
    (a stage written before approvals were recorded, or one below the size line)."""
    parent = _load_parent(store, state.parent_link)
    if parent is None:
        return ["the parent session cannot be read"]
    index = state.parent_link.get("stage_index")
    try:
        parent.stage(index)
    except KeyError:
        return [f"the parent session has no stage {index}"]
    return cli_dispatch.request_outside_stage_grants(parent, index, rows)


def _agent_approval_outside(state: SessionState, store: StateStore, stage: Stage,
                            rows) -> list[str] | None:
    """What of the request `rows` lies outside the bound the agent's approval of this stage works
    inside: the approved set when there is one, else -- for a linked child -- the permissions in
    force for its parent stage. None where nothing bounds it (a decided-later stage the user has
    not approved a set for, or a root stage with no approved set): the user must approve."""
    approved = _approved_set(state, store, stage)
    if approved is not None:
        return sub_plan.request_within(rows, approved)
    if state.parent_link and not sub_plan.is_decided_later(stage):
        return _outside_parent_permissions(state, store, rows)
    return None


def _figure_scales(figure: dict) -> dict:
    return {effort_segments.SCALE_MINUTES: figure.get("minutes"),
            effort_segments.SCALE_USD: figure.get("usd")}


def _acting_authority(state: SessionState, *, by_user: bool) -> str:
    if by_user:
        return sub_plan.AUTHORITY_USER
    return sub_plan.AUTHORITY_PARENT if state.parent_link else sub_plan.AUTHORITY_AGENT


def _overrun_scales(state: SessionState, stage: Stage, figure: dict, thr: Thresholds,
                    against: dict | None) -> list[str]:
    """The scales on which `figure` for `stage` is past the allowed overrun: against the figure
    the user approved for the stage (`against`, when there is one) and, with the figure in place,
    the composed task estimate against the task estimate the user approved. The one margin is
    `effort_segments.fire_margin`, through `effort.estimate_past_margin`."""
    scales: list[str] = []
    if against:
        scales += effort.estimate_past_margin(_figure_scales(figure), _figure_scales(against), thr)
    copies = sub_plan.copies_of(state)
    copies[stage.index] = {"agreed": True, **figure}
    scales += effort.task_overrun(state, effort.composed_estimate(state, copies, thr)["total"], thr)
    return sorted(set(scales))


def _past_margin_text(state: SessionState, stage: Stage, figure: dict, scales: list[str]) -> str:
    head = (f"stage {stage.index}'s figure {figure['minutes']} min / {figure['usd']} usd is past the "
            f"estimate the user approved by more than the allowed overrun (on {', '.join(scales)})")
    if state.parent_link:
        return f"{head}: it is not applied. {gates.CHILD_ESCALATES_THE_ESTIMATE}"
    marker = estimate_correction_marker(stage.index, figure["minutes"], figure["usd"])
    return (f"{head}: it is held unapplied and the stage stays refused at dispatch until the user "
            f"decides. Put an AskUserQuestion to the user with an option marked {marker} beside an "
            f"unmarked one; once they choose it, run `estimate-correct --stage {stage.index} "
            f"{sub_plan.figure_args(figure)} --basis '<why>' --by <their name>`")


def _first_figure_line(stage: Stage, figure: dict, thr: Thresholds) -> dict:
    """The user line a stage's first agreed figure sets: the figure itself, but for a decided-later
    stage the provisional tier price the user approved with the plan."""
    if not sub_plan.is_decided_later(stage):
        return figure
    provisional = effort.tier_figure(stage, thr)
    return {"minutes": provisional[effort_segments.SCALE_MINUTES],
            "usd": provisional[effort_segments.SCALE_USD]}


def _estimate_changed_text(state: SessionState, stage: Stage, act: str) -> str:
    """Why an agreement of the stage's first figure is refused because its estimate is not the one
    the user was shown, and the way on from the node this session is in: a decided-later stage was
    shown inside its sub-plan, any other stage inside the plan's essence, and a linked child runs
    neither presentation. `act` is the refused verb to run again, when it is not `approve`."""
    head = f"stage {stage.index}'s estimate changed since "
    if state.parent_link:
        return (f"{head}the estimate the user approved: "
                f"{gates.CHILD_ESCALATES_THE_ESTIMATE}")
    if sub_plan.is_decided_later(stage):
        return (f"{head}the sub-plan the user approved: present it again (present-plan --kind "
                f"subplan --stage {stage.index}) and have the user approve-subplan")
    again = f", then run `{act}` again" if act else ""
    return (f"{head}the plan the user was shown: present the plan again (present-plan --kind "
            f"essence) and have the user approve it ({gates.user_plan_approval_way(state)}){again}")


def _agree_first_figure(state: SessionState, stage: Stage, record, *, authority: str,
                        approved_digest: str | None = None, act: str = "") -> tuple[str, str]:
    """Agree the figure of the stage's record as it stands, as the stage's first figure.
    Returns `(outcome, text)`: `agreed`, `kept` (a figure is already agreed: the record guard keeps
    the record equal to it), `held` (past the allowed overrun, kept unapplied for the user),
    `escalate` (the same in a linked child, which cannot ask the user; the figure is held in the
    child's copy too, flagged, so the dispatch gate refuses the stage), or `refused` (no estimate
    with a basis, or one that is not the estimate the approved request carried).

    The user's own act (`AUTHORITY_USER`) is not measured against the allowed overrun: it is the
    decision the margin routes to. The figure the user line takes is the first agreed figure, but
    for a decided-later stage the provisional tier price approved with the plan: only a decision
    the user takes on a held figure (`estimate-correct --by <user>`) moves it."""
    estimate = record.estimate if record is not None else None
    if estimate is None or not estimate.basis.strip():
        return "refused", (f"stage {stage.index}'s request carries no estimate with a basis: the "
                           f"executor sets its figure and what it rests on in its record before "
                           f"the stage's resources are approved")
    if sub_plan.estimate_copy(state, stage.index).get("agreed"):
        return "kept", ""
    if approved_digest is not None and approved_digest != sub_plan.estimate_digest(estimate):
        return "refused", _estimate_changed_text(state, stage, act)
    thr = Thresholds()
    figure = sub_plan.figure_of(estimate.minutes, estimate.usd)
    decided_later = sub_plan.is_decided_later(stage)
    provisional = effort.tier_figure(stage, thr)
    price = {"minutes": provisional[effort_segments.SCALE_MINUTES],
             "usd": provisional[effort_segments.SCALE_USD]}
    over = _overrun_scales(state, stage, figure, thr, price if decided_later else None)
    if over and authority != sub_plan.AUTHORITY_USER:
        text = _past_margin_text(state, stage, figure, over)
        sub_plan.hold_figure(state, stage.index, minutes=figure["minutes"], usd=figure["usd"],
                             basis=estimate.basis, author=estimate.author, at=time.time(),
                             escalated=bool(state.parent_link))
        return ("escalate" if state.parent_link else "held"), text
    sub_plan.agree_copy(
        state, stage.index, minutes=figure["minutes"], usd=figure["usd"], basis=estimate.basis,
        author=estimate.author, agreer=state.session_id, authority=authority,
        user_approved=_first_figure_line(stage, figure, thr))
    _reprice_open_arming(state, stage)
    return "agreed", ""


def _agree_tier_price(state: SessionState, stage: Stage) -> None:
    """A stage below the size line enters the composed estimate at its size-class tier price,
    agreed by the approval that covers it: no confirmation, basis or method review is asked."""
    copy = sub_plan.estimate_copy(state, stage.index)
    if copy.get("agreed"):
        return
    tier = effort.tier_figure(stage, Thresholds())
    price = {"minutes": tier[effort_segments.SCALE_MINUTES], "usd": tier[effort_segments.SCALE_USD]}
    sub_plan.agree_copy(state, stage.index, **price, basis=sub_plan.TIER_BASIS, author="",
                        agreer=state.session_id, authority=sub_plan.AUTHORITY_TIER,
                        user_approved=price)


def _write_stage_approvals(state: SessionState, store: StateStore, *, by_agent: bool,
                           by_user: bool | None = None) -> None:
    """The parent's approval of the resources and permissions of each stage above the size line,
    written by `approve`: the user's approval writes it for every such stage and sets the
    approved set; the agent's writes it only for a stage whose request lies inside the bound
    (`_agent_approval_outside`), so where no set is on record at the root it writes it only for a
    request that names nothing. A decided-later stage is approved through its sub-plan
    (approve-subplan), not here.

    The figures it agrees carry the authority of whoever acts. `by_user` says the act is the
    user's own (the customer's `approve`, the mandate path, or any non-agent `approve` of a plan
    with no two-sided order, old-form or none, which has no customer side to tell the user
    from); it defaults to every approver but the agent, and `approve` passes it explicitly so a
    non-customer `--by` of a two-sided order agrees as the agent (or the parent) does, inside the
    allowed overrun, even where that order names no customer."""
    thr = Thresholds()
    authority = _acting_authority(state, by_user=(not by_agent) if by_user is None else by_user)
    for stage in state.stages:
        if stage.place is None:
            continue
        if not stage_above_threshold(stage, thr):
            _agree_tier_price(state, stage)
            continue
        record = _stage_record(state, store, stage)
        if sub_plan.is_decided_later(stage):
            _agree_named_figure(state, stage, record, authority)
            continue
        rows = record.resource_request if record else []
        if not by_agent:
            sub_plan.write_parent_approval(state, stage.index, rows)
            _agree_named_figure(state, stage, record, authority)
            continue
        outside = _agent_approval_outside(state, store, stage, rows)
        if outside is None:
            outside = sub_plan.request_within(rows, {})
        if not outside:
            sub_plan.write_parent_approval(state, stage.index, rows, widens_set=False)
            _agree_named_figure(state, stage, record, authority)


def _agree_figures_and_freeze_task_estimate(state: SessionState, store: StateStore,
                                            armed_estimate: dict) -> dict:
    """The user's approval agrees the figures the executors named (no margin: it is the decision
    the margin routes to), and the task estimate they approve is the one composed with those
    figures; each stage's copy records what that estimate holds of it (`frozen_in`). Returns the
    composed task estimate, which the caller freezes."""
    state.order_effort_frozen = armed_estimate
    _write_stage_approvals(state, store, by_agent=False)
    for stage in state.stages:
        sub_plan.clear_frozen_in(state, stage.index)
    composed = effort.freeze_composed(state, sub_plan.copies_of(state))
    for stage_index, contributes in composed["stages"].items():
        if sub_plan.estimate_copy(state, stage_index).get("agreed"):
            sub_plan.mark_frozen_in(state, stage_index, contributes)
    return composed["frozen"]


def _agree_named_figure(state: SessionState, stage: Stage, record, authority: str) -> None:
    """`approve` agrees the figure an executor named with a basis; a stage whose record names none
    (a decided-later stage not planned yet) is left to the act that approves it."""
    if record is None or record.estimate is None or not record.estimate.basis.strip():
        return
    outcome, text = _agree_first_figure(state, stage, record, authority=authority,
                                        approved_digest=sub_plan.shown_estimate(state, stage))
    if outcome in ("held", "escalate", "refused"):
        state.log("estimate_not_agreed", stage=stage.index, outcome=outcome, reason=text)


def cmd_approve_subplan(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """The user's approval of one presented sub-plan, for the sub-plan as it stands now."""
    state = _require(store, args.session)
    by = (args.by or "").strip()
    if not by or by.casefold() == AGENT_ACTOR:
        return Directive(False, state.node, "await_user_approval",
                         "approve-subplan is the user's: --by agent is refused")
    if state.parent_link:
        return Directive(False, state.node, "noop",
                         "approve-subplan is run in the root session the sub-plan was presented "
                         "in, not in a linked child")
    try:
        stage = state.stage(args.stage)
    except KeyError:
        return Directive(False, state.node, "noop", f"no stage {args.stage}")
    try:
        record = sub_plan.read(state, stage.index, store)
    except sub_plan.SubPlanError as exc:
        return Directive(False, state.node, "noop", str(exc))
    if record is None:
        return Directive(False, state.node, "noop", f"stage {stage.index} has no sub-plan on record")
    live = sub_plan.approval_digest(record)
    blockers = gates.subplan_presentation_blockers(state, stage.index, live)
    if blockers:
        return Directive(False, state.node, "await_user_approval", "; ".join(blockers))
    sub_plan.write_user_approval(state, stage.index, record)
    state.log("approve_subplan", stage=stage.index, by=by, digest=live)
    store.save(state)
    return Directive(True, state.node, "next_stage",
                     f"stage {stage.index}'s sub-plan approved by {by}")


def _confirm_reconstruction(state: SessionState, store: StateStore, stage: Stage,
                            given_sha256: str = "") -> Directive:
    """`approve-stage-resources --confirm-reconstruction`: the session that ordered `stage` confirms
    the reconstruction of that order the linked child handed it wrote (`plan --reconstruction`),
    and the confirmation records who confirmed. Without `--reconstruction-sha256` the call only
    reads: it returns the text and its digest and confirms nothing. With one, the confirmation
    binds the text that digest names and is refused when the child's text has changed since (the
    parent confirms what it read, never a later text)."""
    held = [child for child in sub_plan.linked_children(state, store)
            if (child.parent_link or {}).get("stage_index") == stage.index
            and sub_plan.stored_reconstruction(child, stage.index)]
    if not held:
        return Directive(False, state.node, "noop",
                         f"no session linked at stage {stage.index} has recorded a reconstruction "
                         f"of its order: the child states it with `{sub_plan.RECONSTRUCTION_WRITER} "
                         f"<text>` first")
    child = max(held, key=sub_plan.handed_order)
    text = sub_plan.stored_reconstruction(child, stage.index)
    digest = sub_plan.reconstruction_digest(text)
    shown = {"child": child.session_id, "stage": stage.index, "reconstruction": text,
             "reconstruction_sha256": digest}
    confirm = (f"`{sub_plan.CONFIRMATION_WRITER} --stage {stage.index} "
               f"--reconstruction-sha256 {digest}`")
    if not given_sha256:
        return Directive(False, state.node, "noop",
                         f"nothing is confirmed: session {child.session_id} states its reconstruction "
                         f"of stage {stage.index}'s order as\n\n{text}\n\nsha256 {digest}. If it is "
                         f"what the order asks, confirm exactly this text with {confirm}",
                         data=shown)
    if given_sha256.strip().lower() != digest:
        return Directive(False, state.node, "noop",
                         f"the reconstruction of stage {stage.index}'s order no longer has the "
                         f"digest you gave (the child restated it): nothing is confirmed. Its "
                         f"current text is\n\n{text}\n\nsha256 {digest}. Read it, and if it is "
                         f"what the order asks, confirm it with {confirm}",
                         data=shown)
    sub_plan.write_reconstruction_confirmation(state, stage.index, state.session_id, text)
    state.log("reconstruction_confirmed", stage=stage.index, child=child.session_id,
              confirmer=state.session_id)
    store.save(state)
    return Directive(True, state.node, "next_stage",
                     f"the reconstruction of stage {stage.index}'s order, as session {child.session_id} "
                     f"states it (sha256 {digest}), is confirmed by {state.session_id}; the child "
                     f"may submit its method", data=shown)


def cmd_approve_stage_resources(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """The agent's approval of one stage's resources and permissions, inside the set the user (or
    the parent) approved. It asks no method question: only whether the request lies in the set."""
    state = _require(store, args.session)
    own = os.environ.get(OWN_SESSION_ENV, "").strip()
    if own and config_root.sanitize_session_id(own) != config_root.sanitize_session_id(state.session_id):
        return Directive(False, state.node, "noop",
                         "approve-stage-resources approves the stages of the calling session's own "
                         "plan: a linked child names its own session through agentctl-own.py and "
                         "never the session that handed it a stage")
    try:
        stage = state.stage(args.stage)
    except KeyError:
        return Directive(False, state.node, "noop",
                         f"stage {args.stage} is not a stage of this session's own plan")
    if stage.place is None or not stage_above_threshold(stage, Thresholds()):
        return Directive(False, state.node, "noop",
                         f"stage {stage.index} is below the size line: it needs no separate approval")
    if getattr(args, "confirm_reconstruction", False):
        return _confirm_reconstruction(state, store, stage,
                                       getattr(args, "reconstruction_sha256", None) or "")
    record = _stage_record(state, store, stage)
    if record is None:
        return Directive(False, state.node, "noop", f"stage {stage.index} has no sub-plan on record")
    if sub_plan.is_decided_later(stage):
        entry = sub_plan.approval_entry(state, stage.index)
        granted = entry.get("user_subplan_request")
        if granted is not None and sub_plan.resource_request_digest(record.resource_request) != granted:
            return Directive(False, state.node, "await_user_approval",
                             f"stage {stage.index}: the user's approval does not cover the live "
                             f"resource request (approve-subplan --by user on the changed sub-plan)")
        problem = sub_plan.subplan_approval_problem(
            entry, record,
            child_way=gates.CHILD_OWN_SUBPLAN_HAS_NO_WAY if state.parent_link else None)
        if problem:
            return Directive(False, state.node, "await_user_approval",
                             f"stage {stage.index} is decided later and {problem}")
    outside = _agent_approval_outside(state, store, stage, record.resource_request)
    if outside is None:
        return Directive(False, state.node, "await_user_approval",
                         f"no resources and permissions were approved for stage {stage.index}: the "
                         f"user approves the plan ({gates.user_plan_approval_way(state)}), or "
                         f"presents the stage's "
                         f"sub-plan (present-plan --kind subplan --stage {stage.index}) and runs "
                         f"`approve-resources --stage {stage.index} --by <their name>`; the agent's "
                         f"approve-stage-resources then works inside that set")
    if outside:
        way = (gates.CHILD_REPORTS_THE_REQUEST if state.parent_link
               else f"the user approves it ({gates.user_plan_approval_way(state)})")
        bound = ("the approved set" if _approved_set(state, store, stage) is not None
                 else "the permissions in force for the parent stage")
        return Directive(False, state.node, "await_user_approval",
                         f"stage {stage.index}'s request is outside {bound}: "
                         + "; ".join(outside) + f" -- {way}", data={"outside": outside})
    outcome, text = _agree_first_figure(
        state, stage, record, authority=_acting_authority(state, by_user=False),
        approved_digest=sub_plan.shown_estimate(state, stage),
        act=f"approve-stage-resources --stage {stage.index}")
    if outcome != "refused":
        sub_plan.write_parent_approval(state, stage.index, record.resource_request, widens_set=False)
    if outcome in ("held", "escalate", "refused"):
        store.save(state)
        return Directive(False, state.node, "await_user_approval", text,
                         data={"estimate": outcome})
    state.log("approve_stage_resources", stage=stage.index)
    store.save(state)
    return Directive(True, state.node, "next_stage",
                     f"stage {stage.index}'s resources and permissions approved inside the set")


def cmd_approve_resources(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """The user's approval of one stage's resources and permissions, for the request as it stands
    now, and the set the agent's `approve-stage-resources` approves later requests inside. It is
    the way on for a stage above the size line whose approval `approve` did not write (a plan
    approved before approvals were recorded, an agent approval that left the stage out), and it
    holds the bar `approve-subplan` holds: the stage's sub-plan, which carries the request, was
    presented to the user for its live digest and the delivery is stamped. A request the user
    widens past the approved set otherwise goes through `replan` and `approve --by user`."""
    state = _require(store, args.session)
    by = (args.by or "").strip()
    if not by or by.casefold() == AGENT_ACTOR:
        return Directive(False, state.node, "await_user_approval",
                         "approve-resources is the user's: --by agent is refused (the agent's "
                         "act is approve-stage-resources, inside the set the user approved)")
    if state.parent_link:
        return Directive(False, state.node, "noop",
                         "approve-resources is run in the root session, not in a linked child")
    try:
        stage = state.stage(args.stage)
    except KeyError:
        return Directive(False, state.node, "noop", f"no stage {args.stage}")
    if stage.place is None or not stage_above_threshold(stage, Thresholds()):
        return Directive(False, state.node, "noop",
                         f"stage {stage.index} is below the size line: it needs no separate approval")
    if sub_plan.is_decided_later(stage):
        return Directive(False, state.node, "await_user_approval",
                         f"stage {stage.index} is decided later: the user approves its sub-plan "
                         f"(present-plan --kind subplan --stage {stage.index}, then approve-subplan)")
    record = _stage_record(state, store, stage)
    if record is None:
        return Directive(False, state.node, "noop",
                         f"stage {stage.index} has no sub-plan on record: record it (push-subplan, "
                         f"or the child's contour) before its resources are approved")
    shown = gates.subplan_presentation_blockers(state, stage.index, sub_plan.approval_digest(record))
    if shown:
        return Directive(False, state.node, "await_user_approval",
                         "; ".join(shown) + f". approve-resources approves the request the user was "
                         f"shown: the plan's own approval ({gates.user_plan_approval_way(state)}) is the "
                         f"other way on")
    outcome, text = _agree_first_figure(state, stage, record, authority=sub_plan.AUTHORITY_USER,
                                        approved_digest=sub_plan.shown_estimate(state, stage),
                                        act=f"approve-resources --stage {stage.index} --by {by}")
    if outcome != "refused":
        sub_plan.write_parent_approval(state, stage.index, record.resource_request)
    if outcome in ("held", "escalate", "refused"):
        store.save(state)
        return Directive(False, state.node, "await_user_approval", text,
                         data={"estimate": outcome})
    state.log("approve_resources", stage=stage.index, by=by)
    store.save(state)
    return Directive(True, state.node, "next_stage",
                     f"stage {stage.index}'s resources and permissions approved by {by}")


def _correction_answer(state: SessionState, stage: Stage, copy: dict, figure: dict):
    """`(answer time, None)` for the user's answer choosing the marked option of this correction
    that no earlier correction used, given after a figure was held; else `(None, refusal)`. The
    answer ledger is the only evidence: no flag stands in for it."""
    state_file = config_root.resolve_agentctl_state_file(state.session_id)
    if state_file is None:
        return None, "no state file for this session to read the answer ledger beside"
    marker = estimate_correction_marker(stage.index, figure["minutes"], figure["usd"])
    since = float((copy.get("held") or {}).get("at") or 0.0)
    used = set(sub_plan.consumed_answers(state, stage.index))
    ledger_read = answer_ledger.read(state_file)
    for record in ledger_read.records:
        if (record.at >= since and record.at not in used
                and ask_evidence.chose_marked_option(record.tool_input(), record.answers, marker)):
            return record.at, None
    return None, _no_marked_answer_refusal(
        f"deciding the correction of stage {stage.index}", marker, ledger_read, since)


def cmd_estimate_correct(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Correct the agreed estimate of a stage the acting session ordered, or decide a first figure
    held for the user. The only writer of `estimate.corrections` and of the agreer: both come from
    the acting session, never from the record. Inside the allowed overrun the acting session
    agrees the correction; past it the figure is held for the user (a linked child escalates to its
    parent), and `--by <user>` is admitted only on the user's ledger answer choosing the option
    marked for that very correction, one answer per correction."""
    state = _require(store, args.session)

    def refuse(msg: str, **data) -> Directive:
        return Directive(False, state.node, "noop", msg, data=data or None)

    own = os.environ.get(OWN_SESSION_ENV, "").strip()
    if own and config_root.sanitize_session_id(own) != config_root.sanitize_session_id(state.session_id):
        return refuse("estimate-correct corrects the stages of the calling session's own plan: a "
                      "linked child names its own session through agentctl-own.py")
    try:
        stage = state.stage(args.stage)
    except KeyError:
        return refuse(f"stage {args.stage} is not a stage of this session's own plan: only the "
                      f"session that ordered a stage corrects its estimate")
    if stage.place is None:
        return refuse(f"stage {stage.index} is an old-form stage: it keeps its tier price and has "
                      f"no estimate to correct")
    by = (args.by or "").strip() or AGENT_ACTOR
    by_user = by.casefold() != AGENT_ACTOR
    figure = sub_plan.figure_of(args.minutes, args.usd)
    if not any(v for v in figure.values()):
        return refuse("estimate-correct needs a figure: --minutes and/or --usd, above zero")
    basis = (args.basis or "").strip()
    if not basis:
        return refuse("estimate-correct needs --basis: the reason the figure changes")
    thr = Thresholds()
    copy = sub_plan.estimate_copy(state, stage.index)
    above = stage_above_threshold(stage, thr)
    held = copy.get("held")
    if not copy.get("agreed") and not held:
        return refuse(f"stage {stage.index}'s first figure is not agreed yet: until the stage's "
                      f"resources are approved its executor rewrites the estimate in its own "
                      f"record, and nothing is corrected")
    record = _stage_record(state, store, stage) if above else None
    if above and (record is None or record.estimate is None):
        return refuse(f"stage {stage.index} has no sub-plan record with an estimate: a correction "
                      f"of a stage above the size line rewrites that record's estimate")
    if by_user and state.parent_link:
        return refuse(f"the user's decision is taken in the root session: {gates.CHILD_ESCALATES_THE_ESTIMATE}")
    against = copy.get("user_approved_figure")
    if against is None and sub_plan.is_decided_later(stage):
        provisional = effort.tier_figure(stage, thr)
        against = {"minutes": provisional[effort_segments.SCALE_MINUTES],
                   "usd": provisional[effort_segments.SCALE_USD]}
    over = _overrun_scales(state, stage, figure, thr, against)
    answered_at = None
    if by_user:
        answered_at, why = _correction_answer(state, stage, copy, figure)
        if answered_at is None:
            return refuse(why)
    elif over:
        text = _past_margin_text(state, stage, figure, over)
        if state.parent_link:
            return refuse(text)
        sub_plan.hold_figure(state, stage.index, minutes=figure["minutes"], usd=figure["usd"],
                             basis=basis, author=state.session_id, at=time.time())
        store.save(state)
        return Directive(False, state.node, "await_user_approval", text, data={"estimate": "held"})
    authority = _acting_authority(state, by_user=by_user)
    author = state.session_id
    if copy.get("agreed"):
        sub_plan.add_correction(state, stage.index, {
            "from": sub_plan.figure_of(copy.get("minutes"), copy.get("usd")), "to": figure,
            "basis": basis, "by": by, "agreer": state.session_id, "authority": authority,
            "at": time.time()})
        user_line = figure if by_user else None
    else:
        first_line = _first_figure_line(stage, figure, thr)
        user_line = figure if by_user else first_line
        author = (record.estimate.author if record is not None and record.estimate is not None
                  else "") or state.session_id
    sub_plan.agree_copy(
        state, stage.index, **figure, basis=basis, author=author,
        agreer=state.session_id, authority=authority, user_approved=user_line)
    if answered_at is not None:
        sub_plan.consume_answer(state, stage.index, answered_at)
    if above:
        sub_plan.mirror_into_record(
            state, stage.index, store, minutes=figure["minutes"], usd=figure["usd"], basis=basis,
            who=state.session_id,
            corrections=sub_plan.estimate_copy(state, stage.index).get("corrections") or [])
    _reprice_open_arming(state, stage)
    state.log("estimate_correct", stage=stage.index, by=by, authority=authority, **{
        k: v for k, v in figure.items() if v is not None})
    store.save(state)
    return Directive(True, state.node, "next_stage",
                     f"stage {stage.index}'s estimate is {figure['minutes']} min / {figure['usd']} usd, "
                     f"agreed by {authority} {state.session_id}")


def register(sub, add):
    sp = add("estimate-correct"); sp.add_argument("--session", required=True)
    sp.add_argument("--stage", type=int, required=True)
    sp.add_argument("--minutes", type=float, default=None)
    sp.add_argument("--usd", type=float, default=None)
    sp.add_argument("--basis", default="", help="the reason the figure changes")
    sp.add_argument("--by", default=AGENT_ACTOR,
                    help="`agent` (default), or the user's name on the user's marked answer")
    sp = add("approve-resources"); sp.add_argument("--session", required=True)
    sp.add_argument("--stage", type=int, required=True); sp.add_argument("--by", required=True)
    sp = add("approve-subplan"); sp.add_argument("--session", required=True)
    sp.add_argument("--stage", type=int, required=True); sp.add_argument("--by", required=True)
    sp = add("approve-stage-resources"); sp.add_argument("--session", required=True)
    sp.add_argument("--stage", type=int, required=True)
    sp.add_argument("--confirm-reconstruction", dest="confirm_reconstruction", action="store_true",
                    help="read the reconstruction of the stage's order the linked child recorded "
                         "(text and sha256; nothing is confirmed), or with --reconstruction-sha256 "
                         "confirm it, instead of approving the stage's resources")
    sp.add_argument("--reconstruction-sha256", dest="reconstruction_sha256", default=None,
                    help="with --confirm-reconstruction: the sha256 of the text you read; the "
                         "confirmation is refused when the child's text no longer has it")
    sp = add("approve"); sp.add_argument("--session", required=True); sp.add_argument("--by", required=True)
    sp.add_argument("--presentation-id", help="bind a customer decision or retry to this exact essence")
    sp.add_argument("--skip-optional", dest="skip_optional", type=int, action="append",
                    default=[], metavar="INDEX",
                    help="decline an `optional = true` stage at approval (repeatable); the "
                         "stage is marked SKIPPED, never dispatched, and counts as settled")
    _UNIT_HELP = ("delivery unit as '<mode>|<stages csv>|<title>[|<ref>]' "
                  "(mode: inline|spawn|subtask); repeatable")
    sp = add("partition"); sp.add_argument("--session", required=True)
    sp.add_argument("--m1", action="store_true"); sp.add_argument("--m2", action="store_true")
    sp.add_argument("--m3", action="store_true"); sp.add_argument("--m4", action="store_true")
    sp.add_argument("--m3-severe", dest="m3_severe", action="store_true")
    sp.add_argument("--m4-severe", dest="m4_severe", action="store_true")
    sp.add_argument("--unit", dest="unit", action="append", default=None, help=_UNIT_HELP)
    sp = add("partition-units"); sp.add_argument("--session", required=True)
    sp.add_argument("--unit", dest="unit", action="append", default=None, help=_UNIT_HELP)
    sp = add("next-stage"); sp.add_argument("--session", required=True)
