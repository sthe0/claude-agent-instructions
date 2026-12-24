"""Cross-session reuse for isolated pytest. Ordinary file checks compare predictions.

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
_PRESENTATION = {"-q", "--quiet", "--disable-warnings", "--tb=short", "--tb=line", "--tb=no"}
_CONFLICTS = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_CURRENT_TEST",
              "PYTEST_XDIST_WORKER", "CORE_TEST_REPORT", "CORE_RESULT_REUSE_IDS", "CORE_DEP_TRACER",
              "CORE_CATALOGUE_KEY_EXCLUDE", "SUITE_GATE_EXTRA_PYTHONPATH")
_AUTO_CONFLICTS = (
    "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE", "PYTHONNOUSERSITE", "PYTHONSAFEPATH",
    "PYTHONWARNINGS", "PYTHONHASHSEED", "PYTHONOPTIMIZE", "PYTEST_XDIST_AUTO_NUM_WORKERS",
    "PYTHONINTMAXSTRDIGITS", "PYTHONDEVMODE", "PYTHONUTF8", "PYTHONIOENCODING",
    "BASH_ENV", "BASH_FUNC_python%%", "BASH_FUNC_python3%%", "BASH_FUNC_pytest%%",
    "CORE_RESULT_STORE", "CORE_RESULT_REUSE_SELECTED", "CORE_RESULT_REUSE_OUT", "CORE_TESTS_LAUNCH_LOG",
    "CORE_DEP_TRACER_ROOT", "CORE_DEP_TRACER_DIR", "CORE_DEP_TRACER_CHILD_DIR", "CORE_DEP_TRACER_NO_SUBPROCESS",
    # Keep opt-in tests, alternate sources and golden regeneration on the caller's command.
    # Dropping an input can turn a failing test into a skip even on a completely cold run.
    "AGENTCTL_SLOW_TESTS", "AGENTCTL_SLOW_BASE", "AGENTCTL_CAP_BASIS", "EFFORT_RULES_REGISTRY",
    "ARC_CANARY_RUN", "ARC_LAND_PR_SH", "AGENT_OPENCODE_CREDENTIAL_TESTS", "AGENT_OPENCODE_PROBE_STATE",
    "SYNC_SCRIPT", "E2E_JUDGE_STUB_DIR", "PLAN_CONVERT_ACCEPT_PLAN", "HOST_LLM_SITES_REGEN", "HOST_LAUNCH_REGEN",
)


def _auto_overridden() -> bool:
    # Isolation discards these inputs. Even an empty path can be meaningful
    # (e.g. Path(os.environ.get("AGENTCTL_CAP_BASIS", default))).
    return (any(k in os.environ for k in _AUTO_CONFLICTS)
            or any(k.startswith(("PLAN_DASHBOARD_", "HOOK_CONTRACT_", "COVERAGE_", "CLAUDE_RECOVER_"))
                   or k.endswith(("_MUTANT", "_MUTANTS", "_MUTATION", "_MUTATION_CHILD")) for k in os.environ))


@dataclass(frozen=True)
class Selection:
    selectors: tuple[str, ...]
    files: tuple[str, ...]


def selection(command: str, *, syntax_only: bool = False, allow_suite: bool = False) -> Selection | None:
    """Use syntax_only for declarations and cache labels, never to substitute an execution."""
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
    if allow_suite and [a for a in args if a not in _PRESENTATION] in (["scripts/tests"], ["scripts/tests/"]):
        return Selection((), ())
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


def cache_tag(command: str) -> bytes:
    """Partition both session caches before lookup. Syntax alone never authorizes execution."""
    mode = os.environ.get(MODE_ENV, "auto")
    if mode == "isolated":
        return b"isolated-pytest-v2\x00"
    if mode == "auto" and "scripts/tests" in command:
        body = command.rpartition(" && ")[2] if command.startswith("cd ") else command
        chosen = selection(body, syntax_only=True, allow_suite=True)
        if chosen and not chosen.files and not any(os.environ.get(k) for k in _CONFLICTS) and not _auto_overridden():
            try:
                if selection(body, allow_suite=True) == chosen:
                    return b"auto-pytest-suite-v2\x00"
            except OSError:
                pass  # a disappeared launcher cannot use an isolated green
    return b""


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


def _full_result(run, sha, details):
    """Preserve raw failures for the caller's own regression policy. Never use a landing verdict."""
    from lib import suite_gate as gate

    observation = gate.observe(run, sha)
    if observation.reason or observation.unfinished or not run.report_path:
        return RunResult(2, stderr=observation.reason or "incomplete suite report")
    report = gate._test_report()
    rows = report.read_lines(run.report_path)
    collected = set(report.collected_ids(rows))
    failed = set(observation.failed)
    if (run.pytest_exit != int(bool(failed)) or not (collected or run.reused)
            or not failed <= collected or collected.intersection(run.reused)
            or failed != {r["nodeid"] for r in rows if r.get("when") == "call" and r.get("outcome") == "failed"}
            or any(r.get("outcome") == "failed" and r.get("when") != "call" for r in rows)):
        return RunResult(2, stderr="collection, fixture or inconsistent suite result")
    if details is not None:
        details.update(sha=sha, failed=sorted(failed))
    return RunResult(run.pytest_exit, stdout=run.log_tail, stderr=run.store_note)


