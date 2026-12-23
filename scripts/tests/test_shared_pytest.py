"""Only isolated, selected pytest may publish passes. Raw verify commands remain authoritative."""
from __future__ import annotations

import json
import os
import shlex
import sqlite3
import sys
from pathlib import Path

import pytest

from agentctl import check_cache, cli_common, shared_pytest as checks
from agentctl.dispatch import RunResult
from lib import result_store as rs, suite_gate as gate

FILE = "scripts/tests/test_sample.py"
NODE = FILE + "::test_safe[42]"
COMMAND = "python3 -m pytest -q " + FILE


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in checks._CONFLICTS:
        monkeypatch.delenv(name, raising=False)
    # pytest reinstates this marker between setup and call. Simulate an outer engine.
    monkeypatch.setattr(checks, "_CONFLICTS", tuple(k for k in checks._CONFLICTS if k != "PYTEST_CURRENT_TEST"))
    monkeypatch.setenv(checks.MODE_ENV, "shadow")
    monkeypatch.delenv(rs.STORE_ENV, raising=False)
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(checks, "REPO", tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / FILE).parent.mkdir(parents=True)
    (tmp_path / FILE).write_text("def test_safe(): pass\n")
    (tmp_path / FILE).with_name("conftest.py").touch()
    monkeypatch.setattr(gate, "_common_dir", lambda path: str(path / ".git"))
    environment = rs.current_environment({"dists": [["pytest", "8"]], "git": "git"})
    monkeypatch.setattr(rs, "current_environment", lambda **_: environment)
    return tmp_path


@pytest.mark.parametrize("extra", [
    " --collect-only", " -m smoke", " --junitxml=out.xml", " -n4", " -p added", " --lf", " --fixtures",
    " && true", "; true", " > report", " $OPTS", " ../../tests/test_bad.py", " *", " --no-reuse",
    " --cov", " --run-slow", " || true", " --deselect=" + NODE, " 'oops", " " + FILE,
])
def test_dynamic_checks_and_required_output_are_never_admitted(repo, extra):
    assert checks.selection(COMMAND + extra) is None


def test_exact_selection_preserves_node_selector_and_keyword_expression(repo):
    sel = checks.selection(COMMAND + "::test_safe -k 'fast or slow'")
    assert sel == checks.Selection((FILE + "::test_safe", "-k", "fast or slow"), (FILE,))
    assert checks.selection("python3 -m pytest") is None
    assert checks.selection("pytest -q scripts/tests") is None


def test_local_outcomes_do_not_cross_the_isolation_boundary(repo, monkeypatch):
    from types import SimpleNamespace

    crit = SimpleNamespace(verify_command=COMMAND, expected_exit=0, negative_control="", negative_control_waiver="")
    original = cli_common._check_definition_digest(crit), check_cache.check_key("v", "tree", COMMAND, 0)
    monkeypatch.setenv(checks.MODE_ENV, "isolated")
    assert cli_common._check_definition_digest(crit) != original[0]
    assert check_cache.check_key("v", "tree", COMMAND, 0) != original[1]


def seed(repo):
    path = rs.store_path(repo / ".git")
    resolve = rs.tree_resolver(repo)
    deps = [(rs.FILE, FILE, resolve(rs.FILE, FILE)), (rs.PROBE, "added", resolve(rs.PROBE, "added"))]
    with rs.ResultStore(path) as store:
        store.put("c" * 40, rs.current_environment(), {NODE: deps, FILE + "x::test_other": deps}, now=5)
    return path


def test_shadow_uses_actual_selection_and_never_promotes_a_red_result(repo):
    path = seed(repo)
    calls, metrics = [], {}

    def execute(prefix):
        calls.append(prefix)
        report = Path(shlex.split(prefix)[0].split("=", 1)[1])
        rows = [{"kind": "collected", "nodeid": NODE},
                {"kind": "report", "when": "call", "outcome": "failed", "nodeid": NODE}]
        report.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return RunResult(1)

    result = checks.try_check(COMMAND, str(repo), metrics, execute)
    assert result.returncode == 1 and len(calls) == 1
    assert metrics["candidates"] == metrics["predicted"] == metrics["discrepancies"] == 1
    assert (repo / ".git/suite-gate/selected-reuse.blocked").exists()
    with rs.ResultStore(path, readonly=True) as store:
        assert store._db.execute("SELECT DISTINCT last_used FROM result").fetchall() == [(5,)]
        with pytest.raises(sqlite3.OperationalError):
            store.forget([NODE])
    assert not rs.check_store_path(repo / ".git").exists()


