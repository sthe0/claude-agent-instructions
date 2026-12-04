"""A child handed a stage whose sub-plan the user approved starts executing it.

The handoff of a work dispatch carries an `approved_subplan` block -- the id of the sub-plan the
user approved plus the reconstruction and confirmation records of the planning-time agreement --
and a child that reads it enters EXECUTING of its stage with no order agreement, submission or
review of a plan of its own (`cli_common._adopt_norm_handoff`). A handoff without the block starts
as it always did. Departures from the started stage are judged against the stage's order: inside
it the child self-approves; leaving it, or needing more than the approved resources, goes to the
parent; breaking a binding condition is refused until its setter has decided.

Fixtures are real: sessions in a `FileStateStore`, handoffs written by `norm_handoff` and a spawn
driven up to the launch by `spawn-specialist.py main`. Nothing here reaches a model or a judge.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from agentctl import cli, cli_final, norm_handoff, sub_plan
from agentctl import state as state_mod
from agentctl.own_contour import OWN_CONTOUR_VERBS
from agentctl.state import Node
from agentctl.store import FileStateStore
from conftest import STAGE_OBSERVATIONS
from order_agreement_mutants import mutant  # noqa: F401  (autouse: plants ORDER_AGREEMENT_MUTANT)
from test_norm_handoff import (
    HANDOFF_ENV, SPAWN, _executing, _read_exported, _record, _spawn, _start, _write_handoff, ns,
)

RECONSTRUCTION = "the order is to split the module so each part loads alone; the check proves it"
PARENT = "asp-parent"
CHILD_HOLDER = "asp-holder"


def _sub_plan_record(stage: int = 1, method: str = "split the module") -> sub_plan.SubPlanRecord:
    record = sub_plan.SubPlanRecord(
        stage=stage, means="Edit", method=method, procedure="1. read 2. edit", conditions="- c",
        estimate=sub_plan.Estimate(minutes=30, usd=1.0, author="executor", confirmer="executor",
                                   basis="sized by the test"),
        resource_request=[{"stage": stage, "allow": ["Edit"], "add_dirs": []}])
    record.reviews = [{"kind": sub_plan.METHOD_REVIEW_KIND, "verdict": "pass", "by": "reviewer",
                       "bound_to": sub_plan.approval_digest(record)}]
    return record


def hold_subplan(store, parent_id: str = PARENT, *, user_approved: bool = True,
                 confirmed: bool = True, reconstructed: bool = True, planning: bool = False,
                 reviewed: bool = True, method: str = "split the module") -> sub_plan.SubPlanRecord:
    """Give the parent session `parent_id` stage 1's sub-plan the way a planning dispatch leaves
    it: the record, the reconstruction `plan --reconstruction` wrote and the confirmation
    `approve-stage-resources --confirm-reconstruction` wrote sit in the planning child's state and
    the parent's approvals; the user's approval is the parent's, written by `approve-subplan`."""
    record = _sub_plan_record(method=method)
    if not reviewed:
        record.reviews = []
    holder = state_mod.SessionState(
        session_id=CHILD_HOLDER, task_id="t",
        parent_link={"parent_session": parent_id, "stage_index": 1,
                     "created_at": "2026-01-01T00:00:00+00:00"})
    sub_plan.store(holder, record)
    if reconstructed:
        sub_plan.write_reconstruction(holder, 1, RECONSTRUCTION)
    store.save(holder)
    parent = store.load(parent_id)
    if confirmed:
        sub_plan.write_reconstruction_confirmation(parent, 1, parent_id, RECONSTRUCTION)
    if user_approved:
        sub_plan.write_user_approval(parent, 1, record)
    if planning:
        sub_plan.set_planning_mark(parent, 1, True)
    store.save(parent)
    return record


def spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch, parent_id: str = PARENT) -> dict:
    """The handoff record a work dispatch of stage 1 of `parent_id` exports."""
    rc, env = _spawn(monkeypatch, tmp_path, venued_fixtures_dir, parent_id, stage_index=1,
                     kind="developer")
    assert env is not None, f"setup: the spawn did not reach the launch (rc={rc})"
    return _read_exported(env[HANDOFF_ENV])[3]


@pytest.fixture
def parent(store, venued_fixtures_dir):
    _executing(store, PARENT, venued_fixtures_dir)
    return PARENT


class TestHandoff:
    """Step 1: what the record carries, and when."""

    def test_an_approved_confirmed_subplan_is_carried_with_its_records(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        record = hold_subplan(store)
        carried = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)["approved_subplan"]
        assert carried == {
            "id": sub_plan.approval_digest(record), "reconstruction": RECONSTRUCTION,
            "confirmation": {"confirmer": PARENT,
                             "reconstruction_sha256": sub_plan.reconstruction_digest(RECONSTRUCTION)}}

    def test_a_reviewed_and_confirmed_subplan_without_the_users_approval_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, user_approved=False, reviewed=True, confirmed=True)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_an_approval_of_another_sub_plan_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        """The user approved the sub-plan as it stood; the record since changed (a new id)."""
        record = hold_subplan(store)
        holder = store.load(CHILD_HOLDER)
        sub_plan.store(holder, _sub_plan_record(method="a different method"))
        holder.sub_plan_records[sub_plan.record_key(1)]["reviews"] = []
        store.save(holder)
        assert sub_plan.approval_digest(sub_plan.read(store.load(PARENT), 1, store)) \
            != sub_plan.approval_digest(record)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    @pytest.mark.parametrize("missing", ["confirmed", "reconstructed"])
    def test_an_unconfirmed_reconstruction_carries_no_block(
            self, missing, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, **{missing: False})
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_a_planning_dispatch_carries_no_block(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store, planning=True)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_a_stage_with_no_subplan_hands_the_record_it_always_did(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        record = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)
        assert "approved_subplan" not in record

    def test_unreadable_parent_records_never_refuse_the_spawn(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        """The spawn-time read of the parent's records: a failing read hands no block and the
        spawn still launches."""
        hold_subplan(store)

        def broken(*_a, **_k):
            raise OSError("state unreadable")

        monkeypatch.setattr(sub_plan, "read", broken)
        assert "approved_subplan" not in spawned_record(
            store, venued_fixtures_dir, tmp_path, monkeypatch)

    def test_the_handed_block_reaches_the_link_the_child_adopts(
            self, parent, store, venued_fixtures_dir, tmp_path, monkeypatch):
        hold_subplan(store)
        record = spawned_record(store, venued_fixtures_dir, tmp_path, monkeypatch)
        value = _write_handoff(store, record, "asp-adopter")
        link, why = norm_handoff.verify_env_value(value)
        assert why is None and link["approved_subplan"] == record["approved_subplan"]

    @pytest.mark.parametrize("damage", [
        lambda b: b.pop("id"), lambda b: b.update(reconstruction=""),
        lambda b: b["confirmation"].pop("confirmer"),
        lambda b: b.update(confirmation="yes"), lambda b: b.clear()])
    def test_a_half_written_block_is_not_adopted(self, damage, store, venued_fixtures_dir):
        record = _record(venued_fixtures_dir)
        block = {"id": "a" * 64, "reconstruction": RECONSTRUCTION,
                 "confirmation": {"confirmer": "p", "reconstruction_sha256": "b" * 64}}
        damage(block)
        record["approved_subplan"] = block
        link, why = norm_handoff.verify_env_value(_write_handoff(store, record, "asp-half"))
        assert why is None and "approved_subplan" not in link

    def test_a_handoff_without_the_block_adopts_a_link_without_the_key(
            self, store, venued_fixtures_dir):
        link, why = norm_handoff.verify_env_value(
            _write_handoff(store, _record(venued_fixtures_dir), "asp-plain"))
        assert why is None and "approved_subplan" not in link
        assert json.dumps(link)  # the link stays serializable state


def approved_block_of(confirmer: str = PARENT) -> dict:
    return {"id": "a" * 64, "reconstruction": RECONSTRUCTION,
            "confirmation": {"confirmer": confirmer,
                             "reconstruction_sha256": sub_plan.reconstruction_digest(RECONSTRUCTION)}}


def handoff_record(venued_fixtures_dir, *, block: bool = True) -> dict:
    record = _record(venued_fixtures_dir)
    if block:
        record["approved_subplan"] = approved_block_of()
    return record


def child_start(store, monkeypatch, record: dict, sid: str = "asp-child"):
    """`start` of the child engine session `sid` under the handoff `record`, the way the spawn's
    autostart runs it; returns the Directive."""
    monkeypatch.setenv(HANDOFF_ENV, _write_handoff(store, record, sid))
    directive = _start(store, sid)
    monkeypatch.delenv(HANDOFF_ENV)
    return directive


def plan_verb_call(store, sid: str, verb: str):
    """Run the plan-path verb `verb` on `sid` as the child would."""
    if verb == "classify":
        return cli.cmd_classify(ns(
            session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60, tracker_key=None,
            architectural=True, external_effect=False, new_dependency=False, public_api_change=False,
            title=None), store=store)
    if verb == "plan":
        return cli.cmd_plan(ns(session=sid), store=store)
    if verb == "submit-plan":
        return cli.cmd_submit_plan(ns(session=sid, plan="/nonexistent/plan.toml"), store=store)
    if verb == "approve":
        return cli.cmd_approve(ns(session=sid, by="agent"), store=store)
    raise AssertionError(verb)


class TestStart:
    """Step 2: the start at adoption, and the verbs a started session refuses."""

    def test_a_handoff_with_the_block_starts_the_child_executing(
            self, store, venued_fixtures_dir, monkeypatch):
        directive = child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
        state = store.load("asp-child")
        assert directive.ok and directive.action == "next_stage", directive
        assert state.node == Node.EXECUTING.value
        assert state.approval.passed and state.approval.by == norm_handoff.START_APPROVAL_BY
        assert len(state.stages) == 1 and state.plan_path is None
        assert state.stages[0].title == _record(venued_fixtures_dir)["norm"]["title"]
        assert norm_handoff.started_approved(state)
        assert [e["event"] for e in state.history].count("start_approved") == 1

    def test_a_handoff_without_the_block_starts_as_before(
            self, store, venued_fixtures_dir, monkeypatch):
        directive = child_start(store, monkeypatch, handoff_record(venued_fixtures_dir, block=False))
        state = store.load("asp-child")
        assert directive.action == "classify", directive
        assert state.node == Node.CLASSIFIED.value and not state.stages
        assert not state.approval.passed and not norm_handoff.started_approved(state)
        assert "start_approved" not in [e["event"] for e in state.history]

    def test_a_session_started_unlinked_is_started_by_the_classify_that_adopts_the_handoff(
            self, store, venued_fixtures_dir, monkeypatch):
        _start(store, "asp-late")
        assert store.load("asp-late").node == Node.CLASSIFIED.value
        monkeypatch.setenv(HANDOFF_ENV, _write_handoff(
            store, handoff_record(venued_fixtures_dir), "asp-late"))
        directive = plan_verb_call(store, "asp-late", "classify")
        state = store.load("asp-late")
        assert directive.ok and directive.action == "next_stage", directive
        assert state.node == Node.EXECUTING.value and norm_handoff.started_approved(state)

    @pytest.mark.parametrize("verb", ["classify", "plan", "submit-plan", "approve"])
    def test_a_started_session_refuses_the_plan_path_verbs_naming_the_way_on(
            self, verb, store, venued_fixtures_dir, monkeypatch):
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
        before = store.load("asp-child").to_dict()
        directive = plan_verb_call(store, "asp-child", verb)
        assert not directive.ok, directive
        assert norm_handoff.START_VERB in directive.detail
        assert all(verb_ in directive.detail for verb_ in norm_handoff.RESULT_VERBS)
        assert directive.detail == norm_handoff.started_refusal(store.load("asp-child"), verb)
        assert store.load("asp-child").to_dict() == before, "a refused verb changed the session"

    def test_the_plan_path_verbs_still_work_on_a_session_that_did_not_start_approved(
            self, store, venued_fixtures_dir, monkeypatch):
        """The exempt flows: a child under a handoff without the block, and a session nobody linked."""
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir, block=False))
        assert plan_verb_call(store, "asp-child", "classify").ok
        _start(store, "asp-plain")
        assert plan_verb_call(store, "asp-plain", "classify").ok

    def test_every_way_on_verb_is_a_command_the_child_may_run(
            self, store, venued_fixtures_dir, monkeypatch):
        for verb in norm_handoff.STARTED_WAY_ON_VERBS:
            assert verb in OWN_CONTOUR_VERBS, f"{verb!r} is not a verb of the child's own channel"
            assert verb in cli.COMMANDS, f"{verb!r} is not an engine command"
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
        state = store.load("asp-child")
        for text in (norm_handoff.STARTED_DETAIL,
                     *(norm_handoff.started_refusal(state, verb)
                       for verb in ("classify", "plan", "submit-plan", "approve"))):
            assert f"`{norm_handoff.START_VERB}`" in text

    def test_a_started_session_walks_to_resolution_with_no_plan_of_its_own(
            self, store, venued_fixtures_dir, monkeypatch):
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
        started = cli.cmd_next_stage(ns(session="asp-child"), store=store)
        assert started.ok, started
        passed = cli.cmd_record_result(ns(
            session="asp-child", status="passed", actual="ok", control="reviewed: ok",
            observation=STAGE_OBSERVATIONS[0]), store=store)
        assert passed.ok, passed
        final = cli.cmd_verify_final(ns(session="asp-child"), store=store)
        assert final.ok, final
        assert store.load("asp-child").node == Node.RESOLUTION.value

    def test_a_started_child_holds_no_venue_so_its_final_check_venue_is_not_decided_here(
            self, store, venued_fixtures_dir, monkeypatch):
        """A child started on the approved sub-plan has no plan of its own and records no
        `repo_root` or `delivery_worktree` (`_start_approved`), so every venue resolves to nothing
        for it. The final-check venue of a linked child that does hold venues (it has a plan of
        its own) is shown in `test_link_case[C01]` and in `test_check_venue.py`."""
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
        child = store.load("asp-child")
        assert (child.repo_root, child.delivery_worktree) == (None, None)
        assert child.resolve_check_venue("repo_root") is None
        assert child.resolve_check_venue("delivery") is None


