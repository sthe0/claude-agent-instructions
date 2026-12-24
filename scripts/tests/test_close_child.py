"""`agentctl close-child`: a superseded linked child is closed by one engine command.

Every session here is built in a temporary store. The closure record is written into a
child's state directly (`write_closure`) or by the command; nothing touches the engine's
own store. `scripts/tests/test_close_child_mutants.py` removes one refusal at a time.
"""
from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentctl import (  # noqa: E402
    cli, cli_common, cli_condition, cli_order, cli_plan, cli_questions, cli_results, cli_review, cli_session,
    delivery, delivery_channel, machine, norm_handoff, plugins, premise, sub_plan,
)
from agentctl.state import (
    CheckKind, FinalCheck, InvariantError, LandedSpec, Node, PlanPresentation, SessionState,
    StageStatus, WeightClass,
)
from agentctl.store import ClosedChildSave, FileStateStore, replacing_closed_record
from lib import writer_pass
from reaper import liveness
from session_scope import registry

SCRIPTS = Path(__file__).resolve().parent.parent
README = SCRIPTS / "agentctl" / "README.md"
STAGE_PLAN = Path(__file__).resolve().parent / "fixtures" / "plan_two_stage.toml"
MANUAL_SECTION = "### Closing a superseded child (`close-child`)"
REFUSALS = (
    "no-resolved-sibling",
    "already-closed",
    "already-resolved",
    "not-a-child",
    "conversation-still-running",
)
REFUSAL_TESTS = {
    "no-resolved-sibling": "test_refuses_no_resolved_sibling",
    "already-closed": "test_refuses_already_closed",
    "already-resolved": "test_refuses_already_resolved",
    "not-a-child": "test_refuses_not_a_child",
    "conversation-still-running": "test_refuses_conversation_still_running",
}
CLOSURE_TEST = "test_closure_record_is_copied_before_the_node_changes"
#: The node a closed child holds, as the engine stores it.
CLOSED = "CLOSED"
STAGE_INDEX = 1


def _hook(name: str):
    """A `scripts/<name>.py` module, which its hyphenated name keeps from being imported."""
    key = name.replace("-", "_")
    spec = importlib.util.spec_from_file_location(key, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module  # a dataclass resolves its module through sys.modules
    spec.loader.exec_module(module)
    return module


def _stage():
    from agentctl.plan import load_plan

    return load_plan(str(STAGE_PLAN), strict=False).stages[0]


def _session(sid: str, *, node: str = "EXECUTING", parent: str | None = None, stages=()) -> SessionState:
    state = SessionState(session_id=sid, task_id=f"task-{sid}")
    state.node = node
    state.approval.passed = True
    state.resolution.passed = node == "RESOLVED"
    if parent is not None:
        state.parent_link = {"parent_session": parent, "stage_index": STAGE_INDEX, "depth": 1}
    state.stages = list(stages)
    return state


def write_closure(state: SessionState, sibling: str) -> None:
    """The closure record and the node of a closed child, written straight into the state."""
    state.log("close_child", node=CLOSED, superseded_by=sibling,
              parent_session=state.parent_link["parent_session"],
              stage_index=state.parent_link["stage_index"],
              stage=dataclasses.asdict(state.stages[0]) if state.stages else None)
    state.node = CLOSED


def _run(root: Path, command: str, **flags) -> dict:
    argv = ["--state-root", str(root), command]
    for name, value in flags.items():
        if name == "_bare":  # flags without a value
            argv.extend(value)
        else:
            argv.extend(["--" + name.rstrip("_").replace("_", "-"), str(value)])
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv)
        except SystemExit as exit_:
            # An exit is the parser's refusal, for instance an unknown command.
            return {"ok": False, "rc": exit_.code, "data": {}, "detail": err.getvalue()}
    result = json.loads(out.getvalue())
    result["rc"] = rc
    return result


def _refused(world: Path, session: str) -> dict:
    """The answer of `close-child` for `session`, once it ran at all: a refusal is an
    answer with a node; a parser exit, as for an unknown command, is not."""
    result = _run(world, "close-child", session=session, superseded_by="sib-1")
    assert "node" in result, f"close-child did not run: {result['detail']}"
    return result


@pytest.fixture
def world(tmp_path, monkeypatch) -> Path:
    """The state root of a temporary engine store; the session-scope registry and the agent
    home of the hooks point into the same temporary tree."""
    home = tmp_path / "home"
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setattr(registry, "DEFAULT_SCOPES_DIR", tmp_path / "scopes")
    return home / "agentctl" / "state"


# --- the command -----------------------------------------------------------------------------


def test_closure_record_is_copied_before_the_node_changes(world):
    store = FileStateStore(world)
    child, sibling, parent = "child-a", "child-b", "parent-1"
    store.save(_session(parent))
    store.save(_session(sibling, node="RESOLVED", parent=parent))
    store.save(_session(child, parent=parent, stages=[_stage()]))

    result = _run(world, "close-child", session=child, superseded_by=sibling)

    assert (result["ok"], result["node"]) == (True, CLOSED), result
    closed = store.load(child)
    assert closed.node == CLOSED
    assert closed.resolution.passed is False
    assert [s.outcome.status for s in closed.stages] == [s.outcome.status for s in _session(child, stages=[_stage()]).stages]
    assert [e["event"] for e in closed.history if e["event"] == "resolve"] == []
    record = {k: v for k, v in closed.history[-1].items() if k != "ts"}
    assert record == {
        "event": "close_child", "node": CLOSED, "superseded_by": sibling,
        "parent_session": parent, "stage_index": STAGE_INDEX,
        "stage": dataclasses.asdict(_stage()),
    }


def test_two_resolved_children_each_closure_names_its_flagged_sibling(world):
    store = FileStateStore(world)
    parent, resolved = "parent-1", {"sib-1": "task-1", "sib-2": "task-2"}
    store.save(_session(parent))
    for sid, task in resolved.items():
        store.save(_session(sid, node="RESOLVED", parent=parent))
    live = {"child-1": "sib-1", "child-2": "sib-2"}
    for sid in live:
        store.save(_session(sid, parent=parent))

    for child, flagged in live.items():
        assert _run(world, "close-child", session=child, superseded_by=flagged)["ok"] is True
        closure = store.load(child).history[-1]
        assert closure["superseded_by"] == flagged
        assert set(closure) == {"ts", "event", "node", "superseded_by", "parent_session", "stage_index", "stage"}


def _refusal_world(world, *, child_node="EXECUTING", linked=True, sibling="RESOLVED"):
    store = FileStateStore(world)
    parent = "parent-1"
    store.save(_session(parent))
    store.save(_session("child-a", node=child_node, parent=parent if linked else None))
    if sibling is not None:
        store.save(_session("sib-1", node=sibling, parent=parent))
    return store


def test_refuses_no_resolved_sibling(world):
    store = _refusal_world(world, sibling=None)
    refused = _refused(world, "child-a")
    assert refused["ok"] is False
    assert refused["data"]["reason"] == "no-resolved-sibling"
    assert store.load("child-a").node == "EXECUTING"


def test_refuses_already_closed(world):
    store = _refusal_world(world)
    closed = store.load("child-a")
    write_closure(closed, "sib-1")
    store.save(closed)

    refused = _refused(world, "child-a")

    assert (refused["ok"], refused["data"]["reason"]) == (False, "already-closed")
    assert len(store.load("child-a").history) == len(closed.history)


def test_refuses_already_resolved(world):
    _refusal_world(world)
    resolved = FileStateStore(world).load("sib-1")

    refused = _refused(world, "sib-1")

    assert (refused["ok"], refused["data"]["reason"]) == (False, "already-resolved")
    assert FileStateStore(world).load("sib-1").to_json() == resolved.to_json()


def test_refuses_not_a_child(world):
    _refusal_world(world, linked=False)

    for session in ("child-a", "no-such-session"):
        refused = _refused(world, session)
        assert (refused["ok"], refused["data"]["reason"]) == (False, "not-a-child")


def test_refuses_conversation_still_running(world):
    store = _refusal_world(world)
    registry.heartbeat("child-a", time.time(), registry.DEFAULT_SCOPES_DIR, os.getpid())

    refused = _refused(world, "child-a")

    assert refused["ok"] is False
    assert refused["data"]["reason"] == "conversation-still-running"
    assert "conversation child-a still runs" in refused["detail"]
    assert store.load("child-a").node == "EXECUTING"


def test_the_running_rule_reads_the_ttl_of_the_hook(world, monkeypatch):
    from agentctl import cli_control

    _refusal_world(world)
    hook = cli_control._scope_conflict_rule()
    registry.heartbeat("child-a", time.time() - 30, registry.DEFAULT_SCOPES_DIR, os.getpid())

    assert _run(world, "close-child", session="child-a", superseded_by="sib-1")["data"]["reason"] == "conversation-still-running"
    monkeypatch.setattr(hook, "LIVE_TTL_S", 5.0)
    assert _run(world, "close-child", session="child-a", superseded_by="sib-1")["ok"] is True


def test_a_closed_node_without_a_parent_link_is_not_a_session_state(world):
    state = _session("orphan")
    state.node = CLOSED
    with pytest.raises(InvariantError, match="parent_link"):
        FileStateStore(world).save(state)


def _closed_child(world, *, settled=False) -> FileStateStore:
    """A linked child closed with `sib-1` as the sibling that delivered its stage; with
    `settled`, its stage record holds the outcome PASSED, as a child closed after its
    work was delivered and recorded does."""
    store = _refusal_world(world)
    child = store.load("child-a")
    stage = _stage()
    if settled:
        stage.outcome.status = StageStatus.PASSED.value
    child.stages = [stage]
    write_closure(child, "sib-1")
    store.save(child)
    return store