@pytest.mark.parametrize("change", ["untracked", "edit", "permission", "missing"])
def test_shadow_checks_current_bytes_modes_and_absence(repo, change):
    seed(repo)
    source = repo / FILE
    if change == "edit":
        source.write_text("def test_safe(): assert False\n")
    elif change == "untracked":
        (repo / "added").touch()
    elif change == "permission":
        source.chmod(0o700)
    else:
        source.unlink()
    stats = {}
    assert checks.try_check(COMMAND, str(repo), stats, pytest.fail) is None
    assert stats == {"mode": "shadow", "candidates": 0}


def test_shadow_never_calls_shell_twice_on_a_broken_report_or_runner(repo, monkeypatch):
    seed(repo)
    calls = []

    def run(argv):
        calls.append(argv)
        return RunResult(1, stderr="no report")

    monkeypatch.setattr(cli_common, "subprocess_runner", run)
    stats = {}
    ok, output = cli_common._run_check(COMMAND, 0, None, str(repo), pytest_stats=stats)
    assert not ok and output.stderr == "no report" and len(calls) == 1 and stats["report_unavailable"]
    with pytest.raises(OSError):
        checks.try_check(COMMAND, str(repo), {}, lambda prefix: (_ for _ in ()).throw(OSError()))


def test_changed_tree_while_waiting_does_not_consume_a_result(repo, monkeypatch):
    monkeypatch.setenv(checks.MODE_ENV, "isolated")
    monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "")
    commits = iter(["a" * 40, None])
    monkeypatch.setattr(checks, "_clean_commit", lambda path: next(commits))
    monkeypatch.setattr(gate, "default_runner", lambda *a, **k: pytest.fail("stale checkout"))
    assert checks.try_check(COMMAND, str(repo), {}, pytest.fail) is None
    assert list(commits) == []


def test_selected_check_never_writes_the_full_suite_store(repo, monkeypatch):
    root = repo / "sandbox"
    (root / "plugin").mkdir(parents=True)
    plan, reason = gate.plan_reuse(repo, root, {}, Path(__file__).parents[1], check_files=[FILE])
    assert not reason and plan.selected and not plan.registry.subjects
    assert plan.store == rs.check_store_path(repo / ".git")
    assert not rs.store_path(repo / ".git").exists()


def test_explicit_control_nonzero_exit_and_injected_runner_use_the_original_command(repo, monkeypatch):
    seed(repo)
    seen = []

    def runner(argv):
        seen.append(argv)
        return RunResult(0)

    monkeypatch.setattr(cli_common, "subprocess_runner", runner)
    for expected, injected, stats in ((0, None, None), (1, None, {}), (0, runner, {})):
        cli_common._run_check(COMMAND, expected, injected, str(repo), pytest_stats=stats)
    assert seen == [["bash", "-c", f"cd {shlex.quote(str(repo))} && {COMMAND}"]] * 3


def test_only_repeated_literal_venue_is_eligible_for_shadow(repo):
    seed(repo)
    prefixes = []
    def execute(prefix):
        prefixes.append(prefix)
        return RunResult(1)
    original = "cd " + shlex.quote(str(repo)) + " && " + COMMAND
    result = checks.try_check(original, str(repo), {}, execute)
    assert result.returncode == 1 and len(prefixes) == 1
    assert prefixes[0].startswith("export CORE_TEST_REPORT=") and prefixes[0].endswith("&& ")
    for cmd in (original + " && python3 custom.py", "cd .. && " + COMMAND, "cd $HERE && " + COMMAND):
        stats = {}
        assert checks.try_check(cmd, str(repo), stats, pytest.fail) is None
        assert stats["fallback"] == "unsupported_command"


@pytest.mark.parametrize("extra", [
    " -n 8", " -k test", " --junitxml=out.xml", " && true", " --lf", " -m smoke", " " + FILE, " --co",
])
def test_whole_suite_does_not_absorb_selectors_or_side_effects(repo, extra):
    assert checks.selection("pytest -q scripts/tests" + extra, allow_suite=True) is None