# --- the resume rules and the brief: one predicate for the engine and the prompt ---------------

import test_child_session_reuse as reuse  # noqa: E402
from agentctl.stage_norm import StageNorm  # noqa: E402

EXECUTE_BRIEF = "You start executing."


@pytest.fixture
def resume_world(tmp_path, monkeypatch):
    """The environment `test_child_session_reuse` runs its re-dispatch tests in."""
    for name in reuse._AMBIENT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agentctl-test-session")
    config = tmp_path / "config"
    for kind in ("thinker", "developer", "code-reviewer"):
        skill = config / "skills" / kind
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"# stub {kind} skill for tests\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(config))
    norms = tmp_path / "asp-norms"
    norms.mkdir()
    monkeypatch.setenv("AGENTCTL_NORM_ROOTS", str(norms))
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")


class Dispatch:
    """One spawn for the gate-suite parent run up to the launch: its env and the brief it built."""

    def __init__(self, spawned, prompts: list[str]):
        self.spawned, self.prompt = spawned, prompts[-1]

    @property
    def child(self) -> str:
        return self.spawned.env[reuse.OWN_ENV]

    @property
    def says_execute(self) -> bool:
        return EXECUTE_BRIEF in self.prompt


def dispatch(monkeypatch, home, workdir, *, kind: str = "developer", extra=()) -> Dispatch:
    """One spawn of the stage's work (stage 1 is executed by `spawn:developer`); `kind` and
    `extra` (more argv) let a test dispatch a review or a planning consult on the same stage."""
    spawn = reuse._load_spawn()
    prompts: list[str] = []
    real = spawn.assemble_prompt

    def spy(*args, **kwargs):
        prompts.append(real(*args, **kwargs))
        return prompts[-1]

    monkeypatch.setattr(spawn, "assemble_prompt", spy)
    monkeypatch.setattr(spawn.shutil, "which", lambda *a, **k: "/usr/bin/claude")

    def launch(cmd, env=None, cwd=None, **kw):
        raise reuse._Launched(list(cmd), dict(env or {}), cwd)

    monkeypatch.setattr(spawn.proc_tree, "launch_supervised", launch)
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        argv = reuse._spawn_argv(home, workdir, reuse.STAGE)
        argv[argv.index("--kind") + 1] = kind
        rc = spawn.main(argv + list(extra))
    except reuse._Launched as launched:
        return Dispatch(reuse.Spawned(launched.cmd, launched.env, launched.cwd), prompts)
    raise AssertionError(f"setup: the spawn did not reach the launch (rc={rc})")


def parent_at_executing_through_the_verbs(home, venued_fixtures_dir) -> FileStateStore:
    """The parent `reuse._parent_session` builds, but with the venued plan, which `submit-plan`
    accepts: every verb is ok and the session stands at EXECUTING stage 1 (the shared fixture's
    own plan fails verification and leaves the parent at PLANNING)."""
    root = reuse._state_dir(home)
    steps = [
        ("start", dict(session=reuse.PARENT, task="parent", goal="g", done_criterion="dc", host="claude")),
        ("classify", dict(session=reuse.PARENT, architectural=True, changed_lines=200,
                          wall_clock_min=60, host="claude")),
        ("plan", dict(session=reuse.PARENT)),
        ("submit-plan", dict(session=reuse.PARENT, plan=str(venued_fixtures_dir / "plan_two_stage.toml"))),
        ("approve", dict(session=reuse.PARENT, by="user")),
        ("partition", dict(session=reuse.PARENT)),
        ("next-stage", dict(session=reuse.PARENT)),
    ]
    for verb, flags in steps:
        assert reuse._cli(root, verb, **flags)["ok"], f"setup: {verb} was refused"
    store = FileStateStore(root)
    assert store.load(reuse.PARENT).node == Node.EXECUTING.value
    return store


def started_child(monkeypatch, tmp_path, venued_fixtures_dir=None):
    """A parent holding the approved sub-plan, its first dispatch, and the child engine session
    started under that dispatch's handoff (the transcript a resume needs is written). With
    `venued_fixtures_dir` the parent is built at EXECUTING through the verbs."""
    home, workdir = tmp_path / "home", tmp_path / "work"
    store = (reuse._parent_session(home) if venued_fixtures_dir is None
             else parent_at_executing_through_the_verbs(home, venued_fixtures_dir))
    hold_subplan(store, reuse.PARENT)
    first = dispatch(monkeypatch, home, workdir)
    assert first.says_execute, "setup: a first dispatch of the approved sub-plan must say execute"
    child_store = reuse._start_child_engine(monkeypatch, home, first.spawned)
    reuse._write_transcript(workdir, first.child)
    state = child_store.load(first.child)
    assert norm_handoff.started_approved(state), "setup: the child engine did not start"
    return home, workdir, first, child_store


def parent_changes_the_subplan(store) -> None:
    """The parent's sub-plan record is now another than the one the user approved."""
    holder = store.load(CHILD_HOLDER)
    sub_plan.store(holder, _sub_plan_record(method="a different method"))
    holder.sub_plan_records[sub_plan.record_key(1)]["reviews"] = []
    store.save(holder)


