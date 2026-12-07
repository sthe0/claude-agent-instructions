"""The child start: when a linked child entered execution, with what link state, and what the
planning before that entry cost.

A dispatch records a run of the child in the parent's `effort_child_runs`. The run carries the
child's execution entry (the timestamp of its first `start_approved` / `next_stage` event), the
link flags at dispatch, and the accepted plan submissions and review pairs the child's history
holds before that entry. A dispatch that leaves no linked child of its own (the contour switch
off, an unlinked spawn, a resumed session an earlier run holds) leaves a kept run marked
`no_linked_child`, closed where it began: it adds no minutes, is never a child's effort, and is
listed apart in the report. `agent-report.py child_start` prints, per child, those records beside
the tool calls (the `tool_use` blocks of the child's transcript, cut at the entry) and the
child's parent-accounting cost prorated by time at the entry, and, per sub-plan record, the
planning cost -- every figure with the budget it measures.

Fixtures are library-written: sessions saved through a `FileStateStore`, dispatches through
`cmd_dispatch` with a fake runner, the report through its `agent-report.py` entry point.
Both sides of each cut -- before and after the entry, kept and listed -- are asserted
separately.
"""
from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest

from agentctl import child_runs, child_start, cli, cli_common, cli_dispatch, effort, effort_segments, state as state_mod
from agentctl.dispatch import RunResult
from agentctl.store import FileStateStore
from lib import config_root
from lib.agent_report import child_start as report
from lib.agent_report.common import parse_ts_utc
from order_agreement_mutants import mutant  # noqa: F401  (autouse: plants ORDER_AGREEMENT_MUTANT)
from telemetry_import_support import world  # noqa: F401  (world: the fixture)
from telemetry_live_support import query
from test_escalation_closure import (  # noqa: F401  (fixtures_dir: the fixture the helpers read)
    CHILD, PARENT, _child, _executing, fixtures_dir, ns,
)

DONE = "COMPLETED: the stage is done\n"
ENTRY_TS = "2026-03-01T10:00:07+00:00"
SCRIPTS = Path(__file__).resolve().parent.parent
RUN_START = 1_767_225_600.0  # 2026-01-01T00:00:00Z


def _history_of(store, session):
    return store.load(session).history


def _dispatch_returning(store, stdout=DONE, *, child=CHILD, **flags):
    stderr = f"spawn-specialist: transcript=/nowhere/projects/{child}.jsonl\n" if child else ""
    runner = lambda argv, cwd=None: RunResult(0, stdout=stdout, stderr=stderr)
    return cli.cmd_dispatch(ns(session=PARENT, budget="medium", complexity="medium",
                               dry_run=False, **flags), store=store, runner=runner)


