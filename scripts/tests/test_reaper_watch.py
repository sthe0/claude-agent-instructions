"""Tests for the disk watch (`reaper/watch.py`) and its wiring into the pressure pass.

Hermetic: the clock, the free share, the delivery, the opt-in file and every log are injected
or scratch — no test reads the real disk, the real opt-in file or the machine's notifier plugin.
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from mandate_cycle import notifiers  # noqa: E402
from reaper import runner, watch  # noqa: E402
from test_reaper_pressure import PressureEnv, THRESHOLD, pressured_fake  # noqa: E402
from test_reaper_runner import NOW  # noqa: E402

HOUR = 3600.0
DAY = 24 * HOUR


def iso(ts: float) -> str:
    return watch._iso(ts)


def utc_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


@pytest.fixture(autouse=True)
def no_real_launch(monkeypatch):
    """No test of this module may start a real disk-usage scan: every process start is recorded
    and the module fails on any attempt, caught or not."""
    attempts: list = []
    monkeypatch.setattr(watch.subprocess, "Popen", lambda argv, **kw: attempts.append(argv))
    yield
    assert attempts == []


class World:
    """One scratch world of the watch: state, opt-in, both logs, reports, a delivery recorder."""

    def __init__(self, tmp: Path, deliver=None):
        self.dir = tmp
        self.state_path = tmp / "disk-watch.json"
        self.pressure_log = tmp / "pressure.jsonl"
        self.removal_log = tmp / "removed.jsonl"
        self.report_dir = tmp / "disk-usage"
        self.opt_in_path = tmp / "opt-in.toml"
        self.calls: "list[tuple[str, str]]" = []
        self.deliver = deliver if deliver is not None else self._record_ok

    def _record_ok(self, text: str, *, cycle_id: str) -> notifiers.Delivery:
        self.calls.append((text, cycle_id))
        return notifiers.Delivery("ccgram", True, "")

    def record_refused(self, text: str, *, cycle_id: str) -> notifiers.Delivery:
        self.calls.append((text, cycle_id))
        return notifiers.Delivery("ccgram", False, "send returned false")

    def file_fallback(self, text: str, *, cycle_id: str) -> notifiers.Delivery:
        self.calls.append((text, cycle_id))
        return notifiers.deliver(
            text, digests_dir=self.dir / "digests", cycle_id=cycle_id, root=self.dir)

    def opt_in(self, enabled: bool = True) -> None:
        self.opt_in_path.write_text(
            f"disk-watch = {str(enabled).lower()}\n", encoding="utf-8")

    def state(self, **fields) -> None:
        self.state_path.write_text(json.dumps(fields), encoding="utf-8")

    def read_state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def pressure_row(self, ts: float, free: float, threshold: float = THRESHOLD) -> None:
        row = {"ts": iso(ts), "threshold": threshold, "free": {"a": free}}
        with self.pressure_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    def removal_row(self, ts: float, reaper: str, outcome: str) -> None:
        row = {"ts": iso(ts), "reaper": reaper, "path": "/tmp/x", "outcome": outcome}
        with self.removal_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    def report(self, date: str, entries: "list[dict]") -> None:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        doc = {"date": date, "entries": entries}
        (self.report_dir / f"disk-usage-{date}.json").write_text(
            json.dumps(doc), encoding="utf-8")

    def check(self, now: float, free: float, threshold: float = THRESHOLD, **kw) -> bool:
        kw.setdefault("launch_report", lambda report_dir, state, now: False)
        return watch.check(now, free, threshold, state_path=self.state_path,
                           pressure_log=self.pressure_log, removal_log=self.removal_log,
                           report_dir=self.report_dir, deliver=self.deliver,
                           opt_in_path=self.opt_in_path, **kw)

    def sent_due(self, now: float, below_for: float = 30 * HOUR) -> None:
        """A state whose shortage is old, not sent today and not attempted within the hour."""
        self.state(below_since=iso(now - below_for))


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path.resolve())


@pytest.fixture
def env(tmp_path, monkeypatch) -> PressureEnv:
    return PressureEnv(tmp_path.resolve(), monkeypatch)


def sent_text(world: World) -> str:
    assert len(world.calls) == 1
    return world.calls[0][0]


# ── inert until switched on ───────────────────────────────────────────────

def test_key_off_does_nothing(world):
    world.opt_in(enabled=False)
    assert world.check(NOW, 5.0) is False
    assert world.calls == []
    assert not world.state_path.exists()


# ── at most one message a day, dated from the log ──────────────────────────

def test_no_send_before_24_hours_below(world):
    world.opt_in()
    world.state(below_since=iso(NOW - 2 * HOUR))
    assert world.check(NOW, 5.0) is False
    assert world.calls == []


def test_no_send_at_exactly_24_hours_below(world):
    world.opt_in()
    world.state(below_since=iso(NOW - DAY))
    assert world.check(NOW, 5.0) is False
    assert world.calls == []


def test_second_run_within_24_hours_sends_nothing(world):
    world.opt_in()
    world.state(below_since=iso(NOW - 30 * HOUR), last_send=iso(NOW - 3 * HOUR))
    assert world.check(NOW, 5.0) is False
    assert world.calls == []


def test_sends_again_25_hours_after_the_last_send(world):
    world.opt_in()
    world.sent_due(NOW)
    assert world.check(NOW, 5.0) is True
    world.state(below_since=iso(NOW - 30 * HOUR), last_send=iso(NOW - 23 * HOUR))
    assert world.check(NOW, 5.0) is False
    assert len(world.calls) == 1


def test_a_message_a_day_while_the_shortage_lasts(world):
    world.opt_in()
    world.sent_due(NOW)
    assert world.check(NOW, 5.0) is True
    world.state(below_since=iso(NOW - 30 * HOUR), last_send=iso(NOW),
                last_attempt=iso(NOW))
    assert world.check(NOW + 26 * HOUR, 5.0) is True
    assert len(world.calls) == 2


def test_recovery_clears_the_shortage_start(world):
    world.opt_in()
    world.state(below_since=iso(NOW - 30 * HOUR))
    assert world.check(NOW, 15.0) is False
    state = world.read_state()
    assert "below_since" not in state
    assert state["last_at_or_above"] == iso(NOW)


def test_row_before_the_last_recovery_is_ignored(world):
    world.opt_in()
    world.state(last_at_or_above=iso(NOW - 20 * HOUR))
    world.pressure_row(NOW - 22 * HOUR, 5.0)
    world.pressure_row(NOW - 2 * HOUR, 5.0)
    assert world.check(NOW, 5.0) is False
    assert world.read_state()["below_since"] == iso(NOW - 2 * HOUR)


def test_row_at_or_above_inside_the_window_does_not_move_the_start(world):
    world.opt_in()
    world.state(below_since=iso(NOW - 30 * HOUR))
    world.pressure_row(NOW - 25 * HOUR, 5.0)
    world.pressure_row(NOW - 5 * HOUR, 15.0)
    world.check(NOW, 5.0)
    assert world.read_state()["below_since"] == iso(NOW - 30 * HOUR)


def test_row_newer_than_the_last_at_or_above_observation_dates_the_shortage(world):
    world.opt_in()
    world.state(last_at_or_above=iso(NOW - 20 * HOUR))
    world.pressure_row(NOW - 25 * HOUR, 5.0)
    world.pressure_row(NOW - 10 * HOUR, 5.0)
    world.check(NOW, 5.0)
    assert world.read_state()["below_since"] == iso(NOW - 10 * HOUR)


def test_empty_state_dates_after_the_barrier_row(world):
    world.opt_in()
    world.pressure_row(NOW - 23 * HOUR, 5.0)
    world.pressure_row(NOW - 20 * HOUR, 15.0)
    world.pressure_row(NOW - 19 * HOUR, 5.0)
    assert world.check(NOW, 5.0) is False
    assert world.read_state()["below_since"] == iso(NOW - 19 * HOUR)


def test_unreadable_or_empty_window_starts_at_now(world):
    world.opt_in()
    world.pressure_log.write_text("not json at all\n", encoding="utf-8")
    assert world.check(NOW, 5.0) is False
    assert world.read_state()["below_since"] == iso(NOW)
    world.state(below_since=iso(NOW - 30 * HOUR))
    world.pressure_log.unlink()
    world.check(NOW, 5.0)
    assert world.read_state()["below_since"] == iso(NOW - 30 * HOUR)


# ── a failed delivery keeps the day's budget ───────────────────────────────

def test_failed_delivery_retried_after_an_hour(world):
    world.opt_in()
    world.deliver = world.record_refused
    world.sent_due(NOW)
    assert world.check(NOW, 5.0) is False
    assert world.check(NOW + HOUR / 2, 5.0) is False
    assert len(world.calls) == 1
    assert world.check(NOW + HOUR + 60, 5.0) is False
    assert len(world.calls) == 2
    state = world.read_state()
    assert "last_send" not in state
    assert state["last_attempt"] == iso(NOW + HOUR + 60)


def test_file_fallback_is_a_failed_attempt(world):
    world.opt_in()
    world.deliver = world.file_fallback
    world.sent_due(NOW)
    assert world.check(NOW, 5.0) is False
    state = world.read_state()
    assert "last_send" not in state
    assert "last_attempt" in state
    assert world.check(NOW + 2 * HOUR, 5.0) is False
    assert len(world.calls) == 2


# ── the fast message: a sharp fall or a critical remainder ────────────────

MINUTE = 60.0
FALLS = [(9.68, 2.31, 49), (9.60, 1.72, 35), (9.94, 0.01, 37), (5.94, 0.00, 26), (8.48, 3.05, 58)]
CRITICAL_LINE = "free space: 1.50% free, below the critical 2%"
# Logged readings of 18 December 2026 (UTC): below 2% for hours, then 9.94%, gone twelve minutes later.
DECEMBER_18 = [
    ("2026-12-18T20:04:11+00:00", 1.94), ("2026-12-18T20:28:26+00:00", 1.91),
    ("2026-12-18T21:14:01+00:00", 9.94), ("2026-12-18T21:26:03+00:00", 1.56),
    ("2026-12-18T21:50:51+00:00", 0.01), ("2026-12-18T22:02:00+00:00", 3.23),
    ("2026-12-18T22:13:03+00:00", 2.97),
]


def run_readings(world: World, readings) -> "list[float]":
    """The watch on (time, free share) pairs, oldest first; the times of the messages sent."""
    world.calls.clear()
    for now, free in readings:
        world.check(now, free)
    return [int(cycle_id.rsplit("-", 1)[1]) for _, cycle_id in world.calls]


def run_passes(world: World, shares, start: float = NOW) -> "list[float]":
    """The watch on ``shares`` as passes a minute apart from ``start``."""
    return run_readings(world, [(start + step * MINUTE, share)
                                for step, share in enumerate(shares)])


def level_then_fall(level: float, after: float, minutes: int) -> "list[float]":
    """An hour at ``level``, then a straight fall to ``after`` in ``minutes`` passes."""
    return [level] * 61 + [level + (after - level) * step / minutes
                           for step in range(1, minutes + 1)]


def minute_readings(logged) -> "list[tuple[float, float]]":
    """Logged readings as passes a minute apart: every logged reading is a pass, and between
    two the share moves in a straight line."""
    readings: "list[tuple[float, float]]" = []
    for (t0, f0), (t1, f1) in zip(logged, logged[1:]):
        readings.append((t0, f0))
        readings.extend((t0 + step * MINUTE, f0 + (f1 - f0) * step * MINUTE / (t1 - t0))
                        for step in range(1, int((t1 - t0) // MINUTE) + 1))
        if readings[-1][0] != t1:
            readings.append((t1, f1))
    return readings


def first_line(world: World, call: int = 0) -> str:
    return world.calls[call][0].splitlines()[0]


def test_absolute_shortage_uses_its_own_history_and_reports_gib(world):
    world.opt_in()
    gib = 1024 ** 3
    world.sent_due(NOW)
    world.pressure_row(NOW - 8 * HOUR, 3.0)
    with world.pressure_log.open("a") as log:
        for age, limit in [(6, 70), (4, 50)]:
            log.write(json.dumps({"ts": iso(NOW - age * HOUR), "threshold_unit": "bytes",
                                  "threshold": limit * gib, "free": {"a": 35 * gib}}) + "\n")
    assert not world.check(NOW, 40 * gib, 50 * gib, free_percent=20.0)
    assert world.read_state()["below_since"] == iso(NOW - 4 * HOUR)
    assert world.check(NOW + 21 * HOUR, 40 * gib, 50 * gib, free_percent=20.0)
    assert "40.0 GiB free, below the 50.0 GiB threshold" in first_line(world)
    assert not world.check(NOW + 23 * HOUR, 7.0)
    state = world.read_state()
    assert "threshold_bytes" not in state and "free_bytes" not in state
    assert state["below_since"] == iso(NOW + 23 * HOUR)


def test_percentage_history_still_detects_a_sharp_fall_after_switching_to_bytes(world):
    world.opt_in()
    assert not world.check(NOW, 20.0)
    assert world.check(NOW + MINUTE, 35 * 1024 ** 3, 50 * 1024 ** 3, free_percent=7.0)
    assert "7.00% free, at most half of the 20.00%" in first_line(world)


def test_absolute_mode_keeps_critical_alerts_in_percent(world):
    world.opt_in()
    gib = 1024 ** 3
    assert world.check(NOW, 15 * gib, 50 * gib, free_percent=1.5)
    assert first_line(world) == CRITICAL_LINE


@pytest.mark.parametrize("level, after, minutes", FALLS,
                         ids=["29-october", "6-november", "18-december", "4-november", "11-november"])
def test_a_sharp_fall_is_reported_within_two_minutes_of_the_halving(world, level, after, minutes):
    world.opt_in()
    times = run_passes(world, level_then_fall(level, after, minutes))
    halved = NOW + (60 + minutes * level / (2 * (level - after))) * MINUTE
    assert len(times) == 1
    assert halved <= times[0] <= halved + 2 * MINUTE
    assert f"at most half of the {level:.2f}%" in first_line(world)


def test_the_fall_of_18_december_is_reported_eight_minutes_after_its_peak(world):
    world.opt_in()
    readings = minute_readings([(datetime.fromisoformat(ts).timestamp(), share)
                                for ts, share in DECEMBER_18])
    world.state(last_critical=iso(readings[0][0] - HOUR))
    assert run_readings(world, readings) == [
        datetime.fromisoformat("2026-12-18T21:22:01+00:00").timestamp()]
    line = first_line(world)
    assert line.startswith("free space: ")
    assert line.endswith("at most half of the 9.94% measured 8 minutes earlier")


def test_a_fall_below_two_percent_sends_one_critical_message_and_no_second_while_the_level_stays_low(
        world):
    world.opt_in()
    assert run_passes(world, [5.0] * 61 + [1.5] * 200) == [NOW + 61 * MINUTE]
    assert first_line(world) == CRITICAL_LINE


def test_a_new_fall_below_two_percent_after_a_recovery_speaks_again(world):
    world.opt_in()
    assert run_passes(world, [5.0] * 61 + [1.5] + [15.0] * 61 + [1.5]) == [
        NOW + 61 * MINUTE, NOW + 123 * MINUTE]
    assert first_line(world, 1) == CRITICAL_LINE


def test_a_fall_below_two_percent_that_is_also_a_halving_sends_the_critical_message_only(world):
    world.opt_in()
    assert run_passes(world, [9.0] * 61 + [1.5] * 120) == [NOW + 61 * MINUTE]
    assert first_line(world) == CRITICAL_LINE


def test_a_quiet_day_sends_no_fast_message(world):
    world.opt_in()
    assert run_passes(world, [9.0 - 4.0 * step / 1440 for step in range(1441)]) == []


def test_no_second_fast_message_within_the_hour(world):
    world.opt_in()
    times = run_passes(world, level_then_fall(8.0, 0.0, 120) + [0.0] * 60)
    assert len(times) == 2
    assert times[1] - times[0] == HOUR
    assert times[0] == NOW + 120 * MINUTE


def test_a_failed_fast_delivery_is_retried_no_sooner_than_an_hour(world):
    world.opt_in()
    world.deliver = world.record_refused
    assert run_passes(world, [9.0] * 61 + [4.0] * 60 + [2.0] * 5) == [
        NOW + 61 * MINUTE, NOW + 121 * MINUTE]


def test_a_highest_reading_of_zero_is_no_fall(world):
    world.opt_in()
    world.state(last_critical=iso(NOW - HOUR))
    assert run_passes(world, [0.0] * 61) == []


def test_the_daily_message_waits_a_day_after_a_fast_one(world):
    world.opt_in()
    fast_at = NOW + 61 * MINUTE
    assert run_passes(world, [9.0] * 61 + [4.0] * 1500) == [fast_at, fast_at + DAY]
    assert "below the 10.0% threshold" in first_line(world, 1)


def test_a_sharp_fall_in_the_hour_after_a_daily_attempt_is_reported_at_once(world):
    world.opt_in()
    world.state(below_since=iso(NOW - 30 * HOUR), last_attempt=iso(NOW - 10 * MINUTE))
    assert world.check(NOW, 9.0) is False
    assert world.check(NOW + MINUTE, 4.0) is True
    assert first_line(world).endswith("at most half of the 9.00% measured 1 minute earlier")


def test_a_fall_from_above_the_threshold_is_reported(world):
    world.opt_in()
    assert run_passes(world, [20.0, 5.0]) == [NOW + MINUTE]
    assert first_line(world).endswith("at most half of the 20.00% measured 1 minute earlier")


@pytest.mark.parametrize("damaged", [
    [[NOW - MINUTE], "damaged"], [[NOW - MINUTE, "nine"]], {"peak": 9.0}],
    ids=["short-entry", "unreadable-share", "object"])
def test_a_damaged_reading_list_does_not_stop_the_watch(world, damaged):
    world.opt_in()
    world.state(hour_readings=damaged, last_critical=iso(NOW))
    assert world.check(NOW, 20.0) is False
    assert "last_critical" not in world.read_state()
    assert world.read_state()["hour_readings"] == [[NOW, 20.0]]
    world.state(hour_readings=damaged)
    assert run_passes(world, [9.0, 4.0]) == [NOW + MINUTE]


# ── the four labelled parts ───────────────────────────────────────────────

def test_cleanup_part_counts_outcome_rows(world):
    world.opt_in()
    world.sent_due(NOW)
    world.removal_row(NOW - HOUR, "a", "removed")
    world.removal_row(NOW - 2 * HOUR, "a", "removed")
    world.removal_row(NOW - 3 * HOUR, "a", "refused")
    world.check(NOW, 5.0)
    text = sent_text(world)
    assert "a removed 2" in text
    assert "removed 3" not in text


def test_unreadable_removal_log_states_the_gap(world):
    world.opt_in()
    world.sent_due(NOW)
    world.removal_log.mkdir()
    world.check(NOW, 5.0)
    assert "removal log unavailable" in sent_text(world)


def test_consumers_part_names_the_largest_rows(world):
    world.opt_in()
    world.sent_due(NOW)
    world.report(utc_date(NOW), [
        {"bytes": 10 ** 10, "label": "logs", "path": "/big", "reaper_status": "reclaimed"},
        {"bytes": 5 * 10 ** 9, "label": "cache", "path": "/mid", "reaper_status": "none"},
        {"bytes": 10 ** 9, "label": "tmp", "path": "/small", "reaper_status": "none"},
        {"bytes": 1, "label": "dot", "path": "/tiny", "reaper_status": "none"},
    ])
    world.check(NOW, 5.0)
    text = sent_text(world)
    consumers = text.split("consumers:", 1)[1].split("\n\n", 1)[0]
    assert "/big" in consumers and "/mid" in consumers and "/small" in consumers
    assert "/tiny" not in consumers


def test_byhand_part_names_non_reclaimed_rows(world):
    world.opt_in()
    world.sent_due(NOW)
    world.report(utc_date(NOW), [
        {"bytes": 10 ** 10, "label": "logs", "path": "/gone", "reaper_status": "reclaimed"},
        {"bytes": 5 * 10 ** 9, "label": "cache", "path": "/hand", "reaper_status": "none"},
        {"bytes": 10 ** 9, "label": "old", "path": "/other", "reaper_status": "not-registered"},
    ])
    world.check(NOW, 5.0)
    text = sent_text(world)
    byhand = text.rsplit("by hand:", 1)[1]
    assert "/hand" in byhand and "/other" in byhand
    assert "/gone" not in byhand
    assert "older than one day" not in byhand


def test_stale_report_is_said_in_the_byhand_part(world):
    world.opt_in()
    world.sent_due(NOW)
    world.report(utc_date(NOW - 2 * DAY), [
        {"bytes": 10 ** 9, "label": "cache", "path": "/hand", "reaper_status": "none"},
    ])
    world.check(NOW, 5.0)
    text = sent_text(world)
    byhand = text.rsplit("by hand:", 1)[1]
    assert "older than one day" in byhand
    assert "/hand" in byhand


def test_a_report_that_is_not_an_object_gives_no_rows(world):
    world.opt_in()
    world.sent_due(NOW)
    date = utc_date(NOW - 2 * DAY)
    world.report_dir.mkdir(parents=True, exist_ok=True)
    (world.report_dir / f"disk-usage-{date}.json").write_text("[1, 2]", encoding="utf-8")
    launches: list = []

    def record_launch(report_dir, state, now):
        launches.append((report_dir, now))
        return True

    assert world.check(NOW, 5.0, launch_report=record_launch) is True
    text = sent_text(world)
    assert "older than one day" in text
    assert "a new report run is started" in text
    assert launches == [(world.report_dir, NOW)]
    assert "last_error" not in world.read_state()


def test_a_row_whose_bytes_is_not_a_number_is_skipped(world):
    world.opt_in()
    world.sent_due(NOW)
    world.report(utc_date(NOW), [
        {"bytes": "123", "label": "bad", "path": "/bad", "reaper_status": "none"},
        {"bytes": 10 ** 9, "label": "logs", "path": "/good", "reaper_status": "none"},
    ])
    world.check(NOW, 5.0)
    text = sent_text(world)
    assert "/good" in text
    assert "/bad" not in text


def test_the_message_carries_the_four_labels(world):
    world.opt_in()
    world.sent_due(NOW)
    world.check(NOW, 5.0)
    text = sent_text(world)
    for label in ("free space:", "cleanup:", "consumers:", "by hand:"):
        assert label in text


# ── imports stay stdlib-and-package ───────────────────────────────────────

def test_imports_are_standard_library_and_package_modules():
    source = (Path(watch.__file__)).read_text(encoding="utf-8")
    allowed = {"__future__", "json", "subprocess", "sys", "datetime", "pathlib",
               "mandate_cycle", "reaper"}
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("import "):
            modules = {part.split(".")[0] for part in stripped[len("import "):].split(",")}
        elif stripped.startswith("from "):
            modules = {stripped.split()[1].split(".")[0]}
        else:
            continue
        assert modules <= allowed, f"unexpected import: {stripped}"


# ── wiring into the pressure pass ──────────────────────────────────────────

def run_pass(env: PressureEnv, fakes, *, now=NOW, dry_run=False, only=None, force=False,
             threshold=THRESHOLD, threshold_source="config", param_sources=None):
    """A pass through the real ``execute_pressure``: every fake gets a fresh pressure stamp, so
    it reads below the threshold but stays in cooldown — the watch runs on the readings while
    no reaper executes and no pressure row is written."""
    out, err = io.StringIO(), io.StringIO()
    env.stamps.mkdir(parents=True, exist_ok=True)
    for f in fakes:
        (env.stamps / f"{f.name}.pressure.stamp").write_text(str(now), encoding="utf-8")
    runner.execute_pressure(
        [f.reaper for f in fakes],
        env.ctx(dry_run=dry_run, now=now, param_sources=param_sources or {}),
        threshold=threshold, stamps=env.stamps, log_path=env.log,
        pressure_log=env.pressure_log, out=out, err=err, clock=lambda: now, only=only,
        force=force, threshold_source=threshold_source,
    )
    return out.getvalue(), err.getvalue()


def enable_watch(env: PressureEnv) -> Path:
    (env.pressure_log.parent / "opt-in.toml").write_text("disk-watch = true\n", encoding="utf-8")
    return env.pressure_log.parent / "disk-watch.json"


def test_pressure_pass_runs_the_watch(env):
    state_path = enable_watch(env)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["below_since"] == iso(NOW)
    assert env.pressure_records() == []


def test_pressure_pass_hands_the_watch_the_real_delivery(env, monkeypatch):
    state_path = enable_watch(env)
    state_path.write_text(json.dumps({"below_since": iso(NOW - 30 * HOUR)}), encoding="utf-8")
    world = World(env.tmp)
    monkeypatch.setattr(watch, "deliver_now", lambda pressure_log: world.deliver)
    launches: "list[tuple[Path, float]]" = []

    def record_launch(report_dir, state, now):
        launches.append((report_dir, now))
        return False

    monkeypatch.setattr(watch, "_start_report_run", record_launch)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    assert launches == [(env.tmp / "disk-usage", NOW)]
    assert len(world.calls) == 1
    text = world.calls[0][0]
    for label in ("free space:", "cleanup:", "consumers:", "by hand:"):
        assert label in text
    assert "5.0% free" in text
    assert f"below the {THRESHOLD:.1f}% threshold" in text
    assert env.pressure_records() == []


def test_dry_run_calls_no_watch(env, monkeypatch):
    enable_watch(env)
    calls: list = []
    monkeypatch.setattr(watch, "check", lambda *args, **kwargs: calls.append(1))
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a], dry_run=True)
    assert calls == []


def test_forced_pass_leaves_the_watch_off(env):
    state_path = enable_watch(env)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    assert state_path.exists()
    state_path.unlink()
    run_pass(env, [a], force=True)
    assert not state_path.exists()


def test_flag_threshold_pass_leaves_the_watch_off(env):
    state_path = enable_watch(env)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    assert state_path.exists()
    state_path.unlink()
    run_pass(env, [a], threshold=THRESHOLD, threshold_source="flag")
    assert not state_path.exists()


def test_only_pass_leaves_the_watch_off(env):
    state_path = enable_watch(env)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    assert state_path.exists()
    state_path.unlink()
    run_pass(env, [a], only="ghost")
    assert not state_path.exists()


def test_cli_parameter_pass_leaves_the_watch_off(env):
    state_path = enable_watch(env)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    run_pass(env, [a])
    assert state_path.exists()
    state_path.unlink()
    run_pass(env, [a], param_sources={"a": {"keep-hours": "cli"}})
    assert not state_path.exists()


def test_unwritable_state_path_leaves_the_pass_completed(env):
    enable_watch(env)
    (env.pressure_log.parent / "disk-watch.json").mkdir()
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    out, err = run_pass(env, [a])
    assert "disk watch failed" in err
    assert "IsADirectoryError" in err


def test_watch_error_recorded_in_state_and_on_stderr(env, monkeypatch):
    enable_watch(env)
    state_path = env.pressure_log.parent / "disk-watch.json"
    state_path.write_text(json.dumps({"below_since": iso(NOW - 30 * HOUR)}), encoding="utf-8")

    def broken_compose(*args, **kwargs):
        raise RuntimeError("planted")

    monkeypatch.setattr(watch, "_compose", broken_compose)
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    out, err = run_pass(env, [a])
    assert "disk watch failed" in err
    assert "RuntimeError: planted" in err
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "RuntimeError: planted" in state["last_error"]


# ── the detached report launcher ───────────────────────────────────────────

def test_report_run_start_is_limited_by_the_gap(tmp_path, monkeypatch):
    started: list = []
    monkeypatch.setattr(watch.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    report_dir = tmp_path / "disk-usage"
    state: dict = {}
    assert watch._start_report_run(report_dir, state, NOW) is True
    assert state["report_run"] == iso(NOW)
    assert watch._start_report_run(report_dir, state, NOW + HOUR) is False
    assert len(started) == 1
    assert watch._start_report_run(report_dir, state, NOW + watch.REPORT_RUN_GAP) is True
    assert len(started) == 2


def test_failed_report_run_still_records_and_blocks_the_gap(tmp_path, monkeypatch):
    def broken(argv, **kw):
        raise OSError("no spawn")

    monkeypatch.setattr(watch.subprocess, "Popen", broken)
    report_dir = tmp_path / "disk-usage"
    state: dict = {}
    assert watch._start_report_run(report_dir, state, NOW) is False
    assert state["report_run"] == iso(NOW)
    assert watch._start_report_run(report_dir, state, NOW + 60) is False


def test_report_run_starts_the_report_script_detached(tmp_path, monkeypatch):
    started: "list[tuple[list, dict]]" = []
    monkeypatch.setattr(watch.subprocess, "Popen",
                        lambda argv, **kw: started.append((argv, kw)))
    report_dir = tmp_path / "disk-usage"
    assert watch._start_report_run(report_dir, {}, NOW) is True
    [(argv, kwargs)] = started
    assert argv[:3] == ["nice", "-n", "19"]
    assert argv[3] == sys.executable
    assert argv[4] == str(Path(watch.__file__).resolve().parent.parent / "disk-usage-report.py")
    assert argv[5:] == ["--out-dir", str(report_dir)]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stdout"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.DEVNULL
