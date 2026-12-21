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