def test_status_drive_and_record_result_answer_for_a_closed_child(world):
    store = _closed_child(world)
    before = store.load("child-a").to_json()

    status = _run(world, "status", session="child-a")
    drive = _run(world, "drive", session="child-a")
    record = _run(world, "record-result", session="child-a", status="passed", actual="a")
    close = _run(world, "close", session="child-a", status="passed")
    block = _run(world, "block", session="child-a")

    assert (status["ok"], status["node"]) == (True, CLOSED)
    assert status["data"]["resolution_passed"] is False
    assert (drive["ok"], drive["node"]) == (False, CLOSED)
    for result in (record, close):
        assert result["ok"] is False
    assert (block["ok"], block["node"]) == (False, CLOSED)
    assert store.load("child-a").to_json() == before
    assert machine.legal_targets(CLOSED) == []


def test_resolve_does_not_run_for_a_closed_child(world, monkeypatch):
    """No gate of the resolution evaluates for a closed child, settled or not: the
    refusal comes before the first one."""
    from agentctl import cli_final

    logged = []
    monkeypatch.setattr(cli_final, "_log_gate", lambda *a, **k: logged.append(a))
    store = _closed_child(world, settled=True)
    before = store.load("child-a").to_json()

    resolved = _run(world, "resolve", session="child-a", by="user", quality=4)

    assert (resolved["ok"], resolved["node"]) == (False, CLOSED)
    assert logged == []
    assert store.load("child-a").to_json() == before


#: The arguments, beside `--session`, that the table test gives each command of the
#: engine: the ones its parser demands and the ones a run needs to reach the code that
#: saves. `reset` is run by the test with the `--task` its parser demands, and without
#: `--force` it refuses. A command added to `cli.COMMANDS` belongs here.
COMMAND_ARGUMENTS: dict[str, dict[str, str]] = {
    "start": {"task": "new-task"},
    "plugin-activate": {"plugin": "tracker"},
    "plugin-deactivate": {"plugin": "tracker"},
    "plugin-record": {"plugin": "tracker", "phase": "result"},
    "ledger-add": {"id": "c1", "status": "axiom"},
    "ledger-candidate": {"id": "k2"},
    "ledger-dispose": {"id": "k1", "as_": "dismissed", "reason": "not load-bearing"},
    "ledger-enumerate": {"artifact": "stage"},
    "question-raise": {"id": "q2", "target": "stage", "control": "stage 1 done_criterion"},
    "question-research": {"id": "q1", "attempted": "read the code"},
    "question-dispose": {"id": "q1", "to": "assumed"},
    "question-rebind": {"id": "q1", "confirm_still_valid": "yes"},
    "question-retire": {"id": "q1", "reason": "the stage is gone"},
    "question-enumerate-worker": {"plan": str(STAGE_PLAN), "digest": "0" * 64},
    "question-enumerate-escape": {"reason": "enumerate_rounds_exhausted", "note": "the rounds are spent"},
    "question-candidate-dispose": {"id": "qc-1", "as_": "dismissed", "reason": "asked and answered"},
    "order-raise": {"id": "E1", "element": "one requirement"},
    "order-dispose": {"id": "E1", "as_": "cut", "reason": "not required"},
    "order-submit": {"plan": str(STAGE_PLAN)},
    "order-challenge-dismiss": {"id": "c-1", "note": "the challenge is met"},
    "plan-render": {"plan": str(STAGE_PLAN)},
    "plan-grants": {"plan": str(STAGE_PLAN)},
    "plan-generalizations": {"plan": str(STAGE_PLAN)},
    "plan-digest": {"plan": str(STAGE_PLAN)},
    "plan-externalize": {"plan": str(STAGE_PLAN)},
    "plan-seal": {"plan": str(STAGE_PLAN)},
    "plan-convert": {"plan": str(STAGE_PLAN), "out": "converted.toml"},
    "plan-convert-live": {"by": "agent"},
    "submit-plan": {"plan": str(STAGE_PLAN)},
    "confirm-delivery": {"by": "agent", "note": "a one-off run", "escape_reason": "other"},
    "plan-review": {"verdict": "pass"},
    "plan-review-pair-history": {"pair": "base-1"},
    "accept-protected-grant": {"id": "g-1", "note": "accepted"},
    "stage-review": {"verdict": "pass"},
    "code-review": {"verdict": "pass", "not_checked": "none"},
    "approve": {"by": "agent"},
    "resolve-permission": {"decision": "denied"},
    "evidence-dir": {"stage": "1"},
    "workspace-register": {"path": str(STAGE_PLAN.parent)},
    "record-result": {"status": "passed"},
    "record-landing": {"stage": "1", "head": "abc1234", "base": "def5678"},
    "declare": {"expected": "e", "actual": "a", "mismatch": "m"},
    "investigate": {"localized_expectation": "e", "localized_actual": "a"},
    "critique": {"functional_ground": "g", "replanning_task": "t"},
    "resolve": {"by": "user"},
    "reject": {"reason": "the order is withdrawn"},
    "fire-acknowledge": {"by": "user", "decision": "continue"},
    "check-coverage": {"new": "N1"},
    "adopt-escalation": {"child": "child-a"},
    "close-child": {"superseded_by": "sib-1"},
    "push-subplan": {"plan": str(STAGE_PLAN)},
    "task-reset": {"task": "task-child-a", "reason": "a new order", "by": "user"},
    "mandate-grant": {"by": "user"},
    "mandate-extend": {"days": "7", "by": "user"},
    "mandate-limits": {"by": "user"},
    "mandate-resume": {"by": "user"},
    "mandate-retry": {"by": "user", "issue": "1"},
    "mandate-stop": {},
    "mandate-status": {},
    "ledger-check": {},
    "question-list": {},
    "question-check": {},
    "question-enumerate": {},
    "order-agree": {},
    "order-list": {},
    "classify": {},
    "plan": {},
    "present-plan": {},
    "plan-review-delta": {},
    "plan-review-walk": {},
    "plan-review-compose": {},
    "risk-accept": {"concern_id": "c-1", "basis": "the fix is scheduled", "risk": "a stale answer for a day",
                    "author": "the0"},
    "accept": {"author": "the0", "verdict": "R1|pass", "bypass_reason": "the judge is not run in a test",
               "_bare": ("--bypass",)},
    "partition": {},
    "partition-units": {},
    "next-stage": {},
    "dispatch": {},
    "stage-grants": {},
    "grant-stats": {},
    "normalize": {"factor": "the gate read a record the engine no longer keeps"},
    "difficulty-open": {},
    "difficulty-close": {},
    "verify-final": {},
    "replan": {},
    "effort-check": {},
    "block": {},
    "unblock": {},
    "status": {},
    "children": {},
    "pop-subplan": {},
    "drive": {},
    "close": {},
    "plan-resources": {},
    "plan-edit": {"plan": str(STAGE_PLAN), "expect_sha256": "0" * 64, "edits": "[]"},
    "pr-round": {},
    "order-search": {"id": "s-1", "query": "closed child"},
    "order-executor-revise": {"why": "the means changed"},
    "condition-decide": {"objection": "ob-1", "value": "kept"},
    "estimate-correct": {"stage": "1", "minutes": "30", "basis": "the work grew"},
    "approve-resources": {"stage": "1", "by": "the0"},
    "approve-subplan": {"stage": "1", "by": "the0"},
    "approve-stage-resources": {"stage": "1"},
}
#: Commands whose function a run with the argument of the table still does not reach.
#: `workspace-register` takes a positional path, which `_run` cannot pass.
NOT_REACHED: tuple[str, ...] = ("workspace-register",)
#: The commands that arm a live child for the table test, run before the child is closed:
#: each leaves an active plugin or an entry that a later command of the same kind
#: disposes or replaces, so that a command which saves only an armed session, or only
#: one that holds the entry it names, reaches its save on the closed child.
ARMING = (
    ("plugin-activate", {"plugin": "ledger"}),
    ("plugin-activate", {"plugin": "premise"}),
    ("plugin-activate", {"plugin": "tracker"}),
    ("plugin-record", {"plugin": "tracker", "phase": "result"}),
    ("ledger-add", {"id": "c1", "status": "axiom"}),
    ("ledger-candidate", {"id": "k1"}),
    ("question-raise", {"id": "q1", "target": "stage", "control": "test_x"}),
    ("order-raise", {"id": "E1", "element": "one requirement"}),
)
#: One review act on the live child, which needs the plan and the weight class set
#: first: it records the concern `c-1` that `risk-accept` accepts.
REVIEW_ARMING = {"verdict": "revise", "concern": "blocking: the fix of c-1 is not scheduled",
                 "concern_id": "c-1"}


def _armed_child_file(world: Path, *, settled: bool) -> Path:
    """The state file of a closed child that holds a plan, a stage, the entries of `ARMING`
    and what the commands of `REACHES_SAVE` need to reach their save: a review concern,
    a question candidate, a presentation receipt and the landed check `record-landing`
    records against. A command refusing for want of one of them is read as the refusal
    it is, not as the refusal of a closed child."""
    _refusal_world(world)
    for command, arguments in ARMING:
        armed = _run(world, command, session="child-a", **arguments)
        assert armed["ok"], (command, armed)
    store = FileStateStore(world)
    child = store.load("child-a")
    child.plan_path, child.weight_class = str(STAGE_PLAN), WeightClass.SUBSTANTIVE.value
    store.save(child)
    reviewed = _run(world, "plan-review", session="child-a", **REVIEW_ARMING)
    assert reviewed["ok"], reviewed
    child = store.load("child-a")
    stage = _stage()
    if settled:
        stage.outcome.status = StageStatus.PASSED.value
    child.stages = [stage]
    child.weight_class = WeightClass.SUBSTANTIVE.value
    child.plan_path = str(STAGE_PLAN)
    child.repo_root = str(world.parent)
    child.final_check = [FinalCheck(command="", kind=CheckKind.LANDED.value,
                                    landed=LandedSpec(target="main", delivered_stage=1))]
    child.plugins["premise"]["candidates"] = [{"id": "qc-1", "statement": "is the record kept?"}]
    child.plan_presentations = [PlanPresentation(
        plan_path=str(STAGE_PLAN), kind="essence", plan_sha256="0" * 64, rendering_sha256="1" * 64,
        rendering_text="the plan", presented_ts=time.time())]
    write_closure(child, "sib-1")
    store.save(child)
    return world / "child-a.json"