def _linked_run(store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    _dispatch_returning(store)
    runs = store.load(PARENT).effort_child_runs
    assert len(runs) == 1 and runs[0]["child_session"] == CHILD
    return runs[0]


def _stamp_child(store, events):
    """Give the child's history `events` inserted at the positions (relative to its entry) a
    real run would have left them (the commands that write them need the whole review
    machinery; what they leave in the history is one dated event each)."""
    child = store.load(CHILD)
    entry = next(i for i, e in enumerate(child.history) if e["event"] == "next_stage")
    for position, event in events:
        child.history.insert(entry + position, dict(event))
    store.save(child)


def _never_entered_child(store):
    store.save(state_mod.SessionState(
        session_id=CHILD, task_id="t", recursion_depth=1,
        parent_link={"parent_session": PARENT, "stage_index": 1,
                     "created_at": "2026-01-01T00:00:00+00:00"},
        history=[{"event": "start", "ts": ENTRY_TS}]))


# --- the record a dispatch leaves ----------------------------------------------------------------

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
    assert not child_start.is_kept_run(run)


def test_a_child_that_never_entered_execution_has_no_entry_and_its_runs_flag_says_so(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _never_entered_child(store)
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


def test_a_refused_submission_and_a_review_that_is_no_pair_are_not_counted(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    accepted = {"event": "submit_plan", "plan": "p", "verified": True, "ts": ENTRY_TS}
    refused = {"event": "submit_plan", "plan": "p", "verified": False, "ts": ENTRY_TS}
    whole = {"event": "plan_review", "scope": "whole", "ts": ENTRY_TS}
    pair = {"event": "plan_review", "scope": "topo:1->2", "ts": ENTRY_TS}
    _stamp_child(store, [(0, accepted), (0, refused), (0, refused), (0, whole), (0, pair)])
    _dispatch_returning(store)
    counts = store.load(PARENT).effort_child_runs[0]["start_counts"]
    assert counts["review_pairs"] == 1, f"BEHAVIOUR: a whole-plan review counted as a pair ({counts!r})"
    child = store.load(CHILD)
    entry = next(i for i, e in enumerate(child.history) if e["event"] == "next_stage")
    held = sum(e["event"] == "submit_plan" and e.get("verified") is not False for e in child.history[:entry])
    assert held >= 1 and counts["plan_submissions"] == held, (
        f"BEHAVIOUR: submissions counted {counts['plan_submissions']}, accepted ones are {held}")


# --- a dispatch that leaves no linked child: kept, marked, never a child's effort ------------------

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
    assert child_start.is_kept_run(off)
    assert store.load(PARENT).effort_actuals.get(effort.ACTUAL_MINUTES_KEY) == minutes_before
    later = dt.datetime.now().timestamp() + 600
    parent = store.load(PARENT)
    with_off = effort.child_run_minutes(parent, later)
    parent.effort_child_runs = [r for r in parent.effort_child_runs if r is not parent.effort_child_runs[1]]
    assert with_off == pytest.approx(effort.child_run_minutes(parent, later))


def test_a_linked_dispatch_whose_spawn_made_no_child_is_kept_marked_with_its_gap_booked(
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
    [kept] = after.effort_child_runs
    assert child_start.is_kept_run(kept), f"BEHAVIOUR: the run left is {kept!r}"
    assert kept["child_session"] is None and kept["ended"] == kept["started"]
    assert kept["link_flags"]["linked"] is False and kept["link_flags"]["linking_enabled"] is True
    assert after.effort_actuals[effort.ACTUAL_MINUTES_KEY] == pytest.approx(4.0)


def test_a_dispatch_resuming_a_session_an_earlier_run_holds_refreshes_that_runs_start_record(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    _never_entered_child(store)
    _dispatch_returning(store)
    first = store.load(PARENT).effort_child_runs[0]
    assert first["child_session"] == CHILD and first["execution_entry"] is None
    child = store.load(CHILD)
    child.history.append({"event": "next_stage", "ts": ENTRY_TS})
    store.save(child)

    _dispatch_returning(store)
    first, second = store.load(PARENT).effort_child_runs
    assert first["execution_entry"] == ENTRY_TS, (
        f"BEHAVIOUR: the first run's entry after the resume is {first['execution_entry']!r}")
    assert second["child_session"] is None and second["resumed_child"] == CHILD
    assert child_start.is_kept_run(second) and second["ended"] == second["started"]
    assert not child_start.is_kept_run(first)


def test_the_kept_run_is_never_booked_as_a_linked_childs_effort(
        store, fixtures_dir, tmp_path, monkeypatch):
    _executing(store, PARENT, fixtures_dir)
    base = dt.datetime.now().timestamp()
    linked = {"child_session": CHILD, "stage_index": 1, "started": base, "ended": base + 120,
              "dispatcher_pid": 1, "link_flags": {"linked": True}}
    kept = {"child_session": None, "stage_index": 1, "started": base + 60, "ended": base + 60,
            "dispatcher_pid": 1, "link_flags": {"linked": False}}
    child_start.kept_run(kept)
    parent = store.load(PARENT)
    parent.effort_child_runs = [copy.deepcopy(linked)]
    alone = copy.deepcopy(parent)
    parent.effort_child_runs = [copy.deepcopy(linked), copy.deepcopy(kept)]
    now = base + 600

    assert effort.child_run_minutes(parent, now) == pytest.approx(effort.child_run_minutes(alone, now))
    assert effort.child_run_minutes(parent, now) == pytest.approx(2.0)

    effort.book_child_runs(parent, now)
    effort.book_child_runs(alone, now)
    assert parent.effort_segments.get("child_minutes_booked") == pytest.approx(
        alone.effort_segments.get("child_minutes_booked"))

    runs = copy.deepcopy(parent.effort_child_runs)
    child_runs.close_dead_runs(runs, store.root, PARENT, alive=lambda pid: False)
    assert runs == parent.effort_child_runs, "BEHAVIOUR: closing dead runs touched a run"
    assert child_runs.gap_loss_min([], kept) == 0.0


BASE = 1_800_000_000.0


def _linked_at(start, end, child="c1"):
    return {"child_session": child, "stage_index": 1, "started": BASE + start, "ended": BASE + end,
            "dispatcher_pid": 1, "link_flags": {"linked": True}}


def _kept_at(offset):
    run = {"child_session": None, "stage_index": 1, "started": BASE + offset, "ended": BASE + offset,
           "dispatcher_pid": 1, "link_flags": {"linked": False}}
    child_start.kept_run(run)
    return run


def _ledgered(runs):
    """A parent whose ledger holds one open arming; `_boundary` closes it and opens the next."""
    state = state_mod.SessionState(session_id=PARENT, task_id="t", recursion_depth=0,
                                   effort_child_runs=list(runs))
    state.effort_segments["session_floor"] = BASE - 1000
    effort_segments.open_arming(state.effort_segments, effort_segments.stage_segment("s1"), None,
                                effort_segments.SOURCE_UNBUDGETED, BASE - 1000, "test")
    return state


def _boundary(state, at):
    ledger = state.effort_segments
    effort_segments.close_arming(ledger, ledger["armings"][-1]["arming_id"], "test", BASE + at, 5.0)
    effort_segments.open_arming(ledger, effort_segments.stage_segment("s2"), None,
                                effort_segments.SOURCE_UNBUDGETED, BASE + at, "test")


def _arming_minutes(state):
    return [a["booked"]["minutes"] for a in state.effort_segments["armings"]]


def _book_route(kept=()):
    """A booked linked run [0, 100], the kept runs, a prompt at 250 that books nothing, the
    arming boundary at 250, a linked run [300, 400] in the new arming, its booking. Returns the
    parent, the booked minutes per arming and the mark after each of the three bookings."""
    state = _ledgered([_linked_at(0, 100)])
    marks = []
    effort.book_child_runs(state, BASE + 110)
    marks.append(state.effort_segments["child_mark"])
    state.effort_child_runs.extend(copy.deepcopy(list(kept)))
    effort.book_child_runs(state, BASE + 250)
    marks.append(state.effort_segments["child_mark"])
    _boundary(state, 250)
    state.effort_child_runs.append(_linked_at(300, 400, "c2"))
    effort.book_child_runs(state, BASE + 410)
    marks.append(state.effort_segments["child_mark"])
    return state, _arming_minutes(state), marks


def test_a_kept_run_between_two_linked_runs_moves_no_minute_across_the_arming_boundary():
    _, alone, alone_marks = _book_route()
    state, with_kept, marks = _book_route([_kept_at(200)])
    assert alone == pytest.approx([100 / 60, 100 / 60]), f"BEHAVIOUR: the route books {alone!r}"
    assert with_kept == pytest.approx(alone), (
        f"BEHAVIOUR: a kept run at 200 moved booked minutes between armings ({with_kept!r} against {alone!r})")
    assert marks == alone_marks, f"BEHAVIOUR: the booking mark moved with a kept run ({marks!r})"
    assert state.effort_segments["child_minutes_booked"] == pytest.approx(200 / 60)


def test_kept_runs_of_every_kind_leave_the_mark_and_both_armings_as_they_were():
    _, alone, alone_marks = _book_route()
    several = [_kept_at(150), _kept_at(200), _kept_at(240), _kept_at(260)]
    for kept in ([_kept_at(260)], several):
        _, booked, marks = _book_route(kept)
        assert booked == pytest.approx(alone) and marks == alone_marks, (
            f"BEHAVIOUR: kept runs at {[k['started'] - BASE for k in kept]} gave {booked!r}, marks {marks!r}")


def _real_dispatch_kept_run(store, fixtures_dir, tmp_path, monkeypatch, route):
    """The kept run a real dispatch leaves: a resumed child session, or a switched-off dispatch."""
    _executing(store, PARENT, fixtures_dir)
    if route == "resumed":
        _never_entered_child(store)
        _dispatch_returning(store)
        _dispatch_returning(store)
    else:
        _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
        monkeypatch.setattr("agentctl.config.child_contour_linking_enabled", lambda *a, **k: False)
        _dispatch_returning(store, child=None)
    runs = store.load(PARENT).effort_child_runs
    kept = [r for r in runs if child_start.is_kept_run(r)]
    assert len(runs) == 2 and len(kept) == 1, f"BEHAVIOUR: {route} left runs {runs!r}"
    return kept[0]


@pytest.mark.parametrize("route", ["resumed", "switched-off"])
def test_the_kept_run_a_real_dispatch_leaves_moves_no_minute_across_the_arming_boundary(
        store, fixtures_dir, tmp_path, monkeypatch, route):
    kept = _real_dispatch_kept_run(store, fixtures_dir, tmp_path, monkeypatch, route)
    kept["started"] = kept["ended"] = BASE + 200
    _, alone, _ = _book_route()
    _, booked, _ = _book_route([kept])
    assert booked == pytest.approx(alone), (
        f"BEHAVIOUR: the kept run of a {route} dispatch moved booked minutes ({booked!r} against {alone!r})")


def test_a_prompt_between_the_kept_run_and_the_next_linked_run_books_as_without_the_kept_run(
        store, fixtures_dir, tmp_path, monkeypatch):
    def world(kept):
        state = _ledgered([_linked_at(0, 100)])
        effort.book_child_runs(state, BASE + 110)
        state.effort_child_runs.extend(copy.deepcopy(kept))
        state.last_user_prompt_ts = BASE + 120
        cli_common._stamp_loaded(state, store, PARENT, BASE + 250)
        _boundary(state, 250)
        state.effort_child_runs.append(_linked_at(300, 400, "c2"))
        effort.book_child_runs(state, BASE + 410)
        return state

    alone, with_kept = world([]), world([_kept_at(200)])
    assert _arming_minutes(with_kept) == pytest.approx(_arming_minutes(alone))
    assert with_kept.effort_segments["child_mark"] == alone.effort_segments["child_mark"]


# --- the report ---------------------------------------------------------------------------------

def _agent_report():
    spec = importlib.util.spec_from_file_location("agent_report_cli", SCRIPTS / "agent-report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(capsys, *args):
    assert _agent_report().main(["child_start", "--format", "json", *args]) == 0
    return json.loads(capsys.readouterr().out)


def _iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat(timespec="seconds")


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _spawn_row(seconds, cost, *, minutes=1, stage=1, child=None, spawner=None, sha=None, kind="developer"):
    return {"ts": _iso(RUN_START + seconds), "event": "spawn", "kind": kind, "cost_usd": cost,
            "duration_ms": minutes * 60_000, "stage_index": stage, "plan_path": "plan.toml",
            "child_session_id": child, "spawner_session": spawner, "plan_sha256": sha}


def _tool_use(epoch, call_id, tool="Read"):
    return {"type": "assistant", "timestamp": _iso(epoch),
            "message": {"id": f"m-{call_id}", "content": [
                {"type": "tool_use", "id": call_id, "name": tool, "input": {}}]}}


def _save(world, session, *, runs=(), records=None, history=None, parent=None, depth=0):
    fields = {"parent_link": parent} if parent else {}
    FileStateStore(world.state_dir).save(state_mod.SessionState(
        session_id=session, task_id="t", recursion_depth=depth, history=history or [],
        effort_child_runs=list(runs), sub_plan_records=records or {}, **fields))


def _stamped(seconds_apart, count):
    return [{"event": f"e{i}", "ts": _iso(RUN_START + i * seconds_apart)} for i in range(count)]


FLAGS = {"linking_enabled": True, "planning_only": False, "approved_subplan": False, "linked": True}


def _run(child, entry, *, flags=None, stage=1, counts=None):
    return {"child_session": child, "stage_index": stage, "started": RUN_START,
            "ended": RUN_START + 1200, "dispatcher_pid": 1, "execution_entry": entry,
            "start_counts": counts or {"plan_submissions": 0, "review_pairs": 0},
            "link_flags": dict(flags or FLAGS)}


def test_the_child_start_view_prints_a_childs_counts_tool_calls_and_cost_cut_at_the_entry(
        world, tmp_path, capsys):
    entry = _iso(RUN_START + 600)
    _save(world, "P", runs=[_run("C1", entry, counts={"plan_submissions": 2, "review_pairs": 1})])
    world.transcript("C1", [_tool_use(RUN_START + 100, "a"), _tool_use(RUN_START + 200, "b", "Edit"),
                            _tool_use(RUN_START + 599, "c", "Bash"), _tool_use(RUN_START + 601, "d", "Edit"),
                            _tool_use(RUN_START + 900, "e")])
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(1200, 2.0, minutes=20, child="C1")])
    [row] = _report(capsys, "--cost-log", str(costs))["children"]
    assert (row["parent"], row["stage_index"], row["child_session"]) == ("P", 1, "C1")
    assert row["execution_entry"] == entry
    assert row["start_counts"] == {"plan_submissions": 2, "review_pairs": 1}
    assert (row["tool_calls_before_entry"], row["tool_calls_after_entry"]) == (3, 2)
    assert row["cost_before_entry_usd"] == pytest.approx(1.0)
    assert row["cost_after_entry_usd"] == pytest.approx(1.0)
    assert row["cost_split"] == "prorated_by_time"
    assert row["link_flags"]["linked"] is True


def test_a_childs_tool_calls_are_counted_although_the_session_has_live_events(
        world, tmp_path, capsys):
    entry = _iso(RUN_START + 300)
    _save(world, "P", runs=[_run("C1", entry)])
    world.live_event("C1", "prompt", "k-1", {})
    world.transcript("C1", [_tool_use(RUN_START + 10, "a"), _tool_use(RUN_START + 20, "a"),
                            _tool_use(RUN_START + 400, "b")])
    [row] = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))["children"]
    assert (row["tool_calls_before_entry"], row["tool_calls_after_entry"]) == (1, 1), (
        f"BEHAVIOUR: a live child's tool calls are {row['tool_calls_before_entry']!r} / "
        f"{row['tool_calls_after_entry']!r}; a block id seen twice counts once")


def test_the_importer_writes_no_tool_call_rows(world):
    world.transcript("C", [_tool_use(RUN_START + 1, "a"), _tool_use(RUN_START + 2, "b", "Bash")])
    world.run(include_transcripts=True)
    rows = query("SELECT COUNT(*) FROM events WHERE kind = 'tool_call'")
    assert rows[0][0] == 0, f"BEHAVIOUR: the importer wrote {rows[0][0]} tool_call rows"


def test_a_child_without_a_transcript_or_cost_row_reports_them_as_unknown_not_zero(
        world, tmp_path, capsys):
    _save(world, "P", runs=[_run("C2", _iso(RUN_START + 30))])
    [row] = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))["children"]
    assert row["tool_calls_before_entry"] is None
    assert row["cost_before_entry_usd"] is None


