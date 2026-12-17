"""The telemetry prune's schedule wiring: hook-session-due.py carries the
`claude-telemetry-prune.stamp` row (a day), runs `telemetry.py prune --scheduled` as its
producer and stamps only on a completed pass; the `--scheduled` flag is what makes the CLI
append the run record line. The producer runs against the real telemetry.py here, hermetic
through the conftest env pins: HOME for the stamps, `AGENTCTL_TELEMETRY_DB` for the record
(the subprocess inherits both) and `importer.PRUNE_RUNS_ENV` for the run record."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lib.telemetry import emit, importer, store
from telemetry_live_support import query

REAL_SCRIPTS = Path(__file__).resolve().parent.parent

STAMP = "claude-telemetry-prune.stamp"


def _load_hook():
    spec = importlib.util.spec_from_file_location("hook_session_due_schedule", REAL_SCRIPTS / "hook-session-due.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = _load_hook()


def _event(kind: str, days_old: float, session: str = "schedule") -> dict:
    when = datetime.now(timezone.utc) - timedelta(days=days_old)
    stamp = when.isoformat(timespec="microseconds")
    return {"event_id": emit.uuid7(), "session_id": session, "kind": kind,
            "source_key": "test:schedule", "provenance": "live", "time": stamp,
            "fields": {"source_key": "test:schedule", "time": stamp}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    runs = tmp_path / "runs" / "telemetry-prune.runs.jsonl"
    monkeypatch.setenv(importer.PRUNE_RUNS_ENV, str(runs))
    return {"home": home, "runs": runs, "tmp": tmp_path, "monkeypatch": monkeypatch}


def stamp_file(env) -> Path:
    return env["home"] / ".local" / "state" / STAMP


def seed_stamp(env, age_s: float) -> str:
    path = stamp_file(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = repr(time.time() - age_s)
    path.write_text(raw, encoding="utf-8")
    return raw


def run_check(*, dry_run: bool = False, budget: float = 20.0):
    run = hook.Run(dry_run, False, budget)
    hook.check_telemetry_prune(run, STAMP)
    return run


def prune_cli(env, *flags: str):
    return subprocess.run([sys.executable, str(REAL_SCRIPTS / "telemetry.py"), "prune", *flags],
                          capture_output=True, text=True, timeout=60, check=False)


def read_runs(env) -> list:
    if not env["runs"].exists():
        return []
    return [json.loads(line) for line in env["runs"].read_text(encoding="utf-8").splitlines() if line]


# --- the registry row --------------------------------------------------------------------------

def test_the_prune_row_is_registered_at_a_day():
    assert hook.DUE_INTERVALS_S[STAMP] == 24 * 3600
    rows = [name for name, _ in hook.CHECKS if name == STAMP]
    assert rows == [STAMP]
    assert hook.CHECKS[-1] == (STAMP, hook.check_telemetry_prune), "the deleting producer runs last"
    assert hook.PRUNE_CAP_S <= hook.TOTAL_BUDGET_S


# --- a due pass against the real telemetry.py ---------------------------------------------------

def test_a_due_check_prunes_stamps_and_records_the_run(env, capsys):
    doomed, kept = _event("gate", 20), _event("gate", 5)
    store.insert_rows("events", [doomed, kept])
    run_check()
    remaining = {row[0] for row in query("SELECT event_id FROM events")}
    assert doomed["event_id"] not in remaining and kept["event_id"] in remaining
    assert stamp_file(env).exists()
    assert "telemetry prune: the retention pass ran" in capsys.readouterr().err
    lines = read_runs(env)
    assert len(lines) == 1
    assert lines[0]["removed_by_kind"] == {"gate": 1}
    datetime.fromisoformat(lines[0]["timestamp"])


def test_a_recent_stamp_skips_the_prune(env):
    store.insert_rows("events", [_event("gate", 20)])
    stale = seed_stamp(env, 60)
    run_check()
    assert stamp_file(env).read_text(encoding="utf-8") == stale
    assert read_runs(env) == []
    assert query("SELECT COUNT(*) FROM events WHERE kind = 'gate'")[0][0] == 1


def test_dry_run_never_prunes(env):
    store.insert_rows("events", [_event("gate", 20)])
    run_check(dry_run=True)
    assert not (env["home"] / ".local").exists()
    assert read_runs(env) == []
    assert query("SELECT COUNT(*) FROM events WHERE kind = 'gate'")[0][0] == 1


def test_a_failed_producer_keeps_the_stale_stamp(env, capsys, tmp_path):
    fake = tmp_path / "scripts"
    fake.mkdir()
    (fake / "telemetry.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    env["monkeypatch"].setattr(hook, "SCRIPTS_DIR", fake)
    stale = seed_stamp(env, 3 * 24 * 3600)
    run_check()
    assert stamp_file(env).read_text(encoding="utf-8") == stale
    assert read_runs(env) == []
    assert "telemetry prune" not in capsys.readouterr().err


def test_a_killed_producer_keeps_the_stale_stamp(env, tmp_path):
    fake = tmp_path / "scripts"
    fake.mkdir()
    (fake / "telemetry.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    env["monkeypatch"].setattr(hook, "SCRIPTS_DIR", fake)
    stale = seed_stamp(env, 3 * 24 * 3600)
    started = time.monotonic()
    run_check(budget=0.5)
    assert time.monotonic() - started < 10
    assert stamp_file(env).read_text(encoding="utf-8") == stale
    assert read_runs(env) == []


def test_a_missing_producer_leaves_the_check_unstamped(env, tmp_path):
    fake = tmp_path / "scripts"
    fake.mkdir()
    env["monkeypatch"].setattr(hook, "SCRIPTS_DIR", fake)
    run_check()
    assert not stamp_file(env).exists()
    assert read_runs(env) == []


# --- the CLI contract: --scheduled is what writes the run record ---------------------------------

def test_only_scheduled_writes_the_run_record(env):
    store.insert_rows("events", [_event("gate", 20)])
    assert prune_cli(env).returncode == 0
    assert read_runs(env) == []
    store.insert_rows("events", [_event("gate", 20)])
    assert prune_cli(env, "--scheduled").returncode == 0
    lines = read_runs(env)
    assert len(lines) == 1
    assert lines[0]["removed_by_kind"] == {"gate": 1}