def _landing_runner(argv: "list[str]", *_args, **_kwargs) -> SimpleNamespace:
    """Answers the two `git rev-parse` calls of `record-landing` with the commit each
    names and its `merge-base` call with an ancestor, so that the command reaches its
    save without a repository."""
    sha = argv[-1].rstrip("{commit}") if "rev-parse" in argv else ""
    return SimpleNamespace(returncode=0, stdout=sha, stderr="")


def _files(root: Path) -> "dict[str, bytes]":
    """Every file of a directory with its bytes."""
    return {entry.name: entry.read_bytes() for entry in root.iterdir()}


def _files_but(root: Path, session: str) -> "dict[str, bytes]":
    """Every file of a directory but those named for `session`, whose own act moves them."""
    return {name: data for name, data in _files(root).items() if not name.startswith(session)}


def _count_refused_saves(monkeypatch) -> "dict[str, int]":
    """Count, per session, the saves of `FileStateStore` the store refuses, by a run
    made with the wrapper this installs."""
    refused_saves: "dict[str, int]" = {}
    save = FileStateStore.save

    def counting_save(self, state):
        refused_saves.setdefault(state.session_id, 0)
        try:
            save(self, state)
        except ClosedChildSave:
            refused_saves[state.session_id] += 1
            raise

    monkeypatch.setattr(FileStateStore, "save", counting_save)
    return refused_saves


def _present_essence(world: Path, directory: Path) -> dict:
    """The last answer of `present-plan --kind essence` for the session, with the lines
    the command asks for pasted into the rendering, as the coordinator does."""
    rendering = directory / "essence.md"
    rendering.write_text("the plan\n", encoding="utf-8")
    for _ in range(6):
        answer = _run(world, "present-plan", session="child-a", kind="essence",
                      rendering_file=str(rendering))
        if answer["ok"]:
            return answer
        data = answer.get("data") or {}
        lines = [*(data.get("pointer_lines") or []), *(data.get("floor_lines") or []),
                 *(data.get("generalizations_block") or ""), *(data.get("overrides_block") or "")]
        if not any(lines):
            return answer
        rendering.write_text(rendering.read_text(encoding="utf-8").rstrip("\n") + "\n"
                             + "\n".join(line for line in lines if line) + "\n", encoding="utf-8")
    return answer


def _refuses_closed_child(answer: dict) -> bool:
    return (answer["ok"] is False and answer.get("node") == CLOSED and answer.get("action") == "noop"
            and "session 'child-a' was closed by `agentctl close-child`" in answer["detail"])


#: The commands that reach a save of the closed child's state when nothing refuses it.
REACHES_SAVE = (
    "normalize",
    "risk-accept",
    "accept",
    "record-landing",
)


@pytest.mark.parametrize("settled", [False, True])
def test_no_command_moves_a_closed_child(world, monkeypatch, settled):
    """No command of the engine, run for a closed child, leaves a file changed or added in
    the child's state directory, and every command whose save the store refuses answers
    with the refusal of a closed child. Every command in `cli.COMMANDS` runs with
    `--session` naming the child and the arguments of `COMMAND_ARGUMENTS`; the child holds
    what a command needs to reach its save, so that no command refuses for want of
    something the test did not give it. The four commands of `REACHES_SAVE` are refused by
    the store and each answers the refusal; any other command reaching a refused save
    fails the test. `reset` runs twice, bare and with `--task`, and both times it refuses
    without `--force`. `reset --force` discards a closed child like any other session
    (`test_reset_force_discards_a_closed_child`). A command that writes a file outside the
    state directory (`plan-convert --out`) writes it under the temporary tree, not under
    the directory the tests run from."""
    path = _armed_child_file(world, settled=settled)
    monkeypatch.chdir(world.parent.parent)
    monkeypatch.setattr(cli_results, "subprocess_runner", _landing_runner)
    refused_saves = _count_refused_saves(monkeypatch)
    before = _files(world)
    reached = []
    for name, function in cli.COMMANDS.items():
        def counted(args, _name=name, _function=function, **kwargs):
            reached.append(_name)
            return _function(args, **kwargs)
        monkeypatch.setitem(cli.COMMANDS, name, counted)

    def no_process(*args, **kwargs):
        raise AssertionError(f"a command started a process: {args[:1]}")
    for spawn in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, spawn, no_process)

    def run(command: str, **arguments) -> dict:
        refused_before = refused_saves.get("child-a", 0)
        answer = _run(world, command, session="child-a", **arguments)
        after = _files(world)
        stopped[command] = refused_saves.get("child-a", 0) > refused_before
        names = sorted(set(after) ^ set(before) | {name for name in before if after.get(name) != before[name]})
        if names:
            touched[command] = names
        for entry in world.iterdir():  # every later command meets the closed child again
            if entry.name not in before:
                entry.unlink()
            elif entry.read_bytes() != before[entry.name]:
                entry.write_bytes(before[entry.name])
        return answer

    results, touched, stopped = {}, {}, {}
    for flags in ({}, {"task": "new-task"}):
        results["reset"] = run("reset", **flags)
    for name, arguments in COMMAND_ARGUMENTS.items():
        results[name] = run(name, **arguments)
    assert touched == {}, f"commands that changed a file of the closed child: {touched}"
    unanswered = [name for name, refused in stopped.items() if refused and not _refuses_closed_child(results[name])]
    assert unanswered == [], {name: results[name]["detail"] for name in unanswered}
    assert sorted(name for name, refused in stopped.items() if refused) == sorted(REACHES_SAVE), \
        "commands whose save the store refused"
    reset = results["reset"]
    assert _refuses_closed_child(reset), reset

    assert set(COMMAND_ARGUMENTS) == set(cli.COMMANDS) - {"reset"}, "a command was added to the engine or removed from the table"
    unreached = sorted(set(COMMAND_ARGUMENTS) - set(NOT_REACHED) - set(reached))
    assert unreached == [], {name: results[name]["detail"] for name in unreached}
    assert len(reached) == len(set(reached)), "a command ran twice"
    for name in NOT_REACHED:
        assert results[name]["rc"] == 2, (name, results[name])


#: The commands of the engine that refuse a closed child in the command itself, before
#: anything is written: the state of a session is replaced (`start`) or gets an entry that
#: the command records, or a file is written beside the state before the save. Both lines
#: are kept. The command's refusal answers before the command books anything, takes a lock
#: or writes; the guard of the store is the line for every writer, with or without a
#: refusal of its own, and it is what stops a writer whose own refusal is gone. `pr-round`
#: refuses before it writes too and is not named here: it takes the session's lock, a file
#: in the state directory, before it reads the state, so the store's refusal alone does not
#: keep a closed child's directory as it was; its refusal has a test of its own in
#: `test_close_child_mutants.py`.
WRITERS = (
    "start",
    "plugin-activate",
    "plugin-deactivate",
    "plugin-record",
    "ledger-add",
    "ledger-candidate",
    "ledger-dispose",
    "question-raise",
    "question-research",
    "question-dispose",
    "question-rebind",
    "question-retire",
    "question-candidate-dispose",
    "order-raise",
    "order-dispose",
    "submit-plan",
    "plan-review",
    "confirm-delivery",
    "present-plan",
    "order-search",
)
#: The commands of `WRITERS` that write their delivery stamp beside the state file before
#: their save: `confirm-delivery` with or without a delivery channel, `present-plan` only
#: through a channel that answers. Without its own refusal the command writes its stamp,
#: which is why both are kept: the
#: command's refusal answers before the command books anything, takes a lock or writes a
#: file; the guard is the line for every writer, with or without a refusal of its own.
STAMP_WRITERS = ("confirm-delivery", "present-plan")


def _closed_child_file(world: Path, *, settled: bool) -> Path:
    _closed_child(world, settled=settled)
    return world / "child-a.json"


def _stamp(world: Path) -> str:
    """The name of the delivery stamp beside the state file of the child."""
    return delivery.stamp_path_for(world / "child-a.json").name


def _answering_channel(monkeypatch) -> "list[str]":
    """A delivery channel configured for the run that answers every delivery; the list of
    the kinds it was asked for is returned."""
    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "0")
    monkeypatch.setenv(writer_pass.OVERRIDE_ENV, "0")
    asked: "list[str]" = []
    monkeypatch.setattr(delivery_channel, "load_command", lambda: ["channel-of-the-test"])
    monkeypatch.setattr(
        delivery_channel, "deliver",
        lambda kind, payload: asked.append(kind) or delivery_channel.Delivery(kind, "0" * 64, True))
    return asked


