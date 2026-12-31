"""verify-final's session green-check cache, dedupe, worker budget and run events.

R1  each distinct (venue tree identity, command, expected_exit) runs at most once per
    invocation; a check whose tree cannot be identified is never grouped or cached;
    greens land in SessionState.check_cache and serve a later run only for a
    final_check byte-identical to a stage verify_command or declaring cacheable.
R5  re-runs go concurrently under verify-final-parallel-max and a pytest `-n` worker
    budget; a lone check always starts; an injected runner is always serial.
R7  every admitted verify-final appends verify_final_check + verify_final_run events.
A heavy operation of the telemetry work runs alone under a parallel verify-final, and a check
    the machine could not start is told from one that failed, and is tried once more.
"""
from __future__ import annotations

import importlib
import json
import os
import shlex
import subprocess
import threading
import time
from argparse import Namespace

import pytest

from agentctl import cli
from agentctl import cli_final
from agentctl.dispatch import RunResult
from conftest import patch_cli_name
from lib import test_slots
from lib.telemetry import acceptance_suite as suite
from lib.telemetry.meter import activity
from test_telemetry_acceptance_suite import _squatter
from agentctl.plan import parse_plan
from agentctl.state import (
    Actor,
    Criterion,
    CriterionType,
    FinalCheck,
    GateRecord,
    Means,
    Node,
    Outcome,
    Partition,
    Route,
    SessionState,
    Stage,
    StageStatus,
    Subject,
    WeightClass,
)

class _LazyCheckCache:
    """agentctl.check_cache, imported on first use, so that against a tree without it
    each test fails on its own assertion instead of the module failing to collect."""

    def __getattr__(self, name):
        return getattr(importlib.import_module("agentctl.check_cache"), name)


check_cache = _LazyCheckCache()

HEAD = "deadbeef12345678"


def ns(**kw):
    return Namespace(**kw)


class _Clock:
    """The clock a test hands to the modules that read the time; the test moves it by hand."""

    def __init__(self, now=100.0):
        self.now = now

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 1_700_000_000.0 + self.now


class _Runner:
    """Git identity probes plus bash checks. `exits` maps a command substring to its
    exit code; `delay` makes every bash call take that long; concurrency is recorded.
    `script` answers each call of a command from its list in order, as
    (seconds taken, exit code, stdout): the seconds are moved on `clock`, and `delay` is waited
    for real by every call alike."""

    def __init__(self, head=HEAD, exits=None, delay=0.0, identifiable=True, script=None, clock=None):
        self.head = head
        self.exits = exits or {}
        self.delay = delay
        self.identifiable = identifiable
        self.clock = clock or _Clock()
        self.script = {command: list(answers) for command, answers in (script or {}).items()}
        self.bash_calls: list[str] = []
        self.head_probes = 0
        self.running = 0
        self.peak = 0
        self._lock = threading.Lock()

    def __call__(self, argv, *, timeout=None, stdin=""):
        git_argv = argv[argv.index("git"):] if argv[:1] == ["env"] and "git" in argv else argv
        if git_argv[:1] == ["git"]:
            if "rev-parse" in git_argv:
                if "--git-path" in git_argv:
                    return RunResult(0, stdout=".git/index", stderr="")
                self.head_probes += 1
                if not self.identifiable:
                    return RunResult(128, stdout="", stderr="no repo")
                return RunResult(0, stdout=self.head, stderr="")
            if "write-tree" in git_argv:
                return RunResult(0, stdout=f"tree-of-{self.head}", stderr="")
            return RunResult(0, stdout="", stderr="")
        if argv[:2] == ["bash", "-c"]:
            with self._lock:
                self.bash_calls.append(argv[2])
                self.running += 1
                self.peak = max(self.peak, self.running)
            try:
                code, out = self._answer(argv[2])
            finally:
                with self._lock:
                    self.running -= 1
            return RunResult(code, stdout=out, stderr="")
        raise AssertionError(f"unexpected call: {argv}")

    def _answer(self, command: str) -> tuple[int, str]:
        """(exit code, stdout) of one call of `command`. A call with no scripted answer left
        is an error of the test, never a quiet pass."""
        time.sleep(self.delay)
        answers = self.script.get(command)
        if answers is None:
            return next((c for sub, c in self.exits.items() if sub in command), 0), ""
        seconds, code, out = answers.pop(0)
        self.clock.now += seconds
        return code, out

    def ran(self, command: str) -> int:
        return sum(1 for call in self.bash_calls if call.endswith(command))


def _stage(index, command):
    return Stage(
        index=index, title=f"s{index}",
        subject=Subject(material="m", result="tests pass"),
        means=Means(means="pytest", method="run"),
        actor=Actor(executor="in_thread"),
        criterion=Criterion(
            criterion_type=CriterionType.MEASURABLE.value, done_criterion="passes",
            verify_command=command, expected_exit=0,
        ),
        outcome=Outcome(status=StageStatus.PASSED.value),
    )


def _verifying(store, sid, stage_commands=("pytest -q",), final_checks=(), **extra):
    state = SessionState(
        session_id=sid, task_id="t",
        weight_class=WeightClass.SUBSTANTIVE.value, route=Route.SPAWN.value,
        node=Node.VERIFYING.value,
        approval=GateRecord("plan_approval", armed=True, passed=True),
        partition=Partition(m1=True, verdict="recommended"),
        stages=[_stage(i, c) for i, c in enumerate(stage_commands, 1)],
        final_check=list(final_checks), **extra,
    )
    store.save(state)
    return state


def _verify(store, sid, runner):
    return cli.cmd_verify_final(ns(session=sid), store=store, runner=runner)


def _again(store, sid):
    state = store.load(sid)
    state.node = Node.VERIFYING.value
    state.resolution = GateRecord("resolution", armed=False, passed=False)
    store.save(state)


def _events(store, sid, name):
    return [e for e in store.load(sid).history if e["event"] == name]


# --- R1: dedupe and the session cache --------------------------------------------

