"""Pre-land suite gate: a change may land on main only if it adds no test failure the tip lacks.

Difficulty removed: a change that passes review can still break a test far from the files it
touched, and nothing ran the whole suite before the push. The rule "landing into origin/main
refuses a commit whose full-suite run fails a test that the remote tip's own run does not" is
decidable from two suite runs, so the decision is pure functions of recorded failed node ids; git,
the filesystem, the sandbox and pytest are the edges (``run_suite``, ``default_runner``).

Both runs happen in an isolated sandbox root built by scripts/instruction-sandbox.sh: the candidate
in one, and - only when the candidate fails something - the tip in another, cached by tip sha. A
failure present in the tip's baseline is not the candidate's doing and does not block; a failure
absent from it - a failed test, or one that never finished because the run was killed after collection -
is rerun twice, each time in a fresh serial pytest process, and blocks when it fails either rerun; a
test that passes both is unconfirmed, no longer holds the landing and goes to the flaky journal
(scripts/lib/flake_list.py). Memory and docs markdown cannot fail
a test, so a landing that changes nothing else is exempt, decided from git's own path list.

Built on scripts/lib/landing_gate.py (binding, record store, pre-push loop); records are
``suite-run/v1`` under ``<git common dir>/suite-gate/<candidate_sha>.json`` and ``suite-baseline/v1``
under ``<git common dir>/suite-gate/baseline/<tip_sha>.json``.

Fail closed throughout: a missing, unreadable or inconsistent record, an unverifiable run and any
git error are refusals, never admissions.
"""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import re
import resource
import shutil
import signal
import site
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Protocol, Sequence

from . import catalogue_key
from . import config_root
from . import flake_list
from . import gate_retention
from . import hermetic_run
from . import landing_gate as shared
from . import result_store
from . import test_slots
from .landing_gate import ADMITTED, NOT_REQUIRED, REFUSED, Decision, GateError, PrePushResult, defuse, one_line, short

SCHEMA = "suite-run/v1"
BASELINE_SCHEMA = "suite-baseline/v1"
RECORD_DIR = "suite-gate"
BASELINE_DIR = "suite-gate/baseline"
GATE_SCRIPT = "scripts/suite-gate.py"
DEFAULT_REMOTE = "origin"
DEFAULT_TRUNK = "main"
SANDBOX_SCRIPT = "instruction-sandbox.sh"
HERMETIC_SCRIPT = Path(__file__).resolve().parent / "hermetic_run.py"
SOURCE_OBJECTS_DIR = "source-objects"
NOT_HERMETIC = "NOT HERMETIC"
ALTERNATES = Path("core/.git/objects/info/alternates")
SANDBOX_PARENT = "/tmp"
SANDBOX_PREFIX = "instruction-sandbox."

CONFIG_KEY = "suite-gate-timeout-s"
DEFAULT_TIMEOUT_S = 7200  # config.md: suite-gate-timeout-s (a test keeps the two equal)
BUILD_TIMEOUT_S = 600
KILL_GRACE_S = 10
LOG_TAIL_LINES = 400
NO_TESTS_COLLECTED_EXIT = 5
CAP_RUN_SLACK_S = 30
CAP_RUN_EXTRA_KEY = "fanout-cap-extra-tasks"
CAP_RUN_EXTRA_TASKS = 512  # config.md: fanout-cap-extra-tasks
DISK_SAMPLE_S = 60
DISK_BUDGET_S = 5.0
RERUN_ROUNDS = 2
MAX_UNFINISHED_RERUN = 200
JUNIT_NAME = "junit.xml"
REPORT_NAME = "tests.jsonl"

PASS, FAIL, UNAVAILABLE = "PASS", "FAIL", "UNAVAILABLE"
STATUSES = (PASS, FAIL, UNAVAILABLE)
COMPLETE = "COMPLETE"

EXEMPT = "exempt"
REQUIRED = "required"
EXEMPT_DIRS = ("memory-global/", "docs/")
EXEMPT_SUFFIX = ".md"

RUN_COMMAND = "python3 scripts/suite-gate.py run"

FAILURES_ENV = "SUITE_GATE_FAILURES"
REPORT_ENV = "CORE_TEST_REPORT"  # scripts/tests/_test_report.py
TRACER_ENV = "CORE_DEP_TRACER"  # scripts/tests/dep_tracer.py
TRACER_DIR_ENV = "CORE_DEP_TRACER_DIR"
TRACER_DIR_NAME = "dep-tracer"
REUSE_PLUGIN_MODULE = "result_reuse_plugin"  # scripts/tests/result_reuse_plugin.py
REUSE_IDS_NAME = "reuse-ids.txt"
REUSE_OUT_NAME = "reuse-out"
EXTRA_PYTHONPATH_ENV = "SUITE_GATE_EXTRA_PYTHONPATH"
XDIST_WORKERS_ENV = "PYTEST_XDIST_AUTO_NUM_WORKERS"
PLUGIN_MODULE = "suite_gate_plugin"
PLUGIN_SOURCE = '''\
"""pytest plugin of the suite gate: record the node id of every failed test and collection."""
import os


class _Recorder:
    def __init__(self, path):
        self.path = path
        self.failed = set()

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.failed.add(report.nodeid)

    def pytest_collectreport(self, report):
        if report.failed:
            self.failed.add(report.nodeid)

    def pytest_sessionfinish(self, session):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("".join(node + "\\n" for node in sorted(self.failed)))


def pytest_configure(config):
    path = os.environ.get("SUITE_GATE_FAILURES")
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(_Recorder(path), "suite-gate-recorder")
'''

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "suite-gate", "GIT_AUTHOR_EMAIL": "suite-gate@localhost",
    "GIT_COMMITTER_NAME": "suite-gate", "GIT_COMMITTER_EMAIL": "suite-gate@localhost",
}


def admission_line(candidate_sha: str) -> str:
    """The one line the hook prints on admitting a push through a suite record, exactly as printed.

    Hook output is defused, so a sha containing ``403`` is printed broken (``4·03``); returning the
    defused form keeps every comparison with the printed line true for any sha."""
    return defuse(f"pre-push: suite gate admitted {candidate_sha}")


# ── configuration ─────────────────────────────────────────────────────────

def configured_timeout_s(config_path: str | Path | None = None) -> int:
    """Per-run wall-clock limit: the config.md row, else the equal code constant."""
    try:
        from agentctl.config import parse_config_md

        raw = parse_config_md(Path(config_path) if config_path else None).get(CONFIG_KEY, "")
        value = int(raw)
    except (ImportError, OSError, ValueError):
        return DEFAULT_TIMEOUT_S
    return value if value > 0 else DEFAULT_TIMEOUT_S


# ── applicability and exemption ───────────────────────────────────────────

def is_exempt_path(path: str) -> bool:
    parts = path.split("/")
    if not path or path.startswith("/") or "" in parts or "." in parts or ".." in parts:
        return False
    return path.endswith(EXEMPT_SUFFIX) and path.startswith(EXEMPT_DIRS)


def gate_applies(repo: str | Path, tip: str, candidate: str) -> bool:
    """The gate binds a repository that carries the suite gate in the tip or the candidate."""
    return shared.path_in_tree(repo, tip, GATE_SCRIPT) or shared.path_in_tree(repo, candidate, GATE_SCRIPT)


def landing_exemption(repo: str | Path, tip: str, candidate: str) -> list[str] | None:
    """The changed files when the landing is memory/docs markdown only, else None.

    The only input is git's own path list for the two commits; nothing a caller passes can
    name a file exempt, and an empty list is not an exemption.
    """
    paths = shared.changed_paths(repo, tip, candidate)
    if paths and all(is_exempt_path(p) for p in paths):
        return paths
    return None


def landing_scope(repo: str | Path, tip: str, candidate: str) -> tuple[str, list[str]]:
    """(NOT_REQUIRED | EXEMPT | REQUIRED, the exempt files)."""
    if not gate_applies(repo, tip, candidate):
        return NOT_REQUIRED, []
    exempt = landing_exemption(repo, tip, candidate)
    if exempt is not None:
        return EXEMPT, exempt
    return REQUIRED, []


# ── run results and their classification ──────────────────────────────────

@dataclass(frozen=True)
class SuiteRun:
    pytest_exit: int | None
    failures: tuple[str, ...] = ()
    sandbox_core_sha: str = ""
    timed_out: bool = False
    build_ok: bool = True
    xdist_ok: bool = True
    detail: str = ""
    slots_unavailable: str = ""
    log_tail: str = ""
    build_s: float = 0.0
    duration_s: float = 0.0
    cpu_s: float = 0.0
    peak_disk_mb: int | None = None
    slot_wait_s: float = 0.0
    slots_held: int = 0
    slots_source: str = ""
    queued_at: str = ""
    slots_acquired_at: str = ""
    timeout_started_at: str = ""
    pytest_argv: tuple[str, ...] = ()
    junit_path: str = ""
    report_path: str = ""
    hermetic: bool = False
    hermetic_reason: str = ""
    reuse_active: bool = False
    reused: Mapping[str, str] = dataclasses.field(default_factory=dict)  # id -> candidate sha of the stored pass
    stored_results: int = 0
    always_rerun_tests: int = 0
    always_rerun_reasons: Mapping[str, int] = dataclasses.field(default_factory=dict)
    ran_tests: tuple[str, ...] = ()  # read from the report while the sandbox still exists
    store_note: str = ""
    reuse_warning: str = ""
    reused_test_s: float = 0.0
    catalogue_reused_s: Mapping[str, float] = dataclasses.field(default_factory=dict)  # reused catalogue id -> test-seconds it took
    catalogue_ran: tuple[str, ...] = ()  # registered catalogue tests this run ran
    reuse_group: str = ""  # correlation only, never evidence that a pass holds
    reuse_misses: Mapping[str, int] = dataclasses.field(default_factory=dict)
    disk_sample_incomplete: bool = False


class Runner(Protocol):
    def __call__(self, repo: Path, sha: str, root: Path, *,
                 select: Sequence[str], timeout_s: int) -> SuiteRun: ...


