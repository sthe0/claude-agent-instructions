"""The plan-review driver runs the engine's submission check before its first reviewer
(order engine-five-gaps, R4, R6, R7).

`scripts/plan-review-topological.py` calls `submission_violations` on a plan with stages
before it starts a reviewer, with the session's weight class and securing decision as
submit-plan reads them and with the two rules a model judges switched off. A plan with a
violation is refused: no reviewer starts, no review record is written, the count of review
acts of the open review cycle is what it was, and the driver exits 2 naming the violations.
A dry run is refused as a real run is. An order draft is reviewed without the check.

The file imports nothing that origin/main does not hold, so that it is collected on a copy of
that code and its tests of the refusal are red there.

Every test builds its session and its state in a temporary store and names no living
session; none starts a specialist: the spawner is replaced by a function that records its
arguments, and the judge by one that fails if it is reached. The plan fixtures are those of
the tests of submit-plan, so that what the driver refuses is what submit-plan refuses.

The driver is hyphenated, so it is loaded by path inside a fixture, never at module scope,
and the names this order adds to it are read inside the tests that use them.
"""
from __future__ import annotations

import hashlib
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_order_phase import _draft
from test_plan_review_topological import (
    FakeEngine, RealEngine, _load, canonical_stdout, flag, make_rig, review_original, summary_line,
)
from test_spawn_project_settings import SESSION as SID
from test_submit_plan_surfaces import _session, _tier, _write_plan

from agentctl import cli, cli_common, store, submission
from agentctl.plan import load_plan
from agentctl.store import FileStateStore

SCRIPTS = Path(__file__).resolve().parent.parent
STOP = "the plan fails the engine's submission check"
JUDGED_RULES = ("_conditions_restatement", "_procedure_collapse")


def _no_judge(argv, timeout=None, stdin=""):
    raise AssertionError(f"the judge was run: {argv}")


def _rules_ran_without_a_judge(seen) -> bool:
    """Each of the two rules was asked once at least, always with the judge switched off and
    with no runner to reach it."""
    return bool(seen) and {name for name, _, _ in seen} == set(JUDGED_RULES) and not [
        row for row in seen if row[1] or row[2] is not None]


def _violating_plan(tmp_path) -> Path:
    """The plan the check refuses and the plan loader accepts: the plan submit-plan accepts
    with its stage naming no file its knowledge rests on."""
    accepted = _write_plan(tmp_path, tier=_tier(1))
    lines = accepted.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = ['knowledge_refs = []\n' if line.startswith("knowledge_refs = ") else line for line in lines]
    assert kept != lines
    accepted.write_text("".join(kept), encoding="utf-8")
    return accepted


def _violations_of(plan, state) -> list[str]:
    """What the check reports for the plan without the two model-judged rules."""
    return submission.submission_violations(
        load_plan(str(plan)), session_weight_class=state.weight_class, judge_enabled=False,
        conditions_securing_required=cli_common._conditions_securing_required(state))


def _accepted(tmp_path, monkeypatch, session, plan=None) -> FileStateStore:
    """The engine's default store under `tmp_path`, holding `session` with `plan` accepted by
    submit-plan. The engine and the driver then read one store, as they do in a real run."""
    monkeypatch.setattr(store, "DEFAULT_ROOT", tmp_path / "state")
    target = plan if plan is not None else _write_plan(tmp_path, tier=_tier(1))
    engine_store = FileStateStore()
    _session(engine_store, session)
    directive = cli.cmd_submit_plan(Namespace(session=session, plan=str(target)), store=engine_store,
                                    runner=_no_judge)
    assert directive.ok, directive.data.get("problems")
    return engine_store


def _open_cycle(store, session, acts=3) -> None:
    state = store.load(session)
    state.review_cycle_open = True
    state.review_cycle_acts = acts
    store.save(state)


