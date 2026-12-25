"""The `kind = "landing_record"` final check and `--landing-record` of `record-landing`.

A final check that reads the landing record of a stage's recorded landing: the file
the landing tool wrote while it landed the branch, which `record-landing` took with
`--landing-record` and stored — beside the landing — as a path and a digest on the
stage. The engine reads the path and the digest from its own record of the stage and
from nowhere else. The check passes when the file still gives the stored digest, is
complete, names an attempt and the commit recorded as landed, and no attempt started
with less free space than the check names. It refuses when the stage holds no recorded
landing, no record with the landing, or a file that cannot be read; it fails on every
other divergence, each with its own reason.

The tests start the real tool, which lands a branch of a temporary repository for a
session of the real engine and writes its record; they run the engine's real command
that records the landing as a process, and its real loader of plans and evaluator of
final checks in this process. No test reaches a listener, a model or an external
service: the fixture `no_network` refuses every connection the tests make, and every
process of the engine starts through the helper that isolates it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import socket
import subprocess
import sys
from argparse import Namespace
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_process  # noqa: E402
from agentctl import cli, gates, submission  # noqa: E402
from agentctl.plan import (  # noqa: E402
    PlanError,
    _final_check_identity,
    final_check_digest,
    parse_plan,
)
from agentctl.render import render_final_checks_md  # noqa: E402
from agentctl.store import FileStateStore  # noqa: E402
from agentctl.state import (  # noqa: E402
    Actor,
    CheckKind,
    Criterion,
    CriterionType,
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
from test_land_branch_landing_record import (  # noqa: E402
    _git,
    _of_kind,
    _record_of,
    start,
    world,
)

SCRIPTS = Path(__file__).resolve().parent.parent
ENGINE = SCRIPTS / "agentctl-cli.py"
SID = "landing-record"
RUN_TIMEOUT_S = 180
TOKEN_PROVIDER = """\
from pathlib import Path


def freeze(venue):
    return (Path(venue) / "delivery-token").read_text(encoding="utf-8").strip()


def is_landed(token, target):
    return True
"""


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Refuse every connection a test of the check makes: the check reads a file and
    the engine's own records, so nothing in these tests has a reason to connect."""

    def refused(*arguments, **options):
        raise AssertionError(f"a test of the landing record check connected: {arguments!r}")

    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket.socket, "connect_ex", refused)


def test_a_connection_made_in_the_test_process_is_refused(no_network):
    """The fixture keeps its promise: the socket calls a listener would need raise."""
    with pytest.raises(AssertionError, match="connected"):
        socket.socket().connect_ex(("127.0.0.1", 9))


# --- plans and sessions ------------------------------------------------------


def _minimal_stage(index=1, **overrides):
    stage = {
        "index": index, "title": "s", "executor": "in_thread",
        "expected_result_image": "img", "done_criterion": "c",
    }
    stage.update(overrides)
    return stage


def _plan(check, stages=1):
    return {
        "meta": {"task_id": "t"},
        "stage": [_minimal_stage(index) for index in range(1, stages + 1)],
        "final_check": [check],
    }


def _check(delivered_stage=1, least_free_bytes=1, stages=1):
    """The check of the new kind as the engine's own loader makes it for a plan."""
    doc = parse_plan(_plan({"kind": "landing_record", "landing_record": {
        "delivered_stage": delivered_stage, "least_free_bytes": least_free_bytes}}, stages))
    return doc.meta.final_check[0]


def _stage(index):
    return Stage(
        index=index, title=f"s{index}",
        subject=Subject(material="m", result="img"),
        means=Means(means="Edit", method="do"),
        actor=Actor(executor="in_thread"),
        criterion=Criterion(
            criterion_type=CriterionType.MEASURABLE.value, done_criterion="c",
            verify_command="true", verify_venue="delivery",
        ),
        outcome=Outcome(status=StageStatus.PASSED.value),
    )


def _session(world, checks, stages=1):
    """A session standing at the node of the final verification, its stages passed."""
    return SessionState(
        session_id=SID, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.VERIFYING.value,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=[_stage(index) for index in range(1, stages + 1)],
        repo_root=str(world.clone), delivery_worktree=str(world.clone),
        final_check=checks,
    )