def test_each_child_is_listed_once_and_a_resume_is_listed_apart(world, tmp_path, capsys):
    resumed = {"child_session": None, "stage_index": 1, "started": RUN_START + 5000,
               "ended": RUN_START + 5000, "dispatcher_pid": 1, "no_linked_child": True,
               "resumed_child": "C1", "link_flags": dict(FLAGS, linked=False)}
    off = {"child_session": None, "stage_index": 2, "started": RUN_START, "ended": RUN_START,
           "dispatcher_pid": 1, "no_linked_child": True,
           "link_flags": dict(FLAGS, linking_enabled=False, linked=False)}
    unlinked = dict(off, stage_index=3, link_flags=dict(FLAGS, linked=False))
    in_flight = {"child_session": None, "stage_index": 4, "started": RUN_START, "ended": None,
                 "dispatcher_pid": 1}
    _save(world, "P", runs=[_run("C1", _iso(RUN_START + 30)), resumed, off, unlinked, in_flight])
    out = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))
    assert [c["child_session"] for c in out["children"]] == ["C1"]
    assert out["children"][0]["later_dispatches"] == 1
    assert [(u["stage_index"], u["reason"], u["resumed_child"]) for u in out["unlinked_dispatches"]] == [
        (1, "resumed_child", "C1"), (2, "contour_switch_off", None), (3, "no_linked_child", None)]
    assert all("cost_usd" not in u and "start_counts" not in u for u in out["unlinked_dispatches"])


