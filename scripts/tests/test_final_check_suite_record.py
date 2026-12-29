"""The `kind = "suite_record"` final check.

A final check that reads, from the engine's own records, the suite record of a
landing: the record the suite gate keeps for the commit the landing pushed, the
one it wrote when it ran the suite on that commit. The check admits the landing
solely by the gate's own rule (`lib.suite_gate.record_admits`) with the recorded
`landed_base` in the tip position, so a trunk that moved after the landing
changes nothing. It refuses — naming what is missing — when the stage holds no
recorded landing, when no suite record exists for the landing commit, and when
the gate's rule does not admit the record: one built for another commit or tip,
one whose status is FAIL, one that is UNAVAILABLE with no waiver, or a malformed
one. A stage the session does not hold and a record that cannot be read are
refused as well. A pass carries its verdict (the gate's admission summary) in the
event's `reason` field, and no entry lands in the check cache: the check reads
records, not a tree. Wherever the engine reads what a final check is about, it
reads this kind's stage as it reads a landed check's; and wherever it asks
whether a plan asserts its landing, this kind answers yes.

Hermetic: every repo is a real local `git init`/`clone` under tmp_path, every
suite record is written through `lib.landing_gate.write_record` into the repo's
own common directory — no network, no external service, no live session. The
loader tests build their plans through `parse_plan` on plain dicts, and one test
pins that plans of the kinds `shell` and `landed` keep loading and finally
verifying exactly as before this check existed.
"""
from __future__ import annotations

import os
import re
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, gates, submission
from agentctl.plan import (
    PlanError,
    _final_check_identity,
    final_check_digest,
    parse_plan,
)
from agentctl.store import FileStateStore
from agentctl.state import (
    Actor,
    CheckKind,
    Criterion,
    CriterionType,
    FinalCheck,
    GateRecord,
    LandedSpec,
    Means,
    Node,
    Outcome,
    Partition,
    Route,
    SessionState,
    Stage,
    StageStatus,
    Subject,
    WeightClass,
)
from lib import config_root, landing_gate, suite_gate

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}

TRAILER = "Task: t"

#: A landed provider whose delivery token is whatever the venue's file holds, so
#: a test can deliver twice.
TOKEN_PROVIDER = """\
from pathlib import Path


def freeze(venue):
    return (Path(venue) / "delivery-token").read_text(encoding="utf-8").strip()


def is_landed(token, target):
    return True
"""


def git(*args, cwd, check=True):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **GIT_ENV},
        check=check, capture_output=True, text=True,
    )


def rev_parse(cwd, ref="HEAD") -> str:
    return git("rev-parse", ref, cwd=cwd).stdout.strip()


