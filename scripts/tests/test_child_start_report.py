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


# --- the report: tool calls, cost split at the entry, planning cost per stage -------------------

import importlib.util  # noqa: E402
from pathlib import Path  # noqa: E402

from telemetry_import_support import at, reply, world  # noqa: E402,F401  (world: the fixture)
from telemetry_live_support import query  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
RUN_START = 1_767_225_600.0  # 2026-01-01T00:00:00Z, the importer fixtures' base


def _agent_report():
    spec = importlib.util.spec_from_file_location("agent_report_cli", SCRIPTS / "agent-report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(capsys, *args):
    assert _agent_report().main(["child_start", "--format", "json", *args]) == 0
    return json.loads(capsys.readouterr().out)


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _spawn_row(seconds, cost, *, minutes=1, stage=1, child=None, spawner=None, sha=None, kind="developer"):
    return {"ts": at(seconds), "event": "spawn", "kind": kind, "cost_usd": cost,
            "duration_ms": minutes * 60_000, "stage_index": stage, "plan_path": "plan.toml",
            "child_session_id": child, "spawner_session": spawner, "plan_sha256": sha}


def _tool_use(seconds, call_id, tool):
    return reply(seconds, f"m-{call_id}", [{"type": "tool_use", "id": call_id, "name": tool, "input": {}}])


def test_the_importer_records_each_tool_call_of_a_transcript_once(world):
    two_in_one = reply(2, "two", [{"type": "tool_use", "id": "b", "name": "Edit", "input": {}},
                                  {"type": "tool_use", "id": "c", "name": "Bash", "input": {"command": "ls"}}])
    world.transcript("C", [_tool_use(1, "a", "Read"), two_in_one])
    world.run(include_transcripts=True)
    rows = query("SELECT json_extract(fields, '$.tool') FROM events WHERE session_id = ? AND kind = 'tool_call'",
                 "C")
    assert sorted(r[0] for r in rows) == ["Bash", "Edit", "Read"], (
        f"BEHAVIOUR: imported tool calls are {rows!r}")
    assert world.run(include_transcripts=True)["rows_added"] == 0


def _parent_state(world, session, *, runs=(), records=None, history=None, extra=None):
    data = {"session_id": session, "task_id": "t", "recursion_depth": 0, "history": history or [],
            "effort_child_runs": list(runs), "sub_plan_records": records or {}, **(extra or {})}
    (world.state_dir / f"{session}.json").write_text(json.dumps(data), encoding="utf-8")


def test_the_child_start_view_prints_a_childs_counts_tool_calls_and_cost_cut_at_the_entry(
        world, tmp_path, capsys):
    entry = at(600)
    run = {"child_session": "C1", "stage_index": 1, "started": RUN_START, "ended": RUN_START + 1200,
           "dispatcher_pid": 1, "execution_entry": entry,
           "start_counts": {"plan_submissions": 2, "review_pairs": 1},
           "link_flags": {"linking_enabled": True, "planning_only": False,
                          "approved_subplan": False, "linked": True}}
    _parent_state(world, "P", runs=[run])
    world.transcript("C1", [_tool_use(100, "a", "Read"), _tool_use(200, "b", "Edit"),
                            _tool_use(599, "c", "Bash"), _tool_use(601, "d", "Edit"),
                            _tool_use(900, "e", "Read")])
    world.run(include_transcripts=True)
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(1200, 2.0, minutes=20, child="C1")])
    [row] = _report(capsys, "--cost-log", str(costs))["children"]
    assert (row["parent"], row["stage_index"], row["child_session"]) == ("P", 1, "C1")
    assert row["execution_entry"] == entry
    assert row["start_counts"] == {"plan_submissions": 2, "review_pairs": 1}
    assert (row["tool_calls_before_entry"], row["tool_calls_after_entry"]) == (3, 2)
    assert row["cost_before_entry_usd"] == pytest.approx(1.0)
    assert row["cost_after_entry_usd"] == pytest.approx(1.0)
    assert row["link_flags"]["linked"] is True