def test_a_real_dispatch_and_a_resume_read_back_as_one_child_and_one_kept_run(
        store, fixtures_dir, tmp_path, monkeypatch, capsys):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(config_root, "agentctl_state_dir", lambda: store.root)
    monkeypatch.setattr(config_root, "iter_transcripts",
                        lambda pattern="*/*.jsonl": sorted(projects.glob(pattern)))
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    _dispatch_returning(store)
    entry_ts = next(e["ts"] for e in _history_of(store, CHILD) if e["event"] == "next_stage")
    entry = parse_ts_utc(entry_ts).timestamp()
    (projects / "p").mkdir()
    _write(projects / "p" / f"{CHILD}.jsonl", [_tool_use(entry - 5, "a"), _tool_use(entry - 1, "b"),
                                              _tool_use(entry + 5, "c")])
    ended = entry + 10
    row = _spawn_row(0, 2.0, minutes=0, child=CHILD)
    row["ts"], row["duration_ms"] = _iso(ended), 20_000
    costs = _write(tmp_path / "costs.jsonl", [row])
    _dispatch_returning(store)

    out = _report(capsys, "--cost-log", str(costs))
    [child] = out["children"]
    assert child["child_session"] == CHILD and child["execution_entry"] == entry_ts
    assert (child["tool_calls_before_entry"], child["tool_calls_after_entry"]) == (2, 1)
    assert child["cost_before_entry_usd"] == pytest.approx(1.0, abs=0.06)
    assert child["later_dispatches"] == 1
    [kept] = out["unlinked_dispatches"]
    assert kept["reason"] == "resumed_child" and kept["resumed_child"] == CHILD


