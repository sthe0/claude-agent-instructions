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

import json

import pytest

from agentctl import cli, norm_handoff, sub_plan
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
        assert directive.detail == norm_handoff.STARTED_REFUSALS[verb]
        assert store.load("asp-child").to_dict() == before, "a refused verb changed the session"

    def test_the_plan_path_verbs_still_work_on_a_session_that_did_not_start_approved(
            self, store, venued_fixtures_dir, monkeypatch):
        """The exempt flows: a child under a handoff without the block, and a session nobody linked."""
        child_start(store, monkeypatch, handoff_record(venued_fixtures_dir, block=False))
        assert plan_verb_call(store, "asp-child", "classify").ok
        _start(store, "asp-plain")
        assert plan_verb_call(store, "asp-plain", "classify").ok

    def test_every_way_on_verb_is_a_command_the_child_may_run(self):
        for verb in norm_handoff.STARTED_WAY_ON_VERBS:
            assert verb in OWN_CONTOUR_VERBS, f"{verb!r} is not a verb of the child's own channel"
            assert verb in cli.COMMANDS, f"{verb!r} is not an engine command"
        for text in (norm_handoff.STARTED_DETAIL, *norm_handoff.STARTED_REFUSALS.values()):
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


def started_child(monkeypatch, tmp_path):
    """A parent holding the approved sub-plan, its first dispatch, and the child engine session
    started under that dispatch's handoff (the transcript a resume needs is written)."""
    home, workdir = tmp_path / "home", tmp_path / "work"
    store = reuse._parent_session(home)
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

    def test_the_executors_work_spawn_still_gets_both(self, resume_world, tmp_path, monkeypatch):
        home, workdir = tmp_path / "home", tmp_path / "work"
        hold_subplan(reuse._parent_session(home), reuse.PARENT)
        spawned = dispatch(monkeypatch, home, workdir)
        record = _read_exported(spawned.spawned.env[HANDOFF_ENV])[3]
        assert norm_handoff.approved_block(record) is not None and spawned.says_execute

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


# --- departures of a started child ---------------------------------------------------------------

import dataclasses  # noqa: E402

from agentctl import cli_condition, gates, task_accumulator  # noqa: E402
from agentctl.config import Thresholds  # noqa: E402
from agentctl.state import condition_decide_marker  # noqa: E402
from conftest import declare_venue, spawn_handoff  # noqa: E402
from test_child_approval import (  # noqa: E402
    NOT_A_DIGEST, PARENT_CHECK, _covering_grants, _parent_norm, _spliced,
)
from test_order_agreement import armed_env  # noqa: E402,F401  (a fixture)
from test_stage_estimates import _user_choice  # noqa: E402

DEP_PARENT, DEP_CHILD = "dep-parent", "dep-child"


class Departing:
    """A parent session, a handoff for its stage 1 carrying the approved sub-plan, and the child
    started on it: the session a started child's difficulty cycle and departures run in. Every
    step is the real verb; the parent's stage may state binding conditions (id, text, set-by)."""

    def __init__(self, store, tmp_path, monkeypatch, *, conditions=(), grants_without=None):
        self.store, self.tmp = store, tmp_path
        norm = _parent_norm(tmp_path)
        if conditions:
            norm = dataclasses.replace(norm, description_place=(
                ("description", "the place", tuple(conditions), None, (), None),))
        self.norm = norm
        self.in_order_text = _spliced(parent_norm=norm.norm_digest(), final_checks=((PARENT_CHECK, 0),))
        self.in_order = self.plan("in_order.toml", self.in_order_text)
        cli.cmd_start(ns(session=DEP_PARENT, task="parent", goal="g", done_criterion="dc",
                         criterion_type="measurable", recursion_depth=0), store=store)
        record = norm_handoff.build_record(
            parent_session=DEP_PARENT, stage_index=1, kind="developer", norm=norm,
            grants=_covering_grants(self.in_order, without=grants_without), depth=1,
            parent_lineage=None, approved_subplan=approved_block_of(DEP_PARENT))
        monkeypatch.setenv(HANDOFF_ENV, spawn_handoff(store.root, record, DEP_CHILD))
        _start(store, DEP_CHILD)
        monkeypatch.delenv(HANDOFF_ENV)
        assert norm_handoff.started_approved(store.load(DEP_CHILD)), "setup: the child did not start"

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

    def replan(self, *, plan=None, breaks=()):
        return cli.cmd_replan(ns(
            session=DEP_CHILD, plan=plan, breaks_condition=list(breaks), renegotiation_decision=None,
            renegotiated_by=None, renegotiation_note=None, renormalize=False, reason=None),
            store=self.store)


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
        assert not refused.ok and refused.detail == norm_handoff.STARTED_PLAN_IN_ORDER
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
        assert routed.data["norm_mismatch"] is True and norm_handoff.ROUTE_TO_PARENT in routed.detail
        assert world.state().node == Node.DIAGNOSING.value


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
    assert norm_handoff.ROUTE_TO_PARENT in routed.detail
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