def test_r1_final_check_identical_to_stage_command_runs_once(store):
    _verifying(store, "r1-dedup", ["pytest -q"], [FinalCheck(command="pytest -q")])
    runner = _Runner()
    d = _verify(store, "r1-dedup", runner)
    assert d.ok is True, d.detail
    assert runner.ran("pytest -q") == 1
    decisions = [(e["check"], e["decision"], e["reason"]) for e in _events(store, "r1-dedup", "verify_final_check")]
    assert decisions == [
        ("stage:1", "miss", "no_cached_green"),
        ("final_check:1", "dedup", "same_as:stage:1"),
    ]


def test_r1_failing_check_fails_its_duplicate_too(store):
    _verifying(store, "r1-dup-fail", ["pytest -q"], [FinalCheck(command="pytest -q", label="again")])
    runner = _Runner(exits={"pytest -q": 3})
    d = _verify(store, "r1-dup-fail", runner)
    assert d.ok is False
    assert runner.ran("pytest -q") == 1
    assert d.data["failures"] == [
        "stage 1: exit 3 != 0 (pytest -q)",
        "final_check 'again': exit 3 != 0",
    ]


def test_r1_green_rerun_is_cached_and_serves_the_next_verify_final(store):
    _verifying(store, "r1-cache", ["pytest -q"])
    first = _Runner()
    assert _verify(store, "r1-cache", first).ok is True
    assert first.ran("pytest -q") == 1
    assert len(store.load("r1-cache").check_cache) == 1

    _again(store, "r1-cache")
    second = _Runner()
    assert _verify(store, "r1-cache", second).ok is True
    assert second.bash_calls == []
    last = _events(store, "r1-cache", "verify_final_check")[-1]
    assert (last["decision"], last["reason"]) == ("hit", "session_cache")


def test_r1_non_cacheable_final_check_reruns_despite_cached_greens(store):
    _verifying(store, "r1-noncache", ["pytest -q"], [FinalCheck(command="make smoke")])
    _verify(store, "r1-noncache", _Runner())
    _again(store, "r1-noncache")
    second = _Runner()
    assert _verify(store, "r1-noncache", second).ok is True
    assert second.ran("make smoke") == 1
    assert second.ran("pytest -q") == 0
    reasons = {e["check"]: (e["decision"], e["reason"]) for e in _events(store, "r1-noncache", "verify_final_check")[-2:]}
    assert reasons["final_check:1"] == ("miss", "not_cacheable")


def test_r1_cacheable_final_check_is_served_from_the_cache(store):
    _verifying(store, "r1-flag", ["pytest -q"], [FinalCheck(command="make smoke", cacheable=True)])
    _verify(store, "r1-flag", _Runner())
    _again(store, "r1-flag")
    second = _Runner()
    assert _verify(store, "r1-flag", second).ok is True
    assert second.bash_calls == []


def test_r1_moved_tree_misses_the_cache(store):
    _verifying(store, "r1-moved", ["pytest -q"])
    _verify(store, "r1-moved", _Runner(head=HEAD))
    _again(store, "r1-moved")
    moved = _Runner(head="cafebabe00000000")
    assert _verify(store, "r1-moved", moved).ok is True
    assert moved.ran("pytest -q") == 1


def test_r1_unidentifiable_tree_is_never_grouped_or_cached(store):
    _verifying(store, "r1-none", ["pytest -q"], [FinalCheck(command="pytest -q")])
    runner = _Runner(identifiable=False)
    assert _verify(store, "r1-none", runner).ok is True
    assert runner.ran("pytest -q") == 2
    assert store.load("r1-none").check_cache == {}
    reasons = {e["reason"] for e in _events(store, "r1-none", "verify_final_check")}
    assert reasons == {"identity_unavailable"}


def test_r1_red_result_is_not_cached(store):
    _verifying(store, "r1-red", ["pytest -q"])
    assert _verify(store, "r1-red", _Runner(exits={"pytest -q": 1})).ok is False
    assert store.load("r1-red").check_cache == {}


def test_r1_tree_identity_is_taken_once_per_venue_directory(store):
    _verifying(store, "r1-probe", ["pytest -q", "make lint"], [FinalCheck(command="make smoke")])
    runner = _Runner()
    assert _verify(store, "r1-probe", runner).ok is True
    assert runner.head_probes == 1


def test_r1_same_command_in_two_venues_runs_in_both(store, tmp_path):
    delivery, root = tmp_path / "delivery", tmp_path / "root"
    delivery.mkdir()
    root.mkdir()
    _verifying(
        store, "r1-venues", ["pytest -q"], [FinalCheck(command="pytest -q", venue="repo_root")],
        delivery_worktree=str(delivery), repo_root=str(root),
    )
    runner = _Runner()
    assert _verify(store, "r1-venues", runner).ok is True
    assert runner.ran("pytest -q") == 2
    assert [e["decision"] for e in _events(store, "r1-venues", "verify_final_check")] == ["miss", "miss"]
    assert len(store.load("r1-venues").check_cache) == 2

    _again(store, "r1-venues")
    second = _Runner()
    assert _verify(store, "r1-venues", second).ok is True
    assert second.bash_calls == []


def test_r1_check_key_depends_on_the_venue():
    assert check_cache.check_key("/a", "t", "pytest -q", 0) != check_cache.check_key("/b", "t", "pytest -q", 0)


def test_r1_non_cacheable_green_is_not_stored(store):
    _verifying(store, "r1-nostore", ["pytest -q"], [FinalCheck(command="make smoke")])
    _verify(store, "r1-nostore", _Runner())
    labels = {entry["label"] for entry in store.load("r1-nostore").check_cache.values()}
    assert labels == {"stage 1"}


def test_r1_final_check_cacheable_loads_from_a_plan():
    data = {
        "meta": {"task_id": "t", "goal": "g", "done_criterion": "d", "criterion_type": "measurable"},
        "stage": [{
            "index": 1, "title": "t", "executor": "in_thread",
            "expected_result_image": "img", "done_criterion": "d",
        }],
        "final_check": [{"command": "make smoke", "cacheable": True}, {"command": "make lint"}],
    }
    doc = parse_plan(data, strict=False)
    assert [fc.cacheable for fc in doc.meta.final_check] == [True, False]
    data["final_check"][0]["cacheable"] = "yes"
    with pytest.raises(Exception, match="cacheable must be a boolean"):
        parse_plan(data, strict=False)