def test_a_dispatch_made_with_the_switch_off_is_listed_apart_from_the_children(world, tmp_path, capsys):
    off = {"child_session": None, "stage_index": 2, "started": RUN_START, "ended": RUN_START,
           "dispatcher_pid": 1, "no_linked_child": True,
           "link_flags": {"linking_enabled": False, "planning_only": False,
                          "approved_subplan": False, "linked": False}}
    _save(world, "P", runs=[off])
    out = _report(capsys, "--cost-log", str(tmp_path / "none.jsonl"))
    assert out["children"] == []
    assert [(r["parent"], r["stage_index"], r["link_flags"]["linking_enabled"], r["reason"])
            for r in out["unlinked_dispatches"]] == [("P", 2, False, "contour_switch_off")]


# --- the budget every figure measures -----------------------------------------------------------

def test_the_budget_labels_follow_where_the_ledger_books_a_spawn_row():
    ledger = {"session_floor": 0.0}
    planning = effort_segments.open_arming(ledger, effort_segments.PLANNING, None, "test", 100.0, "t")
    effort_segments.close_arming(ledger, planning["arming_id"], effort_segments.ACT_DISPATCH, 200.0, 5.0)
    stage = effort_segments.open_arming(ledger, f"{effort_segments.STAGE_PREFIX}u1", None, "test", 200.0, "t")
    in_planning = effort_segments.book(ledger, 150.0, 2.0, 0.0, "spawn")
    in_stage = effort_segments.book(ledger, 250.0, 3.0, 0.0, "spawn")
    assert in_planning["segment"] == effort_segments.PLANNING and in_planning["booked"]["usd"] == 2.0
    assert in_stage["segment"].startswith(effort_segments.STAGE_PREFIX) and in_stage["booked"]["usd"] == 3.0
    assert stage["booked"]["usd"] == 3.0, "the whole row lands in one arming; the entry splits nothing"
    assert effort_segments.PLANNING in report.BUDGET_PLANNING
    assert "stage" in report.BUDGET_STAGE