def _precondition(run: SuiteRun, expected_sha: str) -> str:
    """Why the run proves nothing whatever it reports, or an empty string."""
    if run.slots_unavailable:
        return run.slots_unavailable
    if run.timed_out:
        return f"pytest did not finish within the timeout{_detail(run)}"
    if not run.build_ok:
        return f"sandbox build failed{_detail(run)}"
    if not run.xdist_ok:
        return "pytest-xdist is not importable, so the suite cannot finish in time"
    if run.sandbox_core_sha != expected_sha:
        return (f"sandbox was built from {short(run.sandbox_core_sha)}, "
                f"not the commit under test {short(expected_sha)}")
    return ""


def process_cap_reason() -> str:
    """The reason naming the cap when the run's own task budget stopped thread creation."""
    return ("process-cap: the run's own task cap refused thread creation (a bound the "
            "cap-run.sh --own-tasks budget enforced, not a code failure)")


def classify(run: SuiteRun, expected_sha: str) -> tuple[tuple[str, ...], str]:
    """(failed node ids, unavailable reason); a non-empty reason means the ids prove nothing."""
    reason = _precondition(run, expected_sha)
    if reason:
        return (), reason
    if _cap_caused_thread_error(run):
        return (), process_cap_reason()
    ids = tuple(sorted(set(run.failures)))
    if run.pytest_exit == 0:
        if ids:
            return (), "pytest exited 0 yet the recorder saw failures"
        return (), ""
    if run.pytest_exit == 1:
        if not ids:
            return (), "pytest exited 1 but the recorder saw no failed test"
        return ids, ""
    if run.pytest_exit == hermetic_run.RUNNER_FAILED_EXIT and run.hermetic:
        last_line = run.log_tail.strip().splitlines()[-1:] or [""]
        return (), (f"the hermetic runner failed before pytest ran (exit {run.pytest_exit}; "
                    "cap-run's own timeout exits the same code when it fails itself)"
                    f"{': ' + one_line(last_line[0], 200) if last_line[0] else ''}")
    return (), f"pytest exited {run.pytest_exit}{_detail(run)}"


def _detail(run: SuiteRun) -> str:
    return f": {one_line(run.detail, 200)}" if run.detail else ""


THREAD_ERROR_MARKERS = (
    "can't start new thread",        # Python's RuntimeError when fork/clone hits RLIMIT_NPROC
    "thread constructor failed",     # the C++ runtime's message for the same refusal (pytest -6)
    "pthread_create failed",         # glibc's own wording of the same EAGAIN
)


def _cap_caused_thread_error(run: SuiteRun) -> bool:
    """Thread creation failed inside a capped run: the cap refused, the code did not break.

    cap-run.sh bounds every gate run, so a thread-creation refusal means the run's own
    tree reached its budget: about the machine, not about the change under test. Such a
    run proves nothing (UNAVAILABLE naming the cap), never a counted test failure — the
    failing landing turned ~1179 of these into pytest -6 and a gate refusal.
    """
    if run.pytest_exit in (None, 0):
        return False
    text = f"{run.log_tail}\n{run.detail}"
    return any(marker in text for marker in THREAD_ERROR_MARKERS)


def subtract(candidate_ids: Iterable[str], baseline_ids: Iterable[str]) -> list[str]:
    """Candidate failures the baseline does not have, by node id."""
    known = set(baseline_ids)
    return sorted(i for i in set(candidate_ids) if i not in known)


@functools.cache
def _test_report():
    """scripts/tests/_test_report.py, the module that writes and reads a run's per-test report."""
    path = Path(__file__).resolve().parents[1] / "tests" / "_test_report.py"
    spec = importlib.util.spec_from_file_location("suite_gate_test_report", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True)
class Observation:
    """What one pytest process showed: the ids it ran to a failure, the collected ids that never finished,
    the ids it ran to a pass, and the reason it proves nothing (then the id sets are empty)."""
    failed: tuple[str, ...] = ()
    unfinished: tuple[str, ...] = ()
    passed: frozenset[str] = frozenset()
    reason: str = ""


def observe(run: SuiteRun, expected_sha: str) -> Observation:
    """``classify`` plus the per-test report: a run killed after collection yields unfinished ids.

    A run with no report keeps ``classify``'s reading (failed ids only). A report with no ``collected``
    line means the run died before collection finished, so it proves nothing.
    """
    reason = _precondition(run, expected_sha)
    if reason:
        return Observation(reason=reason)
    if _cap_caused_thread_error(run):
        # The cap stopped the run's own threads: its ids (failed or unfinished) say
        # nothing about the change under test, so they must not enter partial sets.
        return Observation(reason=process_cap_reason())
    if not run.report_path:
        ids, reason = classify(run, expected_sha)
        return Observation(failed=ids, reason=reason)
    try:
        lines = _test_report().read_lines(run.report_path)
    except OSError as exc:
        return Observation(reason=f"the per-test report is unreadable: {one_line(str(exc), 160)}")
    report = _test_report()
    if not report.collected_ids(lines):
        if run.reused and run.pytest_exit == 0 and not run.failures:
            return Observation()  # every test was left out as reused: nothing ran, nothing failed
        return Observation(reason="the run died before collection finished (its report has no collected test)")
    outcome = report.outcomes(lines)
    failed = tuple(sorted({*run.failures, *(i for i, o in outcome.items() if o == "failed")}))
    unfinished = tuple(sorted(i for i, o in outcome.items() if o == "unfinished"))
    # A skip says nothing about whether the test passes, so it is not evidence a rerun passed.
    passed = frozenset(i for i, o in outcome.items() if o == "passed") - set(failed)
    if run.pytest_exit in (0, 1):
        reason = classify(run, expected_sha)[1]
        if reason:
            return Observation(reason=reason)
    elif (run.pytest_exit == hermetic_run.RUNNER_FAILED_EXIT and run.hermetic) or not unfinished:
        # An exit other than 0 or 1 is taken as a run cut short only when a collected test never finished;
        # a session that broke after every test ran must not pass on the failures it did report.
        return Observation(reason=classify(run, expected_sha)[1])
    return Observation(failed, unfinished, passed)


def reported_failures(run: SuiteRun) -> frozenset[str]:
    """The ids a run reported failed, even when the run as a whole proves nothing (cut short, timed out)."""
    ids = set(run.failures)
    if run.report_path:
        try:
            ids |= {i for i, o in _test_report().outcomes(_test_report().read_lines(run.report_path)).items()
                    if o == "failed"}
        except OSError:
            pass
    return frozenset(ids)


class JoinRefused(ValueError):
    """Two partial sets that must not be combined."""


@dataclass(frozen=True)
class PartialSet:
    """The ids a stage of one verdict covered and the ones that need no further word, bound to (candidate, tip).

    ``passing`` holds the ids the stage saw pass and, in the full run's set, the ids that already fail on
    the tip's baseline (they are not this candidate's failures)."""
    candidate_sha: str
    tip_sha: str
    covered: frozenset[str]
    passing: frozenset[str]


def join_partial_sets(first: PartialSet, second: PartialSet) -> PartialSet:
    """The only way the full run's passing ids and the reruns' passing ids are combined.

    Refuses a different candidate, a different tip, and a second set that does not cover exactly the
    first set's non-passing ids.
    """
    if first.candidate_sha != second.candidate_sha:
        raise JoinRefused(f"the sets are of different candidates: {short(first.candidate_sha)} "
                          f"and {short(second.candidate_sha)}")
    if first.tip_sha != second.tip_sha:
        raise JoinRefused(f"the sets are of different tips: {short(first.tip_sha)} and {short(second.tip_sha)}")
    if second.covered != first.covered - first.passing:
        raise JoinRefused("the second set does not cover exactly the first set's non-passing ids")
    return PartialSet(first.candidate_sha, first.tip_sha, first.covered, first.passing | second.passing)


def derive_status(new_failures: Sequence[str], unavailable_reason: str) -> str:
    if new_failures:
        return FAIL
    if unavailable_reason:
        return UNAVAILABLE
    return PASS


# ── admission ─────────────────────────────────────────────────────────────

def _waiver_ok(waiver: object) -> bool:
    return isinstance(waiver, dict) and bool(one_line(waiver.get("reason") or "")) and bool(waiver.get("at"))


def admission_summary(record: dict) -> str:
    waiver = record.get("waiver")
    if record.get("status") == UNAVAILABLE and isinstance(waiver, dict):
        return one_line(f"UNAVAILABLE, waived: {waiver.get('reason', '')} [{record.get('unavailable_reason', '')}]", 600)
    return str(record.get("status"))


SETTLED = ("confirmed", "unconfirmed")


def _pass_has_a_test_result(record: dict) -> bool:
    """Whether the recorded test command's own result can stand behind a pass.

    ``classify`` reads a test command's ids only when it finished (exit 0 or 1); any other exit
    is an unavailable run. The one exception is a run cut short after collection. Its record
    accounts for each id it left unfinished (``_execute``, ``_rerun_detail``): the id fails on
    the tip as well, or a rerun settled it and the record says how.
    """
    exit_code = record.get("pytest_exit")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code in (0, 1):
        return True
    unfinished = record.get("unfinished")
    on_tip, reruns = record.get("baseline_failures"), record.get("reruns")
    if not (isinstance(unfinished, list) and unfinished
            and isinstance(on_tip, list) and isinstance(reruns, dict)):
        return False
    return all(i in on_tip or (isinstance(reruns.get(i), dict) and reruns[i].get("result") in SETTLED)
               for i in unfinished)


def record_admits(record: object, candidate_sha: str, tip: str) -> tuple[bool, str]:
    """(admitted, reason). Binds the record to the candidate and to the live remote tip.

    A pass is read only from a record whose test command finished or left nothing unaccounted
    for: the status alone does not make a failed or cancelled command a pass.
    """
    if not isinstance(record, dict):
        return False, "record is not a JSON object"
    bound, why_not = shared.check_binding(
        record, schema=SCHEMA, candidate_sha=candidate_sha, live_remote_sha=tip,
        rerun_hint="merge it into the candidate and rerun the suite gate",
    )
    if not bound:
        return False, why_not
    status = record.get("status")
    new_failures = record.get("new_failures")
    reason = record.get("unavailable_reason")
    if status not in STATUSES or not isinstance(new_failures, list) or not isinstance(reason, str):
        return False, "record is malformed"
    if derive_status(new_failures, reason) != status:
        return False, "record's status contradicts its own failure lists"
    if status == FAIL:
        shown = ", ".join(one_line(i, 120) for i in new_failures[:3])
        more = f", +{len(new_failures) - 3} more" if len(new_failures) > 3 else ""
        return False, f"the candidate adds {len(new_failures)} test failure(s) absent on the tip: {shown}{more}"
    if status == PASS:
        if not _pass_has_a_test_result(record):
            return False, (f"record claims PASS for a test command that exited {record.get('pytest_exit')!r}: "
                           "a pass is read only from a command that finished (exit 0 or 1), or from "
                           "unfinished tests the record shows failing on the tip or settled by reruns")
        return True, PASS
    if not _waiver_ok(record.get("waiver")):
        return False, (
            f"suite result is UNAVAILABLE and carries no waiver ({one_line(reason, 240)}); "
            "rerun it, or waive with a recorded reason"
        )
    return True, admission_summary(record)


