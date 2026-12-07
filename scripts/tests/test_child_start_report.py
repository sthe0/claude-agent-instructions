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

Fixtures are library-written: sessions through the engine's verbs on a `FileStateStore`
(`start` ... `push-subplan`, `dispatch` with a fake runner), cost rows through `spawn_cost_entry`,
the report through its `agent-report.py` entry point. No test writes a run, an arming or a cost
row by hand. The sub-plan records of the review-cost and revise tests come from the engine's own
`submit-plan` / `plan-review` / `pop-subplan` verbs; the older building-cost tests
(`_record_places`, `_child_built`) still store a `SubPlanRecord(...).to_dict()` placed where the
engine's history places it.
Both sides of each cut -- before and after the entry, kept and listed, booked here and elsewhere --
are asserted separately.
"""
from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import time
import types
from pathlib import Path

import pytest

from agentctl import (
    child_runs, child_start, cli, cli_common, cli_dispatch, effort, effort_segments, norm_handoff,
    own_contour, state as state_mod, store as store_mod,
)
from agentctl.dispatch import RunResult
from agentctl.state import (
    Actor, Criterion, GateRecord, Means, Node, Outcome, Partition, Stage, StageStatus, Subject,
)
from agentctl.stage_norm import StageNorm
from agentctl import plan_refs, sub_plan
from agentctl.plan import load_plan, review_ids
from agentctl.sub_plan import BuildingPlace, SubPlanRecord
from conftest import STAGE_OBSERVATIONS, spawn_handoff
from lib import config_root
from lib.agent_report import child_start as report
from lib.agent_report.common import parse_ts_utc
from order_agreement_mutants import mutant  # noqa: F401  (autouse: plants ORDER_AGREEMENT_MUTANT)
from telemetry_import_support import world  # noqa: F401  (world: the fixture)
from telemetry_live_support import query
import test_subplan_presentation_dispatch as base
from test_escalation_closure import (  # noqa: F401  (fixtures_dir: the fixture the helpers read)
    CHILD, PARENT, _child, _executing, fixtures_dir, ns,
)
from test_subplan_presentation_dispatch import contour, home_store  # noqa: F401  (fixtures)

DONE = "COMPLETED: the stage is done\n"
ENTRY_TS = "2026-03-01T10:00:07+00:00"
SCRIPTS = Path(__file__).resolve().parent.parent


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


def test_a_dead_dispatchers_zero_length_close_is_no_interval_and_moves_no_booking_window(
        store, fixtures_dir, tmp_path, monkeypatch):
    """The run a real dispatch leaves for a child that never entered execution, closed by
    `close_dead_runs` once its dispatcher is gone, ends where it began and carries no kept mark."""
    _executing(store, PARENT, fixtures_dir)
    _never_entered_child(store)
    _dispatch_returning(store)
    [run] = store.load(PARENT).effort_child_runs
    run["ended"] = None
    child_runs.close_dead_runs([run], store.root, PARENT, alive=lambda pid: False)
    assert run["child_session"] == CHILD and run["ended"] == run["started"]
    assert not child_start.is_kept_run(run), "the route under test is the one with no kept mark"
    assert effort.child_run_intervals([run]) == [], (
        "BEHAVIOUR: a closed run of zero length is an interval")
    run["started"] = run["ended"] = BASE + 200
    _, alone, alone_marks = _book_route()
    _, booked, marks = _book_route([run])
    assert booked == pytest.approx(alone) and marks == alone_marks, (
        f"BEHAVIOUR: the zero-length close moved the booking window ({booked!r} against {alone!r}, "
        f"marks {marks!r})")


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


# --- the report: the world the engine's verbs leave, the cost rows its spawner writes ------------

def _load_spawn():
    spec = importlib.util.spec_from_file_location("spawn_specialist_child_start", SCRIPTS / "spawn-specialist.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SPAWN = _load_spawn()


def _agent_report():
    spec = importlib.util.spec_from_file_location("agent_report_cli", SCRIPTS / "agent-report.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(capsys, *args):
    assert _agent_report().main(["child_start", "--format", "json", *args]) == 0
    return json.loads(capsys.readouterr().out)


def _text(capsys, *args):
    assert _agent_report().main(["child_start", *args]) == 0
    return capsys.readouterr().out


def _iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat()


def _tool_use(epoch, call_id, tool="Read"):
    return {"type": "assistant", "timestamp": _iso(epoch),
            "message": {"id": f"m-{call_id}", "content": [
                {"type": "tool_use", "id": call_id, "name": tool, "input": {}}]}}


def _write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


class Log:
    """The spawn-cost log. Each row is the one `spawn_cost_entry` builds for the spawn's argv and
    is written at the real clock (or at `at`, epoch seconds). Row k costs 2**k thousandths of a
    USD (small enough to stay under every effort budget), so the sum a ledger booked in one
    arming names the rows it took in."""

    UNIT = 0.001

    def __init__(self, path):
        self.path, self.usd = path, {}

    def add(self, name, session, plan, *, kind="developer", child=None, review=False, pair=None,
            sha=None, minutes=1, at=None, stage=1):
        usd = self.UNIT * 2 ** len(self.usd)
        argv = ["--kind", kind, "--plan", str(plan), "--done-criterion", "x", "--criterion-type",
                "measurable", "--complexity", "medium", "--effort", "medium", "--stage-index", str(stage)]
        argv += ["--session", session] if session else []
        argv += ["--plan-review"] if review else []
        row = SPAWN.spawn_cost_entry(
            SPAWN.build_parser().parse_args(argv),
            ts=_iso(at if at is not None else dt.datetime.now().timestamp()), cap="3.00", depth=1,
            cost_usd=usd, duration_ms=minutes * 60_000, marker="COMPLETED", marker_source="child",
            exit_code=0, malformed=False, extraction=None, outcome_class=None, child_session_id=child,
            transcript_path=None, topo_pair=pair, topo_plan_sha256=sha)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        self.usd[name] = usd
        return row

    def rows(self):
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    def named(self, total):
        return {name for name, usd in self.usd.items()
                if round(total / self.UNIT) & round(usd / self.UNIT)}


def _viewing(store, tmp_path, monkeypatch):
    """The report reads the store the verbs wrote and the transcripts under `projects/`."""
    projects = tmp_path / "projects"
    (projects / "p").mkdir(parents=True)
    monkeypatch.setattr(config_root, "agentctl_state_dir", lambda: store.root)
    monkeypatch.setattr(config_root, "iter_transcripts",
                        lambda pattern="*/*.jsonl": sorted(projects.glob(pattern)))
    log = Log(tmp_path / "costs.jsonl")
    log.path.write_text("", encoding="utf-8")
    log.projects = projects / "p"
    return log


@pytest.fixture
def viewing(store, fixtures_dir, tmp_path, monkeypatch):
    return _viewing(store, tmp_path, monkeypatch)


@pytest.fixture
def home_viewing(home_store, tmp_path, monkeypatch):
    """`viewing` over the store of `test_subplan_presentation_dispatch` (its contour and frame
    carrier run in it); the sessions there are `base.PARENT` and `base.CHILD`."""
    monkeypatch.setenv("CLAUDE_PUBLISHED_TEXT_GATE", "0")
    for name in ("AGENTCTL_NORM_HANDOFF", "CLAUDE_CODE_SESSION_ID", "AGENT_RECURSION_DEPTH",
                 own_contour.OWN_SESSION_ENV):
        monkeypatch.delenv(name, raising=False)
    return _viewing(home_store, tmp_path, monkeypatch)


def _plan_file(fixtures_dir, path, tag):
    """A plan of its own bytes (a comment names it), so no two plan files share a digest."""
    path.write_text((fixtures_dir / "plan_two_stage.toml").read_text(encoding="utf-8")
                    + f"\n# {tag}\n", encoding="utf-8")
    return str(path)


def _begin(store, sid):
    cli.cmd_start(ns(session=sid, task="t", goal="g", done_criterion="dc",
                     criterion_type="measurable", recursion_depth=0, host="claude"), store=store)
    cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60,
                        tracker_key=None, architectural=True, external_effect=False,
                        new_dependency=False, public_api_change=False, host="claude"), store=store)
    cli.cmd_plan(ns(session=sid), store=store)


def _submit(store, sid, plan, log=None):
    done = cli.cmd_submit_plan(
        ns(session=sid, plan=plan, cost_log=str(log.path) if log else None), store=store)
    assert done.ok, done.detail
    return store.load(sid).history[-1]["plan_sha256"]


def _execute(store, sid):
    cli.cmd_approve(ns(session=sid, by="user"), store=store)
    cli.cmd_partition(ns(session=sid, m1=False, m2=False, m3=False, m4=False,
                         m3_severe=False, m4_severe=False), store=store)
    done = cli.cmd_next_stage(ns(session=sid), store=store)
    assert done.ok, done.detail


def _executing_on(store, sid, plan, log=None):
    _begin(store, sid)
    digest = _submit(store, sid, plan, log)
    _execute(store, sid)
    return digest


def _push(store, sid, plan):
    pushed = cli.cmd_push_subplan(ns(session=sid, plan=plan, task="svc", originating_stage=1),
                                  store=store)
    assert pushed.ok, pushed.detail


def _resolve_inner_and_pop(store, sid):
    inner = store.load(sid)
    inner.stages = [Stage(
        index=1, title="inner stage", subject=Subject(material="m", result="img"),
        means=Means(means="Edit", method="do"), actor=Actor(executor="in_thread"),
        criterion=Criterion(criterion_type="measurable", done_criterion="done"),
        outcome=Outcome(status=StageStatus.PASSED.value))]
    inner.resolution = GateRecord("resolution", armed=True, passed=True, by="tester")
    inner.node = Node.RESOLVED.value
    inner.partition = Partition(verdict="single")
    inner.current_stage = None
    store.save(inner)
    popped = cli.cmd_pop_subplan(ns(session=sid), store=store)
    assert popped.ok, popped.detail


def _record_places(store, sid, keys):
    """Store the sub-plan records of the frames the history shows (outermost pushed first), each
    as `SubPlanRecord.to_dict()` built where the engine's history places it."""
    state = store.load(sid)
    pushes, stack, spans = [], [], {}
    for index, event in enumerate(state.history):
        if event["event"] == "push_subplan":
            stack.append(index)
        elif event["event"] == "pop_subplan":
            pushed = stack.pop()
            spans[pushed] = index
    for key, pushed in zip(keys, sorted(spans)):
        state.sub_plan_records[key] = SubPlanRecord(
            stage=1, building_place=BuildingPlace(session=sid, pushed=pushed, popped=spans[pushed]),
            reviews=[]).to_dict()
    store.save(state)
    return {key: (pushed, spans[pushed]) for key, pushed in zip(keys, sorted(spans))}