def test_a_child_without_tool_call_rows_or_cost_row_reports_them_as_unknown_not_zero(
        world, tmp_path, capsys):
    run = {"child_session": "C2", "stage_index": 1, "started": RUN_START, "ended": RUN_START + 60,
           "dispatcher_pid": 1, "execution_entry": at(30),
           "start_counts": {"plan_submissions": 0, "review_pairs": 0}}
    _parent_state(world, "P", runs=[run])
    [row] = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))["children"]
    assert row["tool_calls_before_entry"] is None
    assert row["cost_before_entry_usd"] is None


def test_a_dispatch_made_with_the_switch_off_is_listed_apart_from_the_children(world, tmp_path, capsys):
    off = {"child_session": None, "stage_index": 2, "started": RUN_START, "ended": RUN_START,
           "dispatcher_pid": 1, "link_flags": {"linking_enabled": False, "planning_only": False,
                                               "approved_subplan": False, "linked": False}}
    _parent_state(world, "P", runs=[off])
    out = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))
    assert out["children"] == []
    assert [(r["parent"], r["stage_index"], r["link_flags"]["linking_enabled"])
            for r in out["unlinked_dispatches"]] == [("P", 2, False)]


def _record(stage, *, place, shas=()):
    return {"stage": stage, "building_place": place,
            "reviews": [{"kind": "method", "verdict": "pass", "plan_sha256": s} for s in shas]}


def test_planning_cost_is_attributed_per_stage_by_building_place_and_review_records(
        world, tmp_path, capsys):
    history = [{"event": f"e{i}", "ts": at(i * 60)} for i in range(14)]
    _parent_state(world, "P", history=history, records={
        "0:1": _record(1, place={"session": "P", "pushed": 3, "popped": 6}, shas=["aaa"]),
        "0:2": _record(2, place={"session": "P", "pushed": 8, "popped": 11}, shas=["bbb"])})
    _parent_state(world, "H", history=[{"event": "start", "ts": at(0)}], extra={
        "recursion_depth": 1, "parent_link": {"parent_session": "P", "stage_index": 3}},
        records={"3": _record(3, place={"session": "H"}, shas=["ccc"])})
    in_first, outside, in_second = 4 * 60 + 30, 7 * 60 + 30, 9 * 60 + 30
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(in_first, 0.5, spawner="P"),
        _spawn_row(in_first + 1, 0.2, spawner="P", sha="aaa", kind="thinker"),
        _spawn_row(outside, 0.7, spawner="P"),
        _spawn_row(in_second, 0.3, spawner="P"),
        _spawn_row(in_second + 1, 0.1, spawner="P", sha="bbb", kind="thinker"),
        _spawn_row(in_second + 2, 0.3, spawner="P", sha="bbb", kind="thinker"),
        _spawn_row(2000, 1.5, minutes=10, child="H", spawner="P"),
        _spawn_row(2100, 0.6, spawner="P", sha="ccc", kind="thinker"),
    ])
    planning = {(r["parent"], r["stage_index"]): r
                for r in _report(capsys, "--cost-log", str(costs))["planning"]}
    got = {k: (round(r["building_usd"], 6), round(r["review_usd"], 6)) for k, r in planning.items()}
    assert got == {("P", 1): (0.5, 0.2), ("P", 2): (0.3, 0.4), ("P", 3): (1.5, 0.6)}, (
        f"BEHAVIOUR: planning cost per stage is {got!r}")
    assert planning[("P", 2)]["review_spawns"] == 2
    assert planning[("P", 3)]["building_session"] == "H"


def test_the_view_prints_a_text_form_too(world, tmp_path, capsys):
    run = {"child_session": "C1", "stage_index": 1, "started": RUN_START, "ended": RUN_START + 60,
           "dispatcher_pid": 1, "execution_entry": at(30),
           "start_counts": {"plan_submissions": 1, "review_pairs": 0}}
    _parent_state(world, "P", runs=[run])
    assert _agent_report().main(["child_start", "--cost-log", str(tmp_path / "none.jsonl")]) == 0
    text = capsys.readouterr().out
    assert "child C1" in text and "stage 1" in text and "plan submissions 1" in text