def make_repo_with_remote(tmp_path: Path, name: str = "work") -> Path:
    origin = tmp_path / f"{name}-origin.git"
    git("init", "--quiet", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    work = tmp_path / name
    git("clone", "--quiet", str(origin), str(work), cwd=tmp_path)
    (work / "README.md").write_text("seed\n")
    git("add", "-A", cwd=work)
    git("commit", "--quiet", "-m", f"seed\n\n{TRAILER}", cwd=work)
    git("push", "--quiet", "-u", "origin", "main", cwd=work)
    return work


def commit(work: Path, msg: str) -> str:
    git("commit", "--quiet", "--allow-empty", "-m", f"{msg}\n\n{TRAILER}", cwd=work)
    return rev_parse(work)


def push_main(work: Path) -> None:
    git("push", "--quiet", "origin", "main", cwd=work)


def ns(**kw):
    return Namespace(**kw)


def _record_delivered(store, sid):
    return cli.cmd_record_result(
        ns(session=sid, status="passed", actual="delivered", control=None,
           observation="checked the target branch's head in the declared venue against the commit this stage delivered"),
        store=store, runner=None,
    )


def _shell_stage(index, *, verify_command=None, status=StageStatus.ACTIVE.value):
    return Stage(
        index=index, title=f"s{index}",
        subject=Subject(material="m", result="img"),
        means=Means(means="Edit", method="do"),
        actor=Actor(executor="in_thread"),
        criterion=Criterion(
            criterion_type=CriterionType.MEASURABLE.value, done_criterion="c",
            verify_command=verify_command,
        ),
        outcome=Outcome(status=status),
    )


def _executing(sid, stages, *, repo_root=None, final_check=None):
    s = SessionState(
        session_id=sid, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.EXECUTING.value,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=stages, repo_root=repo_root, final_check=final_check or [],
    )
    s.current_stage = stages[0].index
    return s


def _verifying(sid, stages, *, repo_root=None, final_check=None):
    return SessionState(
        session_id=sid, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.VERIFYING.value,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=stages, repo_root=repo_root, final_check=final_check or [],
    )


class _MemStore:
    def __init__(self, state):
        self._state = state

    def load(self, session_id):
        return self._state if self._state.session_id == session_id else None

    def save(self, state):
        self._state = state


# --- plan dicts -------------------------------------------------------------

def _minimal_stage(index=1, **overrides):
    stage = {
        "index": index, "title": "s", "executor": "in_thread",
        "expected_result_image": "img", "done_criterion": "c",
    }
    stage.update(overrides)
    return stage


def _plan_with_final_check(check):
    return {
        "meta": {"task_id": "t"},
        "stage": [_minimal_stage()],
        "final_check": [check],
    }


def _parsed_suite_record_check():
    """The typed final check of a one-check plan declaring the kind — the same
    object the engine's own loader produces for a real plan."""
    doc = parse_plan(_plan_with_final_check(
        {"kind": "suite_record", "suite_record": {"delivered_stage": 1}}))
    return doc.meta.final_check[0]


# --- landing and suite-record fixtures --------------------------------------

def _landed_repo(tmp_path):
    """work with two commits on main (seed + the landing), pushed: the landing
    stamped landed_head as the second and landed_base as the seed."""
    work = make_repo_with_remote(tmp_path)
    base = rev_parse(work)
    head = commit(work, "landing")
    push_main(work)
    return work, base, head


def _write_suite_record(work, head, base, **fields):
    record = {
        "schema": suite_gate.SCHEMA,
        "candidate_sha": head,
        "base_sha": base,
        "sandbox_core_sha": head,
        "status": suite_gate.PASS,
        "pytest_exit": 0,  # the gate writes the test command's exit into every record it stores
        "new_failures": [],
        "unavailable_reason": "",
        "waiver": None,
    }
    record.update(fields)
    landing_gate.write_record(
        landing_gate.git_common_dir(work), suite_gate.RECORD_DIR, head, record)
    return record


def _landed_shell_stage(head, base):
    stage = _shell_stage(1, status=StageStatus.PASSED.value)
    stage.outcome.landed_head = head
    stage.outcome.landed_base = base
    return stage


def _final_check_reason(state, check_id="final_check:1"):
    events = [h for h in state.history
              if h.get("event") == "verify_final_check" and h.get("check") == check_id]
    assert events, f"no verify_final_check event for {check_id}"
    return events[-1].get("reason")


# --- refusals: the engine cannot evaluate, never a stage failure — routed
# into DIAGNOSING like every venue refusal -----------------------------------

def test_refuses_with_no_recorded_landing_on_the_stage(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)  # a record exists, but no landing stamped
    stage = _shell_stage(1, status=StageStatus.PASSED.value)
    state = _verifying("sr1", [stage], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr1"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "no recorded landing" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_with_no_suite_record_for_the_landing_commit(tmp_path):
    work, base, head = _landed_repo(tmp_path)  # landing stamped, no record written
    state = _verifying("sr2", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr2"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "no suite record for the landing commit" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_a_record_built_for_another_commit_than_the_landing(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    other = commit(work, "unrelated work")
    _write_suite_record(work, head, base, candidate_sha=other)
    state = _verifying("sr3", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr3"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "does not admit the landing" in d.detail
    assert "record is for" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_a_record_built_on_another_tip_than_the_landing_record_names(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    other = commit(work, "work between the tip and the landing")
    # The record names the commit after the landing as the tip the suite ran on.
    _write_suite_record(work, head, other, sandbox_core_sha=head)
    state = _verifying("sr3b", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr3b"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "does not admit the landing" in d.detail
    assert "record was built on" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_the_status_fail(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base, status=suite_gate.FAIL,
                        new_failures=["scripts/tests/test_x.py::test_a"])
    state = _verifying("sr4", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr4"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "the candidate adds" in d.detail
    assert "scripts/tests/test_x.py::test_a" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_unavailable_with_no_waiver(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base, status=suite_gate.UNAVAILABLE,
                        unavailable_reason="the suite gate could not run in the sandbox")
    state = _verifying("sr5", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr5"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "carries no waiver" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_a_malformed_record(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base, status="WEIRD")
    state = _verifying("sr6", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr6"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "record is malformed" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_a_record_that_cannot_be_read(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    path = Path(landing_gate.record_path(
        landing_gate.git_common_dir(work), suite_gate.RECORD_DIR, head))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    state = _verifying("sr6b", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    d = cli.cmd_verify_final(ns(session="sr6b"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "unreadable" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


def test_refuses_a_stage_the_session_does_not_hold(tmp_path):
    """A loaded plan cannot reach this refusal, since the loader refuses a check
    whose stage the plan does not hold; but the state of a session is read from
    its file, and there a refusal that names the stage is plainer than a
    traceback. This test is the only way to reach the refusal."""
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    # The check names a second stage; the session's records hold only the first.
    state = _verifying("sr6c", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[parse_plan(_plan_on(2)).meta.final_check[0]])
    d = cli.cmd_verify_final(ns(session="sr6c"), store=_MemStore(state), runner=None)
    assert d.ok is False
    assert d.action == "declare"
    assert "stage 2 does not exist" in d.detail
    assert state.stage(1).outcome.status != StageStatus.FAILED.value


# --- passes: the verdict names the status the record carries ----------------

def test_passes_on_a_pass_record_naming_the_status(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    state = _verifying("sr7", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    d = cli.cmd_verify_final(ns(session="sr7"), store=store, runner=None)
    assert d.ok is True
    assert store.load("sr7").node == Node.RESOLUTION.value
    assert _final_check_reason(store.load("sr7")) == "PASS"


def test_passes_on_unavailable_with_a_waiver_naming_the_status(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(
        work, head, base, status=suite_gate.UNAVAILABLE,
        unavailable_reason="the suite gate could not run in the sandbox",
        waiver={"reason": "waived by the coordinator: the sandbox could not start",
                "at": "2020-01-01T00:00:00Z"})
    state = _verifying("sr8", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    d = cli.cmd_verify_final(ns(session="sr8"), store=store, runner=None)
    assert d.ok is True
    verdict = _final_check_reason(store.load("sr8"))
    assert verdict.startswith("UNAVAILABLE, waived:")
    assert "waived by the coordinator" in verdict


def test_passes_while_the_trunk_stands_at_another_commit(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    commit(work, "trunk moves on after the landing")
    push_main(work)  # origin/main now stands past the landing commit
    state = _verifying("sr9", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    d = cli.cmd_verify_final(ns(session="sr9"), store=store, runner=None)
    assert d.ok is True
    assert store.load("sr9").node == Node.RESOLUTION.value


def test_event_of_a_passed_check_carries_its_verdict(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    state = _verifying("sr10", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    d = cli.cmd_verify_final(ns(session="sr10"), store=store, runner=None)
    assert d.ok is True
    events = [h for h in store.load("sr10").history
              if h.get("event") == "verify_final_check"]
    assert events
    assert events[-1].get("check") == "final_check:1"
    assert events[-1].get("reason") == "PASS"


def test_leaves_no_entry_in_the_check_cache(tmp_path):
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    state = _verifying("sr11", [_landed_shell_stage(head, base)], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    d = cli.cmd_verify_final(ns(session="sr11"), store=store, runner=None)
    assert d.ok is True
    assert store.load("sr11").check_cache == {}


# --- the producer of the record the check reads --------------------------------

def test_record_landing_records_the_landing_a_plan_of_the_kind_alone_reads(tmp_path):
    """A plan that declares only a check of this kind has no landed check to open
    `record-landing` for its stage, and no other command writes the landing the
    check reads. The command as the landing tool runs it must then record the
    landing, and that landing carries the check through the final verification."""
    work = make_repo_with_remote(tmp_path)
    base = rev_parse(work)
    git("checkout", "--quiet", "-b", "feature", cwd=work)
    commit(work, "feature work")
    git("checkout", "--quiet", "main", cwd=work)
    git("merge", "--quiet", "--no-ff", "feature", cwd=work)
    push_main(work)
    head = rev_parse(work)
    _write_suite_record(work, head, base)
    state = _verifying("sr12", [_shell_stage(1, status=StageStatus.PASSED.value)],
                       repo_root=str(work), final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)

    d = cli.cmd_record_landing(
        ns(session="sr12", stage=1, head=head, base=base, accept_content_loss=None),
        store=store, runner=None)
    assert d.ok is True, d.detail
    outcome = store.load("sr12").stage(1).outcome
    assert (outcome.landed_head, outcome.landed_base) == (head, base)
    [event] = [h for h in store.load("sr12").history if h.get("event") == "record_landing"]

    d_final = cli.cmd_verify_final(ns(session="sr12"), store=store, runner=None)
    assert d_final.ok is True, d_final.detail
    assert _final_check_reason(store.load("sr12")) == "PASS"


# --- the recorded landing of a stage that is armed again ------------------------

def test_a_new_head_of_a_re_recorded_stage_clears_the_landing_a_plan_of_the_kind_alone_reads(tmp_path):
    """A stage that passed, with its landing recorded, can be armed again — by
    a replan that reopens it and a `next-stage` after, for one — and deliver a new
    head. The final verification must then pass on the suite record of the landing
    the stage delivers now, never on the one it delivered before: a record-result on
    a new head clears the recorded landing, as it does for a landed check, and one on
    the same head keeps it."""
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    stage = _shell_stage(1, verify_command="true")
    state = _executing("sr13", [stage], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    assert _record_delivered(store, "sr13").ok is True
    assert cli.cmd_record_landing(
        ns(session="sr13", stage=1, head=head, base=base, accept_content_loss=None),
        store=store, runner=None).ok is True

    def armed_again() -> None:
        """What record-result requires of a stage armed again: the session
        executing, the stage active and current."""
        state.node = Node.EXECUTING.value
        state.current_stage = stage.index
        stage.outcome.status = StageStatus.ACTIVE.value

    armed_again()
    assert _record_delivered(store, "sr13").ok is True
    assert (stage.outcome.landed_head, stage.outcome.landed_base) == (head, base)

    commit(work, "rework")
    armed_again()
    assert _record_delivered(store, "sr13").ok is True
    assert (stage.outcome.landed_head, stage.outcome.landed_base) == (None, None)

    state.node = Node.VERIFYING.value
    d = cli.cmd_verify_final(ns(session="sr13"), store=store, runner=None)
    assert d.ok is False
    assert "no recorded landing" in d.detail


# --- the recorded landing of a stage a provider other than git lands ----------

def test_a_new_delivery_token_clears_the_landing_a_provider_check_shares_with_the_kind(tmp_path, monkeypatch):
    """A stage can be named by a landed check of a provider other than git and by
    a final check of kind suite_record. The delivered head is then the provider's
    token, which the landed check keeps on reading. A new token is a new delivery:
    the landing recorded before goes, and the token stays."""
    providers = tmp_path / "plugins" / "providers"
    providers.mkdir(parents=True)
    providers.joinpath("delivery.py").write_text(TOKEN_PROVIDER, encoding="utf-8")
    monkeypatch.setenv("CLAUDE_LANDED_CHECK_PLUGIN_DIR", str(tmp_path / "plugins"))
    work, base, head = _landed_repo(tmp_path)
    token = work / "delivery-token"
    token.write_text("first\n", encoding="utf-8")
    stage = _shell_stage(1, verify_command="true")
    stage.criterion.verify_kind = CheckKind.LANDED.value
    stage.criterion.landed = LandedSpec(target="main", delivered_stage=1, provider="delivery")
    state = _executing("sr14", [stage], repo_root=str(work),
                       final_check=[_parsed_suite_record_check()])
    store = _MemStore(state)
    landing = ns(session="sr14", stage=1, head=head, base=base, accept_content_loss=None)

    cli._freeze_delivered_head(state, stage, None)
    assert stage.outcome.delivered_head == "first"
    assert cli.cmd_record_landing(landing, store=store, runner=None).ok is True

    cli._freeze_delivered_head(state, stage, None)
    assert (stage.outcome.landed_head, stage.outcome.landed_base) == (head, base)

    token.write_text("second\n", encoding="utf-8")
    cli._freeze_delivered_head(state, stage, None)
    assert stage.outcome.delivered_head == "second"
    assert (stage.outcome.landed_head, stage.outcome.landed_base) == (None, None)


# --- the loader's four refusals ----------------------------------------------

def test_loader_refuses_the_kind_as_a_stage_verify_kind():
    plan = {
        "meta": {"task_id": "t"},
        "stage": [_minimal_stage(verify_kind="suite_record")],
        "final_check": [{"kind": "shell", "command": "true"}],
    }
    with pytest.raises(PlanError, match="not a verify kind"):
        parse_plan(plan)


def test_loader_refuses_a_check_that_names_no_stage():
    plan = _plan_with_final_check({"kind": "suite_record"})
    with pytest.raises(PlanError, match="names no stage"):
        parse_plan(plan)


def test_loader_refuses_a_check_that_names_a_stage_the_plan_does_not_hold():
    plan = _plan_with_final_check(
        {"kind": "suite_record", "suite_record": {"delivered_stage": 99}})
    with pytest.raises(PlanError, match="does not name an existing stage"):
        parse_plan(plan)


def test_loader_refuses_a_check_that_carries_a_command_or_an_expected_exit():
    with_command = _plan_with_final_check(
        {"kind": "suite_record", "suite_record": {"delivered_stage": 1},
         "command": "true"})
    with pytest.raises(PlanError, match="must not carry 'command'"):
        parse_plan(with_command)
    with_exit = _plan_with_final_check(
        {"kind": "suite_record", "suite_record": {"delivered_stage": 1},
         "expected_exit": 1})
    with pytest.raises(PlanError, match="must not carry 'expected_exit'"):
        parse_plan(with_exit)


# --- where the engine reads what a final check is about ------------------------

def _check_on(delivered_stage):
    return {"kind": "suite_record", "label": "the suite gate vouched for the landing",
            "suite_record": {"delivered_stage": delivered_stage}}


def _plan_on(delivered_stage):
    return {
        "meta": {"task_id": "t"},
        "stage": [_minimal_stage(1), _minimal_stage(2)],
        "final_check": [_check_on(delivered_stage)],
    }


#: Each place where the engine reads what a final check is about, by name.
READERS = (
    ("final_check_digest", final_check_digest),
    ("identity", lambda doc: _final_check_identity(doc.meta.final_check[0])),
    ("operative_surface", gates._operative_surface),
    ("final_check_surface", lambda doc: gates._final_check_surface(doc.meta)),
)


@pytest.mark.parametrize("reader", [name for name, _ in READERS])
def test_a_change_of_the_delivered_stage_moves_the_check_in_every_reader(reader):
    """The stage a check reads is part of what the check is: a plan version that
    changes it is a changed check in each place that compares plan versions."""
    read = dict(READERS)[reader]
    assert read(parse_plan(_plan_on(1))) != read(parse_plan(_plan_on(2)))


def test_the_loader_refuses_a_check_that_rests_on_an_optional_stage():
    """The stage a check reads is the stage it rests on: one the plan may decline
    would leave the check unsatisfiable, so the loader refuses the plan."""

    def plan_on(delivered_stage):
        return {
            "meta": {"task_id": "t"},
            "stage": [
                _minimal_stage(1),
                _minimal_stage(2, depends_on=[1], optional=True, backlog_issue="owner/repo#12"),
            ],
            "final_check": [_check_on(delivered_stage)],
        }

    with pytest.raises(PlanError, match=r"final_check 1 \(R8/O5\): rests only on optional stage 2"):
        parse_plan(plan_on(2))
    assert parse_plan(plan_on(1)).meta.final_check[0].suite_record.delivered_stage == 1


def test_a_check_of_the_kind_asserts_the_landing_of_a_delivery_worktree_plan():
    def plan(meta):
        return {
            "meta": {"task_id": "t", "delivery_worktree": "/tmp/worktree", **meta},
            "stage": [_minimal_stage()],
            "final_check": [_check_on(1)],
        }

    assert submission._landing_declaration_violations(parse_plan(plan({}))) == []
    [violation] = submission._landing_declaration_violations(
        parse_plan(plan({"landing_waiver": "this change lands nothing"})))
    assert "landing_waiver" in violation


# --- the manual holds the section --------------------------------------------

SCRIPTS = Path(__file__).resolve().parent.parent

PLAN_OF_THE_KIND = """[meta]
task_id = "t"

[[stage]]
index = 1
title = "s"
executor = "in_thread"
expected_result_image = "img"
done_criterion = "c"

[[final_check]]
kind = "suite_record"

[final_check.suite_record]
delivered_stage = 1
"""


def _manual_section() -> str:
    readme = (SCRIPTS / "agentctl" / "README.md").read_text(encoding="utf-8")
    assert "### Suite-record checks" in readme
    return (readme.split("### Suite-record checks", 1)[1]
            .split("\n### ", 1)[0].split("\n## ", 1)[0])


#: Each refusal of the check and of the loader by a string its own message
#: holds, and the rule for the author by the two facts that make it one. The
#: mutants of the manual remove each one from the section in turn.
MANUAL_REFUSALS_AND_RULE = (
    "no recorded landing", "no suite record", "record is for", "record was built on",
    "the candidate adds", "carries no waiver", "is not a verify kind", "names no stage",
    "does not name an existing stage", "rests only on optional stage",
    "unsupported record schema", "record's sandbox was built from",
    "contradicts its own failure lists", "only after a replan",
    "_suite_record_check_result",
)
#: What the section names of the check itself and of its author keys.
MANUAL_WORDS_OF_THE_KIND = (
    "suite_record", "delivered_stage", "verify_final_check", "reason",
    "pre-approval run", "rule for the author", "no gate", "expected_exit",
)


def test_manual_holds_the_section():
    section = _manual_section()
    # A section that stops naming one of these must turn this red.
    for phrase in MANUAL_REFUSALS_AND_RULE + MANUAL_WORDS_OF_THE_KIND:
        assert phrase in section, f"the section does not name {phrase!r}"
    assert "carries its verdict" in (SCRIPTS / "agentctl" / "README.md").read_text(encoding="utf-8")


def test_the_recipe_of_the_manual_for_the_pre_approval_run_runs_as_printed(tmp_path, monkeypatch):
    """The manual gives the author of a plan a recipe and the engine no gate, so
    nothing but this test keeps the recipe true to the code. It runs the recipe as
    the manual prints it, with its directory and its two placeholders filled: on
    a session whose stage holds a recorded landing and a suite record it prints
    the verdict, on one that holds no landing it prints the refusal."""
    [recipe] = re.findall(r"```bash\n(.*?)\n```", _manual_section(), flags=re.S)
    plan = tmp_path / "plan.toml"
    plan.write_text(PLAN_OF_THE_KIND, encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    work, base, head = _landed_repo(tmp_path)
    _write_suite_record(work, head, base)
    store = FileStateStore(config_root.agentctl_state_dir())
    store.save(_verifying("recipe-landed", [_landed_shell_stage(head, base)], repo_root=str(work),
                          final_check=[_parsed_suite_record_check()]))
    store.save(_verifying("recipe-unlanded", [_shell_stage(1, status=StageStatus.PASSED.value)],
                          repo_root=str(work), final_check=[_parsed_suite_record_check()]))

    def printed(session_id: str) -> str:
        filled = (recipe.replace("~/claude-agent-instructions/scripts", str(SCRIPTS))
                  .replace("<plan.toml>", str(plan)).replace("<session id>", session_id))
        done = subprocess.run(["bash", "-c", filled], capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        assert done.returncode == 0, done.stderr[-800:]
        return done.stdout.strip()

    assert printed("recipe-landed") == "('PASS', None)"
    refusal = printed("recipe-unlanded")
    assert refusal.startswith("(None,") and "no recorded landing" in refusal


# --- a plan of the kinds shell and landed verifies as before ------------------

def _plan_of_shell_and_landed_kinds():
    return {
        "meta": {"task_id": "t"},
        "stage": [_minimal_stage(verify_command="true")],
        "final_check": [
            {"kind": "shell", "command": "true", "label": "shell-check",
             "venue": "repo_root"},
            {"kind": "landed", "venue": "repo_root",
             "landed": {"target": "main", "remote": "origin", "delivered_stage": 1}},
        ],
    }


def test_a_plan_without_the_kind_keeps_the_digest_of_its_final_checks():
    """A session holds its plan under the digest of its final checks, so a plan
    that declares no check of the new kind must read as it did before the kind
    existed. The literals are the readings of the code of the commit before the
    kind was added."""
    doc = parse_plan(_plan_of_shell_and_landed_kinds())
    assert final_check_digest(doc) == "94aa4d6c6c7a322cbe7a6ff116f3efd903a2b9c3ca6a5affed3c4dfdf9bb754d"
    assert _final_check_identity(doc.meta.final_check[1]) == (
        "", "landed", "repo_root", 0, LandedSpec(target="main", delivered_stage=1, remote="origin"))


def test_plan_of_shell_and_landed_kinds_loads_and_finally_verifies_as_before(tmp_path):
    doc = parse_plan(_plan_of_shell_and_landed_kinds())
    assert [fc.kind for fc in doc.meta.final_check] == ["shell", "landed"]

    work = make_repo_with_remote(tmp_path)
    git("checkout", "--quiet", "-b", "feature", cwd=work)
    delivered_sha = commit(work, "feature work")

    stage = _shell_stage(1, verify_command="true", status=StageStatus.ACTIVE.value)
    state = _executing("t10", [stage], repo_root=str(work),
                       final_check=doc.meta.final_check)
    store = _MemStore(state)
    d = _record_delivered(store, "t10")
    assert d.ok is True
    assert stage.outcome.delivered_head == delivered_sha

    # Not yet merged: the landed final_check fails (genuine red).
    d_fail = cli.cmd_verify_final(ns(session="t10"), store=store, runner=None)
    assert d_fail.ok is False

    # Land it: merge feature into main, push.
    git("checkout", "--quiet", "main", cwd=work)
    git("merge", "--quiet", "--ff-only", "feature", cwd=work)
    push_main(work)
    state.node = Node.VERIFYING.value
    d_pass = cli.cmd_verify_final(ns(session="t10"), store=store, runner=None)
    assert d_pass.ok is True
    assert store.load("t10").node == Node.RESOLUTION.value
    assert _final_check_reason(store.load("t10"), "final_check:2") == "landed"
