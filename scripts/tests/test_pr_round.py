"""Round inputs are evidence. The plan, grants, checks and budget stay fixed."""
from argparse import Namespace as ns
from pathlib import Path

import pytest

from agentctl import cli, effort_segments as segments, gates, plan
from agentctl.dispatch import RunResult
from agentctl.stage_norm import StageNorm
from agentctl.state import SessionState
from test_effort_trigger import _to_executing_stage1
from test_spawn_specialist_grants import MOD, plans_and_stub_skills, _dry_run_argv

SPEC = 'pr_rounds = { target = "review-17", limit = 2, stop = "zero open findings" }'
SID = 'rounds'


def source(fixtures):
    s = (fixtures / "plan_two_stage.toml").read_text()
    return s.replace('output_artifacts = ["mod.py"]', 'output_artifacts = ["mod.py", "tests/check.py"]\n'
                     'verify_command = "test -e mod.py"\nnegative_control = "false"\n' + SPEC, 1)


@pytest.fixture
def live(store, venued_fixtures_dir, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTCTL_CODE_REVIEW", "1")
    p = tmp_path / "rounds.toml"
    p.write_text(source(venued_fixtures_dir))
    _to_executing_stage1(store, SID, str(p))
    st = store.load(SID)
    assert st.active_stage(), st.node
    arm = segments.current_arming(st.effort_segments)
    arm.update(budget={"usd": 20., "minutes": 80.},
               booked={"usd": 2., "minutes": 4.}, carried={"usd": 1., "minutes": 5.})
    store.save(st)
    return st


def record(store, **kw):
    args = {"session": SID, "previous": "first", "head": "a" * 40,
            "files": ["mod.py"], "tests": ["TestBehavior"], "usd": 2., "minutes": 10.}
    return cli.COMMANDS["pr-round"](ns(**(args | kw)), store=store)


def test_bound_preserved_on_serialization_and_movement_requires_review(live):
    restored = SessionState.from_json(live.to_json())
    assert restored.active_stage().pr_rounds.limit == 2
    orig = plan.load_plan(live.plan_path)
    p = Path(live.plan_path)
    p.write_text(p.read_text().replace("limit = 2", "limit = 3"))
    candidate = plan.load_plan(p)
    assert StageNorm.from_stage(orig.stages[0]).review_digest() != StageNorm.from_stage(candidate.stages[0]).review_digest()
    assert StageNorm.from_stage(orig.stages[0]).carry_digest() != StageNorm.from_stage(candidate.stages[0]).carry_digest()
    assert plan.diff_plans(orig, candidate) == "substantive"


@pytest.mark.parametrize("old,new", [
    ("limit = 2", "limit = 0"), ("limit = 2", "limit = true"),
    ("limit = 2", "limit = 3, grants = []"), ('target = "review-17"', 'target = ""'),
    ('stop = "zero open findings"', 'stop = ""'), ('verify_command = "test -e mod.py"', ""),
])
def test_bad_policy_is_refused(venued_fixtures_dir, tmp_path, old, new):
    p = tmp_path / "rounds.toml"
    p.write_text(source(venued_fixtures_dir).replace(old, new))
    with pytest.raises(plan.PlanError):
        plan.load_plan(p)


def test_one_event_per_cas_no_replan_no_reset_and_accumulating_tests(live, store):
    original = Path(live.plan_path).read_bytes()
    d = record(store)
    assert d.ok, d
    r = d.data["round"]
    assert r["number"] == 1 and r["remaining"]["usd"] == 17
    before = store.path(SID).read_bytes()
    assert record(store).data["round"] == r
    assert not record(store, tests=["TestOther"]).ok
    assert before == store.path(SID).read_bytes()
    second = record(store, previous=r["receipt"], tests=["TestOther"], head="b"*40)
    assert second.ok, second
    r2 = second.data["round"]
    assert r2["tests"] == ["TestBehavior", "TestOther"]
    assert not record(store, previous=r2["receipt"], tests=["T"]).ok
    again = store.load(SID)
    assert len(again.history) == len(live.history) + 2
    assert again.effort_segments == live.effort_segments
    assert again.approved_grants_sha256 == live.approved_grants_sha256
    assert again.active_stage() == live.active_stage()
    assert Path(live.plan_path).read_bytes() == original
    assert not record(store).ok


@pytest.mark.parametrize("kw", [
    dict(files=["not_in_stage.py"]), dict(files=["../mod.py"]), dict(files=[".git/config"]),
    dict(tests=["test_x;exit"]), dict(tests=["-h"]), dict(tests=[]),
    dict(head="HEAD"), dict(usd=18), dict(minutes=72), dict(minutes=-1),
    dict(usd=float("nan")), dict(previous="stale"),
])
def test_no_implicit_expansion_or_shell_input(live, store, kw):
    before = store.path(SID).read_bytes()
    assert not record(store, **kw).ok
    assert before == store.path(SID).read_bytes()


def test_refuse_mutated_approved_plan_or_grants(live, store):
    p = Path(live.plan_path)
    original = p.read_bytes()
    p.write_bytes(original + b"\n# changed\n")
    assert not record(store).ok
    p.write_bytes(original)
    live.approved_grants_sha256 = "stale"
    store.save(live)
    assert not record(store).ok


def test_a_round_needs_current_evidence_and_fresh_review(live, store):
    def passing(receipt=None):
        return cli.cmd_record_result(ns(session=SID, status="passed", actual="done", control="reviewed",
            observation="observed tests", code_ref="b"*40, round_receipt=receipt),
            store=store, runner=lambda *a, **k: RunResult(0))
    assert not passing().ok
    first = record(store).data["round"]
    assert not passing("stale").ok
    assert not passing(first["receipt"]).ok
    assert cli.cmd_code_review(ns(session=SID, verdict="pass", not_checked="none",
            code_ref="b"*40, reviewer="code-reviewer", round_receipt=first["receipt"]), store=store).ok
    branch = record(store, previous=first["receipt"], tests=["NewTest"], head="b"*40)
    assert branch.ok, branch
    blocked = passing(branch.data["round"]["receipt"])
    assert not blocked.ok and blocked.action == "spawn_code_review"
    assert not store.load(SID).active_stage().outcome.checked_tree_ok


def test_record_to_delivery_and_check_are_bound_to_this_round(live, store, monkeypatch):
    from agentctl import cli_final
    from agentctl.dispatch import subprocess_runner
    def missing(*a, **k):
        pytest.fail("dispatch without a round")
    assert not cli.cmd_dispatch(ns(session=SID), store=store, runner=missing).ok
    row = record(store).data["round"]
    preview = cli.cmd_dispatch(ns(session=SID, dry_run=True), store=store,
                               runner=lambda argv, **_: RunResult(0, " ".join(argv)))
    assert "--round-receipt " + row["receipt"] in preview.data["stdout"]
    code_ref = "b" * 40
    reviewed = cli.cmd_code_review(ns(session=SID, verdict="pass", not_checked="none", code_ref=code_ref,
                                      reviewer="code-reviewer", round_receipt=row["receipt"]), store=store)
    assert reviewed.ok, reviewed
    (Path(live.resolve_check_venue("delivery")) / "mod.py").write_text("value = 1")
    run = []
    def checker(argv, **kwargs):
        run.append(argv[-1].split(" && ")[-1])
        return subprocess_runner(argv, **kwargs)
    args = ns(session=SID, status="passed", actual="done", control="reviewed",
              observation="Checked mod.py against the agreed module criterion and verified its contents",
              code_ref=code_ref, round_receipt=row["receipt"])
    passed = cli.cmd_record_result(args, store=store, runner=checker)
    assert passed.ok, (passed, run)
    assert "test -e mod.py" in run and "false" in run
    shown = cli.COMMANDS["pr-round"](ns(session=SID, stage=1, show=True), store=store)
    assert shown.data["round"] == row
    state = store.load(SID)
    assert state.stage(1).outcome.checked_tree_identity is None
    run.clear()
    cli_final._evaluate_final_checks(state, store, checker)
    assert "test -e mod.py" in run


def test_review_and_customer_presentation_bind_series_terms(live):
    from agentctl import render, presentation_manifests
    doc = plan.load_plan(live.plan_path)
    for rendering in (render.render_stage_brief(doc, 1),
                      "\n".join(presentation_manifests.stage_floor_lines(doc))):
        assert "review-17" in rendering and "zero open findings" in rendering
        assert "limit=2" in rendering or "at most 2" in rendering


def test_cannot_record_a_new_round_while_dispatch_is_running(live, store):
    import os
    import time
    live.effort_child_runs = [dict(dispatcher_pid=os.getpid(), started=time.time(), ended=None,
                                    stage_index=1, child_session=None)]
    store.save(live)
    d = record(store)
    assert not d.ok and "in flight" in d.detail


def test_specialist_brief_carries_only_current_receipt(live, store, tmp_path, monkeypatch, plans_and_stub_skills):
    monkeypatch.setenv("AGENTCTL_EVIDENCE_ROOT", str(tmp_path / "evidence"))
    monkeypatch.chdir(live.repo_root)
    row = record(store).data["round"]
    argv = _dry_run_argv(SID, "developer", live.plan_path, store.root)
    prompt = MOD.assembled_prompt([*argv, "--handoff-preview", "--round-receipt", row["receipt"]])
    assert "TestBehavior" in prompt and row["receipt"] in prompt
    with pytest.raises(ValueError):
        MOD.assembled_prompt([*argv, "--handoff-preview", "--round-receipt", "old"])


def test_late_state_change_survives_round_refusal(live, store, monkeypatch):
    from agentctl import pr_round
    read_remaining = pr_round._remaining
    def race(*args):
        data = read_remaining(*args)
        fresh = store.load(SID)
        fresh.log("concurrent")
        store.save(fresh)
        return data
    monkeypatch.setattr(pr_round, "_remaining", race)
    assert not record(store).ok
    assert store.load(SID).history[-1]["event"] == "concurrent"


def _check_fixture(live, store):
    row = record(store).data["round"]
    ref = "b" * 40
    reviewed = cli.cmd_code_review(ns(session=SID, verdict="pass", not_checked="none", code_ref=ref,
                                      reviewer="code-reviewer", round_receipt=row["receipt"]), store=store)
    assert reviewed.ok
    (Path(live.resolve_check_venue("delivery")) / "mod.py").write_text("value = 1")
    return ns(session=SID, status="passed", actual="done", control="reviewed",
              observation="Checked mod.py against the agreed module criterion and verified its contents",
              code_ref=ref, round_receipt=row["receipt"])


def test_next_input_cannot_replace_the_round_inside_a_live_check(live, store):
    from agentctl.dispatch import subprocess_runner
    args = _check_fixture(live, store)
    requests = []

    def checker(argv, **kwargs):
        if not requests:
            requests.append(record(store, previous=args.round_receipt, head="c"*40))
            show = cli.COMMANDS["pr-round"](ns(session=SID, stage=1, show=True), store=store)
            assert show.ok and show.data["round"]["receipt"] == args.round_receipt
        return subprocess_runner(argv, **kwargs)

    passed = cli.cmd_record_result(args, store=store, runner=checker)
    assert requests and not requests[0].ok and "busy" in requests[0].detail
    assert passed.ok
    last = next(r for r in reversed(store.load(SID).history) if r["event"] == "record_result")
    assert last["round_receipt"] == args.round_receipt


def test_recheck_approval_after_the_check_finishes(live, store):
    from agentctl.dispatch import subprocess_runner
    args = _check_fixture(live, store)
    ran = []

    def checker(argv, **kwargs):
        if not ran:
            ran.append(True)
            path = Path(live.plan_path)
            path.write_bytes(path.read_bytes() + b"\n# concurrent plan update\n")
        return subprocess_runner(argv, **kwargs)

    d = cli.cmd_record_result(args, store=store, runner=checker)
    assert ran and not d.ok
    assert store.load(SID).active_stage().index == 1


@pytest.mark.parametrize("old", [False, True])
def test_corrupt_round_evidence_cannot_be_consumed_or_extended(live, store, old):
    from agentctl import pr_round
    first = record(store).data["round"]
    second = record(store, head="b"*40, previous=first["receipt"]).data["round"]
    st = store.load(SID)
    events = [e for e in st.history if e["event"] == "pr_round"]
    events[0 if old else 1]["round"]["tests"] = []
    store.save(st)
    assert not pr_round.bound(st, st.active_stage(), second["receipt"])
    assert not cli.COMMANDS["pr-round"](ns(session=SID, stage=1, show=True), store=store).ok
    assert not record(store, head="b"*40, previous=first["receipt"]).ok


def test_lock_uses_the_same_task_mirror_as_the_command(live, store):
    """A different session can change the task counter without updating this file."""
    live.review_rounds += 4
    store.save(live)
    assert record(store).ok