@pytest.fixture
def suite(repo, monkeypatch, tmp_path_factory):
    from lib import gate_retention
    from contextlib import contextmanager

    @contextmanager
    def sandbox(*args):
        yield tmp_path_factory.mktemp("isolated")

    monkeypatch.setattr(checks, "_clean_commit", lambda path: "a" * 40)
    monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "")
    monkeypatch.setattr(gate_retention, "sandbox", sandbox)
    monkeypatch.setattr(checks, "_CONFLICTS", tuple(k for k in checks._CONFLICTS if k != "PYTEST_CURRENT_TEST"))
    def setup(*, failed=(), outcome="passed", phase="call", code=0, reuse=None, hermetic=True, timed_out=False):
        def run(path, sha, root, **kwargs):
            assert path == repo and not kwargs["select"] and not kwargs["check_files"]
            report = root / "report.jsonl"
            rows = [{"kind": "collected", "nodeid": NODE}]
            if outcome:
                rows.append({"kind": "report", "when": phase, "nodeid": NODE, "outcome": outcome})
            report.write_text("".join(json.dumps(row) + "\n" for row in rows))
            return gate.SuiteRun(code, failed, sha, timed_out=timed_out, report_path=str(report),
                                 hermetic=hermetic, reused=reuse or {}, duration_s=4.5, slot_wait_s=2.75)
        monkeypatch.setattr(gate, "default_runner", run)
    setup()
    return setup


def test_explicit_suite_reports_raw_failures_without_comparing_a_baseline(repo, suite):
    suite(failed=(NODE,), outcome="failed", code=1, reuse={"other": "b" * 40})
    code, report = checks.verify_suite(repo)
    assert (code, report["status"], report["failed"]) == (1, "failed", [NODE])
    assert report["sha"] == "a" * 40
    assert report["metrics"]["ran"] == report["metrics"]["reused"] == 1
    assert report["metrics"]["slot_wait_s"] == 2.75 and report["metrics"]["execution_s"] == 4.5
    assert not list((repo / ".git/suite-gate").rglob("*.json"))
    assert gate.shared.record_path(repo / ".git", gate.RECORD_DIR, "a" * 40).with_suffix(".lock").exists()


@pytest.mark.parametrize("invalid", [
    {"outcome": ""}, {"timed_out": True}, {"hermetic": False}, {"code": 2},
    {"code": 1, "failed": ("collection",)}, {"code": 1, "failed": (NODE,), "phase": "setup", "outcome": "failed"},
    {"code": 1, "failed": (NODE,), "phase": "teardown", "outcome": "failed"},
    {"outcome": "failed"}, {"reuse": {NODE: "c" * 40}},
])
def test_incomplete_or_contradictory_evidence_can_never_be_a_green_suite(repo, suite, invalid):
    suite(**invalid)
    code, report = checks.verify_suite(repo)
    assert code == 2 and report["status"] == "unavailable" and "failed" not in report


def test_explicit_shadow_leaves_whole_suite_alone_and_isolated_rechecks_head(repo, suite, monkeypatch):
    command = "python3 -m pytest scripts/tests/ -q --tb=no"
    assert checks.try_check(command, str(repo), {}, pytest.fail) is None
    monkeypatch.setenv(checks.MODE_ENV, "isolated")
    stats = {}
    assert checks.try_check(command, str(repo), stats, pytest.fail).returncode == 0
    assert stats["scope"] == "suite" and "reuse_lock_s" in stats and "wait_s" not in stats
    commits = iter(["a" * 40, "a" * 40, "b" * 40])
    monkeypatch.setattr(checks, "_clean_commit", lambda path: next(commits))
    assert checks.verify_suite(repo)[0] == 2
    assert list(commits) == []


def _auto(monkeypatch):
    monkeypatch.delenv(checks.MODE_ENV, raising=False)
    for name in checks._AUTO_CONFLICTS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("later", ["b" * 40, None])
def test_auto_suite_superseded_in_candidate_lock_never_falls_through_to_local_pytest(repo, suite, monkeypatch, later):
    _auto(monkeypatch)
    commits = iter(["a" * 40, later])
    monkeypatch.setattr(checks, "_clean_commit", lambda path: next(commits))
    monkeypatch.setattr(gate, "default_runner", lambda *a, **k: pytest.fail("stale isolated run"))
    monkeypatch.setattr(cli_common, "subprocess_runner", lambda *a: pytest.fail("untraced fallback"))
    stats = {}
    ok, run = cli_common._run_check("python3 -m pytest scripts/tests", 0, None, str(repo), pytest_stats=stats)
    assert not ok and run.returncode == 2 and "changed" in run.stderr
    assert stats["fallback"] == "changed_while_waiting" and list(commits) == []