# ── records ───────────────────────────────────────────────────────────────

def candidate_record(common_dir: str | Path, candidate_sha: str) -> dict | None:
    return shared.load_record(common_dir, RECORD_DIR, candidate_sha)


def baseline_record(common_dir: str | Path, tip: str) -> dict | None:
    return shared.load_record(common_dir, BASELINE_DIR, tip)


def usable_baseline(record: object, tip: str) -> bool:
    """A cached baseline is reused only when complete, keyed by this tip and built from it."""
    return (
        isinstance(record, dict)
        and record.get("schema") == BASELINE_SCHEMA
        and record.get("status") == COMPLETE
        and record.get("tip_sha") == tip
        and record.get("sandbox_core_sha") == tip
        and isinstance(record.get("failures"), list)
    )


def keep_run_files(run: SuiteRun, common_dir: Path, dirname: str, sha: str) -> dict[str, str]:
    """Copy the run's JUnit XML and per-test report beside its record, before the sandbox goes."""
    kept = {"junit_xml": "", "tests_jsonl": ""}
    for key, source, suffix in (("junit_xml", run.junit_path, ".junit.xml"),
                                ("tests_jsonl", run.report_path, ".tests.jsonl")):
        if source and Path(source).is_file():
            target = shared.record_path(common_dir, dirname, sha).with_suffix(suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            kept[key] = str(target)
    return kept


def cost_fields(run: SuiteRun) -> dict:
    """What a run cost and when its slots and timeout started; a run that held no slot has no wait."""
    return {
        "cpu_s": round(run.cpu_s, 1),
        "peak_disk_mb": run.peak_disk_mb,
        **({"disk_sample_incomplete": True} if run.disk_sample_incomplete else {}),
        "slot_wait_s": round(run.slot_wait_s, 3),
        "slots_held": run.slots_held,
        "slots_source": run.slots_source,
        "queued_at": run.queued_at,
        "slots_acquired_at": run.slots_acquired_at,
        "timeout_started_at": run.timeout_started_at,
        "pytest_argv": list(run.pytest_argv),
        "hermetic": run.hermetic,
        "hermetic_reason": run.hermetic_reason,
    }


def _write_log(common_dir: Path, dirname: str, sha: str, tail: str) -> str:
    path = shared.record_path(common_dir, dirname, sha).with_suffix(".log")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = tail.splitlines()[-LOG_TAIL_LINES:]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


# ── decisions ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class LandingDecision:
    admitted: bool
    kind: str
    line: str
    record_path: Path | None = None
    reason: str = ""


def exempt_files(paths: Sequence[str]) -> str:
    return ", ".join(paths)


def _decision(admitted: bool, kind: str, reason: str, record: Path | None = None) -> LandingDecision:
    if kind == NOT_REQUIRED:
        line = f"SUITE: not required ({reason})"
    elif kind == EXEMPT:
        line = f"SUITE: exempt (memory/docs-only): {reason}"
    elif admitted:
        line = f"SUITE: ADMITTED ({reason})"
    else:
        line = f"SUITE: REFUSED: {one_line(reason, 600)}"
    return LandingDecision(admitted, kind, defuse(line), record, reason)


def _scope_decision(repo: str | Path, tip: str, candidate_sha: str) -> LandingDecision | None:
    """The admitting decision of a landing that needs no suite run, or None when the suite is required."""
    kind, files = landing_scope(repo, tip, candidate_sha)
    if kind == NOT_REQUIRED:
        return _decision(True, NOT_REQUIRED, "repository has no suite gate")
    if kind == EXEMPT:
        return _decision(True, EXEMPT, exempt_files(files))
    return None


def not_hermetic_notice(record: object) -> str:
    """``NOT HERMETIC: <reason>`` for a record whose run could see the live repository, else empty.

    A record without the field predates the hermetic runner and says nothing. The default runner
    always records why a run was not hermetic; a stub runner that records no reason says nothing."""
    if not isinstance(record, dict) or record.get("hermetic") is not False or not record.get("hermetic_reason"):
        return ""
    return defuse(f"{NOT_HERMETIC}: {one_line(record['hermetic_reason'], 200)}")


def _record_decision(admitted: bool, reason: str, path: Path, record: object) -> LandingDecision:
    """The decision on a suite record; a record of a run that was not hermetic says so on the line."""
    decision = _decision(admitted, ADMITTED if admitted else REFUSED, reason, path)
    notice = not_hermetic_notice(record)
    return dataclasses.replace(decision, line=f"{decision.line} [{notice}]") if notice else decision


def landing_decision(repo: str | Path, candidate_sha: str, tip: str,
                     common_dir: str | Path | None = None,
                     record_file: str | Path | None = None) -> LandingDecision:
    """Read the edges (trees, diff, record) and decide; never runs the suite; any error refuses."""
    try:
        scoped = _scope_decision(repo, tip, candidate_sha)
        if scoped is not None:
            return scoped
        store = Path(common_dir) if common_dir else shared.git_common_dir(repo)
        path = Path(record_file) if record_file else shared.record_path(store, RECORD_DIR, candidate_sha)
        if not path.exists():
            return _decision(False, REFUSED, f"no suite record for {short(candidate_sha)}; run: {RUN_COMMAND}")
        record = shared.read_record(path)
    except GateError as exc:
        return _decision(False, REFUSED, f"cannot decide: {exc}")
    ok, reason = record_admits(record, candidate_sha, tip)
    return _record_decision(ok, reason, path, record)


def suite_status(repo: str | Path, candidate_sha: str, tip: str) -> str:
    """The decision line for a landing, from local state only."""
    return landing_decision(repo, candidate_sha, tip).line


# ── pre-push hook ─────────────────────────────────────────────────────────

class _SuiteWording:
    def refused(self, reason: str) -> list[str]:
        return [
            f"pre-push: refused: {one_line(reason, 600)}",
            f"pre-push: to land a change run: {RUN_COMMAND}",
        ]

    def decision(self, local_sha: str, decision: Decision) -> list[str]:
        if decision.kind == EXEMPT:
            return [f"pre-push: suite gate exempt (memory/docs-only): {decision.reason}"]
        if decision.kind == ADMITTED:
            lines = [admission_line(local_sha)]
            if decision.reason != PASS:
                lines.append(f"pre-push: waiver in effect ({decision.reason})")
            return lines
        return [f"pre-push: suite gate not required ({decision.reason})"]

    def no_remote(self, trunk: str) -> str:
        return f"{trunk} does not exist on the remote, so no suite record can be bound to a tip"

    def unknown_remote(self, trunk: str, remote_sha: str) -> str:
        return f"remote {trunk} tip {short(remote_sha)} is not known locally; fetch it, merge it and rerun the suite gate"


def prepush_decision(lines: Iterable[str], repo: str | Path, trunk: str = "main",
                     common_dir: str | Path | None = None) -> PrePushResult:
    """Decide a push from git's pre-push stdin lines; reads local state only."""
    def evaluate(local_sha: str, remote_sha: str) -> Decision:
        found = landing_decision(repo, local_sha, remote_sha, common_dir)
        return Decision(found.admitted, found.kind, found.reason)

    return shared.prepush_loop(lines, repo, trunk, evaluate=evaluate, wording=_SuiteWording())


# ── the process edge: sandbox build and pytest in their own process group ─

def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


def run_group(argv: Sequence[str], *, cwd: str | Path | None, env: dict[str, str],
              timeout_s: float, grace_s: float = KILL_GRACE_S,
              pass_fds: Sequence[int] = ()) -> tuple[int, str, bool]:
    """(exit code, merged output, timed out). On timeout the whole group gets SIGTERM, then SIGKILL.

    ``pass_fds`` stay open in the child, so locks held through them outlive this process.
    """
    try:
        proc = subprocess.Popen(
            list(argv), cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", start_new_session=True, pass_fds=tuple(pass_fds),
        )
    except OSError as exc:
        raise GateError(f"cannot run {Path(argv[0]).name}: {exc}") from exc
    previous = _exit_on_sigterm()
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return proc.returncode, out or "", False
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGTERM)
        try:
            out, _ = proc.communicate(timeout=grace_s)
        except subprocess.TimeoutExpired:
            _signal_group(proc, signal.SIGKILL)
            out, _ = proc.communicate()
        return proc.returncode, out or "", True
    except BaseException:
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(proc, signal.SIGKILL)
        proc.wait()
        raise
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _exit_on_sigterm():
    """Make SIGTERM raise ``SystemExit`` while a run waits on its group, so the group is not orphaned.

    Returns the handler to restore, or None where handlers cannot be set (not the main thread)."""
    if threading.current_thread() is not threading.main_thread():
        return None

    def handler(signum, _frame):
        raise SystemExit(128 + signum)
    return signal.signal(signal.SIGTERM, handler)


def sandbox_scrub_names(script: str | Path) -> list[str]:
    """The environment names instruction-sandbox.sh refuses to pass on (its ``scrub=(...)`` list)."""
    match = re.search(r"^scrub=\(([^)]*)\)", Path(script).read_text(encoding="utf-8"), re.MULTILINE)
    names = re.findall(r"[A-Z][A-Z0-9_]+", match.group(1)) if match else []
    if not names:
        raise GateError(f"{Path(script).name} has no scrub list to mirror")
    return names


