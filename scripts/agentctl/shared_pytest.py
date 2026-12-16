"""Cross-session reuse for simple file checks. Ordinary checks only compare predictions.

An isolated selection can publish per-test passes in its own store. A local shell
command never publishes any PASS. Failed predictions disable serving selected
passes in that repository until the discrepancy has been investigated.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .dispatch import RunResult

MODE_ENV = "AGENTCTL_SHARED_PYTEST"
REPO = Path(__file__).resolve().parents[2]
_FILE = re.compile(r"(scripts/tests/(?:[A-Za-z0-9_]+/)*test_[A-Za-z0-9_]+\.py)(?:::[A-Za-z0-9_]+)*\Z")
_PRESENTATION = {"-q", "--quiet", "--disable-warnings", "--tb=short", "--tb=line"}
_CONFLICTS = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_CURRENT_TEST",
              "PYTEST_XDIST_WORKER", "CORE_TEST_REPORT", "CORE_RESULT_REUSE_IDS", "CORE_DEP_TRACER",
              "CORE_CATALOGUE_KEY_EXCLUDE", "SUITE_GATE_EXTRA_PYTHONPATH")


@dataclass(frozen=True)
class Selection:
    selectors: tuple[str, ...]
    files: tuple[str, ...]


def selection(command: str, *, syntax_only: bool = False) -> Selection | None:
    """Only use syntax_only to draft declarations, never to substitute an execution."""
    if not re.fullmatch(r"[a-zA-Z0-9_./: ='-]+", command):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if args[:1] == ["pytest"]:
        if not syntax_only and shutil.which("pytest") != str(Path(sys.executable).with_name("pytest")):
            return None
        args = args[1:]
    elif args[:1] in (["python"], ["python3"]) and args[1:3] == ["-m", "pytest"]:
        if not syntax_only:
            python = shutil.which(args[0])
            if not python or Path(python).parent != Path(sys.executable).parent or not os.path.samefile(python, sys.executable):
                return None
        args = args[3:]
    else:
        return None
    selectors, paths = [], []
    while args:
        token = args.pop(0)
        if token in _PRESENTATION:
            continue
        if token == "-k" and args and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_ .-]*", args[0]):
            selectors.extend((token, args.pop(0)))
            continue
        match = _FILE.fullmatch(token)
        if not match or token in selectors:
            return None
        paths.append(match[1])
        selectors.append(token)
    return Selection(tuple(selectors), tuple(sorted(set(paths)))) if paths else None


def _clean_commit(repo: Path) -> str | None:
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], timeout=15, stderr=subprocess.DEVNULL,
                                       text=True).strip()
    if git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        return None
    return git("rev-parse", "--verify", "HEAD")


def _shadow(repo, common, chosen, metrics, execute):
    from lib import result_store as rs, suite_gate as gate

    source = rs.store_path(common)
    if not source.is_file():
        return None
    with rs.ResultStore(source, readonly=True) as store:
        ids = store.in_files(chosen.files)
        if not ids:
            return None
        hits = store.lookup(ids, rs.current_environment(), rs.tree_resolver(repo))
    metrics.update(mode="shadow", candidates=len(hits))
    if not hits:
        return None
    with tempfile.TemporaryDirectory(prefix="verify-pytest-") as directory:
        report = Path(directory) / "report.jsonl"
        result = execute(f"CORE_TEST_REPORT={shlex.quote(str(report))} ")
        try:
            outcomes = gate._test_report().outcomes(gate._test_report().read_lines(report))
            matched = hits.keys() & outcomes.keys()
            wrong = {i for i in matched if outcomes[i] != "passed"}
            metrics.update(collected=len(outcomes), predicted=len(matched), discrepancies=len(wrong),
                           predicted_test_s=round(sum(hits[i].duration_s for i in matched), 3))
            if wrong:
                marker = common / "suite-gate" / "selected-reuse.blocked"
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
        except Exception:
            metrics["report_unavailable"] = True
        return result


def _isolated(repo, common, chosen, metrics):
    from lib import gate_retention, suite_gate as gate

    blocked = common / "suite-gate" / "selected-reuse.blocked"
    sha = _clean_commit(repo)
    if not sha or blocked.exists() or gate.hermetic_unavailable():
        return None
    # Linked worktrees of one commit share a lock. The waiter verifies its own
    # checkout again and performs a new pytest collection against the published rows.
    key = hashlib.sha256(repr((sha, chosen.selectors)).encode()).hexdigest()
    start = time.monotonic()
    with gate._exclusive(common / "suite-gate" / "check-locks" / (key[:3] + ".lock")):
        if _clean_commit(repo) != sha or blocked.exists():
            return None
        metrics.update(mode="isolated", wait_s=round(time.monotonic() - start, 3))
        with gate_retention.sandbox(gate.SANDBOX_PARENT, gate.SANDBOX_PREFIX) as root:
            run = gate.default_runner(repo, sha, root, select=chosen.selectors, check_files=chosen.files,
                                      timeout_s=gate.configured_timeout_s())
            if not run.hermetic or run.sandbox_core_sha != sha or run.pytest_exit is None or run.timed_out:
                return None
            if _clean_commit(repo) != sha or blocked.exists():
                return None
            actual = gate.ran_ids(run)
            if run.pytest_exit == 0 and not (actual or run.reused):
                return None
            metrics.update(ran=len(actual), reused=len(run.reused), stored=run.stored_results,
                           cpu_s=round(run.cpu_s, 3))
            return RunResult(run.pytest_exit, stdout=run.log_tail, stderr=run.store_note)


def try_check(command: str, cwd: str | None, metrics: dict, execute) -> RunResult | None:
    """None asks the caller to execute the unmodified command. Never retry a shadowed shell call."""
    mode = os.environ.get(MODE_ENV, "shadow")
    if mode not in ("shadow", "isolated") or any(os.environ.get(k) for k in _CONFLICTS):
        return None
    result, started = None, False

    def once(prefix):
        nonlocal result, started
        started = True
        result = execute(prefix)
        return result

    try:
        chosen = selection(command)
        if not chosen:
            return None
        repo = Path(cwd or os.getcwd()).resolve()
        if not (repo / "scripts/tests/conftest.py").is_file() or not (repo / ".git").exists():
            return None
        from lib import suite_gate as gate

        common = Path(gate._common_dir(repo)).resolve()
        if common != Path(gate._common_dir(REPO)).resolve():
            return None
        if mode == "isolated":
            return _isolated(repo, common, chosen, metrics)
        return _shadow(repo, common, chosen, metrics, once)
    except Exception as exc:
        if started and result is None:
            raise
        metrics["fallback"] = type(exc).__name__
        return result