def _engine_home(tmp_path) -> Path:
    """The home of the engine for one test's repository: a directory of its own, so that
    no test reads or writes the state of a session of the user."""
    return tmp_path / "engine-home"


def _store(tmp_path) -> FileStateStore:
    """Where the engine keeps the sessions started with the home of this test: the
    store a test reads the engine's record of a stage from."""
    return FileStateStore(_engine_home(tmp_path) / "agentctl" / "state")


def _engine_env(tmp_path):
    home = _engine_home(tmp_path)
    home.mkdir(exist_ok=True)
    return {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home), "CLAUDE_AGENT_HOME": str(home)}


# --- one landing of the tool --------------------------------------------------


def _landed(world, tmp_path, checks, least_free_bytes=None, free_space=None, stages=1,
            tool_stages=(1,)):
    """A landing the real tool made for a session of the engine built by `_session`
    with `checks`. The tool hands its record to the engine's real command. `pushed`
    is what the record says the tool pushed, and onto which tip of the trunk."""
    store = _store(tmp_path)
    store.save(_session(world, checks, stages))
    env = _engine_env(tmp_path)
    if free_space is not None:
        (tmp_path / "free-bytes").write_text(str(free_space), encoding="utf-8")
        env["LAND_BRANCH_FREE_SPACE_FILE"] = str(tmp_path / "free-bytes")
    result = start(world, "--branch", "feature", "--session", SID,
                   *(part for stage in tool_stages for part in ("--stage", str(stage))),
                   env=env)
    assert result.returncode == 0, result.stderr
    record, lines = _record_of(result)
    return SimpleNamespace(world=world, store=store, record=record, lines=lines, result=result,
                           pushed=_of_kind(lines, "pushed")[0])


@pytest.fixture
def landing(world, tmp_path):
    """One landing for a session whose only final check is of the new kind on its stage."""
    return _landed(world, tmp_path, [_check()])


def _outcome(landing, index=0):
    return landing.store.load(SID).stages[index].outcome


def _state(landing):
    return landing.store.load(SID)


def _engine(tmp_path, *arguments):
    """A command of the real engine, started as the tool starts it: as its own
    process, through the helper that isolates it. Returns the directive it printed,
    or what it said when it printed none."""
    result = netns_process.run(
        [sys.executable, str(ENGINE), *arguments],
        env={**os.environ, **_engine_env(tmp_path)}, capture_output=True,
        text=True, timeout=RUN_TIMEOUT_S,
    )
    try:
        return json.loads(result.stdout)
    except ValueError:
        return {"ok": False, "detail": f"exit {result.returncode}: {result.stderr.strip()}"}


def record_landing(landing, *arguments, stage=1, head=None):
    """The engine's real command that records a landing of the stage: the commit the
    tool pushed onto the tip it pushed it onto, unless `head` names another commit."""
    return _engine(
        landing.world.root, "record-landing", "--session", SID, "--stage", str(stage),
        "--head", head or landing.pushed["commit"], "--base", landing.pushed["trunk_tip"],
        *arguments)


def verify(landing):
    """The engine's real evaluation of the final checks on the session as the engine holds it."""
    return cli.cmd_verify_final(Namespace(session=SID), store=landing.store, runner=None)


def _write_record(landing, path, lines):
    """A record of one's own, made of the lines given."""
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _fails(landing, reason):
    directive = verify(landing)
    assert directive.ok is False and directive.action == "declare", directive.detail
    assert directive.data.get("failures") == [reason], directive.detail


def _refuses(landing, message):
    directive = verify(landing)
    assert directive.ok is False and directive.action == "declare", directive.detail
    assert message in directive.detail, directive.detail
    assert "failures" not in (directive.data or {})


# --- the argument of the command ----------------------------------------------


def test_the_command_stores_the_path_and_the_digest_of_the_record_beside_the_landing(landing):
    outcome = _outcome(landing)

    assert outcome.landed_head == landing.pushed["commit"]
    assert outcome.landing_record_path == str(landing.record)
    assert outcome.landing_record_digest == _digest(landing.record)


