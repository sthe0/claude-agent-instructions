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