class TestResume:
    """R2 and R3: a re-dispatch keeps or withdraws the start, and the brief agrees with the engine."""

    def test_a_fresh_dispatch_says_execute_and_the_engine_starts(self, resume_world, tmp_path, monkeypatch):
        _home, _workdir, first, child_store = started_child(monkeypatch, tmp_path)
        assert first.says_execute
        assert norm_handoff.started_approved(child_store.load(first.child))

    def test_the_started_brief_names_each_departure_the_engine_handles(
            self, resume_world, tmp_path, monkeypatch):
        """Each line the brief gives a started child about leaving the course is one behaviour of
        `TestDepartures` / the binding-condition tests: the plan-less `replan`, the comparison of a
        `--plan`, the route to the parent and the setter's decision on a broken condition."""
        _home, _workdir, first, _child_store = started_child(monkeypatch, tmp_path)
        prompt = " ".join(first.prompt.split())
        for verb in norm_handoff.DEPARTURE_VERBS:
            assert f"`{verb}`" in prompt, verb
        for phrase in ("with no `--plan`", "is refused (use the plan-less `replan`)",
                       f"return `{norm_handoff.LEAVE_ORDER_MARKER}`", "`replan --breaks-condition <id>`",
                       "do not decide it yourself", "The replan ceiling is routed to the parent"):
            assert phrase in prompt, phrase

    def test_resume_with_the_parent_unreadable_keeps_the_adopted_block(
            self, resume_world, tmp_path, monkeypatch):
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        held = norm_handoff.approved_block(child_store.load(first.child).parent_link)

        def broken(*_a, **_k):
            raise OSError("parent state unreadable")

        monkeypatch.setattr(sub_plan, "read", broken)
        second = dispatch(monkeypatch, home, workdir)
        assert second.child == first.child, "the re-dispatch did not resume the child"
        state = child_store.load(first.child)
        assert norm_handoff.approved_block(state.parent_link) == held, (
            "BEHAVIOUR: an unreadable parent overwrote the adopted block")
        assert norm_handoff.started_approved(state) and state.node == Node.EXECUTING.value
        assert second.says_execute
        link, why = norm_handoff.verify_env_value(second.spawned.env[HANDOFF_ENV])
        assert why is None and link["approved_subplan"] == held

    def test_resume_where_the_parent_holds_no_approved_record_drops_the_block_and_the_start(
            self, resume_world, tmp_path, monkeypatch):
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        parent_changes_the_subplan(child_store)
        second = dispatch(monkeypatch, home, workdir)
        assert second.child == first.child
        state = child_store.load(first.child)
        assert norm_handoff.approved_block(state.parent_link) is None, (
            "BEHAVIOUR: the child kept a block the parent no longer holds")
        assert not second.says_execute and not norm_handoff.started_approved(state)
        assert (state.node, state.stages, state.approval.passed) == (Node.CLASSIFIED.value, [], False)
        assert [e for e in state.history if e["event"] == "norm_handoff_refreshed"][-1][
            "start_withdrawn"] is True

    def test_a_withdrawn_start_files_the_difficulty_open_over_it(
            self, resume_world, tmp_path, monkeypatch):
        """The child failed its stage and declared a difficulty; the parent then changed the
        sub-plan. The restarted session holds no open record (nothing could close it) and the
        record is filed, not lost."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        child = first.child
        assert cli.cmd_next_stage(ns(session=child), store=child_store).ok
        cli.cmd_record_result(ns(session=child, status="failed", actual="boom"), store=child_store)
        cli.cmd_declare(ns(session=child, expected="e", actual="a", mismatch="m"), store=child_store)
        before = child_store.load(child)
        assert before.node == Node.DIAGNOSING.value and before.difficulty is not None
        parent_changes_the_subplan(child_store)
        dispatch(monkeypatch, home, workdir)
        state = child_store.load(child)
        assert not norm_handoff.started_approved(state) and state.node == Node.CLASSIFIED.value
        assert state.difficulty is None and state.difficulty_stack == [], (
            "BEHAVIOUR: a withdrawn start left a difficulty open at CLASSIFIED")
        assert [d["uid"] for d in state.closed_difficulties] == [before.difficulty.uid]

    def _withdrawn_after_escalating(self, monkeypatch, tmp_path, venued_fixtures_dir):
        """The child routed its difficulty to the parent's norm, the parent (built at EXECUTING
        through the verbs) has not adopted it, and a re-dispatch under another sub-plan withdraws
        the start (which files the record)."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path, venued_fixtures_dir)
        uid = _escalate(child_store, first.child)
        parent_changes_the_subplan(child_store)
        dispatch(monkeypatch, home, workdir)
        withdrawn = child_store.load(first.child)
        assert withdrawn.difficulty is None and [d["uid"] for d in withdrawn.closed_difficulties] == [uid]
        return FileStateStore(reuse._state_dir(home)), child_store, first.child, uid

    def test_an_escalation_filed_by_a_withdrawn_start_is_an_orphan_and_the_adopt_verb_adopts_it(
            self, resume_world, tmp_path, monkeypatch, venued_fixtures_dir):
        """The parent's orphan gate lists the filed escalation; the real `adopt-escalation` verb,
        run from a parent built through the verbs at EXECUTING, adopts it into a difficulty of the
        parent's own, after which the orphan list is empty."""
        parent_store, child_store, child, uid = self._withdrawn_after_escalating(
            monkeypatch, tmp_path, venued_fixtures_dir)
        withdrawn = child_store.load(child)
        parent = parent_store.load(reuse.PARENT)
        assert parent.node == Node.EXECUTING.value
        assert [(o["child_session"], o["child_uid"]) for o in gates.escalation_orphans(parent, [withdrawn])] == [
            (child, uid)], "BEHAVIOUR: a withdrawn start hid an unadopted escalation from the orphan gate"
        adopted = cli.cmd_adopt_escalation(ns(session=reuse.PARENT, child=child), store=parent_store)
        assert adopted.action == "investigate" and adopted.marker == "OVERCOME-DIFFICULTY", adopted
        after = parent_store.load(reuse.PARENT)
        assert after.node == Node.DIAGNOSING.value
        assert after.difficulty.escalated_from["child_uid"] == uid
        assert gates.escalation_orphans(after, [withdrawn]) == []

    def test_a_filed_record_is_no_orphan_once_the_parent_adopted_it(
            self, resume_world, tmp_path, monkeypatch, venued_fixtures_dir):
        parent_store, child_store, child, uid = self._withdrawn_after_escalating(
            monkeypatch, tmp_path, venued_fixtures_dir)
        withdrawn = child_store.load(child)
        adopted = cli.cmd_adopt_escalation(ns(session=reuse.PARENT, child=child), store=parent_store)
        assert adopted.action == "investigate", adopted
        parent = parent_store.load(reuse.PARENT)
        assert gates.escalation_orphans(parent, [withdrawn]) == []
        assert gates.child_escalations(parent.stage(1), withdrawn, parent)[0] == []

    def test_a_filed_record_that_never_escalated_is_no_orphan(
            self, resume_world, tmp_path, monkeypatch):
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        child = first.child
        assert cli.cmd_next_stage(ns(session=child), store=child_store).ok
        cli.cmd_record_result(ns(session=child, status="failed", actual="boom"), store=child_store)
        cli.cmd_declare(ns(session=child, expected="e", actual="a", mismatch="m"), store=child_store)
        parent_changes_the_subplan(child_store)
        dispatch(monkeypatch, home, workdir)
        withdrawn = child_store.load(child)
        assert [d["uid"] for d in withdrawn.closed_difficulties] and withdrawn.difficulty is None
        parent = FileStateStore(reuse._state_dir(home)).load(reuse.PARENT)
        assert gates.escalation_orphans(parent, [withdrawn]) == []

    def test_a_later_replan_of_the_child_is_not_made_a_norm_mismatch_by_an_older_filed_escalation(
            self, resume_world, tmp_path, monkeypatch, venued_fixtures_dir):
        """The dispatch route reads the difficulty the child holds when its REPLAN arrives, not
        what it filed earlier: the filed escalation stays the parent's to adopt, and the REPLAN
        stays the ordinary one."""
        parent_store, child_store, child, uid = self._withdrawn_after_escalating(
            monkeypatch, tmp_path, venued_fixtures_dir)
        parent = parent_store.load(reuse.PARENT)
        stderr = f"spawn-specialist: transcript=/nowhere/projects/{child}.jsonl\n"
        mismatch, _reason = cli_dispatch._child_norm_mismatch(parent, child_store, parent.stage(1), stderr)
        assert mismatch is None, "BEHAVIOUR: an older filed escalation became this REPLAN's norm_mismatch"
        verified, why = cli_common._verify_child_escalation(
            parent, parent.stage(1), child, child_store.load(child))
        assert verified is not None and verified["child_uid"] == uid, why

    def test_an_escalation_filed_by_an_effort_return_is_an_orphan_the_parent_adopts(
            self, resume_world, tmp_path, monkeypatch, venued_fixtures_dir):
        """`_effort_return` files the open record as a withdrawn start does, so an escalation the
        child routed from that cycle is the parent's orphan, adopted by the real verb. This drives
        the function directly from DIAGNOSING; the `submit-plan` / `order-submit` verbs that call it
        are not run here (by reading the code, not tested)."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path, venued_fixtures_dir)
        child = first.child
        uid = _escalate(child_store, child)
        state = child_store.load(child)
        assert state.node == Node.DIAGNOSING.value
        cli_common._effort_return(state, "first_plan_return")
        child_store.save(state)
        parent_store = FileStateStore(reuse._state_dir(home))
        assert [o["child_uid"] for o in gates.escalation_orphans(
            parent_store.load(reuse.PARENT), [child_store.load(child)])] == [uid]
        adopted = cli.cmd_adopt_escalation(ns(session=reuse.PARENT, child=child), store=parent_store)
        assert adopted.action == "investigate", adopted
        assert gates.escalation_orphans(
            parent_store.load(reuse.PARENT), [child_store.load(child)]) == []

    def test_a_resume_under_the_same_block_keeps_the_start_and_says_execute(
            self, resume_world, tmp_path, monkeypatch):
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        second = dispatch(monkeypatch, home, workdir)
        state = child_store.load(first.child)
        assert second.says_execute and norm_handoff.started_approved(state)
        assert state.node == Node.EXECUTING.value

    def test_a_norm_changed_resume_wipes_the_approval_and_the_predicate_says_no(
            self, resume_world, tmp_path, monkeypatch):
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        parent_store = FileStateStore(reuse._state_dir(home))
        parent = parent_store.load(reuse.PARENT)
        parent.stage(1).title += " (the artifact its criterion names is produced here)"
        parent_store.save(parent)
        block = norm_handoff.approved_block(child_store.load(first.child).parent_link)
        record = norm_handoff.build_record(
            parent_session=reuse.PARENT, stage_index=1, kind="thinker",
            norm=StageNorm.from_stage(parent.stage(1)), grants=[], depth=1, parent_lineage=None,
            approved_subplan=block)
        path, sha = norm_handoff.write_record(parent_store.root, record)
        prior = child_store.load(first.child)
        assert not norm_handoff.child_starts_approved(record, prior), (
            "BEHAVIOUR: a norm-changed resume would still be told to execute")
        reuse._load_spawn().refresh_resumed_child_link(
            child_store, prior, norm_handoff.format_env_value(path, sha))
        state = child_store.load(first.child)
        assert (state.node, state.stages, state.approval.passed) == (Node.CLASSIFIED.value, [], False)
        assert not norm_handoff.started_approved(state)

    @pytest.mark.parametrize("situation", ["fresh", "resumed-same", "resumed-withdrawn"])
    def test_the_brief_and_the_engine_agree_on_whether_the_child_started(
            self, situation, resume_world, tmp_path, monkeypatch):
        """The start (engine) and the 'execute' brief read one predicate: whatever the engine
        did with the child, the brief says the same."""
        if situation == "fresh":
            home, workdir = tmp_path / "home", tmp_path / "work"
            store = reuse._parent_session(home)
            hold_subplan(store, reuse.PARENT)
            spawned = dispatch(monkeypatch, home, workdir)
            child_store = reuse._start_child_engine(monkeypatch, home, spawned.spawned)
        else:
            home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
            if situation == "resumed-withdrawn":
                parent_changes_the_subplan(child_store)
            spawned = dispatch(monkeypatch, home, workdir)
        engine_started = norm_handoff.started_approved(child_store.load(spawned.child))
        assert spawned.says_execute == engine_started, (
            f"BEHAVIOUR: {situation}: the brief says execute={spawned.says_execute} while the engine "
            f"started={engine_started}")
        assert engine_started == (situation != "resumed-withdrawn")


NOT_EXECUTORS = [
    pytest.param("code-reviewer", (), id="code-reviewer"),
    pytest.param("thinker", (), id="thinker"),
    pytest.param("developer", ("--planning-only",), id="planning-only-developer"),
]


class TestOnlyTheExecutorIsHanded:
    """The block starts a child on the stage's work, so only the spawn that carries the stage out
    gets it: every route by which it reaches a child (first spawn, resume, the held block kept when
    the parent is unreadable, `--prompt-only`, `--dry-run`) is read for the spawn's kind and its
    `--planning-only` flag."""

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS)
    def test_a_spawn_that_is_not_the_executors_work_gets_no_block_and_no_start(
            self, kind, extra, resume_world, tmp_path, monkeypatch):
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        spawned = dispatch(monkeypatch, home, workdir, kind=kind, extra=extra)
        _path, _sha, _data, record = _read_exported(spawned.spawned.env[HANDOFF_ENV])
        assert "approved_subplan" not in record
        assert not spawned.says_execute
        child_store = reuse._start_child_engine(monkeypatch, home, spawned.spawned)
        assert not norm_handoff.started_approved(child_store.load(spawned.child))
        assert child_store.load(spawned.child).node == Node.CLASSIFIED.value

    def test_a_session_scoped_spawn_naming_no_stage_is_unlinked_and_never_starts_a_child(
            self, resume_world, tmp_path, monkeypatch):
        """`--session` without `--stage-index` names no stage, so no handoff record (and no
        sub-plan block) is built: the child is not linked and the start rule is never reached,
        not on the first spawn and not on a re-dispatch of the same shape."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        for _ in range(2):
            spawned = reuse._spawn(monkeypatch, home, workdir, stage_index=None)
            assert HANDOFF_ENV not in spawned.env and reuse.OWN_ENV not in spawned.env
            assert EXECUTE_BRIEF not in reuse._load_spawn().assembled_prompt(
                reuse._spawn_argv(home, workdir, None))
        assert norm_handoff.read_child_session(
            reuse._state_dir(home), reuse.PARENT, reuse.STAGE) is None

    def test_the_executors_work_spawn_still_gets_both(self, resume_world, tmp_path, monkeypatch):
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        spawned = dispatch(monkeypatch, home, workdir)
        record = _read_exported(spawned.spawned.env[HANDOFF_ENV])[3]
        assert norm_handoff.approved_block(record) is not None and spawned.says_execute

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS)
    def test_the_work_spawn_after_such_a_spawn_starts_on_a_session_of_its_own(
            self, kind, extra, resume_world, tmp_path, monkeypatch):
        """A consult (or a review) leaves a linked engine session at CLASSIFIED and its
        transcript, recorded as the stage's child. The executor's work spawn, handed the block,
        does not resume it: it gets a session that starts, the brief says execute, and the earlier
        session is left as it was."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        first = dispatch(monkeypatch, home, workdir, kind=kind, extra=extra)
        child_store = reuse._start_child_engine(monkeypatch, home, first.spawned)
        reuse._write_transcript(workdir, first.child)
        before = child_store.load(first.child).to_dict()
        work = dispatch(monkeypatch, home, workdir)
        assert work.child != first.child, "BEHAVIOUR: the work spawn resumed the consult's session"
        assert work.spawned.option("--resume") is None
        assert work.says_execute
        reuse._start_child_engine(monkeypatch, home, work.spawned)
        state = child_store.load(work.child)
        assert norm_handoff.started_approved(state) and state.node == Node.EXECUTING.value
        assert child_store.load(first.child).to_dict() == before
        reuse._write_transcript(workdir, work.child)
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == work.child and again.says_execute, (
            "a re-dispatch of the executor must resume the session the work spawn started")

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS)
    def test_the_prompt_only_and_dry_run_routes_of_the_work_spawn_after_such_a_spawn_say_execute(
            self, kind, extra, resume_world, tmp_path, monkeypatch, capsys):
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        first = dispatch(monkeypatch, home, workdir, kind=kind, extra=extra)
        child_store = reuse._start_child_engine(monkeypatch, home, first.spawned)
        reuse._write_transcript(workdir, first.child)
        before = child_store.load(first.child).to_dict()
        spawn = reuse._load_spawn()
        argv = reuse._spawn_argv(home, workdir, reuse.STAGE)
        argv[argv.index("--kind") + 1] = "developer"
        assert EXECUTE_BRIEF in spawn.assembled_prompt(argv)
        monkeypatch.setattr(spawn.shutil, "which", lambda *a, **k: "/usr/bin/claude")
        assert spawn.main(argv + ["--dry-run"]) == 0
        out = capsys.readouterr().out
        assert EXECUTE_BRIEF in out and '"approved_subplan"' in out
        assert child_store.load(first.child).to_dict() == before
        record = norm_handoff.read_child_session(child_store.root, reuse.PARENT, 1)
        owner = None if kind in ("code-reviewer", "thinker") else first.child
        assert (record or {}).get("session") == owner, "a dry run took over the stage's child record"

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS + [pytest.param("developer", (), id="executor")])
    def test_the_prompt_only_and_dry_run_routes_agree_with_the_launch(
            self, kind, extra, resume_world, tmp_path, monkeypatch, capsys):
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        workdir.mkdir()
        spawn = reuse._load_spawn()
        argv = reuse._spawn_argv(home, workdir, reuse.STAGE)
        argv[argv.index("--kind") + 1] = kind
        executes = kind == "developer" and not extra
        assert (EXECUTE_BRIEF in spawn.assembled_prompt(argv + list(extra))) == executes
        monkeypatch.setattr(spawn.shutil, "which", lambda *a, **k: "/usr/bin/claude")
        assert spawn.main(argv + list(extra) + ["--dry-run"]) == 0
        out = capsys.readouterr().out
        assert (EXECUTE_BRIEF in out) == executes
        assert ('"approved_subplan"' in out) == executes

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS)
    def test_a_spawn_that_is_not_the_executor_leaves_the_started_child_alone(
            self, kind, extra, resume_world, tmp_path, monkeypatch):
        """The executor's started session is neither resumed by such a spawn (its start withdrawn
        and its stages cleared) nor displaced as the stage's child: a re-dispatch of the executor
        resumes it and says execute."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        before = child_store.load(first.child).to_dict()
        other = dispatch(monkeypatch, home, workdir, kind=kind, extra=extra)
        assert other.child != first.child
        assert not other.says_execute
        assert child_store.load(first.child).to_dict() == before
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == first.child and again.says_execute
        assert norm_handoff.started_approved(child_store.load(first.child))

    @pytest.mark.parametrize("kind, extra", NOT_EXECUTORS)
    def test_the_held_block_is_not_kept_for_such_a_spawn_when_the_parent_is_unreadable(
            self, kind, extra, resume_world, tmp_path, monkeypatch):
        _home, _workdir, first, child_store = started_child(monkeypatch, tmp_path)
        prior = child_store.load(first.child)

        def broken(*_a, **_k):
            raise OSError("parent state unreadable")

        monkeypatch.setattr(sub_plan, "read", broken)
        keep = reuse._load_spawn().keep_held_block_when_parent_unreadable
        record: dict = {}
        keep(record, prior, reuse.PARENT, 1, child_store, hand_subplan=False)
        assert record == {}, "an unreadable parent put the block on a spawn that is not the executor's"
        keep(record, prior, reuse.PARENT, 1, child_store, hand_subplan=True)
        assert norm_handoff.approved_block(record) is not None

    def test_the_rule_names_the_kind_the_flag_and_the_stages_executor(self):
        rule = reuse._load_spawn().hands_approved_subplan
        assert rule("developer", False, "spawn:developer")
        assert not rule("developer", True, "spawn:developer")
        assert not rule("developer", False, "spawn:tech-writer")
        assert not rule("developer", False, "in_thread")
        assert not rule("developer", False, None)
        assert not rule("code-reviewer", False, "spawn:code-reviewer")
        assert not rule("thinker", False, "spawn:thinker")


# --- the session a spawn takes: the table of `norm_handoff.session_choice` -------------------------

def _prior(kind: str):
    """The engine state of a session a spawn can find for the stage, in the shapes of the table
    (README, Resume): None for a session whose engine never started."""
    if kind == "never-started":
        return None
    other_block = {**approved_block_of(), "id": "b" * 64}
    started = kind.startswith("started")
    link = None if kind.startswith("unlinked") else {
        "norm_digest": "n2" if kind == "started-other-norm" else "n1",
        **({"approved_subplan": other_block if kind == "started-other-block" else approved_block_of()}
           if started else {})}
    state = state_mod.SessionState(session_id="prior", task_id="t", parent_link=link)
    state.node = Node.EXECUTING.value if started or kind == "unlinked-executing" else Node.CLASSIFIED.value
    if started:
        state.approval = state_mod.GateRecord(
            "plan_approval", armed=True, passed=True, by=norm_handoff.START_APPROVAL_BY)
    return state