def suite_env(root: Path, userbase: str, failures_file: Path, scrub: Sequence[str],
              base_env: dict[str, str] | None = None) -> dict[str, str]:
    """The environment of the sandboxed pytest: scrubbed, rooted in the sandbox, same user site."""
    env = dict(base_env if base_env is not None else shared.clean_env())
    result_store.stabilize_suite_inputs(env, sandbox=root)
    extra_path = env.get(EXTRA_PYTHONPATH_ENV, "")
    for name in list(env):
        if (name in scrub or name.startswith("AGENTCTL_")
                or name in ("PYTEST_ADDOPTS", "PYTHONPATH", flake_list.JOURNAL_ENV, EXTRA_PYTHONPATH_ENV,
                            result_store.STORE_ENV)):
            del env[name]
    home = root / "home"
    env.update(
        HOME=str(home),
        CLAUDE_AGENT_HOME=str(home / ".claude-agent"),
        CLAUDE_CONFIG_DIR=str(home / ".claude-agent"),
        CLAUDE_INSTRUCTIONS_REPO=str(root / "core"),
        PYTHONUSERBASE=userbase,
        TMPDIR=str(root / "tmp"),
        PYTHONPATH=os.pathsep.join(filter(None, (str(root / "plugin"), extra_path))),
        **{FAILURES_ENV: str(failures_file)},
        **GIT_IDENTITY,
    )
    return env


def configured_extra_tasks(config_path: str | Path | None = None) -> int:
    """cap-run.sh's per-run headroom: the ``fanout-cap-extra-tasks`` row, else the equal code constant."""
    try:
        from agentctl.config import parse_config_md

        value = int(parse_config_md(Path(config_path) if config_path else None).get(CAP_RUN_EXTRA_KEY, ""))
    except (ImportError, OSError, ValueError):
        return CAP_RUN_EXTRA_TASKS
    return value if value > 0 else CAP_RUN_EXTRA_TASKS