def test_midtask_checks_committed_head_and_keeps_raw_failures(repo, suite, monkeypatch, capsys):
    head = "b" * 40
    _auto(monkeypatch)
    monkeypatch.setattr(checks, "_auto_overridden", lambda: False)
    monkeypatch.setattr(gate.shared, "resolve_commit", lambda path, ref: head)
    monkeypatch.setattr(checks, "_clean_commit", lambda path: None)
    assert checks.verify_suite(repo)[0] == 2
    suite(reuse={"another": "c" * 40})
    assert checks.midtask_suite(repo, head) == 0
    assert "ran 1, reused 1" in capsys.readouterr().out
    suite(failed=(NODE,), outcome="failed", code=1)
    assert checks.midtask_suite(repo, head) == 1
    assert "FAILURE: " + NODE in capsys.readouterr().out
    suite(outcome="failed", phase="setup", code=1)
    assert checks.midtask_suite(repo, head) == 2
    assert checks.midtask_suite(repo, "a" * 40) == 2
    assert not list((repo / ".git/suite-gate").rglob("*.json"))


def test_midtask_keeps_the_known_red_exception_narrow(repo, monkeypatch, capsys):
    head = "a" * 40
    _auto(monkeypatch)
    monkeypatch.setattr(checks, "_auto_overridden", lambda: False)
    failed = ["scripts/tests/test_self_diagnose.py::test_old"]
    monkeypatch.setattr(checks, "verify_suite", lambda *a, **k: (
        1, dict(sha=head, metrics=dict(ran=2, reused=0), failed=failed)))
    assert checks.midtask_suite(repo, head) == 0
    assert "known-red" in capsys.readouterr().out
    failed.append("scripts/tests/test_self_diagnose_other.py::test_new")
    assert checks.midtask_suite(repo, head) == 1


def test_midtask_only_falls_back_before_launch(repo, suite, monkeypatch):
    head = "a" * 40
    _auto(monkeypatch)
    monkeypatch.setattr(checks, "_auto_overridden", lambda: False)
    monkeypatch.setattr(gate.shared, "resolve_commit", lambda *a: head)
    monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "no namespaces")
    assert checks.midtask_suite(repo, head) == 75
    monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "")
    suite(timed_out=True)
    assert checks.midtask_suite(repo, head) == 2
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k something")
    assert checks.midtask_suite(repo, head) == 75


def test_auto_routes_a_plain_whole_suite_and_keeps_file_checks_in_shadow(repo, suite, monkeypatch):
    from types import SimpleNamespace

    command = f"cd {shlex.quote(str(repo))} && python3 -m pytest scripts/tests/ -q"
    crit = SimpleNamespace(verify_command=command, expected_exit=0, negative_control="", negative_control_waiver="")

    def keys():
        return cli_common._check_definition_digest(crit), check_cache.check_key("v", "tree", command, 0)

    local = keys()
    local_file = check_cache.check_key("v", "tree", COMMAND, 0)
    _auto(monkeypatch)
    assert all(a != b for a, b in zip(local, keys()))
    assert check_cache.check_key("v", "tree", COMMAND, 0) == local_file
    stats = {}
    ok, result = cli_common._run_check(command, 0, None, str(repo), pytest_stats=stats)
    assert ok and result.returncode == 0
    assert stats["mode"] == "isolated" and stats["scope"] == "suite" and stats["ran"] == 1
    seed(repo)
    stats = {}
    assert checks.try_check(COMMAND, str(repo), stats, lambda prefix: RunResult(1)).returncode == 1
    assert stats["mode"] == "shadow"
    monkeypatch.setenv(checks.MODE_ENV, "shadow")
    assert keys() == local
    assert checks.try_check(command, str(repo), {}, pytest.fail) is None


@pytest.mark.parametrize("reason", ["dirty", "blocked", "isolation_unavailable", "environment",
                                    "different_repository", "unsupported_command"])
