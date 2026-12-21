"""Forecasts give the coordinator options. No prediction spends money or resets a gate."""
import json
import os
from argparse import Namespace

import pytest

from agentctl import cli, effort_segments as segments, forecast
from agentctl.cli_common import _check_definition_digest
from test_effort_trigger import _to_executing_stage1

NOW = 2_000_000.


@pytest.fixture
def live(store, venued_fixtures_dir, monkeypatch):
    monkeypatch.setenv("AGENTCTL_CODE_REVIEW", "1")
    monkeypatch.delenv("AGENTCTL_EFFORT_FORECAST", raising=False)
    _to_executing_stage1(store, "scope", str(venued_fixtures_dir / "plan_two_stage.toml"))
    state = store.load("scope")
    state.effort_segments["session_floor"] = NOW - 14 * 86400
    state.active_stage().criterion.verify_command = "test -r result"
    a = segments.current_arming(state.effort_segments)
    a.update(budget={"usd": 10., "minutes": 60.},
             booked={"usd": 2., "minutes": 6.}, carried={"usd": 3., "minutes": 9.})
    return state


def _row(state, price, **options):
    return dict({"ts": NOW - 10, "event": "spawn", "kind": "developer", "budget_tier": "medium",
                 "spawner_session": state.session_id, "task_id": state.task_id,
                 "plan_path": state.plan_path, "stage_index": 1, "cost_usd": price,
                 "duration_ms": 600000, "models": ["test-model"]}, **options)


def _estimate(state, rows=(), **kw):
    before = state.to_dict()
    data = forecast.project(state, now=NOW, rows=rows, **kw)
    assert state.to_dict() == before
    return data


def test_carry_and_actual_signal_without_spending_an_action(live):
    d = _estimate(live)
    assert d["actual"] == {"usd": 5., "minutes": 15.}
    assert d["remaining"] == {"usd": 5., "minutes": 45.}
    assert d["signal"] == 50 and "recheck" in d["advice"]
    assert d["next"]["usd"]["mid"] == 3.
    assert d["next"]["usd"]["high"] > 3.
    assert d["review"]["kind"] == "code-reviewer"
    assert d["after"]["usd"] == -1.
    assert d["with_one_fix"]["usd"] == -7.
    assert "checks" in d["unpriced_minutes"]
    assert "branch_update" in d["unpriced_minutes"]
    a = segments.current_arming(live.effort_segments)
    a["booked"]["minutes"] = 39.
    d = _estimate(live, update_minutes=3., check_minutes=5.)
    assert d["signal"] == 80 and "reuse" in d["advice"]
    assert d["after"]["minutes"] == 12. - 25. - 25. - 8.
    assert not d["unpriced_minutes"]


def test_history_is_local_recent_and_precedes_the_next_launch(live):
    rows = [_row(live, price, ts=NOW - 30 + idx) for idx, price in enumerate((5, 6, 12))]
    rows += [_row(live, 120, **change) for change in (
        {"spawner_session": "adjacent"}, {"task_id": "other"}, {"models": ["changed"]},
        {"ts": NOW + 100}, {"ts": NOW - 8 * 86400}, {"budget_tier": "large"},
        {"kind": "thinker"}, {"ts": "no time"})]
    rows.extend([_row(live, None), _row(live, float("nan")), _row(live, -2.)])
    d = _estimate(live, rows, model="test-model")
    assert d["next"]["samples"] == 3 and d["next"]["usd"]["mid"] == 4.5
    assert d["next"]["previous"]["usd"] == 12.
    assert d["next"]["unpriced"] == 3
    assert d["next"]["minutes"]["mid"] == 17.5
    assert _estimate(live, rows[:2])["next"]["usd"]["mid"] == 3.
    assert _estimate(live, rows, model="new")["next"]["samples"] == 0


def test_reservations_count_open_jobs_once_and_overlap_wall_time(live):
    a = dict(dispatcher_pid=os.getpid(), started=NOW - 300, ended=None, stage_index=1,
             child_session="active")
    b = dict(a, child_session="other", stage_index=2, started=NOW - 180)
    live.effort_child_runs = [a, a.copy(), b, dict(a, child_session="done", ended=NOW),
                              dict(a, child_session="dead", dispatcher_pid=-2)]
    d = _estimate(live)
    assert d["reserved"] == {"usd": 6., "minutes": 22., "runs": 2}
    assert d["remaining"] == {"usd": -1., "minutes": 23.}
    assert d["in_flight"] and d["after"]["usd"] == -4.  # only review still to start
    d = _estimate(live, [_row(live, 7., child_session_id="active")])
    assert d["reserved"]["usd"] == 3.  # a completed row is already booked
    assert d["actual"]["usd"] == 5.
    live.effort_child_runs = [dict(a, budget_tier="large")]
    assert _estimate(live)["reserved"]["usd"] == 8.