def test_every_figure_carries_its_budget_in_both_forms(world, tmp_path, capsys):
    _save(world, "P", runs=[
        _run("C1", _iso(RUN_START + 30)),
        _run("C2", _iso(RUN_START + 30), flags=dict(FLAGS, planning_only=True), stage=2)],
        history=_stamped(60, 8), records={"0:1": {"stage": 1, "building_place": {
            "session": "P", "pushed": 1, "popped": 3}, "reviews": []}})
    costs = str(tmp_path / "none.jsonl")
    out = _report(capsys, "--cost-log", costs)
    assert {c["child_session"]: c["budget"] for c in out["children"]} == {
        "C1": report.BUDGET_STAGE, "C2": report.BUDGET_PLANNING}
    assert [p["budget"] for p in out["planning"]] == [report.BUDGET_STAGE]
    assert report.BUDGET_STAGE in out["budgets"]["child"] and report.BUDGET_PLANNING in out["budgets"]["planning"]

    assert _agent_report().main(["child_start", "--cost-log", costs]) == 0
    text = capsys.readouterr().out
    assert f"child C1 [{report.BUDGET_STAGE}]" in text
    assert f"child C2 [{report.BUDGET_PLANNING}]" in text
    assert f"[{report.BUDGET_STAGE}]: building" in text
    assert "prorated by time" in text and "never per run" in text


def test_a_record_built_in_a_pushed_frame_reads_the_stage_budget_one_built_by_a_child_the_planning_budget(
        world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 14), records={
        "0:1": _record(1, place={"session": "P", "pushed": 3, "popped": 6})})
    _save(world, "H", history=[{"event": "start", "ts": _iso(RUN_START)}], depth=1,
          parent={"parent_session": "P", "stage_index": 3},
          records={"3": _record(3, place={"session": "H"})})
    planning = _planning(capsys, str(tmp_path / "none.jsonl"))
    assert {k: r["budget"] for k, r in planning.items()} == {
        ("P", "0:1"): report.BUDGET_STAGE, ("H", "3"): report.BUDGET_PLANNING}, (
        "BEHAVIOUR: a push-subplan frame is pushed while the parent's stage arming is open and "
        "no planning arming opens under a frame, so its spawn rows book to the stage budget")


def test_a_childs_spawn_rows_are_labelled_by_the_run_they_were_booked_under(
        store, fixtures_dir, tmp_path, monkeypatch, capsys):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(config_root, "agentctl_state_dir", lambda: store.root)
    monkeypatch.setattr(config_root, "iter_transcripts",
                        lambda pattern="*/*.jsonl": sorted(projects.glob(pattern)))
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    monkeypatch.setattr(cli_dispatch, "_stage_approval_refusal", lambda *a, **k: None)
    first = _dispatch_returning(store, subplan_only=True)
    second = _dispatch_returning(store)
    parent = store.load(PARENT)
    assert len(parent.effort_child_runs) == 2, f"{first.action}: {first.detail}; {second.action}: {second.detail}"
    planned, resumed = parent.effort_child_runs
    assert planned["link_flags"]["planning_only"] is True and resumed["resumed_child"] == CHILD
    planned["started"], planned["ended"] = RUN_START, RUN_START + 500
    resumed["started"] = resumed["ended"] = RUN_START + 1000
    store.save(parent)
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(100, 2.0, child=CHILD), _spawn_row(1100, 3.0, child=CHILD)])

    out = _report(capsys, "--cost-log", str(costs))
    [child] = out["children"]
    by_budget = {label: round(figures["usd"], 6) for label, figures in child["cost_by_budget"].items()}
    assert by_budget == {report.BUDGET_PLANNING: 2.0, report.BUDGET_STAGE: 3.0}, (
        f"BEHAVIOUR: the child's cost by budget is {by_budget!r}")
    assert child["cost_usd"] == pytest.approx(5.0)
    assert report.BUDGET_PLANNING in child["budget"] and report.BUDGET_STAGE in child["budget"]

    assert _agent_report().main(["child_start", "--cost-log", str(costs)]) == 0
    text = capsys.readouterr().out
    assert f"{report.BUDGET_PLANNING} $2.00" in text and f"{report.BUDGET_STAGE} $3.00" in text


def test_a_childs_rows_of_one_run_carry_the_budget_of_that_run(world, tmp_path, capsys):
    _save(world, "P", runs=[_run("C1", _iso(RUN_START + 30), flags=dict(FLAGS, planning_only=True))])
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(100, 2.0, child="C1")])
    [child] = _report(capsys, "--cost-log", str(costs))["children"]
    assert child["budget"] == report.BUDGET_PLANNING
    assert set(child["cost_by_budget"]) == {report.BUDGET_PLANNING}