CHOICE_TABLE = [
    # (state found, handed a block, the executor's work spawn, expected choice)
    ("linked-unstarted", True, True, norm_handoff.FRESH),
    ("started-same", True, True, norm_handoff.RESUME),
    ("started-other-block", True, True, norm_handoff.FRESH),
    ("started-other-norm", True, True, norm_handoff.FRESH),
    ("unlinked-classified", True, True, norm_handoff.RESUME),
    ("unlinked-executing", True, True, norm_handoff.FRESH),
    ("never-started", True, True, norm_handoff.RESUME),
    *[(kind, False, True, norm_handoff.RESUME) for kind in (
        "linked-unstarted", "started-same", "started-other-block", "started-other-norm",
        "unlinked-classified", "unlinked-executing", "never-started")],
    *[(kind, False, False, norm_handoff.RESUME) for kind in (
        "linked-unstarted", "unlinked-classified", "unlinked-executing", "never-started")],
    *[(kind, False, False, norm_handoff.FRESH_LEAVING) for kind in (
        "started-same", "started-other-block", "started-other-norm")],
]


@pytest.mark.parametrize("kind, block, executor, expected", CHOICE_TABLE)
def test_session_choice_is_the_table_of_the_readme(kind, block, executor, expected):
    handoff = {"norm_digest": "n1", **({"approved_subplan": approved_block_of()} if block else {})}
    assert norm_handoff.session_choice(
        handoff, _prior(kind), found=True, is_executor_work=executor) == expected
    assert norm_handoff.session_choice(
        handoff, None, found=False, is_executor_work=executor) == norm_handoff.FRESH


KIND_TABLE = [
    # (the spawn's kind, review, executor's work, block handed, kind in the child-session record,
    #  kind in the adopted link or "-" for a link naming none or no linked state, choice)
    ("code-reviewer", True, False, False, "developer", "-", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, None, "developer", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, "developer", "developer", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, "thinker", "-", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, None, "-", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, "code-reviewer", "-", norm_handoff.FRESH_LEAVING),
    ("code-reviewer", True, False, False, None, "code-reviewer", norm_handoff.FRESH_LEAVING),
    ("thinker", True, False, False, "thinker", "-", norm_handoff.FRESH_LEAVING),
    ("thinker", True, False, True, "thinker", "-", norm_handoff.FRESH_LEAVING),
    ("developer", False, True, False, "code-reviewer", "-", norm_handoff.FRESH),
    ("developer", False, True, True, "code-reviewer", "-", norm_handoff.FRESH),
    ("developer", False, True, False, "developer", "-", norm_handoff.RESUME),
    ("developer", False, True, False, None, "-", norm_handoff.RESUME),
    ("planner", False, False, False, "developer", "-", norm_handoff.FRESH_LEAVING),
    ("planner", False, False, False, "planner", "-", norm_handoff.RESUME),
    # a --planning-only consult is a spawn that is not the executor's work
    ("developer", False, False, False, "developer", "-", norm_handoff.RESUME),
    ("developer", False, False, False, "planner", "-", norm_handoff.FRESH_LEAVING),
]


@pytest.mark.parametrize("spawn_kind", ["code-reviewer", "thinker"])
def test_a_review_never_takes_the_stage_record_even_where_no_session_was_found(spawn_kind):
    """A review that finds nothing is still FRESH_LEAVING: a FRESH choice writes the stage's
    child record, and the next developer dispatch would resume the reviewer's session."""
    handoff = {"norm_digest": "n1", "kind": spawn_kind}
    assert norm_handoff.session_choice(
        handoff, None, found=False, is_executor_work=False, is_review=True) == norm_handoff.FRESH_LEAVING


@pytest.mark.parametrize("spawn_kind, review, executor, block, recorded, link_kind, expected", KIND_TABLE)
def test_a_spawn_never_resumes_a_session_another_kind_started(
        spawn_kind, review, executor, block, recorded, link_kind, expected):
    """The kind comes from the stage's child-session record (what the spawner wrote), not only
    from the link the session adopted: a session whose engine never started names none there."""
    handoff = {"norm_digest": "n1", "kind": spawn_kind,
               **({"approved_subplan": approved_block_of()} if block else {})}
    prior = _prior("linked-unstarted")
    if link_kind != "-":
        prior.parent_link["kind"] = link_kind
    assert norm_handoff.session_choice(
        handoff, prior, found=True, is_executor_work=executor, is_review=review,
        recorded_kind=recorded) == expected
    never_started = None if link_kind == "-" else prior
    if never_started is None:
        assert norm_handoff.session_choice(
            handoff, None, found=True, is_executor_work=executor, is_review=review,
            recorded_kind=recorded) == expected


@pytest.mark.parametrize("kind", ["linked-unstarted", "started-same", "started-other-block",
                                  "started-other-norm", "unlinked-classified", "unlinked-executing",
                                  "never-started"])
def test_a_block_is_resumed_exactly_where_the_start_predicate_holds(kind):
    """The resume choice of a spawn handed the block and the brief's 'execute' are one predicate."""
    handoff = {"norm_digest": "n1", "approved_subplan": approved_block_of()}
    prior = _prior(kind)
    resumed = norm_handoff.session_choice(
        handoff, prior, found=True, is_executor_work=True) == norm_handoff.RESUME
    assert resumed == norm_handoff.child_starts_approved(handoff, prior)


def _escalate(child_store, child: str) -> str:
    """The child fails its stage and routes the difficulty to the parent's norm; returns its uid."""
    assert cli.cmd_next_stage(ns(session=child), store=child_store).ok
    cli.cmd_record_result(ns(session=child, status="failed", actual="boom"), store=child_store)
    cli.cmd_declare(ns(session=child, expected="e", actual="a", mismatch="m"), store=child_store)
    cli.cmd_investigate(ns(session=child, localized_expectation="le", localized_actual="la",
                           hypotheses=["h1", "h2"]), store=child_store)
    returned = cli.cmd_critique(ns(
        session=child, functional_ground="fg", replanning_task="rt", failure_address="normative",
        norm_targets=["parent"], cause_category="implementation_defect", machinery_induced="false",
        mechanism="none", functional_place="verification"), store=child_store)
    assert returned.marker == "REPLAN", returned
    return child_store.load(child).difficulty.uid


def _left_session_holds_no_gate(parent_store, child_store, left: str, *, escalated_uid=None) -> None:
    """A linked child that was left (not resumed, never resolved) is still listed as the parent's
    child but holds none of the parent's gates: only an escalation it filed is the parent's to
    adopt (`escalation_orphans`)."""
    parent = parent_store.load(reuse.PARENT)
    children = cli_common._linked_children(child_store, reuse.PARENT)
    assert left in {c.session_id for c in children}
    assert child_store.load(left).node != Node.RESOLVED.value
    assert [(o["child_session"], o["child_uid"]) for o in gates.escalation_orphans(parent, children)] == (
        [(left, escalated_uid)] if escalated_uid else [])