def slot_holder_extra_tasks(limits: test_slots.Limits, per_run_extra: int | None = None) -> int:
    """cap-run.sh headroom of a run that holds slots: room for every slot holder the limiter admits at once.

    cap-run.sh caps the user's machine-wide thread count at its count on entry plus the headroom,
    so every run started later spends from the headroom of the runs already going. Threads grow
    with workers, ``fanout-cap-extra-tasks`` covers one run of a full per-run share, and slot
    holders together never run more than ``total`` workers, so ``ceil(total / per_run)`` shares
    bound what all of them spend. Runs that hold no slot (serial runs) are not counted.
    """
    extra = configured_extra_tasks() if per_run_extra is None else per_run_extra
    return extra * max(1, -(-limits.total // limits.per_run))


def pytest_argv(root: Path, select: Sequence[str], timeout_s: int, extra_tasks: int | None = None,
                wrapper: Sequence[str] = (), extra_args: Sequence[str] = ()) -> list[str]:
    cap_run = Path(__file__).resolve().parents[1] / "cap-run.sh"
    # extra_tasks is the run's own headroom twice over: the count-based machine-wide cap
    # (--extra-tasks, the safety net for a bare cap-run) and the own-tree budget
    # (--own-tasks, which keeps other sessions' task growth from deciding this run).
    headroom = [] if extra_tasks is None else [
        "--extra-tasks", str(extra_tasks), "--own-tasks", str(extra_tasks)]
    return [
        str(cap_run), *headroom, "--timeout", str(timeout_s + KILL_GRACE_S + CAP_RUN_SLACK_S), "--",
        *wrapper, result_store.suite_python(), "-m", "pytest", *(select or ["scripts/tests"]),
        "-q", "--continue-on-collection-errors", "--rootdir", str((root / "core").resolve()),
        "-p", PLUGIN_MODULE, "-p", "no:cacheprovider", "--junitxml", str(root / JUNIT_NAME),
        *extra_args,
    ]


def iso_instant(epoch_s: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch_s)) + f".{int(epoch_s % 1 * 1000):03d}Z"


def _children_cpu_s() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def disk_mb(path: Path, *, timeout_s: float = DISK_BUDGET_S) -> int | None:
    """Return a complete single-filesystem measurement, or None on a failed or slow scan."""
    try:
        proc = subprocess.run(["du", "-sxm", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout_s)
        return int(proc.stdout.split()[0]) if proc.returncode == 0 else None
    except (IndexError, ValueError, OSError, subprocess.TimeoutExpired):
        return None


class DiskPeak:
    """The largest size of a directory, sampled at start, every ``interval_s`` and at stop."""

    def __init__(self, path: Path, interval_s: float = DISK_SAMPLE_S, measure=None):
        self._path, self._interval_s, self._measure = path, interval_s, measure
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._deadline = 0.0
        self._error: Exception | None = None
        self.peak_mb: int | None = None
        self.incomplete = False

    def _sample(self, budget: float) -> None:
        mb = self._measure(self._path) if self._measure else disk_mb(self._path, timeout_s=budget)
        if mb is None:
            self.incomplete = True
        elif self.peak_mb is None or mb > self.peak_mb:
            self.peak_mb = mb

    def _loop(self) -> None:
        try:
            while not self._stop.wait(self._interval_s):
                started = time.monotonic()
                self._sample(DISK_BUDGET_S)
                if time.monotonic() - started >= DISK_BUDGET_S:
                    self._stop.wait()  # avoid repeated scans on a stalled filesystem
                    break
            # One deadline covers both an in-flight scan and the final one.
            remaining = self._deadline - time.monotonic() - 0.05  # leave time to reap du
            if remaining > 0:
                self._sample(remaining)
            else:
                self.incomplete = True
        except Exception as exc:
            self._error = exc

    def __enter__(self) -> "DiskPeak":
        self._sample(DISK_BUDGET_S)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._deadline = time.monotonic() + DISK_BUDGET_S
        self._stop.set()
        self._thread.join(timeout=max(0.0, self._deadline - time.monotonic()))
        if self._thread.is_alive():
            self.incomplete = True
        elif self._error and not exc[0]:
            raise self._error


class _CheckoutChanged(Exception):
    """The intermediate revision became obsolete before pytest could start."""


def _hold_slots(xdist_ok: bool, select: Sequence[str], slots: int | None = None,
                still_current: Callable[[], bool] | None = None) -> tuple[test_slots.Holder | None, int | None]:
    """Worker slots for a full parallel run (waiting in the machine-wide queue) and its cap-run.sh headroom.

    A serial run takes no slots, and a run without slots of its own keeps cap-run.sh's default headroom.
    ``slots`` replaces the default of one per CPU; the limiter still caps a run at its per-run share.
    """
    if select or not xdist_ok:
        return None, None
    limits = test_slots.configured()
    want = slots or os.cpu_count() or 1

    def report(holders):
        # Check at the existing report cadence, never on every capacity poll.
        if still_current is not None and not still_current():
            raise _CheckoutChanged
        print(test_slots.describe_wait(want, limits, holders), file=sys.stderr, flush=True)

    holder = test_slots.acquire(want, limits=limits, adaptive=slots is None, on_wait=report)
    return holder, slot_holder_extra_tasks(limits) if holder.source == test_slots.ACQUIRED else None


def read_failures(path: Path) -> tuple[str, ...]:
    try:
        return tuple(sorted({line for line in path.read_text(encoding="utf-8").splitlines() if line}))
    except OSError:
        return ()


@functools.cache
def hermetic_unavailable() -> str:
    """Empty string when the hermetic runner can enter its namespaces here, else why not."""
    proc = subprocess.run([sys.executable, str(HERMETIC_SCRIPT), "--check"], capture_output=True, text=True)
    if proc.returncode == 0:
        return ""
    return one_line(proc.stderr.strip() or f"hermetic_run.py --check exited {proc.returncode}", 160)


def _store_is_private(repo: Path) -> bool:
    """``CORE_RESULT_STORE`` is set and names a database other than the live store under the git common dir."""
    if not os.environ.get(result_store.STORE_ENV):
        return False
    live = result_store.results_dir(Path(_common_dir(repo))) / result_store.STORE_ENTRY / result_store.DB_NAME
    return result_store.store_path(Path(_common_dir(repo))).resolve() != live.resolve()


def _common_dir(repo: Path) -> str:
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                          capture_output=True, text=True, env=shared.clean_env())
    common = proc.stdout.strip() if proc.returncode == 0 else ""
    if not common:
        raise GateError(f"cannot find the git directory of {repo}")
    return common


def hidden_paths(repo: Path) -> list[str]:
    """What a test must not read: the source work tree, its git directory and checkout, the agent homes.

    The literal ``~/.claude`` and ``~/.claude-agent`` are listed beside the configured root: under the
    agent launcher the configured root is ``~/.claude-agent`` alone. The rest of the home stays visible."""
    common = _common_dir(repo)
    home = os.path.expanduser("~")
    paths = [os.path.realpath(repo), common]
    if os.path.basename(common) == ".git":
        paths.append(os.path.dirname(common))
    paths += [os.environ[name] for name in ("CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR") if os.environ.get(name)]
    paths += [os.path.join(home, ".claude-agent"), os.path.join(home, ".claude"), str(config_root.harness_config_root())]
    return list(dict.fromkeys(paths))


def point_alternates(root: Path, objects_dir: Path) -> None:
    """The sandbox clone reads the source's objects through ``objects_dir`` (a --shared clone's alternates)."""
    if (root / ALTERNATES).is_file():
        (root / ALTERNATES).write_text(f"{objects_dir}\n", encoding="utf-8")


def hermetic_wrapper(repo: Path, root: Path) -> list[str]:
    """The argv prefix that runs a command with the live repository and agent homes hidden, network cut.

    The clone keeps reading the source's objects: only that directory is bound into the sandbox
    (read-only), where the clone's alternates point; the source's refs and work tree stay hidden."""
    objects = Path(_common_dir(repo)) / "objects"
    mount = root / SOURCE_OBJECTS_DIR
    mount.mkdir(exist_ok=True)
    point_alternates(root, mount)
    wrapper = [sys.executable, str(HERMETIC_SCRIPT), "--objects", f"{objects}:{mount}"]
    for path in hidden_paths(repo):
        wrapper += ["--hide", path]
    return [*wrapper, "--"]


def build_sandbox(repo: Path, sha: str, root: Path) -> SuiteRun | None:
    """Build the sandbox of ``sha`` under ``root`` once; the failed run, or None when it is there."""
    if (root / "sandbox.env").exists():
        return None
    scripts = Path(__file__).resolve().parents[1]
    started = time.monotonic()
    code, out, timed_out = run_group(
        [str(scripts / SANDBOX_SCRIPT), "--source", str(repo), "--core-ref", sha, "--root", str(root)],
        cwd=None, env=shared.clean_env(), timeout_s=BUILD_TIMEOUT_S,
    )
    if code == 0 and not timed_out:
        return None
    return SuiteRun(None, build_ok=False, xdist_ok=importlib.util.find_spec("xdist") is not None,
                    build_s=time.monotonic() - started,
                    detail="timed out" if timed_out else f"exit {code}: {one_line(out[-400:], 240)}")


@dataclass(frozen=True)
class ReusePlan:
    """What a full run decided before it starts: the stored passes that still hold, and where its traces go."""
    store: Path
    environment: result_store.Environment
    tracer_dir: Path
    out_prefix: Path
    hits: Mapping[str, result_store.Hit]
    registry: catalogue_key.Registry = catalogue_key.Registry()
    core: Path = Path()
    digests: Mapping[tuple[str, str], str] = dataclasses.field(default_factory=dict)  # (kind, path) -> digest at the lookup
    selected: bool = False
    candidates: frozenset[str] = frozenset()


def plan_reuse(repo: Path, root: Path, env: dict[str, str], scripts: Path, *,
               check_files: Sequence[str] = ()) -> tuple[ReusePlan | None, str]:
    """Switch the tracer on for a full run and look up its stored passes in the candidate's sandbox.

    (plan, note). A store that cannot be read costs the reuse, never the verdict: the run then runs every
    test, untraced, and the note says why."""
    tracer_dir = root / TRACER_DIR_NAME
    out_prefix = root / REUSE_OUT_NAME
    try:
        common = Path(_common_dir(repo))
        path = result_store.check_store_path(common) if check_files else result_store.store_path(common)
        if not check_files and os.environ.get(EXTRA_PYTHONPATH_ENV):
            # Extra modules can change behaviour without changing distribution
            # versions. Keep distribution experiments in their own private DB.
            if (not os.environ.get(result_store.STORE_ENV)
                    or path.resolve().is_relative_to(result_store.results_dir(common).resolve())
                    or (path.exists() and path.stat().st_nlink != 1)):
                return None, f"{EXTRA_PYTHONPATH_ENV} requires a private result store, every test runs"
        environment = result_store.current_environment(env=env)
        if check_files:
            # A selected run has a smaller, deterministic environment, no narrowed
            # catalogue keys and its own schema tag. Never mix with full-suite rows.
            scope = {k: v.replace(str(root), "<sandbox>") for k, v in env.items()}
            scope["python"] = result_store.suite_python()
            stamp = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
            environment = dataclasses.replace(
                environment, distributions=(*environment.distributions, ("selected-pytest-v1", stamp)))
        registry = catalogue_key.Registry() if check_files else catalogue_key.load(root / "core")
        resolver = result_store.tree_resolver(root / "core")
        digests: dict[tuple[str, str], str] = {}

        def recording(kind: str, file: str) -> str:
            if (kind, file) not in digests:
                digests[(kind, file)] = resolver(kind, file)
            return digests[(kind, file)]

        for subject in registry.subjects:
            catalogue_key.narrow(subject, recording)
        with result_store.ResultStore(path) as store:
            ids = store.in_files(check_files) if check_files else store.test_ids(environment)
            hits = store.lookup(ids, environment, recording, registry, catalogue_key.max_age_s())
    except Exception as exc:  # a corrupt or dangling row (zlib.error, KeyError) must cost the reuse, never the verdict
        return None, f"result store unavailable, every test runs: {one_line(f'{type(exc).__name__}: {exc}', 200)}"
    shutil.copyfile(scripts / "tests" / f"{REUSE_PLUGIN_MODULE}.py", root / "plugin" / f"{REUSE_PLUGIN_MODULE}.py")
    for stale in out_prefix.parent.glob(f"{REUSE_OUT_NAME}.*"):
        stale.unlink(missing_ok=True)
    (root / REUSE_IDS_NAME).write_text("".join(f"{i}\n" for i in sorted(hits)), encoding="utf-8")
    env.update({TRACER_ENV: "1", TRACER_DIR_ENV: str(tracer_dir),
                "CORE_RESULT_REUSE_IDS": str(root / REUSE_IDS_NAME), "CORE_RESULT_REUSE_OUT": str(out_prefix)})
    if check_files:
        env["CORE_RESULT_REUSE_SELECTED"] = "1"
    return ReusePlan(path, environment, tracer_dir, out_prefix, hits, registry, root / "core", digests,
                     bool(check_files), frozenset(ids)), ""


TREE_TAG_SUFFIX = ".tree"
ALWAYS_RERUN_HISTORY_META = "always_rerun_history"  # always-rerun counts of the last five settled runs


def core_tree(core: Path) -> str:
    """HEAD^{tree} of the checkout at ``core``; empty when it cannot be read (the meta is then left untagged)."""
    proc = subprocess.run(["git", "-C", str(core), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def set_tagged_meta(store: result_store.ResultStore, name: str, value: str, tree: str) -> None:
    """Store a meta value with the git tree it was computed on; an empty ``tree`` reads as stale."""
    store.set_meta(name, value)
    store.set_meta(name + TREE_TAG_SUFFIX, tree)


def get_tagged_meta(store: result_store.ResultStore, name: str, tree: str) -> str | None:
    """The value only when it was stored for ``tree``; one of another tree, or without a tag, is stale (None)."""
    if tree and store.get_meta(name + TREE_TAG_SUFFIX) == tree:
        return store.get_meta(name)
    return None


def reuse_share_warning(always_rerun: int, collected: int, history: list[int]) -> str:
    """A warning when a run's always-rerun count is more than twice the lowest of the last five settled runs
    and above a quarter of the collected tests; empty otherwise. A signal only, never a verdict change."""
    recent = history[-5:]
    if not recent or collected <= 0:
        return ""
    if always_rerun > 2 * min(recent) and always_rerun * 4 > collected:
        return (f"warning: {always_rerun} of {collected} collected tests are always-rerun "
                f"(lowest of the last {len(recent)} settled runs: {min(recent)}); result reuse is probably defeated")
    return ""


def settle_reuse(plan: ReusePlan, sha: str, run: SuiteRun) -> SuiteRun:
    """After a full run: name the tests that were left out, and store the passes that were traced completely.

    Only a hermetic run that finished (pytest exit 0 or 1) in the sandbox of ``sha`` stores anything (a
    run that could see the live repository, home or network may pass for reasons a hermetic one lacks), and only
    tests its report shows passing that the tracer recorded with no always-rerun reason. A registered catalogue
    test is the exception: it is keyed on its declared set, not on its trace, so its always-rerun reasons
    (subprocesses, environment reads) do not keep it from being stored."""
    left_out = {i for part in plan.out_prefix.parent.glob(f"{plan.out_prefix.name}.*")
                for i in part.read_text(encoding="utf-8").splitlines() if i}
    reused = {i: plan.hits[i].candidate_sha for i in sorted(left_out) if i in plan.hits}
    stored, always, note, warning, reasons = 0, 0, "", "", collections.Counter()
    always_ids: set[str] = set()
    if run.hermetic and not run.timed_out and run.pytest_exit in (0, 1) and run.sandbox_core_sha == sha and run.report_path:
        try:
            lines = _test_report().read_lines(run.report_path)
            outcome = _test_report().outcomes(lines)
            collected = _test_report().collected_ids(lines)
            after = result_store.tree_resolver(plan.core)
            unchanged: dict[str, bool] = {}

            def subject_held(test_id: str) -> bool:
                subject = plan.registry.find(test_id)
                if subject is None:
                    return True
                if subject.name not in unchanged:
                    unchanged[subject.name] = all(plan.digests.get((kind, path)) == value
                                                  for kind, path, value in catalogue_key.narrow(subject, after))
                return unchanged[subject.name]

            # A full suite can produce several GiB of repeated probes. Stream it
            # before opening the store. As in load_records, the final trace of an
            # id supersedes earlier ones, including any previously eligible pass.
            ran: set[str] = set()
            declined: set[str] = set()
            blocked: dict[str, list[str]] = {}
            with result_store.staged_passes(plan.tracer_dir.parent) as passing:
                for i, record in result_store._tracer().iter_records(plan.tracer_dir, want=collected):
                    ran.add(i)
                    passing.discard(i)
                    declined.discard(i)
                    blocked.pop(i, None)
                    subject = plan.registry.find(i)
                    if subject is not None and not subject.permits_trace(record):
                        declined.add(i)
                    if i in declined or (subject is None and record["always_rerun"]):
                        blocked[i] = record["always_rerun"]
                    elif outcome.get(i) == "passed" and i not in run.failures and subject_held(i):
                        # put() computes the narrowed catalogue key from the clean tree.
                        passing.add(i, () if subject is not None else result_store.deps_of(record))
                always_ids = set(blocked)
                always = len(always_ids)
                for why in blocked.values():
                    reasons.update(why)
                with result_store.ResultStore(plan.store) as store:
                    if plan.selected:
                        store.forget(set(collected) - set(passing))
                    elif declined:
                        store.forget(declined)
                    stored = store.put(sha, plan.environment, passing, registry=plan.registry,
                                       durations=junit_durations(run.junit_path, passing),
                                       clean_tree=lambda kind, file: plan.digests[(kind, file)])
                    history = json.loads(store.get_meta(ALWAYS_RERUN_HISTORY_META) or "[]")
                    warning = reuse_share_warning(always, len(ran) + len(reused), history)
                    store.set_meta(ALWAYS_RERUN_HISTORY_META, json.dumps((history + [always])[-5:]))
                    tree = core_tree(plan.core)
                    set_tagged_meta(store, result_store.ALWAYS_RERUN_META, json.dumps(sorted(always_ids)), tree)
                    set_tagged_meta(store, result_store.FAILED_META, json.dumps(
                        sorted(i for i in ran if outcome.get(i) != "passed" or i in run.failures)), tree)
                    store.trim()
        except Exception as exc:
            note = f"results of the run were not stored: {one_line(f'{type(exc).__name__}: {exc}', 200)}"
    elif not run.hermetic and not run.timed_out:
        note = "results of the run were not stored: the run was not hermetic"
    if run.report_path:
        try:
            lines = _test_report().read_lines(run.report_path)
            outcome = _test_report().outcomes(lines)
            # Only a catalogue that failed contradicts its stored pass; one a timed-out run never finished
            # keeps it, or every timeout would force full catalogue reruns at the next landings.
            failed_catalogues = [i for i in _test_report().collected_ids(lines) if plan.registry.find(i) is not None
                                 and i not in left_out and (outcome.get(i) == "failed" or i in run.failures)]
            if failed_catalogues:
                with result_store.ResultStore(plan.store) as store:
                    store.forget(failed_catalogues)
        except Exception as exc:  # deleting is only a safety net; the verdict does not depend on it
            note = note or f"failed catalogue passes were not deleted: {one_line(f'{type(exc).__name__}: {exc}', 200)}"
    ran_tests = ran_ids(run)
    exit_code = run.pytest_exit
    if exit_code == NO_TESTS_COLLECTED_EXIT and reused and not ran_tests and not run.timed_out:
        exit_code = 0  # every collected test was left out as reused, which pytest reports as "no tests"
    group = ""
    misses: collections.Counter[str] = collections.Counter()
    if (run.hermetic and not run.timed_out and run.sandbox_core_sha == sha
            and exit_code in (0, 1) and (ran_tests or reused)):
        # A cold and a warm run must name the same group regardless of xdist order.
        identity = (sha, plan.environment.digest, plan.selected, sorted(set(ran_tests).union(reused)))
        group = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:24]
        for test_id in ran_tests:
            if test_id in always_ids:
                misses["mandatory"] += 1
            elif test_id in plan.hits:
                misses["executed_hit"] += 1
            elif test_id in plan.candidates:
                misses["unmatched_key"] += 1
            else:
                misses["no_candidate"] += 1
    return dataclasses.replace(run, pytest_exit=exit_code, reuse_active=True, reused=reused,
                               reuse_group=group, reuse_misses=dict(misses),
                               stored_results=stored, always_rerun_tests=always,
                               always_rerun_reasons=dict(reasons), ran_tests=ran_tests, store_note=note,
                               reuse_warning=warning,
                               reused_test_s=round(sum(plan.hits[i].duration_s for i in reused), 3),
                               catalogue_reused_s={i: plan.hits[i].duration_s for i in reused
                                                   if plan.registry.find(i) is not None},
                               catalogue_ran=tuple(i for i in ran_tests if plan.registry.find(i) is not None))


def junit_durations(junit_path: str, ids: Iterable[str]) -> dict[str, float]:
    """Seconds each of ``ids`` took, from the run's junit XML (classname is the dotted file and classes, name the last id part)."""
    if not junit_path:
        return {}
    try:
        cases = ET.parse(junit_path).getroot().iter("testcase")
        spent = collections.Counter()
        for case in cases:
            spent[(case.get("classname", ""), case.get("name", ""))] += float(case.get("time") or 0)
    except (OSError, ET.ParseError, ValueError):
        return {}
    found = {}
    for test_id in ids:
        path, *rest = test_id.split("::")
        if rest:
            classname = ".".join([path.removesuffix(".py").replace("/", "."), *rest[:-1]])
            if (classname, rest[-1]) in spent:
                found[test_id] = spent[(classname, rest[-1])]
    return found


def ran_ids(run: SuiteRun) -> tuple[str, ...]:
    """The ids the run's pytest collected (those it left out as reused are not among them)."""
    if not run.report_path:
        return ()
    try:
        return tuple(_test_report().collected_ids(_test_report().read_lines(run.report_path)))
    except OSError:
        return ()


def reuse_fields(run: SuiteRun) -> dict:
    """The record's account of reuse: counts, and for every collected id its source, ran or reused."""
    ran = run.ran_tests
    return {
        "results": {"reuse": run.reuse_active, "ran": len(ran), "reused": len(run.reused),
                    "reused_test_s": run.reused_test_s, "stored": run.stored_results, "always_rerun": run.always_rerun_tests,
                    "always_rerun_reasons": dict(run.always_rerun_reasons), "note": run.store_note,
                    "warning": run.reuse_warning,
                    "catalogue_reused_s": dict(run.catalogue_reused_s), "catalogue_ran": list(run.catalogue_ran)},
        "test_sources": {**{i: "ran" for i in ran}, **{i: "reused" for i in run.reused}},
        "reused_from": dict(run.reused),
    }


def default_runner(repo: Path, sha: str, root: Path, *, select: Sequence[str], timeout_s: int,
                   hide: bool = True, extra_pytest_args: Sequence[str] = (),
                   slots: int | None = None, reuse_results: bool = True,
                   check_files: Sequence[str] = (),
                   still_current: Callable[[], bool] | None = None, purpose: str = "external") -> SuiteRun:
    """Build the sandbox of ``sha`` under ``root`` (once), then run pytest in it.

    ``extra_pytest_args`` end pytest's argv (the gate passes none); ``slots`` is the worker slots a
    full run asks for (default one per CPU, capped by the limiter).

    ``reuse_results`` (a full run only): trace what each test reads, leave out the tests whose stored
    pass still holds (``result_store``) and store this run's passes; off, the run is as it was before
    the store existed. A check of a moving worktree can supply ``still_current``
    to discard an obsolete request during and after the slot wait. Pinned gate runs omit it.

    ``hide`` runs pytest with the live repository and agent homes hidden and no network; where the
    namespaces are unavailable (or ``hide`` is off) it runs without, and the run says so."""
    scripts = Path(__file__).resolve().parents[1]
    userbase = site.getuserbase()
    xdist_ok = importlib.util.find_spec("xdist") is not None
    started = time.monotonic()
    failed_build = build_sandbox(repo, sha, root)
    if failed_build is not None:
        return failed_build
    build_s = time.monotonic() - started
    hermetic_reason = "" if hide else "hiding was switched off"
    if hide:
        hermetic_reason = hermetic_unavailable()
    if check_files and (not select or hermetic_reason):
        return SuiteRun(None, (), sha, build_ok=False, detail="selected reuse requires isolation and file selectors")
    proc = subprocess.run(
        ["git", "-C", str(root / "core"), "rev-parse", "HEAD"], capture_output=True, text=True,
        env=shared.clean_env(),
    )
    core_sha = proc.stdout.strip() if proc.returncode == 0 else ""
    wrapper: list[str] = []
    if hermetic_reason:
        print(f"{NOT_HERMETIC}: {hermetic_reason}", file=sys.stderr, flush=True)
        if (root / ALTERNATES).is_file():
            point_alternates(root, Path(_common_dir(repo)) / "objects")
    else:
        wrapper = hermetic_wrapper(repo, root)
    (root / "plugin").mkdir(exist_ok=True)
    (root / "plugin" / f"{PLUGIN_MODULE}.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    (root / "tmp").mkdir(exist_ok=True)
    failures_file = root / "failures.txt"
    junit, report = root / JUNIT_NAME, root / REPORT_NAME
    for stale in (failures_file, junit, report):
        stale.unlink(missing_ok=True)
    # A test reading an arbitrary session variable cannot share a pass across
    # sessions. Use the same small, fingerprinted input set on candidate, base,
    # reruns and explicit verification. Keep the opt-in distribution probe.
    base = result_store.process_inputs(os.environ) if not hermetic_reason else None
    if base is not None and not check_files and os.environ.get(EXTRA_PYTHONPATH_ENV):
        base[EXTRA_PYTHONPATH_ENV] = os.environ[EXTRA_PYTHONPATH_ENV]
    env = suite_env(root, userbase, failures_file, sandbox_scrub_names(scripts / SANDBOX_SCRIPT), base)
    env.pop(test_slots.WAIT_PROBE_ENV, None)
    if check_files:
        env["AGENTCTL_SLOW_TESTS"] = "all"
    env[REPORT_ENV] = str(report)
    plan, store_note = None, ""
    queued = time.monotonic()
    try:
        holder, extra_tasks = _hold_slots(xdist_ok, select, slots, still_current)
    except _CheckoutChanged:
        return SuiteRun(None, (), core_sha, build_ok=False, detail="checkout changed in the slot queue",
                        build_s=build_s, slot_wait_s=time.monotonic() - queued)
    except test_slots.SlotWaitExpired as exc:
        return SuiteRun(None, (), core_sha, build_s=build_s, xdist_ok=xdist_ok, slots_unavailable=str(exc),
                        slot_wait_s=exc.waited_s)
    try:
        if still_current is not None and not still_current():
            return SuiteRun(None, (), core_sha, build_ok=False, detail="checkout changed in the slot queue",
                            build_s=build_s, slot_wait_s=holder.wait_s if holder else 0.0)
        # Resolve against the latest committed store after the slot queue, so
        # waiters see the preceding run's passes and expiry is checked at start.
        if reuse_results and not hermetic_reason and (not select or check_files):
            plan, store_note = plan_reuse(repo, root, env, scripts, check_files=check_files)
            if plan is not None:
                extra_pytest_args = (*extra_pytest_args, "-p", REUSE_PLUGIN_MODULE)
        argv = pytest_argv(root, select, timeout_s, extra_tasks, wrapper, extra_pytest_args)
        slots_held = holder.count if holder else 0
        if holder is not None:
            env[XDIST_WORKERS_ENV] = env[test_slots.HELD_ENV] = str(slots_held)
        cpu_before = _children_cpu_s()
        timeout_started = time.time()
        ran = time.monotonic()
        with DiskPeak(root) as disk:
            try:
                code, out, timed_out = run_group(argv, cwd=root / "core", env=env, timeout_s=timeout_s,
                                                 pass_fds=holder.fds if holder else ())
            finally:
                # The final disk scan has a separate time budget.
                # Return the workers before joining the sampler and storing traces.
                if holder is not None:
                    holder.release_spares()
        duration_s = time.monotonic() - ran
        cpu_s = _children_cpu_s() - cpu_before
        finished = SuiteRun(
            None if timed_out else code, read_failures(failures_file), core_sha, timed_out, True, xdist_ok,
            log_tail="\n".join(out.splitlines()[-LOG_TAIL_LINES:]), build_s=build_s,
            duration_s=duration_s, cpu_s=cpu_s, peak_disk_mb=disk.peak_mb,
            disk_sample_incomplete=disk.incomplete,
            slot_wait_s=holder.wait_s if holder else 0.0,
            slots_held=slots_held,
            slots_source=holder.source if holder else "",
            queued_at=iso_instant(holder.queued_at) if holder else "",
            slots_acquired_at=iso_instant(holder.acquired_at) if holder else "",
            timeout_started_at=iso_instant(timeout_started),
            pytest_argv=tuple(argv),
            hermetic=not hermetic_reason,
            hermetic_reason=hermetic_reason,
            junit_path=str(junit) if junit.is_file() else "",
            report_path=str(report) if report.is_file() else "",
            store_note=store_note,
        )
        settled = settle_reuse(plan, sha, finished) if plan is not None else finished
        from lib.telemetry.meter import activity
        activity.suite(settled, purpose=purpose, reuse_requested=reuse_results)
        return settled
    finally:
        if holder is not None:
            holder.release()


def run_tree(repo: Path, sha: str, extra_pytest_args: Sequence[str], junit_path: Path, slots: int | None = None,
             *, timeout_s: int = DEFAULT_TIMEOUT_S, sandbox_parent: str | Path = SANDBOX_PARENT) -> SuiteRun:
    """One whole-suite run of ``sha`` in its own sandbox, hermetic and under the limiter, outside the gate's record.

    The isolation check runs the same tree several times and compares outcomes; this is the way it
    asks for a run: ``default_runner`` (hide set, objects rebinding, namespaces, slot queue) with
    ``extra_pytest_args`` on pytest's argv and at most ``slots`` worker slots, and the run's JUnit XML
    and per-test report copied beside ``junit_path`` (the report keyed by node id, ``<stem>.tests.jsonl``).
    The sandbox is removed after; the returned run names the copies.
    """
    gate_retention.sweep_dead_sandboxes(sandbox_parent, SANDBOX_PREFIX)
    with gate_retention.sandbox(sandbox_parent, SANDBOX_PREFIX) as root:
        run = default_runner(repo, sha, root, select=(), timeout_s=timeout_s,
                             extra_pytest_args=extra_pytest_args, slots=slots, reuse_results=False, purpose="control")
        junit_path.parent.mkdir(parents=True, exist_ok=True)
        report_copy = junit_path.with_name(junit_path.stem + ".tests.jsonl")
        kept = {}
        for field, src, dst in (("junit_path", run.junit_path, junit_path),
                                ("report_path", run.report_path, report_copy)):
            if src:
                shutil.copyfile(src, dst)
                kept[field] = str(dst)
        return dataclasses.replace(run, **kept)


# ── run: candidate, baseline, rerun, record ───────────────────────────────

@contextlib.contextmanager
def _exclusive(path: Path):
    """An exclusive lock on ``path``: take it without waiting if free, else wait for it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def candidate_lock(common_dir: Path, sha: str):
    """Serialize full verification and landing runs before either requests CPU slots."""
    return _exclusive(shared.record_path(common_dir, RECORD_DIR, sha).with_suffix(".lock"))


def remove_sandbox(root: Path, parent: str | Path) -> None:
    """Remove a sandbox root, but only a directory of the expected name directly under ``parent``."""
    if root.name.startswith(SANDBOX_PREFIX) and root.parent == Path(parent) and root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


@dataclass
class SuiteOutcome:
    record: dict
    record_path: Path
    decision: LandingDecision


def _baseline(repo: Path, tip: str, common_dir: Path, runner: Runner, timeout_s: int,
              clock: Callable[[], str], sandbox_parent: str | Path) -> tuple[dict, str]:
    """(baseline record, cache state: hit | built). Built only from the tip's own tree."""
    with _exclusive(shared.record_path(common_dir, BASELINE_DIR, tip).with_suffix(".lock")):
        cached = baseline_record(common_dir, tip)
        if usable_baseline(cached, tip):
            gate_retention.touch(shared.record_path(common_dir, BASELINE_DIR, tip))
            return cached, "hit"
        with gate_retention.sandbox(sandbox_parent, SANDBOX_PREFIX) as root:
            run = runner(repo, tip, root, select=(), timeout_s=timeout_s)
            ids, reason = classify(run, tip)
            kept = keep_run_files(run, common_dir, BASELINE_DIR, tip)
            record = {
                "schema": BASELINE_SCHEMA,
                "tip_sha": tip,
                "sandbox_core_sha": run.sandbox_core_sha,
                "sandbox_root": str(root),
                "ran_at": clock(),
                "build_s": round(run.build_s, 1),
                "duration_s": round(run.duration_s, 1),
                "pytest_exit": run.pytest_exit,
                "status": COMPLETE if not reason else UNAVAILABLE,
                "failures": list(ids),
                "unavailable_reason": reason,
                "log": _write_log(common_dir, BASELINE_DIR, tip, run.log_tail),
                **cost_fields(run),
                "results": reuse_fields(run)["results"],
                **kept,
            }
            shared.write_record(common_dir, BASELINE_DIR, tip, record)
            return record, "built"


@dataclass(frozen=True)
class Reruns:
    """Serial reruns of the new ids: the ids each finished round saw fail or not finish, and, when a round
    proved nothing, why (``reason``) and the ids that round still reported failed (``cut_failed``).

    A failure a rerun reported stays a failure whatever happened to a later round, so ``known_failed``
    is what the verdict confirms even when ``reason`` is set."""
    failed_rounds: tuple[frozenset[str], ...] = ()
    reason: str = ""
    cut_failed: frozenset[str] = frozenset()

    @property
    def known_failed(self) -> frozenset[str]:
        return frozenset().union(self.cut_failed, *self.failed_rounds)


def _rerun(repo: Path, candidate: str, root: Path, new: Sequence[str], runner: Runner,
           timeout_s: int) -> Reruns:
    """Each round is one fresh serial pytest process holding every new id, in the candidate's sandbox.

    An id counts as passed only when the round's report shows it passing; an id the round never reported
    (deselected, not collected, no report) proves nothing, so the round makes the reruns unavailable."""
    selected = frozenset(new)
    rounds: list[frozenset[str]] = []
    for number in range(1, RERUN_ROUNDS + 1):
        run = runner(repo, candidate, root, select=tuple(new), timeout_s=timeout_s)
        seen = observe(run, candidate)
        if seen.reason:
            return Reruns(tuple(rounds), f"rerun of {len(new)} new failure(s) unavailable: {seen.reason}",
                          reported_failures(run) & selected)
        rounds.append((frozenset(seen.failed) | frozenset(seen.unfinished)) & selected)
        unreported = selected - seen.passed - rounds[-1]
        if unreported:
            return Reruns(tuple(rounds), f"rerun round {number} did not report {len(unreported)} of the "
                          f"{len(new)} selected test(s), e.g. {one_line(sorted(unreported)[0], 120)}")
    return Reruns(tuple(rounds))


def passing_every_rerun(new: Iterable[str], failed_rounds: Sequence[frozenset[str]]) -> frozenset[str]:
    """The new ids that failed in no rerun round; the rest are confirmed."""
    return frozenset(new) - frozenset().union(*failed_rounds)


@dataclass(frozen=True)
class Execution:
    """What the sandboxed runs observed; ``_judge`` turns it into a verdict."""
    root: Path
    candidate_run: SuiteRun
    candidate_ids: tuple[str, ...]
    unfinished: tuple[str, ...]
    reason: str
    baseline: dict | None
    baseline_cache: str
    first: PartialSet | None
    new: tuple[str, ...]
    reruns: Reruns | None
    rerun_tip: str
    kept: dict[str, str]


@dataclass(frozen=True)
class Verdict:
    reason: str
    new_failures: tuple[str, ...]
    unconfirmed: tuple[str, ...]
    baseline_failures: tuple[str, ...]
    baseline_cache: str


def _execute(repo: Path, candidate_sha: str, tip: str, common_dir: Path, run: Runner, limit: int,
             now: Callable[[], str], sandbox_parent: str | Path,
             tip_reader: Callable[[], str] | None = None) -> Execution:
    """Run the candidate, then the tip's baseline and the reruns of its new failures when they are needed."""
    gate_retention.sweep_dead_sandboxes(sandbox_parent, SANDBOX_PREFIX)
    with gate_retention.sandbox(sandbox_parent, SANDBOX_PREFIX) as root:
        candidate_run = run(repo, candidate_sha, root, select=(), timeout_s=limit)
        seen = observe(candidate_run, candidate_sha)
        reason = seen.reason
        kept = keep_run_files(candidate_run, common_dir, RECORD_DIR, candidate_sha)
        unsettled = sorted({*seen.failed, *seen.unfinished})
        if not reason and len(seen.unfinished) > MAX_UNFINISHED_RERUN:
            reason = (f"{len(seen.unfinished)} tests did not finish, more than the {MAX_UNFINISHED_RERUN} "
                      "the reruns take")
        baseline, baseline_cache = None, "none"
        first, new, reruns, rerun_tip = None, [], None, tip
        if not reason and unsettled:
            baseline, baseline_cache = _baseline(repo, tip, common_dir, run, limit, now, sandbox_parent)
            if baseline.get("status") == COMPLETE:
                new = subtract(unsettled, baseline["failures"])
                covered = seen.passed | frozenset(unsettled) | frozenset(candidate_run.reused)
                first = PartialSet(candidate_sha, tip, covered, covered - frozenset(new))
                if new:
                    reruns = _rerun(repo, candidate_sha, root, new, run, limit)
                    if tip_reader is not None and not reruns.reason:
                        try:
                            rerun_tip = tip_reader()
                        except GateError as exc:
                            reruns = dataclasses.replace(
                                reruns, reason=f"cannot re-read the remote tip after the reruns: {exc}")
        execution = Execution(root, candidate_run, seen.failed, seen.unfinished, reason, baseline,
                              baseline_cache, first, tuple(new), reruns, rerun_tip, kept)
        _keep_failure_evidence(common_dir, candidate_sha, execution)
        return execution


def _keep_failure_evidence(common_dir: Path, candidate_sha: str, execution: Execution) -> None:
    """A run that will not pass keeps its evidence before its sandbox goes."""
    verdict = _judge(execution)
    if not verdict.reason and not verdict.new_failures:
        return
    run = execution.candidate_run
    gate_retention.keep_failure_evidence(
        common_dir, candidate_sha, log_tail=run.log_tail, junit_path=run.junit_path,
        failures=(*execution.candidate_ids, *execution.unfinished), core_tree=execution.root / "core")


def _judge(execution: Execution) -> Verdict:
    """Pure: the failures that count and the reason a run is unavailable, from what the runs observed.

    The full run's passing ids and the reruns' are joined by ``join_partial_sets``; what the join leaves
    non-passing is confirmed, and every other new id is unconfirmed and no longer holds the landing.
    """
    reason = execution.reason
    baseline = execution.baseline
    confirmed: list[str] = []
    unconfirmed: list[str] = []
    baseline_failures: list[str] = []
    if baseline is not None:
        if baseline.get("status") != COMPLETE:
            reason = f"the tip's baseline is unavailable: {one_line(baseline.get('unavailable_reason'), 240)}"
        else:
            baseline_failures = list(baseline["failures"])
            reruns = execution.reruns
            if reruns is not None and reruns.reason:
                reason = reruns.reason
                confirmed = sorted(reruns.known_failed & set(execution.new))
            elif reruns is not None:
                second = PartialSet(execution.first.candidate_sha, execution.rerun_tip, frozenset(execution.new),
                                    passing_every_rerun(execution.new, reruns.failed_rounds))
                try:
                    joined = join_partial_sets(execution.first, second)
                except JoinRefused as exc:
                    reason = f"the reruns cannot be joined to the full run: {exc}"
                    confirmed = sorted(reruns.known_failed & set(execution.new))
                else:
                    confirmed = sorted(joined.covered - joined.passing)
                    unconfirmed = sorted(set(execution.new) - set(confirmed))
    return Verdict(reason, tuple(confirmed), tuple(unconfirmed), tuple(baseline_failures),
                   execution.baseline_cache)


def _rerun_detail(execution: Execution, verdict: Verdict) -> dict[str, dict]:
    """Per new id: how the full run left it, which rerun rounds it failed, and the result."""
    reruns = execution.reruns
    if reruns is None or reruns.reason or verdict.reason:
        return {}
    return {
        i: {"first_run": "unfinished" if i in execution.unfinished else "failed",
            "failed_rounds": [n for n, failed in enumerate(reruns.failed_rounds, 1) if i in failed],
            "result": "confirmed" if i in verdict.new_failures else "unconfirmed"}
        for i in execution.new
    }


def _build_record(execution: Execution, verdict: Verdict, candidate_sha: str, tip: str,
                  now: Callable[[], str], log: str) -> dict:
    run = execution.candidate_run
    return {
        "schema": SCHEMA,
        "candidate_sha": candidate_sha,
        "base_sha": tip,
        "sandbox_core_sha": run.sandbox_core_sha,
        "sandbox_root": str(execution.root),
        "ran_at": now(),
        "build_s": round(run.build_s, 1),
        "duration_s": round(run.duration_s, 1),
        "pytest_exit": run.pytest_exit,
        "status": derive_status(verdict.new_failures, verdict.reason),
        "candidate_failures": list(execution.candidate_ids),
        "unfinished": list(execution.unfinished),
        "baseline_failures": list(verdict.baseline_failures),
        "baseline_cache": verdict.baseline_cache,
        "new_failures": list(verdict.new_failures),
        "unconfirmed": list(verdict.unconfirmed),
        "reruns": _rerun_detail(execution, verdict),
        "unavailable_reason": verdict.reason,
        "waiver": None,
        "log": log,
        **cost_fields(run),
        **reuse_fields(run),
        **execution.kept,
    }


def _publication(path: Path) -> tuple[int, int] | None:
    """Records are published by atomic replacement under the candidate lock."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino


def run_suite(repo: str | Path, candidate_sha: str, tip: str, *, runner: Runner | None = None,
              timeout_s: int | None = None, waiver: str | None = None, reuse: bool = False,
              clock: Callable[[], str] | None = None,
              sandbox_parent: str | Path | None = None,
              tip_reader: Callable[[], str] | None = None, reuse_results: bool = True,
              join: bool = False) -> SuiteOutcome:
    """Run the suite on the candidate, subtract the tip's baseline, rerun what is new, write the record.

    Raises ``GateError`` before any record exists (not a descendant of the tip, git failure).
    ``reuse`` returns a stored record that already admits instead of running again. ``reuse_results``
    off (``--no-reuse``) makes the default runner run every test, untraced; an injected ``runner`` decides
    for itself. ``tip_reader``
    re-reads the remote tip after the reruns; a tip that moved makes the verdict UNAVAILABLE. Unconfirmed
    ids are appended to the flaky journal (``flake_list.journal_path``); the tree is never written.
    """
    refusal = catalogue_key.control_refusal(os.environ, _store_is_private(Path(repo)))
    if refusal:
        raise GateError(refusal, refused=True)
    repo = Path(repo)

    def landing_run(repo, sha, root, *, select, timeout_s):
        purpose = "rerun" if select else "candidate" if sha == candidate_sha else "baseline"
        return default_runner(repo, sha, root, select=select, timeout_s=timeout_s,
                              reuse_results=reuse_results, purpose=purpose)

    run = runner or landing_run
    limit = timeout_s or configured_timeout_s()
    now = clock or shared.utc_now
    sandbox_parent = sandbox_parent or SANDBOX_PARENT
    if not shared.is_ancestor(repo, tip, candidate_sha):
        raise GateError(
            f"{short(tip)} is not an ancestor of {short(candidate_sha)}; merge the remote tip into the "
            "candidate and rerun",
            refused=True,
        )
    common_dir = shared.git_common_dir(repo)
    path = shared.record_path(common_dir, RECORD_DIR, candidate_sha)
    # Concurrent requests for the same landing may share one new PASS.
    # A serial 'run' still runs, including after an earlier waived failure.
    join = (join and reuse_results and waiver is None and not os.environ.get(result_store.STORE_ENV)
            and not os.environ.get(EXTRA_PYTHONPATH_ENV))
    before = _publication(path) if join else None
    with candidate_lock(common_dir, candidate_sha):
        if reuse or (join and _publication(path) != before):
            stored = candidate_record(common_dir, candidate_sha)
            if (stored is not None and record_admits(stored, candidate_sha, tip)[0]
                    and (reuse or (stored.get("status") == PASS and stored.get("hermetic") is True
                                   and stored.get("waiver") is None))):
                if not reuse:
                    print("suite-gate: using the PASS published while waiting for this candidate and base",
                          file=sys.stderr, flush=True)
                return SuiteOutcome(stored, path, _record_decision(True, admission_summary(stored), path, stored))
        execution = _execute(repo, candidate_sha, tip, common_dir, run, limit, now, sandbox_parent, tip_reader)
        # Publish while holding the same lock the next reader takes. Releasing
        # after _execute alone leaves an empty-record window for a second run.
        verdict = _judge(execution)
        if verdict.unconfirmed and not verdict.reason:
            _journal_unconfirmed(common_dir, verdict.unconfirmed, candidate_sha, tip, now())
        record = _build_record(execution, verdict, candidate_sha, tip, now,
                               _write_log(common_dir, RECORD_DIR, candidate_sha, execution.candidate_run.log_tail))
        if waiver is not None and record["status"] == UNAVAILABLE:
            record["waiver"] = {"reason": shared.normalize_reason(waiver), "at": now()}
        path = shared.write_record(common_dir, RECORD_DIR, candidate_sha, record)
    _retain(common_dir, candidate_sha, tip)
    ok, why = record_admits(record, candidate_sha, tip)
    return SuiteOutcome(record, path, _record_decision(ok, why, path, record))


def _retain(common_dir: Path, candidate_sha: str, tip: str) -> None:
    """Best effort: a store that cannot be trimmed costs disk, never a verdict."""
    try:
        gate_retention.enforce(common_dir, protect=(candidate_sha, tip))
    except Exception as exc:
        print(f"suite-gate: cannot enforce the kept-store bound: {exc!r}", file=sys.stderr)


def _journal_unconfirmed(common_dir: Path, ids: Sequence[str], candidate_sha: str, tip: str, at: str) -> None:
    """Best effort: a journal that cannot be written costs a trace of a flake, never a verdict."""
    try:
        flake_list.append_entries(flake_list.journal_path(common_dir),
                                  [flake_list.new_entry(i, candidate_sha, tip, at) for i in ids])
    except OSError as exc:
        print(f"suite-gate: cannot journal {len(ids)} unconfirmed test(s): {exc}", file=sys.stderr)


def waive_record(repo: str | Path, sha: str, reason: str,
                 now: Callable[[], str] | None = None) -> tuple[Path, dict]:
    """Attach a waiver to the stored record of ``sha``; only an UNAVAILABLE record takes one."""
    common_dir = shared.git_common_dir(repo)
    record = candidate_record(common_dir, sha)
    if record is None:
        raise GateError(f"no suite record for {short(sha)}; run: {RUN_COMMAND}")
    if record.get("status") != UNAVAILABLE:
        raise GateError(f"waiver not accepted: the record is {record.get('status')}, not UNAVAILABLE", refused=True)
    record["waiver"] = {"reason": shared.normalize_reason(reason), "at": (now or shared.utc_now)()}
    return shared.write_record(common_dir, RECORD_DIR, sha, record), record


def evaluate_landing(repo: str | Path, candidate_sha: str, tip: str, *, runner: Runner | None = None,
                     timeout_s: int | None = None, waiver: str | None = None, reuse: bool = True,
                     clock: Callable[[], str] | None = None,
                     sandbox_parent: str | Path | None = None,
                     tip_reader: Callable[[], str] | None = None, reuse_results: bool = True,
                     join: bool = False) -> LandingDecision:
    """The landing decision for the candidate: reuse a bound admitting record, else run the suite."""
    try:
        scoped = _scope_decision(repo, tip, candidate_sha)
        if scoped is not None:
            return scoped
        return run_suite(repo, candidate_sha, tip, runner=runner, timeout_s=timeout_s, waiver=waiver,
                         reuse=reuse, clock=clock, sandbox_parent=sandbox_parent,
                         tip_reader=tip_reader, reuse_results=reuse_results, join=join).decision
    except GateError as exc:
        return _decision(False, REFUSED, f"cannot decide: {exc}")