def _isolated(repo, common, chosen, metrics, *, details=None, committed_head=None):
    from lib import gate_retention, suite_gate as gate

    blocked = common / "suite-gate" / "selected-reuse.blocked"
    # Only the mid-task launcher explicitly asks to check committed files
    # even with local edits. Normal verify and selected checks require a clean tree.
    def current():
        return gate.shared.resolve_commit(repo, "HEAD") if committed_head else _clean_commit(repo)

    sha = current()
    if committed_head and sha != committed_head:
        metrics["fallback"] = "changed_while_waiting"
        return None
    if not sha or blocked.exists() or gate.hermetic_unavailable():
        metrics["fallback"] = "dirty" if not sha else "blocked" if blocked.exists() else "isolation_unavailable"
        return None
    # Linked worktrees of one commit share a lock. The waiter verifies its own
    # checkout again and performs a new pytest collection against the published rows.
    key = hashlib.sha256(repr((sha, chosen.selectors)).encode()).hexdigest()
    start = time.monotonic()
    lock = (gate._exclusive(common / "suite-gate" / "check-locks" / (key[:3] + ".lock"))
            if chosen.files else gate.candidate_lock(common, sha))
    with lock:
        metrics["reuse_lock_s"] = round(time.monotonic() - start, 6)
        if not chosen.files:
            # A full check has committed to this revision. Falling through to
            # the original shell command here would start an untraced suite
            # on a different revision after waiting for the first one.
            metrics.update(mode="isolated", scope="suite")
        if current() != sha:
            metrics["fallback"] = "changed_while_waiting"
            if not chosen.files:
                return RunResult(2, stderr="checkout changed while waiting for the suite lock")
            return None
        if blocked.exists():
            metrics["fallback"] = "blocked"
            return None
        if chosen.files:
            metrics.update(mode="isolated", scope="files")
        with gate_retention.sandbox(gate.SANDBOX_PARENT, gate.SANDBOX_PREFIX) as root:
            run = gate.default_runner(repo, sha, root, select=chosen.selectors, check_files=chosen.files,
                                      timeout_s=gate.configured_timeout_s(),
                                      purpose="selection" if chosen.files else "midtask" if committed_head else "verify",
                                      still_current=lambda: current() == sha and not blocked.exists())
            metrics.update(slot_wait_s=round(run.slot_wait_s, 6), execution_s=round(run.duration_s, 6),
                           build_s=round(run.build_s, 6), cpu_s=round(run.cpu_s, 3),
                           disk_sample_incomplete=run.disk_sample_incomplete)
            if (not run.hermetic or run.sandbox_core_sha != sha or run.pytest_exit is None or run.timed_out
                    or current() != sha or blocked.exists()):
                metrics["fallback"] = "incomplete_or_changed"
                if not chosen.files:
                    return RunResult(2, stderr=run.slots_unavailable or run.detail or "incomplete or changed suite")
                return None
            actual = gate.ran_ids(run)
            metrics.update(ran=len(actual), reused=len(run.reused), stored=run.stored_results,
                           reuse_group=run.reuse_group, reuse_misses=dict(run.reuse_misses),
                           reuse_active=run.reuse_active, always_rerun=run.always_rerun_tests,
                           rerun_reasons=dict(run.always_rerun_reasons), store_issue=bool(run.store_note))
            if not chosen.files:
                return _full_result(run, sha, details)
            if run.pytest_exit == 0 and not (actual or run.reused):
                return None
            return RunResult(run.pytest_exit, stdout=run.log_tail, stderr=run.store_note)