class TestSessionChoice:
    """Each cell of the table the spawn's code decides, through a real spawn up to the launch."""

    @pytest.mark.parametrize("review_kind", ["code-reviewer", "thinker"])
    def test_a_review_of_a_stage_whose_developer_ran_linked_gets_a_fresh_session_not_the_developers(
            self, review_kind, resume_world, tmp_path, monkeypatch):
        """The developer's session holds its own work in context: a reviewer that resumed it would
        read the implementation turn, not the delivery; it neither resumes it nor takes the stage's
        child record, so the developer's re-dispatch still resumes its own session."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        reuse._parent_session(home)
        first = dispatch(monkeypatch, home, workdir)
        child_store = reuse._start_child_engine(monkeypatch, home, first.spawned)
        reuse._write_transcript(workdir, first.child)
        before = child_store.load(first.child).to_dict()
        review = dispatch(monkeypatch, home, workdir, kind=review_kind)
        assert review.child != first.child, (
            f"BEHAVIOUR: the {review_kind} resumed the developer's session: "
            f"{review.spawned.session_args()}")
        assert "--resume" not in review.spawned.cmd
        assert child_store.load(first.child).to_dict() == before
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == first.child and again.spawned.option("--resume") == first.child

    @pytest.mark.parametrize("review_kind", ["code-reviewer", "thinker"])
    def test_a_developer_dispatch_after_a_review_gets_a_session_of_its_own_not_the_reviewers(
            self, review_kind, resume_world, tmp_path, monkeypatch):
        """With no developer session yet, the review writes no stage record, so the developer that
        follows has nothing of the reviewer's to resume, takes the record, and its own
        re-dispatch then resumes it."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        reuse._parent_session(home)
        review = dispatch(monkeypatch, home, workdir, kind=review_kind)
        reuse._write_transcript(workdir, review.child)
        assert norm_handoff.read_child_session(reuse._state_dir(home), reuse.PARENT, reuse.STAGE) is None, (
            f"BEHAVIOUR: the {review_kind} wrote the stage's child record")
        developer = dispatch(monkeypatch, home, workdir)
        assert developer.child != review.child, (
            f"BEHAVIOUR: the developer resumed the {review_kind}'s session: {developer.spawned.session_args()}")
        assert "--resume" not in developer.spawned.cmd
        reuse._write_transcript(workdir, developer.child)
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == developer.child and again.spawned.option("--resume") == developer.child

    def test_a_review_of_a_developer_session_whose_engine_never_started_gets_a_fresh_session(
            self, resume_world, tmp_path, monkeypatch):
        """That session holds no link, so the link names no kind; the child-session record does."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        reuse._parent_session(home)
        first = dispatch(monkeypatch, home, workdir)
        reuse._write_transcript(workdir, first.child)
        review = dispatch(monkeypatch, home, workdir, kind="code-reviewer")
        assert review.child != first.child, (
            f"BEHAVIOUR: the reviewer resumed the developer's session: {review.spawned.session_args()}")
        assert "--resume" not in review.spawned.cmd
        recorded = norm_handoff.read_child_session(reuse._state_dir(home), reuse.PARENT, reuse.STAGE)
        assert (recorded["session"], recorded["kind"]) == (first.child, "developer")
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == first.child and again.spawned.option("--resume") == first.child

    @pytest.mark.parametrize("escalated", [False, True], ids=["plain", "escalated-to-the-parent"])
    def test_a_second_approved_subplan_gets_a_fresh_session_that_executes_not_the_one_started_on_the_first(
            self, escalated, resume_world, tmp_path, monkeypatch):
        """Row 4: the child started on block X; the parent has since had Y approved (the norm is
        unchanged). The work spawn is not told to plan on X's session: it gets a session that
        starts on Y and takes the child record; X stays linked and as it was, with its
        escalation, if it made one, still the parent's to adopt."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        old = norm_handoff.approved_block(child_store.load(first.child).parent_link)
        uid = _escalate(child_store, first.child) if escalated else None
        parent_store = FileStateStore(reuse._state_dir(home))
        hold_subplan(parent_store, reuse.PARENT, method="the method the user approved afterwards")
        before = child_store.load(first.child).to_dict()
        second = dispatch(monkeypatch, home, workdir)
        assert second.child != first.child, "BEHAVIOUR: the work spawn resumed the session started on block X"
        assert second.spawned.option("--resume") is None and second.says_execute
        reuse._start_child_engine(monkeypatch, home, second.spawned)
        state = child_store.load(second.child)
        assert norm_handoff.started_approved(state) and state.node == Node.EXECUTING.value
        assert norm_handoff.approved_block(state.parent_link)["id"] != old["id"]
        assert child_store.load(first.child).to_dict() == before
        assert norm_handoff.read_child_session(
            child_store.root, reuse.PARENT, 1)["session"] == second.child
        _left_session_holds_no_gate(parent_store, child_store, first.child, escalated_uid=uid)
        reuse._write_transcript(workdir, second.child)
        again = dispatch(monkeypatch, home, workdir)
        assert again.child == second.child and again.says_execute

    def test_the_executors_own_plan_path_session_is_left_when_the_work_spawn_is_handed_a_block_later(
            self, resume_world, tmp_path, monkeypatch):
        """Row 2: the first work spawn found the parent holding no approved sub-plan, so its child
        plans on its own. While that stays so a re-dispatch resumes it; once a block exists the
        work spawn gets a session that starts on it, and the plan-path session is left: its
        transcript is not continued, it stays linked and unresolved, and holds no gate."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        parent_store = reuse._parent_session(home)
        first = dispatch(monkeypatch, home, workdir)
        assert not first.says_execute
        child_store = reuse._start_child_engine(monkeypatch, home, first.spawned)
        reuse._write_transcript(workdir, first.child)
        resumed = dispatch(monkeypatch, home, workdir)
        assert resumed.child == first.child and not resumed.says_execute
        hold_subplan(parent_store, reuse.PARENT)
        before = child_store.load(first.child).to_dict()
        work = dispatch(monkeypatch, home, workdir)
        assert work.child != first.child and work.spawned.option("--resume") is None
        assert work.says_execute
        reuse._start_child_engine(monkeypatch, home, work.spawned)
        assert norm_handoff.started_approved(child_store.load(work.child))
        assert child_store.load(first.child).to_dict() == before
        _left_session_holds_no_gate(parent_store, child_store, first.child)

    def test_after_a_withdrawn_start_the_next_work_spawn_gets_a_session_that_starts(
            self, resume_world, tmp_path, monkeypatch):
        """Row 5: the parent held no block at a re-dispatch, which withdrew the start (the session
        is at CLASSIFIED with a link without the block); once a block is approved again the work
        spawn starts a fresh session rather than telling that one to plan."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        parent_changes_the_subplan(child_store)
        withdrawn = dispatch(monkeypatch, home, workdir)
        assert withdrawn.child == first.child and not withdrawn.says_execute
        parent_store = FileStateStore(reuse._state_dir(home))
        hold_subplan(parent_store, reuse.PARENT)
        work = dispatch(monkeypatch, home, workdir)
        assert work.child != first.child and work.says_execute
        reuse._start_child_engine(monkeypatch, home, work.spawned)
        assert norm_handoff.started_approved(child_store.load(work.child))

    def test_an_unlinked_session_at_classified_is_resumed_and_started_by_the_work_spawn(
            self, resume_world, tmp_path, monkeypatch):
        """Row 6: a session recorded as the stage's child whose engine holds no link and is still
        at CLASSIFIED adopts the handoff of the resume on its first verb and starts."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        parent_store = reuse._parent_session(home)
        hold_subplan(parent_store, reuse.PARENT)
        first = dispatch(monkeypatch, home, workdir)
        child_store = FileStateStore(reuse._state_dir(home))
        _start(child_store, first.child)
        assert child_store.load(first.child).parent_link is None
        reuse._write_transcript(workdir, first.child)
        second = dispatch(monkeypatch, home, workdir)
        assert second.child == first.child and second.spawned.option("--resume") == first.child
        assert second.says_execute
        monkeypatch.setenv(HANDOFF_ENV, second.spawned.env[HANDOFF_ENV])
        directive = plan_verb_call(child_store, first.child, "classify")
        assert directive.ok and directive.action == "next_stage", directive
        assert norm_handoff.started_approved(child_store.load(first.child))

    def test_a_session_whose_engine_never_started_is_resumed_and_told_to_execute(
            self, resume_world, tmp_path, monkeypatch):
        """Row 7: only the transcript exists; the resume carries the handoff and the brief says
        execute, as for a first spawn."""
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        first = dispatch(monkeypatch, home, workdir)
        reuse._write_transcript(workdir, first.child)
        second = dispatch(monkeypatch, home, workdir)
        assert second.child == first.child and second.spawned.option("--resume") == first.child
        assert second.says_execute

    def test_an_unreadable_parent_does_not_renew_a_held_block_over_a_norm_that_changed(
            self, resume_world, tmp_path, monkeypatch):
        """Row 4b with a parent that cannot be read at the work spawn: the child escalated the
        stage's norm and the parent has since changed it (the child's link and its escalation name
        the old digest, the record the spawn builds names the stage's current one), so the child is
        resumed while its block was approved for the old norm. The renewed link must not carry
        that block: the record the child is handed holds none, and the session, at CLASSIFIED, is
        told to plan rather than holding a block it cannot start on."""
        home, workdir, first, child_store = started_child(monkeypatch, tmp_path)
        _escalate(child_store, first.child)
        old_norm = "0" * 64
        escalated = child_store.load(first.child)
        assert escalated.parent_link["norm_digest"] != old_norm
        escalated.parent_link["norm_digest"] = old_norm
        escalated.difficulty.escalated_to["norm_digest"] = old_norm
        child_store.save(escalated)

        def broken(*_a, **_k):
            raise OSError("parent state unreadable")

        monkeypatch.setattr(sub_plan, "read", broken)
        work = dispatch(monkeypatch, home, workdir)
        assert work.child == first.child and work.spawned.option("--resume") == first.child
        assert not work.says_execute
        state = child_store.load(first.child)
        assert norm_handoff.approved_block(state.parent_link) is None, (
            "BEHAVIOUR: a held block was renewed over a norm that changed since it was approved")
        assert not norm_handoff.started_approved(state) and state.node == Node.CLASSIFIED.value


# --- departures of a started child ---------------------------------------------------------------

import dataclasses  # noqa: E402

from agentctl import cli_common, cli_condition, cli_dispatch, gates, task_accumulator  # noqa: E402
from agentctl.config import Thresholds  # noqa: E402
from agentctl.dispatch import RunResult  # noqa: E402
from agentctl.state import condition_decide_marker  # noqa: E402
from conftest import declare_venue, spawn_handoff  # noqa: E402
from test_child_approval import (  # noqa: E402
    NOT_A_DIGEST, PARENT_CHECK, _covering_grants, _parent_norm, _spliced,
)
from test_order_agreement import armed_env  # noqa: E402,F401  (a fixture)
from test_stage_estimates import _user_choice  # noqa: E402

DEP_PARENT, DEP_CHILD, DEP_GRAND = "dep-parent", "dep-child", "dep-grand"


class Departing:
    """A parent session, a handoff for its stage 1 carrying the approved sub-plan, and the child
    started on it: the session a started child's difficulty cycle and departures run in. Every
    step is the real verb; the parent's stage may state binding conditions (id, text, set-by)."""

    def __init__(self, store, tmp_path, monkeypatch, *, conditions=(), grants_without=None,
                 real_parent=None, linked_parent=False, started=True):
        """`real_parent` (the fixtures directory) makes the parent a session executing stage 1 of
        a real plan, so its dispatch can be driven with the child's `REPLAN:`; `linked_parent`
        makes the parent itself a child of another session, not the root of the order."""
        self.store, self.tmp = store, tmp_path
        if linked_parent:
            cli.cmd_start(ns(session=DEP_GRAND, task="grand", goal="g", done_criterion="dc",
                             criterion_type="measurable", recursion_depth=0), store=store)
            above = norm_handoff.build_record(
                parent_session=DEP_GRAND, stage_index=1, kind="developer", norm=_parent_norm(tmp_path),
                grants=[], depth=1, parent_lineage=None)
            monkeypatch.setenv(HANDOFF_ENV, spawn_handoff(store.root, above, DEP_PARENT))
            _start(store, DEP_PARENT)
            monkeypatch.delenv(HANDOFF_ENV)
            assert store.load(DEP_PARENT).parent_link, "setup: the parent is not linked"
        if real_parent is not None:
            norm = StageNorm.from_stage(self._real_parent(store, real_parent).stage(1))
        else:
            norm = _parent_norm(tmp_path)
        if conditions:
            norm = dataclasses.replace(norm, description_place=(
                ("description", "the place", tuple(conditions), None, (), None),))
        self.norm = norm
        self.in_order_text = _spliced(parent_norm=norm.norm_digest(), final_checks=((PARENT_CHECK, 0),))
        self.in_order = self.plan("in_order.toml", self.in_order_text)
        if real_parent is None and not linked_parent:
            cli.cmd_start(ns(session=DEP_PARENT, task="parent", goal="g", done_criterion="dc",
                             criterion_type="measurable", recursion_depth=0), store=store)
        record = norm_handoff.build_record(
            parent_session=DEP_PARENT, stage_index=1, kind="developer", norm=norm,
            grants=_covering_grants(self.in_order, without=grants_without), depth=1,
            parent_lineage=None, approved_subplan=approved_block_of(DEP_PARENT) if started else None)
        monkeypatch.setenv(HANDOFF_ENV, spawn_handoff(store.root, record, DEP_CHILD))
        _start(store, DEP_CHILD)
        monkeypatch.delenv(HANDOFF_ENV)
        assert norm_handoff.started_approved(store.load(DEP_CHILD)) is started, "setup: the child's start"

    @staticmethod
    def _real_parent(store, fixtures_dir):
        from test_norm_mismatch import _executing as executing_parent
        executing_parent(store, DEP_PARENT, fixtures_dir)
        return store.load(DEP_PARENT)

    def plan(self, name: str, text: str) -> str:
        venue = self.tmp / "venue"
        venue.mkdir(exist_ok=True)
        path = self.tmp / name
        path.write_text(declare_venue(text, venue), encoding="utf-8")
        return str(path)

    def state(self):
        return self.store.load(DEP_CHILD)

    def fail(self, *, address: str = "resource", norm_targets=None):
        """The child's stage fails and it works the difficulty up to its critique (and, for a
        resource fault, its normalization): the state a departure is attempted from."""
        store = self.store
        if self.state().active_stage() is None:
            assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok
        cli.cmd_record_result(ns(session=DEP_CHILD, status="failed", actual="boom"), store=store)
        assert self.state().node == Node.DIAGNOSING.value
        cli.cmd_declare(ns(session=DEP_CHILD, expected="e", actual="a", mismatch="m"), store=store)
        cli.cmd_investigate(ns(session=DEP_CHILD, localized_expectation="le", localized_actual="la",
                               hypotheses=["h1", "h2"]), store=store)
        fault = dict(failure_address=address)
        if norm_targets is not None:
            fault["norm_targets"] = norm_targets
        critique = cli.cmd_critique(ns(
            session=DEP_CHILD, functional_ground="fg", replanning_task="rt",
            cause_category="implementation_defect", machinery_induced="false", mechanism="none",
            functional_place="verification", **fault), store=store)
        if address == "resource":
            cli.cmd_normalize(ns(session=DEP_CHILD, factor="reproducible cause", level="note"),
                              store=store)
        return critique

    def replan(self, *, plan=None, breaks=(), decision=None, by=None, note=None):
        return cli.cmd_replan(ns(
            session=DEP_CHILD, plan=plan, breaks_condition=list(breaks), renegotiation_decision=decision,
            renegotiated_by=by, renegotiation_note=note, renormalize=False, reason=None),
            store=self.store)

    def critique_parent_norm(self):
        """The act a routed refusal names: the open difficulty's critique run again, now recording
        that the mismatch is in the parent's norm."""
        return cli.cmd_critique(ns(
            session=DEP_CHILD, functional_ground="fg", replanning_task="rt",
            cause_category="implementation_defect", machinery_induced="false", mechanism="none",
            functional_place="verification", failure_address="normative", norm_targets=["parent"]),
            store=self.store)

    def dispatch_parent(self, stdout: str = "REPLAN: the stage cannot be met as handed\n"):
        """The parent's dispatch of its stage 1, the child having ended with `stdout`."""
        stderr = f"spawn-specialist: transcript=/nowhere/projects/{DEP_CHILD}.jsonl\n"
        runner = lambda argv, cwd=None: RunResult(0, stdout=stdout, stderr=stderr)
        return cli.cmd_dispatch(ns(session=DEP_PARENT, budget="medium", complexity="medium",
                                   dry_run=False), store=self.store, runner=runner)

    def parent_rows(self, event: str) -> list[dict]:
        return [e for e in self.store.load(DEP_PARENT).history if e.get("event") == event]