def test_the_command_refuses_a_path_that_names_no_file_and_stores_nothing(landing, tmp_path):
    before = asdict(_outcome(landing))
    missing = tmp_path / "no-such-record.jsonl"

    directive = record_landing(landing, "--landing-record", str(missing))

    assert directive["ok"] is False, directive
    assert str(missing) in directive["detail"]
    assert asdict(_outcome(landing)) == before


def test_the_command_refuses_a_file_it_cannot_read_and_stores_nothing(landing, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("the superuser reads a file whatever its permissions")
    before = asdict(_outcome(landing))
    closed = _write_record(landing, tmp_path / "closed.jsonl", landing.lines)
    closed.chmod(0o000)

    directive = record_landing(landing, "--landing-record", str(closed))

    assert directive["ok"] is False, directive
    assert str(closed) in directive["detail"]
    assert asdict(_outcome(landing)) == before


def test_a_recording_without_the_path_stores_no_record(landing):
    assert record_landing(landing, "--landing-record", str(landing.record))["ok"] is True

    assert record_landing(landing)["ok"] is True

    outcome = _outcome(landing)
    assert outcome.landed_head == landing.pushed["commit"]
    assert (outcome.landing_record_path, outcome.landing_record_digest) == (None, None)


def test_each_recording_replaces_the_record_recorded_before(landing, tmp_path):
    first = _write_record(landing, tmp_path / "first.jsonl", landing.lines)
    other = _write_record(landing, tmp_path / "other.jsonl", landing.lines)

    assert record_landing(landing, "--landing-record", str(first))["ok"] is True
    assert record_landing(landing, "--landing-record", str(other))["ok"] is True

    outcome = _outcome(landing)
    assert (outcome.landing_record_path, outcome.landing_record_digest) == (
        str(other), _digest(other))


def test_a_landing_recorded_later_whose_record_the_engine_refused_passes_on_the_record_before(landing, tmp_path):
    """A landing recorded again with a record the engine refuses must not make the check
    pass on that record: the refused record leaves the landing and its record as they
    were, so the check reads the record recorded before."""
    refused = record_landing(landing, "--landing-record", str(tmp_path / "no-record.jsonl"))
    assert refused["ok"] is False, refused

    directive = verify(landing)

    assert directive.ok is True, directive.detail


def test_the_command_is_open_to_a_stage_the_new_kind_names_and_to_no_other(world, tmp_path):
    store = _store(tmp_path)
    store.save(_session(world, []))
    seed = _git("rev-parse", "main", cwd=world.clone).stdout.strip()
    landing = SimpleNamespace(world=world, store=store, pushed={"commit": world.sha, "trunk_tip": seed})

    closed = record_landing(landing)
    store.save(_session(world, [_check()]))
    opened = record_landing(landing, "--landing-record", "no-such-record.jsonl")

    assert closed["ok"] is False and "landing_record" in closed["detail"], closed
    assert opened["ok"] is False and "no-such-record.jsonl" in opened["detail"], opened


# --- a new head ---------------------------------------------------------------


def _helper_runner(argv):
    result = netns_process.run(argv, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    return subprocess.CompletedProcess(argv, result.returncode, result.stdout, result.stderr)


def _freeze(landing, state):
    """The engine's own stamping of the delivered head of the first stage, its git started
    through the helper."""
    from agentctl import cli_results

    cli_results._freeze_delivered_head(state, state.stages[0], _helper_runner)
    return state


def _new_head(landing):
    """A commit more on the branch the stage delivers."""
    _git("commit", "--quiet", "--allow-empty", "-m", "later", cwd=landing.world.clone)
    return _git("rev-parse", "HEAD", cwd=landing.world.clone).stdout.strip()


def test_a_new_head_clears_the_landing_the_path_and_the_digest_and_the_same_head_keeps_them(landing):
    """On the record of the stage: a stage that the new kind names delivers a new head,
    and with it the landing, the path and the digest recorded for the head before are
    cleared, as they are for a stage that a check of kind suite_record names. The same
    head recorded again keeps them."""
    state = _freeze(landing, _state(landing))
    landing.store.save(state)
    assert record_landing(landing, "--landing-record", str(landing.record))["ok"] is True
    state = _state(landing)
    before = asdict(state.stages[0].outcome)
    assert (before["landed_head"], before["delivered_head"]) == (
        landing.pushed["commit"], landing.pushed["commit"])

    _freeze(landing, state)
    assert asdict(state.stages[0].outcome) == before

    head = _new_head(landing)
    _freeze(landing, state)
    outcome = state.stages[0].outcome
    assert outcome.delivered_head == head
    assert (outcome.landed_head, outcome.landed_base, outcome.landing_record_path,
            outcome.landing_record_digest) == (None, None, None, None)


def test_a_new_head_clears_the_landing_before_any_second_landing_so_the_check_refuses(landing):
    """The same new head, read by the check: nothing is recorded for it, so the check
    refuses instead of passing on the landing of the head before."""
    state = _freeze(landing, _state(landing))
    landing.store.save(state)
    assert record_landing(landing, "--landing-record", str(landing.record))["ok"] is True
    assert verify(landing).ok is True
    state = _state(landing)
    state.node = Node.VERIFYING.value
    landing.store.save(state)
    _new_head(landing)

    _freeze(landing, state)
    landing.store.save(state)
    directive = verify(landing)

    assert directive.ok is False and directive.action == "declare", directive.detail
    assert "has no recorded landing" in directive.detail, directive.detail


def test_a_new_head_delivered_when_the_result_of_the_stage_is_recorded_clears_the_landing_and_its_record(landing):
    """The clearing at a new head is open to the new kind: a plan of the new kind alone
    has no landed check, and the result of its stage, recorded on a new head, still
    clears the landing and the record recorded for the head before."""
    assert record_landing(landing, "--landing-record", str(landing.record))["ok"] is True
    state = _state(landing)
    state.node = Node.EXECUTING.value
    state.current_stage = 1
    state.stages[0].outcome.status = StageStatus.ACTIVE.value
    landing.store.save(state)
    head = _new_head(landing)

    directive = cli.cmd_record_result(
        Namespace(session=SID, stage=1, status="passed", actual="delivered", control=None,
                  observation="compared the head of the delivery venue with the commit the stage delivered"),
        store=landing.store, runner=_helper_runner)

    assert directive.ok, directive.detail
    outcome = _outcome(landing)
    assert outcome.delivered_head == head
    assert (outcome.landed_head, outcome.landed_base, outcome.landing_record_path,
            outcome.landing_record_digest) == (None, None, None, None)


def test_a_new_delivery_token_clears_the_landing_and_its_record_a_provider_check_shares_with_the_kind(
        landing, tmp_path, monkeypatch):
    """A stage that a landed check of a provider other than git lands and a check of the
    new kind names: the delivered head is the provider's token. A new token is a new
    delivery and clears the landing, the path and the digest; the same token keeps them."""
    providers = tmp_path / "plugins" / "providers"
    providers.mkdir(parents=True)
    providers.joinpath("delivery.py").write_text(TOKEN_PROVIDER, encoding="utf-8")
    monkeypatch.setenv("CLAUDE_LANDED_CHECK_PLUGIN_DIR", str(tmp_path / "plugins"))
    token = landing.world.clone / "delivery-token"
    token.write_text("first\n", encoding="utf-8")
    state = _state(landing)
    state.stages[0].criterion.verify_kind = CheckKind.LANDED.value
    state.stages[0].criterion.landed = LandedSpec(target="main", delivered_stage=1, provider="delivery")
    landing.store.save(state)
    cli._freeze_delivered_head(state, state.stages[0], None)
    assert state.stages[0].outcome.delivered_head == "first"
    assert record_landing(landing, "--landing-record", str(landing.record))["ok"] is True

    cli._freeze_delivered_head(state, state.stages[0], None)
    assert (_outcome(landing).landing_record_path, _outcome(landing).landing_record_digest) == (
        str(landing.record), _digest(landing.record))

    token.write_text("second\n", encoding="utf-8")
    landing.store.save(state)
    cli._freeze_delivered_head(state, state.stages[0], None)
    landing.store.save(state)
    outcome = _outcome(landing)
    assert outcome.delivered_head == "second"
    assert (outcome.landed_head, outcome.landed_base, outcome.landing_record_path,
            outcome.landing_record_digest) == (None, None, None, None)


def test_a_landing_of_another_commit_recorded_by_hand_on_the_same_head_fails_on_its_commit(landing):
    """The engine is told of a landing of a commit the record does not name; the check
    fails on that commit."""
    other = _git("commit-tree", landing.pushed["commit"] + "^{tree}", "-p",
                 landing.pushed["trunk_tip"], "-m", "by hand", cwd=landing.world.clone
                 ).stdout.strip()

    taken = record_landing(landing, "--landing-record", str(landing.record), head=other)

    assert taken["ok"] is True, taken
    outcome = _outcome(landing)
    assert (outcome.landed_head, outcome.landing_record_digest) == (
        other, _digest(landing.record))
    _fails(landing, f"the landing record names the pushed commit {landing.pushed['commit']}, "
                    f"not the commit {other} recorded as landed on the stage")


# --- what the check reads -----------------------------------------------------


def test_one_start_of_the_landing_tool_then_the_command_then_the_check_passes_with_nothing_attached_by_hand(landing):
    """The whole way in one piece: the record is the one the tool wrote, the landing the
    one the engine recorded from the tool's handover, and no test put either in place."""
    attempts = _of_kind(landing.lines, "attempt_start")

    directive = verify(landing)

    assert directive.ok is True, directive.detail
    [event] = [entry for entry in _state(landing).history
               if entry.get("event") == "verify_final_check" and entry.get("check") == "final_check:1"]
    assert event["reason"] == (
        f"the landing record names the commit {landing.pushed['commit']} recorded as landed on the "
        f"stage and each of its {len(attempts)} attempts started with at least 1 free bytes")
    assert _state(landing).node == Node.RESOLUTION.value


def test_a_landing_a_replanned_stage_reattains_keeps_its_record_and_the_check_passes(landing):
    """A replan stashes the outcome of a passed stage and a re-attest restores it. The
    landing the stage recorded keeps its record on that way, so the check still reads it."""
    from agentctl.cli_replan import _reattest_prior_outcome
    recorded = _outcome(landing)
    state = _state(landing)
    state.stages[0].outcome = _reattest_prior_outcome(recorded)
    landing.store.save(state)

    directive = verify(landing)

    assert directive.ok is True, directive.detail


def test_the_check_refuses_a_stage_that_holds_no_recorded_landing(world, tmp_path):
    store = _store(tmp_path)
    store.save(_session(world, [_check()]))

    _refuses(SimpleNamespace(world=world, store=store), "stage 1 has no recorded landing")


def test_the_check_refuses_a_landing_stored_with_no_record(landing):
    assert record_landing(landing)["ok"] is True

    _refuses(landing, "stage 1 holds no landing record")


def test_the_check_refuses_a_record_whose_file_is_missing(landing, tmp_path):
    moved = _write_record(landing, tmp_path / "moved.jsonl", landing.lines)
    assert record_landing(landing, "--landing-record", str(moved))["ok"] is True
    moved.unlink()

    _refuses(landing, f"the landing record {moved} cannot be read")


def test_the_check_refuses_a_record_whose_file_cannot_be_read(landing, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("the superuser reads a file whatever its permissions")
    closed = _write_record(landing, tmp_path / "closed.jsonl", landing.lines)
    assert record_landing(landing, "--landing-record", str(closed))["ok"] is True
    closed.chmod(0o000)

    _refuses(landing, f"the landing record {closed} cannot be read")


def test_the_check_fails_when_the_bytes_of_the_file_differ_from_the_stored_digest(landing, tmp_path):
    changed = _write_record(landing, tmp_path / "changed.jsonl", landing.lines)
    assert record_landing(landing, "--landing-record", str(changed))["ok"] is True
    with changed.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"kind": "end", "time": "later", "exit_code": 0}) + "\n")

    _fails(landing, "the landing record no longer gives the digest recorded with the landing: "
                    "its bytes changed after the landing was recorded")