def verify_suite(repo: Path, *, committed_head: str | None = None) -> tuple[int, dict]:
    """One explicit, isolated full run. No baseline, retries, waiver or admission record."""
    from lib import suite_gate as gate

    metrics, details = {}, {}
    try:
        repo = repo.resolve()
        common = Path(gate._common_dir(repo)).resolve()
        if (common != Path(gate._common_dir(REPO)).resolve() or not (repo / ".git").exists()
                or not (repo / "scripts/tests/conftest.py").is_file() or any(os.environ.get(k) for k in _CONFLICTS)):
            return 2, {"status": "unavailable", "reason": "unsupported repository or environment"}
        result = _isolated(repo, common, Selection((), ()), metrics, details=details,
                           committed_head=committed_head)
        if result is None or result.returncode not in (0, 1) or "failed" not in details:
            reason = result.stderr if result is not None else metrics.get("fallback", "no evidence")
            return 2, {"status": "unavailable", "reason": reason, "metrics": metrics}
        return result.returncode, {"status": "failed" if result.returncode else "passed", **details, "metrics": metrics}
    except Exception as exc:
        return 2, {"status": "unavailable", "reason": type(exc).__name__, "metrics": metrics}


def midtask_suite(repo: Path, head: str) -> int:
    """Check committed HEAD. Exit 75 permits the clone path only before starting pytest."""
    if (_auto_overridden() or any(os.environ.get(k) for k in _CONFLICTS)
            or os.environ.get(MODE_ENV, "auto") not in ("auto", "isolated")):
        return 75
    code, report = verify_suite(repo, committed_head=head)
    if code == 2 and report.get("reason") in ("blocked", "isolation_unavailable"):
        return 75
    if (code not in (0, 1) or report.get("sha") != head
            or bool(code) != bool(report.get("failed"))):
        print("mid-task suite unavailable:", report.get("reason", "changed commit"), file=sys.stderr)
        return 2
    stats = report["metrics"]
    print(f"mid-task suite at {head}: ran {stats['ran']}, reused {stats['reused']}")
    outside = False
    for node in report["failed"]:
        known = node.partition("::")[0] == "scripts/tests/test_self_diagnose.py"
        print("known-red on main (tolerated):" if known else "FAILURE:", node)
        outside |= not known
    return int(outside)


def try_check(command: str, cwd: str | None, metrics: dict, execute) -> RunResult | None:
    """None asks the caller to execute the unmodified command. Never retry a shadowed shell call."""
    mode = os.environ.get(MODE_ENV, "auto")
    if mode not in ("auto", "shadow", "isolated"):
        metrics["fallback"] = "disabled"
        return None
    if any(os.environ.get(k) for k in _CONFLICTS):
        metrics["fallback"] = "environment"
        return None
    result, started = None, False

    def once(prefix):
        nonlocal result, started
        started = True
        result = execute(prefix)
        return result

    try:
        repo = Path(cwd or os.getcwd()).resolve()
        # Plans often restate the exact absolute venue. Strip only this literal
        # no-op for parsing. Never split or skip any other shell clause.
        prefix = f"cd {shlex.quote(str(repo))} && "
        redundant_cd = command.startswith(prefix)
        chosen = selection(command.removeprefix(prefix), allow_suite=mode != "shadow")
        if not chosen:
            metrics["fallback"] = "unsupported_command"
            return None
        if mode == "auto":
            if not chosen.files and _auto_overridden():
                metrics["fallback"] = "environment"
                return None
            mode = "shadow" if chosen.files else "isolated"
        if not (repo / "scripts/tests/conftest.py").is_file() or not (repo / ".git").exists():
            metrics["fallback"] = "different_repository"
            return None
        from lib import suite_gate as gate

        common = Path(gate._common_dir(repo)).resolve()
        if common != Path(gate._common_dir(REPO)).resolve():
            metrics["fallback"] = "different_repository"
            return None
        if mode == "isolated":
            return _isolated(repo, common, chosen, metrics)
        # A variable assignment on the cd builtin would not reach pytest.
        shadow_exec = (lambda assignment: once("export " + assignment + "&& ")) if redundant_cd else once
        return _shadow(repo, common, chosen, metrics, shadow_exec)
    except Exception as exc:
        if started and result is None:
            raise
        metrics["fallback"] = type(exc).__name__
        if metrics.get("scope") == "suite":
            return RunResult(2, stderr="isolated suite unavailable: " + type(exc).__name__)
        return result