def _closing(store, sid, log, observation=STAGE_OBSERVATIONS[1]):
    done = cli.cmd_record_result(
        ns(session=sid, status="passed", actual="ok", control="reviewed: ok",
           observation=observation, cost_log=str(log.path)), store=store)
    assert done.ok, done.detail


def _label_of(arming):
    segment = arming["segment"]
    base = (report.BUDGET_PLANNING if segment == effort_segments.PLANNING
            else report.BUDGET_STAGE if segment.startswith(effort_segments.STAGE_PREFIX)
            else f"{segment} budget")
    return f"{base}, {arming['budget_source']}"


def _booked_labels(store, log, owner):
    """Row name -> the label of the arming the engine booked it in, read from the ledger of the
    session that booked it (`owner`: row name -> session): the row's bit is in exactly that
    arming's USD."""
    out = {}
    for name, session in owner.items():
        armings = store.load(session).effort_segments["armings"]
        homes = [a for a in armings if name in log.named(a["booked"]["usd"])]
        assert len(homes) == 1, (
            f"the engine booked {name} in {len(homes)} armings of {session}: "
            f"{[(a['segment'], a['booked']) for a in armings]}")
        out[name] = _label_of(homes[0])
    return out


def _labels(log):
    """Row name -> the label the report gives the row."""
    states = report._load_states()
    bookings = report.Bookings(states)
    rows = report._spawn_rows(log.path)
    ids = {round(r["cost_usd"] / log.UNIT): bookings.label(r) for r in rows}
    return {name: ids[round(usd / log.UNIT)] for name, usd in log.usd.items()}


# --- R2: each spawn row is labelled with the arming the engine booked it to --------------------

def _classify_plan(store, sid):
    cli.cmd_classify(ns(session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60,
                        tracker_key=None, architectural=True, external_effect=False,
                        new_dependency=False, public_api_change=False, host="claude"), store=store)
    cli.cmd_plan(ns(session=sid), store=store)