@pytest.fixture
def departing(tmp_path, monkeypatch, armed_env):  # noqa: F811
    """The venue and the agent home are two directories side by side: no grant covers a resource
    that contains or lies under the agent home."""
    for name in ("AGENT_RECURSION_DEPTH", "AGENTCTL_PARENT_DIFFICULTY", "AGENTCTL_NORM_HANDOFF",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDE_AGENT_HOME"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "cfg"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    norms = tmp_path / "dep-norms"
    norms.mkdir()
    monkeypatch.setenv("AGENTCTL_NORM_ROOTS", str(norms))
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")
    store = FileStateStore(home / "agentctl" / "state")
    return lambda **kw: Departing(store, tmp_path, monkeypatch, **kw)


def _snapshot(state) -> dict:
    return state.to_dict()


class TestDepartures:
    """R4/R5: inside the order a started child corrects its course by itself; leaving it goes to
    the parent; breaking a binding condition waits for the level that set it."""

    def test_the_in_order_replan_is_approved_by_the_session_itself_and_the_work_goes_on(
            self, departing):
        world = departing()
        world.fail()
        replanned = world.replan()
        assert replanned.ok, (replanned.detail, replanned.data)
        assert replanned.marker != "REPLAN" and "norm_mismatch" not in (replanned.data or {})
        state = world.state()
        assert state.node == Node.VERIFYING.value
        assert state.approval.by == norm_handoff.START_APPROVAL_BY, "a replan re-armed the approval"
        assert norm_handoff.started_approved(state)
        retried = cli.cmd_next_stage(ns(session=DEP_CHILD), store=world.store)
        assert retried.ok, retried
        assert world.state().node == Node.EXECUTING.value and world.state().active_stage() is not None

    def test_an_in_order_plan_is_refused_naming_the_planless_replan_which_is_then_walked(
            self, departing):
        world = departing()
        world.fail()
        before = _snapshot(world.state())
        refused = world.replan(plan=world.in_order)
        assert not refused.ok and refused.detail == norm_handoff.started_plan_in_order(world.state())
        assert refused.marker != "REPLAN" and "norm_mismatch" not in (refused.data or {})
        assert _snapshot(world.state()) == before, "a refused plan changed the session"
        assert norm_handoff.DEPARTURE_VERBS[3] in refused.detail
        assert world.replan().ok, "the way on the refusal names does not work"

    def test_a_plan_less_replan_naming_a_norm_target_is_refused(self, departing):
        """The difficulty edits a norm: that is the parent's, so the session does not self-approve."""
        world = departing()
        world.fail(address="normative", norm_targets=["stage:1"])
        refused = world.replan()
        assert not refused.ok and "edits no norm" in refused.detail
        assert world.state().node == Node.DIAGNOSING.value

    def test_the_replan_ceiling_of_a_started_child_is_routed_to_the_parent(self, departing):
        world = departing()
        world.fail()
        task = world.state().task_id
        task_accumulator.add(task, "replan_count", Thresholds().effort_replan_absolute(),
                             session_id=DEP_CHILD, now=None)
        routed = world.replan()
        assert not routed.ok and routed.marker == "REPLAN", routed
        assert routed.data["norm_mismatch"] is True
        assert norm_handoff.route_to_parent(world.state()) in routed.detail
        assert world.state().node == Node.DIAGNOSING.value


def test_a_grandchild_and_a_resumed_child_count_review_rounds_from_zero(departing):
    """The review-round count is keyed by task id, and every session in this world is started under
    the same task name: the child (a grandchild of the root of the order, under a parent that is a
    child itself) takes a task id of its own at its first adoption and keeps it when it is started
    again, so the rounds its parent and grandparent spent are never read as its own."""
    world = departing(linked_parent=True)
    grand, parent = world.store.load(DEP_GRAND), world.store.load(DEP_PARENT)
    child = world.state()
    assert len({grand.task_id, parent.task_id, child.task_id}) == 3, (
        grand.task_id, parent.task_id, child.task_id)
    for task in (grand.task_id, parent.task_id):
        task_accumulator.add(task, "review_rounds", 26)
    own = lambda: task_accumulator.get(world.state().task_id)["per_axis_totals"]["review_rounds"]
    assert own() == 0
    resumed = cli.cmd_start(ns(session=DEP_CHILD, task="norm-handoff", goal="", done_criterion="",
                               criterion_type="measurable", recursion_depth=0, if_absent=True),
                            store=world.store)
    assert resumed.ok and "no-op" in resumed.detail, resumed
    assert world.state().task_id == child.task_id and own() == 0, "a resumed child took another task id"


@pytest.mark.parametrize("departure", [
    "no_parent_norm", "wrong_digest", "dropped_check", "ungranted_resource", "critique_parent_norm"])
def test_departure_leaving_order_routed_to_parent(departure, departing):
    """The comparison-edit route (a replan `--plan` of a started child, judged against the handoff
    by `_replan_started_with_plan`) is decided here, case by case: a plan that declares no
    `parent_norm`, one that declares another digest, one without the parent's check and one needing
    a resource the handoff does not grant are each refused with the `REPLAN:` route and the reason's
    own code; a critique naming the parent's norm returns `REPLAN:` at once. A refused departure
    changes nothing in the session. The in-order plan is the contrast, in the class above."""
    world = departing(grants_without="/tests/test_mod.py" if departure == "ungranted_resource" else None)
    if departure == "critique_parent_norm":
        returned = world.fail(address="normative", norm_targets=["parent"])
        assert returned.ok and returned.marker == "REPLAN" and returned.action == "return_replan", returned
        return
    world.fail()
    text = {
        "no_parent_norm": _spliced(final_checks=((PARENT_CHECK, 0),)),
        "wrong_digest": _spliced(parent_norm=NOT_A_DIGEST, final_checks=((PARENT_CHECK, 0),)),
        "dropped_check": _spliced(parent_norm=world.norm.norm_digest()),
        "ungranted_resource": world.in_order_text,
    }[departure]
    before = _snapshot(world.state())
    routed = world.replan(plan=world.plan(f"{departure}.toml", text))
    assert not routed.ok and routed.marker == "REPLAN", routed
    assert routed.data["norm_mismatch"] is True and routed.data["parent_session"] == DEP_PARENT
    assert norm_handoff.route_to_parent(world.state()) in routed.detail
    assert routed.detail.startswith("the plan departs from the order this session was handed")
    expected_reason = {
        "no_parent_norm": gates.PARENT_NORM_DIGEST_MISMATCH,
        "wrong_digest": gates.PARENT_NORM_DIGEST_MISMATCH,
        "dropped_check": gates.PARENT_NORM_CHECK_DROPPED,
        "ungranted_resource": gates.PARENT_NORM_RESOURCE_NOT_IN_HANDOFF,
    }[departure]
    assert expected_reason in routed.data["departure"], routed.data["departure"]
    if departure == "ungranted_resource":
        assert any("test_mod.py" in name for name in routed.data["extra_resources"])
    assert _snapshot(world.state()) == before, "a routed departure changed the session"


_CONDITION = ("B1", "no push verb is run", "user")


@pytest.mark.parametrize("label", ["user", "parent", ""])
def test_departure_breaking_binding_condition_refused_until_setter_decides(label, departing):
    """A replan that names a binding condition it breaks is refused until the level that set it has
    decided the objection the replan raised: the agent cannot, a decision in the user's name with no
    marked answer is refused, the user's marked answer lifts it. The condition's `set_by` label is
    never read, so the three labels behave alike."""
    world = departing(conditions=(("B1", "no push verb is run", label),))
    world.fail()
    refused = world.replan(breaks=["B1"])
    assert not refused.ok and "cannot be broken until" in refused.detail, refused
    (objection,) = refused.data["objections"]
    assert world.state().node == Node.DIAGNOSING.value

    agent = cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="withdrawn", new_text="", by="agent"),
        store=world.store)
    assert not agent.ok and "only the user decides" in agent.detail
    unanswered = cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="withdrawn", new_text="", by="fedor"),
        store=world.store)
    assert not unanswered.ok, "a decision by the user's name with no marked answer was taken"
    assert not world.replan(breaks=["B1"]).ok

    _user_choice(condition_decide_marker(objection, "withdrawn"), session=DEP_PARENT)
    decided = cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="withdrawn", new_text="", by="fedor"),
        store=world.store)
    assert decided.ok, (decided.detail, decided.data)
    released = world.replan(breaks=["B1"])
    assert released.ok, (released.detail, released.data)
    assert world.state().node == Node.VERIFYING.value


def test_a_kept_condition_stays_refused_and_takes_no_second_decision(departing):
    world = departing(conditions=(_CONDITION,))
    world.fail()
    (objection,) = world.replan(breaks=["B1"]).data["objections"]
    _user_choice(condition_decide_marker(objection, "kept"), session=DEP_PARENT)
    decided = cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="kept", new_text="", by="fedor"),
        store=world.store)
    assert decided.ok, decided.detail
    refused = world.replan(breaks=["B1"])
    assert not refused.ok and "kept condition B1" in refused.detail
    assert world.state().node == Node.DIAGNOSING.value


def test_a_replan_naming_no_condition_is_not_held_by_the_conditions_the_stage_states(departing):
    world = departing(conditions=(_CONDITION,))
    world.fail()
    assert world.replan().ok


def test_naming_a_condition_the_stage_does_not_state_is_refused(departing):
    world = departing(conditions=(_CONDITION,))
    world.fail()
    refused = world.replan(breaks=["B9"])
    assert not refused.ok and "B9" in refused.detail and "B1" in refused.detail


# --- what a refusal tells the child to do, and what the parent then does ------------------------

_OUTSIDE_PLAN = "no_parent_norm.toml"


def _at_the_ceiling(world) -> None:
    task_accumulator.add(world.state().task_id, "replan_count", Thresholds().effort_replan_absolute(),
                         session_id=DEP_CHILD, now=None)


def _routed(world, route: str):
    """The refusal of `route` on a failed started child (the ceiling reached for the last two)."""
    if route == "plan_outside_handoff":
        return world.replan(plan=world.plan(_OUTSIDE_PLAN, _spliced(final_checks=((PARENT_CHECK, 0),))))
    _at_the_ceiling(world)
    if route == "ceiling":
        return world.replan()
    return world.replan(decision="continue", by="agent", note="the loop goes on")


ROUTES = ["plan_outside_handoff", "ceiling", "agent_renegotiation"]


@pytest.mark.parametrize("route", ROUTES)
def test_a_routed_departure_walked_as_its_refusal_names_it_is_verified_by_the_parent(
        route, departing, venued_fixtures_dir):
    """The refusal names the critique that records the mismatch in the child's own state and then
    `REPLAN:`; walking exactly that, the parent's dispatch verifies the record (`norm_mismatch`),
    which it would not from the marker alone."""
    world = departing(real_parent=venued_fixtures_dir)
    world.fail()
    routed = _routed(world, route)
    assert not routed.ok and routed.marker == "REPLAN", routed
    assert norm_handoff.PARENT_NORM_CRITIQUE in routed.detail
    returned = world.critique_parent_norm()
    assert returned.ok and returned.marker == "REPLAN" and returned.action == "return_replan", returned

    verified = world.dispatch_parent()
    assert verified.data.get("norm_mismatch") is not None, verified
    assert verified.node == Node.DIAGNOSING.value
    assert world.parent_rows("norm_mismatch") and not world.parent_rows("norm_mismatch_unverified")


def test_the_marker_alone_reaches_the_parent_as_a_plain_replan_proposal(departing, venued_fixtures_dir):
    world = departing(real_parent=venued_fixtures_dir)
    world.fail()
    assert _routed(world, "plan_outside_handoff").marker == "REPLAN"
    plain = world.dispatch_parent()
    assert plain.marker == "REPLAN" and plain.action == "replan" and "norm_mismatch" not in plain.data
    state = world.store.load(DEP_PARENT)
    assert state.node == Node.EXECUTING.value and state.difficulty is None
    assert len(world.parent_rows("norm_mismatch_unverified")) == 1
    assert "plain replan proposal" in norm_handoff.route_to_parent(world.state())


def test_an_escalation_the_child_filed_before_its_replan_is_a_plain_proposal_the_parent_adopts(
        departing, venued_fixtures_dir):
    """The dispatch reads the difficulty the child holds when its `REPLAN:` arrives, not the records
    it filed: nothing in a filed record says which return it belongs to (no timestamp, and a
    withdrawn start's record looks the same), so the escalation the child filed first reaches the
    parent as a plain replan proposal and is the parent's to adopt with the real verb."""
    world = departing(real_parent=venued_fixtures_dir)
    world.fail()
    returned = world.critique_parent_norm()
    assert returned.ok and returned.marker == "REPLAN", returned
    state = world.state()
    uid = state.difficulty.uid
    cli_common._effort_return(state, "first_plan_return")
    world.store.save(state)
    assert world.state().difficulty is None
    assert [d["uid"] for d in world.state().closed_difficulties] == [uid]

    plain = world.dispatch_parent()
    assert "norm_mismatch" not in plain.data and plain.marker == "REPLAN", plain
    assert len(world.parent_rows("norm_mismatch_unverified")) == 1 and not world.parent_rows("norm_mismatch")
    parent = world.store.load(DEP_PARENT)
    assert [o["child_uid"] for o in gates.escalation_orphans(parent, [world.state()])] == [uid]
    adopted = cli.cmd_adopt_escalation(ns(session=DEP_PARENT, child=DEP_CHILD), store=world.store)
    assert adopted.action == "investigate" and adopted.marker == "OVERCOME-DIFFICULTY", adopted
    assert gates.escalation_orphans(world.store.load(DEP_PARENT), [world.state()]) == []


def test_a_condition_break_refusal_ends_the_child_with_replan_naming_the_objection(
        departing, venued_fixtures_dir):
    world = departing(real_parent=venued_fixtures_dir, conditions=(_CONDITION,))
    world.fail()
    refused = world.replan(breaks=["B1"])
    assert not refused.ok and "cannot be broken until" in refused.detail, refused
    (objection,) = refused.data["objections"]
    assert refused.marker == "REPLAN" and refused.data["pending_objections"] == [objection]
    assert norm_handoff.RETURN_FOR_DECISION in refused.detail
    assert refused.data["parent_session"] == DEP_PARENT and refused.data["stage_index"] == 1
    assert world.state().node == Node.DIAGNOSING.value

    plain = world.dispatch_parent()
    assert plain.marker == "REPLAN" and "norm_mismatch" not in plain.data
    assert world.store.load(DEP_PARENT).difficulty is None
    assert "plain replan proposal" in norm_handoff.RETURN_FOR_DECISION


def test_a_condition_set_by_a_linked_parent_is_decided_by_that_parent(departing):
    """The parent is a child of another session, not the root of the order: it is the setter, so
    its agent decides and no one above does."""
    world = departing(conditions=(_CONDITION,), linked_parent=True)
    world.fail()
    refused = world.replan(breaks=["B1"])
    (objection,) = refused.data["objections"]
    assert refused.marker == "REPLAN" and f"session {DEP_PARENT}" in refused.detail, refused.detail

    above = cli_condition.cmd_condition_decide(ns(
        session=DEP_GRAND, objection=objection, value="withdrawn", new_text="", by="agent"),
        store=world.store)
    assert not above.ok, "a level above the setter decided the objection"
    assert not world.replan(breaks=["B1"]).ok
    decided = cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="withdrawn", new_text="", by="agent"),
        store=world.store)
    assert decided.ok, (decided.detail, decided.data)
    released = world.replan(breaks=["B1"])
    assert released.ok, (released.detail, released.data)


def test_a_decision_for_another_objection_does_not_lift_this_one(departing):
    world = departing(conditions=(_CONDITION, ("B2", "no file outside the venue is written", "user")))
    world.fail()
    refused = world.replan(breaks=["B1", "B2"])
    first, second = refused.data["objections"]
    _user_choice(condition_decide_marker(second, "withdrawn"), session=DEP_PARENT)
    assert cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=second, value="withdrawn", new_text="", by="fedor"),
        store=world.store).ok
    still = world.replan(breaks=["B1", "B2"])
    assert not still.ok and still.data["pending_objections"] == [first], still
    assert world.state().node == Node.DIAGNOSING.value
    _user_choice(condition_decide_marker(first, "withdrawn"), session=DEP_PARENT)
    assert cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=first, value="withdrawn", new_text="", by="fedor"),
        store=world.store).ok
    assert world.replan(breaks=["B1", "B2"]).ok


