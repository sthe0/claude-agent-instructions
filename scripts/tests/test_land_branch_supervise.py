"""Tests for land-branch.py --supervise — the detached retry-on-transient mode.

Exercises the three pure pieces separately (the unit the supervisor loop adds
on top of the already-tested landing itself): refusal classification, the
supervised retry loop (with fake spawn/sleep seams — no forking, no git), and
the child argv reconstruction. The double-fork itself is one system call away
from the loop and is covered by the landing path it re-invokes.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "land-branch.py"


def _load():
    spec = importlib.util.spec_from_file_location("land_branch_supervise", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass() needs the module registered
    spec.loader.exec_module(mod)
    return mod


land_branch = _load()


def _args(**overrides):
    """The parsed-args namespace _supervise helpers expect, as argparse would build it."""
    base = {
        "repo_dir": ".", "branch": None, "trunk": "main", "remote": "origin",
        "check": False, "remote_only": False, "keep_branch": False,
        "smoke_waiver": None, "smoke_timeout": 900, "smoke_model": None,
        "suite_waiver": None, "suite_timeout": None, "session": None,
        "stage": [], "supervise": True, "supervise_attempts": 3,
        "supervise_retry_sleep": 300,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


# ── refusal classification ──────────────────────────────────────────────────

def test_slot_queue_expiry_is_transient():
    assert land_branch._is_transient_refusal(
        "no test slots came free within 14400 s (held by pid 1)"
    )


def test_unavailable_gate_record_is_transient():
    assert land_branch._is_transient_refusal(
        "suite gate: UNAVAILABLE (slots busy)"
    )


def test_structural_refusals_are_not_transient():
    assert not land_branch._is_transient_refusal(
        "NOT-LANDABLE: non-fast-forward: main is not an ancestor"
    )
    assert not land_branch._is_transient_refusal("[land-branch] push FAILED: rejected")
    assert not land_branch._is_transient_refusal("")


def test_earlyoom_kill_of_a_queued_child_is_transient():
    # Proven collateral (2026-12-10 22:09): earlyoom SIGTERMed a waiter parked
    # in the slot queue — bash reported 143, subprocess reports the signal.
    assert land_branch._is_earlyoom_collateral(
        -15, "test slots: waiting for 12 of 12 in /tmp/core-test-slots-25584")
    assert land_branch._is_earlyoom_collateral(
        143, "test slots: waiting for 12 of 12")


def test_earlyoom_kill_of_a_child_outside_the_queue_is_transient():
    # Proven twice on 2026-12-12 (23:53, 23:57): kills landed minutes after
    # launch, right past the fold, far from any queue. Nothing legitimate in
    # this pipeline ever SIGTERMs the child, so a child-side SIGTERM is
    # earlyoom collateral in whatever phase it lands.
    assert land_branch._is_earlyoom_collateral(-15, "")
    assert land_branch._is_earlyoom_collateral(143, "SUITE: running")


def test_other_kills_are_structural():
    # Not a SIGTERM, and not a kill at all.
    assert not land_branch._is_earlyoom_collateral(2, "test slots: waiting")
    assert not land_branch._is_earlyoom_collateral(-9, "test slots: waiting")


def test_earlyoom_kill_then_land(tmp_path):
    spawn, calls = _fake_spawn([
        (-15, "test slots: waiting for 12 of 12"),
        (0, "[land-branch] landed feature onto main"),
    ])
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=3, retry_sleep_s=300, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 0
    assert len(calls) == 2  # the killed waiter retried, the retry landed
    assert sleeps == [300]
    assert "status=LANDED" in _read_state(tmp_path)


def test_spawn_env_is_unbuffered_so_a_killed_childs_evidence_survives():
    # A directly SIGTERM'd child loses its block buffer (proven 2026-12-12
    # 12:24: earlyoom shot a landing child; 46 min of work captured as zero
    # bytes, the queue-wait evidence gone with it). The retry predicates
    # read the capture, so the whole child tree must run unbuffered.
    assert land_branch._landing_env() == {**os.environ, "PYTHONUNBUFFERED": "1"}


# ── the supervised loop (fake spawn / sleep seams) ──────────────────────────

def _fake_spawn(results):
    """Returns a spawn seam yielding (rc, output) per call and recording logs."""
    calls = []

    def spawn(argv, log_file, env=None):
        calls.append(list(argv))
        rc, output = results.pop(0)
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(output)
        return rc, output

    return spawn, calls


def _read_state(tmp_path):
    return (tmp_path / "state").read_text()


def test_retry_then_land(tmp_path):
    spawn, calls = _fake_spawn([
        (2, "no test slots came free within 14400 s"),
        (0, "[land-branch] landed feature onto main"),
    ])
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=3, retry_sleep_s=300, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 0
    assert len(calls) == 2
    assert sleeps == [300]
    assert "status=LANDED" in _read_state(tmp_path)
    log = (tmp_path / "log").read_text()
    assert "=== attempt 1 exit 2" in log
    assert "=== attempt 2 exit 0" in log


def test_structural_failure_stops_at_once(tmp_path):
    spawn, calls = _fake_spawn([
        (2, "NOT-LANDABLE: non-fast-forward: main is not an ancestor"),
    ])
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=3, retry_sleep_s=300, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 1
    assert len(calls) == 1  # never auto-retried
    assert sleeps == []
    assert "status=FAILED" in _read_state(tmp_path)


def test_all_transient_gives_up_after_attempts(tmp_path):
    spawn, calls = _fake_spawn([
        (2, "no test slots came free within 14400 s"),
        (2, "suite gate: UNAVAILABLE"),
    ])
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=2, retry_sleep_s=5, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 2
    assert len(calls) == 2
    assert sleeps == [5]  # no sleep after the final attempt
    assert "status=GAVE_UP" in _read_state(tmp_path)


def test_state_records_supervisor_pid(tmp_path):
    spawn, _ = _fake_spawn([(0, "landed")])

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=1, retry_sleep_s=0, spawn=spawn, sleep=lambda s: None,
    )
    assert rc == 0
    line = _read_state(tmp_path)
    assert f"supervisor_pid={land_branch.os.getpid()}" in line  # the waiter's handle


# ── child argv reconstruction ────────────────────────────────────────────────

def test_landing_argv_strips_supervise_flags_and_forwards_flags():
    args = _args(
        branch="feature", repo_dir="/repo", remote_only=True, smoke_waiver="slots busy",
        smoke_model="haiku", suite_waiver="w", suite_timeout=600,
        session="sid", stage=[1, 2], smoke_timeout=120,
    )
    argv = land_branch._landing_argv(args)

    assert "--supervise" not in argv
    assert "--supervise-attempts" not in argv
    assert "--supervise-retry-sleep" not in argv
    assert argv[:4] == ["-C", "/repo", "--trunk", "main"]
    assert "--branch" in argv and argv[argv.index("--branch") + 1] == "feature"
    assert "--remote-only" in argv
    assert "--smoke-waiver" in argv and argv[argv.index("--smoke-waiver") + 1] == "slots busy"
    assert "--smoke-model" in argv
    assert "--suite-waiver" in argv
    assert "--suite-timeout" in argv and argv[argv.index("--suite-timeout") + 1] == "600"
    assert "--session" in argv and argv[argv.index("--session") + 1] == "sid"
    assert "--stage=1" in argv and "--stage=2" in argv
    # The explicit smoke timeout is forwarded, never silently defaulted.
    assert "--smoke-timeout" in argv and argv[argv.index("--smoke-timeout") + 1] == "120"


def test_landing_argv_minimal():
    argv = land_branch._landing_argv(_args())

    assert argv == ["-C", ".", "--trunk", "main", "--remote", "origin",
                    "--smoke-timeout", "900"]


# ── CLI guard: --supervise refuses --check ──────────────────────────────────

def test_supervise_with_check_refused(tmp_path):
    rc = land_branch.main(["--supervise", "--check", "--branch", "feature",
                           "--trunk", "main"])

    assert rc == 2