def _frame_world(store, fixtures_dir, tmp_path, log, before_submit=lambda sub: None):
    plan = _plan_file(fixtures_dir, tmp_path / "p.toml", "parent")
    sub = _plan_file(fixtures_dir, tmp_path / "sub.toml", "service")
    _begin(store, PARENT)
    log.add("planning", PARENT, plan)
    _submit(store, PARENT, plan, log)
    _execute(store, PARENT)
    log.add("stage", PARENT, plan)
    time.sleep(1.1)  # history stamps are whole seconds: a row before the push must not floor into the window
    _push(store, PARENT, sub)
    log.add("frame_build", PARENT, sub)
    _classify_plan(store, PARENT)
    log.add("frame_review", PARENT, sub, kind="thinker", review=True)
    before_submit(sub)
    digest = _submit(store, PARENT, sub, log)
    _resolve_inner_and_pop(store, PARENT)
    _record_places(store, PARENT, ["0:1"])
    cli.cmd_next_stage(ns(session=PARENT), store=store)
    time.sleep(2.1)  # the replayed frame window ends one second after the pop
    log.add("closing", PARENT, plan, stage=2)
    _closing(store, PARENT, log)
    return plan, sub, digest


def test_every_spawn_row_is_labelled_by_the_arming_the_engine_booked_it_in(
        store, fixtures_dir, tmp_path, viewing):
    log = viewing
    _frame_world(store, fixtures_dir, tmp_path, log)
    owner = {name: PARENT for name in log.usd}
    booked = _booked_labels(store, log, owner)
    assert len(set(booked.values())) >= 2, (
        f"the route must book rows under two budgets or the label proves nothing: {booked!r}")
    assert _labels(log) == booked, "BEHAVIOUR: a row's label is not that of the arming that booked it"
    assert booked["frame_build"].endswith(effort_segments.SOURCE_FALLBACK_CAPPED) and "stage" in booked["frame_build"], (
        f"a frame's rows book to the parent stage's arming, its budget unfolded to the capped planning fallback: {booked!r}")
    armings = store.load(PARENT).effort_segments["armings"]
    assert [a["segment"] for a in armings].count(effort_segments.PLANNING) == 1, (
        f"no second planning arming opens while a frame is on the stack: {[a['segment'] for a in armings]!r}")


def _linked_child(store, fixtures_dir, tmp_path, monkeypatch, log, plan, *, sid=CHILD, stage=1):
    """A child linked to the parent's stage `stage` by the spawn handoff a real spawn exports,
    begun on its own plan file and submitted against the log."""
    norm = StageNorm.from_stage(store.load(PARENT).stage(stage))
    record = norm_handoff.build_record(
        parent_session=PARENT, stage_index=stage, kind="developer", norm=norm, grants=[],
        depth=1, parent_lineage=None)
    monkeypatch.setenv(norm_handoff.NORM_HANDOFF_ENV, spawn_handoff(store.root, record, sid))
    _begin(store, sid)
    monkeypatch.delenv(norm_handoff.NORM_HANDOFF_ENV)
    assert store.load(sid).parent_link, "the child is not linked to the parent"


def _parent_executing(store, fixtures_dir, tmp_path, log):
    plan = _plan_file(fixtures_dir, tmp_path / "p.toml", "parent")
    _begin(store, PARENT)
    log.add("planning", PARENT, plan)
    _submit(store, PARENT, plan, log)
    _execute(store, PARENT)
    return plan


def test_a_parent_spawned_review_of_a_childs_plan_file_is_labelled_by_the_childs_ledger(
        store, fixtures_dir, tmp_path, monkeypatch, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    cplan = _plan_file(fixtures_dir, tmp_path / "c.toml", "child")
    _linked_child(store, fixtures_dir, tmp_path, monkeypatch, log, cplan)
    log.add("parent_review_of_child_plan", PARENT, cplan, kind="thinker", review=True)
    log.add("parent_own", PARENT, plan)
    log.add("child_own", CHILD, cplan)
    _submit(store, CHILD, cplan, log)
    _execute(store, CHILD)
    log.add("child_later", CHILD, cplan)
    _closing(store, CHILD, log, STAGE_OBSERVATIONS[0])
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])

    owner = {"planning": PARENT, "parent_own": PARENT, "parent_review_of_child_plan": CHILD,
             "child_own": CHILD, "child_later": CHILD}
    booked = _booked_labels(store, log, owner)
    assert booked["parent_review_of_child_plan"] == _label_of(
        store.load(CHILD).effort_segments["armings"][0]), "the fixture must book it in the child's planning"
    assert booked["parent_review_of_child_plan"] != booked["parent_own"], (
        f"the row must be one the parent's own label would get wrong: {booked!r}")
    parents_ledger = store.load(PARENT).effort_segments
    for row in report._spawn_rows(log.path):
        name = next(n for n, usd in log.usd.items() if round(usd / log.UNIT) == round(row["cost_usd"] / log.UNIT))
        if name == "child_own":
            rolled_up = _label_of(effort_segments.booking_owner(parents_ledger, effort.row_written_at(row))[0])
            assert rolled_up != booked[name], (
                f"the fixture: the parent's roll-up would label {name} differently from the child's own record")
    assert _labels(log) == {**booked, **{n: v for n, v in _labels(log).items() if n not in owner}}, (
        "BEHAVIOUR: a row is not labelled by the ledger of the session that booked it")


def test_a_review_of_a_copy_at_an_unmatched_path_is_not_booked_and_its_path_spelling_matters(
        store, fixtures_dir, tmp_path, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    (tmp_path / "x").mkdir()
    spelled = str(tmp_path) + "/x/../p.toml"
    copy_path = tmp_path / "copy.toml"
    copy_path.write_text(Path(plan).read_text(encoding="utf-8"), encoding="utf-8")
    log.add("copy_review", PARENT, copy_path, kind="thinker", review=True)
    log.add("spelled_review", PARENT, spelled, kind="thinker", review=True)
    log.add("exact_review", PARENT, plan, kind="thinker", review=True)
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])

    booked = {n: [a for a in store.load(PARENT).effort_segments["armings"]
                  if n in log.named(a["booked"]["usd"])] for n in ("copy_review", "spelled_review", "exact_review")}
    assert [len(v) for v in booked.values()] == [0, 0, 1], (
        f"the engine ties a row to a plan by the path's exact text: {booked!r}")
    labels = _labels(log)
    assert labels["copy_review"] == labels["spelled_review"] == report.BUDGET_NOT_BOOKED
    assert labels["exact_review"] != report.BUDGET_NOT_BOOKED