@pytest.mark.parametrize("command", WRITERS)
def test_writer_refuses_a_closed_child(world, monkeypatch, tmp_path, command):
    """Each command refuses a closed child before it writes anything: the refusal is the
    command's own, and it comes before the save the store would refuse. For `present-plan`
    a delivery channel is configured that answers, so that the stamp the refusal keeps
    from being written could be written; the stamp of `confirm-delivery` needs no channel."""
    _armed_child_file(world, settled=False)
    if command == "present-plan":
        _answering_channel(monkeypatch)
    before = _files(world)

    if command == "present-plan":
        answer = _present_essence(world, tmp_path)
    else:
        answer = _run(world, command, session="child-a", **COMMAND_ARGUMENTS[command])

    assert _stamp(world) not in _files(world), f"{command} wrote its stamp for the closed child"
    assert _files(world) == before, f"{command} wrote a file for the closed child"
    assert _refuses_closed_child(answer), answer


@pytest.mark.parametrize("command", REACHES_SAVE)
def test_command_reaching_its_save_changes_no_file_of_a_closed_child(world, monkeypatch, command):
    """The commands with no refusal of their own: the store refuses their save, and the
    command answers with the refusal of a closed child."""
    _armed_child_file(world, settled=False)
    before = _files(world)
    monkeypatch.setattr(cli_results, "subprocess_runner", _landing_runner)

    refused = _run(world, command, session="child-a", **COMMAND_ARGUMENTS[command])

    assert _files(world) == before, f"{command} changed the closed child"
    assert _refuses_closed_child(refused), refused


def test_a_refused_command_leaves_no_last_refusal_for_a_closed_child(world):
    """A command refused for a closed child leaves no last-refusal sidecar in the child's
    state directory: the directory holds the files the closure left and no entry more."""
    _armed_child_file(world, settled=False)
    before = _files(world)

    refused = _run(world, "submit-plan", session="child-a", **COMMAND_ARGUMENTS["submit-plan"])

    assert _refuses_closed_child(refused), refused
    assert sorted(entry.name for entry in world.iterdir()) == sorted(before)


#: A stamp given to the prompt of a linked child in the two tests of the judge below.
GRANDCHILD_STAMP = 1_700_000_000.5


def test_an_act_of_a_child_of_a_closed_child_adds_no_file_beside_its_record(world):
    """The prompt stamp of a linked child is judged on its parent's segment under the parent's
    lock, and the lock is a file beside the parent's state. For a parent that is a closed child
    the stamp moves the child's own files only: every other file of the state directory is as
    it was, the closed record among them."""
    store = _refusal_world(world)
    store.save(_session("grandchild-1", parent="child-a", stages=[_stage()]))
    closed = _refused(world, "child-a")
    assert closed["ok"], closed
    before = _files_but(world, "grandchild-1")

    cli_common.stamp_and_judge("grandchild-1", GRANDCHILD_STAMP, store=store)

    assert store.load("grandchild-1").last_user_prompt_ts == GRANDCHILD_STAMP
    assert _files_but(world, "grandchild-1") == before


@pytest.mark.parametrize("closed_before_the_lock", [False, True])
def test_a_parent_closed_before_the_judge_takes_its_lock_is_not_judged(world, monkeypatch,
                                                                        closed_before_the_lock):
    """`close-child` takes no lock, so it can close a parent between the judge's read of its
    record and the taking of its lock. The record is read again under the lock, and a parent
    closed meanwhile is not judged; a parent left open meanwhile is judged."""
    store = _refusal_world(world)
    store.save(_session("grandchild-1", parent="child-a", stages=[_stage()]))
    lock = cli_common._state_lock

    def lock_taken(state_store, session_id, *args, **kwargs):
        if closed_before_the_lock and session_id == "child-a":
            closed = _refused(world, "child-a")
            assert closed["ok"], closed
        return lock(state_store, session_id, *args, **kwargs)

    judged = []
    monkeypatch.setattr(cli_common, "_state_lock", lock_taken)
    monkeypatch.setattr(cli_common, "_judge_act",
                        lambda state, *args, **kwargs: judged.append(state.session_id))

    cli_common.stamp_and_judge("grandchild-1", GRANDCHILD_STAMP, store=store)

    assert ("child-a" in judged) is not closed_before_the_lock


def test_confirm_delivery_leaves_no_stamp_for_a_closed_child(world):
    """`confirm-delivery` writes its stamp beside the state before it saves the state:
    for a closed child neither the stamp nor the state is written."""
    _armed_child_file(world, settled=False)
    before = _files(world)

    refused = _run(world, "confirm-delivery", session="child-a", **COMMAND_ARGUMENTS["confirm-delivery"])

    assert _files(world) == before
    assert _refuses_closed_child(refused), refused


def test_present_plan_leaves_no_stamp_for_a_closed_child_when_a_channel_answers(world, monkeypatch, tmp_path):
    """With a delivery channel configured that answers, `present-plan --kind essence` would
    write its stamp beside the state file and then save the closed child. For a closed
    child the channel is not asked, no file is added or changed and the answer is the
    refusal of a closed child."""
    _armed_child_file(world, settled=False)
    before = _files(world)
    asked = _answering_channel(monkeypatch)

    answer = _present_essence(world, tmp_path)

    assert _files(world) == before, "present-plan wrote a file for the closed child"
    assert _refuses_closed_child(answer), answer
    assert asked == []


@pytest.mark.parametrize("command", WRITERS, ids=WRITERS)
def test_without_its_own_refusal_the_store_stops_the_writer(world, monkeypatch, tmp_path, command):
    """For one run the refusal of a closed child answers nothing in the commands, so the
    command runs as if it had no refusal of its own, and the store's guard stays: the
    writer reaches a save and the store refuses it, and no file of the child's state
    directory is added or changed, with one exception: `confirm-delivery` writes its
    stamp with no delivery channel, and it is the one file these rows, which configure
    none, let it add. With a channel configured that answers, a command of `STAMP_WRITERS`
    writes its stamp and nothing else
    (`test_without_its_own_refusal_a_stamp_writer_writes_only_its_stamp`).
    So each writer is stopped twice, by its own refusal and by the guard. The answer of
    the run is left as it is: `cli.main` turns the refusal of the store into the refusal
    of a closed child."""
    _armed_child_file(world, settled=False)
    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "0")
    monkeypatch.setenv(writer_pass.OVERRIDE_ENV, "0")
    before = _files(world)
    refused_saves = _count_refused_saves(monkeypatch)
    for module in (cli_session, cli_questions, cli_review, cli_plan, cli_order):
        monkeypatch.setattr(module, "closed_child_refusal", lambda state: None, raising=False)
    monkeypatch.setattr(cli_order, "subprocess_runner",
                        lambda argv: SimpleNamespace(returncode=0, stdout="", stderr=""))

    if command == "present-plan":
        answer = _present_essence(world, tmp_path)
    else:
        answer = _run(world, command, session="child-a", **COMMAND_ARGUMENTS[command])

    after = _files(world)
    # `confirm-delivery` writes its stamp with no delivery channel, so its row may add that
    # one file; the stamp of every other command is written only through a channel.
    stamp = _stamp(world)
    added = {stamp} if command == "confirm-delivery" else set()
    assert set(after) - set(before) <= added, f"{command} added a file for the closed child"
    assert refused_saves["child-a"] > 0, f"{command} reached no save of the closed child: {answer}"
    assert {name: content for name, content in after.items() if name != stamp} == \
        {name: content for name, content in before.items() if name != stamp}, \
        f"{command} changed the closed child"
    assert _refuses_closed_child(answer), answer


@pytest.mark.parametrize("command", STAMP_WRITERS, ids=STAMP_WRITERS)
def test_without_its_own_refusal_a_stamp_writer_writes_only_its_stamp(world, monkeypatch, tmp_path, command):
    """Without its own refusal a command of `STAMP_WRITERS` writes its stamp beside the state
    file, and the stamp is the only file added and no file is changed, because the store
    refuses the save that follows it. A delivery channel is configured that answers: the
    stamp of `present-plan` is written only through one."""
    _armed_child_file(world, settled=False)
    asked = _answering_channel(monkeypatch)
    before = _files(world)
    assert _stamp(world) not in before
    refused_saves = _count_refused_saves(monkeypatch)
    for module in (cli_session, cli_questions, cli_review, cli_plan):
        monkeypatch.setattr(module, "closed_child_refusal", lambda state: None, raising=False)

    if command == "present-plan":
        answer = _present_essence(world, tmp_path)
        assert asked, "the stamp of present-plan is written only through a channel"
    else:
        answer = _run(world, command, session="child-a", **COMMAND_ARGUMENTS[command])

    after = _files(world)
    assert set(after) - set(before) == {_stamp(world)}, f"files added for the closed child: {sorted(set(after) ^ set(before))}"
    assert {name: content for name, content in after.items() if name != _stamp(world)} == before, \
        f"{command} changed the closed child"
    assert refused_saves["child-a"] > 0, f"{command} reached no save of the closed child: {answer}"
    assert _refuses_closed_child(answer), answer


# --- the store --------------------------------------------------------------------------------


def test_store_refuses_the_save_of_a_closed_record(world):
    """`FileStateStore.save` writes nothing when the record on disk is closed, changed or
    not, and raises `ClosedChildSave`, which carries the session id and the closed record
    on disk, not the state that was to be saved. No temporary file stays in the root."""
    _armed_child_file(world, settled=False)
    store = FileStateStore(world)
    before = _files(world)

    for changed in (False, True):
        child = store.load("child-a")
        if changed:
            child.log("record_result", status="passed")
        with pytest.raises(ClosedChildSave) as raised:
            store.save(child)
        assert raised.value.session_id == "child-a"
        assert _files(world) == before


