"""Production limits, singleton startup and immediate shutdown of the local collector."""
from __future__ import annotations

import json
import os
import signal
import time

import pytest

from lib.telemetry.locks import lease
from lib.telemetry.meter import activity, collect, db, wake, worker


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "test-profile"))
    monkeypatch.setenv("AGENTCTL_TELEMETRY", "off")
    for key in ("AGENTCTL_METER", "PYTEST_CURRENT_TEST", "AGENT_TELEMETRY_TEST", "AGENTCTL_TELEMETRY_DB",
                "AGENTCTL_TELEMETRY_SPOOL", "AGENTCTL_TELEMETRY_SYNTHETIC"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(collect.sources, "suite_root", lambda: None)
    return db.root()


def test_singleton_handoff_and_recovery_without_forwarding_session_secrets(profile, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    calls = []
    monkeypatch.setenv("SESSION_SECRET", "test")
    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    assert not wake.ensure_running()
    assert worker.enable()["started"]
    assert activity.enabled()
    with lease(profile / "worker.lock") as fd:
        assert fd is not None
        assert not wake.ensure_running()
        assert worker.status()["running"]
    assert wake.ensure_running()
    assert len(calls) == 2
    for (argv,), kwargs in calls:
        assert kwargs["start_new_session"] and kwargs["pass_fds"] == (int(argv[-1]),)
        assert kwargs["env"]["CLAUDE_CONFIG_DIR"] == str(profile.parents[1])
        assert "SESSION_SECRET" not in kwargs["env"]
    assert not worker.disable()["enabled"] and not wake.ensure_running()
    assert not worker.status()["running"]


def test_hooks_share_a_recovery_budget_even_after_failed_exec(profile, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    db.private_dir()
    (profile / "enabled").touch()
    calls = []

    def failed(*args, **kwargs):
        calls.append("failed")
        raise OSError("no process slots")

    monkeypatch.setattr(wake.subprocess, "Popen", failed)
    with pytest.raises(OSError):
        wake.ensure_running(automatic=True)
    monkeypatch.setattr(wake.subprocess, "Popen", lambda *a, **kw: calls.append("ok"))
    assert not wake.ensure_running(automatic=True)
    assert calls == ["failed"]
    prior = time.time() - worker.PERIOD - 1
    lock = profile / "worker.lock"
    os.utime(lock, (prior, prior))
    with lease(lock) as fd:
        assert fd is not None
        assert not wake.ensure_running(automatic=True)
    assert wake.ensure_running(automatic=True)
    assert not wake.ensure_running(automatic=True)
    assert worker.enable()["started"]
    worker.disable()
    assert not wake.ensure_running(automatic=True)
    assert calls == ["failed", "ok", "ok"]


def test_synthetic_environment_cannot_enable_real_work(profile, monkeypatch):
    monkeypatch.setenv("AGENTCTL_METER", "off")
    with pytest.raises(ValueError):
        worker.enable()
    assert not (profile / "enabled").exists()


@pytest.mark.parametrize("sig,reason", [(signal.SIGPROF, "cpu"), (signal.SIGALRM, "wall")])
def test_interrupt_rolls_back_page_and_releases_lock(profile, monkeypatch, sig, reason):
    collect.collect(initialize=True)
    stream = profile / "activity-20260203.jsonl"
    stream.write_text('{"kind":"command","id":"a","ts_ms":100}\n')

    def interrupt(*args):
        signal.raise_signal(sig)

    before = signal.getsignal(sig)
    with monkeypatch.context() as scoped:
        scoped.setattr(collect.ingest, "consume", interrupt)
        result = worker.tick()
    assert signal.getsignal(sig) == before
    assert result["limit"] == reason and result["interrupted"]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert not worker.tick()["limit"]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_failure_sleeps_until_next_period_and_disable_signals_sleeper(profile, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    db.private_dir()
    (profile / "enabled").touch()
    os.mkfifo(profile / "notify")
    fd = os.open(profile / "notify", os.O_RDWR | os.O_NONBLOCK)
    waits = []

    def fail(**kw):
        raise MemoryError("not written to status")

    def wake_for_stop(readers, writers, errors, timeout):
        waits.append(timeout)
        worker.disable()
        return readers, [], []

    monkeypatch.setattr(worker, "tick", fail)
    monkeypatch.setattr(worker.select, "select", wake_for_stop)
    try:
        worker._serve(profile, fd)
    finally:
        os.close(fd)
    assert len(waits) == 1 and worker.PERIOD - 10 <= waits[0] <= worker.PERIOD
    assert worker._last(profile)["error"] == "MemoryError"
    assert "not written" not in (profile / "worker.json").read_text()


def test_overdue_queue_warns_only_after_two_increases(profile):
    now = time.time()
    collect.collect(initialize=True)
    with db.connect(write=True) as conn, conn:
        for i in range(3):
            start = now - (2 - i) * worker.PERIOD
            row = dict(started=start, queue=dict(oldest=now - 1500, bytes=i + 1))
            conn.execute("INSERT INTO attempts(started,summary) VALUES(?,?)", (start, json.dumps(row)))
    assert "overdue_queue_growing" in worker.status()["warnings"]
    collect.collect()
    assert not worker.status()["warnings"]
