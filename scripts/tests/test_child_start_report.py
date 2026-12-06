"""The child start: when a linked child entered execution, with what link state, and what the
planning before that entry cost.

A dispatch records a run of the child in the parent's `effort_child_runs`. The run now carries
the child's execution entry (the timestamp of its first `start_approved` / `next_stage` event),
the link flags at dispatch, and the plan submissions and review pairs the child's history holds
before that entry. A dispatch made with the child-contour switch off leaves a kept run of its
own that adds no minutes. `agent-report.py child_start` prints, per child, those records beside
the tool calls (counted at import from the transcript events dated before the entry) and the
child's parent-accounting cost split at the entry, and attributes the planning-time sub-plan
building and review cost per stage.

Fixtures are real: sessions in a `FileStateStore`, dispatches through `cmd_dispatch` with a fake
runner, the importer over a generated transcript, the report through its entry point. The two
sides of each cut -- before and after the entry, kept and dropped -- are asserted separately.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest

from agentctl import cli, effort, state as state_mod
from agentctl.dispatch import RunResult
from agentctl.store import FileStateStore
from order_agreement_mutants import mutant  # noqa: F401  (autouse: plants ORDER_AGREEMENT_MUTANT)
from test_escalation_closure import (  # noqa: F401  (fixtures_dir: the fixture the helpers read)
    CHILD, PARENT, _child, _executing, fixtures_dir, ns,
)

DONE = "COMPLETED: the stage is done\n"
ENTRY_TS = "2026-03-01T10:00:07+00:00"


def _history_of(store, session):
    return store.load(session).history


def _dispatch_returning(store, stdout=DONE, *, child=CHILD):
    stderr = f"spawn-specialist: transcript=/nowhere/projects/{child}.jsonl\n" if child else ""
    runner = lambda argv, cwd=None: RunResult(0, stdout=stdout, stderr=stderr)
    return cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium",
                               dry_run=False), store=store, runner=runner)


def _linked_run(store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    _dispatch_returning(store)
    runs = store.load(PARENT).effort_child_runs
    assert len(runs) == 1 and runs[0]["child_session"] == CHILD
    return runs[0]


def _stamp_child(store, events):
    """Give the child's history `events` appended at the positions and times a real run would
    have left (the commands that write them need the whole review machinery; what they leave
    in the history is one dated event each)."""
    child = store.load(CHILD)
    entry = next(i for i, e in enumerate(child.history) if e["event"] == "next_stage")
    for position, event in events:
        child.history.insert(entry + position, dict(event))
    store.save(child)


def test_a_linked_run_records_the_childs_execution_entry(store, fixtures_dir, tmp_path, monkeypatch):
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    entry = next(e for e in _history_of(store, CHILD) if e["event"] == "next_stage")
    assert run.get("execution_entry") == entry["ts"], (
        f"BEHAVIOUR: the run has no execution entry; its keys are {sorted(run)}")


def test_a_linked_run_records_the_link_flags_at_dispatch(store, fixtures_dir, tmp_path, monkeypatch):
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    assert run.get("link_flags") == {
        "linking_enabled": True, "planning_only": False, "approved_subplan": False,
        "linked": True}, f"BEHAVIOUR: link flags are {run.get('link_flags')!r}"


def test_a_child_that_never_entered_execution_has_no_entry_and_its_runs_flag_says_so(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    store.save(state_mod.SessionState(
        session_id=CHILD, task_id="t", recursion_depth=1,
        parent_link={"parent_session": PARENT, "stage_index": 1,
                     "created_at": "2026-01-01T00:00:00+00:00"},
        history=[{"event": "start", "ts": ENTRY_TS}]))
    _dispatch_returning(store)
    run = store.load(PARENT).effort_child_runs[0]
    assert run["child_session"] == CHILD
    assert "execution_entry" in run and run["execution_entry"] is None, (
        f"BEHAVIOUR: a run of a child that never executed names its entry as {run.get('execution_entry', 'missing')!r}")


def test_counts_are_cut_at_the_entry_not_taken_over_the_whole_history(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    before = {"event": "plan_review", "scope": "topo:1->2", "ts": ENTRY_TS}
    after = {"event": "plan_review", "scope": "topo:2->3", "ts": ENTRY_TS}
    resubmitted = {"event": "submit_plan", "plan": "p", "verified": True, "ts": ENTRY_TS}
    _stamp_child(store, [(0, before), (1, before), (3, after), (4, resubmitted)])
    _dispatch_returning(store)
    child = store.load(CHILD)
    entry = next(i for i, e in enumerate(child.history) if e["event"] == "next_stage")
    submissions_before = sum(e["event"] == "submit_plan" for e in child.history[:entry])
    submissions_all = sum(e["event"] == "submit_plan" for e in child.history)
    assert submissions_all == submissions_before + 1, "the fixture holds a submission after the entry"
    counts = store.load(PARENT).effort_child_runs[0].get("start_counts")
    assert counts == {"plan_submissions": submissions_before, "review_pairs": 2}, (
        f"BEHAVIOUR: start counts are {counts!r}")


def test_a_run_dispatched_with_the_switch_off_is_kept_and_adds_no_minutes(
        store, fixtures_dir, tmp_path, monkeypatch):
    _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    minutes_before = store.load(PARENT).effort_actuals.get(effort.ACTUAL_MINUTES_KEY)
    monkeypatch.setattr("agentctl.config.child_contour_linking_enabled", lambda *a, **k: False)
    _dispatch_returning(store, child=None)
    runs = store.load(PARENT).effort_child_runs
    assert len(runs) == 2, f"BEHAVIOUR: the switched-off dispatch left {len(runs) - 1} runs of its own"
    off = runs[1]
    assert off["child_session"] is None and off["ended"] == off["started"]
    assert off["link_flags"] == {"linking_enabled": False, "planning_only": False,
                                 "approved_subplan": False, "linked": False}
    assert store.load(PARENT).effort_actuals.get(effort.ACTUAL_MINUTES_KEY) == minutes_before
    later = dt.datetime.now().timestamp() + 600
    parent = store.load(PARENT)
    with_off = effort.child_run_minutes(parent, later)
    parent.effort_child_runs = [r for r in parent.effort_child_runs if r is not parent.effort_child_runs[1]]
    assert with_off == pytest.approx(effort.child_run_minutes(parent, later))


def test_a_linked_dispatch_whose_spawn_made_no_child_is_still_dropped_with_its_gap_booked(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    parent = store.load(PARENT)
    parent.effort_actuals[effort.ACTUAL_MINUTES_KEY] = 1.0
    store.save(parent)

    def runner(argv, cwd=None):
        state = store.load(PARENT)
        state.effort_child_runs[-1]["gap_loss_min"] = 3.0
        store.save(state)
        return RunResult(0, stdout=DONE, stderr="")

    cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium", dry_run=False),
                     store=store, runner=runner)
    after = store.load(PARENT)
    assert after.effort_child_runs == []
    assert after.effort_actuals[effort.ACTUAL_MINUTES_KEY] == pytest.approx(4.0)