def test_a_row_no_sessions_file_names_rolls_up_to_the_spawners_nearest_ancestor(
        store, fixtures_dir, tmp_path, monkeypatch, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    _linked_child(store, fixtures_dir, tmp_path, monkeypatch, log,
                  _plan_file(fixtures_dir, tmp_path / "c.toml", "child"))
    stray = tmp_path / "stray.toml"
    stray.write_text(Path(plan).read_text(encoding="utf-8"), encoding="utf-8")
    log.add("stray_child_row", CHILD, stray)
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])

    booked = _booked_labels(store, log, {"stray_child_row": PARENT})
    label = _labels(log)["stray_child_row"]
    assert label != report.BUDGET_NOT_BOOKED and label == booked["stray_child_row"], (
        "BEHAVIOUR: a descendant's row no plan file names is not labelled by its nearest ancestor's "
        f"booking ({label!r} against {booked!r})")


def test_a_reconstruction_a_child_states_is_no_planning_record(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    _executing(store, PARENT, fixtures_dir)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    stated = cli.cmd_plan(ns(session=CHILD, reconstruction="the order, as understood"), store=store)
    assert stated.ok, stated.detail
    assert sub_plan.reconstruction_key(1) in store.load(CHILD).sub_plan_records, (
        "the fixture: the engine stored the reconstruction beside the stage's record")
    payload = _payload(capsys, log)
    assert [p for p in payload["planning"] if str(p["record_key"]).startswith("reconstruction:")] == [], (
        "BEHAVIOUR: a stated reconstruction is shown as a sub-plan record")


def test_two_sessions_on_one_plan_file_are_told_apart_by_the_spawner_else_the_latest_floor(
        store, fixtures_dir, tmp_path, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    restarted = "restarted-session"
    _begin(store, restarted)
    log.add("by_first", PARENT, plan)
    log.add("by_second", restarted, plan)
    log.add("no_spawner", None, plan)
    _submit(store, restarted, plan, log)
    _execute(store, restarted)
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])
    _closing(store, restarted, log, STAGE_OBSERVATIONS[0])

    first, second = (store.load(s).effort_segments["armings"] for s in (PARENT, restarted))
    in_first = {n: [a for a in first if n in log.named(a["booked"]["usd"])] for n in log.usd}
    in_second = {n: [a for a in second if n in log.named(a["booked"]["usd"])] for n in log.usd}
    assert in_first["no_spawner"] and in_second["no_spawner"], (
        "a row with no spawner is booked by every session on the file")
    labels = _labels(log)
    assert labels["by_first"] == _label_of(in_first["by_first"][0])
    assert labels["by_second"] == _label_of(in_second["by_second"][0])
    assert labels["no_spawner"] == _label_of(in_second["no_spawner"][0]), (
        "BEHAVIOUR: a row with no spawner is not labelled by the session whose ledger began latest")
    assert _label_of(in_first["by_first"][0]) != _label_of(in_second["by_second"][0]), (
        "the fixture must put the two sessions in different budgets")


# --- C3: the review cost of a sub-plan is every reviewer spawn of it, tied by plan version -----------

def _payload(capsys, log):
    return _report(capsys, "--cost-log", str(log.path))


def _record_row(payload, key, session=PARENT):
    [row] = [p for p in payload["planning"] if p["session"] == session and p["record_key"] == key]
    return row


def test_the_review_cost_of_a_sub_plan_is_every_reviewer_spawn_tied_by_plan_version_whatever_its_path_or_spawner(
        store, fixtures_dir, tmp_path, capsys, viewing):
    log = viewing
    state = {}

    def reviews(sub):
        sub = Path(sub)
        (tmp_path / "x").mkdir()
        copy_path = tmp_path / "copy.toml"
        copy_path.write_text(sub.read_text(encoding="utf-8"), encoding="utf-8")
        other = tmp_path / "other.toml"
        other.write_text(sub.read_text(encoding="utf-8") + "# a version the history does not hold\n",
                         encoding="utf-8")
        state["digest"] = SPAWN.plan_file_digest(str(sub))
        log.add("rev_whole", "other-session", sub, kind="thinker", review=True)
        log.add("rev_pair", PARENT, sub, kind="thinker", pair="1-2", sha=state["digest"])
        log.add("rev_copy", PARENT, copy_path, kind="thinker", review=True)
        log.add("rev_spelled", PARENT, str(tmp_path) + "/x/../sub.toml", kind="thinker", review=True)
        log.add("rev_unrecorded_bytes", PARENT, other, kind="thinker", review=True)
        log.add("dev_of_another_session", "other-session", sub)

    _plan, _sub, digest = _frame_world(store, fixtures_dir, tmp_path, log, before_submit=reviews)
    assert state["digest"] == digest, "the spawn's digest is not the digest the plan history recorded"
    for row in log.rows():
        if row.get("plan_review") or row.get("review_pair"):
            assert row["plan_sha256"] in {digest, SPAWN.plan_file_digest(str(tmp_path / "other.toml"))}

    row = _record_row(_payload(capsys, log), "0:1")
    tied = ["frame_review", "rev_whole", "rev_pair", "rev_copy", "rev_spelled"]
    assert row["review_spawns"] == len(tied) and row["review_usd"] == pytest.approx(
        sum(log.usd[n] for n in tied)), (
        f"BEHAVIOUR: the record's review cost is {row['review_usd']!r} over {row['review_spawns']} spawns, "
        f"the version-tied reviews are {tied}")
    assert (row["building_spawns"], row["building_usd"]) == (1, pytest.approx(log.usd["frame_build"]))
    assert row["cost_by_budget"].keys() >= {report.BUDGET_NOT_BOOKED}, (
        "a review of a copy at another path is review cost of the sub-plan, labelled not booked")
    labels = _labels(log)
    assert labels["rev_copy"] == labels["rev_spelled"] == report.BUDGET_NOT_BOOKED
    assert labels["rev_whole"] == labels["frame_review"] != report.BUDGET_NOT_BOOKED