def test_store_saves_the_transitions_out_of_and_into_a_closed_record(world):
    """The store refuses every save over a record that is closed on disk. The closing of
    a child is written, because the record on disk is not closed when it is saved; the
    new state `reset --force` builds is written only through `replacing_closed_record`,
    the way that command saves it; every save of a record that is not closed is written as
    before."""
    store = _closed_child(world, settled=False)
    before = _files(world)
    fresh = _session("child-a", node="CLASSIFIED")
    fresh.log("reset")

    with pytest.raises(ClosedChildSave):
        store.save(fresh)
    assert _files(world) == before

    with replacing_closed_record():
        store.save(fresh)

    assert store.load("child-a").node == "CLASSIFIED"
    live = _session("child-a", node="EXECUTING")
    store.save(live)
    assert store.load("child-a").node == "EXECUTING"


def test_store_refuses_a_state_read_before_the_closure(world):
    """A live state loaded before its session was closed and saved after it: the record
    on disk is closed, so the store refuses the save whatever the node of the state in
    memory, and the closed record stays as the closure wrote it."""
    store = _refusal_world(world)
    live = store.load("child-a")
    assert live.node != CLOSED and _refused(world, "child-a")["ok"]
    before = _files(world)

    with pytest.raises(ClosedChildSave) as raised:
        store.save(live)

    assert raised.value.session_id == "child-a"
    assert _files(world) == before
    assert store.load("child-a").node == CLOSED


def test_a_resumed_child_closed_after_its_load_is_not_saved_over(world, monkeypatch):
    """The spawner loads the state of the child it will resume and saves it with the
    renewed link before the child starts. When the child was closed between the two,
    the store refuses that save and the closed record stays as it is."""
    store = _refusal_world(world)
    resumed = store.load("child-a")
    assert _refused(world, "child-a")["ok"]
    before = _files(world)
    adopted = {"parent_session": "parent-1", "stage_index": STAGE_INDEX, "depth": 1, "norm_digest": "d"}
    monkeypatch.setattr(norm_handoff, "verify_env_value", lambda raw: (adopted, None))

    with pytest.raises(ClosedChildSave):
        _hook("spawn-specialist").refresh_resumed_child_link(store, resumed, "handoff")

    assert _files(world) == before


def test_spawner_starts_the_child_unlinked_when_the_renewed_link_is_refused(tmp_path, monkeypatch, capsys):
    """The same refusal met by the spawner itself, in the lines that handle it and in the ones
    that assemble the environment of the child: after the handler the spawner stands as an
    unlinked spawn. It prints its warning, the environment handed to the launch names neither a
    handoff nor an own session and holds no None, the command of the child names no session to
    resume or to take, and the closed record stays as the closure left it. The spawn is driven
    up to the launch with the helpers of `test_child_session_reuse`; the launcher is replaced
    by one that only records."""
    from test_child_contour_gate import _AMBIENT_ENV, HANDOFF_ENV, OWN_ENV, _parent_session
    from test_child_session_reuse import _spawn, _start_child_engine, _write_transcript

    for name in _AMBIENT_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agentctl-test-session")
    config = tmp_path / "config"
    (config / "skills" / "thinker").mkdir(parents=True)
    (config / "skills" / "thinker" / "SKILL.md").write_text("# stub thinker skill for tests\n",
                                                          encoding="utf-8")
    for name, value in {"HOME": tmp_path / "home", "CLAUDE_CONFIG_DIR": config,
                        "CLAUDE_AGENT_HOME": config}.items():
        monkeypatch.setenv(name, str(value))
    (tmp_path / "norms").mkdir()
    monkeypatch.setenv("AGENTCTL_NORM_ROOTS", str(tmp_path / "norms"))
    monkeypatch.setenv("AGENTCTL_REPLAN_AUTHORIZATION", "0")
    home, workdir = tmp_path / "home", tmp_path / "work"
    _parent_session(home)
    first = _spawn(monkeypatch, home, workdir)
    child = first.option("--session-id")
    store = _start_child_engine(monkeypatch, home, first)
    _write_transcript(workdir, child)

    # The handoff record is written and the child is closed before the save that would
    # renew its link: the closure lands between the spawner's load of the state and its save.
    write_record = norm_handoff.write_record

    closed_record = []

    def written_then_closed(root, record):
        written = write_record(root, record)
        closed = store.load(child)
        write_closure(closed, "sib-1")
        store.save(closed)
        closed_record.append(store.path(child).read_bytes())
        return written

    monkeypatch.setattr(norm_handoff, "write_record", written_then_closed)
    second = _spawn(monkeypatch, home, workdir)
    assert closed_record, "the setup: the closure did not land"
    closed = closed_record[0]

    assert None not in second.env.values(), "a None in the environment stops the launch"
    assert "warning: norm handoff not written, spawning unlinked: " in capsys.readouterr().err
    assert HANDOFF_ENV not in second.env, "the unlinked child is handed a handoff"
    assert OWN_ENV not in second.env, "the unlinked child is handed an own session"
    assert {"--resume", "--session-id"}.isdisjoint(second.cmd), second.cmd
    assert store.path(child).read_bytes() == closed, "the spawner wrote the closed child's record"


def test_close_child_saves_the_closing(world):
    """`close-child` saves the closed state of the child it closes: the record on disk is
    not closed yet when that save is made."""
    _refusal_world(world)

    closed = _run(world, "close-child", session="child-a", superseded_by="sib-1")

    assert closed["ok"], closed
    assert FileStateStore(world).load("child-a").node == CLOSED



@pytest.mark.parametrize("if_absent", [(), ("--if-absent",)])
def test_start_refuses_a_closed_child(world, if_absent):
    """With `--if-absent`, `start` used to answer that the closed child is a session
    that is live; without it, `start` replaced the closed child with a fresh session."""
    path = _closed_child_file(world, settled=False)
    before = path.read_bytes()

    registered = _run(world, "start", session="child-a", task="new-task", _bare=if_absent)

    assert (registered["ok"], registered["node"]) == (False, CLOSED), registered
    assert "was closed by `agentctl close-child`" in registered["detail"]
    assert path.read_bytes() == before


def test_reset_force_discards_a_closed_child(world):
    """`reset --force` discards a closed child's record as any other session's: it is
    the one command and flag that does so by design, and it is the one caller that saves
    inside `replacing_closed_record`."""
    store = _closed_child(world)
    assert (store.load("child-a").node, len(store.load("child-a").history)) == (CLOSED, 1)

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.main(["--state-root", str(world), "reset", "--session", "child-a", "--task", "new-task", "--force"])
    reset = json.loads(out.getvalue())

    assert (rc, reset["ok"], reset["node"]) == (0, True, "CLASSIFIED"), reset
    state = store.load("child-a")
    assert (state.task_id, state.node, [e["event"] for e in state.history]) == ("new-task", "CLASSIFIED", ["reset"])


# --- the readers ------------------------------------------------------------------------------


def test_liveness_does_not_count_a_closed_child_as_a_holder(world):
    store = FileStateStore(world)
    for sid in ("child-live", "child-closed", "child-resolved"):
        store.save(_session(sid))
    closed = store.load("child-closed")
    closed.parent_link = {"parent_session": "parent-1", "stage_index": STAGE_INDEX}
    closed.stages = [_stage()]
    write_closure(closed, "child-resolved")
    store.save(closed)
    resolved = store.load("child-resolved")
    resolved.node, resolved.resolution.passed = Node.RESOLVED.value, True
    store.save(resolved)

    tasks, error = liveness.read_engine_tasks(world)

    assert (error, [t.session_id for t in tasks]) == (None, ["child-live"])


def test_engine_start_hook_says_the_closed_child_is_closed(world, monkeypatch, capsys):
    store = FileStateStore(world)
    child = _session("child-a", parent="parent-1", stages=[_stage()])
    write_closure(child, "sib-1")
    store.save(child)
    hook = _hook("hook-engine-start")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"session_id": "child-a", "prompt": "continue the work"})))
    stamped = []
    monkeypatch.setattr(hook, "_stamp_prompt_ts", lambda *a, **k: stamped.append(a))

    assert hook.main() == 0

    lines = capsys.readouterr().out.splitlines()
    closed = [line for line in lines if "is closed (node=CLOSED)" in line]
    assert len(closed) == 1
    assert "`agentctl close-child`" in closed[0]
    assert "Session `sib-1` continues the task." in closed[0]
    assert "agentctl reset" not in closed[0]
    assert not any(line.startswith("Live session") for line in lines)
    assert stamped == []


def test_closed_child_cannot_name_the_driving_pane(world, monkeypatch):
    from lib import engine_session_binding, session_title

    store = FileStateStore(world)
    parent = _session("parent-1")
    child = _session("child-a", parent="parent-1", stages=[_stage()])
    parent.task_title, child.task_title = "Root task", "Superseded child"
    parent.weight_class = child.weight_class = WeightClass.SUBSTANTIVE.value
    write_closure(child, "sib-1")
    store.save(parent)
    store.save(child)
    before = store.path("child-a").read_bytes()
    monkeypatch.setattr("agentctl.pane_title.read_env", lambda: {"TMUX_PANE": "%7", "AGENTCTL_TASK_TITLE": "1"})
    assert session_title._task_title("parent-1", None, resuming=True) == "Root task"
    engine_session_binding.record_drive("parent-1", "child-a", dt.datetime.now(dt.timezone.utc))
    assert session_title._task_title("parent-1", None, resuming=True) is None
    assert store.path("child-a").read_bytes() == before


def test_dashboard_shows_a_closed_child_as_closed(world):
    from plan_dashboard import model

    store = FileStateStore(world)
    child = _session("child-a", parent="parent-1")
    child.history = [{"event": "start", "ts": "2026-01-01T00:00:00+00:00"}]
    write_closure(child, "sib-1")
    child.history[-1]["ts"] = "2026-01-01T00:30:00+00:00"
    store.save(child)
    closed = store.load("child-a").to_dict()
    first = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    moment = first + dt.timedelta(hours=12)
    window = dt.timedelta(days=30)
    usage = [SimpleNamespace(ts=first + dt.timedelta(minutes=m), usd=1.0) for m in (10, 20, 40)]

    live = model._liveness(closed, moment, moment + dt.timedelta(minutes=5), window)
    finished = model.phases(closed, [], usage)

    def root_cost(windows):
        return sum(w["root_cost_usd"] or 0 for w in windows) + sum(root_cost(w["children"]) for w in windows)

    assert live == "closed"
    assert root_cost(finished) == 2.0