def test_the_check_fails_when_the_record_names_no_commit_that_was_pushed(landing, tmp_path):
    without_push = _write_record(
        landing, tmp_path / "without-push.jsonl",
        [line for line in landing.lines if line["kind"] != "pushed"])
    assert record_landing(landing, "--landing-record", str(without_push))["ok"] is True

    _fails(landing, "the landing record names no commit that was pushed")


@pytest.mark.parametrize("commit", [{}, {"commit": ""}, {"commit": 7}],
                         ids=["absent", "empty", "a-number"])
def test_the_check_fails_when_a_pushed_line_of_the_record_names_no_commit(landing, tmp_path, commit):
    """A push the tool reports is a reading the record must hold: its commit."""
    lines = [{**{key: value for key, value in line.items() if key != "commit"}, **commit}
             if line["kind"] == "pushed" else line for line in landing.lines]
    without = _write_record(landing, tmp_path / "no-commit.jsonl", lines)
    assert record_landing(landing, "--landing-record", str(without))["ok"] is True

    _fails(landing, "the landing record lacks a reading: a pushed line names no commit")


@pytest.mark.parametrize("least_free_bytes, verdict", [
    (4321, "passes"),
    (4322, "an attempt of the landing started with 4321 free bytes, less than the 4322 "
           "the check names"),
], ids=["exactly", "less"])
def test_the_check_fails_when_an_attempt_started_with_less_free_space_than_the_check_names(
        world, tmp_path, least_free_bytes, verdict):
    """The free bytes read before each attempt are a reading the record must hold. An
    attempt that started with exactly the space the check names passes."""
    landing = _landed(world, tmp_path, [_check(least_free_bytes=least_free_bytes)],
                      free_space=4321)
    assert _of_kind(landing.lines, "attempt_start")[0]["free_bytes"] == 4321

    if verdict == "passes":
        assert verify(landing).ok is True
    else:
        _fails(landing, verdict)