def _reviewed(store, session, plan, tmp_path, monkeypatch, capsys, drv, *, no_workdir=False):
    """Run the driver on `plan` for `session`, with the engine's real walk and records in the
    default store and every reviewer answering a pass. `no_workdir`: no working directory is
    available for a reviewer."""
    engine = RealEngine(tmp_path / "state", monkeypatch)
    spawns: list[list[str]] = []
    sha = hashlib.sha256(plan.read_bytes()).hexdigest()

    def spawn(argv):
        spawns.append(list(argv))
        return 0, canonical_stdout(review_original("pass", sha)), summary_line() + "\n"

    monkeypatch.setattr(drv, "spawn_pair", spawn)
    monkeypatch.setattr(drv, "run_agentctl", engine.run)
    monkeypatch.setattr(drv, "COST_LOG", tmp_path / "costs.jsonl")
    # A driver that has no working-directory rule of its own never asks for one.
    if no_workdir:
        monkeypatch.setattr(drv, "reviewer_workdir",
                            lambda session, cwd: (None, "no working directory for a reviewer"),
                            raising=False)
    else:
        monkeypatch.setattr(drv, "reviewer_workdir", lambda session, cwd: (cwd, None),
                            raising=False)
    monkeypatch.setenv("AGENTCTL_TOPO_UNITS_DIR", str(tmp_path / "topo"))
    rc = drv.main(["--session", session, "--plan", str(plan)])
    captured = capsys.readouterr()
    return SimpleNamespace(rc=rc, err=captured.err, spawns=spawns, engine=engine)


def _acts(store, session) -> int:
    return store.load(session).review_cycle_acts


class DraftEngine(FakeEngine):
    """The scripted engine, answering also the record of an order draft's review."""

    def run(self, argv, env, script=None):
        if argv[0] == "plan-review" and flag(argv, "--scope") == "order":
            self.calls.append((list(argv), dict(env)))
            return {"ok": True, "data": {}}
        return super().run(argv, env, script)


@pytest.fixture
def drv():
    return _load("plan_review_submission_driver", "plan-review-topological.py")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """The engine's default store lies under `tmp_path`: no test reads a living session."""
    monkeypatch.setattr(store, "DEFAULT_ROOT", tmp_path / "state")
    return tmp_path


def _recording_rules(monkeypatch) -> "list[tuple[str, bool, object]]":
    """Replace the two rules a model judges by recorders of the flag each is given; a rule
    asked without a judge reports nothing, as the real one does."""
    seen: list[tuple[str, bool, object]] = []
    for name in JUDGED_RULES:
        def rule(stage, judge_runner=None, judge_enabled=False, _name=name):
            seen.append((_name, bool(judge_enabled), judge_runner))
            return []
        monkeypatch.setattr(submission, name, rule)
    return seen


def _recording_check(monkeypatch, drv, order: "list[str] | None" = None) -> list[dict]:
    """Put a recording function in place of the check in the driver's module; it notes each
    call on `order`, the list the engine and spawner calls note theirs on."""
    calls: list[dict] = []

    def check(doc, **kwargs):
        calls.append(kwargs)
        if order is not None:
            order.append("check")
        return []

    monkeypatch.setattr(drv, "submission_violations", check, raising=False)
    return calls


def _recording_driver_check(monkeypatch, drv) -> "list[tuple]":
    """Put a recording function in place of the driver's own function that runs the check. An
    order draft never reaches it, and the recorder of the inner check cannot show that."""
    calls: "list[tuple]" = []
    monkeypatch.setattr(drv, "plan_submission_problems",
                        lambda *args, **kwargs: calls.append(args), raising=False)
    return calls


# --- (1) a violating plan is refused before any reviewer ------------------------


