"""When a child's escalation was filed, and what a parent `dispatch` says about it.

A child's escalation is dated once, at its first routing (`Difficulty.filed_at`): a later
critique of the same record, or the close of a nested difficulty onto an already dated
outer record, leaves the date alone, and the date is never the time the record was archived.
A parent `dispatch` whose child returns names, for any return marker, the child's escalation
records filed no earlier than the start of the run that dispatch itself opened -- and says
whether this session holds a counterpart for each. Nothing is refused on account of a named
record.

Every case drives real commands (`cmd_critique`, `cmd_difficulty_close`, `cmd_dispatch` with
a fake runner whose body is what the child does while the spawn runs) over a real
`FileStateStore`. The clock is controlled through one fixture, so two runs fall in different
seconds without back-dating a record. There is no mutant for this part: each requirement is
asserted on both sides (named / not named, moved / kept).
"""
from __future__ import annotations

import dataclasses
import datetime as dt

import pytest

from agentctl import cli, state as state_mod
from agentctl.dispatch import RunResult
from test_escalation_closure import (  # noqa: F401  (fixtures_dir: the fixture the helpers read)
    CHILD, PARENT, REPLAN_TEXT, _child, _child_closes, _critique, _executing,
    _nested_escalation, _refresh_child_after_parent_fix, fixtures_dir, ns,
)

DONE = "COMPLETED: the stage is done\n"
NAMED = "child_escalations_filed"
EPOCH = 1_800_000_000


class Clock:
    """The one clock the engine reads for a filing time and a run's start."""

    def __init__(self):
        self.now = float(EPOCH)

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += seconds

    def iso(self, offset: float = 0.0) -> str:
        return dt.datetime.fromtimestamp(self.now + offset, dt.timezone.utc).isoformat(timespec="seconds")


@pytest.fixture
def clock(monkeypatch):
    clk = Clock()
    for module in ("agentctl.cli_common", "agentctl.cli_difficulty", "agentctl.cli_dispatch"):
        monkeypatch.setattr(f"{module}._utcnow", clk, raising=not module.endswith("difficulty"))
    return clk


def _stderr(child):
    return f"spawn-specialist: transcript=/nowhere/projects/{child}.jsonl\n" if child else ""


def _dispatch(store, stdout=DONE, *, child=CHILD, during=None):
    """A real `dispatch` whose spawn runs `during()` -- what the child does meanwhile."""
    def runner(argv, cwd=None):
        if during is not None:
            during()
        return RunResult(0, stdout=stdout, stderr=_stderr(child))
    return cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium",
                               dry_run=False), store=store, runner=runner)


def _ready(store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)


def _files(store):
    """What the child does while the spawn runs: route its fault to the parent's norm."""
    return lambda: _critique(store)


def _named(directive):
    return directive.data.get(NAMED)


def _child_record(store):
    return store.load(CHILD).difficulty


def _blank_filing_time(store):
    child = store.load(CHILD)
    child.difficulty.filed_at = ""
    store.save(child)


# --- the filing time ---------------------------------------------------------------------------

def test_a_record_without_filing_time_loads_as_undated():
    data = dataclasses.asdict(state_mod.Difficulty(uid="d1", level=0))
    data.pop("filed_at")
    assert state_mod.Difficulty.from_dict(data).filed_at == ""


