"""Plan authoring subcommands: classify, plan rendering and conversion, submit and present.

Moved verbatim from cli.py; see cli.py for the command table."""
from __future__ import annotations

import argparse
import hashlib
import os
import time
from pathlib import Path
from lib import config_root, engine_session_binding, writer_pass
from . import (
    advisor,
    carry_forward,
    delivery,
    gates,
    grant_shadow,
    grounding,
    grounding_gate,
    norm_handoff,
    plugins,
    pane_title,
    plugins_premise,
    runtime_host,
    solved_marker,
    delivery_channel,
    premise,
)
from . import effort_segments
from . import sub_plan
from .cli_common import (
    _book_and_judge, _closing_arming_figures, _effort_return, _effort_return_blockers,
    _figures_instruction, _judge_and_refuse,
)
from .checkrun import format_observations, observe_stage_checks
from .classify import TRACKER_KEY_RE, Signals, classify
from .config import Thresholds
from .directive import Directive
from .dispatch import Runner
from .machine import transition
from .plan import (
    PlanDoc,
    PlanError,
    changed_parts,
    check_venue_warnings,
    grants_sha256,
    load_order_draft,
    load_plan,
    load_plan_with_digest,
    expected_order_anchor_ids,
    order_anchor_ids,
    parse_plan,
    understanding_digest,
    plan_has_any_grants,
    replan_stage_delta,
    verify_command_reachability_blockers,
    cost_tier_floor_advisories,
    final_check_duplicate_warnings,
    verify_command_scope_warnings,
    whole_suite_warnings,
    check_input_suggestions,
    dropped_grants_report,
    stage_above_threshold,
)
from .render import (
    plan_grants_directive,
    plan_render_stage_arg_type,
    plan_summary_text,
    render_plan_grants,
    render_grants_manifest,
    render_subplans,
    subplan_request_text,
)
from .state import (
    Actor,
    AUTHORIZE_REPLAN_MARKER,
    Criterion,
    GateRecord,
    Means,
    Node,
    ORDER_EXEMPT_CHANNEL,
    ORDER_EXEMPT_HOOK,
    ORDER_EXEMPT_HOST,
    ORDER_EXEMPT_LINKED,
    ORDER_EXEMPT_SPAWNED,
    order_agree_marker,
    subplan_marker,
    subplan_receipt_path,
    PLAN_PRESENTATION_ESSENCE_CAP_BYTES,
    PLAN_PRESENTATION_KIND_ESSENCE,
    PLAN_PRESENTATION_KIND_FULL,
    PLAN_PRESENTATION_KIND_ORDER,
    PLAN_PRESENTATION_KIND_REPLAN_DIFF,
    PLAN_PRESENTATION_KIND_SUBPLAN,
    PLAN_PRESENTATION_KINDS,
    PLAN_PRESENTATION_RENDERING_CAP_BYTES,
    PlanPresentation,
    PlanReview,
    plan_review_scope_stage_index,
    resolve_locale,
    SHOW_FULL_PLAN_MARKER,
    Stage,
    Subject,
    WeightClass,
    SessionState,
)
from .store import StateStore
import re
from .cli_common import (
    _plan_file_sha256,
    _read_plan_version_snapshot,
    _write_plan_version_snapshot,
    _flush_order_effort,
    _adopt_parent_difficulty,
    _adopt_norm_handoff,
    _done_criterion_or_handoff,
    _self_approve_detail,
    _agent_review_override,
    _review_baseline,
    _carry_records,
    _log_settled_rows,
    _autonomy_directive_data,
    _sync_venue_from_plan,
    _log_gate,
    _attach_advisories,
    _submission_advice,
    _submission_problems,
    _stage_order_context,
    _conditions_securing_decision,
    _conditions_securing_required,
    _note_securing_outcome,
    _generalizations_block,
    _generalizations_missing,
    _effort_fire_refusal,
    _require,
    _bound_stage_key,
    _present_plan_transcript,
    _review_cycle_arrive,
    _evaluate_review_trigger,
    _cost_rows,
    _ensure_planning_arming,
    _ensure_understanding_arming,
    _refresh_spend,
    _utcnow,
    _order_agreement_refusal,
)
from .cli_order import _order_draft_violations, _planning_estimate_refusal
from .cli_session import closed_child_refusal


def _method_before_reconstruction_blockers(state: SessionState, doc, store: StateStore,
                                           *, act: str = "submit the method") -> list[str]:
    """The refusal of a linked child's method (the means, method or procedure its sub-plan record
    states) for a stage above the size line while the reconstruction of the order handed to it
    is unrecorded or not confirmed by the session that ordered the stage. A pushed frame, a plan
    without a record, a stage at or below the line, and a parent that cannot be read are not
    refused here. `act` names what the caller does once the confirmation is there (`submit-plan`
    submits the method; a replan applies a plan that changes what the user approved)."""
    record = doc.meta.sub_plan
    link = state.parent_link or {}
    if (record is None or record.stage <= 0 or state.plan_stack or not link.get("parent_session")
            or not (record.means or record.method or record.procedure)):
        return []
    parent = sub_plan.linked_parent(state, store)
    stage = next((s for s in (parent.stages if parent is not None else ()) if s.index == record.stage),
                 None)
    if stage is None or not stage_above_threshold(stage, Thresholds()):
        return []
    stored = sub_plan.SubPlanRecord.from_dict(
        {"stage": record.stage,
         "reconstruction": sub_plan.stored_reconstruction(state, record.stage),
         "parent_confirmation": sub_plan.parent_confirmation_of(state, record.stage, None, store)})
    if sub_plan.reconstruction_confirmed(stored):
        return []
    if not stored.reconstruction:
        return [f"stage {record.stage} is above the size line and its method is submitted before "
                f"the reconstruction of the order handed to it is recorded: state it first with "
                f"`{sub_plan.RECONSTRUCTION_WRITER} <text>` (what the order asks, in your own words), "
                f"have the session that ordered the stage confirm it, then {act}"]
    return [f"stage {record.stage} is above the size line and the reconstruction of its order is "
            f"not confirmed by the session that ordered it (or was changed after it confirmed): "
            f"that session reads it with `{sub_plan.CONFIRMATION_WRITER} --stage {record.stage}` "
            f"and confirms the text it read with `--reconstruction-sha256 <digest>`; "
            f"{act} after"]


def _loop_self_check(state: SessionState, thresholds: Thresholds) -> dict | None:
    """The ancestor-norm digest a deep child compares its own task against, or None.
    The comparison is perception (is my task a re-framing of an ancestor's?) and stays
    with the agent; the engine only decides *when* to ask and *what* to show."""
    link = state.parent_link
    threshold = thresholds.loop_sensitivity_depth
    if link is None or state.recursion_depth < threshold:
        return None
    return {
        "depth": state.recursion_depth,
        "threshold": threshold,
        "ancestors": [
            {k: entry.get(k) for k in ("session", "stage_index", "title", "done_criterion")}
            for entry in link.get("norm_lineage") or []
        ],
    }


def _register_plan_assumptions(state, doc: "PlanDoc", plan_path: str) -> None:
    """Record each typed `[[meta.assumption]]` as an `assumed` premise
    (`assume-<id>`), stamped against the submitted plan. Upsert by id, so a
    re-submission rewrites the same row instead of adding one; a session without the
    premise bag has nothing to register into (the assumptions are then dropped
    silently). Prose is never parsed. The key is re-stamped on every submission on
    purpose: the plan itself re-declares the assumption each time, so a stage edit
    never stales it the way it stales a premise the user or agent disposed."""
    bag = state.plugins.get("premise")
    if bag is None or not doc.meta.assumptions:
        return
    questions = premise.questions_from_dicts(bag.get("questions", []))
    for a in doc.meta.assumptions:
        qid = f"assume-{a.id}"
        q = premise.Question(
            id=qid, question=a.text, disposition="assumed", basis=a.basis, risk=a.risk,
            target=f"stage:{a.stage}.method" if a.stage else "plan.goal",
            own_research="declared as a typed [[meta.assumption]] in the submitted plan",
        )
        q.disposed_at_key = _bound_stage_key(state, q, plan_path)
        questions = [x for x in questions if x.id != qid] + [q]
    bag["questions"] = premise.questions_to_dicts(questions)


# Kinds superseded by KIND ALONE, ignoring plan_path — see
# _record_plan_presentation's docstring for why replan_diff differs from
# essence/full. An explicit set, not an inline special case, so a future
# kind must choose its supersede key deliberately rather than inherit one
# by falling through an if/else.
_SUPERSEDE_BY_KIND_ALONE = frozenset({PLAN_PRESENTATION_KIND_REPLAN_DIFF, PLAN_PRESENTATION_KIND_ORDER})


def _record_plan_presentation(state: SessionState, presentation: PlanPresentation) -> None:
    """Store a PlanPresentation — SUPERSEDE, not append. Mirrors
    _record_stage_review's replace-then-append idiom: a later presentation
    fully replaces the prior receipt for the same key, so
    gates._plan_presentation_for's last-wins scan never has to choose between
    a stale and a fresh receipt.

    The supersede KEY splits by kind: essence/full supersede on
    (plan_path, kind), unchanged since these kinds always present
    state.plan_path — a session only ever runs one plan at a time, so the
    path component never actually discriminates for them. replan_diff
    (`_SUPERSEDE_BY_KIND_ALONE`) supersedes on kind ALONE: cmd_present_plan
    resolves its target from `--plan`, which varies across replan attempts
    against different candidate plan files, so keying on plan_path would let
    a receipt for a path the session has since moved off linger forever
    (unbounded rendering_text growth, and a stale entry surviving in
    last-wins scans across paths) instead of being replaced the moment a
    fresh diff is presented — only one proposed-diff receipt is ever
    current, and a receipt for an abandoned path is dead by definition."""
    if presentation.kind in _SUPERSEDE_BY_KIND_ALONE:
        state.plan_presentations = [
            p for p in state.plan_presentations if p.kind != presentation.kind
        ]
    else:
        state.plan_presentations = [
            p for p in state.plan_presentations
            if not (p.plan_path == presentation.plan_path and p.kind == presentation.kind)
        ]
    state.plan_presentations.append(presentation)


_PLAN_PRESENTATION_STAGE_ANCHOR_RE = re.compile(r"^\[stage (\d+)\]", re.MULTILINE)


def _plan_presentation_skeleton(stages: list[Stage]) -> str:
    """Deterministic `full`-rendering skeleton: one `[stage N] <title>` anchor
    line per stage, in plan order. present-plan's completeness check parses
    these same anchors back out of a submitted `full` rendering — the
    coordinator fills in the body under each anchor but must not drop or
    renumber one, or the completeness check rejects the rendering."""
    lines = [f"[stage {s.index}] {s.title}" for s in stages]
    return "\n".join(lines) + ("\n" if lines else "")


def _deliver_presentation_via_channel(state: SessionState, presentation, raw: bytes) -> None:
    """With a headless customer channel configured, hand the rendering to it and,
    when it answers, write the `channel` delivery stamp for essence/replan_diff
    (`full` is delivered and logged but backs no gate). No channel: nothing. A sub-plan is not
    handed to the channel, which answers for a whole plan: its stamp comes from
    `confirm-delivery --kind subplan`."""
    if presentation.kind == PLAN_PRESENTATION_KIND_SUBPLAN:
        return
    result = delivery_channel.deliver(presentation.kind, raw)
    if result is None:
        return
    delivery_channel.log_delivery(state, result, plan_sha256=presentation.plan_sha256)
    if not result.answered or presentation.kind == PLAN_PRESENTATION_KIND_FULL:
        return
    state_file = config_root.resolve_agentctl_state_file(state.session_id)
    if state_file is None:
        return
    delivery.write_stamp(state_file, delivery.bound_stamp(
        presentation, verified_ts=time.time(), source=delivery.SOURCE_CHANNEL))