def test_a_plan_with_a_violation_stops_the_driver_before_any_reviewer(
        machine, monkeypatch, capsys, drv):
    store = _accepted(machine, monkeypatch, SID)
    plan = _violating_plan(machine)
    violations = _violations_of(plan, store.load(SID))
    assert violations, "the fixture must violate the submission check"
    _open_cycle(store, SID)

    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv)

    assert (result.rc, result.spawns, result.engine.calls) == (2, [], [])
    assert result.err.splitlines()[0] == f"error: {STOP}"
    assert [line.strip() for line in result.err.splitlines()[1:]] == violations
    assert _acts(store, SID) == 3


def test_the_check_reports_for_the_violating_plan_the_violations_submit_plan_names(machine, monkeypatch):
    store = _accepted(machine, monkeypatch, SID)
    plan = _violating_plan(machine)
    directive = cli.cmd_submit_plan(Namespace(session=SID, plan=str(plan)), store=store,
                                    runner=_no_judge)
    problems = directive.data.get("problems", [])

    assert not directive.ok
    assert problems, "submit-plan reports nothing for the violating plan"
    assert all(problem in problems for problem in _violations_of(plan, store.load(SID)))


# --- (2) a refused start costs no act of the review cycle -----------------------


def test_a_start_refused_by_the_check_leaves_the_count_of_review_acts_what_it_was(
        machine, monkeypatch, capsys, drv):
    store = _accepted(machine, monkeypatch, SID)
    plan = _violating_plan(machine)
    _open_cycle(store, SID, acts=5)

    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv)

    assert (result.rc, result.spawns) == (2, [])
    assert _acts(store, SID) == 5


def test_a_start_refused_for_want_of_a_working_directory_leaves_the_count_of_review_acts_what_it_was(
        machine, monkeypatch, capsys, drv):
    store = _accepted(machine, monkeypatch, SID)
    plan = _write_plan(machine, tier=_tier(1))
    _open_cycle(store, SID, acts=5)

    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv, no_workdir=True)

    assert (result.rc, result.spawns, result.engine.calls) == (2, [], [])
    assert "no working directory for a reviewer" in result.err
    assert _acts(store, SID) == 5


# --- (3) a plan that passes the check is reviewed as before ---------------------


def test_a_plan_with_stages_that_passes_the_check_is_reviewed_as_before(
        machine, monkeypatch, capsys, drv):
    store = _accepted(machine, monkeypatch, SID)
    plan = _write_plan(machine, tier=_tier(1))
    _open_cycle(store, SID, acts=3)
    rules = _recording_rules(monkeypatch)

    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv)

    assert result.rc == 0
    assert result.spawns, "the reviewers must be started"
    assert _acts(store, SID) == 3 + len(result.engine.verbs("plan-review"))
    assert _rules_ran_without_a_judge(rules)


def test_the_check_runs_once_before_the_first_reviewer_with_the_two_model_judged_rules_off(
        machine, make_rig, monkeypatch, drv):
    rig = make_rig(FakeEngine([["a"], ["b"]]), plan_path=_write_plan(machine, tier=_tier(1)))
    order: list[str] = []
    spawn, engine_run = rig.spawn, rig.engine.run
    calls = _recording_check(monkeypatch, drv, order)

    def spawning(argv):
        order.append("spawn")
        return spawn(argv)

    def asking(argv, env, script=None):
        order.append("engine")
        return engine_run(argv, env, script)

    monkeypatch.setattr(drv, "spawn_pair", spawning)
    monkeypatch.setattr(drv, "run_agentctl", asking)
    rc, _ = rig.run()

    assert rc == 0
    assert order.count("check") == 1
    assert order.index("check") < order.index("engine") < order.index("spawn")
    assert calls == [{"session_weight_class": None, "judge_enabled": False,
                      "conditions_securing_required": False}]


