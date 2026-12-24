"""The inspection uses the launcher's real settings and takes no turn."""
import argparse
import json
from pathlib import Path

import pytest

from agentctl import cli, cli_dispatch, dispatch, grants
from agentctl.state import Supply
from test_spawn_specialist_grants import MOD, plans_and_stub_skills, _dry_run_argv
from test_stage_grants import _to_executing, _write_declared_grants_plan

SID = "preview-stage"


@pytest.fixture
def live(store, venued_fixtures_dir, plans_and_stub_skills, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTCTL_EVIDENCE_ROOT", str(tmp_path / "evidence"))
    monkeypatch.delenv("AGENTCTL_DISPATCH_PREFLIGHT", raising=False)
    plan = _write_declared_grants_plan(venued_fixtures_dir, plans_and_stub_skills)
    _to_executing(store, SID, venued_fixtures_dir, plan_path=plan)
    state = store.load(SID)
    assert state.active_stage().spawn_kind() == "developer"
    return state


def run(store, runner=None, **kw):
    return cli.cmd_dispatch(argparse.Namespace(session=SID, **kw), store=store, runner=runner)


def no_launch(*args, **kwargs):
    pytest.fail("unexpected launch or stateful judgment")


def test_preflight_launch_matches_child_without_prompt_receipts_or_grant_consumption(
    live, store, monkeypatch, tmp_path, capsys,
):
    live.runtime_grants["1"] = [dict(scope="once", rule="Bash(git log:*)", consumed=False)]
    store.save(live)
    before = {p: p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    monkeypatch.setattr(cli_dispatch, "_judge_and_refuse", no_launch)
    monkeypatch.setattr(cli_dispatch, "judge_on_parent", no_launch)
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "custom-backend")
    monkeypatch.setattr(MOD, "composed_system_prompt_file", no_launch)

    def launch(argv, cwd):
        assert argv[argv.index("--model") + 1] == "sonnet"
        assert "--complexity" not in argv
        assert "--handoff-preview" in argv and "--dry-run" in argv
        assert str(store.root) in argv
        monkeypatch.chdir(cwd)
        rc = MOD.main(argv[2:])
        result = capsys.readouterr()
        return dispatch.RunResult(rc, result.out, result.err)
    capsys.readouterr()
    d = run(store, preflight=True, runner=launch, model="sonnet",
            constraints="PRIVATE BRIEF", budget="small")
    assert d.ok and d.action == "preview", d
    h = d.data["handoff"]
    assert h["model"] == "sonnet" and h["configured_alias"] == "custom-backend"
    assert h["kind"] == "developer" and h["permission_mode"] == "acceptEdits"
    assert h["tier"] == "medium" and h["cwd"] == live.repo_root
    assert h["linked"] and not h["resume"]
    assert h["commands"] and h["prompt_chars"] > 0
    assert "PRIVATE BRIEF" not in json.dumps(d.data)
    assert not (tmp_path / "evidence").exists()
    assert not MOD.COST_LOG.exists()
    assert {p: p.read_bytes() for p in store.root.rglob("*") if p.is_file()} == before


def test_preview_failure_never_charges_or_discloses_child_prompt(live, store, capsys):
    argv = _dry_run_argv(SID, "developer", "/no/such/plan", store.root)
    assert MOD.main([*argv, "--handoff-preview"]) != 0
    assert not MOD.COST_LOG.exists()
    fail = lambda *a, **k: dispatch.RunResult(2, "PRIVATE TEXT", "PRIVATE TEXT")
    d = run(store, runner=fail, preflight=True)
    assert not d.ok and "PRIVATE TEXT" not in str(d)


def test_missing_explicit_supply_refuses_without_charge_then_recovers(live, store, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCTL_DISPATCH_PREFLIGHT", "1")
    stage = live.active_stage()
    stage.supplies = [Supply(on=2, delivery="artifact", artifact="handoff.json")]
    store.save(live)
    d = run(store, runner=no_launch)
    assert not d.ok and "handoff.json" in d.detail
    assert not store.load(SID).effort_child_runs
    Path(live.repo_root, "handoff.json").write_text("{}")
    d = run(store, runner=lambda *a, **k: dispatch.RunResult(0, "INCOMPLETE: recover step 2"))
    assert d.action == "decide_incomplete"
    assert "--preflight" in d.data["continuation"]["inspect"]


def test_protected_output_or_transformed_material_refused_knowledge_permitted(
    live, store, tmp_path, monkeypatch,
):
    from agentctl import handoff
    monkeypatch.setenv("AGENTCTL_DISPATCH_PREFLIGHT", "1")
    link = Path(live.repo_root) / "link"
    link.symlink_to(tmp_path / ".claude", target_is_directory=True)
    stage = live.active_stage()
    stage.output_artifacts = ["link/settings.local.json"]
    store.save(live)
    d = run(store, runner=no_launch)
    assert not d.ok and "protected" in d.detail
    stage.subject.material_refs = stage.output_artifacts
    stage.output_artifacts = ["new.py"]
    info = handoff.requirements(stage, live.repo_root)
    assert info["blockers"] and "protected material" in str(info["blockers"])
    stage.subject.knowledge_refs, stage.subject.material_refs = stage.subject.material_refs, []
    assert not handoff.requirements(stage, live.repo_root)["blockers"]
    for mode in ("0", "report"):
        monkeypatch.setenv("AGENTCTL_DISPATCH_PREFLIGHT", mode)
        d = run(store, runner=lambda *a, **k: dispatch.RunResult(0, "INCOMPLETE: test"))
        assert d.action == "decide_incomplete"
        assert ("preflight" in d.data) == (mode == "report")


def test_read_only_reviewer_reports_via_coordinator(live, store, monkeypatch):
    monkeypatch.setenv("AGENTCTL_DISPATCH_PREFLIGHT", "1")
    stage = live.active_stage()
    stage.actor.executor = "spawn:code-reviewer"
    stage.output_artifacts = ["review.md"]
    store.save(live)
    d = run(store, runner=no_launch)
    assert not d.ok and "code-review" in d.detail and "review.md" in d.detail
    assert not store.load(SID).runtime_grants


@pytest.mark.parametrize("mode,missing", [
    (None, True), (None, False), ("report", True), ("report", False), ("0", True), ("unknown", True),
])
def test_report_records_the_prediction_on_the_original_dispatch_without_paths(
    live, store, monkeypatch, mode, missing,
):
    if mode is not None:
        monkeypatch.setenv("AGENTCTL_DISPATCH_PREFLIGHT", mode)
    if missing:
        live.active_stage().supplies = [Supply(on=2, delivery="artifact", artifact="private-input.json")]
        store.save(live)
        preview = run(store, preflight=True, runner=no_launch)
        assert not preview.ok and preview.action == "fix_handoff"
        assert not store.load(SID).effort_child_runs
    d = run(store, runner=lambda *a, **k: dispatch.RunResult(0, "INCOMPLETE: test"))
    assert d.action == "decide_incomplete"
    events = [item for item in store.load(SID).history if item["event"] == "dispatch"]
    assert len(events) == 1
    observation = events[0].get("handoff_preflight")
    if mode == "0":
        assert observation is None
    else:
        assert observation == {"mode": "report", "blockers": int(missing),
                               "warnings": len(d.data.get("preflight", {}).get("warnings", []))}
    assert "private-input" not in json.dumps(events[0])


def test_inputs_are_not_confused_with_future_or_report_paths(live):
    from agentctl import handoff
    stage = live.active_stage()
    stage.supplies = [Supply(on=2, delivery="report", artifact="verdict"),
                      Supply(on=2, delivery="artifact", artifact="reports/*.md")]
    stage.branch = "topic"
    dropped = [dict(rule=grants.DR_P_RULE, entry="push of topic", reason="origin/HEAD unreadable")]
    d = handoff.requirements(stage, live.repo_root, dropped=dropped)
    assert not d["blockers"] and any("origin/HEAD" in w for w in d["warnings"])
    assert "verdict" not in str(d["inputs"])
    assert d["outputs"][0]["path"] == "mod.py"


def test_real_dispatch_forwards_user_model_and_retains_accounting(live, store):
    def runner(argv, **kwargs):
        assert argv[argv.index("--model") + 1] == "model-choice"
        assert "--complexity" not in argv and "--dry-run" not in argv
        return dispatch.RunResult(0, "INCOMPLETE: resume")
    d = run(store, runner=runner, model="model-choice")
    assert d.action == "decide_incomplete"
    assert "--model model-choice" in d.data["continuation"]["inspect"]
    assert any(h["event"] == "dispatch" for h in store.load(SID).history)


def test_cli_model_and_complexity_are_exclusive(live):
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["dispatch", "--session", SID, "--model", "a", "--complexity", "high"])


def test_vanished_venue_refuses_before_subprocess(live, store):
    live.delivery_worktree = str(Path(live.repo_root, "removed"))
    store.save(live)
    d = run(store, runner=no_launch)
    assert not d.ok and "unavailable" in d.detail


def test_preflight_observes_existing_unresolved_child_without_writing(live, store, monkeypatch, capsys):
    argv = _dry_run_argv(SID, "developer", live.plan_path, store.root)
    monkeypatch.setattr(MOD, "resumable_child_session", lambda *a: ("unfinished", Path("previous"), None, "developer"))
    capsys.readouterr()
    assert MOD.main([*argv, "--handoff-preview"]) == 0
    assert json.loads(capsys.readouterr().out)["resume"] is True
    assert not MOD.COST_LOG.exists()


@pytest.mark.parametrize("filename", ["scripts/agentctl/tool_contracts.toml", "scripts/script_effects.toml",
                                     ".gitattributes"])
def test_approval_protected_grants_surface(live, filename):
    from agentctl import handoff
    stage = live.active_stage()
    stage.subject.material_refs = [filename]
    assert "protected material" in str(handoff.requirements(stage, live.repo_root)["blockers"])


def test_checkpoint_only_reuses_progress_with_matching_norm(live):
    from agentctl import handoff
    live.parent_link = {"norm_digest": "approved", "parent_session": "A", "stage_index": 1}
    live.stages[0].outcome.status = "SKIPPED"
    live.stages[-1].outcome.status = "PASSED"
    unchanged = handoff.checkpoint(live, live.parent_link, None)
    assert unchanged["passed"] == [2] and unchanged["approved"]
    assert "passed stages [2]" in handoff.checkpoint_text(unchanged)
    changed = handoff.checkpoint(live, dict(live.parent_link, norm_digest="replacement"), None)
    assert changed["passed"] == [] and not changed["approved"] and changed["active"] is None
    assert "Prior approval" in handoff.checkpoint_text(changed)
    assert live.approval.passed


def test_repeated_delivery_retains_existing_coordinator_norm_only_without_pending_obligation(live):
    from agentctl import handoff
    stage = live.active_stage()
    target = Path(live.repo_root, ".gitattributes")
    stage.renorms = stage.output_artifacts = [str(target)]
    target.touch()

    def inspect():
        return handoff.requirements(stage, live.repo_root,
                                    established=handoff.established_targets(live, stage))
    assert inspect()["blockers"]
    live.log("dispatch", stage=stage.index)
    assert not inspect()["blockers"] and inspect()["warnings"]
    live.pending_renorms = [{"stage": 1, "target": str(target)}]
    assert inspect()["blockers"]
    live.pending_renorms = []
    live.log("replan")
    assert inspect()["blockers"]


def test_cli_preview_never_fires_dispatch_observers(live, store, monkeypatch, capsys):
    from agentctl import plugins
    plugins.activate(live, "review_dispatch")
    store.save(live)
    before = store.path(SID).read_bytes()
    calls = []
    monkeypatch.setattr(plugins, "fire", lambda *a, **k: calls.append(a))
    fake = dict(kind="developer", linked=True, verify_covered=True, verify_deny_match=False, writes=[])
    monkeypatch.setattr(cli_dispatch, "dispatch_stage",
                        lambda *a, **k: dispatch.RunResult(0, json.dumps(fake)))
    capsys.readouterr()
    assert cli.main(["--state-root", str(store.root), "dispatch", "--session", SID, "--preflight"]) == 0
    assert not calls and store.path(SID).read_bytes() == before
