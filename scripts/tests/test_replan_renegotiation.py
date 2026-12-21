"""`agentctl replan` out of DIAGNOSING, once this task's cross-session replan_count
reaches the Rule-of-Three ceiling (`effort-replan-absolute`): the diagnosing_replan
round-release axis (gates.py, stage 1 of this plan) refuses further replanning until
the order's customer makes an explicit renegotiation decision, recorded on
state.renegotiations (stage 2). This module wires that gate into `cmd_replan` itself
via three new flags and pins the five behaviors stage 3's brief names: below-threshold
is unaffected; at-threshold a bare replan is refused with the ceiling message and the
ESCALATE_TO_USER marker; `continue`/`rescope` clear the block, zero the cross-session
accumulator (also the concrete fix for GitHub #201's unbounded re-fire), and let the
replan proceed; a `--renegotiated-by` mismatching the order's customer_id is refused;
and `abandon` parks the session at BLOCKED without touching `--plan`."""
from argparse import Namespace

import pytest

from agentctl import cli, task_accumulator
from agentctl.config import Thresholds
from agentctl.directive import DIRECTIVE_ESCALATE_TO_USER
from agentctl.state import Node, StageStatus


def ns(**kw):
    base = dict(renegotiation_decision=None, renegotiated_by=None, renegotiation_note=None)
    base.update(kw)
    return Namespace(**base)


TASK = "demo-renego"


def _replan_count():
    return task_accumulator.get(TASK)["per_axis_totals"]["replan_count"]


def _to_diagnosing(store, venued_fixtures_dir, sid, *, normalize=True, norm_fault=True):
    """Drive a fresh session on TASK to DIAGNOSING with a complete difficulty record
    (declare/investigate/critique — what `difficulty_blockers` itself requires) and,
    unless `normalize=False`, a normalization too, so a replan that clears the
    renegotiation gate reaches the ordinary refinement/no_change/substantive branches
    exactly as it would with the gate absent."""
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")
    cli.cmd_start(ns(session=sid, task=TASK, goal="g", done_criterion="dc",
                     criterion_type="measurable", recursion_depth=0), store=store)
    cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5,
                        wall_clock_min=60, tracker_key=None, architectural=True,
                        external_effect=False, new_dependency=False,
                        public_api_change=False), store=store)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)
    cli.cmd_approve(ns(session=sid, by="user"), store=store)
    cli.cmd_partition(ns(session=sid, m1=False, m2=False, m3=False, m4=False,
                         m3_severe=False, m4_severe=False), store=store)
    cli.cmd_next_stage(ns(session=sid), store=store)
    cli.cmd_record_result(ns(session=sid, status="failed", actual="boom"), store=store)
    assert store.load(sid).node == Node.DIAGNOSING.value
    cli.cmd_declare(ns(session=sid, expected="e", actual="a", mismatch="m"), store=store)
    cli.cmd_investigate(ns(session=sid, localized_expectation="le", localized_actual="la",
                           hypotheses=["h1", "h2"]), store=store)
    fault = (dict(failure_address="normative", norm_targets=["stage:1"]) if norm_fault
             else dict(failure_address="resource"))
    cli.cmd_critique(ns(session=sid, functional_ground="fg", replanning_task="rt",
                        cause_category="implementation_defect", machinery_induced="false",
                        mechanism="none", functional_place="verification", **fault),
                     store=store)
    if normalize:
        cli.cmd_normalize(ns(session=sid, factor="reproducible cause", level="note"), store=store)


def _seed_to_threshold(sid):
    thr = Thresholds().effort_replan_absolute()
    task_accumulator.add(TASK, "replan_count", thr, session_id=sid, now=None)
    return thr


def test_below_threshold_bare_replan_is_unaffected(store, venued_fixtures_dir):
    sid = "a"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(session=sid, plan=refined), store=store)
    assert d.ok is True
    state = store.load(sid)
    assert state.node == Node.VERIFYING.value
    assert state.renegotiations == []