def _read_presented_rendering(args, state: SessionState, kind: str = "") -> tuple[bytes, str, Directive | None]:
    """`(bytes, text, refusal)` of the `--rendering-file` a presentation is stamped for:
    the refusal names a missing, unreadable, over-cap or non-UTF-8 file, in which case
    the first two are empty. The cap is PER KIND: the essence kind (the pointer form
    and its replan-delta shape) is sized from the measured essence shapes
    (PLAN_PRESENTATION_ESSENCE_CAP_BYTES), every other kind keeps the 64 KiB
    rendering cap — two separate thresholds so the pointer form can carry an
    r45e-class plan's mandated lines past 64 KiB while a stage-enumerated `full`
    rendering of the same plan stays refused at its own, unchanged cap."""
    rendering_file = getattr(args, "rendering_file", None)
    if not rendering_file:
        return b"", "", Directive(False, state.node, "noop", "--rendering-file is required")
    try:
        raw = Path(rendering_file).read_bytes()
    except OSError as exc:
        return b"", "", Directive(False, state.node, "noop", f"cannot read rendering file: {exc}")
    cap = (PLAN_PRESENTATION_ESSENCE_CAP_BYTES
           if kind == PLAN_PRESENTATION_KIND_ESSENCE else PLAN_PRESENTATION_RENDERING_CAP_BYTES)
    if len(raw) > cap:
        return b"", "", Directive(
            False, state.node, "noop",
            f"rendering is {len(raw)} bytes, over the "
            f"{cap}-byte cap — trim it, never "
            "truncate silently; the recorded receipt must match what the user saw",
        )
    try:
        return raw, raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return b"", "", Directive(False, state.node, "noop", "rendering file must be UTF-8 text")


_BINDING_RANK = {
    writer_pass.WRITER_OUTPUT: 0,
    writer_pass.POST_WITNESS: 0,
    # A refusal that a transcript holds outranks a transcript that cannot be read.
    **dict.fromkeys(writer_pass.REFUSING_STRENGTHS, 1),
    writer_pass.UNREADABLE: 2,
}


def _present_writer_gate(state: SessionState, text: str, kind: str) -> tuple[dict, Directive | None]:
    """`(writer_gate, refusal)`: the rendering's bytes must be bound to a tech-writer
    witness in this session's transcript or, for a linked child, in the transcript of the
    conversation driving it — the published-text hook's table
    (hook-published-text-writer-gate.py `_decide_text`) minus its content-rule
    judge, which checks ticket-text publication rules, not a plan rendering.
    Run last by every caller, so a rendering refused anyway costs no writer pass. A pass in
    the driving conversation counts only for the bytes it is bound to."""
    writer_gate: dict
    if os.environ.get(writer_pass.OVERRIDE_ENV) == "0":
        writer_gate = {"outcome": "override"}
    else:
        own_path = _present_plan_transcript(state.session_id)
        driving_path = engine_session_binding.driving_transcript_for_session(state.session_id)
        paths = [path for path in (own_path, driving_path) if path is not None]
        if not paths:
            writer_gate = {"outcome": "no_transcript"}
        else:
            bindings = [(path, writer_pass.bind(text, path)) for path in paths]
            # The best verdict decides: a pass in either transcript passes the rendering.
            transcript_path, binding = min(
                bindings, key=lambda pair: _BINDING_RANK.get(pair[1].strength, 2))
            writer_gate = {
                "outcome": "bound", "strength": binding.strength,
                "evidence": binding.evidence, "transcript": str(transcript_path),
            }
            if binding.strength == writer_pass.UNREADABLE:
                writer_gate["outcome"] = "unreadable"
            elif binding.strength in writer_pass.REFUSING_STRENGTHS:
                transcripts = " nor in ".join(str(path) for path in paths)
                return writer_gate, Directive(
                    False, state.node, "noop",
                    f"rendering is not bound to a tech-writer witness in {transcripts}: "
                    f"{binding.strength} in {transcript_path} — run the tech-writer pass on these exact bytes "
                    "(Skill tech-writer, or spawn-specialist.py --kind tech-writer) and "
                    "rewrite the whole rendering file with Write after it — an Edit fragment "
                    f"never binds the whole body; {writer_pass.OVERRIDE_ENV}=0 overrides",
                    data={"writer_gate": {**writer_gate, "outcome": "refused"}},
                )
            elif binding.strength not in (writer_pass.WRITER_OUTPUT, writer_pass.POST_WITNESS):
                writer_gate["outcome"] = "allowed"
    state.log("present_plan_writer_gate", outcome=writer_gate["outcome"], kind=kind)
    return writer_gate, None


def _attach_writer_gate(directive: Directive, writer_gate: dict) -> Directive:
    directive.data["writer_gate"] = writer_gate
    if writer_gate["outcome"] == "override":
        directive.detail = (
            f"writer gate OVERRIDDEN ({writer_pass.OVERRIDE_ENV}=0) — name this to the "
            f"user in the presenting turn. {directive.detail}"
        )
    return directive


def _order_anchor_problems(doc: PlanDoc, text: str) -> tuple[list[str], list[str]]:
    """`(missing, extra)` anchor ids of an order rendering. Every requirement, proposal
    and constraint id must appear in `text` as its own `[R1]` / `[P1]` / `[K1]` anchor
    and no anchor may name anything else, so the user is shown exactly what they are
    asked to agree. An anchor is exactly a match of `\\[[RPK]\\d+\\]`: other bracketed
    text and the text of a markdown link such as `[docs](https://…)` are not anchors."""
    expected = expected_order_anchor_ids(doc.meta.order)
    found = order_anchor_ids(text)
    return sorted(expected - found), sorted(found - expected)


def _draft_is_submitted(state: SessionState, digest: str) -> bool:
    """Whether the draft's current understanding `digest` is the one order-submit checked.
    A one-line comparison kept as its own function so a test can plant a defect here
    (the `order_stale_draft_presented` mutant) and prove the refusal is exercised."""
    return state.order_draft_sha256 == digest


def _order_receipt_understanding(digest: str) -> str | None:
    """The understanding digest to store on an order receipt: `digest` itself. It is
    its own function only so a test can plant the defect of storing nothing (the
    `order_receipt_unbound` mutant); the stored value is what makes the receipt stale
    when the draft moves."""
    return digest


def _bind_presented_estimates(state: SessionState, store: StateStore) -> None:
    """The essence the user approves a plan on shows each stage's estimate with the sub-plans
    block: note the estimate of every stage that has a record as presented, so the agreement of
    its first figure at `approve` is checked against what was shown."""
    for stage in state.stages:
        try:
            record = sub_plan.read(state, stage.index, store)
        except sub_plan.SubPlanError:
            continue
        if record is not None:
            sub_plan.write_presented_estimate(state, stage.index, record.estimate)


def _present_subplan(args, state: SessionState, *, store: StateStore) -> Directive:
    """`present-plan --kind subplan --stage <n>`: stamp a receipt for the recorded sub-plan of one
    stage. The receipt binds the sub-plan's approval digest (so a later edit of the sub-plan
    makes it stale) and the rendering bytes, which must carry the first twelve hex digits of that
    digest as the `[subplan:<stage>:<digest>]` anchor. Records only: the node does not move."""
    stage = getattr(args, "stage", None)
    if stage is None:
        return Directive(False, state.node, "noop", "--stage is required with --kind subplan")
    if getattr(args, "plan", None):
        return Directive(False, state.node, "noop", "--plan is not accepted with --kind subplan")
    try:
        record = sub_plan.read(state, stage, store)
    except sub_plan.SubPlanError as exc:
        return Directive(False, state.node, "noop", f"cannot present the sub-plan of stage {stage}: {exc}")
    if record is None:
        return Directive(False, state.node, "noop",
                         f"stage {stage} has no sub-plan on record to present: record it first")
    digest = sub_plan.approval_digest(record)
    anchor = subplan_marker(stage, digest)
    raw, text, refusal = _read_presented_rendering(args, state)
    if refusal is not None:
        return refusal
    if anchor not in text:
        return Directive(
            False, state.node, "noop",
            f"the rendering does not carry the anchor {anchor} of the sub-plan as it stands; "
            "stamping nothing — add the anchor to it and re-run",
            data={"anchor": anchor})
    request_line = subplan_request_text(record)
    if request_line not in text:
        return Directive(
            False, state.node, "noop",
            f"the rendering does not show the resource and permission request of stage {stage} "
            "as it stands; stamping nothing — paste this line into it verbatim and re-run: "
            + request_line,
            data={"request_line": request_line})
    writer_gate, refusal = _present_writer_gate(state, text, PLAN_PRESENTATION_KIND_SUBPLAN)
    if refusal is not None:
        return refusal
    presentation = PlanPresentation(
        plan_path=subplan_receipt_path(stage),
        kind=PLAN_PRESENTATION_KIND_SUBPLAN,
        plan_sha256=digest,
        rendering_sha256=hashlib.sha256(raw).hexdigest(),
        rendering_text=text,
        presented_ts=time.time(),
        understanding_sha256=digest,
    )
    _record_plan_presentation(state, presentation)
    sub_plan.write_presented_estimate(state, stage, record.estimate)
    state.log("present_plan", plan=presentation.plan_path, kind=PLAN_PRESENTATION_KIND_SUBPLAN,
              rendering_sha256=presentation.rendering_sha256)
    _deliver_presentation_via_channel(state, presentation, raw)
    store.save(state)
    return _attach_writer_gate(Directive(
        True, state.node, "continue",
        f"presentation receipt recorded (kind=subplan, stage {stage}). Next: emit this exact "
        "rendering as the turn's FINAL text message, then ask the user to approve it with an "
        f"AskUserQuestion option whose label carries {anchor}: the delivery hook stamps the "
        "delivery when that rendering has landed (or `confirm-delivery --kind subplan` is the "
        f"escape); the user's approval is `approve-subplan --stage {stage} --by <their name>`",
        data={"rendering_sha256": presentation.rendering_sha256, "subplan_sha256": digest,
              "anchor": anchor},
    ), writer_gate)


