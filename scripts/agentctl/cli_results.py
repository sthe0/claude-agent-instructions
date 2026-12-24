"""Stage-result and landing recording subcommands.

Moved verbatim from cli.py; see cli.py for the command table."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from . import advisor, cost, effort, effort_segments, gates, pr_round, runtime_host
from .checkrun import control_launch_error
from .config import Thresholds
from .directive import Directive
from .dispatch import Runner, subprocess_runner
from .machine import transition
from .state import (
    CheckKind,
    CONTENT_WAIVER_ASK_MARKER,
    CriterionType,
    JudgeBypass,
    Node,
    StageReview,
    StageStatus,
    WeightClass,
    SessionState,
)
from .store import StateStore
from lib import ask_evidence
from .cli_common import (
    OBSERVATION_CONTRACT,
    _digest,
    _observation_sha256,
    _record_stage_review,
    _effort_cross_totals,
    _flush_order_effort,
    _record_effort_fire,
    _open_difficulty,
    _difficulty_cap_directive,
    _attach_advisories,
    _run_check,
    _verify_command_result,
    _VenueSnapshot,
    _venue_tree_identity,
    _check_definition_digest,
    _cached_check_hit,
    _resolve_or_refuse,
    _landed_check_result,
    _require,
    _finished_work_data,
    _agent_replans_fire_route,
    _fire_directive_figures,
    _judge_act,
    judge_on_parent,
    _log_gate,
    _effort_fire_refusal,
    _present_plan_transcript,
    _cost_rows,
    _refresh_spend,
    _settle_stage_arming,
    _utcnow,
    _effort_now,
    _write_check_log,
)


def _record_bypass(state: SessionState, bypass: JudgeBypass) -> None:
    """Append a JudgeBypass (never cleared by a later passing review) so verify-final
    and the resolution summary can surface every acceptance pass that skipped a genuine
    judge verdict. Deduplicated on (stage_index, kind, observation_sha256) — the third
    key matters only for kind="fail_open" (override/killswitch always carry "" and so
    dedupe exactly as before): a fail_open bypass is scoped to the OBSERVATION it waved
    through (see gates.acceptance_review_blockers), so a second fail-open on a
    DIFFERENT observation for the same stage records its own entry rather than being
    silently absorbed by the first."""
    if any(
        b.stage_index == bypass.stage_index and b.kind == bypass.kind
        and b.observation_sha256 == bypass.observation_sha256
        for b in state.judge_bypassed
    ):
        return
    state.judge_bypassed.append(bypass)


def _freeze_delivered_head(state: SessionState, stage, runner: Runner | None) -> None:
    """Best-effort `git rev-parse HEAD` at this stage's resolved verify venue,
    stamped onto `stage.outcome.delivered_head` — the delivered-head freeze
    `cmd_record_result` performs for every recorded stage, BEFORE that same
    call dispatches any verification, so a `kind = "landed"` check whose
    `delivered_stage` names THIS stage (a self-reference) already finds its
    own frozen commit in place. Re-stamps on every record-result call for the
    stage (a retried, previously-FAILED stage may deliver new commits) — but
    once stamped, no landed check ever re-derives it: only this call site
    writes the field, everyone else only reads it (SessionState.render_landed_command).
    `delivered_base` (merge-base of HEAD and the landed spec's `<remote>/<target>`) is
    stamped next to it: the lower bound of the range whose `Task:` trailer the check proves.
    A changed head clears the landing `record-landing` recorded for the old one —
    the reason the freeze also runs for a stage that only a final check of kind
    `suite_record` or `landing_record` names: with no landed spec it stops
    after the head. A stage a provider other than git lands keeps its token as
    the delivered head, and a changed token clears the landing the same way.
    Fails open: an unresolvable venue or a git error leaves whatever was
    already stamped (if anything) untouched, rather than clobbering it."""
    cwd = state.resolve_check_venue(stage.criterion.verify_venue)
    if not cwd:
        return
    spec = _landed_spec_for_stage(state, stage.index)
    if spec is not None and spec.provider != "git":
        previous_token = stage.outcome.delivered_head
        _freeze_provider_token(stage, spec.provider, cwd)
        if (_final_check_reads_landing(state, stage.index)
                and stage.outcome.delivered_head != previous_token):
            _clear_recorded_landing(stage)
        return
    run = runner or subprocess_runner
    result = run(["git", "-C", cwd, "rev-parse", "HEAD"])
    head = result.stdout.strip() if result.returncode == 0 else ""
    if not head:
        return
    previous_head = stage.outcome.delivered_head
    stage.outcome.delivered_head = head
    if head != previous_head:
        _clear_recorded_landing(stage)
    if spec is None or (head == previous_head and stage.outcome.delivered_base):
        return
    # The base is frozen with the head: a re-record on an unchanged head keeps the base
    # computed before landing (afterwards HEAD is on trunk and the merge-base would
    # collapse the task-proof range to empty). A merge-base equal to HEAD means HEAD is
    # already on trunk (a legacy state frozen without a base, re-recorded after landing):
    # stamping it would freeze that empty range, so the base stays unset.
    base = run(["git", "-C", cwd, "merge-base", "HEAD", f"{spec.remote}/{spec.target}"])
    if base.returncode == 0 and base.stdout.strip() and base.stdout.strip() != head:
        stage.outcome.delivered_base = base.stdout.strip()


def _clear_recorded_landing(stage) -> None:
    """Forget the landing `record-landing` recorded for a stage: it belongs to
    the head, or the provider's token, the stage delivered then, never to a
    later delivery."""
    stage.outcome.landed_head = None
    stage.outcome.landed_base = None
    stage.outcome.landed_content_waiver = None
    stage.outcome.landing_record_path = None
    stage.outcome.landing_record_digest = None


def _freeze_provider_token(stage, provider: str, venue: str) -> None:
    """Stamp the delivery token a non-git landed provider freezes at `venue` onto
    `delivered_head`. Fails open like the git freeze: a missing or broken plugin, a
    raising provider, or a provider that cannot freeze leaves the stamp untouched, so
    render_landed_command refuses legibly instead of the stage failing."""
    from .landed_providers import load_provider
    try:
        token = load_provider(provider).freeze(venue)
    except (Exception, SystemExit):
        return
    if isinstance(token, str) and token:
        stage.outcome.delivered_head = token


def _landed_spec_for_stage(state: SessionState, stage_index: int):
    """The first landed check in this plan — a stage's own criterion (a
    self-reference) or a final_check — that names `stage_index` as its
    `delivered_stage`, else None."""
    for s in state.stages:
        crit = s.criterion
        if (crit.verify_kind == CheckKind.LANDED.value and crit.landed
                and crit.landed.delivered_stage == stage_index):
            return crit.landed
    for fc in state.final_check:
        if (fc.kind == CheckKind.LANDED.value and fc.landed
                and fc.landed.delivered_stage == stage_index):
            return fc.landed
    return None


def _needs_delivered_head_freeze(state: SessionState, stage_index: int) -> bool:
    """True when a landed check or a final check of kind `suite_record` or
    `landing_record` names `stage_index` as its `delivered_stage`. Freezing is the only
    case that matters; skipping it otherwise keeps every plan with none of them
    byte-identical to before (no runner call record-result did not already
    make) — the regression an unconditional freeze would otherwise introduce
    for every ordinary stage. A stage that only a check of one of those kinds
    names is frozen for its recorded landing: the freeze clears the landing
    when the stage delivers a new head, so no final verification passes on a
    record of commits the stage no longer delivers."""
    return (_landed_spec_for_stage(state, stage_index) is not None
            or _final_check_reads_landing(state, stage_index))


def _final_check_reads_landing(state: SessionState, stage_index: int) -> bool:
    """True when a final check of kind `suite_record` or `landing_record` names
    `stage_index` as the stage whose recorded landing it reads."""
    return any(
        fc.kind == CheckKind.SUITE_RECORD.value and fc.suite_record
        and fc.suite_record.delivered_stage == stage_index
        or fc.kind == CheckKind.LANDING_RECORD.value and fc.landing_record
        and fc.landing_record.delivered_stage == stage_index
        for fc in state.final_check)


def _content_waiver_blocker(state: SessionState, stage_index: int) -> str | None:
    """Why `--accept-content-loss` is refused for `stage_index`, else None. The stage
    must have an earlier `record_landing` event (the waiver follows a recorded red), and
    the user must have CHOSEN the marked option of an AskUserQuestion asked after the
    latest `record_landing` event of ANY stage — so one answer licenses one waiver even
    when one landing recorded several stages."""
    if not any(h.get("event") == "record_landing" and h.get("stage") == stage_index
               for h in state.history):
        return (f"no earlier record_landing of stage {stage_index} is stamped: run "
                "record-landing without --accept-content-loss first, then ask the user")
    stamps = [h for h in state.history if h.get("event") == "record_landing"]
    anchor = stamps[-1].get("at")
    if not isinstance(anchor, (int, float)):
        return ("the latest record_landing event is not stamped: run record-landing "
                "without --accept-content-loss again, then ask the user")
    path = _present_plan_transcript(state.session_id)
    scan = ask_evidence.ask_after_event(path, CONTENT_WAIVER_ASK_MARKER, anchor)
    if scan is None:
        return (f"cannot locate or read the transcript of session {state.session_id!r}, so "
                f"the {CONTENT_WAIVER_ASK_MARKER!r} answer cannot be verified")
    after = [any(ask_evidence.chose_marked_option(ask.tool_input, answers, CONTENT_WAIVER_ASK_MARKER)
                 for answers in ask.sole_answers)
             for ask in scan.after if ask.answered]
    if not after:
        return (f"no answered AskUserQuestion carrying {CONTENT_WAIVER_ASK_MARKER!r} in an "
                "option label or description was asked after the latest record_landing "
                "of any stage")
    if not any(after):
        return (f"the {CONTENT_WAIVER_ASK_MARKER!r} ask after the latest record_landing was "
                "not answered with an option carrying the marker (or its answer could not "
                "be read), so the user did not consent to the waiver")
    return None


def cmd_record_landing(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Record the landing of stage `--stage`: `--head` is the trunk tip the landing
    pushed, `--base` the trunk tip the delivery was rebased onto. The git landed check
    then proves the delivery from that range (SessionState.render_landed_command) before
    its frozen-head path; a final check of kind `suite_record` or `landing_record` reads
    the same record. Each of the three opens this command for the stage it names.
    `--landing-record` names the file that holds the record of the landing; the command
    stores its path and the digest of its bytes beside the landing. Every call resets
    the content waiver to `--accept-content-loss` (or None), logs a stamped
    `record_landing` event and stores no record when no path is given; a refusal
    changes nothing."""
    state = _require(store, args.session)

    def refuse(reason: str) -> Directive:
        return Directive(False, state.node, "noop", f"record-landing refused: {reason}")

    try:
        stage = state.stage(args.stage)
    except KeyError:
        return refuse(f"stage {args.stage} does not exist")
    spec = _landed_spec_for_stage(state, args.stage)
    if ((spec is None or spec.provider != "git")
            and not _final_check_reads_landing(state, args.stage)):
        return refuse(f"no git landed check and no final check of kind suite_record or "
                      f"landing_record names stage {args.stage} as its delivered_stage")
    if not state.repo_root:
        return refuse("[meta].repo_root is not set")
    reason = getattr(args, "accept_content_loss", None)
    if reason is not None and not reason.strip():
        return refuse("--accept-content-loss needs a non-empty reason")
    run = runner or subprocess_runner
    resolved = {}
    for name, sha in (("head", args.head), ("base", args.base)):
        result = run(["git", "-C", state.repo_root, "rev-parse", "--verify", "--quiet",
                      f"{sha}^{{commit}}"])
        if result.returncode != 0 or not result.stdout.strip():
            return refuse(f"--{name} {sha!r} is not a commit in {state.repo_root}")
        resolved[name] = result.stdout.strip()
    head, base = resolved["head"], resolved["base"]
    ancestry = run(["git", "-C", state.repo_root, "merge-base", "--is-ancestor", base, head])
    if head == base or ancestry.returncode != 0:
        return refuse(f"--base {base} is not a proper ancestor of --head {head}")
    if reason is not None:
        blocker = _content_waiver_blocker(state, args.stage)
        if blocker:
            return refuse(blocker)
        reason = reason.strip()
    path, digest = None, None
    given = getattr(args, "landing_record", None)
    if given:
        try:
            content = Path(given).read_bytes()
        except OSError as exc:
            return refuse(f"the landing record {given} cannot be read: {exc.strerror or exc}")
        path, digest = str(Path(given).resolve()), hashlib.sha256(content).hexdigest()
    stage.outcome.landed_head = head
    stage.outcome.landed_base = base
    stage.outcome.landed_content_waiver = reason
    stage.outcome.landing_record_path = path
    stage.outcome.landing_record_digest = digest
    state.log("record_landing", stage=args.stage, head=head, base=base,
              content_waiver=reason, landing_record=path, at=time.time())
    store.save(state)
    detail = f"stage {args.stage}: landing {base[:12]}..{head[:12]} recorded"
    if reason:
        detail += f"; the content fact is waived by the user: {reason}"
    if path:
        detail += f"; landing record {path}"
    return Directive(True, state.node, "continue", detail,
                     data={"stage": args.stage, "landed_head": head, "landed_base": base,
                           "landed_content_waiver": reason, "landing_record_path": path,
                           "landing_record_digest": digest})