def test_the_check_fails_when_the_record_is_not_complete(landing, tmp_path):
    assert landing.lines[-1]["kind"] == "end"
    open_record = _write_record(landing, tmp_path / "open.jsonl", landing.lines[:-1])
    assert record_landing(landing, "--landing-record", str(open_record))["ok"] is True

    _fails(landing, "the landing record is not complete: its last line does not say that the "
                    "process that ran the attempts ended")


def test_the_check_fails_when_the_record_names_no_attempt(landing, tmp_path):
    none = _write_record(
        landing, tmp_path / "no-attempt.jsonl",
        [line for line in landing.lines if not line["kind"].startswith("attempt")])
    assert record_landing(landing, "--landing-record", str(none))["ok"] is True

    _fails(landing, "the landing record names no attempt")


def test_the_check_fails_when_a_reading_the_record_must_hold_is_missing(landing, tmp_path):
    without = [{"kind": "attempt_start"} if line["kind"] == "attempt_start" else line
               for line in landing.lines]
    missing = _write_record(landing, tmp_path / "missing.jsonl", without)
    assert record_landing(landing, "--landing-record", str(missing))["ok"] is True

    _fails(landing, "the landing record lacks a reading: line 2: an attempt starts with no free "
                    "bytes read before it")


def test_the_check_fails_when_a_reading_the_record_must_hold_is_malformed(landing, tmp_path):
    malformed_lines = [{**line, "free_bytes": "many"} if line["kind"] == "attempt_start" else line
                       for line in landing.lines]
    malformed = _write_record(landing, tmp_path / "malformed.jsonl", malformed_lines)
    assert record_landing(landing, "--landing-record", str(malformed))["ok"] is True

    _fails(landing, "the landing record lacks a reading: line 2: the free bytes before an "
                    "attempt are not a whole number")