def test_r1_cacheable_survives_the_state_round_trip(store):
    _verifying(store, "r1-roundtrip", ["pytest -q"], [FinalCheck(command="make smoke", cacheable=True)])
    assert store.load("r1-roundtrip").final_check[0].cacheable is True


def test_r1_older_final_check_without_cacheable_loads_as_false():
    assert FinalCheck.from_dict({"command": "x", "expected_exit": 0}).cacheable is False


# --- R5: worker budget and concurrency cap ----------------------------------------

def _real_runner(monkeypatch, runner, *, parallel, budget):
    """Route the engine's own (runner=None) subprocess path through `runner`."""
    patch_cli_name(monkeypatch, "subprocess_runner", runner)    # Literal env names, no check_cache attribute: a behaviour test must reach the
    # engine only through the CLI, so at a tree without check_cache it fails on its
    # own assertion. The budget override makes the machine's load irrelevant.
    monkeypatch.setenv("AGENTCTL_VERIFY_FINAL_PARALLEL", str(parallel))
    monkeypatch.setenv("AGENTCTL_VERIFY_FINAL_CPU_BUDGET", str(budget))


def _two_checks(store, sid, cmd_a="make a", cmd_b="make b"):
    _verifying(store, sid, [cmd_a], [FinalCheck(command=cmd_b)])


def test_r5_two_reruns_overlap_under_cap_two(store, monkeypatch):
    _two_checks(store, "r5-par")
    runner = _Runner(delay=0.2)
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    assert _verify(store, "r5-par", None).ok is True
    assert runner.peak == 2
    assert _events(store, "r5-par", "verify_final_run")[-1]["parallelism"] == 2


def test_r5_parallel_one_is_serial(store, monkeypatch):
    _two_checks(store, "r5-serial")
    runner = _Runner(delay=0.1)
    _real_runner(monkeypatch, runner, parallel=1, budget=8)
    assert _verify(store, "r5-serial", None).ok is True
    assert runner.peak == 1
    assert len(runner.bash_calls) == 2


def test_final_timings_keep_scheduler_queue_and_execution_separate(store, monkeypatch):
    _two_checks(store, "phases")
    runner = _Runner(delay=0.05)
    _real_runner(monkeypatch, runner, parallel=1, budget=8)
    assert _verify(store, "phases", None).ok
    first, second = [c["timings"] for c in _events(store, "phases", "verify_final_check")]
    assert second["schedule_s"] >= first["execution_s"] >= 0.045
    assert second["decision_s"] > first["decision_s"]
    assert second["execution_s"] == second["shell_s"]
    assert "slot_wait_s" not in second
    run = _events(store, "phases", "verify_final_run")[-1]
    phases = run["timings"]
    assert phases["plan_s"] >= phases["lookup_s"] >= 0
    assert 0 <= phases["identity_s"] <= phases["plan_s"]
    assert phases["run_s"] >= 0.09 and phases["record_s"] >= 0
    assert run["duration_s"] + 0.001 >= second["decision_s"]


def test_negative_control_carries_a_reason_instead_of_attempting_shared_reuse(store, monkeypatch):
    state = _verifying(store, "control", ["pytest scripts/tests/test_something.py"])
    state.stages[0].criterion.negative_control = "false"
    store.save(state)
    runner = _Runner()
    _real_runner(monkeypatch, runner, parallel=1, budget=8)
    assert _verify(store, "control", None).ok
    event = _events(store, "control", "verify_final_check")[0]
    assert event["pytest_reuse"] == {"fallback": "negative_control"}
    assert event["decision"] == "miss" and len(runner.bash_calls) == 1


def test_r5_injected_runner_is_always_serial(store, monkeypatch):
    _two_checks(store, "r5-inject")
    monkeypatch.setenv("AGENTCTL_VERIFY_FINAL_PARALLEL", "4")
    runner = _Runner(delay=0.1)
    assert _verify(store, "r5-inject", runner).ok is True
    assert runner.peak == 1


def test_r5_budget_below_two_weights_keeps_pytest_checks_apart(store, monkeypatch):
    _two_checks(store, "r5-budget", "pytest -q -n 4 a", "pytest -q -n 4 b")
    runner = _Runner(delay=0.1)
    _real_runner(monkeypatch, runner, parallel=2, budget=4)
    assert _verify(store, "r5-budget", None).ok is True
    assert runner.peak == 1


def test_r5_budget_covering_both_weights_overlaps_pytest_checks(store, monkeypatch):
    _two_checks(store, "r5-wide", "pytest -q -n 4 a", "pytest -q -n 4 b")
    runner = _Runner(delay=0.2)
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    assert _verify(store, "r5-wide", None).ok is True
    assert runner.peak == 2


def test_r5_lone_check_runs_when_budget_below_weight(store, monkeypatch):
    _two_checks(store, "r5-lone", "pytest -q -n 4 a", "pytest -q -n 4 b")
    runner = _Runner(delay=0.05)
    _real_runner(monkeypatch, runner, parallel=2, budget=0)
    d = _verify(store, "r5-lone", None)
    assert d.ok is True, d.detail
    assert len(runner.bash_calls) == 2
    assert runner.peak == 1


def test_r5_run_bounded_starts_a_job_heavier_than_the_budget_when_none_runs():
    done = []
    jobs = [check_cache.Job(5, (lambda i=i: done.append(i) or i)) for i in range(3)]
    results, peak = check_cache.run_bounded(jobs, cap=2, budget=1)
    assert results == [0, 1, 2]
    assert peak == 1


@pytest.mark.parametrize("cap", [1, 2])
def test_r5_run_bounded_turns_a_raising_job_into_its_error_result(cap):
    def boom():
        raise RuntimeError("kaput")

    jobs = [check_cache.Job(1, boom), check_cache.Job(1, lambda: "fine")]
    results, _ = check_cache.run_bounded(jobs, cap=cap, budget=4, on_error=lambda exc: f"err:{exc}")
    assert results == ["err:kaput", "fine"]
    with pytest.raises(RuntimeError):
        check_cache.run_bounded(jobs, cap=cap, budget=4)