def test_at_threshold_bare_replan_is_refused(store, venued_fixtures_dir):
    sid = "b"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(session=sid, plan=refined), store=store)
    assert d.ok is False
    assert d.marker == DIRECTIVE_ESCALATE_TO_USER
    assert "--renegotiation-decision" in d.detail
    assert str(thr) in d.detail
    state = store.load(sid)
    assert state.node == Node.DIAGNOSING.value          # untouched
    assert state.renegotiations == []
    assert _replan_count() == thr                       # not consumed by the refusal


def test_continue_clears_the_block_and_zeroes_the_accumulator(store, venued_fixtures_dir):
    sid = "c"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(
        session=sid, plan=refined, renegotiation_decision="continue",
        renegotiated_by="user", renegotiation_note="customer wants to keep going",
    ), store=store)
    assert d.ok is True
    state = store.load(sid)
    assert state.node == Node.VERIFYING.value            # ordinary refinement completed
    assert len(state.renegotiations) == 1
    rec = state.renegotiations[0]
    assert rec["decision"] == "continue"
    assert rec["by"] == "user"
    assert rec["note"] == "customer wants to keep going"
    assert rec["task_replan_count_at_decision"] == thr
    # reset() zeroed the accumulator; the replan this call completes then logs its OWN
    # replan_count increment (the ordinary bookkeeping every replan does), so the count
    # after a successful renegotiated replan is 1, not 0 — the next Rule-of-Three
    # budget starts here, per GitHub #201's fix.
    assert _replan_count() == 1


def test_rescope_also_clears_the_block(store, venued_fixtures_dir):
    sid = "c2"
    _to_diagnosing(store, venued_fixtures_dir, sid, norm_fault=False)
    _seed_to_threshold(sid)
    bigger = str(venued_fixtures_dir / "plan_two_stage_substantive.toml")

    d = cli.cmd_replan(ns(
        session=sid, plan=bigger, renegotiation_decision="rescope",
        renegotiated_by="user", renegotiation_note="customer wants to widen scope",
    ), store=store)
    assert d.ok is True
    assert d.marker == "PLAN-READY"
    state = store.load(sid)
    assert state.node == Node.PLAN_READY.value
    assert state.renegotiations[0]["decision"] == "rescope"
    assert _replan_count() == 1


def test_mismatched_renegotiated_by_is_refused(store, venued_fixtures_dir, tmp_path):
    sid = "d"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    ordered = tmp_path / "plan_two_stage_refined_order.toml"
    ordered.write_text(
        (venued_fixtures_dir / "plan_two_stage_refined.toml").read_text(encoding="utf-8")
        + '\n[meta.order]\ncustomer_id = "user"\ncustomer = "the product owner"\n'
          'functional_place = "the norm this order answers"\n',
        encoding="utf-8",
    )

    d = cli.cmd_replan(ns(
        session=sid, plan=str(ordered), renegotiation_decision="continue",
        renegotiated_by="someone-else", renegotiation_note="not the customer",
    ), store=store)
    assert d.ok is False
    assert "customer_id" in d.detail
    state = store.load(sid)
    assert state.node == Node.DIAGNOSING.value
    assert state.renegotiations == []
    assert _replan_count() == thr


def test_matching_renegotiated_by_against_a_declared_order_succeeds(store, venued_fixtures_dir, tmp_path):
    sid = "d2"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    _seed_to_threshold(sid)
    ordered = tmp_path / "plan_two_stage_refined_order2.toml"
    ordered.write_text(
        (venued_fixtures_dir / "plan_two_stage_refined.toml").read_text(encoding="utf-8")
        + '\n[meta.order]\ncustomer_id = "user"\ncustomer = "the product owner"\n'
          'functional_place = "the norm this order answers"\n',
        encoding="utf-8",
    )

    d = cli.cmd_replan(ns(
        session=sid, plan=str(ordered), renegotiation_decision="continue",
        renegotiated_by="user", renegotiation_note="matches the order",
    ), store=store)
    assert d.ok is True
    state = store.load(sid)
    # adding [meta.order] (absent from the original plan) makes this diff SUBSTANTIVE,
    # not refinement — the customer-id match is proven by the call succeeding at all
    # (a mismatch refuses before diff_plans is ever reached, per the mismatch test above).
    assert state.node == Node.PLAN_READY.value
    assert state.renegotiations[0]["by"] == "user"