def test_an_undecodable_transcript_means_unknown_tool_calls_and_does_not_stop_the_report(
        world, tmp_path, capsys):
    _save(world, "P", runs=[_run("C1", _iso(RUN_START + 30))])
    path = world.transcript("C1", [_tool_use(RUN_START + 10, "a")])
    with path.open("ab") as handle:
        handle.write(b'{"type": "assistant", "text": "\xd0"}\n')
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(100, 2.0, child="C1")])
    [child] = _report(capsys, "--cost-log", str(costs))["children"]
    assert child["tool_calls_before_entry"] is None and child["tool_calls_after_entry"] is None
    assert child["cost_usd"] == pytest.approx(2.0)


# --- planning cost per sub-plan record ----------------------------------------------------------

def _record(stage, *, place, shas=()):
    return {"stage": stage, "building_place": place,
            "reviews": [{"kind": "method", "verdict": "pass", "plan_sha256": s} for s in shas]}


def _planning(capsys, costs):
    return {(r["session"], r["record_key"]): r for r in _report(capsys, "--cost-log", str(costs))["planning"]}


def test_planning_cost_is_attributed_per_record_by_building_place_and_review_records(
        world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 14), records={
        "0:1": _record(1, place={"session": "P", "pushed": 3, "popped": 6}, shas=["aaa"]),
        "0:2": _record(2, place={"session": "P", "pushed": 8, "popped": 11}, shas=["bbb"])})
    _save(world, "H", history=[{"event": "start", "ts": _iso(RUN_START)}], depth=1,
          parent={"parent_session": "P", "stage_index": 3},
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
        _spawn_row(2100, 0.6, spawner="H", sha="ccc", kind="thinker"),
    ])
    planning = _planning(capsys, costs)
    got = {k: (round(r["building_usd"], 6), round(r["review_usd"], 6)) for k, r in planning.items()}
    assert got == {("P", "0:1"): (0.5, 0.2), ("P", "0:2"): (0.3, 0.4), ("H", "3"): (1.5, 0.6)}, (
        f"BEHAVIOUR: planning cost per record is {got!r}")
    assert planning[("P", "0:2")]["review_spawns"] == 2
    assert planning[("H", "3")]["building_session"] == "H"
    assert planning[("H", "3")]["parent_session"] == "P" and planning[("H", "3")]["parent_stage"] == 3


def test_a_nested_frames_record_is_a_row_of_its_own_beside_the_top_level_record_of_that_stage(
        world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 14), records={
        "0:1": _record(1, place={"session": "P", "pushed": 3, "popped": 6}),
        "1:1": _record(1, place={"session": "P", "pushed": 8, "popped": 11})})
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(4 * 60 + 30, 0.5, spawner="P"), _spawn_row(9 * 60 + 30, 0.3, spawner="P")])
    planning = _planning(capsys, costs)
    assert {k: round(r["building_usd"], 6) for k, r in planning.items()} == {
        ("P", "0:1"): 0.5, ("P", "1:1"): 0.3}, f"BEHAVIOUR: rows are {sorted(planning)!r}"
    assert {r["level"] for r in planning.values()} == {0, 1}


def test_a_childs_own_record_and_the_parents_record_of_the_same_stage_are_separate_rows(
        world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 8), records={
        "3": _record(3, place={"session": "P", "pushed": 2, "popped": 5})})
    _save(world, "H", history=[{"event": "start", "ts": _iso(RUN_START)},
                               {"event": "next_stage", "ts": _iso(RUN_START + 2000)}],
          depth=1, parent={"parent_session": "P", "stage_index": 3},
          records={"3": _record(3, place={"session": "H"})})
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(3 * 60, 0.4, spawner="P"),
        _spawn_row(1500, 1.5, child="H", spawner="P"),
        _spawn_row(2500, 9.0, child="H", spawner="P")])
    planning = _planning(capsys, costs)
    assert {k: round(r["building_usd"], 6) for k, r in planning.items()} == {
        ("P", "3"): 0.4, ("H", "3"): 1.5}, (
        f"BEHAVIOUR: the child's building is cut at its entry; rows are "
        f"{ {k: r['building_usd'] for k, r in planning.items()} !r}")


def test_a_reconstruction_record_is_no_sub_plan_and_has_no_row(world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 8), records={
        "reconstruction:2": _record(2, place={"session": "P", "pushed": 2, "popped": 5}, shas=["rrr"])})
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(3 * 60, 0.4, spawner="P"), _spawn_row(3 * 60 + 1, 0.2, spawner="P", sha="rrr")])
    assert _planning(capsys, costs) == {}


def test_a_spawn_row_is_counted_for_one_record_only(world, tmp_path, capsys):
    _save(world, "P", history=_stamped(60, 14), records={
        "0:1": _record(1, place={"session": "P", "pushed": 3, "popped": 11}, shas=["aaa"]),
        "1:1": _record(1, place={"session": "P", "pushed": 5, "popped": 8}, shas=["aaa"])})
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(6 * 60, 0.5, spawner="P"),
        _spawn_row(6 * 60 + 1, 0.2, spawner="P", sha="aaa", kind="thinker")])
    rows = _planning(capsys, costs).values()
    assert sum(r["building_usd"] for r in rows) == pytest.approx(0.5), (
        f"BEHAVIOUR: a building row counted for several records: {[r['building_usd'] for r in rows]!r}")
    assert sum(r["review_usd"] for r in rows) == pytest.approx(0.2)
    assert sum(r["review_spawns"] for r in rows) == 1