def test_telemetry_does_not_read_a_closure_as_a_resolution(world):
    from lib.telemetry import importer, phases

    store = FileStateStore(world)
    parent = _session("parent-1")
    parent.history = [{"event": "start", "ts": "2026-01-01T00:00:00+00:00"}]
    def history_of(sid, entries):
        state = _session(sid, parent="parent-1")
        state.history = [{"event": name, "ts": when, **fields} for name, when, fields in entries]
        store.save(state)
        return store.load(sid).history

    closed_history = history_of("child-a", [
        ("start", "2026-01-01T00:00:00+00:00", {}),
        ("close_child", "2026-01-01T00:30:00+00:00", {"node": CLOSED})])
    resolved_history = history_of("child-b", [
        ("start", "2026-01-01T00:00:00+00:00", {}),
        ("resolve", "2026-01-01T00:05:00+00:00", {"node": Node.RESOLVED.value})])
    sessions = {sid: importer._Session(sid, world / f"{sid}.json",
                                       importer._project_state(store.load(sid).to_dict()), False)
                for sid in ("child-a", "child-b")}

    epochs, facts = importer._assign_epochs(list(sessions.values()))

    assert facts[epochs["child-a"]]["ended_at"] is None
    assert facts[epochs["child-b"]]["ended_at"] == "2026-01-01T00:05:00.000+00:00"
    assert importer._is_resolved(closed_history[-1]) is False
    assert phases.history_points(closed_history)[-1][1] == CLOSED
    assert phases.phase_of_node(CLOSED) == "other"


def test_inline_size_calibrate_leaves_a_closed_child_out(world):
    calibrate = _hook("inline-size-calibrate")

    store = FileStateStore(world)
    child = _session("child-a", parent="parent-1", stages=[_stage()])
    write_closure(child, "sib-1")
    store.save(child)

    assert calibrate.session_landing(store.load("child-a").to_dict()) is None


def test_children_listing_names_a_closed_child(world):
    store = _refusal_world(world)
    child = store.load("child-a")
    write_closure(child, "sib-1")
    store.save(child)

    listing = _run(world, "children", session="parent-1")

    assert "children" in listing["data"], listing
    rows = {row["session"]: row for row in listing["data"]["children"]}
    assert (rows["child-a"]["node"], rows["child-a"]["closed"]) == (CLOSED, True)
    assert (rows["sib-1"]["resolved"], rows["sib-1"]["closed"]) == (True, False)
    assert "node=CLOSED depth=0 difficulty=none closed\n" in listing["detail"]


def test_cleaners_keep_a_closed_child_record_by_their_own_rules(world, monkeypatch):
    from reaper.builtin import agentctl_state, core_session_state as css
    from reaper.contract import REMOVE, ReapContext

    home, tmp = world.parents[1], world.parents[2]
    evidence = tmp / "evidence"
    (evidence / "child-a").mkdir(parents=True)
    (tmp / "xdg" / "agent-reviews").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("AGENTCTL_EVIDENCE_ROOT", str(evidence))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp / "xdg"))
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())
    store = FileStateStore(world)
    parent = _session("parent-1")
    parent.history = [{"event": "start", "ts": "2026-01-01T00:00:00+00:00"}]
    store.save(parent)
    child = _session("child-a", parent="parent-1", stages=[_stage()])
    write_closure(child, "sib-1")
    store.save(child)
    record = (world / "child-a.json").read_bytes()
    opt_in = home / "reaper" / "opt-in.toml"
    opt_in.parent.mkdir(parents=True)
    opt_in.write_text(f"{css.NAME} = true\n[params.{css.NAME}]\n{css.RETENTION_KEY} = 3\n")
    ctx = ReapContext(now=time.time() + 20 * 86400.0, dry_run=True,
                      project_dir=tmp / "project", deadletter_dir=tmp / "deadletter",
                      params={css.NAME: {css.RETENTION_KEY: 3}})

    def verdicts():
        return {Path(v.path).name: v for v in css.scan(ctx)}

    assert "node CLOSED" == agentctl_state.judge(world / "child-a.json", ctx).reason
    assert verdicts()["child-a"].action != REMOVE

    resolved = store.load("parent-1")
    resolved.node, resolved.resolution.passed = Node.RESOLVED.value, True
    store.save(resolved)
    aged = time.time() - 10 * 86400
    for name in ("parent-1.json", "child-a.json"):
        os.utime(world / name, (aged, aged))

    assert verdicts()["child-a"].action == REMOVE
    assert (world / "child-a.json").read_bytes() == record


def test_closed_child_production_edit_is_denied(world):
    gate = _hook("hook-state-gate")

    decision, reason = gate.gate_decision("SUBSTANTIVE", CLOSED)
    assert (decision, "plan-approval" in reason) == ("deny", False)
    assert "closed" in reason
    # A plan file is refused before the reason that sends a live child back through `replan`.
    plan_decision, plan_reason = gate.gate_decision("SUBSTANTIVE", CLOSED, is_plan=True)
    assert (plan_decision, plan_reason) == ("deny", reason)
    # The gate of a linked child names the closure alone: no verb moves a closed session.
    assert gate.linked_decision("SUBSTANTIVE", CLOSED) == (decision, reason)


def test_turn_end_hook_asks_nothing_of_a_closed_child(world):
    """A closed child whose stage record is settled is asked for no `verify-final`: the
    hook refuses that command at the node CLOSED. The live child shows the rule would
    otherwise ask."""
    hook = _hook("hook-turn-end-gate")

    def blockers(state):
        state.weight_class = WeightClass.SUBSTANTIVE.value
        ctx = hook.TurnContext(last_user_text="", invocations=frozenset(), transcript_path="",
                               session_key=state.session_id, agentctl_state=state)
        return hook.resolution_turn_blockers(ctx)

    closed = _closed_child(world, settled=True).load("child-a")
    assert blockers(closed) == []
    live = _session("child-live")
    live.stages = closed.stages
    assert "verify-final" in blockers(live)[0]


def test_a_closed_child_owns_no_plan(world, tmp_path):
    """The plan a closed child held is free: no live session owns it, so the edit gate
    does not deny a write to it in that child's name. A live child's plan is still owned."""
    gate = _hook("hook-state-gate")
    store = FileStateStore(world)
    closed = _session("child-a", parent="parent-1", stages=[_stage()])
    closed.plan_path = str(tmp_path / "plan-closed.toml")
    write_closure(closed, "sib-1")
    store.save(closed)
    live = _session("child-live", parent="parent-1")
    live.plan_path = str(tmp_path / "plan-live.toml")
    store.save(live)
    own_state = world / "parent-1.json"

    assert gate.foreign_plan_owner(closed.plan_path, own_state) is None
    assert gate.foreign_plan_owner(live.plan_path, own_state) is not None


def _recorded_child(world, sid: str, norm_digest: str):
    """A linked child `sid` recorded as the child last spawned for the parent's stage, with
    a transcript under the workdir's project directory: what a re-dispatch finds to resume."""
    spawner = _hook("spawn-specialist")
    store = FileStateStore(world)
    workdir = str(world.parent)
    child = _session(sid, parent="parent-1")
    child.parent_link["norm_digest"] = norm_digest
    store.save(child)
    norm_handoff.write_child_session(world, "parent-1", STAGE_INDEX, session=sid, workdir=workdir)
    projects = world.parents[1] / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    transcript = (spawner.projects_roots()[0] / spawner._project_dir_name(workdir)
                  / f"{sid}.jsonl")
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("{}", encoding="utf-8")
    return spawner, store, workdir


def test_spawner_resumes_the_live_child_and_never_the_resolved_one(world):
    """The reachability control of the closed-child test below: the resume decision is
    taken from the child's node."""
    digest = "d" * 64
    spawner, store, workdir = _recorded_child(world, "child-a", digest)
    decide = lambda: spawner.resumable_child_session(  # noqa: E731
        store, "parent-1", STAGE_INDEX, workdir, digest)

    assert decide()[0] == "child-a"

    resolved = store.load("child-a")
    resolved.node, resolved.resolution.passed = Node.RESOLVED.value, True
    store.save(resolved)

    assert decide() is None


def test_spawner_does_not_resume_a_closed_child(world):
    digest = "d" * 64
    spawner, store, workdir = _recorded_child(world, "child-a", digest)
    closed = store.load("child-a")
    write_closure(closed, "child-resolved")
    store.save(closed)

    assert spawner.resumable_child_session(store, "parent-1", STAGE_INDEX, workdir, digest) is None


def test_a_closed_child_adds_no_escalation_orphan(world, monkeypatch):
    """The parent's resolution is blocked by the escalations of its live children only."""
    from agentctl import gates

    parent = _session("parent-1", stages=[_stage()])
    live = _session("child-live", parent="parent-1")
    closed = _session("child-closed", parent="parent-1")
    write_closure(closed, "child-resolved")
    def escalations(stage, child, parent_state=None):
        return [{"child_session": child.session_id, "child_uid": "uid-1",
                 "declaration": {"reason": "the norm cannot be met"}}], ""

    monkeypatch.setattr(gates, "child_escalations", escalations)
    store = FileStateStore(world)
    store.save(parent)

    for child in (live, closed):
        store.save(child)
        orphans = gates.escalation_orphans(parent, [store.load(child.session_id)])
        assert [o["child_session"] for o in orphans] == ([] if child is closed else [child.session_id])