def test_abandon_parks_at_blocked_without_touching_the_plan(store, venued_fixtures_dir):
    sid = "e"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    before = store.load(sid)
    before_plan_path = before.plan_path
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(
        session=sid, plan=refined, renegotiation_decision="abandon",
        renegotiated_by="user", renegotiation_note="customer wants to stop",
    ), store=store)
    assert d.ok is True
    assert d.marker == "ESCALATE"
    assert d.action == "unblock"
    state = store.load(sid)
    assert state.node == Node.BLOCKED.value
    assert state.blocked_from == Node.DIAGNOSING.value
    assert state.plan_path == before_plan_path            # args.plan never applied
    assert state.stage(1).outcome.status == StageStatus.FAILED.value  # untouched
    assert len(state.renegotiations) == 1
    assert state.renegotiations[0]["decision"] == "abandon"
    # the accumulator is NOT reset on abandon — nothing was renegotiated to continue
    assert _replan_count() == thr

    unblocked = cli.cmd_unblock(ns(session=sid), store=store)
    assert unblocked.ok is True
    assert store.load(sid).node == Node.DIAGNOSING.value


def test_empty_renegotiation_note_is_refused(store, venued_fixtures_dir):
    sid = "f"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    _seed_to_threshold(sid)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(
        session=sid, plan=refined, renegotiation_decision="continue",
        renegotiated_by="user", renegotiation_note="   ",
    ), store=store)
    assert d.ok is False
    assert "--renegotiation-note" in d.detail
    state = store.load(sid)
    assert state.node == Node.DIAGNOSING.value
    assert state.renegotiations == []


def test_empty_renegotiated_by_is_refused(store, venued_fixtures_dir):
    sid = "g"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    _seed_to_threshold(sid)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    d = cli.cmd_replan(ns(
        session=sid, plan=refined, renegotiation_decision="continue",
        renegotiated_by="  ", renegotiation_note="fine",
    ), store=store)
    assert d.ok is False
    assert "--renegotiated-by" in d.detail
    state = store.load(sid)
    assert state.node == Node.DIAGNOSING.value
    assert state.renegotiations == []


def test_renegotiating_replan_clears_the_round_release_in_the_same_call(store, venued_fixtures_dir, monkeypatch):
    sid = "rr"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    task_accumulator.add(TASK, "review_rounds", thr, session_id=sid, now=None)
    refined = str(venued_fixtures_dir / "plan_two_stage_refined.toml")

    seen = []
    real = cli.gates.plan_review_blockers

    def spy(state, *a, **kw):
        seen.append((state.review_rounds, cli.gates.plan_review_round_release_active(state)))
        return real(state, *a, **kw)

    monkeypatch.setattr(cli.gates, "plan_review_blockers", spy)
    d = cli.cmd_replan(ns(
        session=sid, plan=refined, renegotiation_decision="continue",
        renegotiated_by="user", renegotiation_note="keep going",
    ), store=store)
    assert d.ok is True, d.detail
    assert seen, "plan_review_blockers was not consulted"
    assert all(rounds == 0 and not active for rounds, active in seen), seen

def _attempt(store, venue, sid):
    return cli.cmd_replan(ns(
        session=sid, plan=str(venue / "plan_two_stage_refined.toml"),
        renegotiation_decision="continue", renegotiated_by="user", renegotiation_note="keep going",
    ), store=store)