def _small_change_classified(world) -> None:
    assert cli.cmd_classify(ns(
        session=DEP_CHILD, chat=False, changed_lines=10, files=1, wall_clock_min=5, tracker_key=None,
        architectural=False, external_effect=False, new_dependency=False, public_api_change=False,
        title=None), store=world.store).ok


def test_a_small_change_session_that_was_not_started_is_held_by_the_objection_gate_too(departing):
    world = departing(conditions=(_CONDITION,), started=False)
    _small_change_classified(world)
    world.fail()
    assert not norm_handoff.started_approved(world.state())
    refused = world.replan(breaks=["B1"])
    assert not refused.ok and "cannot be broken until" in refused.detail, refused
    assert refused.marker != "REPLAN", "a session that was not started has no plan-less route to the parent"
    (objection,) = refused.data["objections"]
    _user_choice(condition_decide_marker(objection, "withdrawn"), session=DEP_PARENT)
    assert cli_condition.cmd_condition_decide(ns(
        session=DEP_PARENT, objection=objection, value="withdrawn", new_text="", by="fedor"),
        store=world.store).ok
    assert world.replan(breaks=["B1"]).ok
    assert world.state().node == Node.VERIFYING.value


def test_a_replan_naming_no_condition_passes_on_a_small_change_session_not_started(departing):
    world = departing(conditions=(_CONDITION,), started=False)
    _small_change_classified(world)
    world.fail()
    assert world.replan().ok


# --- the renegotiation refusal's own reason ----------------------------------------------------

def test_the_agent_renegotiation_refusal_of_a_started_child_names_the_missing_method_approval(departing):
    from agentctl.cli_common import _PLAN_DOES_NOT_LOAD
    world = departing()
    world.fail()
    _at_the_ceiling(world)
    routed = world.replan(decision="continue", by="agent", note="the loop goes on")
    assert routed.marker == "REPLAN" and norm_handoff.STARTED_NO_METHOD_APPROVAL in routed.detail
    assert _PLAN_DOES_NOT_LOAD not in routed.detail and "at or past its backstop" not in routed.detail
    assert world.state().node == Node.DIAGNOSING.value


def test_the_since_user_backstop_is_named_beside_it_on_a_started_child(departing):
    world = departing()
    world.fail()
    _at_the_ceiling(world)
    backstop = Thresholds().effort_replan_backstop()
    task_accumulator.add(world.state().task_id, "replans_since_user_decision", backstop,
                         session_id=DEP_CHILD, now=None)
    routed = world.replan(decision="continue", by="agent", note="the loop goes on")
    assert routed.marker == "REPLAN"
    assert f"replans_since_user_decision is {backstop}" in routed.detail
    assert norm_handoff.STARTED_NO_METHOD_APPROVAL in routed.detail
    assert "does not load" not in routed.detail


# --- the routed refusal names the way on from the node and difficulty it is run in --------------

_CYCLE = ("record-result", "declare", "investigate")


def _cycle_step(world, step: str, *, actual: str = "boom") -> None:
    store = world.store
    if step == "record-result":
        cli.cmd_record_result(ns(session=DEP_CHILD, status="failed", actual=actual), store=store)
        assert world.state().node == Node.DIAGNOSING.value
    elif step == "declare":
        assert cli.cmd_declare(ns(session=DEP_CHILD, expected="e", actual="a", mismatch="m"),
                               store=store).ok
    else:
        assert cli.cmd_investigate(ns(session=DEP_CHILD, localized_expectation="le",
                                      localized_actual="la", hypotheses=["h1", "h2"]), store=store).ok


def _outside_plan(world) -> str:
    return world.plan(_OUTSIDE_PLAN, _spliced(final_checks=((PARENT_CHECK, 0),)))


def test_a_routed_departure_from_executing_names_a_way_that_is_walked(departing, venued_fixtures_dir):
    """At EXECUTING `critique` is refused, so the refusal does not tell the child to run it: it names
    the failed stage result that opens the cycle, and walking that verifies at the parent."""
    world = departing(real_parent=venued_fixtures_dir)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=world.store).ok
    before = _snapshot(world.state())
    routed = world.replan(plan=_outside_plan(world))
    assert not routed.ok and routed.marker == "REPLAN" and world.state().node == Node.EXECUTING.value
    assert _snapshot(world.state()) == before
    assert f"`{norm_handoff.RESULT_VERBS[0]} --status failed`" in routed.detail, routed.detail
    assert "again" not in routed.detail
    for step in _CYCLE:
        _cycle_step(world, step)
    returned = world.critique_parent_norm()
    assert returned.ok and returned.marker == "REPLAN", returned
    verified = world.dispatch_parent()
    assert verified.data.get("norm_mismatch") is not None, verified
    assert world.parent_rows("norm_mismatch") and not world.parent_rows("norm_mismatch_unverified")


# The rule `norm_handoff.cycle_entry` states, one row per (node, a stage active, a stage ready): the
# verbs the refusal names, in order, to reach the difficulty cycle, or None where none does.
_NEXT, _FAILED, _FINAL = "`next-stage`", "`record-result --status failed`", "`verify-final`"
_ENTRY_TABLE = {
    "executing_no_stage": ("EXECUTING", (_NEXT, _FAILED)),
    "executing_active_stage": ("EXECUTING", (_FAILED,)),
    "verifying_stage_ready": ("VERIFYING", (_NEXT, _FAILED)),
    "verifying_none_ready": ("VERIFYING", (_FINAL,)),
    "resolution": ("RESOLUTION", None),
}


def _passing_venue(world, monkeypatch, *, passes: bool = True):
    """The directory the parent's check runs in, holding the module test it runs."""
    venue = world.tmp
    monkeypatch.chdir(venue)
    (venue / "tests").mkdir(parents=True, exist_ok=True)
    (venue / "mod.py").write_text("", encoding="utf-8")
    body = "pass" if passes else "assert False"
    (venue / "tests" / "test_mod.py").write_text(f"def test_mod():\n    {body}\n", encoding="utf-8")
    return venue


def _to_node(world, key: str, monkeypatch) -> None:
    """Walk the started child to the row `key` of the table, by the real verbs."""
    store = world.store
    if key == "executing_active_stage":
        assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok
    elif key == "verifying_stage_ready":
        world.fail()
        assert world.replan().ok
    elif key in ("verifying_none_ready", "resolution"):
        _passing_venue(world, monkeypatch)
        for index in range(1, len(world.state().stages) + 1):
            started = cli.cmd_next_stage(ns(session=DEP_CHILD), store=store)
            assert started.ok, started
            passed = cli.cmd_record_result(ns(
                session=DEP_CHILD, status="passed", actual="ok", control="reviewed: ok",
                observation=STAGE_OBSERVATIONS[index - 1]), store=store)
            assert passed.ok, passed
        if key == "resolution":
            final = cli.cmd_verify_final(ns(session=DEP_CHILD), store=store)
            assert final.ok, final
    state = world.state()
    assert state.node == getattr(Node, _ENTRY_TABLE[key][0]).value
    assert (state.active_stage() is not None) is (key == "executing_active_stage"), key
    assert bool(state.ready_stages()) is (key in ("executing_no_stage", "verifying_stage_ready")), key


def _enter_cycle(world, key: str, monkeypatch) -> None:
    """Run the verbs the table names for `key`, as the refusal names them, up to DIAGNOSING with
    `declare` owed."""
    store = world.store
    if key == "verifying_none_ready":
        # The check's own verdict is stood in for: what the test pins is the route a failing
        # check opens (VERIFYING -> DIAGNOSING), not the pytest run behind it.
        monkeypatch.setattr(cli_final, "_evaluate_final_checks",
                            lambda state, store, runner: (["final check failed"], None))
        final = cli.cmd_verify_final(ns(session=DEP_CHILD), store=store)
        assert not final.ok, "the final check failed, which opens the cycle"
    else:
        if key in ("executing_no_stage", "verifying_stage_ready"):
            assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok
        _cycle_step(world, "record-result", actual="boom once more")
    assert world.state().node == Node.DIAGNOSING.value


def _names_in_order(detail: str, fragments) -> None:
    at = -1
    for fragment in fragments:
        found = detail.find(fragment, at + 1)
        assert found > at, (fragment, detail)
        at = found


@pytest.mark.parametrize("key", list(_ENTRY_TABLE))
def test_a_routed_departure_names_the_way_into_the_cycle_its_node_takes_and_the_way_is_walked(
        key, departing, venued_fixtures_dir, monkeypatch):
    """At each node the rule distinguishes, the refusal names the verbs that node accepts to reach a
    record the parent verifies, in order, and running them does; at RESOLUTION, the one node whose
    verbs cannot open the cycle, it says so and the plain marker is all the parent gets."""
    world = departing(real_parent=venued_fixtures_dir)
    _to_node(world, key, monkeypatch)
    node, way = _ENTRY_TABLE[key]
    before = _snapshot(world.state())
    routed = world.replan(plan=_outside_plan(world))
    assert not routed.ok and routed.marker == "REPLAN" and world.state().node == getattr(Node, node).value
    assert _snapshot(world.state()) == before
    detail = routed.detail
    assert "again" not in detail
    if way is None:
        assert f"no record the parent can verify can be made from node={node}" in detail, detail
        assert "`reject`" in detail and norm_handoff.PARENT_NORM_CRITIQUE not in detail
        for verb in (_NEXT, _FAILED, _FINAL):
            assert verb not in detail, (verb, detail)
        assert not cli.cmd_next_stage(ns(session=DEP_CHILD), store=world.store).ok
        assert not cli.cmd_declare(ns(session=DEP_CHILD, expected="e", actual="a", mismatch="m"),
                                   store=world.store).ok
        assert world.dispatch_parent().data.get("norm_mismatch") is None
        assert world.parent_rows("norm_mismatch_unverified")
        return
    assert "no record the parent can verify" not in detail, detail
    _names_in_order(detail, (*way, "`declare`", "`investigate`", norm_handoff.PARENT_NORM_CRITIQUE,
                             f"end the session with `{norm_handoff.LEAVE_ORDER_MARKER}`"))
    _enter_cycle(world, key, monkeypatch)
    for step in _CYCLE[1:]:
        _cycle_step(world, step)
    returned = world.critique_parent_norm()
    assert returned.ok and returned.marker == "REPLAN", returned
    verified = world.dispatch_parent()
    assert verified.data.get("norm_mismatch") is not None, verified
    assert world.parent_rows("norm_mismatch") and not world.parent_rows("norm_mismatch_unverified")


@pytest.mark.parametrize("upto,names", [
    ("record-result", ("declare", "investigate")), ("declare", ("investigate",)), ("investigate", ())])
def test_a_routed_departure_in_a_partial_cycle_names_the_verbs_still_owed_and_they_are_walked(
        upto, names, departing, venued_fixtures_dir):
    world = departing(real_parent=venued_fixtures_dir)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=world.store).ok
    for step in _CYCLE[:_CYCLE.index(upto) + 1]:
        _cycle_step(world, step)
    routed = world.replan(plan=_outside_plan(world))
    assert not routed.ok and routed.marker == "REPLAN" and world.state().node == Node.DIAGNOSING.value
    assert "again" not in routed.detail
    for verb in names:
        assert f"`{verb}`" in routed.detail, (verb, routed.detail)
    assert norm_handoff.PARENT_NORM_CRITIQUE in routed.detail
    for step in _CYCLE[_CYCLE.index(upto) + 1:]:
        _cycle_step(world, step)
    assert world.critique_parent_norm().marker == "REPLAN"
    assert world.dispatch_parent().data.get("norm_mismatch") is not None


def test_a_routed_departure_after_a_parent_norm_critique_says_to_end_with_the_marker(departing):
    world = departing()
    world.fail(address="normative", norm_targets=["parent"])
    routed = world.replan(plan=_outside_plan(world))
    assert not routed.ok and routed.marker == "REPLAN"
    assert "already names the parent's norm" in routed.detail
    assert f"`{norm_handoff.DEPARTURE_VERBS[2]}` again" not in routed.detail


# --- a refusal after the parent-norm critique agrees with the critique ---------------------------

def test_a_plan_path_refusal_after_a_parent_norm_critique_ends_with_the_marker_not_a_planless_replan(
        departing):
    """The critique said to end with `REPLAN:`; a plan-less replan of that record is refused, so the
    refusal of `plan` and `classify` must not name it."""
    world = departing()
    world.fail(address="normative", norm_targets=["parent"])
    for verb in ("plan", "classify"):
        refused = plan_verb_call(world.store, DEP_CHILD, verb)
        assert not refused.ok, (verb, refused)
        assert f"end the session with `{norm_handoff.LEAVE_ORDER_MARKER}`" in refused.detail
        assert "with no `--plan`" not in refused.detail and norm_handoff.NORMALIZE_VERB not in refused.detail
    planless = world.replan()
    assert not planless.ok and "edits no norm" in planless.detail, "the clause names an act that works"