def test_a_row_is_counted_for_one_record_only_and_the_innermost_frame_takes_its_own_rows(
        store, fixtures_dir, tmp_path, capsys, viewing, monkeypatch):
    clock = types.SimpleNamespace(now=0.0)

    class Ticking:
        @staticmethod
        def now(tz=None):
            clock.now += 10
            return dt.datetime.fromtimestamp(BASE + clock.now, dt.timezone.utc)

    monkeypatch.setattr(store_mod, "dt", types.SimpleNamespace(datetime=Ticking, timezone=dt.timezone))
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    outer, inner = (_plan_file(fixtures_dir, tmp_path / f"{n}.toml", n) for n in ("outer", "inner"))
    _push(store, PARENT, outer)
    _classify_plan(store, PARENT)
    _submit(store, PARENT, outer)
    _execute(store, PARENT)
    _push(store, PARENT, inner)
    _classify_plan(store, PARENT)
    _submit(store, PARENT, inner)
    _resolve_inner_and_pop(store, PARENT)
    _resolve_inner_and_pop(store, PARENT)
    _record_places(store, PARENT, ["0:1", "1:1"])

    events = [(e["event"], parse_ts_utc(e["ts"]).timestamp()) for e in _history_of(store, PARENT)
              if e["event"] in ("push_subplan", "pop_subplan")]
    assert [e for e, _ in events] == ["push_subplan", "push_subplan", "pop_subplan", "pop_subplan"]
    (_, push1), (_, push2), (_, pop2), (_, pop1) = events
    log.add("outer_before", PARENT, outer, at=push1 + 2)
    log.add("inner_only", PARENT, inner, at=push2 + 2)
    log.add("outer_after", PARENT, outer, at=pop2 + 4)
    log.add("after_the_frames", PARENT, plan, at=pop1 + 4)

    payload = _payload(capsys, log)
    outer_row, inner_row = _record_row(payload, "0:1"), _record_row(payload, "1:1")
    assert (inner_row["building_spawns"], inner_row["building_usd"]) == (1, pytest.approx(log.usd["inner_only"])), (
        f"BEHAVIOUR: the inner frame's record counts {inner_row['building_spawns']} spawns")
    assert (outer_row["building_spawns"], outer_row["building_usd"]) == (
        2, pytest.approx(log.usd["outer_before"] + log.usd["outer_after"])), (
        f"BEHAVIOUR: the outer frame's record counts {outer_row['building_spawns']} spawns, "
        "the frame around a nested one takes the rows of the nested one")
    assert sum(p["building_spawns"] for p in payload["planning"]) == 3


# --- R1: a record a child built, on the data the engine stores ---------------------------------------

def _child_built(store, fixtures_dir, tmp_path, monkeypatch, log):
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    child = store.load(CHILD)
    child.sub_plan_records["1"] = SubPlanRecord(
        stage=1, building_place=BuildingPlace(session=CHILD), reviews=[]).to_dict()
    store.save(child)
    return parse_ts_utc(run["execution_entry"]).timestamp()