def _present_order(args, state: SessionState, *, store: StateStore) -> Directive:
    """`present-plan --kind order`: stamp a receipt for the submitted order draft.

    Needs no plan. The draft shown must be the one order-submit recorded, still
    complete, with a standing review of its current understanding, and the rendering
    must carry every requirement, proposal and constraint id as an anchor. The receipt
    binds the understanding digest as well as the rendering bytes; the delivery hook
    stamps it when the rendering is a turn's final text. Records only — the node does
    not move, and the channel delivery that essence takes is not offered for this kind."""
    if getattr(args, "plan", None):
        return Directive(
            False, state.node, "noop",
            "--plan is not accepted with --kind order: the order draft is the one "
            "order-submit recorded",
        )
    path = state.order_draft_path
    if not path:
        return Directive(False, state.node, "noop",
                         "no order draft to present: order-submit a draft first")
    initial_sha = _plan_file_sha256(path)
    try:
        doc, _ = load_order_draft(path)
    except (OSError, PlanError) as exc:
        return Directive(False, state.node, "noop", f"cannot load order draft: {exc}")
    digest = understanding_digest(doc)
    if not _draft_is_submitted(state, digest):
        return Directive(
            False, state.node, "noop",
            f"the order draft {path} changed since order-submit recorded it "
            f"(understanding {digest[:12]}, submitted {state.order_draft_sha256[:12]}): "
            "order-submit it again and have it reviewed",
        )
    problems = _order_draft_violations(doc, state)
    if problems:
        return Directive(
            False, state.node, "noop",
            f"order draft {path} is no longer fit to put to the user: " + "; ".join(problems),
            data={"problems": problems},
        )
    no_estimate = _planning_estimate_refusal(state, doc)
    if no_estimate is not None:
        return Directive(False, state.node, "noop", f"order draft {path} cannot be presented: {no_estimate}")
    blockers = gates.order_review_blockers(state, path)
    _log_gate(state, "order_review", blockers, passed=not blockers)
    if blockers:
        return Directive(False, state.node, "noop", "cannot present order",
                         data={"blockers": blockers})
    raw, text, refusal = _read_presented_rendering(args, state, PLAN_PRESENTATION_KIND_ORDER)
    if refusal is not None:
        return refusal
    missing, extra = _order_anchor_problems(doc, text)
    if missing or extra:
        found = []
        if missing:
            found.append(f"missing anchors: {missing}")
        if extra:
            found.append(f"unknown anchors: {extra}")
        return Directive(
            False, state.node, "noop",
            "order rendering does not show exactly the order's requirements, proposals and "
            "constraints as [id] anchors (e.g. [R1], [P1], [K1]); stamping nothing — "
            + "; ".join(found),
            data={"missing": missing, "extra": extra},
        )
    sides = gates.order_rendering_problems(state, doc, text)
    if sides:
        return Directive(
            False, state.node, "noop",
            "order rendering does not meet the new-form order's presentation checks; stamping "
            "nothing — " + "; ".join(sides),
            data={"problems": sides},
        )
    writer_gate, refusal = _present_writer_gate(state, text, PLAN_PRESENTATION_KIND_ORDER)
    if refusal is not None:
        return refusal
    if _plan_file_sha256(path) != initial_sha:
        return Directive(False, state.node, "noop",
                         "file changed during presentation checks, re-run present-plan")
    presentation = PlanPresentation(
        plan_path=path,
        kind=PLAN_PRESENTATION_KIND_ORDER,
        plan_sha256=initial_sha,
        rendering_sha256=hashlib.sha256(raw).hexdigest(),
        rendering_text=text,
        presented_ts=time.time(),
        understanding_sha256=_order_receipt_understanding(digest),
    )
    _record_plan_presentation(state, presentation)
    state.log("present_plan", plan=path, kind=PLAN_PRESENTATION_KIND_ORDER,
              plan_sha256=presentation.plan_sha256,
              presentation_id=delivery.presentation_id(presentation),
              rendering_sha256=presentation.rendering_sha256,
              rejection_text=getattr(args, "rejection_text", None))
    store.save(state)
    marker = order_agree_marker(digest)
    figures = _closing_arming_figures(state)
    next_steps = [
        "arm a `sleep 2` background timer now (atomic with deferring the ask)",
        "emit THIS exact rendering as the turn's FINAL text message — zero "
        "tool calls after it",
        "next turn, open directly with the agreement AskUserQuestion (zero preceding "
        f"text) carrying an option whose label or description embeds the literal marker {marker!r}"
        f"{_figures_instruction(figures)}",
    ]
    return _attach_writer_gate(Directive(
        True, state.node, "continue",
        "presentation receipt recorded (kind=order). Next: "
        + " Then, ".join(f"({i}) {step}" for i, step in enumerate(next_steps, 1)),
        data={
            "presentation_id": delivery.presentation_id(presentation),
            "rendering_sha256": presentation.rendering_sha256,
            "understanding_sha256": presentation.understanding_sha256,
            "order_agree_marker": marker,
            "next_steps": next_steps,
            "closing_arming": figures,
        },
    ), writer_gate)


# Pass-through kept as a module attribute so the explicit_host_arms mutant can replace it.
def _arming_host() -> "str | None":
    """The host classify arms against: detected from the environment, never the `--host` flag
    (the flag names a host to bind; it cannot make an unobservable user answer observable)."""
    return runtime_host.detect_host()


def _spawned_child(state: SessionState) -> bool:
    """Whether this process is a spawned specialist, read from the recursion-depth env at
    classify time. Not `state.recursion_depth` or `--recursion-depth`: a caller-supplied
    number must not be able to exempt a session from the gate."""
    try:
        return int(os.environ.get("AGENT_RECURSION_DEPTH") or 0) >= 1
    except ValueError:
        return False


# Pass-through kept as a module attribute so the headless_channel_ignored mutant can replace it.
def _headless_channel() -> bool:
    return delivery_channel.load_command() is not None


def _order_agreement_exemption(state: SessionState) -> str:
    """Why a substantive session is left unarmed for the order-agreement gate, or "" when it
    is armed: the gate needs a user answer the engine can observe, which only an interactive
    claude or opencode host with the answer hook wired, driven by a root session, can supply."""
    if _arming_host() not in (runtime_host.HOST_CLAUDE, runtime_host.HOST_OPENCODE):
        return ORDER_EXEMPT_HOST
    if not gates.answer_hook_registered():
        return ORDER_EXEMPT_HOOK
    if state.parent_link:
        return ORDER_EXEMPT_LINKED
    if _spawned_child(state):
        return ORDER_EXEMPT_SPAWNED
    if _headless_channel():
        return ORDER_EXEMPT_CHANNEL
    return ""


_ROOT_REPORTED_EXEMPTIONS = frozenset({ORDER_EXEMPT_HOST, ORDER_EXEMPT_HOOK, ORDER_EXEMPT_CHANNEL})


def _required_exemption_line(state: SessionState) -> str:
    """The line a root session's essence must carry to say it skipped the order-agreement
    gate, or "" when none is owed: a child, an armed session and one with no recorded
    reason report nothing, and so does a root exempt for a reason it did not choose
    to report."""
    reason = state.order_agreement_exemption
    if reason not in _ROOT_REPORTED_EXEMPTIONS or state.parent_link or _spawned_child(state):
        return ""
    return f"[order-exempt: {reason}]"