def test_late_refusal_leaves_decision_and_all_counters_for_exact_retry(store, venued_fixtures_dir, monkeypatch):
    from agentctl import cli_replan
    sid = "rr-late"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    _seed_to_threshold(sid)
    task_accumulator.add(TASK, "review_rounds", 8, mirror_axis="review_rounds_since_user_decision")
    before = task_accumulator.get(TASK)
    with monkeypatch.context() as patch:
        def refuse(ctx):
            # Simulate a gate which has its own independent work to save.
            ctx.store.save(ctx.state)
            return cli_replan.Directive(False, ctx.state.node, "fix_plan", "missing evidence")
        patch.setattr(cli_replan, "_replan_baseline_and_coverage_gates", refuse)
        assert not _attempt(store, venued_fixtures_dir, sid).ok
    assert task_accumulator.get(TASK) == before
    assert not store.load(sid).renegotiations
    assert _attempt(store, venued_fixtures_dir, sid).ok
    assert len(store.load(sid).renegotiations) == 1
    assert _replan_count() == 1
    assert task_accumulator.get(TASK)["per_axis_totals"]["review_rounds_since_user_decision"] == 0
    again = _attempt(store, venued_fixtures_dir, sid)
    assert again.ok
    assert len(store.load(sid).renegotiations) == 1
    assert _replan_count() == 1


def test_failed_session_write_does_not_consume_a_decision(store, venued_fixtures_dir, monkeypatch):
    sid = "rr-disk"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    _seed_to_threshold(sid)
    before = task_accumulator.get(TASK)
    save = store.save
    with monkeypatch.context() as patch:
        def fail(state):
            if state.renegotiations:
                raise OSError(28, "disk full")
            return save(state)
        patch.setattr(store, "save", fail)
        with pytest.raises(OSError, match="disk full"):
            _attempt(store, venued_fixtures_dir, sid)
    assert not store.load(sid).renegotiations
    assert task_accumulator.get(TASK) == before
    assert _attempt(store, venued_fixtures_dir, sid).ok
    assert _replan_count() == 1


def test_concurrent_budget_change_is_never_zeroed_by_a_stale_decision(store, venued_fixtures_dir, monkeypatch):
    from agentctl import cli_replan
    sid = "rr-other"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    check = cli_replan._replan_closure_gates
    def changed(ctx):
        task_accumulator.add(TASK, "replan_count", 1, session_id="parallel")
        return check(ctx)
    monkeypatch.setattr(cli_replan, "_replan_closure_gates", changed)
    d = _attempt(store, venued_fixtures_dir, sid)
    assert not d.ok and d.action == "renegotiate"
    assert _replan_count() == thr + 1
    assert not store.load(sid).renegotiations
    assert store.load(sid).node == Node.DIAGNOSING.value

def test_interrupted_counter_write_recovers_from_receipt(store, venued_fixtures_dir, monkeypatch):
    sid = "rr-interrupted"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    atomic = task_accumulator._write_atomic
    observed = []

    def interrupted(path, data):
        if "pending_renegotiation" in data:
            atomic(path, data)
            observed.append(_replan_count())
        else:
            observed.append(_replan_count())
            raise OSError(28, "disk full")

    with monkeypatch.context() as patch:
        patch.setattr(task_accumulator, "_write_atomic", interrupted)
        assert _attempt(store, venued_fixtures_dir, sid).ok
    assert observed == [thr, 1]
    assert len(store.load(sid).renegotiations) == 1
    assert _replan_count() == 1
    task_accumulator.add(TASK, "replan_count", 1, session_id="parallel")
    assert _replan_count() == 2
    assert "pending_renegotiation" not in task_accumulator._path(TASK).read_text()


def test_not_authorized_for_a_different_plan_during_validation(store, venued_fixtures_dir, monkeypatch, tmp_path):
    from agentctl import cli_replan
    sid = "rr-digest"
    _to_diagnosing(store, venued_fixtures_dir, sid)
    thr = _seed_to_threshold(sid)
    plan = tmp_path / "plan_two_stage_refined.toml"
    original = (venued_fixtures_dir / plan.name).read_text()
    plan.write_text(original)
    check = cli_replan._replan_closure_gates
    def changed(ctx):
        plan.write_text(original + "\n# concurrent edit\n")
        return check(ctx)
    monkeypatch.setattr(cli_replan, "_replan_closure_gates", changed)
    d = _attempt(store, tmp_path, sid)
    assert not d.ok and d.action == "renegotiate"
    assert _replan_count() == thr
    assert not store.load(sid).renegotiations