def _sub_plan_holder(sid: str, created_at: str, *, closed: bool) -> SessionState:
    """A child linked at the stage whose sub-plan record states its own id as the basis of its
    estimate, handed the stage at `created_at`."""
    child = _session(sid, parent="parent-1")
    child.parent_link["created_at"] = created_at
    sub_plan.store(child, sub_plan.SubPlanRecord.from_dict(
        {"stage": STAGE_INDEX, "estimate": {"minutes": 10, "usd": 1.0, "basis": sid}}))
    if closed:
        write_closure(child, "child-open")
    return child


def test_a_closed_child_gives_way_to_the_open_holder_of_a_sub_plan(world):
    store = FileStateStore(world)
    parent = _session("parent-1")
    store.save(_sub_plan_holder("child-closed", "2026-02-02", closed=True))

    assert sub_plan.read(parent, STAGE_INDEX, store).estimate.basis == "child-closed"
    before = _files(world)
    sub_plan.mirror_into_record(parent, STAGE_INDEX, store, minutes=20, usd=2.0, basis="grew",
                                who="agent", corrections=[])
    assert _files(world) == before, "a correction was written into a closed child"

    store.save(_sub_plan_holder("child-open", "2026-01-01", closed=False))
    assert sub_plan.read(parent, STAGE_INDEX, store).estimate.basis == "child-open"
    sub_plan.mirror_into_record(parent, STAGE_INDEX, store, minutes=20, usd=2.0, basis="grew",
                                who="agent", corrections=[])
    assert sub_plan.read(parent, STAGE_INDEX, store).estimate.basis == "grew"


@pytest.mark.parametrize("closed", [False, True])
def test_an_objection_of_a_closed_child_takes_no_decision(world, closed):
    store = FileStateStore(world)
    store.save(_session("parent-1"))
    child = _session("child-a", parent="parent-1")
    child.root_conditions = {"objections": [{"id": "child-a:1", "status": sub_plan.OBJECTION_OPEN}]}
    if closed:
        write_closure(child, "child-b")
    store.save(child)

    offered = [holder.session_id for _, holder in cli_condition._matches(
        store.load("parent-1"), store, "child-a:1")]

    assert offered == ([] if closed else ["child-a"])


def test_the_self_check_admits_the_closed_node():
    verify = _hook("verify-agentctl")

    nodes = {node.value for node in Node}
    assert verify.check_reachability(
        nodes, machine.TRANSITIONS, Node.CLASSIFIED.value, verify.SIDE_CHANNEL_REACHABLE) == []
    assert verify.check_dead_ends(nodes, machine.TRANSITIONS, verify.TERMINAL_NODES) == []


# --- the search and the manual ----------------------------------------------------------------


SEARCH_PATTERNS = (
    r"\bRESOLVED\b", "parent_link", r"\.node\b", "node ==", r"store\.load\(",
    "resolve_agentctl_state_file", "agentctl_state", "all_stages_passed", "_linked_children",
    "harness_index", "driven_sessions", "transcript_for_session", "FileStateStore",
)
SEARCH_SKIP_DIRS = ("tests", "__pycache__")
NAMED_READERS = (
    "scripts/reaper/liveness.py",
    "scripts/hook-engine-start.py",
    "scripts/plan_dashboard/model.py",
    "scripts/lib/telemetry/importer.py",
    "scripts/inline-size-calibrate.py",
    "scripts/agentctl/cli_control.py",
)

OWN_SESSION = "reads the node or parent link only of the session a command or hook was called for"
WORDS_ONLY = "the term names something other than a stored session's node"