def test_the_check_fails_when_a_line_of_the_record_is_not_an_object(landing, tmp_path):
    path = tmp_path / "not-an-object.jsonl"
    path.write_text('["a line that is not an object"]\n', encoding="utf-8")
    assert record_landing(landing, "--landing-record", str(path))["ok"] is True

    _fails(landing, "the landing record holds a malformed reading: a line of the record "
                    "is not an object that names its kind")


def test_the_check_refuses_a_stage_the_session_does_not_hold(landing):
    state = _state(landing)
    state.final_check[0].landing_record.delivered_stage = 9
    landing.store.save(state)

    _refuses(landing, "stage 9 does not exist")


# --- two stages named by the tool ---------------------------------------------


def _printed_command(result):
    """The command the tool prints for a stage whose record the engine did not take."""
    printed = result.stderr[result.stderr.rindex("manually:") + len("manually:"):].strip()
    return shlex.split(printed[:printed.rindex(")")])


def test_of_two_stages_the_tool_takes_the_record_for_the_first_and_refuses_it_for_the_second(world, tmp_path):
    """A check names the first of two stages. The tool names both to the engine: the
    record is taken for the first and refused for the second, which holds none. The
    command the tool prints for the second stage attaches the record there once a
    check names that stage too; run without the path, it records no record."""
    landing = _landed(world, tmp_path, [_check()], stages=2, tool_stages=(1, 2))
    first, second = _state(landing).stages
    assert first.outcome.landing_record_path == str(landing.record)
    assert (second.outcome.landed_head, second.outcome.landing_record_path) == (None, None)
    command = _printed_command(landing.result)
    arguments = command[command.index("record-landing") + 1:]
    assert arguments[-2:] == ["--landing-record", str(landing.record)]

    state = _state(landing)
    state.final_check.append(_check(delivered_stage=2, stages=2))
    landing.store.save(state)
    assert _engine(landing.world.root, "record-landing", *arguments[:-2])["ok"] is True
    assert _state(landing).stages[1].outcome.landing_record_path is None
    _refuses(landing, "stage 2 holds no landing record")

    state = _state(landing)
    state.node = Node.VERIFYING.value
    landing.store.save(state)
    attached = _engine(landing.world.root, "record-landing", *arguments)

    assert attached["ok"] is True, attached
    outcome = _state(landing).stages[1].outcome
    assert (outcome.landing_record_path, outcome.landing_record_digest) == (
        str(landing.record), _digest(landing.record))
    assert verify(landing).ok is True