@pytest.mark.parametrize("parallel", [1, 2])
def test_r5_raising_check_fails_the_run_and_still_logs_it(store, monkeypatch, parallel):
    class _Raising(_Runner):
        def __call__(self, argv, **kw):
            if argv[:2] == ["bash", "-c"] and argv[2].endswith("make a"):
                raise OSError("spawn failed")
            return super().__call__(argv, **kw)

    _two_checks(store, f"r5-raise-{parallel}")
    runner = _Raising()
    _real_runner(monkeypatch, runner, parallel=parallel, budget=8)
    d = _verify(store, f"r5-raise-{parallel}", None)
    assert d.ok is False
    assert d.data["failures"] == ["stage 1: raised OSError: spawn failed (make a)"]
    run = _events(store, f"r5-raise-{parallel}", "verify_final_run")
    assert [r["outcome"] for r in run] == ["failed"]
    first = _events(store, f"r5-raise-{parallel}", "verify_final_check")[0]
    assert first["exit"] is None
    assert "spawn failed" in first["reason"]
    assert store.load(f"r5-raise-{parallel}").check_cache == {}


def test_r5_failures_keep_check_order_when_completion_order_differs(store, monkeypatch):
    class _SlowFirst(_Runner):
        def __call__(self, argv, **kw):
            if argv[:2] == ["bash", "-c"] and argv[2].endswith("make a"):
                time.sleep(0.3)
            return super().__call__(argv, **kw)

    _two_checks(store, "r5-order")
    runner = _SlowFirst(exits={"make a": 1, "make b": 2})
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    d = _verify(store, "r5-order", None)
    assert d.data["failures"] == [
        "stage 1: exit 1 != 0 (make a)",
        "final_check 'make b': exit 2 != 0",
    ]
    assert [e["check"] for e in _events(store, "r5-order", "verify_final_check")] == ["stage:1", "final_check:1"]


@pytest.mark.parametrize("command, cpus, weight", [
    ("pytest -q -n 4 tests", 12, 4),
    ("pytest -q -n4 tests", 12, 4),
    ("pytest --numprocesses=3 tests", 12, 3),
    ("python3 -m pytest -n auto tests", 12, 12),
    ("python3 -m pytest -n logical tests", 6, 6),
    ("export LC_ALL=C && bash scripts/cap-run.sh -- python3 -m pytest -q -n 4 x && echo done", 12, 4),
    ("pytest -q tests", 12, 1),
    ("make smoke -n 8", 12, 1),
])
def test_r5_pytest_weight_is_its_n_value(command, cpus, weight):
    assert check_cache.pytest_weight(command, cpus) == weight


def test_scheduler_uses_the_same_cpu_share_for_implicit_parallelism(monkeypatch):
    monkeypatch.delenv(check_cache.CPU_BUDGET_ENV, raising=False)
    monkeypatch.setattr(check_cache.test_slots, "available_cpus", lambda: 9)
    monkeypatch.setattr(check_cache.os, "getloadavg", lambda: (1.0, 1.0, 1.0))
    assert check_cache.scheduling_limits() == (9, 3, 3)
    for cmd in ("pytest", "python3 -m pytest scripts/tests/ -q", "pytest scripts/tests -k fast"):
        assert check_cache.pytest_weight(cmd, 9, suite_workers=3) == 3
    for cmd in ("pytest -n0 scripts/tests", "pytest scripts/tests/test_x.py", "pytest --co scripts/tests"):
        assert check_cache.pytest_weight(cmd, 9, suite_workers=3) == 1
    monkeypatch.setattr(check_cache.os, "getloadavg", lambda: (12.0, 1.0, 1.0))
    assert check_cache.scheduling_limits() == (9, 0, 3)


def test_r5_cap_and_budget_resolution():
    assert check_cache.resolve_cap(2, {}) == 2
    assert check_cache.resolve_cap(2, {check_cache.PARALLEL_ENV: "1"}) == 1
    assert check_cache.resolve_cap(2, {check_cache.PARALLEL_ENV: "junk"}) == 2
    assert check_cache.resolve_cap(0, {}) == 1
    assert check_cache.resolve_cap(2, {check_cache.PARALLEL_ENV: "--5"}) == 2
    assert check_cache.resolve_budget(12, 3.5, {check_cache.CPU_BUDGET_ENV: "²"}) == 8
    assert check_cache.resolve_budget(12, 3.5, {}) == 8
    assert check_cache.resolve_budget(12, 40.0, {}) == 0
    assert check_cache.resolve_budget(12, 3.5, {check_cache.CPU_BUDGET_ENV: "5"}) == 5


def test_r5_config_declares_two_as_the_default_cap():
    from agentctl.config import Thresholds, parse_config_md
    from pathlib import Path
    repo_config = Path(__file__).resolve().parents[2] / "config.md"
    assert Thresholds(parse_config_md(repo_config)).verify_final_parallel_max() == 2
    assert Thresholds({}).verify_final_parallel_max() == 1


# --- R7: verify_final_check / verify_final_run events -----------------------------

def test_r7_pass_appends_one_check_event_per_check_and_a_run_event(store):
    _verifying(store, "r7-pass", ["pytest -q"], [FinalCheck(command="make smoke")])
    assert _verify(store, "r7-pass", _Runner()).ok is True
    checks = _events(store, "r7-pass", "verify_final_check")
    assert [(c["check"], c["decision"], c["exit"]) for c in checks] == [
        ("stage:1", "miss", 0), ("final_check:1", "miss", 0),
    ]
    assert all(set(c) >= {"venue", "reason", "duration_s"} for c in checks)
    run = _events(store, "r7-pass", "verify_final_run")
    assert len(run) == 1
    assert run[0]["outcome"] == "passed"
    assert run[0]["counts"] == {"hit": 0, "narrowed": 0, "dedup": 0, "miss": 2}
    assert run[0]["parallelism"] == 1
    assert run[0]["duration_s"] >= 0
    assert len(_events(store, "r7-pass", "verify_final")) == 1