def cmd_record_result(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    with pr_round.claim(store, state) as blocked:
        if blocked:
            return blocked
        directive = _record_result(args, store=store, runner=runner, state=state)
    judge_on_parent(args.session, effort_segments.ACT_DESCENDANT_RECORD_RESULT, store=store,
                    rows=_cost_rows(args))
    return directive


def _record_result(args, *, store: StateStore, runner: Runner | None = None, state=None) -> Directive:
    state = state or _require(store, args.session)
    stage = state.active_stage()
    if stage is None:
        return Directive(False, state.node, "next_stage", "no active stage to record")
    # A replan re-arms the stage as PENDING at VERIFYING; recording then would log an
    # attempt and only fail at the EXECUTING -> VERIFYING transition, with no way out named.
    if state.node != Node.EXECUTING.value or stage.outcome.status != StageStatus.ACTIVE.value:
        return Directive(
            False, state.node, "next_stage",
            f"stage {stage.index} is {stage.outcome.status} at node={state.node}; "
            "run `agentctl next-stage` first, then record-result",
        )
    # Before any mutation: a refused PASS leaves the state file exactly as it was, so
    # the obligation is read from the files' bytes on the retry as on this call.
    if args.status == "passed":
        receipt = getattr(args, "round_receipt", None)
        if stage.pr_rounds and (not receipt or not pr_round.bound(state, stage, receipt)):
            return Directive(False, state.node, "inspect_round",
                             "record-result needs the current --round-receipt and the approved stage")
        if (stage.pr_rounds and stage.needs_control() and gates.code_review_active(state)
                and (not getattr(args, "code_ref", None) or not pr_round.review_is_current(state, stage, receipt))):
            return Directive(False, state.node, "spawn_code_review",
                             "review the latest round with its --round-receipt and current --code-ref")
        renorm_block = gates.pending_renorm_stage_blockers(state, stage.index)
        if renorm_block:
            return Directive(
                False, state.node, "renorm",
                f"stage {stage.index} cannot pass: it is the re-norming stage of a "
                "normative difficulty and the norm file is unchanged",
                data={"blockers": renorm_block})
        segment_fire = gates.open_fire_record(state)
        if segment_fire is not None and segment_fire.get("arming_id") and gates.effort_active(state):
            efblock = gates.effort_fire_blockers(state)
            _log_gate(state, "effort_fire", efblock, passed=False)
            return _effort_fire_refusal(state, "a passing record-result", efblock)
    actual = args.actual or ""
    stage.outcome.actual = actual
    passed = args.status == "passed"
    # Set when the mechanical check below fails for a reason worth naming to a
    # later overcome-difficulty pass without scanning state.history — currently
    # only "control_not_discriminating" (R2's negative control matched the
    # stage's expected_exit on a known-bad input).
    failure_kind: str | None = None

    # Unconditional attempt log: every record-result call for this stage
    # counts and logs, including one a later gate blocks before any verification
    # runs — a diagnosing session scanning history must see every attempt made,
    # not just the ones that got past the first gate.
    stage.outcome.record_attempts = (stage.outcome.record_attempts or 0) + 1
    state.log(
        "record_result_attempt", stage=stage.index,
        attempt=stage.outcome.record_attempts, status=args.status,
    )

    # General control-criterion attestation: optional on any stage, but required
    # non-empty for spawn:developer + passed (review is the control criterion of a
    # developer-actor stage; reviewer ⊂ controller, developer ⊂ executor).
    control = getattr(args, "control", None) or None
    if control:
        stage.control = control
    if passed and stage.needs_control() and not stage.has_control():
        store.save(state)
        return Directive(
            False, state.node, "attest_control",
            f"stage {stage.index} is a spawn:developer stage; the control criterion of a "
            "developer-produced result is review — supply it via: "
            "record-result --control '<how the code was reviewed>'",
        )

    # Code-review gate: recording a PASSED spawn:developer stage additionally requires
    # a bound passing (or user-overridden) CodeReview when the gate is active
    # (substantive session / AGENTCTL_CODE_REVIEW=1) — the SUBSTANTIVE-only structured
    # upgrade layered after the free-text control floor above (Op-Q5: the two stay
    # independent, so a knob-off/non-substantive stage's behaviour is unaffected).
    # Unlike the acceptance path there is no automated judge here — the verdict is
    # always code-reviewer/human-authored via `agentctl code-review`; this fold-in only
    # checks the pure gates.code_review_blockers, which reads solely the recorded
    # CodeReview. Placed BEFORE verify_command execution + the node transition so a
    # blocked pass never advances past EXECUTING.
    code_ref = getattr(args, "code_ref", None) or None
    if passed and stage.needs_control() and gates.code_review_active(state):
        crb = gates.code_review_blockers(
            state, stage, expected_code_sha256=_digest(code_ref) if code_ref else None,
        )
        if crb:
            store.save(state)
            return Directive(
                False, state.node, "spawn_code_review",
                f"stage {stage.index} spawn:developer pass blocked by the code-review gate — "
                "spawn the `code-reviewer` specialization to review this stage's diff, then "
                "record with `agentctl code-review --session <sid> --verdict pass|revise|override "
                "--reviewer code-reviewer [--code-ref <rev>]`, then re-run record-result",
                data={"blockers": crb},
            )

    # Observation gate: recording a PASSED stage requires a non-empty observation that
    # differs (normalized) from the expected image — CONTROL comparing the actual RESULT
    # against the stage's own goal, not just a program's exit code. Originally scoped to
    # acceptance_review stages only; broadened (Defect 2) to every stage of a SUBSTANTIVE
    # session, because "the result was checked against the goal" is a claim every stage
    # makes, not a criterion-type-specific one — a measurable stage's exit-code check
    # (further below) proves the PROGRAM ran clean, never that anyone looked at what it
    # produced. Non-substantive sessions (chat/small-change) keep the pre-Defect-2
    # behaviour: only acceptance_review stages pay this cost. An echoed target ("I saw
    # the expected result") is no observation at all.
    observation = getattr(args, "observation", None) or ""
    is_acceptance_review = stage.criterion.criterion_type == CriterionType.ACCEPTANCE_REVIEW.value
    requires_observation = is_acceptance_review or (
        state.weight_class == WeightClass.SUBSTANTIVE.value
    )
    if passed and requires_observation:
        norm_obs = gates._normalize_string(observation)
        norm_img = gates._normalize_string(stage.subject.result)
        reason = (
            "is acceptance_review" if is_acceptance_review
            else "is a substantive-session stage (Defect 2: control compares result "
                 "with goal at every stage)"
        )
        if not norm_obs:
            store.save(state)
            return Directive(
                False, state.node, "attest_observation",
                f"stage {stage.index} {reason}; pass requires recording an observation — "
                f"{OBSERVATION_CONTRACT} "
                "(supply: record-result --observation '<what you observed>')",
            )
        if norm_obs == norm_img:
            store.save(state)
            return Directive(
                False, state.node, "attest_observation",
                f"stage {stage.index} {reason}; pass requires recording an observation, "
                "not echoing the target — "
                f"{OBSERVATION_CONTRACT} "
                "(supply: record-result --observation '<what you observed>')",
            )
        # bind the observation to the stage now so the judge gate's sha recompute
        # (run below, AFTER the mechanical check) sees it.
        stage.criterion.observation = observation

    # Delivered-head freeze: stamp what commit this stage delivered BEFORE any
    # verification below dispatches — a landed check self-referencing this same
    # stage must find its own frozen head already present (see
    # _freeze_delivered_head). Only when a landed check or a final check of
    # kind `suite_record` or `landing_record` names this stage as its delivered_stage
    # (_needs_delivered_head_freeze) — a plan with neither makes no extra
    # runner call, unchanged from before schema 23.
    if _needs_delivered_head_freeze(state, stage.index):
        _freeze_delivered_head(state, stage, runner)

    # Machine-executed verification: for a measurable stage carrying a verify_command
    # (or a `kind = "landed"` check), the engine runs it and OVERRIDES a 'passed'
    # claim the command contradicts. A contradicted pass becomes a real failure
    # (digest + DIAGNOSING), so "report honestly" is an invariant for the
    # measurable subset, not a discipline. This runs BEFORE the cheap judge
    # below — a check the command itself contradicts must never spend a judge call.
    if passed:
        crit = stage.criterion
        if crit.criterion_type == CriterionType.MEASURABLE.value and crit.verify_kind == CheckKind.LANDED.value:
            ok, refusal, result = _landed_check_result(state, crit.landed, runner)
            if refusal:
                store.save(state)
                return Directive(
                    False, state.node, "fix_venue",
                    f"stage {stage.index} landed check refused: {refusal}",
                )
            if not ok:
                passed = False
                note = (
                    f"landed check: delivered commit not (yet) contained in "
                    f"{crit.landed.target!r} (or {crit.landed.remote}/{crit.landed.target})"
                )
                actual = (actual + "\n" + note) if actual else note
                stage.outcome.actual = actual
        else:
            cwd = None
            has_check = crit.verify_command and crit.criterion_type == CriterionType.MEASURABLE.value
            if has_check:
                cwd, refusal = _resolve_or_refuse(state, crit.verify_venue)
                if refusal:
                    store.save(state)
                    return Directive(
                        False, state.node, "fix_venue",
                        f"stage {stage.index} verify_command refused: {refusal}",
                    )
            # Green-check cache: a repeated record-result call whose venue tree
            # hasn't moved AND whose check definition hasn't changed since the last
            # fully-green run (the positive command AND, if declared, its
            # negative_control) skips re-running BOTH commands and goes straight to
            # the judge below. checked_tree_ok is only ever set True once the WHOLE
            # check has cleared -- see state.py's Outcome docstring -- so a cache hit
            # never needs to re-prove the control discriminates: the tree it
            # discriminated against hasn't moved, under the same definition it
            # discriminated with. A red or non-discriminating result is never
            # cached, so a genuinely broken check or control is always re-run
            # rather than trusted to still be broken. Only computed when there is
            # an actual check to cache (measurable + verify_command) — an
            # acceptance_review stage's verify_command, if present, is never
            # machine-run, so identity must never be probed for it either. The
            # tree half assumes the check reads only the venue tree (see
            # _venue_tree_identity) — a check that also reads files outside it
            # (the plan TOML, proposals.json, ...) can be served stale even though
            # its own venue is unchanged. The definition half
            # (_check_definition_digest) is what catches an edited verify_command
            # or negative_control on an otherwise-unmoved tree (R2 review B) — the
            # plan-refresh path (_apply_refined_stage_fields) resets a PASSED
            # stage's own status on any carry-key change, but never touched these
            # two fields, so an unchanged tree + an edited control used to replay
            # a stale cache hit straight past the (now different) control.
            venue_snapshot = _VenueSnapshot()
            # A round ledger is an input outside the venue tree.
            tree_identity = (_venue_tree_identity(cwd, runner, venue_snapshot)
                             if has_check and not stage.pr_rounds else None)
            identity = (
                f"{tree_identity}:{_check_definition_digest(crit)}"
                if tree_identity is not None else None
            )
            cache_hit = _cached_check_hit(stage, identity)
            check_start = time.monotonic()
            if cache_hit:
                ok, result = True, None
            else:
                stats = {} if identity is not None else None
                ok, result = _verify_command_result(stage, runner, cwd=cwd, pytest_stats=stats)
                if stats:
                    state.log("stage_pytest_reuse", stage=stage.index, **stats)
            if not ok:
                passed = False
                note = (
                    f"verify_command exit {result.returncode} != expected "
                    f"{stage.criterion.expected_exit}: {stage.criterion.verify_command}"
                )
                if result.stdout or result.stderr:
                    note += _write_check_log(
                        state.session_id, f"stage-{int(stage.index)}", "verify_command",
                        crit.verify_command, cwd or os.getcwd(), result.returncode,
                        result.stdout, result.stderr,
                    )
                actual = (actual + "\n" + note) if actual else note
                stage.outcome.actual = actual
                if identity is not None:
                    stage.outcome.checked_tree_identity = identity
                    stage.outcome.checked_tree_sha = venue_snapshot.tree
                    stage.outcome.checked_tree_ok = False
            elif not cache_hit and has_check and crit.negative_control:
                # The positive check just went green -- now prove it CAN go red.
                # Fed the known-bad input, a matching exit code means the check
                # never discriminated bad state from good in the first place, so
                # the stage does not pass even though the positive check did.
                neg_matched, neg_result = _run_check(
                    crit.negative_control, crit.expected_exit, runner, cwd=cwd,
                )
                if error := control_launch_error(neg_result.returncode, neg_result.timed_out):
                    # The control command itself never ran (typo, missing binary) —
                    # a fact about the exit code alone, not a judgment on whether the
                    # bad input was caught. Refuse like an unresolvable venue: never
                    # cache, never spend a verdict either way, tell the author to fix
                    # the command text.
                    store.save(state)
                    return Directive(
                        False, state.node, "fix_control",
                        f"stage {stage.index} negative_control refused: exit "
                        f"{neg_result.returncode} ({error}): {crit.negative_control}",
                    )
                if neg_matched:
                    passed = False
                    note = (
                        f"negative_control exit {neg_result.returncode} == expected "
                        f"{crit.expected_exit} (did not fail on bad input): "
                        f"{crit.negative_control}"
                    )
                    actual = (actual + "\n" + note) if actual else note
                    stage.outcome.actual = actual
                    failure_kind = "control_not_discriminating"
                    state.log(
                        "control_not_discriminating",
                        stage=stage.index, negative_control=crit.negative_control,
                    )
                    if identity is not None:
                        stage.outcome.checked_tree_identity = identity
                        stage.outcome.checked_tree_sha = venue_snapshot.tree
                        stage.outcome.checked_tree_ok = False
                else:
                    state.log("negative_control_discriminates", stage=stage.index)
                    if identity is not None:
                        stage.outcome.checked_tree_identity = identity
                        stage.outcome.checked_tree_sha = venue_snapshot.tree
                        stage.outcome.checked_tree_ok = True
            elif not cache_hit:
                # Neither branch above fired: no negative_control to run (a
                # waiver, or no check at all). A cache hit falls through this
                # whole chain untouched -- the tree and the check definition
                # already cleared on a prior call, so there is nothing left to
                # do before the judge below.
                if has_check and crit.negative_control_waiver:
                    state.log(
                        "negative_control_waived",
                        stage=stage.index, reason=crit.negative_control_waiver,
                    )
                if identity is not None:
                    stage.outcome.checked_tree_identity = identity
                    stage.outcome.checked_tree_sha = venue_snapshot.tree
                    stage.outcome.checked_tree_ok = True

            if (passed and has_check and not cache_hit
                    and os.getenv("AGENTCTL_EFFORT_FORECAST") != "0"):
                state.log("stage_check_duration", stage=stage.index,
                          definition=_check_definition_digest(crit), venue=crit.verify_venue,
                          seconds=round(time.monotonic() - check_start, 3))

    # Cheap-judge COGNITION + PURE gate (runs AFTER the mechanical check above, so
    # a check the command itself contradicts never spends a judge call).
    # When the acceptance-review gate is active (substantive session /
    # AGENTCTL_STAGE_REVIEW=1), run the fail-open haiku judge over the observation,
    # record its verdict as a StageReview bound to the observation bytes, then block
    # the pass on gates.acceptance_review_blockers (which reads that record AND any
    # fail_open JudgeBypass bound to the same observation). A judge call that itself
    # fails (disabled/errored/timed out) now records a `fail_open` JudgeBypass and
    # the pass proceeds — fail-open in effect, not just in name.
    if passed and requires_observation:
        if gates.stage_review_active(state):
            judge_runner = runner if runner is not None else advisor.subprocess_runner
            verdict, judge_reason = advisor.acceptance_judge(
                observation, stage.subject.result, judge_runner, enabled=True,
                timeout=advisor._ACCEPTANCE_JUDGE_TIMEOUT_S)
            obs_sha = _observation_sha256(observation)
            if verdict is not None:
                state.log(
                    "acceptance_judge_verdict", stage=stage.index, verdict=verdict,
                    reason=judge_reason, observation_sha256=obs_sha,
                )
                _record_stage_review(
                    state,
                    StageReview(
                        stage_index=stage.index, verdict=verdict,
                        reviewer=advisor.JUDGE_REVIEWER, note=judge_reason,
                        observation_sha256=obs_sha,
                    ),
                    from_judge=True,
                )
            else:
                # Fail-open: the judge CALL ITSELF failed (disabled/errored/timed out).
                # Record it as a bypass bound to THIS observation so the pure gate below
                # waves the pass through instead of stalling it indefinitely — a judge
                # outage is not evidence against the observation. Log the judge's own
                # reason so a session review can tell an outage apart from a genuine
                # revise even if the caller only looks at the recorded bypass. Skip the
                # recording entirely when a standing revise already binds to this exact
                # observation: the gate already refuses to let such a bypass override
                # that revise (gates.standing_revise_bound_to), so recording one here
                # would only add a misleading entry to any surface that lists bypasses
                # without also checking for the standing review.
                state.log("acceptance_judge_fail_open", stage=stage.index, reason=judge_reason)
                if not gates.standing_revise_bound_to(state, stage.index, obs_sha):
                    _record_bypass(state, JudgeBypass(
                        stage_index=stage.index, kind="fail_open", reviewer="",
                        note=judge_reason, observation_sha256=obs_sha))
            ab = gates.acceptance_review_blockers(state, stage)
            if ab:
                store.save(state)
                detail = f"stage {stage.index} acceptance pass blocked by the judge gate"
                data = {"blockers": ab}
                if verdict is None:
                    detail += f" (judge call failed: {judge_reason})"
                    data["judge_reason"] = judge_reason
                return Directive(
                    False, state.node, "attest_observation",
                    detail,
                    data=data,
                )
            # Cleared: if it cleared via an override, that is a bypass of a genuine
            # passing verdict — record it visibly (never cleared by a later review).
            rev = gates._stage_review_for(state, stage.index)
            if rev is not None and rev.verdict == gates._STAGE_REVIEW_OVERRIDE:
                _record_bypass(state, JudgeBypass(
                    stage_index=stage.index, kind="override",
                    reviewer=rev.reviewer, note=rev.note))
        elif (os.environ.get("AGENTCTL_STAGE_REVIEW") == "0"
              and state.weight_class == WeightClass.SUBSTANTIVE.value):
            # The gate WOULD apply to this substantive session but the kill switch
            # disabled it: the acceptance pass proceeds WITHOUT a judge verdict — record
            # the bypass so verify-final/resolve surface that this pass was unjudged.
            _record_bypass(state, JudgeBypass(
                stage_index=stage.index, kind="killswitch", reviewer="",
                note="AGENTCTL_STAGE_REVIEW=0"))

    # Read the cost log unconditionally — not just for is_spawn() stages — because
    # effort.refresh_spend (below) sums by plan_path alone and needs to see the
    # engine-mandated review spawns too, which attribute_stage's stage_index filter
    # would otherwise hide from this read.
    _rows = _cost_rows(args)
    # Attribute cost for spawn stages from the cost log. In-thread stages leave
    # None — cost splitting per in-thread stage is out of scope for this attribution.
    if stage.is_spawn():
        _attr = cost.attribute_stage(_rows, state.plan_path, stage.index,
                                     since=state.cycle_started_at, task_id=state.task_id,
                                     session=state.session_id)
        stage.outcome.cost_usd = _attr["cost_usd"]
        stage.outcome.unpriced_spawns = _attr["unpriced_spawns"]
        stage.outcome.duration_ms = _attr["duration_ms"]
        stage.outcome.spawn_count = _attr["spawn_count"]

    # Effort-divergence spend refresh (call site 1) + fire check. Accounting runs
    # unconditionally — only ACTING on a fire is gated by gates.effort_active — see
    # effort.py's module docstring and gates.effort_active's docstring.
    _refresh_spend(state, store, _rows, state.plan_path)
    _flush_order_effort(state, store=store)
    _now = _effort_now(store, state)
    if effort.armed(state):
        _cross = _effort_cross_totals(state, _now, store=store)
        _ro_delta = effort.effective_deltas(state, cross_session_totals=_cross, now=_now)
        _ro_comparand = effort.comparands(state, Thresholds())
        for _ro_scale in effort.RECORD_ONLY_SCALES:
            if _ro_comparand[_ro_scale] > 0 and _ro_delta[_ro_scale] >= _ro_comparand[_ro_scale]:
                effort.record_crossing(
                    state, _ro_scale, actual=_ro_delta[_ro_scale],
                    estimate=_ro_comparand[_ro_scale], now=_utcnow(),
                )

    state.node = transition(state.node, "verify")  # EXECUTING -> VERIFYING

    if passed:
        stage.outcome.status = StageStatus.PASSED.value
        if observation:
            stage.criterion.observation = observation
        state.current_stage = None
        state.pending_renorms = gates.open_renorms(state)
        if stage.pr_rounds:
            fresh = _require(store, args.session)
            if not pr_round.bound(fresh, fresh.active_stage(), receipt):
                return Directive(False, fresh.node, "inspect_round",
                                 "the approved plan or round changed while checking the result")
        state.log("record_result", stage=stage.index, status="passed",
                  **({"round_receipt": receipt} if stage.pr_rounds else {}))
        _settle_stage_arming(state, stage, effort_segments.ACT_PASSING_RECORD_RESULT, _utcnow())
        store.save(state)
        if state.all_stages_settled():
            d = Directive(True, state.node, "verify_final", f"stage {stage.index} passed; all stages passed",
                          data=_finished_work_data(state))
        else:
            d = Directive(True, state.node, "next_stage", f"stage {stage.index} passed; more stages ready")
        # Warn-only advisory: kept ONLY for the non-gated acceptance path. When the
        # judge gate is active it already paid a cheap judge over this same observation,
        # so re-running the sonnet advisory here would pay for the judgement twice; the
        # advisory survives as the fallback cognition when the gate is off (kill switch).
        if (stage.criterion.criterion_type == CriterionType.ACCEPTANCE_REVIEW.value
                and not gates.stage_review_active(state)):
            _attach_advisories(d, "acceptance_observation",
                               {"expected": stage.subject.result, "observation": observation},
                               runner, weight_class=state.weight_class,
                       runtime_host_=state.runtime_host or runtime_host.HOST_CLAUDE)
        return d

    # failed: loop guard — same stage failing twice on the same actual digest -> escalate
    dig = _digest(actual)
    repeat = dig in stage.outcome.fail_digests
    stage.outcome.fail_digests.append(dig)
    stage.outcome.status = StageStatus.FAILED.value
    state.log("record_result", stage=stage.index, status="failed", repeat=repeat)
    if repeat:
        store.save(state)
        return Directive(
            False, state.node, "escalate",
            f"stage {stage.index} failed twice with same result digest; stop retrying",
            marker="ESCALATE",
            data={"failure_kind": failure_kind} if failure_kind else {},
        )
    fire = _failing_result_fire(state, store)
    # enter the overcome-difficulty sub-spine: a fresh Difficulty record must be
    # worked through (declare -> investigate -> critique) before replan is allowed.
    state.node = transition(state.node, "diagnose")  # VERIFYING -> DIAGNOSING
    opened = _open_difficulty(state)
    data = {"failure_kind": failure_kind} if failure_kind else {}
    if fire is not None:
        data["effort_divergence"] = fire
        route = _agent_replans_fire_route(state)
        if route is not None:
            data["agent_route"] = route
        else:
            data.update(_fire_directive_figures(state))
    store.save(state)
    if opened is None:
        return _difficulty_cap_directive(state, f"stage {stage.index} failed", data)
    return Directive(
        False, state.node, "declare",
        f"stage {stage.index} failed; run overcome-difficulty — declare the divergence, "
        "then investigate, then critique; replan is blocked until the cycle is complete",
        marker="OVERCOME-DIFFICULTY",
        data=data,
    )


def _failing_result_fire(state: SessionState, store: StateStore) -> dict | None:
    """The fire a failing record-result raises: the stage's own judgment, or for a migrated
    session before its switch the retained whole-window rule, joined to its window arming."""
    window = effort_segments.window_arming(state.effort_segments)
    if window is None:
        return _judge_act(state, effort_segments.ACT_FAILING_RECORD_RESULT, store=store)
    if not gates.effort_active(state):
        return None
    now = _effort_now(store, state)
    div = effort.whole_window_divergence(
        state, cross_session_totals=_effort_cross_totals(state, now, store=store), now=now)
    if div is None:
        return None
    fire = _record_effort_fire(state, div, now=_utcnow(), store=store)
    effort.carry_open_fire(state, window)
    return fire


def register(sub, add):
    sp = add("record-landing"); sp.add_argument("--session", required=True)
    sp.add_argument("--stage", type=int, required=True,
                    help="delivered_stage of the git landed check the landing proves")
    sp.add_argument("--head", required=True, help="trunk commit the landing pushed")
    sp.add_argument("--base", required=True,
                    help="trunk commit the delivery was rebased onto (a proper ancestor of --head)")
    sp.add_argument("--accept-content-loss", dest="accept_content_loss", default=None,
                    help="user-confirmed reason to skip the content fact; needs an "
                         f"AskUserQuestion, asked after the latest record-landing of any stage, "
                         f"whose chosen option carries {CONTENT_WAIVER_ASK_MARKER!r}")
    sp.add_argument("--landing-record", dest="landing_record", default=None,
                    help="path of the file that holds the record of the landing; its path and "
                         "the digest of its bytes are stored beside the landing")
    sp = add("record-result"); sp.add_argument("--session", required=True)
    sp.add_argument("--round-receipt", help="current pr-round receipt once the stop condition holds")
    sp.add_argument("--status", choices=["passed", "failed"], required=True)
    sp.add_argument("--actual", default="")
    sp.add_argument("--control", default=None,
                    help="control-criterion attestation (required for spawn:developer stages "
                         "when recording passed; accepted on any stage)")
    sp.add_argument("--observation", default="",
                    help=f"{OBSERVATION_CONTRACT} (required when recording passed on an "
                         "acceptance_review stage, or on any stage of a substantive session)")
    sp.add_argument("--code-ref", dest="code_ref", default=None,
                    help="for spawn:developer stages: the reviewed-code revision/digest, to "
                         "cross-check against the bound CodeReview's --code-ref (drift -> stale)")
    sp.add_argument("--cost-log", dest="cost_log", default=None,
                    help="override cost log path for tests (defaults to cost.COST_LOG)")