# --- the loader of plans ------------------------------------------------------


@pytest.mark.parametrize("field", ["command", "expected_exit"])
def test_the_loader_refuses_a_command_or_an_expected_exit_beside_the_kind(field):
    check = {"kind": "landing_record", "landing_record": {"delivered_stage": 1, "least_free_bytes": 1},
             field: {"command": "true", "expected_exit": 0}[field]}

    with pytest.raises(PlanError, match=f"must not carry '{field}'"):
        parse_plan(_plan(check))


@pytest.mark.parametrize("table", [{"least_free_bytes": 1}, None],
                         ids=["without-delivered-stage", "without-table"])
def test_the_loader_refuses_a_check_that_names_no_stage(table):
    with pytest.raises(PlanError, match="names no stage"):
        parse_plan(_plan({"kind": "landing_record", "landing_record": table}))


@pytest.mark.parametrize("delivered_stage", ["first", "1", 1.5, True],
                         ids=["a-word", "a-word-that-names-a-number", "not-whole", "a-truth-value"])
def test_the_loader_refuses_a_stage_that_is_not_an_index_of_a_stage(delivered_stage):
    with pytest.raises(PlanError, match="is not an index of a stage"):
        parse_plan(_plan({"kind": "landing_record",
                          "landing_record": {"delivered_stage": delivered_stage, "least_free_bytes": 1}}))


def test_the_loader_refuses_a_check_that_names_no_least_free_space():
    with pytest.raises(PlanError, match="names no least free space"):
        parse_plan(_plan({"kind": "landing_record", "landing_record": {"delivered_stage": 1}}))


@pytest.mark.parametrize("least", ["many", "4.5", -1])
def test_the_loader_refuses_a_least_free_space_that_is_not_a_whole_number_of_bytes(least):
    with pytest.raises(PlanError, match="not a whole number of bytes"):
        parse_plan(_plan({"kind": "landing_record",
                          "landing_record": {"delivered_stage": 1, "least_free_bytes": least}}))