def test_a_plan_path_refusal_at_resolution_names_the_completed_return(
        store, venued_fixtures_dir, monkeypatch):
    child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
    assert cli.cmd_next_stage(ns(session="asp-child"), store=store).ok
    assert cli.cmd_record_result(ns(
        session="asp-child", status="passed", actual="ok", control="reviewed: ok",
        observation=STAGE_OBSERVATIONS[0]), store=store).ok
    assert cli.cmd_verify_final(ns(session="asp-child"), store=store).ok
    assert store.load("asp-child").node == Node.RESOLUTION.value
    for verb in ("plan", "classify"):
        refused = plan_verb_call(store, "asp-child", verb)
        assert not refused.ok and "return `COMPLETED:`" in refused.detail, refused.detail
        assert f"`{norm_handoff.START_VERB}`" not in refused.detail


# --- a replan --plan that names a condition break says it was not recorded ------------------------

@pytest.mark.parametrize("plan_kind", ["in_order", "outside"])
def test_a_replan_plan_naming_a_condition_break_says_it_was_not_recorded_and_the_planless_one_raises_it(
        plan_kind, departing):
    world = departing(conditions=(_CONDITION,))
    world.fail()
    plan = world.in_order if plan_kind == "in_order" else _outside_plan(world)
    before = _snapshot(world.state())
    refused = world.replan(plan=plan, breaks=["B1"])
    assert not refused.ok and "`--breaks-condition` `B1` was not recorded" in refused.detail, refused
    assert _snapshot(world.state()) == before, "a refused plan recorded an objection"
    raised = world.replan(breaks=["B1"])
    assert not raised.ok and "cannot be broken until" in raised.detail, raised
    assert raised.data["objections"]
    plain = world.replan(plan=plan)
    assert "was not recorded" not in plain.detail, "a plan naming no condition got the note"


@pytest.mark.parametrize("key", list(_ENTRY_TABLE))
def test_the_note_on_a_condition_break_names_the_way_its_node_takes_to_the_planless_replan_and_it_works(
        key, departing, monkeypatch):
    """The plan-less replan the note names is refused outside DIAGNOSING (node=DIAGNOSING): at each
    node of the table the note names the verbs that node accepts to get there, from the rule the
    route text reads, and running them, the cycle, then the plan-less replan raises the objection;
    at RESOLUTION it says no verb of this session gets there."""
    world = departing(conditions=(_CONDITION,))
    _to_node(world, key, monkeypatch)
    node, way = _ENTRY_TABLE[key]
    before = _snapshot(world.state())
    refused = world.replan(plan=world.in_order, breaks=["B1"])
    detail = refused.detail
    assert not refused.ok and "`--breaks-condition` `B1` was not recorded" in detail, refused
    assert f"refused at node={node}" in detail, detail
    assert _snapshot(world.state()) == before
    if way is None:
        assert "cannot open the difficulty cycle" in detail and "is taken at DIAGNOSING" not in detail
        for verb in (_NEXT, _FAILED, _FINAL):
            assert verb not in detail, (verb, detail)
        return
    assert "is taken at DIAGNOSING" in detail, detail
    _names_in_order(detail, (*way, "`declare`", "`investigate`", "`critique`"))
    planless = world.replan(breaks=["B1"])
    assert not planless.ok and "node=DIAGNOSING" in planless.detail and f"node={node}" in planless.detail
    assert _snapshot(world.state()) == before, "the refused plan-less replan recorded an objection"

    _enter_cycle(world, key, monkeypatch)
    for step in _CYCLE[1:]:
        _cycle_step(world, step)
    assert cli.cmd_critique(ns(
        session=DEP_CHILD, functional_ground="fg", replanning_task="rt", failure_address="resource",
        cause_category="implementation_defect", machinery_induced="false", mechanism="none",
        functional_place="verification"), store=world.store).ok
    assert cli.cmd_normalize(ns(session=DEP_CHILD, factor="reproducible cause", level="note"),
                             store=world.store).ok
    raised = world.replan(breaks=["B1"])
    assert not raised.ok and "cannot be broken until" in raised.detail and raised.data["objections"], raised


@pytest.mark.parametrize("plan_kind", ["in_order", "outside"])
@pytest.mark.parametrize("key", list(_ENTRY_TABLE))
def test_the_joined_refusal_of_a_plan_naming_a_condition_break_does_not_contradict_itself_at_any_node(
        key, plan_kind, departing, monkeypatch):
    """`replan --plan P --breaks-condition` joins the note and, for a plan outside the order, the
    route text into one message: wherever one names a way into the cycle the other names the same,
    and where one says no verb opens it the other does not name one."""
    world = departing(conditions=(_CONDITION,))
    _to_node(world, key, monkeypatch)
    node, way = _ENTRY_TABLE[key]
    plan = world.in_order if plan_kind == "in_order" else _outside_plan(world)
    joined = world.replan(plan=plan, breaks=["B1"]).detail
    assert "was not recorded" in joined, joined
    if way is None:
        assert "cannot open the difficulty cycle" in joined
        for verb in (_NEXT, _FAILED, _FINAL, "is taken at DIAGNOSING", "once it is open",
                     f"`{norm_handoff.DEPARTURE_VERBS[3]}` with no `--plan`"):
            assert verb not in joined, (verb, joined)
        return
    assert "cannot open the difficulty cycle" not in joined and "no record the parent can verify" not in joined
    for fragment in way:
        assert fragment in joined, (fragment, joined)
    if plan_kind == "outside":
        assert joined.count(way[0]) == 2, "the note and the route text name the same entry"


@pytest.mark.parametrize("plan_kind", ["in_order", "outside"])
def test_the_joined_refusal_after_a_critique_naming_the_parents_norm_names_no_planless_way(
        plan_kind, departing):
    """At DIAGNOSING once the critique names the parent's norm, a plan-less replan of that record is
    refused (the started session ends with `REPLAN:`), so the note on a condition break, which
    names the plan-less replan as the one that raises the objection, must not be the only way
    the joined text names."""
    world = departing(conditions=(_CONDITION,))
    _escalate(world.store, DEP_CHILD)
    assert world.state().node == Node.DIAGNOSING.value and norm_handoff.names_parent_norm(world.state())
    plan = world.in_order if plan_kind == "in_order" else _outside_plan(world)
    joined = world.replan(plan=plan, breaks=["B1"]).detail
    assert "was not recorded" in joined, joined
    planless = f"`{norm_handoff.DEPARTURE_VERBS[3]}` with no `--plan`"
    assert planless not in joined, (
        f"BEHAVIOUR: the joined refusal names a plan-less replan that this record cannot take: {joined}")
    assert f"`{norm_handoff.LEAVE_ORDER_MARKER}`" in joined, joined


# --- the refusal of a plan-path verb names the verb its node accepts -----------------------------

def _every_plan_path_refusal_names(world, expected: str) -> None:
    for verb in ("plan", "classify"):
        refused = plan_verb_call(world.store, DEP_CHILD, verb)
        assert not refused.ok, (verb, refused)
        assert f"`{expected}`" in refused.detail, (verb, expected, refused.detail)
        if expected != norm_handoff.START_VERB:
            assert f"`{norm_handoff.START_VERB}`" not in refused.detail, (verb, refused.detail)


def test_a_plan_path_refusal_names_the_verb_its_node_accepts_and_that_verb_is_then_run(departing):
    """One walk through every state a started child is refused in: at each, both refusals name
    the verb the engine takes there, and the walk then runs that verb."""
    world = departing()
    store = world.store
    assert world.state().node == Node.EXECUTING.value
    _every_plan_path_refusal_names(world, norm_handoff.START_VERB)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok

    _every_plan_path_refusal_names(world, norm_handoff.RESULT_VERBS[0])
    cli.cmd_record_result(ns(session=DEP_CHILD, status="failed", actual="boom"), store=store)
    assert world.state().node == Node.DIAGNOSING.value

    _every_plan_path_refusal_names(world, "declare")
    assert cli.cmd_declare(ns(session=DEP_CHILD, expected="e", actual="a", mismatch="m"), store=store).ok
    _every_plan_path_refusal_names(world, "investigate")
    assert cli.cmd_investigate(ns(session=DEP_CHILD, localized_expectation="le", localized_actual="la",
                                  hypotheses=["h1", "h2"]), store=store).ok
    _every_plan_path_refusal_names(world, "critique")
    assert cli.cmd_critique(ns(
        session=DEP_CHILD, functional_ground="fg", replanning_task="rt", failure_address="resource",
        cause_category="implementation_defect", machinery_induced="false", mechanism="none",
        functional_place="verification"), store=store).ok
    _every_plan_path_refusal_names(world, norm_handoff.NORMALIZE_VERB)
    assert cli.cmd_normalize(ns(session=DEP_CHILD, factor="reproducible cause", level="note"),
                             store=store).ok
    _every_plan_path_refusal_names(world, "replan")
    assert world.replan().ok
    assert world.state().node == Node.VERIFYING.value

    _every_plan_path_refusal_names(world, norm_handoff.START_VERB)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok


def _in_order_replan_names(world, expected: str) -> None:
    before = _snapshot(world.state())
    refused = world.replan(plan=world.in_order)
    assert not refused.ok, refused
    assert refused.detail.startswith("this session started on the sub-plan the user approved"), refused.detail
    assert f"`{expected}`" in refused.detail, (world.state().node, expected, refused.detail)
    node = world.state().node
    opens_cycle = node in (Node.EXECUTING.value, Node.VERIFYING.value)
    names_course = ("To change course inside the approved order" in refused.detail
                    and f"`{norm_handoff.LEAVE_ORDER_MARKER}`" in refused.detail
                    and f"`{norm_handoff.DEPARTURE_VERBS[3]}` with no `--plan`" in refused.detail)
    assert names_course is opens_cycle, (
        f"BEHAVIOUR: at node={node} the refusal {'lacks' if opens_cycle else 'carries'} the way to "
        f"change course: {refused.detail}")
    assert _snapshot(world.state()) == before, "a refused plan changed the session"


def test_the_refusal_of_an_in_order_plan_names_the_verb_its_node_accepts_and_that_verb_is_then_run(
        departing, monkeypatch):
    """`replan --plan` of a plan inside the handed order is refused at every node the replan verb
    reaches that refusal from; each time the text names the verb that node accepts, and the walk
    runs that verb (the old text named the plan-less `replan` at every node)."""
    world = departing()
    store = world.store
    assert world.state().node == Node.EXECUTING.value
    _in_order_replan_names(world, norm_handoff.START_VERB)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok

    _in_order_replan_names(world, norm_handoff.RESULT_VERBS[0])
    cli.cmd_record_result(ns(session=DEP_CHILD, status="failed", actual="boom"), store=store)
    assert world.state().node == Node.DIAGNOSING.value

    _in_order_replan_names(world, "declare")
    assert cli.cmd_declare(ns(session=DEP_CHILD, expected="e", actual="a", mismatch="m"), store=store).ok
    _in_order_replan_names(world, "investigate")
    assert cli.cmd_investigate(ns(session=DEP_CHILD, localized_expectation="le", localized_actual="la",
                                  hypotheses=["h1", "h2"]), store=store).ok
    _in_order_replan_names(world, "critique")
    assert cli.cmd_critique(ns(
        session=DEP_CHILD, functional_ground="fg", replanning_task="rt", failure_address="resource",
        cause_category="implementation_defect", machinery_induced="false", mechanism="none",
        functional_place="verification"), store=store).ok
    _in_order_replan_names(world, norm_handoff.NORMALIZE_VERB)
    assert cli.cmd_normalize(ns(session=DEP_CHILD, factor="reproducible cause", level="note"),
                             store=store).ok
    _in_order_replan_names(world, "replan")
    assert world.replan().ok
    assert world.state().node == Node.VERIFYING.value

    _in_order_replan_names(world, norm_handoff.START_VERB)
    assert cli.cmd_next_stage(ns(session=DEP_CHILD), store=store).ok
    delivered = world.tmp / "venue" / "tests"
    delivered.mkdir(parents=True, exist_ok=True)
    (delivered / "test_mod.py").write_text("def test_it():\n    pass\n", encoding="utf-8")
    monkeypatch.chdir(world.tmp / "venue")
    passed = cli.cmd_record_result(ns(
        session=DEP_CHILD, status="passed", actual="ok", control="reviewed: ok",
        observation=STAGE_OBSERVATIONS[0]), store=store)
    assert passed.ok, (passed.detail, passed.data)
    assert world.state().node == Node.VERIFYING.value and not world.state().ready_stages()
    _in_order_replan_names(world, norm_handoff.RESULT_VERBS[1])
    assert cli.cmd_verify_final(ns(session=DEP_CHILD), store=store).ok
    assert world.state().node == Node.RESOLUTION.value
    _in_order_replan_names(world, "COMPLETED:")


def test_a_plan_path_refusal_after_the_last_stage_passed_names_verify_final(
        store, venued_fixtures_dir, monkeypatch):
    child_start(store, monkeypatch, handoff_record(venued_fixtures_dir))
    assert cli.cmd_next_stage(ns(session="asp-child"), store=store).ok
    assert cli.cmd_record_result(ns(
        session="asp-child", status="passed", actual="ok", control="reviewed: ok",
        observation=STAGE_OBSERVATIONS[0]), store=store).ok
    state = store.load("asp-child")
    assert state.node == Node.VERIFYING.value and not state.ready_stages()
    for verb in ("plan", "classify"):
        refused = plan_verb_call(store, "asp-child", verb)
        assert not refused.ok and f"`{norm_handoff.RESULT_VERBS[1]}`" in refused.detail, refused.detail
        assert f"`{norm_handoff.START_VERB}`" not in refused.detail
    assert cli.cmd_verify_final(ns(session="asp-child"), store=store).ok