def test_the_first_routing_dates_the_record(store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    assert _child_record(store).filed_at == "", "a record routed nowhere is not dated"
    clock.advance(3)
    _critique(store)
    assert _child_record(store).filed_at == clock.iso(), (
        f"BEHAVIOUR: the routed record's filing time is {_child_record(store).filed_at!r}")


def test_a_record_that_names_no_parent_target_is_not_dated(store, fixtures_dir, tmp_path,
                                                           monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store, failure_address="resource", targets=())
    assert _child_record(store).escalated_to == {} and _child_record(store).filed_at == ""


def test_a_second_critique_does_not_move_the_filing_time(store, fixtures_dir, tmp_path,
                                                         monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    first = _child_record(store).filed_at
    clock.advance(40)
    _critique(store)
    assert first == clock.iso(-40)
    assert _child_record(store).filed_at == first, (
        f"BEHAVIOUR: a second critique moved the filing time to {_child_record(store).filed_at!r}")


def test_a_record_routed_then_unrouted_then_routed_again_keeps_its_first_filing_time(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    first = _child_record(store).filed_at
    clock.advance(10)
    _critique(store, failure_address="resource", targets=())
    assert _child_record(store).escalated_to == {}
    assert _child_record(store).filed_at == first, (
        "BEHAVIOUR: a write that emptied the link took the filing time with it")
    clock.advance(10)
    _critique(store)
    assert _child_record(store).escalated_to and _child_record(store).filed_at == first, (
        f"BEHAVIOUR: routing again moved the filing time to {_child_record(store).filed_at!r}")


def test_the_filing_time_is_not_the_time_the_record_was_archived(store, fixtures_dir, tmp_path,
                                                                 monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    filed = clock.iso()
    clock.advance(500)
    _refresh_child_after_parent_fix(store, tmp_path)
    closed = _child_closes(store, fixtures_dir)
    assert closed.ok, closed.detail
    [archived] = store.load(CHILD).closed_difficulties
    assert archived["filed_at"] == filed, (
        f"BEHAVIOUR: the archived record is dated {archived['filed_at']!r}, not {filed!r}")


def test_a_nested_close_onto_a_dated_outer_record_does_not_move_its_date(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    outer = _child_record(store).filed_at
    clock.advance(90)
    _nested_escalation(store)
    assert _child_record(store).filed_at == outer, (
        f"BEHAVIOUR: a nested close moved the outer record's date to {_child_record(store).filed_at!r}")


def test_an_undated_outer_record_takes_the_earliest_date_among_its_dated_descendants(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store, failure_address="resource", targets=())
    assert _child_record(store).filed_at == ""
    clock.advance(10)
    _nested_escalation(store, close=False)
    first_routed = clock.iso()
    clock.advance(25)
    cli.cmd_normalize(ns(session=CHILD, factor="reproducible cause", level="note"), store=store)
    assert cli.cmd_difficulty_close(ns(session=CHILD), store=store).ok
    outer = _child_record(store)
    assert outer.escalated_to and outer.filed_at == first_routed, (
        f"BEHAVIOUR: the outer record was first routed by a nested close and is dated "
        f"{outer.filed_at!r}, not its descendant's {first_routed!r}")
    clock.advance(25)
    _nested_escalation(store)
    assert _child_record(store).filed_at == first_routed


def test_an_outer_record_whose_descendants_are_all_undated_is_dated_at_the_close(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store, failure_address="resource", targets=())
    _nested_escalation(store, close=False)
    _blank_filing_time(store)
    clock.advance(60)
    cli.cmd_normalize(ns(session=CHILD, factor="reproducible cause", level="note"), store=store)
    assert cli.cmd_difficulty_close(ns(session=CHILD), store=store).ok
    assert _child_record(store).filed_at == clock.iso(), (
        f"BEHAVIOUR: with no dated descendant the outer date is {_child_record(store).filed_at!r}")


# --- what a dispatch names ---------------------------------------------------------------------

MARKERS = [
    pytest.param(DONE, id="COMPLETED"),
    pytest.param("INCOMPLETE: half done\n", id="INCOMPLETE"),
    pytest.param(REPLAN_TEXT, id="REPLAN"),
    pytest.param("CLARIFY:\nQuestion: which file?\nResumes with: the edit\n", id="CLARIFY"),
    pytest.param("ESCALATE: the spec is ambiguous\n", id="ESCALATE"),
    pytest.param("PERMISSION-REQUEST:\nAction: push\nWhy: needed\nFallback if denied: stop\n",
                 id="PERMISSION-REQUEST"),
    pytest.param("the child said nothing the protocol knows\n", id="no-marker"),
]


@pytest.mark.parametrize("stdout", MARKERS)
def test_a_record_filed_in_the_run_is_named_whatever_the_child_returns(
        store, fixtures_dir, tmp_path, monkeypatch, clock, stdout):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    clock.advance(5)
    directive = _dispatch(store, stdout, during=lambda: (clock.advance(7), _critique(store)))
    named = _named(directive)
    assert named is not None and [r["child_session"] for r in named] == [CHILD], (
        f"BEHAVIOUR: dispatch named {named!r} ({directive.action}: {directive.detail!r})")
    [row] = named
    assert row["child_uid"] == _child_record(store).uid and row["filed_at"] == clock.iso()
    assert row["stage_index"] == 1
    assert _child_record(store).uid in directive.detail


def test_a_record_filed_before_the_run_began_is_not_named(store, fixtures_dir, tmp_path,
                                                          monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    clock.advance(30)
    directive = _dispatch(store)
    assert _named(directive) == [], f"BEHAVIOUR: dispatch named {_named(directive)!r}"
    assert _child_record(store).uid not in directive.detail


def test_a_record_filed_in_the_starting_second_counts_as_inside_the_run(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    clock.advance(0.9)
    _critique(store)
    clock.advance(0.05)
    directive = _dispatch(store)
    assert len(_named(directive)) == 1, (
        f"BEHAVIOUR: a record filed in the starting second was not named ({_named(directive)!r})")


def test_a_record_filed_the_second_before_the_run_is_not_named(store, fixtures_dir, tmp_path,
                                                               monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    clock.advance(1.0)
    assert _named(_dispatch(store)) == []


def test_a_closed_difficultys_record_is_named(store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)

    def child_files_and_closes():
        clock.advance(2)
        _critique(store)
        clock.advance(1)
        _refresh_child_after_parent_fix(store, tmp_path)
        closed = _child_closes(store, fixtures_dir)
        assert closed.ok, closed.detail

    directive = _dispatch(store, during=child_files_and_closes)
    state = store.load(CHILD)
    assert state.difficulty is None and len(state.closed_difficulties) == 1
    assert [r["child_uid"] for r in _named(directive)] == [state.closed_difficulties[0]["uid"]], (
        f"BEHAVIOUR: a closed difficulty's record is named as {_named(directive)!r}")


def test_a_nested_record_is_not_named_beside_its_outer_record(store, fixtures_dir, tmp_path,
                                                              monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store, failure_address="resource", targets=())

    def child_nests():
        clock.advance(2)
        _nested_escalation(store)

    directive = _dispatch(store, during=child_nests)
    assert [r["child_uid"] for r in _named(directive)] == [_child_record(store).uid], (
        f"BEHAVIOUR: the nested record is named too ({_named(directive)!r})")


def test_a_record_without_a_filing_time_is_not_named(store, fixtures_dir, tmp_path,
                                                     monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)

    def child_files_an_old_record():
        _critique(store)
        _blank_filing_time(store)

    directive = _dispatch(store, during=child_files_an_old_record)
    assert _child_record(store).escalated_to
    assert _named(directive) == [], f"BEHAVIOUR: an undated record was named ({_named(directive)!r})"


def test_a_record_routed_to_another_session_is_not_named(store, fixtures_dir, tmp_path,
                                                         monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)

    def child_files_then_relinks():
        _critique(store)
        child = store.load(CHILD)
        child.difficulty.escalated_to = {**child.difficulty.escalated_to,
                                         "parent_session": "someone-else"}
        store.save(child)

    assert _named(_dispatch(store, during=child_files_then_relinks)) == []


def test_a_second_dispatch_resuming_the_child_names_the_second_runs_record_only(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    clock.advance(5)
    first = _dispatch(store, "CLARIFY:\nQuestion: q\nResumes with: r\n",
                      during=lambda: (clock.advance(3), _critique(store)))
    [first_row] = _named(first)
    first_filed = first_row["filed_at"]
    runs = store.load(PARENT).effort_child_runs
    assert [r["child_session"] for r in runs] == [CHILD]

    clock.advance(120)
    second_uid = {}

    def second_run_files_again():
        clock.advance(4)
        _nested_escalation(store, close=False)
        second_uid["uid"] = _child_record(store).uid

    second = _dispatch(store, DONE, during=second_run_files_again)
    named = _named(second)
    assert [r["child_uid"] for r in named] == [second_uid["uid"]], (
        f"BEHAVIOUR: the resumed child's second run names {named!r}")
    assert first_row["child_uid"] not in [r["child_uid"] for r in named]
    assert named[0]["filed_at"] != first_filed


def test_a_dispatch_that_opened_no_run_names_nothing(store, fixtures_dir, tmp_path,
                                                     monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    monkeypatch.setattr("agentctl.config.child_contour_linking_enabled", lambda *a, **k: False)
    directive = _dispatch(store, during=_files(store))
    assert _child_record(store).escalated_to, "the fixture's child did file a record"
    assert NAMED not in directive.data, (
        f"BEHAVIOUR: a dispatch that opened no run named {directive.data.get(NAMED)!r}")
    assert _child_record(store).uid not in directive.detail


def test_a_dry_run_names_nothing(store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    _critique(store)
    directive = cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium",
                                    dry_run=True), store=store,
                                 runner=lambda argv, cwd=None: RunResult(0, stdout="", stderr=""))
    assert NAMED not in directive.data


# --- adoption ----------------------------------------------------------------------------------

def test_a_record_the_dispatchs_norm_mismatch_route_adopted_shows_as_adopted(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    directive = _dispatch(store, REPLAN_TEXT, during=lambda: (clock.advance(1), _critique(store)))
    state = store.load(PARENT)
    assert state.difficulty is not None and state.difficulty.escalated_from, (
        "the fixture's REPLAN should have been adopted by the norm-mismatch route")
    [row] = _named(directive)
    assert row["adopted"] is True and row["counterpart"] == "open", (
        f"BEHAVIOUR: the adopted record is shown as {row!r}")


def test_a_record_the_parent_holds_no_counterpart_for_shows_as_unadopted(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    directive = _dispatch(store, DONE, during=lambda: (clock.advance(1), _critique(store)))
    assert store.load(PARENT).difficulty is None
    [row] = _named(directive)
    assert row["adopted"] is False and row["counterpart"] is None, (
        f"BEHAVIOUR: the unadopted record is shown as {row!r}")


# --- nothing is refused ------------------------------------------------------------------------

def test_a_replan_after_a_named_record_is_not_refused_on_its_account(
        store, fixtures_dir, tmp_path, monkeypatch, clock):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    directive = _dispatch(store, DONE, during=lambda: (clock.advance(1), _critique(store)))
    assert _named(directive)
    assert directive.ok, f"BEHAVIOUR: naming refused the dispatch ({directive.detail})"
    failed = cli.cmd_record_result(ns(session=PARENT, status="failed", actual="boom"), store=store)
    assert failed.action == "declare" and failed.node == "DIAGNOSING", (
        f"BEHAVIOUR: the failed result did not open the difficulty: {failed.detail}")
    steps = [
        cli.cmd_declare(ns(session=PARENT, expected="e", actual="a", mismatch="m"), store=store),
        cli.cmd_investigate(ns(session=PARENT, localized_expectation="le", localized_actual="la",
                               hypotheses=["h one", "h two"]), store=store),
        cli.cmd_critique(ns(session=PARENT, functional_ground="fg", replanning_task="rt",
                            failure_address="resource", cause_category="implementation_defect",
                            machinery_induced="false", mechanism="none",
                            functional_place="verification"), store=store),
        cli.cmd_normalize(ns(session=PARENT, factor="reproducible cause", level="note"), store=store),
    ]
    for step in steps:
        assert step.ok, f"BEHAVIOUR: a step before the replan failed: {step.detail}"
    replan = cli.cmd_replan(ns(session=PARENT, plan=str(fixtures_dir / "plan_two_stage_refined.toml")),
                            store=store)
    assert replan.ok, f"BEHAVIOUR: the replan was refused: {replan.detail}"
    assert "escalat" not in replan.detail.lower(), replan.detail


# --- a spawn that launched no child names nothing --------------------------------------------

def _dispatch_result(store, result, *, during=None):
    def runner(argv, cwd=None):
        if during is not None:
            during()
        return result
    return cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium",
                               dry_run=False), store=store, runner=runner)


REFUSALS = [
    pytest.param(RunResult(3, stdout="", stderr="spawn-specialist: max-recursion-depth=5 reached\n"),
                 id="recursion-cap"),
    pytest.param(RunResult(3, stdout="LOOP_DETECTED:\nAncestor order: the stage\n",
                           stderr="spawn-specialist: refused\n"), id="norm-loop"),
    pytest.param(RunResult(4, stdout="Refusal: grant-widening\nRule: Bash(git push:*)\n", stderr=""),
                 id="grant-widening"),
    pytest.param(RunResult(2, stdout="Refusal: child-outside-project\n", stderr=""),
                 id="outside-project"),
    pytest.param(RunResult(0, stdout=DONE, stderr="spawn-specialist: transcript=<not-found-within-10s>\n"),
                 id="transcript-not-found"),
]


@pytest.mark.parametrize("result", REFUSALS)
def test_a_dispatch_that_launched_no_child_names_nothing_and_does_not_raise(
        store, fixtures_dir, tmp_path, monkeypatch, clock, result):
    _ready(store, fixtures_dir, tmp_path, monkeypatch)
    directive = _dispatch_result(store, result, during=lambda: (clock.advance(1), _critique(store)))
    assert NAMED not in directive.data, (
        f"BEHAVIOUR: a spawn with no reported child named {directive.data.get(NAMED)!r}")
    assert store.load(PARENT) is not None