def cmd_classify(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    try:
        runtime_host.bind_runtime_host(
            state, getattr(args, "host", None), require=True,
            root_session_id=engine_session_binding.harness_session_id())
    except (runtime_host.HostAmbiguousError, runtime_host.HostConflictError) as exc:
        return Directive(False, state.node, "noop", str(exc))
    refusal = norm_handoff.started_refusal(state, "classify")
    if refusal is not None:
        return Directive(False, state.node, "noop", refusal)
    _adopt_parent_difficulty(state)
    _adopt_norm_handoff(state, store)
    if norm_handoff.started_approved(state):
        store.save(state)
        return Directive(True, state.node, "next_stage", norm_handoff.STARTED_DETAIL)
    thr = Thresholds()
    sig = Signals(
        is_chat=bool(getattr(args, "chat", False)),
        changed_lines=int(getattr(args, "changed_lines", 0) or 0),
        cohesive=not bool(getattr(args, "not_cohesive", False)),
        wall_clock_min=int(getattr(args, "wall_clock_min", 0) or 0),
        tracker_key=getattr(args, "tracker_key", None),
        architectural=bool(getattr(args, "architectural", False)),
        external_effect=bool(getattr(args, "external_effect", False)),
        payload_approved=str(getattr(args, "payload_approved", "") or ""),
        new_dependency=bool(getattr(args, "new_dependency", False)),
        public_api_change=bool(getattr(args, "public_api_change", False)),
    )
    result = classify(sig, thr)
    raw_title = getattr(args, "title", None)
    title, title_problem = ("", "")
    if raw_title is not None:
        title, title_problem = pane_title.normalize_title(raw_title)
    owned, _ = pane_title.owns_pane(pane_title.read_env(), state, None)
    titled = owned and result.weight_class != WeightClass.CHAT.value
    if title_problem or (titled and not title):
        detail = (
            f"classify --title refused: {title_problem}" if title_problem else
            f"classify needs --title '<{pane_title.TITLE_GUIDANCE}>' in a pane-owning session"
        )
        return Directive(False, state.node, "classify", detail)
    if title:
        state.task_title = title
    state.weight_class = result.weight_class
    state.route = result.route
    if sig.tracker_key and TRACKER_KEY_RE.match(sig.tracker_key):
        state.tracker_key = sig.tracker_key
    elif sig.tracker_key and solved_marker.key_shape(sig.tracker_key) == "github":
        # a fully-qualified github ref (owner/repo#N) is not TRACKER_KEY_RE-shaped and so
        # does not force SUBSTANTIVE, but it must still reach cmd_resolve's marker stamp.
        state.tracker_key = sig.tracker_key
    state.deliverable_kind = getattr(args, "deliverable_kind", "") or ""
    state.node = transition(state.node, "classify")
    state.log("classify", weight_class=result.weight_class, route=result.route, reasons=result.reasons)
    _ensure_planning_arming(state, _utcnow())
    if titled:
        # Before the single save below: state.log only reaches disk through it. Fail-open --
        # a failed retitle is logged and never changes the directive.
        pane_title.set_pane_title(
            pane_title.read_env(), title, run=pane_title.RUNNER,
            log=lambda reason: state.log("pane_title_failed", reason=reason),
        )

    if result.weight_class == WeightClass.SMALL_CHANGE.value:
        # carve-out: no plan-approval gate; auto-pass so ROUTED->EXECUTING is legal
        state.approval = GateRecord("plan_approval", armed=True, passed=True, by="small-change-carve-out")
        state.stages = [
            Stage(
                index=1,
                title=state.goal or "small change",
                subject=Subject(
                    material=state.goal or "target",
                    result=state.goal or "change applied",
                ),
                means=Means(means="Edit tool", method="apply the small change in-thread"),
                actor=Actor(executor="in_thread"),
                criterion=Criterion(
                    criterion_type=state.overall_criterion_type,
                    done_criterion=_done_criterion_or_handoff(state) or "change applied and self-checked",
                ),
            )
        ]
        state.assign_stage_uids()
        action, detail = "execute_in_thread", "small change: execute in-thread, then record-result"
    elif result.weight_class == WeightClass.CHAT.value:
        action, detail = "answer_in_thread", "chat: answer directly; terminal at ROUTED"
    else:
        action, detail = "plan", "substantive: route to planner, then submit-plan"

    exemption = ""
    if result.weight_class == WeightClass.SUBSTANTIVE.value:
        plugins.auto_activate_for(state)
        exemption = _order_agreement_exemption(state)
        state.record_order_arming(exemption)
        _ensure_understanding_arming(state, _utcnow())

    store.save(state)
    d = Directive(True, state.node, action, detail, data={"reasons": result.reasons})
    if exemption:
        d.data["order_agreement_exemption"] = exemption
        d.detail += f" | order agreement gate not armed: {exemption}"
        if exemption == ORDER_EXEMPT_HOOK:
            d.detail += " (register it with scripts/install-reminder-hooks.sh)"
    loop_self_check = _loop_self_check(state, thr)
    if loop_self_check is not None:
        d.data["loop_self_check"] = loop_self_check
        d.detail += (
            f" | loop self-check (depth {loop_self_check['depth']} >= "
            f"{loop_self_check['threshold']}): if your task re-frames any ancestor task in "
            "data.loop_self_check.ancestors, end with `LOOP_DETECTED:` naming it instead "
            "of recursing further"
        )
    _attach_advisories(d, "weight_classification",
                       {"goal": state.goal, "weight_class": state.weight_class, "route": state.route},
                       runner, weight_class=state.weight_class,
                       runtime_host_=state.runtime_host or runtime_host.HOST_CLAUDE)
    return d


def cmd_plan(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    refusal = norm_handoff.started_refusal(state, "plan")
    if refusal is not None:
        return Directive(False, state.node, "noop", refusal)
    reconstruction = (getattr(args, "reconstruction", None) or "").strip()
    if reconstruction:
        stage_index = (state.parent_link or {}).get("stage_index")
        if not stage_index or state.plan_stack:
            return Directive(
                False, state.node, "noop",
                "--reconstruction states how this session understood the order it was handed for "
                "a parent stage: this session was linked to none (a frame's in-thread executor "
                "is handed nothing to reconstruct)")
        sub_plan.write_reconstruction(state, stage_index, reconstruction)
        state.log("reconstruction", stage=stage_index,
                  reconstruction_sha256=sub_plan.reconstruction_digest(reconstruction))
        if state.node != Node.ROUTED.value:
            store.save(state)
            return Directive(
                True, state.node, "await_plan",
                f"the reconstruction of stage {stage_index} is recorded; the parent reads it and "
                f"confirms the text it read with `{sub_plan.CONFIRMATION_WRITER} --reconstruction-sha256 "
                f"<digest>`, then `submit-plan` (before the plan is approved) or `replan --plan` "
                f"(once it executes) carries the method")
    state.node = transition(state.node, "plan")
    state.log("plan")
    store.save(state)
    return Directive(True, state.node, "await_plan", "planner working; submit-plan when ready")


def cmd_submit_plan(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    refused = closed_child_refusal(state)
    if refused is not None:
        return refused
    refusal = norm_handoff.started_refusal(state, "submit-plan")
    if refusal is not None:
        return Directive(False, state.node, "noop", refusal)
    _fire_refusal = _judge_and_refuse(state, store, args, effort_segments.ACT_SUBMIT_PLAN, "submit_plan")
    if _fire_refusal is not None:
        return _fire_refusal
    returning_from_planning = _effort_return_blockers(state, "planning")
    if returning_from_planning:
        return Directive(
            False, state.node, "noop",
            "submit-plan of the first plan closes the difficulty a planning fire opened, and it is "
            "not complete yet: " + "; ".join(returning_from_planning) + ". Finish the difficulty "
            "record (declare, investigate, critique), have the user acknowledge the fire with "
            "fire-acknowledge --by <user>, then submit the plan again",
            data={"blockers": returning_from_planning})
    _flush_order_effort(state, store=store)
    plan_path = args.plan
    # #15: a resubmission — the coordinator revised the plan at PLAN_READY (after a
    # thinker `revise` verdict, or the user's own pre-approval edit) and re-runs
    # submit-plan without a reset --force. Distinguished by the source node; drives
    # the `revise_plan` edge (PLAN_READY -> PLAN_READY) instead of `submit_plan`.
    resubmitting = state.node == Node.PLAN_READY.value
    if not plan_path.endswith(".toml"):
        state.log("submit_plan", plan=plan_path, verified=False)
        store.save(state)
        return Directive(
            False, state.node, "fix_plan",
            "plans are TOML-only — rewrite as TOML with typed stages",
            data={"problems": ["plans are TOML-only; rewrite as TOML with typed stages"]},
        )
    # Read plan_path's bytes ONCE and derive doc, the digest stamped below (seam (a))
    # and the plan-version snapshot below from that same buffer, so a concurrent edit
    # between separate reads can't desynchronize accepted_plan_digest from the bytes
    # that were actually parsed and verified.
    doc, _submitted_plan_bytes, _submitted_plan_digest = load_plan_with_digest(plan_path)
    refusal = _order_agreement_refusal(state, plan_path, "fix_plan", "submit plan", doc=doc)
    if refusal is not None:
        return refusal
    _prior_baseline = (*_review_baseline(store, state), state.plan_path) if resubmitting else None
    state.stages = doc.stages
    _sync_venue_from_plan(state, doc)
    state.final_check = doc.meta.final_check
    if not state.goal:
        state.goal = doc.meta.goal
    if not state.overall_done_criterion:
        state.overall_done_criterion = doc.meta.done_criterion
    state.plan_verified = True
    # Submission seam (a): the first entry of these bytes into the session. The session's
    # weight class is passed in so this seam and the reachability gate immediately below
    # arm on the same condition — before, the seam keyed on the plan's own [meta] and the
    # gate on the session's, so a substantive session submitting a plan that simply omits
    # `weight_class` cleared the seam and not the gate.
    # Entry-point fallback (the run=runner-if-not-None-else-advisor.subprocess_runner idiom
    # used at the other advisor call sites): production's cmd_submit_plan is always invoked
    # with runner=None, so without this the judge is unreachable outside tests regardless of
    # advisor.resolve_enabled — which stays the actual kill switch, unaffected by this line.
    # Resolved HERE rather than beside the advice channel below because the seam's own
    # judged refusal (a `conditions` that merely restates depends_on) is part of `problems`,
    # and a refusal cannot be computed after the return that acts on it. The binding itself
    # costs nothing; only a prefilter hit spends a judge call.
    run = runner if runner is not None else advisor.subprocess_runner
    grounding_warnings: list[str] = []
    # The decision is what acceptance stores; the kill switch only suspends it, never rewrites it.
    securing_decision = _conditions_securing_decision(state)
    securing_required = _conditions_securing_required(state)
    problems: list[str] = _submission_problems(
        doc, run, state.weight_class, warnings=grounding_warnings, plan_path=plan_path,
        conditions_securing_required=securing_required,
        stage_order=_stage_order_context(state, store=store))
    if state.weight_class == WeightClass.SUBSTANTIVE.value:
        # Two-directional control: the scope lint (advisory, below) keeps a
        # control from being false-RED; this BLOCKS a control that can never
        # go honestly GREEN because it names a path no stage produces and
        # that does not exist. No legitimate instance -> a blocker, not a warn.
        # The base a path's existence is judged against is the plan's declared absolute
        # venue — repo_root first, as before, delivery_worktree when that is the only
        # one declared. A plan declaring neither is refused above for it
        # (`plan.venue_declaration_blockers`); the process cwd is never the base.
        problems.extend(
            verify_command_reachability_blockers(
                doc.stages, doc.meta.final_check,
                next((v for v in (doc.meta.repo_root, doc.meta.delivery_worktree)
                      if v and os.path.isabs(v)), None),
            )
        )
    problems.extend(_method_before_reconstruction_blockers(state, doc, store))
    _note_securing_outcome(state, problems, securing_required)
    if problems:
        state.plan_verified = False

    state.plan_path = plan_path
    if not state.plan_verified:
        # Stay at PLANNING — do NOT transition or arm the gate. Advancing to
        # PLAN_READY on a failed structure check strands the session there with
        # an armed gate and no recovery edge back (every retry bounced; had to
        # be unstuck by hand via `reset --force`). The agent fixes the plan and
        # re-runs submit-plan in place from PLANNING.
        state.log("submit_plan", plan=plan_path, verified=False)
        store.save(state)
        return Directive(False, state.node, "fix_plan", "plan failed verification", data={"problems": problems})

    # Past the refusal, so these bytes were ACCEPTED — which is the only thing
    # accepted_plan_digest ever records.
    state.accepted_plan_digest = _submitted_plan_digest
    # The session's securing decision is fixed by its first accepted plan; later seams read it.
    state.conditions_securing_required = securing_decision
    # Content-address these accepted bytes as a plan version, independent of the
    # approved-plan snapshot below (that one is taken only at `approve`) -- so the
    # `submit_plan` history event's plan_sha256 always resolves to a stored file, even
    # for a submission never subsequently approved.
    _write_plan_version_snapshot(store, state, _submitted_plan_bytes, _submitted_plan_digest,
                                 plan_path=plan_path)
    _submitted_plan_sha256 = _submitted_plan_digest
    if returning_from_planning is not None:
        _effort_return(state, "first_plan_return")
    else:
        state.node = transition(state.node, "revise_plan" if resubmitting else "submit_plan")
    state.approval = GateRecord("plan_approval", armed=True, passed=False)
    _carry_note = ""
    if resubmitting:
        # The counter (read by gates.plan_review_round_release_active, reset by
        # cmd_approve) advances per resubmission made while a review record STANDS —
        # redrafts of a plan nobody reviewed are not rounds. Read before the staleness
        # clear below, which ends the round. An edit whose records carry onto the new
        # version (`carry_forward`) is not a round: no review is owed again for it.
        _, _submit_carry, _ = _carry_records(
            store, state, plan_path, in_place=True, baseline=_prior_baseline)
        _carry_note = carry_forward.describe(_submit_carry)
        _log_settled_rows(state, plan_path, _submit_carry)
        if _submit_carry["carried"]:
            state.log("review_carried", plan=plan_path, tier=_submit_carry["tier"],
                      records=list(_submit_carry["records"]), owed=list(_submit_carry["owed"]),
                      held=list(_submit_carry["held"]))
        elif state.plan_review is not None or state.plan_stage_reviews:
            state.plan_review_rounds += 1
        # The plan changed, so any recorded thinker review that no longer covers
        # the resubmitted bytes must clear so the plan-review gate re-arms for
        # them. "No longer covers" is decided per review record via the SAME
        # plan.changed_parts a review's own recorded digests feed the coverage
        # gate with — a review recorded before this field existed (empty
        # reviewed_meta_digest/reviewed_stage_keys) compares as "everything
        # moved" against ANY doc, reproducing the old unconditional clear for
        # every legacy record without a special case.
        def _still_covers(pr: PlanReview) -> bool:
            meta_moved, moved = changed_parts(
                doc, {"meta": pr.reviewed_meta_digest, "stages": pr.reviewed_stage_keys})
            if meta_moved:
                return False
            idx = plan_review_scope_stage_index(pr.scope)
            return True if idx is None else idx not in moved

        if state.plan_review is not None and not _still_covers(state.plan_review):
            state.plan_review = None
        state.plan_stage_reviews = {
            scope: pr for scope, pr in state.plan_stage_reviews.items() if _still_covers(pr)
        }
    _register_plan_assumptions(state, doc, plan_path)
    try:
        sub_plan.record_carried_by(state, doc, store)
    except sub_plan.SubPlanError as exc:
        return Directive(False, state.node, "fix_plan", f"the sub-plan's estimate is refused: {exc}",
                         data={"problems": [str(exc)]})
    state.plan_submitted_ts = time.time()
    state.log("submit_plan", plan=plan_path, verified=True, revised=resubmitting,
              plan_sha256=_submitted_plan_sha256)
    submit_event = state.history[-1]
    if not _review_cycle_arrive(state, _submitted_plan_sha256) and resubmitting:
        fired = _evaluate_review_trigger(
            state, store, gates.plan_review_blockers(state, plan_path))
        if fired is not None:
            return fired
    # Persist only typed outcomes on the event for these bytes. No command
    # output enters history. Preflight can show these without running them.
    observations = []
    if state.weight_class == WeightClass.SUBSTANTIVE.value:
        observations = observe_stage_checks(doc.stages, state.resolve_check_venue, runner)
        submit_event["control_checks"] = [
            {"stage": o.stage_index, "positive": o.label, "exit": o.returncode,
             "negative": o.negative_control_label, "negative_exit": o.negative_control_returncode}
            for o in observations]
    store.save(state)
    autonomy = _autonomy_directive_data(state, doc)
    override = _agent_review_override(state)
    directive_data = {"autonomy": autonomy, **({"agent_review_override": override} if override else {})}
    if autonomy["action"] == "self_approve":
        d = Directive(
            True, state.node, "self_approve",
            _self_approve_detail(autonomy, replan=False),
            data=directive_data,
        )
    else:
        d = Directive(
            True, state.node, "await_user_approval",
            "plan ready; HARD GATE — get explicit user approval before approve",
            marker="PLAN-READY", data=directive_data,
        )
    if _carry_note:
        d.data.setdefault("advisories", []).append(_carry_note)
    _attach_advisories(d, "plan_completeness",
                       {"plan_summary": plan_summary_text(doc), "stage_count": len(state.stages),
                        "titles": [s.title for s in state.stages]},
                       runner, weight_class=state.weight_class,
                       runtime_host_=state.runtime_host or runtime_host.HOST_CLAUDE)
    # Deterministic scope lint (experience leaf 2026-06-29) — always runs,
    # independent of the optional LLM advisor above; warn-only, never blocks.
    d.data.setdefault("advisories", []).extend(
        verify_command_scope_warnings(doc.stages, doc.meta.final_check)
    )
    d.data["advisories"].extend(whole_suite_warnings(doc.stages, doc.meta.final_check))
    d.data["advisories"].extend(check_input_suggestions(doc.stages, doc.meta.final_check))
    # Duplicate final_check lint (issue #141) — warn when a final_check command
    # is byte-identical (whitespace-normalized) to a stage verify_command; that
    # pair makes verify-final run the command twice with no intervening state
    # change, doubling resolution wall-clock for zero added coverage.
    d.data.setdefault("advisories", []).extend(
        final_check_duplicate_warnings(doc.stages, doc.meta.final_check)
    )
    # Deterministic check-venue lint (#45) — same warn-only channel; fires
    # only when [meta] delivery_worktree names a venue distinct from repo_root.
    # Two triggers (see check_venue_warnings): a check whose `cd` target
    # contradicts its declared venue, and (schema 24) a bare "delivery"-venue
    # stage in a plan that asserts landing, which will refuse at verify-final.
    d.data.setdefault("advisories", []).extend(
        check_venue_warnings(doc.stages, doc.meta.final_check, doc.meta.repo_root, doc.meta.delivery_worktree)
    )
    d.data.setdefault("advisories", []).extend(grant_shadow.mixed_spelling_advisories(doc))
    dropped = dropped_grants_report(doc)
    if dropped:
        d.data["dropped_grants"] = dropped
        d.data["advisories"].append(
            "dropped grants (derived entries refused by the validator or DR-P; advisory):\n"
            + "\n".join(f"- stage {x['stage']}: {x['entry']} — {x['reason']}" for x in dropped)
        )
    d.data.setdefault("advisories", []).extend(cost_tier_floor_advisories(doc.stages))
    # Submission seam (a)'s advice channel: a stage whose expected_result_image merely
    # restates its own check. Warn-only at all three seams — see submission.submission_advice.
    # Rides the same `run` resolved at the seam above (see its comment for why the fallback
    # exists at all). The `plan_completeness` advisory above is DELIBERATELY left on the raw
    # `runner`, i.e. inert in production, so the two adjacent advisor call sites in this
    # function behave oppositely on purpose: giving it the same fallback would add a second
    # live `claude -p` to every submit, which no stage has sized or measured. Read "is the
    # advisor reachable?" per call site, not by generalizing from either one.
    d.data.setdefault("advisories", []).extend(
        _submission_advice(doc, run, state.weight_class, plan_path)
    )
    if grounding_warnings:
        d.data["advisories"].extend(grounding_warnings)
    d.data.setdefault("advisories", []).extend(format_observations(observations))
    if gates.plan_presentation_active(state):
        # A NUDGE, not the enforcement — the hash-bound gate in gates.
        # plan_presentation_blockers (checked at `approve`) is what actually
        # makes presentation non-skippable. d.ok/d.node/marker stay untouched
        # so a coordinator/test relying on the PLAN-READY contract sees no
        # change; this only adds an advisory string a well-behaved caller reads.
        d.data.setdefault("advisories", []).append(
            "run `present-plan --kind essence` (and `--kind full` if the plan "
            "needs stage-by-stage detail) before requesting approval — "
            "`approve` will refuse without a bound presentation + delivery proof"
        )
    return d


def cmd_plan_grants(args, *, store=None, runner=None) -> Directive:
    """Render the plan's per-stage grant set on demand — a read-only PROJECTION,
    never written to disk, mirroring `cmd_plan_render`'s pattern exactly. `--format
    json` returns a machine-readable per-stage breakdown (declared/derived/dropped,
    each with provenance) plus the plan's `grants_sha256` — the same digest
    `present-plan`/`approve` bind — for a caller that wants to script against it
    rather than read prose.

    A spawn stage whose child settings the spawn would refuse (see
    `grant_shadow`) makes the projection not-ok — one line per problem,
    worded as the spawn-time refusal — while a mixed-spelling advisory only
    adds an `advisory:` line."""
    doc = load_plan(args.plan)
    fmt = getattr(args, "format", "compact") or "compact"
    problems = grant_shadow.plan_grant_shadow_problems(doc)
    advisories = grant_shadow.mixed_spelling_advisories(doc)
    return plan_grants_directive(doc, fmt, problems, advisories)


def cmd_plan_generalizations(args, *, store=None, runner=None) -> Directive:
    try:
        doc = load_plan(args.plan)
    except Exception as exc:
        return Directive(False, "(render)", "noop", f"cannot load plan: {exc}")
    block = _generalizations_block(doc)
    return Directive(True, "(render)", "inspect", block, data={"generalizations_block": block})


def _snapshot_digest(state) -> "str | None":
    """The sha256 of the approved-plan snapshot (`state.plan_snapshot_path`), or
    None when no snapshot exists / it is unreadable — the digest of the plan
    version a replan's delta is rendered against."""
    snap = getattr(state, "plan_snapshot_path", "") or ""
    if not snap or not Path(snap).is_file():
        return None
    digest = _plan_file_sha256(snap)
    return digest or None


def _recorded_superseded(state, plan_sha: str) -> "str | None":
    """The superseded digest a PRIOR essence receipt of this same plan version
    recorded, or None. The delta's grants manifest regenerates from the RECORDED
    digest — never a fresh present-turn read — so a re-present after the live
    baseline moved still reproduces byte-identical manifest bytes."""
    for p in reversed(state.plan_presentations):
        if (p.kind == PLAN_PRESENTATION_KIND_ESSENCE and p.plan_sha256 == plan_sha
                and getattr(p, "superseded_sha256", None)):
            return p.superseded_sha256
    return None


def _load_superseded_doc(store, state, superseded: str):
    """The superseded plan's doc, resolved from its recorded digest: the plan-
    version snapshot store first (every submitted version is content-addressed
    there), then the approved-plan snapshot when it still hashes to the digest.
    None when neither resolves — fail-closed in the caller."""
    data = _read_plan_version_snapshot(store, state, superseded)
    if data is None:
        snap = getattr(state, "plan_snapshot_path", "") or ""
        if snap and Path(snap).is_file() and _plan_file_sha256(snap) == superseded:
            data = Path(snap).read_bytes()
    if data is None:
        return None
    import tomllib

    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None
    return parse_plan(raw, strict=False)


def _replan_delta(store, state, doc, plan_sha: str):
    """The delta context for presenting a replan against a plan already approved
    in this order's boundary, or `(None, None)` on the first presentation of the
    order's plan (no approved baseline, or the baseline IS this plan version —
    never a delta then). The changed set covers the parsed stages and their
    effective grants. Stages receiving additional grants are surfaced
    at pointer granularity through the grants manifest's grants-delta section.
    The superseded digest is a RECORDED input, mirroring the locale pattern:
    reused from the prior essence receipt of this same plan version so the
    manifests regenerate identically at re-present. Returns
    `(delta | None, refusal | None)` — the refusal is fail-closed when the
    superseded version cannot be resolved from its recorded digest."""
    snapshot_sha = _snapshot_digest(state)
    if not snapshot_sha or snapshot_sha == plan_sha:
        return None, None
    superseded = _recorded_superseded(state, plan_sha) or snapshot_sha
    old_doc = _load_superseded_doc(store, state, superseded)
    if old_doc is None:
        return None, Directive(
            False, state.node, "noop",
            f"cannot present this replan as a delta: the superseded plan version "
            f"{superseded[:12]} is not resolvable from its recorded digest (no "
            "plan-version snapshot, and the approved snapshot no longer hashes "
            "to it) — re-submit that version or present with --blocks verbatim",
        )
    return {"superseded": superseded, **replan_stage_delta(old_doc, doc)}, None


def _delta_summary(delta):
    """Give the planner the compact change list before it writes the final prose."""
    return {key: value for key, value in delta.items() if key != "grants_delta"}


def _pointer_form_essence(state, bag, doc, plan_sha, text, locale, delta=None):
    """The pointer-form essence checks: write the four engine-generated blocks as
    hash-bound manifest files under the session's evidence area, require one
    pointer line per manifest plus one floor line per visible stage,
    and regenerate-and-compare every manifest at stamp — a stale or tampered
    file can never be stamped. A replan's DELTA (`delta`, from _replan_delta)
    re-renders the grants manifest with its grants-delta section and requires
    the delta line naming the superseded digest and the unchanged-stage count.
    A preview (text is None) returns the same machine lines without a receipt.
    Returns (manifest bindings, remote head) on success, or a Directive.
    The verbatim checks stay in the caller for `--blocks verbatim` and for
    sessions with the presentation gate off."""
    from . import presentation_manifests

    entries, head = presentation_manifests.compose_manifests(
        state, bag, doc, locale=locale, plan_sha256=plan_sha)
    if delta and delta.get("grants_delta"):
        grants_delta = dict(delta["grants_delta"])
        grants_delta["superseded"] = delta["superseded"]
        for i, entry in enumerate(entries):
            if entry["kind"] == "grants":
                delta_text, head = render_grants_manifest(
                    doc, locale, plan_sha, grants_delta=grants_delta)
                entries[i] = {"kind": "grants", "text": delta_text,
                              "count": entry["count"]}
    floor_lines, register, delta_line = presentation_manifests.presentation_floor(doc, delta)
    if register:
        entries.append(register)
    bindings, problems = presentation_manifests.bind_manifests(
        state.session_id, entries, locale, plan_sha)
    if problems:
        return Directive(False, state.node, "noop",
                         "cannot present essence: " + "; ".join(problems),
                         data={"manifest_problems": problems})
    pointer_lines = [presentation_manifests.pointer_line(
                        b["kind"], b["path"], b["sha256"], b["count"]) for b in bindings]
    required = {"pointer_lines": pointer_lines, "floor_lines": floor_lines,
                "delta_line": delta_line}
    if delta:
        required["replan_delta"] = _delta_summary(delta)
    if text is None:
        return Directive(
            True, state.node, "inspect",
            "Essence lines prepared. No receipt issued. Include the returned lines once in "
            "the reviewed rendering and register it with --rendering-file.",
            data={**required, "plan_sha256": plan_sha, "stage_count": len(doc.stages),
                  "exemption_line": _required_exemption_line(state)},
        )
    rendered = {line.strip() for line in text.splitlines()}
    missing_pointers = [line for line in pointer_lines if line not in rendered]
    missing_floors = [line for line in floor_lines if line not in rendered]
    missing_delta = [delta_line] if delta_line and delta_line not in rendered else []
    supplied = {line for line in rendered if line.startswith(("[stage-floor] ", "[replan-delta] "))}
    stale = supplied.difference(floor_lines, [delta_line])
    if missing_pointers or missing_floors or missing_delta or stale:
        return Directive(
            False, state.node, "noop",
            ("Replace stale stage-floor or replan-delta lines with the returned lines. " if stale else "")
            + ("Summarize only the changed stages, removals and grant changes. "
               "The stages manifest lists all checks. " if delta else "")
            + "Check the manifest pointer lines and per-stage floor lines"
            + (" and the replan-delta line" if delta else "")
            + ". Nothing stamped. Include these missing lines verbatim: "
            + "; ".join(missing_pointers + missing_floors + missing_delta),
            data={**required,
                  "missing_pointer_lines": missing_pointers,
                  "missing_floor_lines": missing_floors,
                  "missing_delta_line": missing_delta},
        )
    return bindings, head


def cmd_present_plan(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Stamp a PlanPresentation receipt: proof the coordinator rendered the plan
    for the user, bound to the exact plan version (plan_sha256) and the exact
    rendered bytes (rendering_sha256). Records the ARTIFACT and its bindings
    only — never a judgement of whether the rendering is a FAITHFUL or GOOD
    summary of the plan (that remains perception, same charter as PlanReview/
    StageReview). Orthogonal to the node graph: never calls transition() and
    never changes state.node — a plan may be presented at any point after it
    exists, independent of where the state machine currently sits.

    `--emit-skeleton` stamps nothing; it only hands back the anchor scaffold a
    `full` rendering must preserve, so the coordinator does not have to
    hand-enumerate stages itself.
    """
    state = _require(store, args.session)
    refused = closed_child_refusal(state)
    if refused is not None:
        return refused
    preview = getattr(args, "emit_lines", False)
    if preview:
        if (args.kind != PLAN_PRESENTATION_KIND_ESSENCE or getattr(args, "emit_skeleton", False)
                or getattr(args, "rendering_file", None) or getattr(args, "blocks", None) == "verbatim"
                or not gates.plan_presentation_active(state)):
            return Directive(False, state.node, "noop",
                             "--emit-lines requires an active pointer essence without "
                             "--rendering-file or --emit-skeleton")
    else:
        _book_and_judge(state, store, args, effort_segments.ACT_PRESENT_PLAN)
    if getattr(args, "kind", None) == PLAN_PRESENTATION_KIND_ORDER:
        return _present_order(args, state, store=store)
    if getattr(args, "kind", None) == PLAN_PRESENTATION_KIND_SUBPLAN:
        return _present_subplan(args, state, store=store)
    if getattr(args, "stage", None) is not None:
        return Directive(False, state.node, "noop", "--stage is only accepted with --kind subplan")
    if not state.plan_path:
        return Directive(False, state.node, "noop", "no plan to present: submit a plan first")

    if getattr(args, "emit_skeleton", False):
        try:
            doc = load_plan(state.plan_path)
        except Exception as exc:
            return Directive(False, state.node, "noop", f"cannot load plan: {exc}")
        skeleton = _plan_presentation_skeleton(doc.stages)
        return Directive(
            True, state.node, "continue",
            "skeleton emitted; fill in each [stage N] section, then present-plan "
            "--kind full --rendering-file <path> with the completed rendering",
            data={"skeleton": skeleton, "stage_count": len(doc.stages)},
        )

    kind = args.kind
    if kind not in PLAN_PRESENTATION_KINDS:
        return Directive(
            False, state.node, "noop",
            f"unknown presentation kind {kind!r}; expected one of {PLAN_PRESENTATION_KINDS}",
        )
    explicit_plan = getattr(args, "plan", None)
    if explicit_plan and kind != PLAN_PRESENTATION_KIND_REPLAN_DIFF:
        # --plan is a degree of freedom only replan_diff needs (the proposed
        # plan is a different file than state.plan_path): widening it to
        # essence/full would let a receipt be stamped for a file the session
        # is not executing, which plan_presentation_blockers never checks for.
        return Directive(
            False, state.node, "noop",
            f"--plan is only accepted with --kind {PLAN_PRESENTATION_KIND_REPLAN_DIFF!r}; "
            f"essence/full always present state.plan_path ({state.plan_path!r})",
        )
    target = explicit_plan or state.plan_path
    initial_sha = _plan_file_sha256(target)
    # The dialogue locale this rendering was made for (unknown/omitted -> "en"),
    # threaded into the pointer-form generators and recorded on the receipt for
    # every kind; pointer_bindings/pointer_head stay empty unless the essence's
    # pointer form below fills them.
    locale = resolve_locale(getattr(args, "locale", None) or "en")
    pointer_bindings: list | None = None
    pointer_head = None
    delta = None
    if kind in (PLAN_PRESENTATION_KIND_ESSENCE, PLAN_PRESENTATION_KIND_REPLAN_DIFF):
        refusal = _order_agreement_refusal(state, target, "noop", f"present {kind}")
        if refusal is not None:
            return refusal
    if kind == PLAN_PRESENTATION_KIND_ESSENCE:
        # essence is the receipt an approval ask is assembled from — gate it on
        # the same plan_review_blockers precondition as approve/replan, so a
        # thinker review must exist BEFORE that receipt can be stamped, not only
        # before the terminal approve. `full` is the detailed on-request view,
        # not the approval trigger, so it stays ungated.
        prblock = gates.plan_review_blockers(state, target)
        _log_gate(state, "plan_review", prblock, passed=not prblock)
        if prblock:
            return Directive(
                False, state.node, "noop", "cannot present essence",
                data={"blockers": prblock},
            )
    elif kind == PLAN_PRESENTATION_KIND_REPLAN_DIFF:
        # A proposed diff must itself have cleared thinker review before it can
        # be shown as the authorization prompt — the same precondition essence
        # pays, over the PROPOSED bytes rather than state.plan_path.
        prblock = gates.plan_review_blockers(state, target)
        _log_gate(state, "plan_review", prblock, passed=not prblock)
        if prblock:
            return Directive(
                False, state.node, "noop", "cannot present replan_diff",
                data={"blockers": prblock},
            )
    if preview:
        text = None
    else:
        raw, text, refusal = _read_presented_rendering(args, state, kind)
        if refusal is not None:
            return refusal

    if kind == PLAN_PRESENTATION_KIND_FULL:
        # Completeness is MECHANIZABLE (every stage anchor present) — enforce it.
        # Whether the prose under each anchor is a faithful summary is
        # perception, not checked here; `essence` has no analogous check at all
        # (free-form by design — a stage-enumerated essence would just be `full`).
        try:
            doc = load_plan(target)
        except Exception as exc:
            return Directive(False, state.node, "noop", f"cannot load plan: {exc}")
        expected = {s.index for s in doc.stages}
        found = {int(m) for m in _PLAN_PRESENTATION_STAGE_ANCHOR_RE.findall(text)}
        missing = sorted(expected - found)
        extra = sorted(found - expected)
        if missing or extra:
            problems = []
            if missing:
                problems.append(f"missing stage anchors: {missing}")
            if extra:
                problems.append(f"unknown stage anchors: {extra}")
            return Directive(
                False, state.node, "noop",
                "full rendering is incomplete; stamping nothing — " + "; ".join(problems),
                data={"missing": missing, "extra": extra},
            )
        # Same containment discipline as the anchor check just above, over a
        # DIFFERENT engine-generated block: a plan that grants anything must
        # show the reader exactly what, in the SAME rendering the approval ask
        # is assembled from (never a later, easy-to-skip detail view).
        if plan_has_any_grants(doc):
            full_grants_block = render_plan_grants(doc, fmt="full")
            if full_grants_block.strip() not in text:
                return Directive(
                    False, state.node, "noop",
                    "full rendering omits the grants block; stamping nothing — "
                    "paste this block into it verbatim and re-run",
                    data={"grants_block": full_grants_block},
                )

    if kind == PLAN_PRESENTATION_KIND_ESSENCE:
        line = _required_exemption_line(state)
        if line and not preview and line not in text:
            return Directive(
                False, state.node, "noop",
                f"essence rendering omits the exemption line {line}; stamping nothing — "
                "this root session skipped the order-agreement gate, so say so in the "
                "essence with that exact line and re-run",
                data={"exemption_line": line},
            )
        # The scope-coverage block must be IN the essence — checked the same
        # mechanical way the `full` branch above checks stage anchors (containment
        # of engine-generated lines, never a read of the essence's own prose).
        # A COURTESY, not the authority: plugins_premise.premise_blockers re-checks
        # it at `approve`. It lives here because the essence is emitted as a turn's
        # FINAL text message, so discovering the omission at `approve` would cost
        # the whole present -> timer -> ask cycle — hence: stamp NOTHING, hand the
        # block back verbatim to paste. Silent when the premise plugin is not armed
        # (no order bag exists, and the gate half is equally silent) or when plan
        # presentation is inactive.
        bag = state.plugins.get("premise")
        # Refuse to stamp a receipt for a plan `approve` would refuse on premise
        # grounds — reverses the #60 "present, then discover at approve"
        # ordering (incident 2026-09-28: an essence was stamped with 12 raised
        # candidates, approve then refused). Runs BEFORE the blocks handling so
        # a premise problem always surfaces as the premise refusal whichever
        # block form the rendering uses, and excludes the essence-coverage
        # half (include_essence_coverage=False): that half compares this
        # receipt against itself, which is circular before it exists —
        # approve's own gating stays unfiltered.
        if bag is not None and gates.plan_presentation_active(state):
            try:
                _premise_blk = plugins_premise.premise_blockers(
                    state, bag, include_essence_coverage=False
                )
            except (OSError, PlanError):
                _premise_blk = []  # surfaced already by the coverage/grants checks above
            if _premise_blk:
                return Directive(
                    False, state.node, "noop",
                    "cannot present essence: premise blockers stand — dispose "
                    "every open question and undispositioned order element, "
                    "same routes `approve` prints — stamping nothing",
                    data={"blockers": _premise_blk},
                )
        # The four engine-generated blocks leave the essence in the pointer form
        # (default): hash-bound manifest files under the session's evidence
        # area, one pointer line each plus one floor line per visible stage, verified
        # regenerate-and-compare at stamp. `--blocks verbatim` keeps today's
        # byte-identical inline containment checks for plans that fit the cap;
        # with the presentation gate off, both modes fall back to the verbatim
        # checks exactly as before.
        blocks_mode = getattr(args, "blocks", None) or "pointer"
        if blocks_mode not in ("pointer", "verbatim"):
            return Directive(
                False, state.node, "noop",
                f"unknown --blocks value {blocks_mode!r}; expected pointer or verbatim",
            )
        try:
            _grants_doc = load_plan(target)
        except (OSError, PlanError) as exc:
            if gates.plan_presentation_active(state):
                return Directive(False, state.node, "noop", f"cannot load plan: {exc}")
            # The inactive gate accepts a text receipt even for a partial plan.
            # There is no parsed grants projection to bind in that case.
            _grants_doc = None
        # The sub-plans block stays inline in both forms: the estimates and requests the user
        # approves live in the engine's records, not in the plan a manifest is named by.
        subplans_block = ""
        if _grants_doc is not None and gates.plan_presentation_active(state):
            unplanned = gates.unplanned_stage_blockers(state, target, store=store)
            if unplanned:
                return Directive(
                    False, state.node, "noop",
                    "cannot present essence: " + "; ".join(unplanned) + "; stamping nothing",
                    data={"blockers": unplanned},
                )
            subplans_block = render_subplans(_grants_doc, state, store).strip()
            if subplans_block and not preview and subplans_block not in text:
                return Directive(
                    False, state.node, "noop",
                    "essence rendering omits the sub-plans, resources and permissions block; "
                    "stamping nothing — paste this block into it verbatim and re-run",
                    data={"subplans_block": subplans_block},
                )
        if blocks_mode == "verbatim" and _grants_doc and gates.plan_presentation_active(state):
            from .presentation_manifests import round_floor
            missing = [line for s in _grants_doc.stages if (line := round_floor(s)) and line not in text]
            if missing:
                return Directive(False, state.node, "noop", "include the approved round limits and stop conditions",
                                 data={"floor_lines": missing})
        if blocks_mode == "pointer" and gates.plan_presentation_active(state):
            delta, delta_refusal = _replan_delta(store, state, _grants_doc, initial_sha)
            if delta_refusal is not None:
                return delta_refusal
            result = _pointer_form_essence(state, bag, _grants_doc, initial_sha, text, locale, delta)
            if preview and _plan_file_sha256(target) != initial_sha:
                return Directive(False, state.node, "noop", "plan changed while preparing essence lines")
            if isinstance(result, Directive):
                if preview and result.ok and subplans_block:
                    result.data["subplans_block"] = subplans_block
                return result
            pointer_bindings, pointer_head = result
        else:
            # The scope-coverage block must be IN the essence — checked the same
            # mechanical way the `full` branch above checks stage anchors (containment
            # of engine-generated lines, never a read of the essence's own prose).
            # A COURTESY, not the authority: plugins_premise.premise_blockers re-checks
            # it at `approve`. It lives here because the essence is emitted as a turn's
            # FINAL text message, so discovering the omission at `approve` would cost
            # the whole present -> timer -> ask cycle — hence: stamp NOTHING, hand the
            # block back verbatim to paste. Silent when the premise plugin is not armed
            # (no order bag exists, and the gate half is equally silent) or when plan
            # presentation is inactive.
            if bag is not None and gates.plan_presentation_active(state):
                block = plugins_premise.coverage_block(state, bag)
                missing = plugins_premise.coverage_block_missing_lines(block, text)
                if missing:
                    return Directive(
                        False, state.node, "noop",
                        "essence rendering omits the scope-coverage block; stamping "
                        "nothing — paste these lines into it verbatim and re-run: "
                        + "; ".join(missing),
                        data={"coverage_block": block, "missing_lines": missing},
                    )
            # Same containment discipline, this time over the COMPACT grants
            # projection — the essence is the approval ask's raw material, so a
            # plan that grants anything must show the reader what, right here,
            # not only in the on-request `full`/`plan-grants` detail view.
            if _grants_doc is not None and plan_has_any_grants(_grants_doc):
                compact_grants_block = render_plan_grants(_grants_doc, fmt="compact")
                if compact_grants_block.strip() not in text:
                    return Directive(
                        False, state.node, "noop",
                        "essence rendering omits the grants block; stamping nothing — "
                        "paste this block into it verbatim and re-run",
                        data={"grants_block": compact_grants_block},
                    )
            if _grants_doc is not None and grounding.is_substantive(_grants_doc):
                generalizations_block = _generalizations_missing(_grants_doc, text)
                if generalizations_block is not None:
                    return Directive(
                        False, state.node, "noop",
                        "essence rendering omits the new-generalizations block; stamping "
                        "nothing — paste this block into it verbatim and re-run",
                        data={"generalizations_block": generalizations_block},
                    )
                if grounding_gate.essence_overrides_problems(_grants_doc, text):
                    return Directive(
                        False, state.node, "noop",
                        "essence rendering omits the grounding-overrides block; stamping "
                        "nothing — paste this block into it verbatim and re-run",
                        data={"overrides_block": grounding_gate.overrides_block(_grants_doc)},
                    )

    # grants_sha256 over whatever doc this branch already loaded (full/essence);
    # replan_diff loads its own, since neither branch above populated one for it.
    # A load failure here leaves the digest None rather than raising — the same
    # fail-closed posture PlanPresentation.grants_sha256 documents, and consistent
    # with essence's own tolerance of a failed `_grants_doc` load above.
    if kind == PLAN_PRESENTATION_KIND_FULL:
        _sha_doc = doc
    elif kind == PLAN_PRESENTATION_KIND_ESSENCE:
        _sha_doc = _grants_doc
    else:
        try:
            _sha_doc = load_plan(target)
        except (OSError, PlanError):
            _sha_doc = None
    presented_grants_sha256 = grants_sha256(_sha_doc) if _sha_doc is not None else None

    writer_gate, refusal = _present_writer_gate(state, text, kind)
    if refusal is not None:
        return refusal

    def _with_writer_gate(directive: Directive) -> Directive:
        return _attach_writer_gate(directive, writer_gate)

    if _plan_file_sha256(target) != initial_sha:
        return Directive(False, state.node, "noop",
                         "file changed during presentation checks, re-run present-plan")
    presentation = PlanPresentation(
        plan_path=target,
        kind=kind,
        plan_sha256=initial_sha,
        rendering_sha256=hashlib.sha256(raw).hexdigest(),
        rendering_text=text,
        presented_ts=time.time(),
        grants_sha256=presented_grants_sha256,
        locale=locale,
        manifests=pointer_bindings,
        remote_head=pointer_head,
        superseded_sha256=delta["superseded"] if delta else None,
    )
    _record_plan_presentation(state, presentation)
    if kind == PLAN_PRESENTATION_KIND_ESSENCE:
        _bind_presented_estimates(state, store)
    protected_decisions = []
    if (kind == PLAN_PRESENTATION_KIND_ESSENCE and state.node == Node.PLAN_READY.value
            and gates.plan_presentation_active(state)
            and os.environ.get("AGENTCTL_DELIVERY_PREFLIGHT") != "0"):
        from .cli_approval import presentation_blockers
        problems = presentation_blockers(state, store)
        protected_decisions = gates.protected_grant_blockers(state, target)
        if _plan_file_sha256(target) != initial_sha:
            problems.append("file changed during approval checks")
        if problems:
            return Directive(False, state.node, "fix_plan",
                             "cannot present essence before approval blockers are resolved",
                             data={"blockers": problems, "protected_decisions": protected_decisions})
    # D9 capture: what the user said when sending a PRIOR presentation of this plan
    # back (a correction or rejection) — the one thing present_plan's own receipt
    # never had anywhere to record, since the text belongs to the user's reply, not
    # to the rendering being stamped now. Optional and free-text; its absence (the
    # ordinary case — a first presentation, or a clean approval) is not a refusal.
    state.log("present_plan", plan=target, kind=kind,
              plan_sha256=presentation.plan_sha256,
              presentation_id=delivery.presentation_id(presentation),
              rendering_sha256=presentation.rendering_sha256,
              rejection_text=getattr(args, "rejection_text", None))
    _deliver_presentation_via_channel(state, presentation, raw)
    store.save(state)
    figures = _closing_arming_figures(state)

    if kind == PLAN_PRESENTATION_KIND_ESSENCE:
        # essence is the only kind that feeds an approval ask (full is
        # on-request detail, skeleton stamps nothing), so it alone gets the
        # full arm-timer/final-text/ask-next-turn choreography — spelled out
        # here, at the point the coordinator is guaranteed to read it, rather
        # than left to forgettable prose in a memory leaf it may never have
        # loaded (ask-user-question-split-turn.md).
        next_steps = [
            "arm a `sleep 2` background timer now (atomic with deferring the ask)",
            "emit THIS exact rendering as the turn's FINAL text message — zero "
            "tool calls after it",
            "next turn, open directly with the approval AskUserQuestion (zero "
            "preceding text) carrying an option whose label or description "
            f"embeds the literal marker {SHOW_FULL_PLAN_MARKER!r}{_figures_instruction(figures)}",
        ]
        detail = (
            "presentation receipt recorded (kind=essence). Next: "
            + " Then, ".join(f"({i}) {step}" for i, step in enumerate(next_steps, 1))
        )
        data = {
            "presentation_id": delivery.presentation_id(presentation),
            "rendering_sha256": presentation.rendering_sha256,
            "plan_sha256": presentation.plan_sha256,
            "show_full_plan_marker": SHOW_FULL_PLAN_MARKER,
            "approval_binding": f"--presentation-id {delivery.presentation_id(presentation)}",
            "next_steps": next_steps,
            "closing_arming": figures,
        }
        if protected_decisions:
            data["protected_decisions"] = protected_decisions
            detail += " Include each protected action as a separate user decision before approval."
        if delta:
            data["replan_delta"] = _delta_summary(delta)
        override = _agent_review_override(state)
        if override is not None:
            data["agent_review_override"] = override
        return _with_writer_gate(Directive(True, state.node, "continue", detail, data=data))

    if kind == PLAN_PRESENTATION_KIND_REPLAN_DIFF:
        # Mirrors the essence choreography above exactly, substituting the
        # replan-authorization marker for the approval one — this is the
        # rendering a non-substantive replan's diff-authorization ask is
        # assembled from, gated by gates.replan_authorization_blockers.
        next_steps = [
            "arm a `sleep 2` background timer now (atomic with deferring the ask)",
            "emit THIS exact rendering as the turn's FINAL text message — zero "
            "tool calls after it",
            "next turn, open directly with the replan-authorization "
            "AskUserQuestion (zero preceding text) carrying an option whose "
            f"label or description embeds the literal marker {AUTHORIZE_REPLAN_MARKER!r}"
            f"{_figures_instruction(figures)}",
        ]
        detail = (
            "presentation receipt recorded (kind=replan_diff). Next: "
            + " Then, ".join(f"({i}) {step}" for i, step in enumerate(next_steps, 1))
        )
        data = {
            "presentation_id": delivery.presentation_id(presentation),
            "rendering_sha256": presentation.rendering_sha256,
            "plan_sha256": presentation.plan_sha256,
            "authorize_replan_marker": AUTHORIZE_REPLAN_MARKER,
            "next_steps": next_steps,
            "closing_arming": figures,
        }
        return _with_writer_gate(Directive(True, state.node, "continue", detail, data=data))

    return _with_writer_gate(Directive(
        True, state.node, "continue",
        f"presentation receipt recorded (kind={kind}); emit this exact rendering "
        "as the turn's FINAL text message so the delivery hook can verify it "
        "actually reached the user",
        data={
            "rendering_sha256": presentation.rendering_sha256,
            "plan_sha256": presentation.plan_sha256,
            "closing_arming": figures,
            "next_steps": [f"before any approval ask{_figures_instruction(figures)}"],
        },
    ))


def cmd_confirm_delivery(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """The HUMAN escape from the delivery-stamp half of the plan-presentation
    gate — used when the delivery hook is disabled, uninstalled, or otherwise
    cannot fire (see gates.plan_presentation_blockers's fail-CLOSED
    justification: without a reachable escape, a dead hook would brick every
    substantive session at PLAN_READY forever — the bypass-trainer shape a
    fail-closed gate must never produce).

    NOT a security boundary: anyone who can run this can already run
    `approve --by <name>` directly, exactly as with plan-review overrides — it
    exists for AUDIT-TRAIL hygiene (a named actor and a stated reason for the
    manual override), never to gate WHO may approve. cmd_present_plan and the
    delivery hook must never call this themselves; it is reachable only as a
    human-initiated command, enforced by rejecting `--by hook` outright.

    `--kind` (default essence) selects WHICH presentation receipt this stamp
    binds to — essence/full back the plan-approval gate
    (gates.plan_presentation_blockers), replan_diff backs the replan-
    authorization gate (gates.replan_authorization_blockers). Without this,
    the replan_diff gate would have no reachable escape at all: the same
    disabled/uninstalled-hook brick this command exists to prevent for
    approval would apply to every non-substantive replan on such a machine.
    """
    state = _require(store, args.session)
    refused = closed_child_refusal(state)
    if refused is not None:
        return refused
    kind = getattr(args, "kind", None) or PLAN_PRESENTATION_KIND_ESSENCE
    if kind not in PLAN_PRESENTATION_KINDS:
        return Directive(
            False, state.node, "noop",
            f"unknown presentation kind {kind!r}; expected one of {PLAN_PRESENTATION_KINDS}",
        )
    receipt = gates._plan_presentation_for(state, kind)
    if receipt is None:
        return Directive(
            False, state.node, "noop",
            f"no {kind} presentation receipt exists yet — run present-plan "
            f"--kind {kind} before confirm-delivery has anything to bind to",
        )
    by = (getattr(args, "by", "") or "").strip()
    note = (getattr(args, "note", "") or "").strip()
    escape_reason = (getattr(args, "escape_reason", "") or "").strip()
    missing = []
    if not by:
        missing.append("--by")
    if not note:
        missing.append("--note")
    if not escape_reason:
        missing.append("--escape-reason")
    if missing:
        return Directive(
            False, state.node, "noop",
            f"confirm-delivery requires {' and '.join(missing)} (a named actor, "
            "a typed reason from a closed set, and a stated explanation for the "
            "manual override)",
        )
    if escape_reason not in delivery.DELIVERY_ESCAPE_REASONS:
        # Refused in the body rather than by argparse `choices=`: the enum is
        # also enforced when a caller builds the namespace directly, and the
        # refusal joins the aggregate above instead of exiting the process.
        return Directive(
            False, state.node, "noop",
            f"--escape-reason {escape_reason!r} is not one of "
            f"{', '.join(delivery.DELIVERY_ESCAPE_REASONS)} — an untyped reason "
            "is exactly what makes escapes uncountable",
        )
    if by.lower() in (delivery.SOURCE_HOOK, delivery.SOURCE_CHANNEL):
        return Directive(
            False, state.node, "noop",
            f"--by {by.lower()} is reserved for the automated delivery source; a human "
            "override must name an actual person",
        )
    state_file = config_root.resolve_agentctl_state_file(state.session_id)
    if state_file is None:
        return Directive(
            False, state.node, "noop",
            "cannot resolve this session's state file — nowhere to write the "
            "delivery stamp sidecar",
        )
    prior = delivery.read_stamp(state_file, kind=kind)
    pid = delivery.presentation_id(receipt)
    same = (prior is not None and prior.presentation_id == pid and delivery.matches(prior, receipt)
            and prior.source == delivery.SOURCE_OVERRIDE and prior.by == by
            and prior.note == note and prior.escape_reason == escape_reason)
    if same:
        if any(h.get("event") == "confirm_delivery" and h.get("presentation_id") == pid
               and h.get("verified_ts") == prior.verified_ts for h in state.history):
            return Directive(True, state.node, "continue", "delivery override already recorded",
                             data={"replayed": True, "presentation_id": pid})
        # The proof landed but saving history failed. Keep the original answer boundary.
        stamp = prior
    else:
        stamp = delivery.bound_stamp(
            receipt, verified_ts=time.time(), source=delivery.SOURCE_OVERRIDE,
            by=by, note=note, escape_reason=escape_reason)
        delivery.write_stamp(state_file, stamp)
    state.log("confirm_delivery", by=by, note=note, escape_reason=escape_reason, kind=kind,
              presentation_id=pid, verified_ts=stamp.verified_ts)
    store.save(state)
    return Directive(
        True, state.node, "continue",
        f"delivery override recorded by {by!r}; the {kind} presentation's gate "
        "is now satisfied for this receipt",
    )


def register(sub, add):
    sp = add("classify"); sp.add_argument("--session", required=True)
    sp.add_argument("--chat", action="store_true")
    sp.add_argument("--changed-lines", dest="changed_lines", type=int, default=0,
                    help="hand-written production lines of the change (tests, generated files and "
                         "memory leaves excluded); measure with scripts/inline-measure.py")
    sp.add_argument("--not-cohesive", dest="not_cohesive", action="store_true",
                    help="the change is not one cohesive change (a module and its tests)")
    sp.add_argument("--wall-clock-min", dest="wall_clock_min", type=int, default=0)
    sp.add_argument("--tracker-key", dest="tracker_key", default=None)
    sp.add_argument("--architectural", action="store_true",
                    help="a design decision (more than one reasonable solution) or an "
                         "architectural change")
    sp.add_argument("--external-effect", dest="external_effect", action="store_true")
    sp.add_argument("--payload-approved", dest="payload_approved", default="",
                    help="where the user approved the external effect's exact payload verbatim "
                         "(e.g. the ask that approved the comment texts); with it "
                         "--external-effect is not a substantive signal")
    sp.add_argument("--new-dependency", dest="new_dependency", action="store_true")
    sp.add_argument("--public-api-change", dest="public_api_change", action="store_true")
    sp.add_argument("--deliverable-kind", dest="deliverable_kind", default="",
                    choices=["", "reasoning", "code", "ops", "mixed"],
                    help="what kind of artifact this task produces; 'reasoning'/'mixed' "
                         "arms the claim-provenance ledger plugin on a SUBSTANTIVE session")
    sp.add_argument("--host", choices=runtime_host.HOSTS, default=None,
                    help="coordination host this session dispatches through (claude|cursor); "
                         "required (or ambient-detectable) at classify — sticky thereafter")
    sp.add_argument("--title", default=None,
                    help="2-5 words naming the task, in the dialogue language; retitles the "
                         "tmux pane of a top-level session (required there unless --chat)")

    sp = add("plan");sp.add_argument("--session", required=True)
    sp.add_argument("--reconstruction", default=None,
                    help="a linked child's statement of the order it was handed for the parent's "
                         "stage, in its own words; the parent confirms it before the child's "
                         "method is accepted")
    sp = add("plan-render"); sp.add_argument("--plan", required=True,
        help="TOML plan to render to a markdown prose view on demand (a projection, "
             "never written to disk — the TOML is the single source of truth)")
    sp.add_argument("--stage", type=plan_render_stage_arg_type, default=None,
        help="render only this stage index, or a comma-separated list of stage "
             "indices (e.g. '3,5'), as a brief projection instead of the whole "
             "plan (the spawn prompt's per-dispatch projection, or a reviewer's "
             "scoped delta)")
    # The session (given, or injected from the harness) only supplies the root level's decisions
    # on the order's binding conditions, so a changed condition reads as it stands now; no
    # session state is changed, and a render without one is the plan file as written.
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-grants"); sp.add_argument("--plan", required=True,
        help="TOML plan whose per-stage grant set (declared + derived) to render "
             "on demand (a projection, never written to disk)")
    sp.add_argument("--format", choices=["compact", "full", "json"], default="compact")
    # Session-free read, same reason as plan-render's suppressed --session above.
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-generalizations"); sp.add_argument("--plan", required=True,
        help="TOML plan whose new-generalizations block (the regularities and principles it "
             "introduces) to print; an essence must contain this block")
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-resources"); sp.add_argument("--plan", required=False, default=None,
        help="TOML plan whose per-stage typed resources (declared + derived rules, "
             "add_dirs, spawn/landed shape) to resolve on demand -- plan mode")
    sp.add_argument("--format", choices=["compact", "full", "json"], default="compact")
    sp.add_argument("--corpus", nargs="+", default=None,
        help="corpus mode: directory/ies to scan for *.toml plans, resolving every "
             "declared+derived Bash rule found through tool_contracts.resolve_command")
    sp.add_argument("--commands-file", default=None,
        help="corpus mode: a file of literal command lines (one per line, '#'-comments "
             "skipped) to resolve directly, in addition to any --corpus scan")
    sp.add_argument("--dump-commands", default=None,
        help="corpus mode: write every collected command line to this file")
    sp.add_argument("--report-json", default=None,
        help="corpus mode: write the full resolution report (JSON) to this file")
    sp.add_argument("--require-no-unknown-program", action="store_true", default=False,
        help="corpus mode: fail (non-ok Directive) if any command resolves to "
             "reason_class=unknown-program")
    # Session-free read, same reason as plan-render's suppressed --session above.
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-digest"); sp.add_argument("--plan", required=True,
        help="TOML plan whose root digest, verified references and per-stage closure "
             "digests to report (read-only)")
    sp.add_argument("--stage", type=int, default=None,
        help="report the closure digest of this stage only")
    sp.add_argument("--format", choices=["text", "json"], default="text")
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-externalize"); sp.add_argument("--plan", required=True,
        help="TOML plan holding the field to move into its own hash-pinned file")
    sp.add_argument("--stage", type=int, default=None,
        help="stage index of the field named by --field")
    sp.add_argument("--field", default=None, help="string field of the stage to externalize")
    sp.add_argument("--meta-field", dest="meta_field", default=None,
        help="string field of [meta] to externalize")
    sp.add_argument("--order-field", dest="order_field", default=None,
        help="string field of [meta.order] to externalize")
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-seal"); sp.add_argument("--plan", required=True,
        help="TOML plan whose reference hashes to recompute bottom-up after an edit")
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-convert"); sp.add_argument("--plan", required=True,
        help="single-file TOML plan to convert into a hypertext tree (read-only)")
    sp.add_argument("--out", required=True,
        help="directory that receives the tree; must not exist or must be empty")
    sp.add_argument("--format", choices=["text", "json"], default="text")
    sp.add_argument("--session", required=False, default=None, help=argparse.SUPPRESS)
    sp = add("plan-convert-live"); sp.add_argument("--session", required=True)
    sp.add_argument("--by", required=True, choices=["agent", "user"],
        help="who converts; recorded in the conversion link and disclosed")
    sp.add_argument("--revert", action="store_true",
        help="restore the plan bytes recorded before the last conversion (the parts stay on disk)")
    sp = add("submit-plan"); sp.add_argument("--session", required=True); sp.add_argument("--plan", required=True)
    sp.add_argument("--cost-log", dest="cost_log", default=None,
                    help="override cost log path for tests (defaults to cost.COST_LOG)")
    sp = add("present-plan"); sp.add_argument("--session", required=True)
    sp.add_argument("--kind", choices=list(PLAN_PRESENTATION_KINDS), default=PLAN_PRESENTATION_KIND_ESSENCE,
                    help="essence = free-form summary, no completeness check; "
                         "full = every [stage N] anchor required, stage-enumerated; "
                         "replan_diff = proposed-diff rendering for a non-substantive "
                         "replan against a candidate plan file (see --plan); "
                         "order = the submitted order draft, every requirement, proposal "
                         "and constraint id shown as an [R1]/[P1]/[K1] anchor; "
                         "subplan = the recorded sub-plan of --stage, shown before the user "
                         "approves it (approve-subplan)")
    sp.add_argument("--stage", type=int, default=None,
                    help="the stage whose sub-plan --kind subplan presents")
    sp.add_argument("--plan", default=None,
                    help="candidate plan file the presentation is stamped against; "
                         "only legal with --kind replan_diff (defaults to the session's "
                         "current plan_path there too), refused for essence/full which "
                         "always target the session's own plan")
    sp.add_argument("--rendering-file", dest="rendering_file", default=None,
                    help="file containing the exact bytes shown to the user")
    sp.add_argument("--emit-skeleton", dest="emit_skeleton", action="store_true",
                    help="print the [stage N] anchor scaffold for a `full` rendering; "
                         "stamps nothing")
    sp.add_argument("--emit-lines", action="store_true",
                    help="prepare the pointer essence manifests and return the required "
                         "lines and replan summary before writing prose, without stamping")
    sp.add_argument("--rejection-text", dest="rejection_text", default=None,
                    help="what the user said when sending a PRIOR presentation of this "
                         "plan back (a correction or rejection), captured for history "
                         "only; omit on a first presentation or a clean approval — never "
                         "required")
    sp.add_argument("--blocks", choices=["pointer", "verbatim"], default="pointer",
                    help="essence form for the four engine-generated blocks: "
                         "pointer (default) writes them as hash-bound manifest "
                         "files under the session's evidence area and requires "
                         "one pointer line each plus one floor line per stage "
                         "(changed stages only on a replan, all checks in the stages manifest); "
                         "verbatim keeps today's byte-identical inline blocks "
                         "for plans that fit the rendering cap")
    sp.add_argument("--locale", default=None,
                    help="the dialogue locale the rendering was made for "
                         "(en or ru; unknown or omitted values collapse to en) — "
                         "selects the generators' label vocabulary and is "
                         "recorded on the receipt")
    sp = add("confirm-delivery"); sp.add_argument("--session", required=True)
    sp.add_argument("--kind", choices=list(PLAN_PRESENTATION_KINDS), default=PLAN_PRESENTATION_KIND_ESSENCE,
                    help="which presentation's delivery this override confirms — must "
                         "match the --kind used at present-plan time")
    sp.add_argument("--by", required=True,
                    help="the human who confirms delivery (must not be 'hook')")
    sp.add_argument("--note", required=True,
                    help="why the automated delivery hook could not verify this itself")
    sp.add_argument("--escape-reason", dest="escape_reason", required=True,
                    help="which of " + "/".join(delivery.DELIVERY_ESCAPE_REASONS) +
                         " this escape is — the countable half; --note stays the "
                         "explicable half")