def test_auto_never_substitutes_an_ineligible_suite(repo, suite, monkeypatch, reason):
    _auto(monkeypatch)
    command = "python3 -m pytest scripts/tests -q"
    if reason == "dirty":
        monkeypatch.setattr(checks, "_clean_commit", lambda path: None)
    elif reason == "blocked":
        marker = repo / ".git/suite-gate/selected-reuse.blocked"
        marker.parent.mkdir()
        marker.touch()
    elif reason == "isolation_unavailable":
        monkeypatch.setattr(gate, "hermetic_unavailable", lambda: "unsupported")
    elif reason == "environment":
        monkeypatch.setenv("PYTHONPATH", "/custom/modules")
    elif reason == "different_repository":
        monkeypatch.setattr(checks, "REPO", repo / "other")
    else:
        command += " && python3 custom.py"
    stats, calls = {}, []
    monkeypatch.setattr(cli_common, "subprocess_runner", lambda argv: calls.append(argv) or RunResult(1))
    ok, _ = cli_common._run_check(command, 0, None, str(repo), pytest_stats=stats)
    assert not ok and stats["fallback"] == reason
    assert calls == [["bash", "-c", f"cd {shlex.quote(str(repo))} && {command}"]]


@pytest.mark.parametrize("name,value", [
    ("AGENTCTL_CAP_BASIS", "custom.json"), ("AGENTCTL_CAP_BASIS", ""),
    ("PYTHONWARNINGS", "error"), ("PYTHONHASHSEED", "123"), ("PYTHONUSERBASE", "/extra"),
    ("PLAN_DASHBOARD_REQUIRE_NODE", "1"), ("HOOK_CONTRACT_BASE_REF", "HEAD~2"),
    ("ORDER_AGREEMENT_MUTANT", "skip"), ("CLAUDE_RECOVER_MUTANTS", "1"),
    ("HOST_LLM_SITES_REGEN", "1"), ("COVERAGE_PROCESS_START", ".coveragerc"),
    ("PYTEST_XDIST_AUTO_NUM_WORKERS", "2"), ("AGENT_OPENCODE_PROBE_STATE", "probe.json"),
    ("ARC_LAND_PR_SH", "/local/dry-run"), ("SYNC_SCRIPT", "/local/old-sync"),
    ("E2E_JUDGE_STUB_DIR", "none"), ("PLAN_CONVERT_ACCEPT_PLAN", "input.toml"),
    ("HOST_LAUNCH_REGEN", "1"), ("CORE_TESTS_LAUNCH_LOG", "/local/launches"),
    ("CORE_RESULT_REUSE_SELECTED", "1"), ("CORE_DEP_TRACER_ROOT", "/source"),
    ("CORE_RESULT_REUSE_OUT", "out"), ("PYTHONINTMAXSTRDIGITS", "640"),
    ("PYTHONDEVMODE", "1"), ("PYTHONUTF8", "0"), ("PYTHONIOENCODING", "ascii"),
])
def test_auto_preserves_test_overrides_and_never_uses_an_isolated_green(repo, suite, monkeypatch, name, value):
    _auto(monkeypatch)
    command = "python3 -m pytest scripts/tests -q"
    key = check_cache.check_key("v", "tree", command, 0)
    monkeypatch.setenv(name, value)
    assert check_cache.check_key("v", "tree", command, 0) != key
    stats, calls = {}, []
    monkeypatch.setattr(cli_common, "subprocess_runner", lambda argv: calls.append(argv) or RunResult(1))
    ok, result = cli_common._run_check(command, 0, None, str(repo), pytest_stats=stats)
    assert not ok and result.returncode == 1 and stats["fallback"] == "environment"
    assert calls == [["bash", "-c", f"cd {shlex.quote(str(repo))} && {command}"]]


def test_auto_partitions_session_greens_when_a_wrapper_takes_precedence(repo, suite, monkeypatch):
    _auto(monkeypatch)
    command = "python3 -m pytest scripts/tests -q"
    key = check_cache.check_key("v", "tree", command, 0)
    wrapper = repo / "python3"
    wrapper.write_text("#!/bin/sh\nexit 1\n")
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(repo) + os.pathsep + os.environ["PATH"])
    assert check_cache.check_key("v", "tree", command, 0) != key
    stats = {}
    assert checks.try_check(command, str(repo), stats, pytest.fail) is None
    assert stats["fallback"] == "unsupported_command"


def test_auto_does_not_retry_incomplete_suite_evidence_in_the_shell(repo, suite, monkeypatch):
    _auto(monkeypatch)
    suite(timed_out=True)
    monkeypatch.setattr(cli_common, "subprocess_runner", pytest.fail)
    ok, result = cli_common._run_check("python3 -m pytest scripts/tests", 0, None, str(repo), pytest_stats={})
    assert not ok and result.returncode == 2