def test_current_arming_only_and_no_new_gate_when_unbudgeted(live, monkeypatch):
    a = segments.current_arming(live.effort_segments)
    a["budget"] = None
    d = _estimate(live)
    assert d["remaining"]["usd"] is None and d["signal"] == 0
    assert d["advice"] == ""
    segments.park_arming(live.effort_segments, a["arming_id"], NOW)
    assert _estimate(live) is None
    monkeypatch.setenv("AGENTCTL_EFFORT_FORECAST", "0")
    segments.resume_arming(live.effort_segments, a["arming_id"], NOW)
    assert _estimate(live) is None


def test_prior_check_timing_only_for_this_definition(live):
    c = live.active_stage().criterion
    live.log("stage_check_duration", stage=1, venue=c.verify_venue, definition=_check_definition_digest(c), seconds=240)
    assert _estimate(live)["check_minutes"] == 4.
    c.verify_command = "echo changed"
    assert _estimate(live)["check_minutes"] is None


def test_read_only_effort_check_exposes_projection_without_new_fire(live, store, tmp_path):
    a = segments.current_arming(live.effort_segments)
    a["booked"]["usd"] = 100.
    store.save(live)
    path = store.path(live.session_id)
    before = path.read_bytes()
    result = cli.cmd_effort_check(
        Namespace(session=live.session_id, cost_log=str(tmp_path / "empty")), store=store)
    assert result.ok and result.data["forecast"]["signal"] == 80
    assert path.read_bytes() == before


def test_bounded_history_skips_corruption_and_older_bytes(tmp_path):
    path = tmp_path / "costs.jsonl"
    row = json.dumps({"kind": "developer", "spawner_session": "s"})
    path.write_text(row + "\n" + " " * 2048 + "\n" + row + "\n{bad\n" + row)
    assert forecast.recent_rows(path, limit_bytes=512) == [json.loads(row)] * 2
    assert forecast.recent_rows(tmp_path / "missing") == []


def test_dispatch_warns_on_new_charge_without_firing_or_asking(live, store, tmp_path):
    import time
    from agentctl.dispatch import RunResult
    a = segments.current_arming(live.effort_segments)
    a["booked"]["usd"] = 0.
    store.save(live)
    log = tmp_path / "cost"
    def run(argv, **kwargs):
        log.write_text(json.dumps(_row(live, 5.5, ts=time.time())) + "\n")
        return RunResult(0, stdout="INCOMPLETE: continue from checkpoint")
    d = cli.cmd_dispatch(Namespace(session=live.session_id, cost_log=str(log)), store=store, runner=run)
    assert d.marker == "INCOMPLETE" and d.action == "decide_incomplete"
    assert d.data["effort_update"]["signal"] == 80
    assert d.data["effort_update"]["remaining"]["usd"] == 1.5
    current = store.load(live.session_id)
    assert not current.effort_fires
    event = next(h for h in current.history if h["event"] == "dispatch")
    assert event["forecast"]["signal"] == 0  # computed before the charge


def test_forecast_off_suppresses_advice_in_preview(live, store, monkeypatch):
    from agentctl.dispatch import RunResult
    store.save(live)
    def dry():
        return cli.cmd_dispatch(Namespace(session=live.session_id, dry_run=True),
                                store=store, runner=lambda *a, **k: RunResult(0))
    assert dry().data["forecast"]["signal"] == 50
    monkeypatch.setenv("AGENTCTL_EFFORT_FORECAST", "0")
    assert "forecast" not in dry().data


def test_review_batch_counts_jobs_and_parallel_waves_separately(live):
    rows = [_row(live, value, kind="thinker", review_pair="a:b") for value in (1, 2, 4)]
    rows.extend([_row(live, 50, kind="thinker"), _row(live, 90, kind="developer"),
                 _row(live, 70, kind="thinker", review_pair="x:y", task_id="other")])
    prior = forecast.review_prior(live, rows=rows, now=NOW)["review_prior"]
    assert forecast.review_batch(prior, [], 5, 3) == {
        "jobs": 5, "parallel": 3, "waves": 2, "usd": 10., "minutes": 20.}
    assert forecast.review_batch({}, [], 5, 3)["usd"] is None