def test_a_review_of_the_plan_hash_by_a_session_that_did_not_build_it_is_not_counted(
        world, tmp_path, capsys):
    _save(world, "H", history=[{"event": "start", "ts": _iso(RUN_START)}], depth=1,
          parent={"parent_session": "P", "stage_index": 3},
          records={"3": _record(3, place={"session": "B"}, shas=["ccc"])})
    _save(world, "B", history=[{"event": "start", "ts": _iso(RUN_START)}])
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(100, 0.6, spawner="B", sha="ccc", kind="thinker"),
        _spawn_row(101, 0.2, spawner="H", sha="ccc", kind="thinker"),
        _spawn_row(102, 5.0, spawner="X", sha="ccc", kind="thinker")])
    [row] = _planning(capsys, costs).values()
    assert (round(row["review_usd"], 6), row["review_spawns"]) == (0.8, 2), (
        f"BEHAVIOUR: review of a foreign session counted: {row!r}")


def test_the_view_prints_a_text_form_too(world, tmp_path, capsys):
    _save(world, "P", runs=[_run("C1", _iso(RUN_START + 30), counts={"plan_submissions": 1, "review_pairs": 0})])
    assert _agent_report().main(["child_start", "--cost-log", str(tmp_path / "none.jsonl")]) == 0
    text = capsys.readouterr().out
    assert "child C1" in text and "stage 1" in text and "plan submissions 1" in text


# --- a spawn row is shown once: planning claims it, the child row does not repeat it ---------------

def _child_with_own_record(world):
    _save(world, "P", runs=[_run("H", _iso(RUN_START + 2000))])
    _save(world, "H", history=[{"event": "start", "ts": _iso(RUN_START)},
                               {"event": "next_stage", "ts": _iso(RUN_START + 2000)}],
          depth=1, parent={"parent_session": "P", "stage_index": 1},
          records={"1": _record(1, place={"session": "H"})})


def test_a_row_a_planning_record_claims_is_not_repeated_in_the_childs_cost(world, tmp_path, capsys):
    _child_with_own_record(world)
    costs = _write(tmp_path / "costs.jsonl", [
        _spawn_row(1500, 1.5, child="H", spawner="P"), _spawn_row(2500, 9.0, child="H", spawner="P")])
    out = _report(capsys, "--cost-log", str(costs))
    [planning] = out["planning"]
    [child] = out["children"]
    assert planning["building_usd"] == pytest.approx(1.5)
    assert child["planning_claimed_usd"] == pytest.approx(1.5)
    assert child["cost_usd"] == pytest.approx(9.0), (
        f"BEHAVIOUR: the child row's cost is {child['cost_usd']!r}, the planning row's 1.5 is in it again")
    assert child["cost_before_entry_usd"] == pytest.approx(0.0)
    assert child["cost_after_entry_usd"] == pytest.approx(9.0)

    assert _agent_report().main(["child_start", "--cost-log", str(costs)]) == 0
    text = capsys.readouterr().out
    assert "planning records claim $1.50" in text


def test_a_child_with_every_row_claimed_shows_zero_not_unknown(world, tmp_path, capsys):
    _child_with_own_record(world)
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(1500, 1.5, child="H", spawner="P")])
    [child] = _report(capsys, "--cost-log", str(costs))["children"]
    assert child["cost_usd"] == pytest.approx(0.0) and child["planning_claimed_usd"] == pytest.approx(1.5)
    assert child["cost_before_entry_usd"] == pytest.approx(0.0)


def test_a_child_that_builds_and_executes_in_one_run_shows_the_reverse_case_in_both_forms(
        world, tmp_path, capsys):
    _child_with_own_record(world)
    costs = _write(tmp_path / "costs.jsonl", [_spawn_row(2600, 4.0, minutes=20, child="H", spawner="P")])
    out = _report(capsys, "--cost-log", str(costs))
    [planning] = out["planning"]
    [child] = out["children"]
    assert planning["building_usd"] == pytest.approx(0.0), "the row ends after the entry: no record claims it"
    assert child["planning_claimed_usd"] == pytest.approx(0.0)
    assert child["cost_usd"] == pytest.approx(4.0)
    assert child["cost_before_entry_usd"] > 0.0, "the planning share sits in the prorated before-entry figure"
    assert report.NOTE_ONE_RUN in out["notes"] and report.NOTE_CUTS in out["notes"]

    assert _agent_report().main(["child_start", "--cost-log", str(costs)]) == 0
    text = capsys.readouterr().out
    assert report.NOTE_ONE_RUN in text and report.NOTE_CUTS in text