def test_a_record_a_child_built_costs_its_run_before_the_entry_and_the_childs_row_shows_the_rest(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    entry = _child_built(store, fixtures_dir, tmp_path, monkeypatch, log)
    plan = store.load(PARENT).plan_path
    log.add("child_run", PARENT, plan, child=CHILD, at=entry + 30, minutes=1)
    cost = log.usd["child_run"]

    payload = _payload(capsys, log)
    record = _record_row(payload, "1", session=CHILD)
    assert (record["building_spawns"], record["building_usd"]) == (1, pytest.approx(cost / 2)), (
        f"BEHAVIOUR: the child-built record's building cost is {record['building_usd']!r}, "
        "the half of the run before the child's entry")
    [child] = payload["children"]
    assert child["planning_claimed_usd"] == pytest.approx(cost / 2)
    assert child["cost_before_entry_usd"] == pytest.approx(0.0, abs=1e-12)
    assert child["cost_after_entry_usd"] == pytest.approx(cost / 2)
    assert child["cost_usd"] == pytest.approx(cost / 2)
    label = _labels(log)["child_run"]
    assert set(record["cost_by_budget"]) == {label} and set(child["cost_by_budget"]) == {label}
    assert payload["notes"] and any("split" in n for n in payload["notes"])
    assert record["building_usd"] + child["cost_usd"] == pytest.approx(cost), (
        "BEHAVIOUR: the row is counted under more or fewer headings than one")
    lines = [ln for ln in _text(capsys, "--cost-log", str(log.path)).splitlines()
             if f"{CHILD} record 1 " in ln]
    assert len(lines) == 1 and lines[0].count(label) == 2, (
        "one planning heading for the record, the label once in its head and once in its figures")


def test_without_a_record_the_childs_run_is_all_in_the_childs_row_and_split_by_time(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    entry = parse_ts_utc(run["execution_entry"]).timestamp()
    log.add("child_run", PARENT, store.load(PARENT).plan_path, child=CHILD, at=entry + 30, minutes=1)
    payload = _payload(capsys, log)
    [child] = payload["children"]
    cost = log.usd["child_run"]
    assert [p for p in payload["planning"] if CHILD in (p["session"], p.get("record_key"))] == [], (
        "BEHAVIOUR: a planning record row exists although the engine stored no record")
    assert not any(p["building_spawns"] for p in payload["planning"]), "no record, so no building cost"
    assert child["planning_claimed_usd"] == 0
    assert child["cost_before_entry_usd"] == pytest.approx(cost / 2)
    assert child["cost_after_entry_usd"] == pytest.approx(cost / 2)


# --- the child's own row: tool calls and cost cut at the entry, listed, text form ----------------------

def test_a_childs_row_cuts_tool_calls_and_cost_at_the_entry_and_the_resume_is_listed_apart(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    entry_ts = run["execution_entry"]
    entry = parse_ts_utc(entry_ts).timestamp()
    _write(log.projects / f"{CHILD}.jsonl", [
        _tool_use(entry - 5, "a"), _tool_use(entry - 1, "b"), _tool_use(entry - 1, "b", "Edit"),
        _tool_use(entry + 5, "c")])
    log.add("child_run", PARENT, store.load(PARENT).plan_path, child=CHILD, at=entry + 30, minutes=1)
    _dispatch_returning(store)

    out = _payload(capsys, log)
    [child] = out["children"]
    assert child["child_session"] == CHILD and child["execution_entry"] == entry_ts
    assert (child["tool_calls_before_entry"], child["tool_calls_after_entry"]) == (2, 1), (
        "a block id seen twice counts once; the cut is at the entry")
    assert child["cost_before_entry_usd"] == pytest.approx(log.usd["child_run"] / 2)
    assert child["cost_split"] == "prorated_by_time" and child["later_dispatches"] == 1
    [kept] = out["unlinked_dispatches"]
    assert kept["reason"] == "resumed_child" and kept["resumed_child"] == CHILD

    text = _text(capsys, "--cost-log", str(log.path))
    assert f"child {CHILD}" in text and "tool calls 2 before / 1 after" in text and "resumed_child" in text
    assert "prorated by time" in text and "before / " in text and "after the entry" in text, (
        "BEHAVIOUR: the text form does not say the split at the entry is prorated by time")
    assert all(f"  {note}" in text for note in (report.NOTE_CLAIMED, report.NOTE_SPLIT, report.NOTE_CUTS)), (
        "BEHAVIOUR: the text form does not carry the notes the JSON form does")
    assert report.NOTE_SPLIT in out["notes"], "the JSON form carries the same split note"


def test_a_child_with_no_transcript_or_cost_row_is_unknown_not_zero_and_an_undecodable_transcript_stops_nothing(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    [child] = _payload(capsys, log)["children"]
    assert child["tool_calls_before_entry"] is None and child["cost_before_entry_usd"] is None

    entry = parse_ts_utc(run["execution_entry"]).timestamp()
    path = _write(log.projects / f"{CHILD}.jsonl", [_tool_use(entry - 5, "a")])
    with path.open("ab") as handle:
        handle.write(b'{"type": "assistant", "text": "\xd0"}\n')
    log.add("child_run", PARENT, store.load(PARENT).plan_path, child=CHILD, at=entry + 30)
    [child] = _payload(capsys, log)["children"]
    assert child["tool_calls_before_entry"] is None and child["tool_calls_after_entry"] is None
    assert child["cost_usd"] == pytest.approx(log.usd["child_run"])


def test_a_session_with_two_transcripts_one_of_them_undecodable_shows_no_count(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    entry = parse_ts_utc(run["execution_entry"]).timestamp()
    _write(log.projects / f"{CHILD}.jsonl", [_tool_use(entry - 5, "a")])
    other = log.projects.parent / "q"
    other.mkdir()
    bad = _write(other / f"{CHILD}.jsonl", [_tool_use(entry - 4, "b")])
    with bad.open("ab") as handle:
        handle.write(b'{"type": "assistant", "text": "\xd0"}\n')
    [child] = _payload(capsys, log)["children"]
    assert child["tool_calls_before_entry"] is None, (
        "BEHAVIOUR: a count over the one transcript that decodes is shown as the session's")


def test_the_importer_writes_no_tool_call_rows(world):
    world.transcript("C", [_tool_use(BASE + 1, "a"), _tool_use(BASE + 2, "b", "Bash")])
    world.run(include_transcripts=True)
    rows = query("SELECT COUNT(*) FROM events WHERE kind = 'tool_call'")
    assert rows[0][0] == 0, f"BEHAVIOUR: the importer wrote {rows[0][0]} tool_call rows"


def test_a_cost_log_with_a_row_cut_mid_character_or_no_object_is_read_around_them(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    run = _linked_run(store, fixtures_dir, tmp_path, monkeypatch)
    entry = parse_ts_utc(run["execution_entry"]).timestamp()
    log.add("child_run", PARENT, store.load(PARENT).plan_path, child=CHILD, at=entry + 30)
    with log.path.open("ab") as handle:
        handle.write(b'[1, 2]\n{"event": "spawn", "ts": "2026-01-01T00:00:00+00:00", "x": "\xd0')
    [child] = _payload(capsys, log)["children"]
    assert child["cost_usd"] == pytest.approx(log.usd["child_run"])


# --- rework 4: sub-plan records and reviews built by the engine's own verbs --------------------------

def _plan_review(store, sid, plan, verdict, *, scope=None):
    """`plan-review` as the parent session runs it over `plan` (the digest a pass is bound to is
    the file's bytes)."""
    done = cli.cmd_plan_review(
        ns(session=sid, target=plan, scope=scope, verdict=verdict, reviewer="thinker",
           concerns=["blocking: the method skips the migration"] if verdict == "revise" else None,
           note="", plan_digest=SPAWN.plan_file_digest(plan) if verdict == "pass" else None,
           regression_command=None), store=store)
    assert done.ok, done.detail


def _rewrite_and_resubmit(store, sid, plan, old="split the module", new="another way of splitting the module"):
    Path(plan).write_text(Path(plan).read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    done = cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)
    assert done.ok, done.detail
    return store.load(sid).history[-1]["plan_sha256"]


def _submitted_digests(store, sid):
    return [e["plan_sha256"] for e in store.load(sid).history
            if e["event"] == "submit_plan" and e.get("plan_sha256")]


def test_a_frame_plan_revised_edited_and_resubmitted_costs_both_reviewers_as_review_and_none_as_building(
        home_store, venued_fixtures_dir, tmp_path, capsys, home_viewing):
    store, log = home_store, home_viewing
    parent = base.PARENT
    assert base._frame_submission(store, venued_fixtures_dir, tmp_path).ok
    sub = str(tmp_path / "frame.toml")
    first = _submitted_digests(store, parent)[-1]
    log.add("build", parent, sub)
    log.add("rev_v1", None, sub, kind="thinker", review=True)
    _plan_review(store, parent, sub, "revise")
    second = _rewrite_and_resubmit(store, parent, sub)
    assert second != first
    log.add("rev_v2", parent, sub, kind="thinker", review=True)
    _plan_review(store, parent, sub, "pass")
    _resolve_inner_and_pop(store, parent)

    rows = {r["plan_sha256"]: r for r in log.rows() if r.get("plan_review")}
    assert set(rows) == {first, second}, "each reviewer's row carries the digest of the version it read"
    assert rows[first].get("spawner_session") is None, "the first reviewer is spawned with no --session"
    record = sub_plan.SubPlanRecord.from_dict(store.load(parent).sub_plan_records["0:1"])
    assert first not in {r.get("plan_sha256") for r in record.reviews}, (
        "the fixture: the first version's review is in the history only, not in the record")
    assert record.building_place.popped is not None, "the pop closed the frame interval"

    row = _record_row(_payload(capsys, log), "0:1", session=parent)
    assert row["review_spawns"] == 2 and row["review_usd"] == pytest.approx(
        log.usd["rev_v1"] + log.usd["rev_v2"]), (
        f"BEHAVIOUR: the record's review cost is {row['review_usd']!r} over {row['review_spawns']} spawns, "
        "a round of any verdict on any version is review cost")
    assert (row["building_spawns"], row["building_usd"]) == (1, pytest.approx(log.usd["build"])), (
        "BEHAVIOUR: a reviewer spawn is counted as building cost")


def _child_review(contour, verdict, plan):
    argv = ["plan-review", "--verdict", verdict, "--reviewer", "thinker", "--target", plan]
    argv += ["--plan-digest", SPAWN.plan_file_digest(plan)] if verdict == "pass" else [
        "--concern", "blocking: the method skips the migration"]
    code, body, err = contour.own(*argv)
    assert body.get("ok") is True, (code, body, err)


def test_a_child_plan_revised_edited_and_resubmitted_costs_both_reviewers_as_review_and_none_as_building(
        contour, home_store, tmp_path, capsys, home_viewing):
    store, log = home_store, home_viewing
    parent, child = base.PARENT, base.CHILD
    assert contour.submit(reviewed=False)["ok"] is True
    plan = contour.plan
    first = _submitted_digests(store, child)[-1]
    log.add("child_run", parent, store.load(parent).plan_path, child=child)
    log.add("child_planner", child, plan, kind="planner")
    log.add("rev_v1", parent, plan, kind="thinker", review=True)
    _child_review(contour, "revise", plan)
    Path(plan).write_text(Path(plan).read_text(encoding="utf-8").replace(
        "split the module", "another way of splitting the module"), encoding="utf-8")
    with contour.as_child():
        assert contour.child.run("submit_plan", session=child, plan=plan)["ok"] is True
    second = _submitted_digests(store, child)[-1]
    assert second != first
    log.add("rev_v2", None, plan, kind="thinker", review=True)
    _child_review(contour, "pass", plan)

    rows = {r["plan_sha256"]: r for r in log.rows() if r.get("plan_review")}
    assert set(rows) == {first, second}
    assert rows[second].get("spawner_session") is None, "the second reviewer is spawned with no --session"
    record = sub_plan.SubPlanRecord.from_dict(store.load(child).sub_plan_records["1"])
    assert record.building_place.session == child and record.building_place.pushed is None
    assert first not in {r.get("plan_sha256") for r in record.reviews}

    row = _record_row(_payload(capsys, log), "1", session=child)
    assert row["review_spawns"] == 2 and row["review_usd"] == pytest.approx(
        log.usd["rev_v1"] + log.usd["rev_v2"]), (
        f"BEHAVIOUR: the child-built record's review cost is {row['review_usd']!r} over "
        f"{row['review_spawns']} spawns")
    assert (row["building_spawns"], row["building_usd"]) == (
        2, pytest.approx(log.usd["child_run"] + log.usd["child_planner"])), (
        "BEHAVIOUR: a reviewer spawn is counted as building cost, or the child's run, or a planner "
        f"the child spawned itself before its entry, is not (counted {row['building_spawns']})")


def _pair_round(contour, log, plan, tag, *, first_verdict, spawner):
    """One stage-by-stage round on `plan` through `plan-review --scope topo:<id>`: the first id
    gets `first_verdict`, the others pass. The reviewer row of each id carries the digest the
    engine recorded for that pair's review."""
    ids = review_ids(load_plan(plan))
    assert len(ids) >= 2, "a round of one id proves no round"
    for n, rid in enumerate(ids):
        verdict = first_verdict if n == 0 else "pass"
        argv = ["plan-review", "--verdict", verdict, "--reviewer", "thinker", "--target", plan,
                "--scope", f"topo:{rid}", "--plan-digest", SPAWN.plan_file_digest(plan)]
        argv += ["--concern", "blocking: the pair skips the migration"] if verdict == "revise" else []
        code, body, err = contour.own(*argv)
        assert body.get("ok") is True, (rid, code, body, err)
        attested = [e["plan_sha256"] for e in contour.store.load(base.CHILD).history
                    if e["event"] == "plan_pair_review" and e["pair"] == rid][-1]
        assert attested == SPAWN.plan_file_digest(plan), (
            "the digest the engine attests for a pair is the one a pair reviewer's spawn writes "
            "(the plan file's bytes, test_spawn_topo_review.py runs that spawn through main)")
        log.add(f"pair_{tag}_{rid}", spawner if n % 2 else None, plan, kind="thinker", pair=rid,
                sha=attested)
    return ids


def test_a_child_plan_reviewed_stage_by_stage_through_the_composing_verb_costs_every_pair_row_as_review(
        contour, home_store, tmp_path, capsys, home_viewing):
    store, log = home_store, home_viewing
    parent, child = base.PARENT, base.CHILD
    assert contour.submit(reviewed=False)["ok"] is True
    plan = contour.plan
    log.add("child_run", parent, store.load(parent).plan_path, child=child)
    first = _submitted_digests(store, child)[-1]
    ids = _pair_round(contour, log, plan, "v1", first_verdict="revise", spawner=parent)
    assert contour.own("plan-review-compose", "--target", plan)[1].get("ok") is False, (
        "the fixture: a round with a revise on one pair is no pass to compose")
    Path(plan).write_text(Path(plan).read_text(encoding="utf-8").replace(
        "split the module", "another way of splitting the module"), encoding="utf-8")
    with contour.as_child():
        assert contour.child.run("submit_plan", session=child, plan=plan)["ok"] is True
    second = _submitted_digests(store, child)[-1]
    assert second != first
    _pair_round(contour, log, plan, "v2", first_verdict="pass", spawner=parent)
    composed = contour.own("plan-review-compose", "--target", plan)[1]
    assert composed.get("ok") is True, composed
    attested = [e["plan_sha256"] for e in store.load(child).history if e["event"] == "plan_review_compose"]
    assert attested == [second], "the composing verb attests the second version's bytes"

    pair_rows = [r for r in log.rows() if r.get("review_pair") is not None]
    assert len(pair_rows) == 2 * len(ids)
    assert {r["plan_sha256"] for r in pair_rows} == {first, second}
    assert all(r.get("plan_review") for r in pair_rows)
    assert any(r.get("spawner_session") is None for r in pair_rows), "a pair reviewer with no --session"
    row = _record_row(_payload(capsys, log), "1", session=child)
    pair_usd = sum(usd for name, usd in log.usd.items() if name.startswith("pair_"))
    assert row["review_spawns"] == 2 * len(ids) and row["review_usd"] == pytest.approx(pair_usd), (
        f"BEHAVIOUR: the record's review cost is {row['review_usd']!r} over {row['review_spawns']} spawns, "
        "the pair rounds of both versions are review cost")
    assert (row["building_spawns"], row["building_usd"]) == (1, pytest.approx(log.usd["child_run"]))


def test_the_run_of_a_child_a_planning_only_dispatch_launched_is_labelled_by_the_dispatchers_booking(
        store, fixtures_dir, tmp_path, monkeypatch, capsys, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    _child(store, fixtures_dir, tmp_path, monkeypatch)
    base._described(store, PARENT, lazy=True, in_thread=False)
    base._put(store, base._rec(1), PARENT)
    planned = _dispatch_returning(store, subplan_only=True)
    assert planned.action == "await_subplan_approval", planned
    [run] = store.load(PARENT).effort_child_runs
    assert run["link_flags"]["planning_only"] is True and run["child_session"] == CHILD
    log.add("planning_run", PARENT, plan, child=CHILD)
    assert base._present_and_approve(store, tmp_path, sid=PARENT).ok
    assert base._agent_approves_stage_resources(store, sid=PARENT).ok
    assert _dispatch_returning(store).ok is not False
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])

    booked = _booked_labels(store, log, {"planning": PARENT, "planning_run": PARENT})
    assert booked["planning_run"] != booked["planning"], "the fixture: the run is booked in the stage's arming"
    assert _labels(log)["planning_run"] == booked["planning_run"], (
        "BEHAVIOUR: the run row of a planning-only child is not labelled by the dispatcher's booking")

    time.sleep(1.1)
    log.add("work_run", PARENT, plan, child=CHILD)
    [child] = _payload(capsys, log)["children"]
    assert child["later_dispatches"] == 1 and child["budget"].startswith("mixed: "), (
        f"BEHAVIOUR: a child dispatched twice shows its budget as {child['budget']!r}")
    assert set(child["cost_by_budget"]) == set(child["budget"][len("mixed: "):].split(" + ")) and len(
        child["cost_by_budget"]) == 2, "each row is labelled with the budget of the dispatch it was written under"


def _frame_with_service_stage_running(store, fixtures_dir, tmp_path, log):
    """A parent executing stage 1 with a pushed frame whose service plan is submitted, approved
    and entered by the engine's own verbs; rows are written before the service stage and while it runs."""
    plan = _plan_file(fixtures_dir, tmp_path / "p.toml", "parent")
    sub = _plan_file(fixtures_dir, tmp_path / "sub.toml", "service")
    _begin(store, PARENT)
    _submit(store, PARENT, plan, log)
    _execute(store, PARENT)
    time.sleep(1.1)
    _push(store, PARENT, sub)
    log.add("frame_build", PARENT, sub)
    _classify_plan(store, PARENT)
    _submit(store, PARENT, sub, log)
    _execute(store, PARENT)
    log.add("service_stage", PARENT, sub)
    return plan, sub


def test_a_row_written_while_a_service_stage_runs_in_a_frame_is_labelled_by_the_arming_that_booked_it(
        store, fixtures_dir, tmp_path, viewing):
    log = viewing
    _frame_with_service_stage_running(store, fixtures_dir, tmp_path, log)
    _closing(store, PARENT, log, STAGE_OBSERVATIONS[0])
    booked = _booked_labels(store, log, {"frame_build": PARENT, "service_stage": PARENT})
    assert booked["service_stage"] != booked["frame_build"], (
        f"the fixture: the service stage's own arming books under another label: {booked!r}")
    labels = _labels(log)
    assert {n: labels[n] for n in booked} == booked, (
        "BEHAVIOUR: a row written while a service stage runs is not labelled by the arming that booked it")


def test_a_row_in_an_inner_frame_and_one_in_the_outer_after_it_pops_each_take_the_label_of_their_arming(
        store, fixtures_dir, tmp_path, viewing):
    log = viewing
    plan = _parent_executing(store, fixtures_dir, tmp_path, log)
    outer, inner = (_plan_file(fixtures_dir, tmp_path / f"{n}.toml", n) for n in ("outer", "inner"))
    time.sleep(1.1)
    _push(store, PARENT, outer)
    log.add("outer_before", PARENT, outer)
    _classify_plan(store, PARENT)
    _submit(store, PARENT, outer, log)
    _execute(store, PARENT)
    time.sleep(1.1)
    _push(store, PARENT, inner)
    log.add("inner_row", PARENT, inner)
    _classify_plan(store, PARENT)
    _submit(store, PARENT, inner, log)
    _resolve_inner_and_pop(store, PARENT)
    time.sleep(2.1)
    cli.cmd_next_stage(ns(session=PARENT), store=store)
    log.add("outer_after", PARENT, outer)
    _closing(store, PARENT, log)
    owner = {"outer_before": PARENT, "inner_row": PARENT, "outer_after": PARENT}
    booked = _booked_labels(store, log, owner)
    labels = _labels(log)
    assert {n: labels[n] for n in owner} == booked, (
        "BEHAVIOUR: a row of a nested frame, or of the outer one after the inner popped, is not "
        f"labelled by the arming that booked it: {labels!r} against {booked!r}")
    assert booked["inner_row"] != booked["outer_after"], (
        f"the fixture: the two rows are booked in different armings: {booked!r}")


def test_a_frame_plan_with_externalized_fields_is_reviewed_by_the_digest_the_real_submission_records(
        store, fixtures_dir, tmp_path, capsys, viewing):
    log = viewing
    row_digests = {}

    def externalize_then_review(sub):
        plain = SPAWN.plan_file_digest(sub)
        plan_refs.plan_externalize(sub, stage=1, field="expected_result_image")
        assert list(Path(sub).parent.glob("*.parts")), "the fixture: a referenced file exists beside the index"
        assert SPAWN.plan_file_digest(sub) != plain, "the fixture: externalizing resealed the index bytes"
        row_digests["row"] = log.add("rev_externalized", PARENT, sub, kind="thinker", review=True)["plan_sha256"]

    _plan, sub, digest = _frame_world(store, fixtures_dir, tmp_path, log, before_submit=externalize_then_review)
    assert row_digests["row"] == digest, (
        "BEHAVIOUR: the reviewer row's digest is not the plan_sha256 the real submit-plan recorded for "
        "the externalized plan")
    row = _record_row(_payload(capsys, log), "0:1")
    assert row["review_spawns"] == 1 and row["review_usd"] == pytest.approx(log.usd["rev_externalized"]), (
        f"BEHAVIOUR: the externalized plan's reviewer is not tied to the record: {row['review_usd']!r} "
        f"over {row['review_spawns']} spawns (frame_review read the file before it was externalized)")