def test_the_loader_refuses_the_table_of_the_kind_beside_another_kind():
    with pytest.raises(PlanError, match="belongs only to a check of kind landing_record"):
        parse_plan(_plan({"kind": "shell", "command": "true",
                          "landing_record": {"delivered_stage": 1, "least_free_bytes": 1}}))


def test_the_loader_refuses_the_kind_as_a_verify_kind_of_a_stage():
    with pytest.raises(PlanError, match="not a verify kind"):
        parse_plan({"meta": {"task_id": "t"},
                    "stage": [_minimal_stage(verify_kind="landing_record")],
                    "final_check": [{"kind": "shell", "command": "true"}]})


def test_the_loader_refuses_the_table_of_the_kind_on_a_stage():
    with pytest.raises(PlanError, match=r"a \[stage\.landing_record\] table belongs to no stage"):
        parse_plan({"meta": {"task_id": "t"},
                    "stage": [_minimal_stage(
                        landing_record={"delivered_stage": 1, "least_free_bytes": 1})],
                    "final_check": [{"kind": "shell", "command": "true"}]})


def test_the_loader_refuses_a_check_that_names_a_stage_the_plan_does_not_hold():
    check = {"kind": "landing_record",
             "landing_record": {"delivered_stage": 99, "least_free_bytes": 1}}

    with pytest.raises(PlanError, match="does not name an existing stage"):
        parse_plan(_plan(check))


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
            "final_check": [{"kind": "landing_record", "landing_record": {
                "delivered_stage": delivered_stage, "least_free_bytes": 1}}],
        }

    with pytest.raises(PlanError, match=r"final_check 1 \(R8/O5\): rests only on optional stage 2"):
        parse_plan(plan_on(2))
    assert parse_plan(plan_on(1)).meta.final_check[0].landing_record.delivered_stage == 1


# --- where else the engine reads what a check is about -------------------------


READERS = (
    ("final_check_digest", final_check_digest),
    ("identity", lambda doc: _final_check_identity(doc.meta.final_check[0])),
    ("operative_surface", gates._operative_surface),
    ("final_check_surface", lambda doc: gates._final_check_surface(doc.meta)),
)


@pytest.mark.parametrize("reader", [name for name, _ in READERS])
def test_a_change_of_the_stage_or_of_the_least_free_space_moves_the_check_in_each_reader(reader):
    """The stage a check names and the least free space it demands are part of what the
    check is: a plan version that changes either is a changed check in each place that
    compares plan versions."""
    def read(delivered_stage, least_free_bytes):
        return dict(READERS)[reader](parse_plan(_plan({"kind": "landing_record", "landing_record": {
            "delivered_stage": delivered_stage, "least_free_bytes": least_free_bytes}}, stages=2)))

    assert read(1, 1) != read(2, 1)
    assert read(1, 1) != read(1, 5)


def test_a_check_of_the_kind_asserts_the_landing_of_a_delivery_worktree_plan():
    def plan(meta):
        return {"meta": {"task_id": "t", "delivery_worktree": "/tmp/worktree", **meta},
                "stage": [_minimal_stage()],
                "final_check": [{"kind": "landing_record", "landing_record": {
                    "delivered_stage": 1, "least_free_bytes": 1}}]}

    assert submission._landing_declaration_violations(parse_plan(plan({}))) == []
    [violation] = submission._landing_declaration_violations(
        parse_plan(plan({"landing_waiver": "this change lands nothing"})))
    assert "landing_waiver" in violation


def test_the_rendering_of_a_plan_names_the_stage_and_the_least_free_space_of_the_check():
    lines = render_final_checks_md(parse_plan(_plan({"kind": "landing_record", "landing_record": {
        "delivered_stage": 2, "least_free_bytes": 4096}}, stages=2)))

    assert ["- **landing-record check:** stage 2's landing must have a record that names "
            "its landed commit and whose every attempt started with at least 4096 free bytes"
            ] == [line for line in lines if line.startswith("- ")]