def test_the_check_receives_the_weight_class_and_the_securing_decision_of_the_session(
        machine, monkeypatch, capsys, drv):
    store = _accepted(machine, monkeypatch, SID)
    state = store.load(SID)
    assert state.weight_class == "SUBSTANTIVE"
    # The session decided at acceptance that its conditions must be secured; the kill switch
    # of the suite hides that decision until it is unset.
    monkeypatch.delenv("AGENTCTL_CONDITIONS_SECURING")
    state.conditions_securing_required = True
    store.save(state)
    calls = _recording_check(monkeypatch, drv)
    plan = _write_plan(machine, tier=_tier(1))

    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv)

    assert [type(call.pop("stage_order")) for call in calls] == [submission.StageOrderContext]
    assert calls == [{"session_weight_class": state.weight_class, "judge_enabled": False,
                      "conditions_securing_required": True}]
    assert result.rc == 0


# --- the two preserved behaviours (R7) -------------------------------------------


def test_preserved_case2_a_plan_submit_plan_accepts_is_reviewed(
        machine, monkeypatch, capsys, drv):
    """Passes before and after the change: a plan submit-plan accepts is reviewed, and the two
    rules a model judges report nothing for it when they are asked without a judge."""
    store = _accepted(machine, monkeypatch, SID)
    plan = _write_plan(machine, tier=_tier(1))
    state = store.load(SID)
    rules = _recording_rules(monkeypatch)

    assert _violations_of(plan, state) == []
    result = _reviewed(store, SID, plan, machine, monkeypatch, capsys, drv)

    assert (result.rc, bool(result.spawns)) == (0, True)
    assert _rules_ran_without_a_judge(rules)


def test_preserved_case9_an_order_draft_is_reviewed_and_the_check_is_not_called(
        machine, monkeypatch, capsys, drv):
    """Passes before and after the change: a draft's review is recorded with scope `order`, and
    the driver's own function that runs the check is not called for the draft."""
    plan = _draft(machine, name="plan.toml")
    engine = DraftEngine([["unit:base"]])
    spawns: list[list[str]] = []
    sha = hashlib.sha256(plan.read_bytes()).hexdigest()

    def spawn(argv):
        spawns.append(list(argv))
        return 0, canonical_stdout(review_original("pass", sha)), summary_line() + "\n"

    monkeypatch.setattr(drv, "spawn_pair", spawn)
    monkeypatch.setattr(drv, "run_agentctl", engine.run)
    monkeypatch.setattr(drv, "reviewer_workdir", lambda session, cwd: (cwd, None), raising=False)
    monkeypatch.setattr(drv, "COST_LOG", machine / "costs.jsonl")
    monkeypatch.setenv("AGENTCTL_TOPO_UNITS_DIR", str(machine / "topo"))
    calls = _recording_driver_check(monkeypatch, drv)

    rc = drv.main(["--session", SID, "--plan", str(plan)])
    capsys.readouterr()

    assert rc == 0
    assert [flag(argv, "--review-topo") for argv in spawns] == ["unit:base"]
    assert [flag(argv, "--scope") for argv in engine.verbs("plan-review")] == ["order"]
    assert calls == []


def test_a_dry_run_of_a_plan_with_a_violation_is_refused_and_starts_no_reviewer(machine, make_rig, drv):
    """A dry run is refused by the check as a real run is: exit 2, no spawn, no engine call."""
    rig = make_rig(FakeEngine([["a"]]), plan_path=_violating_plan(machine))

    rc, lines = rig.run("--dry-run")

    assert (rc, rig.spawns, rig.engine.calls) == (2, [], [])
    assert not [line for line in lines if line.startswith("TOPO-")]


# --- (6) the manual names the check ----------------------------------------------


def test_the_manual_names_the_check_the_refusal_and_the_stop():
    text = (SCRIPTS / "agentctl" / "README.md").read_text(encoding="utf-8")
    paragraph = next(line for line in text.splitlines() if line.startswith("**The driver.**"))

    assert "submission_violations" in paragraph
    assert STOP in paragraph
    assert "starts no reviewer" in paragraph
    assert "in a dry run as in a real run" in paragraph