def test_r7_failure_appends_events_with_the_failing_exit(store):
    _verifying(store, "r7-fail", ["pytest -q"])
    d = _verify(store, "r7-fail", _Runner(exits={"pytest -q": 4}))
    assert d.ok is False
    assert _events(store, "r7-fail", "verify_final_check")[0]["exit"] == 4
    assert _events(store, "r7-fail", "verify_final_run")[0]["outcome"] == "failed"
    assert _events(store, "r7-fail", "verify_final") == []


def test_r7_venue_refusal_appends_a_refused_run_event(store, tmp_path):
    _verifying(store, "r7-refuse", ["pytest -q"], delivery_worktree=str(tmp_path / "gone"))
    d = _verify(store, "r7-refuse", _Runner())
    assert d.action == "declare"
    run = _events(store, "r7-refuse", "verify_final_run")
    assert [r["outcome"] for r in run] == ["refused"]
    refused = _events(store, "r7-refuse", "verify_final_check")[-1]
    assert (refused["decision"], refused["reason"]) == ("miss", "refused")


def test_r7_cache_hit_and_dedup_are_reported_with_counts(store):
    _verifying(store, "r7-counts", ["pytest -q", "pytest -q"], [FinalCheck(command="pytest -q")])
    _verify(store, "r7-counts", _Runner())
    run = _events(store, "r7-counts", "verify_final_run")[-1]
    assert run["counts"] == {"hit": 0, "narrowed": 0, "dedup": 2, "miss": 1}
    _again(store, "r7-counts")
    _verify(store, "r7-counts", _Runner())
    run = _events(store, "r7-counts", "verify_final_run")[-1]
    assert run["counts"] == {"hit": 1, "narrowed": 0, "dedup": 2, "miss": 0}


def test_r7_hit_records_no_exit_and_dedup_keeps_the_copied_exit(store):
    _verifying(store, "r7-exit", ["pytest -q"], [FinalCheck(command="pytest -q")])
    _verify(store, "r7-exit", _Runner())
    assert [c["exit"] for c in _events(store, "r7-exit", "verify_final_check")] == [0, 0]
    _again(store, "r7-exit")
    _verify(store, "r7-exit", _Runner())
    hit, dedup = _events(store, "r7-exit", "verify_final_check")[-2:]
    assert (hit["decision"], hit["exit"]) == ("hit", None)
    assert (dedup["decision"], dedup["exit"]) == ("dedup", None)


def test_r7_dedup_of_a_failing_check_keeps_its_real_exit(store):
    _verifying(store, "r7-dupexit", ["pytest -q"], [FinalCheck(command="pytest -q")])
    _verify(store, "r7-dupexit", _Runner(exits={"pytest -q": 4}))
    assert [c["exit"] for c in _events(store, "r7-dupexit", "verify_final_check")] == [4, 4]


def test_r7_gate_blocked_call_writes_no_verify_final_events(store):
    state = _verifying(store, "r7-gated", ["pytest -q"])
    state.stages[0].outcome = Outcome(status=StageStatus.PENDING.value)
    store.save(state)
    d = _verify(store, "r7-gated", _Runner())
    assert d.ok is False
    assert _events(store, "r7-gated", "verify_final_check") == []
    assert _events(store, "r7-gated", "verify_final_run") == []


# --- one heavy operation at a time, and a run the machine did not start ---------------

HEAVY = "python3 scripts/telemetry-acceptance.py contracts --offline"
TAKEN = "no test slots came free within 1 s"


def _refused(why=TAKEN) -> tuple[int, str]:
    """(exit code, stdout) of the telemetry acceptance when the machine could not take its run,
    written by the producer of that report itself."""
    code, report = suite.not_started({"ok": True}, why)
    return code, json.dumps(report)


def _queue_waits(monkeypatch, *seconds: float) -> None:
    """Make each check of the run wait as many seconds in the slot queue as `seconds` gives,
    in the order the checks are started."""
    real = cli_final._run_check
    waits = list(seconds)

    def run_check(command, expected_exit, runner, cwd=None, *, pytest_stats=None, timings=None):
        ran = real(command, expected_exit, runner, cwd, pytest_stats=pytest_stats, timings=timings)
        timings["slot_wait_s"] = waits.pop(0)
        return ran

    monkeypatch.setattr(cli_final, "_run_check", run_check)


ARCHIVE = "python3 -c 'import sys; sys.exit(0)' /work.inputs/state-snapshot.tar"


@pytest.mark.parametrize("other", [HEAVY + " --again", ARCHIVE], ids=["heavy", "archive"])
def test_r5_two_heavy_operations_never_run_together(store, monkeypatch, other):
    """Two heavy operations of the telemetry work, or one of them beside a check that reads an
    archive of the inputs, never run at once, though two checks of the run may."""
    _two_checks(store, "heavy-lane", HEAVY, other)
    runner = _Runner(delay=0.1)
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    assert _verify(store, "heavy-lane", None).ok is True
    assert runner.peak == 1 and len(runner.bash_calls) == 2


def test_a_check_outside_the_lane_runs_beside_a_heavy_one(store, monkeypatch):
    _two_checks(store, "heavy-and-other", HEAVY, "make b")
    runner = _Runner(delay=0.1)
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    assert _verify(store, "heavy-and-other", None).ok is True
    assert runner.peak == 2


def test_a_mixed_batch_under_parallelism_two(store, monkeypatch):
    """A heavy check that passes, one that fails by its own result, one that is not started
    once and taken the second time, and a check outside the lane: each ends by what
    happened to it, and only the failed one fails the run."""
    _verifying(store, "mixed", [HEAVY + " pass", HEAVY + " fail", HEAVY + " once"],
               [FinalCheck(command="make d")])
    runner = _Runner(delay=0.2, script={HEAVY + " pass": [(0, 0, "")], HEAVY + " fail": [(0, 1, "")],
                                         HEAVY + " once": [(0, *_refused()), (0, 0, "")], "make d": [(0, 0, "")]})
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    d = _verify(store, "mixed", None)
    assert d.ok is False
    assert d.data["failures"] == [f"stage 2: exit 1 != 0 ({HEAVY} fail)"]
    checks = _events(store, "mixed", "verify_final_check")
    assert [(c["decision"], c["exit"], c["timings"]["attempts"]) for c in checks] == [
        ("miss", 0, 1), ("miss", 1, 1), ("miss", 0, 2), ("miss", 0, 1)]
    assert runner.peak == 2 and runner.ran(HEAVY + " once") == 2