#: path -> (kind: reader, cleaner or neither; why; the test that shows the reason, when one exists).
CLASSIFICATION = {
    # readers, changed by this stage or shown unchanged by a test
    "scripts/reaper/liveness.py": ("reader", "counts a session state as the holder of its roots while its node is neither RESOLVED nor CLOSED", "test_liveness_does_not_count_a_closed_child_as_a_holder"),
    "scripts/hook-engine-start.py": ("reader", "the start hook says from its node whether the session's task is closed or live", "test_engine_start_hook_says_the_closed_child_is_closed"),
    "scripts/lib/session_title.py": ("reader", "a closed child cannot supply a title for its driving pane", "test_closed_child_cannot_name_the_driving_pane"),
    "scripts/plan_dashboard/model.py": ("reader", "the dashboard reads a session's node for its liveness and for the end of its root usage", "test_dashboard_shows_a_closed_child_as_closed"),
    "scripts/lib/telemetry/importer.py": ("reader", "ends a task epoch only at a history entry that resolves the task; a closure entry is not one", "test_telemetry_does_not_read_a_closure_as_a_resolution"),
    "scripts/inline-size-calibrate.py": ("reader", "counts a session's landing only when its node is RESOLVED", "test_inline_size_calibrate_leaves_a_closed_child_out"),
    "scripts/agentctl/cli_control.py": ("reader", "children lists each linked child's node; drive, block and close read the named session's own node", "test_children_listing_names_a_closed_child"),
    "scripts/agentctl/cli_common.py": ("reader", "judge_on_parent follows a child's link to its parent and locks no parent that is closed", "test_an_act_of_a_child_of_a_closed_child_adds_no_file_beside_its_record"),
    "scripts/hook-state-gate.py": ("reader", "the edit gate denies a closed child with a reason that names the closure, and reports no closed child as the owner of a plan", "test_a_closed_child_owns_no_plan"),
    "scripts/hook-turn-end-gate.py": ("reader", "the turn-end hook asks for `verify-final` from a session whose stages are settled and whose resolution gate is open; a closed child is asked for nothing", "test_turn_end_hook_asks_nothing_of_a_closed_child"),
    "scripts/spawn-specialist.py": ("reader", "resumes the child last spawned for a stage while its node is neither RESOLVED nor CLOSED", "test_spawner_does_not_resume_a_closed_child"),
    # readers that need no change: how a closed child appears to each
    "scripts/agentctl/child_runs.py": ("reader", "finds a dispatch's linked children by their parent link alone, so a closed child stays a child run", None),
    "scripts/agentctl/store.py": ("reader", "lists a parent's children by their parent link alone, closed ones included, and reads the node of a record only to refuse the save of a closed one", "test_children_listing_names_a_closed_child"),
    "scripts/agentctl/sub_plan.py": ("reader","reads a stage's sub-plan record from the linked children, a closed child's only when no open one holds a record, and writes into none that is closed", "test_a_closed_child_gives_way_to_the_open_holder_of_a_sub_plan"),
    "scripts/agentctl/condition_sites.py": ("reader", "follows a session's link up to the level that set a binding condition and reads its decisions; it lists no children", None),
    "scripts/agentctl/cli_condition.py": ("reader", "decides an objection of a session linked below; a closed child's is not offered", "test_an_objection_of_a_closed_child_takes_no_decision"),
    "scripts/lib/agent_report/child_start.py": ("reader", "reports how each linked child started, by its parent link and history; a closed child did start and stays in the report", None),
    "scripts/agentctl/cli_dispatch.py": ("reader", "reads the spawned child's parent link to tell a child escalation from a root one", None),
    "scripts/agentctl/cli_final.py": ("reader", "resolve refuses a closed session before any resolution gate runs; its children listing reads escalations, not nodes", "test_resolve_does_not_run_for_a_closed_child"),
    "scripts/agentctl/gates.py": ("reader", "lists the un-adopted escalations of a parent's linked children, leaving out a closed child's", "test_a_closed_child_adds_no_escalation_orphan"),
    "scripts/hook-plan-delivery-gate.py": ("reader", "decides by a session's node only whether it is at PLAN_READY; a closed child is not", None),
    "scripts/lib/telemetry/phases.py": ("reader", "replays each history entry's node for a dwell report; a closed child dwells at CLOSED", "test_telemetry_does_not_read_a_closure_as_a_resolution"),
    "scripts/lib/telemetry/recorder.py": ("reader", "records the named session's node before and after a command; a closed child is recorded as CLOSED", None),
    "scripts/lib/time_profile.py": ("reader", "builds per-node dwell overlays through telemetry.phases", None),
    "scripts/lib/agent_report/host_comparison.py": ("reader", "leaves linked children out of the comparison by their parent link and counts a task resolved from its own history", None),
    "scripts/mandate_cycle/driver.py": ("reader", "reads a child's node and reports its contour incomplete until it is RESOLVED; a closed child stays incomplete", None),
    "scripts/opencode-e2e.py": ("reader", OWN_SESSION, None),
    "scripts/opencode_probe/child/c_c1.py": ("reader", "passes the probe's check only while the child's node is EXECUTING; a closed child does not pass", None),
    # cleaners
    "scripts/reaper/builtin/core_session_state.py": ("cleaner", "judges a state file's residue by the lineage root's node and never writes engine state", "test_cleaners_keep_a_closed_child_record_by_their_own_rules"),
    "scripts/reaper/builtin/agentctl_state.py": ("cleaner", "removes only a state file that stayed at CLASSIFIED; a closed one is kept", "test_cleaners_keep_a_closed_child_record_by_their_own_rules"),
    # neither
    "scripts/agentctl/cli_results.py": ("neither", OWN_SESSION),
    "scripts/agentctl/brief.py": (
        "neither", OWN_SESSION + "; the refusal it remembers goes to a record under `.last-refusal` "
        "in the state directory, and a closed child gets none", "test_a_refused_command_leaves_no_last_refusal_for_a_closed_child"),
    "scripts/agentctl/handoff.py": ("neither", OWN_SESSION),
    "scripts/agentctl/plan_edit.py": ("neither", OWN_SESSION),
    "scripts/agentctl/plan_preflight.py": ("neither", OWN_SESSION),
    "scripts/agentctl/pr_round.py": ("neither", OWN_SESSION),
    "scripts/agentctl/advisor.py": ("neither", WORDS_ONLY + ": a directive's node"),
    "scripts/agentctl/cli_questions.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_review.py": ("neither", OWN_SESSION),
    "scripts/bench-verify-final.py": ("neither", "a benchmark that loads one named session to time verify-final; reads no child"),
    "scripts/lib/telemetry/meter/activity.py": ("neither", WORDS_ONLY + ": a directive's node"),
    "scripts/agentctl/state.py": ("neither", "defines the node values and the session record; reads no session"),
    "scripts/agentctl-own.py": ("neither", "checks that the calling session carries a parent link; reads no node"),
    "scripts/lib/config_root.py": ("neither", "resolves where a state file lies; reads none"),
    "scripts/lib/engine_session_binding.py": ("neither", "binds a conversation to an engine session by a state file's existence and its parent link; reads no node"),
    "scripts/plan-review-topological.py": ("neither", "locates a reviewer's working directory from a transcript through transcript_for_session; reads no node and no state file"),
    "scripts/verify-agentctl.py": ("neither", "checks that every node is reached through the transition table or a named side channel and that a terminal node may end without an edge; reads no session of the store"),
    "scripts/agent_commit_trailer.py": ("neither", "reads a state file only for the task's tracker and plan keys"),
    "scripts/hook-escalation-diagnosis-gate.py": ("neither", "loads the session it was called for and reads only its difficulty declaration; never its node or parent link"),
    "scripts/session_scope/registry.py": ("neither", "names FileStateStore in its docstring; reads scope files and no engine state"),
    "scripts/agentctl/__init__.py": ("neither", WORDS_ONLY + ": a docstring that lists the store among the engine's layers"),
    "scripts/agentctl/enumerate_sidecar.py": ("neither", "names FileStateStore.save in its docstring; writes a sidecar, never a state"),
    "scripts/agentctl/cli.py": ("neither", "dispatches commands; the node names appear in its docstring"),
    "scripts/agentctl/cli_approval.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_difficulty.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_order.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_plan.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_replan.py": ("neither", OWN_SESSION),
    "scripts/agentctl/cli_session.py": ("neither", OWN_SESSION),
    "scripts/agentctl/code_effects.py": ("neither", WORDS_ONLY + ": a syntax-tree node"),
    "scripts/agentctl/delivery.py": ("neither", "reads and writes the delivery sidecar beside a state file, never the state"),
    "scripts/agentctl/grants.py": ("neither", WORDS_ONLY + ": the Node.js interpreter"),
    "scripts/agentctl/machine.py": ("neither", "defines the transition table between node names; reads no session"),
    "scripts/agentctl/mandate.py": ("neither", WORDS_ONLY + ": a mandate-cycle record field"),
    "scripts/agentctl/norm_handoff.py": ("neither", "builds the handoff record a child adopts and reads the child-session pointer; reads no stored node"),
    "scripts/agentctl/pane_title.py": ("neither", OWN_SESSION),
    "scripts/agentctl/plan.py": ("neither", WORDS_ONLY + ": a plan document's node"),
    "scripts/agentctl/plan_convert.py": ("neither", OWN_SESSION),
    "scripts/agentctl/plan_refs.py": ("neither", WORDS_ONLY + ": a plan document's node"),
    "scripts/agentctl/render.py": ("neither", WORDS_ONLY + ": a finding label and a marker text"),
    "scripts/agentctl/submission.py": ("neither", WORDS_ONLY + ": a plan document's node"),
    "scripts/agentctl/task_accumulator.py": ("neither", "keeps its own per-task records; the node names appear in docstrings"),
    "scripts/escape-hatch-report.py": ("neither", "reads delivery sidecars, never state files"),
    "scripts/gen_crutch_registry.py": ("neither", WORDS_ONLY + ": registry prose"),
    "scripts/hook-ask-answer-record.py": ("neither", "appends answer-ledger rows beside driven sessions' state files; reads no node", None),
    "scripts/hook-guard-permission-surface.py": ("neither", "reads a state file only for its permission requests"),
    "scripts/hook-prompt-reminders.py": ("neither", OWN_SESSION),
    "scripts/hook-resolution-reminder.py": ("neither", OWN_SESSION),
    "scripts/hook-resource-grant-check.py": ("neither", "judges tool calls against the handoff record in the environment; reads no state file"),
    "scripts/lib/agent_report/opencode_defects.py": ("neither", "reads state files only for their difficulty records and runtime host"),
    "scripts/lib/bash_write_targets.py": ("neither", WORDS_ONLY + ": resolving a copy destination"),
    "scripts/lib/hook_wiring.py": ("neither", WORDS_ONLY + ": a settings rule"),
    "scripts/lib/host_llm.py": ("neither", "reads a state file only for its runtime host"),
    "scripts/lib/host_stamp.py": ("neither", "reads a state file only for its task id"),
    "scripts/lib/scan_evidence.py": ("neither", "reads state files only for their history and concern ledger"),
    "scripts/lib/planner_plan_check.py": ("neither", WORDS_ONLY + ": a reply marker"),
    "scripts/lib/telemetry/profile_check.py": ("neither", "compares telemetry aggregates; reads no state file"),
    "scripts/lib/telemetry/report.py": ("neither", "reads state files only for the timings of recorded commands"),
    "scripts/lib/telemetry/snapshot.py": ("neither", "copies state files byte-wise into a snapshot"),
    "scripts/lib/telemetry/substrate.py": ("neither", "reads the status of a telemetry task row, not a stored session"),
    "scripts/lib/telemetry/sync.py": ("neither", "reads state files only for their host binds and plan fields"),
    "scripts/lib/time_profile_uncertainty.py": ("neither", "compares dwell overlays; reads no state file's node itself"),
    "scripts/lib/widening_targets.py": ("neither", "uses the state directory only as a path a grant may not cover"),
    "scripts/lib/writer_pass.py": ("neither", WORDS_ONLY + ": a docstring"),
    "scripts/opencode_probe/child/shared_c.py": ("neither", "points the probe at a state root; reads no node"),
    "scripts/plan-dashboard.py": ("neither", "prints what plan_dashboard.model already read"),
    "scripts/policy-scorecard.py": ("neither", "reads a state file only for its modification time"),
    "scripts/plan_dashboard/attention.py": ("neither", "reads transcripts; its state is the transcript's own"),
    "scripts/plan_dashboard/tui.py": ("neither", "renders rows plan_dashboard.model already read"),
    "scripts/self_diagnose_store.py": ("neither", "keeps its own findings store"),
    "scripts/spawn-cursor-escape.py": ("neither", WORDS_ONLY + ": a reply marker"),
}


def search(scripts: Path) -> "dict[str, list[str]]":
    """Terms found, per `.py` file under `scripts/` outside the skipped directories."""
    hits = {}
    for path in sorted(scripts.rglob("*.py")):
        if set(path.relative_to(scripts).parts) & set(SEARCH_SKIP_DIRS):
            continue
        text = path.read_text(encoding="utf-8")
        found = [pattern for pattern in SEARCH_PATTERNS if re.search(pattern, text)]
        if found:
            hits[path.relative_to(scripts.parent).as_posix()] = found
    return hits


def test_search_finds_named_readers():
    hits = search(SCRIPTS)
    missing = sorted(set(hits) ^ set(CLASSIFICATION))
    assert not missing, f"files reached by the search and classifications differ: {missing}"
    for path, entry in CLASSIFICATION.items():
        kind, _, test = (*entry, None)[:3]
        assert entry[0] in ("reader", "cleaner", "neither"), f"{path}: {entry}"
        if kind == "reader" and test is not None:
            assert test in globals(), f"{path}: no test {test}"
    assert all(CLASSIFICATION[path][0] == "reader" and CLASSIFICATION[path][2] for path in NAMED_READERS)


def test_manual_section_names_the_command_its_flags_and_every_refusal():
    text = README.read_text(encoding="utf-8")
    section = text.split(MANUAL_SECTION, 1)[1].split("\n### ", 1)[0]
    names = ("close-child", "--session", "--superseded-by", "CLOSED", "close_child", *REFUSALS)
    for name in names:
        assert section.count(name) >= 1, name
    assert "RESOLVED" in section and "kept" in section


def test_manual_command_table_has_a_row_for_close_child():
    """The table of commands names `close-child`, and every row names a command the
    engine registers: the table does not list every command, and it lists none that
    does not exist."""
    text = README.read_text(encoding="utf-8")
    table = text.split("| Command | Effect (transition) |", 1)[1].split("\n\n", 1)[0]
    rows = re.findall(r"^\| `([a-z-]+)` \|", table, flags=re.M)

    assert "close-child" in rows
    assert [name for name in rows if name not in cli.COMMANDS] == []


def test_a_grant_that_lets_a_spawned_child_run_close_child_is_refused():
    """A permission rule naming `close-child` is refused by the validator of granted
    rules: closing another session's record is the user's session's call alone."""
    from agentctl import grants

    with pytest.raises(grants.GrantValidationError, match="user-authority verb 'close-child'"):
        grants.validate_rule(f"Bash(python3 {SCRIPTS / 'agentctl-cli.py'} close-child:*)")


def test_start_hook_reads_no_closed_node_below_its_own_branch():
    """The start hook answers a `CLOSED` node in a branch of its own, before the list of
    the nodes that ask for a `reset`; the list names no node that never reaches it."""
    hook = _hook("hook-engine-start")

    assert "CLOSED" not in hook._CLOSED_NODES