def test_a_run_the_machine_did_not_start_twice_is_unavailable_and_no_green(store):
    _two_checks(store, "not-started", "make a", HEAVY)
    runner = _Runner(script={HEAVY: [(1, *_refused()), (1, *_refused())]})
    d = _verify(store, "not-started", runner)
    assert d.ok is False
    assert d.data["failures"] == [f"final_check '{HEAVY}': unavailable: {TAKEN}"]
    assert _events(store, "not-started", "verify_final_check")[-1]["timings"]["attempts"] == 2
    assert runner.ran(HEAVY) == 2
    _again(store, "not-started")
    assert _verify(store, "not-started", _Runner(script={HEAVY: [(1, 0, "")]})).ok is True
    last = _events(store, "not-started", "verify_final_check")[-1]
    assert (last["decision"], last["timings"]["attempts"]) == ("miss", 1)  # no green was kept for it


@pytest.mark.parametrize("code, out", [
    pytest.param(2, json.dumps({"ok": False, "results": [{"not_started": TAKEN}]}), id="a-mark-inside"),
    pytest.param(2, "a line of the run\n" + json.dumps({"ok": False, "not_started": TAKEN}),
                 id="a-line-before"),
    pytest.param(1, json.dumps({"ok": False, "not_started": TAKEN}), id="another-exit"),
])
def test_a_heavy_check_that_failed_is_not_read_as_not_started_and_runs_once(store, code, out):
    _two_checks(store, "own-failure", "make a", HEAVY)
    runner = _Runner(script={HEAVY: [(1, code, out)]})
    d = _verify(store, "own-failure", runner)
    assert d.ok is False
    assert d.data["failures"][0].startswith(f"final_check '{HEAVY}': exit {code} != 0")
    assert "unavailable" not in d.data["failures"][0]
    assert _events(store, "own-failure", "verify_final_check")[-1]["timings"]["attempts"] == 1


def test_a_check_outside_the_lane_is_never_asked_whether_it_was_started(store):
    """The report of a run that was not started is read only from a program of the telemetry work,
    which writes it itself: the output of any other command is its own result, and such a check
    is not tried a second time."""
    _two_checks(store, "other-output", "make a", "python3 scripts/other.py")
    out = _refused()[1]
    d = _verify(store, "other-output", _Runner(script={"python3 scripts/other.py": [(0, 2, out)]}))
    failure = d.data["failures"][0]
    assert failure.startswith("final_check 'python3 scripts/other.py': exit 2 != 0")
    assert "unavailable" not in failure and failure.rstrip().endswith(out[-12:])
    assert len(_events(store, "other-output", "verify_final_check")) == 2


def test_a_heavy_check_that_is_no_program_of_the_work_is_run_once(store):
    """A check that reads an archive of the inputs ends with the code of a run that was not
    started and prints what such a report looks like. It takes the lane of heavy operations, and
    no more: it is no program of the telemetry work, which alone reports, itself, a run that was
    not started, so its output is its own result. It ran, it failed, and it is tried no second
    time."""
    other = json.dumps({"command": "other", "ok": True, "not_started": "example"})
    again = ARCHIVE + " --again"
    _verifying(store, "archive-own-failure", [ARCHIVE], [FinalCheck(command=again)])
    d = _verify(store, "archive-own-failure", _Runner(script={ARCHIVE: [(0, 2, other)], again: [(0, 2, other)]}))
    assert d.ok is False
    failures = d.data["failures"]
    assert len(failures) == 2
    # Each failure carries the check's own log, with the printed report, after its result.
    assert failures[0].startswith(f"stage 1: exit 2 != 0 ({ARCHIVE}); log: ")
    assert failures[1].startswith(f"final_check '{again}': exit 2 != 0")
    assert all("unavailable" not in failure for failure in failures)
    assert [c["timings"]["attempts"] for c in _events(store, "archive-own-failure", "verify_final_check")] == [1, 1]


def test_a_check_that_repeats_another_follows_its_runs_and_starts_none_of_its_own(store):
    """The final check that repeats a stage's command is served by that stage's runs, whether
    the run was refused twice or taken the second time."""
    _verifying(store, "repeats", [HEAVY], [FinalCheck(command=HEAVY)])
    refused = _Runner(script={HEAVY: [(1, *_refused()), (1, *_refused())]})
    d = _verify(store, "repeats", refused)
    assert d.data["failures"] == [f"stage 1: unavailable: {TAKEN} ({HEAVY})",
                                  f"final_check '{HEAVY}': unavailable: {TAKEN}"]
    assert [(c["decision"], c["timings"].get("attempts")) for c in _events(store, "repeats", "verify_final_check")] == [
        ("miss", 2), ("dedup", None)]
    assert refused.ran(HEAVY) == 2
    _again(store, "repeats")
    taken = _Runner(script={HEAVY: [(1, *_refused()), (1, 0, "")]})
    assert _verify(store, "repeats", taken).ok is True
    assert [(c["decision"], c["exit"]) for c in _events(store, "repeats", "verify_final_check")[-2:]] == [
        ("miss", 0), ("dedup", 0)]
    assert taken.ran(HEAVY) == 2


def test_a_second_attempt_is_measured_from_the_end_of_the_first(store, monkeypatch):
    """Two heavy checks, each refused once. The stage's check runs at 0–2 and again at 12–15.
    The final check waits 2 s for its turn, is refused in 2–12 (8 s of that in the slot
    queue), waits 3 s more and runs in 15–20: the 3 s are counted from the end of its own
    first attempt, never 15 s from the start of the run, and the 8 s wait is counted once."""
    _two_checks(store, "clock", HEAVY + " two", HEAVY + " one")
    clock = _Clock()
    runner = _Runner(script={HEAVY + " two": [(2, *_refused()), (3, 0, "")],
                             HEAVY + " one": [(10, *_refused()), (5, 0, "")]}, clock=clock)
    _real_runner(monkeypatch, runner, parallel=2, budget=8)
    monkeypatch.setattr(cli_final, "time", clock)
    monkeypatch.setattr(activity, "time", clock)
    _queue_waits(monkeypatch, 1.0, 8.0, 0.0, 0.0)
    assert _verify(store, "clock", None).ok is True
    stage, final = _events(store, "clock", "verify_final_check")
    assert final["timings"]["first_attempt"] == {
        "schedule_s": 2.0, "shell_s": 10.0, "slot_wait_s": 8.0, "execution_s": 2.0, "decision_s": 12.0}
    assert final["timings"] | {"first_attempt": None} == {
        "first_attempt": None, "attempts": 2, "schedule_s": 5.0, "shell_s": 15.0, "slot_wait_s": 8.0,
        "execution_s": 7.0, "decision_s": 20.0}
    assert final["duration_s"] == 15.0 and final["timings"]["schedule_s"] + final["duration_s"] == 20.0
    assert (stage["timings"]["attempts"], stage["timings"]["slot_wait_s"]) == (2, 1.0)
    assert stage["duration_s"] == 5.0 and stage["timings"]["schedule_s"] + stage["duration_s"] == 15.0


def _admitting(monkeypatch) -> None:
    """Each heavy check of the run passes through the real admission of a heavy operation and
    through nothing else: a pass where the machine takes it, and elsewhere the report of a run
    that was not started."""
    real = cli_final._run_check

    def admitted(command, expected_exit, runner, cwd=None, *, pytest_stats=None, timings=None):
        if not check_cache.heavy_lane(command):
            return real(command, expected_exit, runner, cwd, pytest_stats=pytest_stats, timings=timings)
        try:
            with suite.heavy_operation():
                pass
        except suite.UNAVAILABLE as why:
            code, report = suite.not_started({"ok": True}, why)
            return False, Namespace(returncode=code, stdout=json.dumps(report), stderr="")
        return True, Namespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(cli_final, "_run_check", admitted)


def _one_private_slot(monkeypatch, slots) -> None:
    """The directory of the shared test slots is the test's own, for this process and for each
    process it starts, and holds one slot in all. The process of the test holds no slot it was
    started under: such a slot is read before any lock of any directory and would hide a holder."""
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.setenv(test_slots.DIR_ENV, str(slots))
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))
    monkeypatch.setattr(suite, "SLOT_WAIT_S", 1)


def test_heavy_checks_that_find_the_slots_taken_are_not_started_and_no_fault_of_the_tree(
    store, tmp_path, monkeypatch,
):
    """Two checks that each pass through the admission of a heavy operation find the test slots
    of the machine held by another process: each is not started, each is given one more attempt
    once the others have ended, and what the machine lacked is reported as that. Once the
    slots come free the same checks pass."""
    _verifying(store, "slots-taken", [HEAVY, "make c"], [FinalCheck(command=HEAVY + " --again")])
    slots = tmp_path / "slots"
    _one_private_slot(monkeypatch, slots)
    _admitting(monkeypatch)
    _real_runner(monkeypatch, _Runner(), parallel=2, budget=8)
    holder = _squatter(slots)
    try:
        d = _verify(store, "slots-taken", None)
        refused = f"unavailable: no test slots came free within 1 s (held by pid {holder.pid})"
        assert d.data["failures"] == [f"stage 1: {refused} ({HEAVY})",
                                      f"final_check '{HEAVY} --again': {refused}"]
        assert [c["timings"]["attempts"] for c in _events(store, "slots-taken", "verify_final_check")] == [2, 1, 2]
    finally:
        holder.kill()
        holder.wait(timeout=30)
    _again(store, "slots-taken")
    assert _verify(store, "slots-taken", None).ok is True
    again = _events(store, "slots-taken", "verify_final_check")[-3:]
    assert (again[0]["timings"]["attempts"], again[-1]["timings"]["attempts"]) == (1, 1)


def test_a_check_started_under_slots_waits_for_none_and_is_kept_out_by_the_reservation_alone(
    store, tmp_path, monkeypatch,
):
    """The verification was started under test slots, as a worker of a parallel run is. A heavy
    check then takes no slot and waits for none. The heavy reservation alone decides where it
    runs: while another process holds it the check is not started, is given one more attempt and
    is reported as what the machine lacked; once the reservation is free the check passes."""
    _verifying(store, "slots-inherited", [HEAVY, "make c"], [FinalCheck(command=HEAVY + " --again")])
    slots = tmp_path / "slots"
    _one_private_slot(monkeypatch, slots)
    monkeypatch.setenv(test_slots.HELD_ENV, "1")
    _admitting(monkeypatch)
    _real_runner(monkeypatch, _Runner(), parallel=2, budget=8)
    sources = []
    real = test_slots.acquire

    def acquire(*args, **kwargs):
        held = real(*args, **kwargs)
        sources.append(held.source)
        return held

    monkeypatch.setattr(test_slots, "acquire", acquire)
    holder = _squatter(slots, suite.HEAVY_LOCK)
    try:
        d = _verify(store, "slots-inherited", None)
        refused = f"unavailable: another heavy operation is in course (held by pid {holder.pid})"
        assert d.data["failures"] == [f"stage 1: {refused} ({HEAVY})",
                                      f"final_check '{HEAVY} --again': {refused}"]
        assert [c["timings"]["attempts"] for c in _events(store, "slots-inherited", "verify_final_check")] == [2, 1, 2]
    finally:
        holder.kill()
        holder.wait(timeout=30)
    _again(store, "slots-inherited")
    assert _verify(store, "slots-inherited", None).ok is True
    assert sources == [test_slots.INHERITED] * 6  # each attempt ran under the slots of its parent and took none


LAUNCH = "python3 scripts/lib/test_slots.py run --all --max-wait 1 -- "


class _Shell(_Runner):
    """The runner of these tests, with each check started for real in the tree. The git probes
    are answered as by `_Runner`."""

    def __call__(self, argv, *, timeout=None, stdin="", env=None):
        if argv[:2] != ["bash", "-c"]:
            return _Runner.__call__(self, argv, timeout=timeout, stdin=stdin)
        self.bash_calls.append(argv[2])
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                              cwd=str(cli_final.REPO_ROOT))
        return RunResult(proc.returncode, proc.stdout, proc.stderr)


def _launch_of(tmp_path, name: str, code: int) -> str:
    """A check whose command is started by the launcher that takes every test slot of the machine,
    and writes a file of its own when it starts."""
    return LAUNCH + f"bash -c 'echo started > {shlex.quote(str(tmp_path / name))}; exit {code}'"


def test_a_launch_that_found_no_slot_is_not_started_and_is_tried_once_more(
    store, tmp_path, monkeypatch,
):
    """Another process holds a slot, and the launcher that was to take every slot for a command
    starts no command. The one report of a run that was not started is the launcher's own, and
    that alone is what the final verification reads: each such check is neither passed nor a
    fault of the tree, is tried once more after the others have ended and is reported as what
    the machine lacked. No line of the error stream is read for it. Once the holder is gone
    the command starts and the checks pass."""
    stage, final = _launch_of(tmp_path, "stage", 0), _launch_of(tmp_path, "final", 0)
    _verifying(store, "launch-blocked", [stage], [FinalCheck(command=final)])
    _one_private_slot(monkeypatch, tmp_path / "slots")
    holder = _squatter(tmp_path / "slots")
    try:
        refused = f"unavailable: no test slots came free within 1 s (held by pid {holder.pid})"
        d = _verify(store, "launch-blocked", _Shell())
        assert d.data["failures"] == [f"stage 1: {refused} ({stage})", f"final_check '{final}': {refused}"]
        checks = _events(store, "launch-blocked", "verify_final_check")
        assert [(c["exit"], c["timings"]["attempts"]) for c in checks] == [(2, 2), (2, 2)]
    finally:
        holder.kill()
        holder.wait(timeout=30)
    assert not (tmp_path / "stage").exists() and not (tmp_path / "final").exists()
    _again(store, "launch-blocked")
    assert _verify(store, "launch-blocked", _Shell()).ok is True
    assert (tmp_path / "stage").exists() and (tmp_path / "final").exists()
    assert [c["timings"]["attempts"] for c in _events(store, "launch-blocked", "verify_final_check")[-2:]] == [1, 1]


def test_a_launch_that_started_its_command_and_failed_is_run_once(store, tmp_path, monkeypatch):
    """The launcher took the slots and started the command, and the command failed with the code
    of a run that was not started. The command's output is its own: the check failed, is tried
    no second time and is reported by its code."""
    command = _launch_of(tmp_path, "started", 2)
    _verifying(store, "launch-failed", [command])
    _one_private_slot(monkeypatch, tmp_path / "slots")
    d = _verify(store, "launch-failed", _Shell())
    assert d.data["failures"] == [f"stage 1: exit 2 != 0 ({command})"]
    assert _events(store, "launch-failed", "verify_final_check")[-1]["timings"]["attempts"] == 1
    assert (tmp_path / "started").exists()


def test_a_launch_under_the_whole_pool_of_slots_takes_none_and_starts_at_once(store, tmp_path, monkeypatch):
    """The verification was started under test slots, as a worker of a parallel run is, and the
    tree that started it holds every slot of their directory; no other process holds one. The
    launcher of each command then takes none and waits for none, and starts its command at once:
    the check passes, and a second command like it is not run again."""
    command = _launch_of(tmp_path, "started", 0)
    _verifying(store, "launch-inherited", [command], [FinalCheck(command=command)])
    slots = tmp_path / "slots"
    # The launcher is another process and reads the size of the pool for itself, as the machine
    # has it: the limit this process takes below is its own and does not reach that process. So
    # this process holds as many slots of the private directory as that process counts.
    total = test_slots.configured().total
    _one_private_slot(monkeypatch, slots)
    with test_slots.acquire(total, limits=test_slots.Limits(total, total, slots), exclusive=True):
        monkeypatch.setenv(test_slots.HELD_ENV, str(total))
        assert _verify(store, "launch-inherited", _Shell()).ok is True
        # The launcher took no slot and so gave none back: the pool is as this process left it.
        left = test_slots.held(slots)
        assert len(left) == total and {pid for _, pid in left} == {os.getpid()}, left
    assert (tmp_path / "started").exists()
    checks = _events(store, "launch-inherited", "verify_final_check")
    assert [(c["decision"], c["timings"].get("attempts")) for c in checks] == [("miss", 1), ("dedup", None)]


def test_a_launch_under_slots_another_process_holds_is_not_started_and_is_tried_once_more(
    store, tmp_path, monkeypatch,
):
    """The verification was started under test slots, as a worker of a parallel run is, and another
    process holds a slot of their directory. Whatever the tree announced, a command of the launcher
    would not be alone: the launcher takes none, waits for none and starts no command. The one
    report of a run that was not started is what the final verification reads, so each such check
    is tried once more after the others have ended and is reported as what the machine lacked."""
    stage, final = _launch_of(tmp_path, "stage", 0), _launch_of(tmp_path, "final", 0)
    _verifying(store, "launch-shared", [stage], [FinalCheck(command=final)])
    _one_private_slot(monkeypatch, tmp_path / "slots")
    monkeypatch.setenv(test_slots.HELD_ENV, "1")
    holder = _squatter(tmp_path / "slots")
    try:
        d = _verify(store, "launch-shared", _Shell())
        refused = "unavailable: the command cannot run alone: another process holds 1 test slot of this directory"
        assert d.data["failures"] == [f"stage 1: {refused} ({stage})", f"final_check '{final}': {refused}"]
        checks = _events(store, "launch-shared", "verify_final_check")
        assert [(c["exit"], c["timings"]["attempts"]) for c in checks] == [(2, 2), (2, 2)]
    finally:
        holder.kill()
        holder.wait(timeout=30)
    assert not (tmp_path / "stage").exists() and not (tmp_path / "final").exists()
