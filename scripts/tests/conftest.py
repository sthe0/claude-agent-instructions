"""Make the `agentctl` package importable and provide shared fixtures."""
from __future__ import annotations

import itertools
import os
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

TESTS_DIR = str(Path(__file__).resolve().parent)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

from model_cli_path import (  # noqa: E402,F401
    LAUNCH_LOG_ENV,
    LAUNCH_MARKER,
    MODEL_CLI_NAMES,
    UNATTRIBUTED_LAUNCH_LOG,
    path_with_arc_stub,
    path_without_model_cli,
)
from model_cli_path import STUBS_DIR as ARC_STUB_DIR  # noqa: E402


# Set before xdist starts its workers, so they and every child that inherits the environment
# share one log with the controller; a nested pytest run keeps it unless it sets its own.
_own_launch_log: str | None = None
if LAUNCH_LOG_ENV not in os.environ:
    _fd, _own_launch_log = tempfile.mkstemp(prefix="core-tests-launch-", suffix=".log")
    os.close(_fd)
    os.environ[LAUNCH_LOG_ENV] = _own_launch_log

if os.environ.get("PATH", "").split(os.pathsep)[:1] != [ARC_STUB_DIR]:
    os.environ["PATH"] = path_with_arc_stub(system=os.environ.get("PATH", ""))

import spawner_launcher  # noqa: E402

spawner_launcher.install()

from agentctl import cost as _cost  # noqa: E402

# Protect imports that bind the default before function fixtures run. Each worker
# keeps its own scratch ledger. The function fixture also reaches child processes.
_collection_costs = tempfile.TemporaryDirectory(prefix="core-tests-costs-")
_cost.COST_LOG = Path(_collection_costs.name) / "costs.jsonl"

from agentctl.store import FileStateStore  # noqa: E402
from lib import host_llm, judge_ledger, test_slots  # noqa: E402
import _core_shuffle  # noqa: E402
import _test_report  # noqa: E402
import dep_tracer  # noqa: E402
from lib.telemetry.meter import activity as _activity  # noqa: E402

# A top-level invocation is a job. Workers and nested runs are part of it.
_meter_start = _activity.start() if _own_launch_log and "CORE_TEST_REPORT" not in os.environ else None
_meter_ran = 0

from _xdist_auto import pytest_configure, pytest_terminal_summary  # noqa: E402,F401
from slow_selection import pytest_addoption, pytest_collection_modifyitems  # noqa: E402,F401

def unexempt_dir(tmp_path: Path, name: str) -> Path:
    """A directory path the engine's scratch rule never exempts, and that is not created.

    is_engine_exempt exempts any path containing "/tmp/", and pytest's tmp_path sits
    under /tmp on a stock Linux machine; a test whose verdict depends on a path being
    gated or recorded takes its repo path from here instead."""
    return Path("/unexempt-fixture") / tmp_path.name / name


NO_SKIP_OPTION = "--telemetry-no-skip"


class _NoSkipGuard:
    """With --telemetry-no-skip a run that skipped or xfailed any test exits non-zero,
    so a check naming tests cannot go green on tests that never ran."""

    def __init__(self):
        self.enabled = False
        self.not_run = 0

    def pytest_addoption(self, parser):
        parser.addoption(NO_SKIP_OPTION, action="store_true", default=False,
                         help="exit non-zero when any collected test is skipped or xfailed")

    def pytest_configure(self, config):
        self.enabled = bool(config.getoption(NO_SKIP_OPTION))

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.not_run += 1

    def pytest_sessionfinish(self, session, exitstatus):
        if self.enabled and self.not_run and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


class _OpencodeCredentialMarker:
    """Registers the marker of the test that reads this machine's real provider settings; it is skipped
    unless AGENT_OPENCODE_CREDENTIAL_TESTS=1."""

    def pytest_configure(self, config):
        config.addinivalue_line(
            "markers", "opencode_credential: reads this machine's real OpenCode provider settings "
                       "(runs only with AGENT_OPENCODE_CREDENTIAL_TESTS=1)")


def pytest_addhooks(pluginmanager):
    # This conftest's pytest_addoption must stay slow_selection's own function
    # (test_slow_selection pins that), so the no-skip option rides on a separate plugin;
    # pytest_addoption is historic, so a plugin registered here still adds its option.
    if not pluginmanager.has_plugin("telemetry-no-skip"):
        pluginmanager.register(_NoSkipGuard(), "telemetry-no-skip")
    if not pluginmanager.has_plugin("opencode-credential-marker"):
        pluginmanager.register(_OpencodeCredentialMarker(), "opencode-credential-marker")
    _test_report.register(pluginmanager)
    if not pluginmanager.has_plugin("core-shuffle"):
        pluginmanager.register(_core_shuffle, "core-shuffle")
    dep_tracer.register(pluginmanager)


@pytest.hookimpl(specname="pytest_configure")
def pytest_register_trace_first(config):
    config.addinivalue_line(
        "markers", "core_trace_first: run early in a traced full suite to limit unrelated worker reads")


@pytest.hookimpl(specname="pytest_collection_modifyitems")
def pytest_drop_arc_canary_unless_requested(config, items):
    """The arc launcher canary runs only under ARC_CANARY_RUN=1, even when its file is named
    on the command line (pytest_ignore_collect is not consulted for such paths), so it never
    runs as an ordinary suite member."""
    if os.environ.get("ARC_CANARY_RUN") != "1":
        dropped = [i for i in items if i.path.name == "canary_arc_launcher.py"]
        if dropped:
            items[:] = [i for i in items if i not in dropped]
            config.hook.pytest_deselected(items=dropped)


def _log_size(log: Path) -> int:
    try:
        return log.stat().st_size
    except OSError:
        return 0


# The unattributed log is shared by every run from this checkout, so each process reads only
# what was appended after it started.
_unattributed_start = _log_size(UNATTRIBUTED_LAUNCH_LOG)


def _launch_log_lines() -> list[str]:
    lines = []
    for log, start in ((Path(os.environ.get(LAUNCH_LOG_ENV, "")), 0),
                       (UNATTRIBUTED_LAUNCH_LOG, _unattributed_start)):
        if _log_size(log) <= start or not log.is_file():
            continue
        try:
            with log.open("rb") as f:
                f.seek(start)
                text = f.read().decode(errors="replace")
        except OSError:
            continue
        lines += [line for line in text.splitlines() if line.strip()]
    return lines


_launches_reported: dict[str, int] = {}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Fail the test whose process tree reached a model CLI guard. The judges fail open, so
    the guard's non-zero exit alone would leave such a test green."""
    outcome = yield
    report = outcome.get_result()
    tag = f"[test: {item.nodeid} ("
    lines = [line for line in _launch_log_lines() if tag in line]
    new = lines[_launches_reported.get(item.nodeid, 0):]
    if new:
        _launches_reported[item.nodeid] = len(lines)
        report.outcome = "failed"
        report.longrepr = f"{LAUNCH_MARKER} in {item.nodeid}:\n" + "\n".join(new)


def pytest_runtest_logreport(report):
    """Count executed test bodies on the controller, including failures and excluding skips."""
    global _meter_ran
    if _meter_start is not None and report.when == "call" and not report.skipped:
        _meter_ran += 1


def pytest_sessionfinish(session, exitstatus):
    """On the controller, fail the run for every launch a guard logged, including one from a
    child that dropped PYTEST_CURRENT_TEST and so names no test."""
    if hasattr(session.config, "workerinput"):
        return
    lines = _launch_log_lines()
    if lines:
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        write = reporter.write_line if reporter else (lambda s: print(s, file=sys.stderr))
        write(f"{LAUNCH_MARKER}: {len(lines)} launch(es) logged in "
              f"{os.environ[LAUNCH_LOG_ENV]} or {UNATTRIBUTED_LAUNCH_LOG}")
        for line in lines:
            write(f"  {line}")
        if session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if _own_launch_log:
        Path(_own_launch_log).unlink(missing_ok=True)
    if _meter_start is not None:
        slots, wait = getattr(session.config, "_meter_slots", (None, None))
        _activity.finish(_meter_start, "pytest", name="pytest", session=_activity.session(),
                         outcome=str(int(session.exitstatus)), ran=_meter_ran, slots=slots, wait_s=wait)


# The plan-level places a SUBSTANTIVE plan owes the submission seam, as TOML an author
# would write. Every fixture plan in the suite that expects to SUBMIT CLEAN splices these
# in; a fixture testing a plan-level refusal writes its own defective form instead.
#
# Shared rather than copied into each test module because the substantive grade keeps
# growing — `external_research`, then `knowledge`/`preconditions`, now the order — and a
# grade whose fixture is duplicated eight times is a grade nobody can extend without
# finding all eight. `_SUBSTANTIVE_META_FIELDS`/`_ORDER_PARTS` in submission.py are the
# requirement; this is the one compliant answer the suite writes against.
#
# `requirements` is spelled as [[meta.order.requirements]] array-of-tables rather than the
# inline `{ id = "...", text = "..." }` form the real plans use — the two parse identically,
# and the inline form's braces would be read as fields by the `.format()` calls several of
# these templates make.
SUBSTANTIVE_ORDER = """
[meta.order]
customer_id = "user"
customer = "the position that posed this fixture's task"
functional_place = "the norm governing an act of activity, in a test"

[[meta.order.requirements]]
id = "R1"
text = "the fixture plan meets the substantive grade"
derivation = "fixture-derivation"

[meta.order.coverage]
R1 = ["stage 1 verify_command"]
"""

# What a controller would report having SEEN at each stage of the `plan_two_stage*`
# fixture family, indexed by stage index - 1. The plain and _refined plans stop at stage 2
# ("Scaffold module", "Add tests"); _substantive adds the third ("Wire CI") — so a two-stage
# driver takes STAGE_OBSERVATIONS[:2] and only a _substantive one reaches [2].
#
# Each string is true of ITS stage's done_criterion, and no more: stage 3 asks only that the
# CI config reference test_mod, so its observation reads the config — it does not claim a
# push or a CI run, neither of which any fixture here performs.
#
# Defect 2 broadened the observation requirement from acceptance_review stages to EVERY
# stage of a substantive session: `record-result --status passed` now refuses a stage that
# records no comparison of the achieved result against the stage's goal, and refuses one
# that merely echoes the expected image back. So every module driving this fixture to
# PASSED owes a real observation.
#
# Shared for the same reason as SUBSTANTIVE_ORDER above: two dozen modules each inventing
# their own is two dozen edits the next time this gate widens, and an invented one decays
# into "ok" — re-creating inside the suite the exact defect the gate removes from the
# engine.
STAGE_OBSERVATIONS = (
    "mod.py is on disk and importing it in a fresh interpreter raised nothing",
    "ran pytest over tests/test_mod.py: every case passed, none failed",
    "grepped .github/workflows/ci.yml: it names test_mod in the step that runs the suite",
)

# A plan-level end-to-end check, likewise required of a substantive plan. Written to be
# spliced at the END of a plan (a top-level array-of-tables closes any table context), and
# deliberately trivial: fixtures that care what a final_check DOES declare their own.
SUBSTANTIVE_FINAL_CHECK = """
[[final_check]]
command = "true"
expected_exit = 0
"""


@pytest.fixture(autouse=True)
def _isolate_decision_log(tmp_path, monkeypatch):
    """Decision telemetry (lib/hook_telemetry.py, cli._log_gate) appends one row per hook
    or engine-gate evaluation to $AGENTCTL_DECISION_LOG; no test may append to the real log.
    The env var reaches the hook and CLI subprocesses a test spawns."""
    monkeypatch.setenv("AGENTCTL_DECISION_LOG", str(tmp_path / "decision-log.jsonl"))


@pytest.fixture
def _service_dir(tmp_path_factory):
    """A private sibling of tmp_path. Numbered mktemp scans every preceding test."""
    return Path(tempfile.mkdtemp(prefix="services-", dir=tmp_path_factory.getbasetemp()))


@pytest.fixture(autouse=True)
def _isolate_cost_log(_service_dir, monkeypatch):
    """A plan refresh must never parse the operator's entire spawn history."""
    from agentctl import cost

    log = _service_dir / "costs.jsonl"
    monkeypatch.setattr(cost, "COST_LOG", log)
    monkeypatch.setenv("AGENTCTL_TEST_COST_LOG", str(log))
    monkeypatch.setenv("AGENTCTL_TEST_COST_HOME", str(Path.home()))


@pytest.fixture(autouse=True)
def _isolate_telemetry(_service_dir, monkeypatch):
    """The telemetry record and its spool (lib/telemetry) live under the config root; no
    test may open the live record or append to a live spool. The env vars reach the hook
    and CLI subprocesses a test spawns. The directory sits outside the test's own tmp_path,
    which some tests snapshot to prove a command wrote nothing there.

    An in-process store call gets a 30 s deadline instead of the production 0.25 s, so a
    test on a loaded machine does not lose its write to the fail-open timeout. Subprocesses
    a test spawns keep the production deadline."""
    from lib.telemetry import store

    monkeypatch.setattr(store, "DEADLINE_S", 30.0)
    record_dir = _service_dir / "telemetry-record"
    record_dir.mkdir()
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", str(record_dir / "telemetry.sqlite"))
    monkeypatch.setenv("AGENTCTL_TELEMETRY_SPOOL", str(record_dir / "spool"))
    monkeypatch.delenv("AGENTCTL_TELEMETRY_FAULT", raising=False)


def _declared(row: dict) -> bool:
    """Whether a contract family declared this refused row for the block it runs in
    (lib/telemetry/acceptance.py, `fed_events`): one of the declared kind which holds the
    declared member explicitly, with exactly the declared value and of the same type, and
    whose other members, once that member is taken out, the export allowlist classifies. The
    payload is read whole, so a member the text names twice is no declaration. A second
    member the allowlist does not classify in the same row is no part of the declaration."""
    import json

    from lib.telemetry import acceptance, allowlist, portability

    shapes = acceptance.fed_event_shapes()
    if not shapes:
        return False
    try:
        fields = allowlist.json_value(row["fields"]) if isinstance(row.get("fields"), str) else row.get("fields")
    except (ValueError, RecursionError):
        return False
    kind = row.get("kind")
    for held, member, value in shapes:
        if (kind != held or not isinstance(fields, dict) or member not in fields
                or type(fields[member]) is not type(value) or fields[member] != value):
            continue
        rest = {name: kept for name, kept in fields.items() if name != member}
        if portability._payload_reason({**row, "fields": json.dumps(rest)}, True) is None:
            return True
    return False


@pytest.fixture(autouse=True)
def _hold_event_writers_to_the_allowlist(request, monkeypatch):
    """Every event a product writer stores in a test is one an export may carry (R9, R11): its
    kind and every member of its payload are classified in lib/telemetry/allowlist.py. The five
    in-process write paths of the `events` table are wrapped, so a writer that stores a kind or
    a member nobody classified fails the test that exercised it, by name. A row is checked as
    its writer comes to it, so a stream of rows stays a stream and the writer still reads it
    in its own order within its own memory; a merge refused in a later chunk keeps the chunks
    it committed before, in the test's own private record. A refusal inside the product's
    replay is swallowed there as a failed write that names nothing, so the guard also fails
    the test at its end with every event it refused. A subprocess a test spawns keeps the plain
    writer. The one rows admitted are those a contract family of the product declares for the
    block in which its own writer stores them (`acceptance.fed_events`, `_declared`); a test
    that needs a deliberately unclassified row writes it with its own SQL."""
    import json

    from lib.telemetry import importer, portability, store

    refused = []

    def checked(row) -> None:
        if not isinstance(row, dict):
            return
        if isinstance(row.get("fields"), dict):
            row = {**row, "fields": json.dumps(row["fields"])}
        reason = portability._payload_reason(row, True)
        if reason is not None and not _declared(row):
            named = f"event {row.get('event_id')!r} of kind {row.get('kind')!r} {reason}"
            refused.append(named)
            raise AssertionError(f"an event the export allowlist does not classify was stored: {named}")

    def held(rows):
        for row in rows:
            checked(row)
            yield row

    def held_pairs(pairs):
        for table, row in pairs:
            if table == "events":
                checked(row)
            yield table, row

    def insert_live(conn, event, spool_session, origin):
        checked(event)
        return write_live(conn, event, spool_session, origin)

    def put_event(conn, event_id, session, kind, source_key, moment, fields, child=None):
        checked({"event_id": event_id, "kind": kind, "fields": fields})
        return write_put(conn, event_id, session, kind, source_key, moment, fields, child)

    def merge_rows(conn, table, rows, key_columns, mode, owner=None, undo=None):
        if table == "events":
            rows = held(rows)
        return write_rows(conn, table, rows, key_columns, mode, owner=owner, undo=undo)

    def insert_rows(table, rows, deadline_s=None):
        if table == "events":
            rows = held(rows)
        return write_direct(table, rows, deadline_s)

    def insert_rows_with_offset(rows, offset, deadline_s=None, updates=()):
        return write_offset(held_pairs(rows), offset, deadline_s, updates)

    write_live, write_put = store._insert_live_event, importer._put_event
    write_rows, write_direct, write_offset = store.merge_rows, store.insert_rows, store.insert_rows_with_offset
    monkeypatch.setattr(store, "_insert_live_event", insert_live)
    monkeypatch.setattr(importer, "_put_event", put_event)
    monkeypatch.setattr(store, "merge_rows", merge_rows)
    monkeypatch.setattr(store, "insert_rows", insert_rows)
    monkeypatch.setattr(store, "insert_rows_with_offset", insert_rows_with_offset)
    yield refused
    if refused:
        raise AssertionError(f"{len(refused)} event(s) the export allowlist does not classify were "
                             f"written in this test: " + "; ".join(dict.fromkeys(refused)))


@pytest.fixture(autouse=True)
def _isolate_flaky_journal(_service_dir, monkeypatch):
    """A suite-gate run that sees an unconfirmed failure appends to the flaky journal; no test may
    append to the operator's journal, whether the default one or one SUITE_GATE_FLAKY_JOURNAL names."""
    journal_dir = _service_dir / "flaky-journal"
    journal_dir.mkdir()
    monkeypatch.setenv("SUITE_GATE_FLAKY_JOURNAL", str(journal_dir / "flaky-pending.jsonl"))


@pytest.fixture(autouse=True)
def _isolate_delivery_channel(monkeypatch):
    """No test may run a delivery-channel command configured in the real
    ~/.claude-agent. The config-root environment stays real (many tests depend on
    it), so only the channel's config file name is pointed at a name nothing
    holds; test_headless_delivery restores it for its own tmp root."""
    from agentctl import delivery_channel
    monkeypatch.setattr(delivery_channel, "CONFIG_NAME", "no-such-delivery-channel.toml")


@pytest.fixture(autouse=True)
def _isolate_edit_ledger(tmp_path, monkeypatch):
    """Redirect the durable edit ledger to tmp for the suite at large.

    edit_ledger.append() (called by both the hook feeder and stamp()) appends to
    the ledger resolved from $AGENTCTL_EDIT_LEDGER (else the default
    config_root.agentctl_edit_log() path). Without this fixture every test that
    calls stamp() or drives hook-scope-track.py writes into the live ledger, which
    is exactly the leak the issue diagnosed: scripts/tests/conftest.py carried
    autouse isolation for the task-quality ledger, the judge ledger and the
    self-diagnose store, but none for AGENTCTL_EDIT_LEDGER. Same accommodation as
    `_isolate_task_quality_ledger`."""
    monkeypatch.setenv("AGENTCTL_EDIT_LEDGER", str(tmp_path / "edit-log.jsonl"))


@pytest.fixture(autouse=True)
def _parent_session_outside_any_project(_service_dir, monkeypatch):
    """spawn-specialist refuses a child outside every project when its parent runs in a
    project that registers hooks. Pin the parent to an empty directory (outside the test's
    own tmp_path, which tests list) so no spawn test depends on whether the real
    checkout's (or its main checkout's) settings files register hooks; tests of that
    refusal set their own parent. A test that clears CLAUDE_PROJECT_DIR does not fall back
    to the real session's transcript: `_default_claude_runtime_host` replaces the session
    id with one that names no transcript."""
    parent = _service_dir / "parent-outside-any-project"
    parent.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(parent))


@pytest.fixture
def config_root_check_armed(monkeypatch):
    """Run spawn-specialist's real config-root check in this test's in-process spawners
    (the suite guards it off: spawner_launcher.install())."""
    monkeypatch.setattr(spawner_launcher, "ARMED", True)


@pytest.fixture(autouse=True)
def _isolate_task_quality_ledger(tmp_path, monkeypatch):
    """The scorecard aggregates the real ledger into degradation flags, so a
    test resolve must never append to it."""
    from agentctl import log_paths
    log = tmp_path / "task-quality.jsonl"
    monkeypatch.setattr(log_paths, "TASK_QUALITY_LOG", log)


def patch_cli_name(monkeypatch, name, value):
    """Patch `name` in every agentctl.cli_* module that holds it. A bare-name import is a
    copy, so patching only the defining module leaves each reader's copy live."""
    holders = [m for modname, m in sorted(sys.modules.items())
               if modname.startswith("agentctl.cli_") and hasattr(m, name)]
    assert holders, f"no agentctl.cli_* module holds {name}"
    for module in holders:
        monkeypatch.setattr(module, name, value)


@pytest.fixture(autouse=True)
def _isolate_gate_log(tmp_path, monkeypatch):
    """policy-scorecard reads the gate log as production telemetry, so no test may append
    to the real one. The environment variable also reaches subprocesses."""
    from agentctl import log_paths
    log = tmp_path / "gate-log.jsonl"
    monkeypatch.setenv("AGENTCTL_GATE_LOG", str(log))
    monkeypatch.setattr(log_paths, "GATE_LOG", log)


@pytest.fixture(autouse=True)
def _isolate_plan_object_store(tmp_path, monkeypatch):
    """Every submitted or approved plan version is stored by content under the plans
    directory; no test may write into the real store."""
    monkeypatch.setenv("AGENTCTL_PLAN_OBJECTS_DIR", str(tmp_path / "plan-objects"))


@pytest.fixture(autouse=True)
def _isolate_grounding_judge_cache(tmp_path, monkeypatch):
    """The grounding judge caches verdicts by prompt digest under the real agentctl dir; a
    test must neither read a verdict a live run left there nor write one."""
    from agentctl import grounding_judge
    monkeypatch.setattr(grounding_judge, "agentctl_dir", lambda: tmp_path / "agentctl-dir")


@pytest.fixture(autouse=True)
def _isolate_plan_view_root(tmp_path, monkeypatch):
    """A prompt built for a site materializes its plan view under the topo units root;
    no test may write into the real one."""
    monkeypatch.setenv("AGENTCTL_TOPO_UNITS_DIR", str(tmp_path / "plan-views"))


@pytest.fixture(autouse=True)
def _isolate_memory_retrieval_ledger(tmp_path, monkeypatch):
    """The hook and record-experience append to this ledger; no test may touch the real one."""
    monkeypatch.setenv("CLAUDE_MEMORY_RETRIEVAL_LEDGER", str(tmp_path / "memory-retrieval.jsonl"))


@pytest.fixture(autouse=True)
def _isolate_improvement_scan_board_state(tmp_path, monkeypatch):
    """Phase B writes the board to a per-machine state file by default; no test may touch the real one."""
    monkeypatch.setenv("IMPROVEMENT_SCAN_BOARD_STATE", str(tmp_path / "board-state.json"))


@pytest.fixture(autouse=True)
def _isolate_correction_verdict_cache(tmp_path, monkeypatch):
    """policy-scorecard caches correction-judge verdicts in a per-machine file; no test may touch the real one."""
    monkeypatch.setenv("POLICY_CORRECTION_VERDICTS", str(tmp_path / "correction-verdicts.json"))


@pytest.fixture(autouse=True)
def _isolate_judged_verdict_caches(tmp_path, monkeypatch):
    """Same-difficulty and per-judge verdict caches live in per-machine files; no test may touch the real ones."""
    monkeypatch.setenv("CLAUDE_SAME_DIFFICULTY_VERDICTS", str(tmp_path / "same-difficulty-verdicts.json"))
    monkeypatch.setenv("POLICY_QUESTION_VERDICTS", str(tmp_path / "question-verdicts.json"))
    monkeypatch.setenv("POLICY_RESOLUTION_VERDICTS", str(tmp_path / "resolution-verdicts.json"))


@pytest.fixture(autouse=True)
def _difficulty_channel_offline(monkeypatch):
    """The github adapter's default HTTP client refuses while this is set, so a test that forgets
    to inject a fake client fails loudly instead of listing or posting on the public repo."""
    monkeypatch.setenv("CLAUDE_DIFFICULTY_CHANNEL_OFFLINE", "1")


@pytest.fixture(autouse=True)
def _plan_review_gate_off_by_default(monkeypatch):
    """Default the thinker-review gate OFF for the suite at large.

    The gate blocks `approve`/`replan` on every SUBSTANTIVE session until a bound
    thinker review is recorded (gates.plan_review_blockers). The overwhelming
    majority of substantive-flow tests exercise unrelated machinery (partition,
    tracker plugin, cost, dispatch, coverage) and are not about the review gate;
    coupling them all to it would make a plan-review change cascade failures across
    a dozen unrelated modules. So we set the documented force-off knob
    (AGENTCTL_PLAN_REVIEW=0) by default — byte-identical to the gate being absent —
    exactly as the fixture above isolates the quality ledger.

    The gate's real block/pass/stale/override/scope behaviour is proven end-to-end
    by test_plan_review_gate.py and the test_spine_walk_* integration tests, which
    explicitly re-enable it (setenv "1" / a live subprocess env)."""
    monkeypatch.setenv("AGENTCTL_PLAN_REVIEW", "0")


@pytest.fixture(autouse=True)
def _plan_presentation_gate_off_by_default(monkeypatch):
    """Default the presentation/delivery gate OFF for the suite at large, for the
    same reason as `_plan_review_gate_off_by_default` above: the overwhelming
    majority of substantive-flow tests are not about presentation/delivery, and
    coupling them all to it would make this gate's change cascade failures across
    unrelated modules. AGENTCTL_PLAN_PRESENTATION=0 is the documented force-off
    knob (gates.plan_presentation_active) — byte-identical to the gate being
    absent. Its real block/pass/stale/override/fail-closed behaviour is proven
    end-to-end by test_plan_presentation.py, which explicitly re-enables it."""
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "0")


@pytest.fixture(autouse=True)
def _premise_gate_off_by_default(monkeypatch):
    """Default the premise (question-provenance) plan_approval gate OFF for the
    suite at large — the same accommodation as `_plan_review_gate_off_by_default`
    above, for the same reason.

    `plugins_premise` auto-activates for EVERY SUBSTANTIVE session (weight_class
    alone) and fail-closes `approve` until every raised question is disposed AND every
    element of the order is covered or cut. The CLI verbs that discharge it are not
    what those tests exercise, so with the gate live every substantive-cycle e2e test (walkthrough,
    tracker, ledger, resolve-marker, partition, …) would wedge at approve on
    machinery it does not exercise. We set the documented force-off knob
    (AGENTCTL_PREMISE=0) by default — byte-identical to the plugin never
    auto-activating — exactly as the fixture above neutralizes the review gate.

    The plugin's real arming / gate behaviour is proven by
    test_plugins_premise.py, which deletes the knob so the plain weight_class
    predicate runs."""
    monkeypatch.setenv("AGENTCTL_PREMISE", "0")


@pytest.fixture(autouse=True)
def _code_review_gate_off_by_default(monkeypatch):
    """Default the code-review gate OFF for the suite at large, the same
    accommodation as `_plan_review_gate_off_by_default` above and for the same
    reason: `gates.code_review_blockers` fold-in blocks `record-result --status
    passed` on every SUBSTANTIVE spawn:developer stage until a bound passing
    CodeReview is recorded, but the overwhelming majority of substantive-flow
    tests (cost, dispatch, ledger, tracker, resolve-marker, drive-close, …) drive
    such a stage to PASSED to exercise unrelated machinery. AGENTCTL_CODE_REVIEW=0
    is the documented force-off knob (gates.code_review_active) — byte-identical
    to the gate being absent. Its real block/pass/stale/override behaviour is
    proven end-to-end by test_code_review.py, which explicitly re-enables it."""
    monkeypatch.setenv("AGENTCTL_CODE_REVIEW", "0")


@pytest.fixture(autouse=True)
def _stage_review_gate_off_by_default(monkeypatch):
    """Default the per-stage judge-corroboration gate OFF for the suite at large,
    the same accommodation as `_code_review_gate_off_by_default` above and for the
    same reason: `gates.stage_review_active` falls back to weight_class ==
    SUBSTANTIVE when AGENTCTL_STAGE_REVIEW is unset, and Defect 2 broadened the
    record-result observation requirement from acceptance_review-only to every
    stage of a SUBSTANTIVE session — so any substantive-flow test that now
    supplies `--observation` on an ordinary measurable stage would otherwise also
    invoke the cheap judge via this gate, on machinery it is not testing.
    AGENTCTL_STAGE_REVIEW=0 is the documented force-off knob — byte-identical to
    the gate being absent. Its real block/pass/stale/override/killswitch
    behaviour is proven end-to-end by test_acceptance_review_gate.py and
    test_acceptance_gate_rehearsal.py, which explicitly re-enable it."""
    monkeypatch.setenv("AGENTCTL_STAGE_REVIEW", "0")


@pytest.fixture(autouse=True)
def _acceptance_gate_off_by_default(monkeypatch):
    """Default the plan-level acceptance/resolution gate OFF for the suite at
    large, the same accommodation as `_code_review_gate_off_by_default` above and
    for the same reason: `gates.acceptance_active` falls back to weight_class ==
    SUBSTANTIVE when AGENTCTL_ACCEPTANCE is unset, and `resolution_blockers`
    folds in a requirement (Defect 2) that every SUBSTANTIVE session have a
    complete, fresh, all-pass AcceptanceReview before verify-final/resolve —
    but the overwhelming majority of substantive-flow tests (final_check, venue
    lifecycle, tracker plugin, the stage-review rehearsal, …) drive a session to
    VERIFYING/RESOLUTION to exercise unrelated machinery and never call
    `agentctl accept`. AGENTCTL_ACCEPTANCE=0 is the documented force-off knob —
    byte-identical to the gate being absent. Its real block/pass/stale/bypass
    behaviour is proven end-to-end by test_acceptance_verdict.py, which
    explicitly re-enables it."""
    monkeypatch.setenv("AGENTCTL_ACCEPTANCE", "0")


@pytest.fixture(autouse=True)
def _landing_gate_off_by_default(monkeypatch):
    """Default the resolve-time landing gate OFF for the suite at large, the same
    accommodation as `_acceptance_gate_off_by_default` above and for the same reason:
    `gates.landing_gate_active` falls back to weight_class == SUBSTANTIVE (or a set
    delivery_worktree) when AGENTCTL_LANDING_GATE is unset, and `cmd_resolve` then
    requires a landed check or a landing waiver — but the overwhelming majority of
    resolve-driving tests exercise unrelated machinery with plans that assert no
    landing. AGENTCTL_LANDING_GATE=0 is the documented force-off knob. Its real
    block/pass/waiver behaviour is proven end-to-end by test_resolve_landing_gate.py,
    which explicitly re-enables it."""
    monkeypatch.setenv("AGENTCTL_LANDING_GATE", "0")


@pytest.fixture(autouse=True)
def _workspace_cleanup_off_by_default(tmp_path, monkeypatch):
    """Default the resolve-time workspace cleanup OFF and route the registry into tmp,
    the same accommodation as `_landing_gate_off_by_default` above: `cmd_resolve` runs
    `workspace_cleanup.run` after every successful resolve, which would otherwise
    read (and, for a registered path, remove) real workspaces under the developer's
    HOME. AGENTCTL_WORKSPACE_CLEANUP=0 is the documented force-off knob; its real
    behaviour is proven by test_workspace_cleanup.py, which re-enables it against
    temp git repos."""
    monkeypatch.setenv("AGENTCTL_WORKSPACE_CLEANUP", "0")
    monkeypatch.setenv("AGENTCTL_WORKSPACE_REGISTRY_DIR", str(tmp_path / "workspace-registry"))


@pytest.fixture(autouse=True)
def _resolution_ask_gate_off_by_default(monkeypatch):
    """Default the resolve-time resolution-ask gate OFF for the suite at large, the same
    accommodation as `_landing_gate_off_by_default` above and for the same reason:
    `gates.resolution_ask_gate_active` falls back to weight_class == SUBSTANTIVE when
    AGENTCTL_RESOLUTION_ASK_GATE is unset, and `cmd_resolve` then reads the session
    transcript for an answered `[resolution-ask]` AskUserQuestion — which the
    overwhelming majority of resolve-driving tests, running without a harness
    transcript, do not have. AGENTCTL_RESOLUTION_ASK_GATE=0 is the documented force-off
    knob. Its real block/pass/escape behaviour is proven end-to-end by
    test_resolution_ask_marker_gate.py, which explicitly re-enables it."""
    monkeypatch.setenv("AGENTCTL_RESOLUTION_ASK_GATE", "0")


@pytest.fixture(autouse=True)
def _advisor_off_by_default(monkeypatch):
    """Default the advisory judge OFF for the suite at large, the same accommodation as
    `_plan_review_gate_off_by_default` above and for the same reason.

    `advisor.resolve_enabled` falls back to config.md's `advisor-mode` (this repo's is
    `substantive`) whenever AGENTCTL_ADVISOR is unset, so any SUBSTANTIVE-weight-class
    session resolves the advisor live. That fallback is what `cmd_submit_plan`,
    `cmd_approve` and `cmd_replan` now resolve a runner through (the
    `run = runner if runner is not None else advisor.subprocess_runner` idiom, matching
    the pre-existing ledger/question/acceptance-review call sites) so the echo-warning
    judge is reachable in production — but those three commands are the ones the
    overwhelming majority of substantive-flow tests drive, almost none of them about the
    advisor. AGENTCTL_ADVISOR=0 is the documented force-off knob — byte-identical to the
    advisor being absent.

    The advisor's real enabled/fail-open/warning behaviour is proven end-to-end by
    test_advisor.py, test_result_image_echo.py and the other files that already set this
    var explicitly (test_acceptance_review_gate.py, test_code_review.py,
    test_plan_review_gate.py, test_confirm_delivery.py), which override this default —
    their own `monkeypatch.setenv`/`delenv` calls run after this fixture's within the same
    test and win."""
    monkeypatch.setenv("AGENTCTL_ADVISOR", "0")


@pytest.fixture(autouse=True)
def _live_judges_off_by_default(monkeypatch):
    """Default every live model judge runner (`advisor.subprocess_runner`,
    `marker_extract.subprocess_runner`) to a failed, no-launch result for the suite.

    Set through monkeypatch.setenv so it lives in os.environ and reaches every child
    process that inherits the environment. Injected runners and PATH stubs stay
    reachable, unlike the AGENTCTL_MARKER_EXTRACTOR kill switch, which returns before
    consulting them. A test whose subject is a runner re-enables it with
    monkeypatch.delenv("AGENTCTL_LIVE_JUDGES")."""
    monkeypatch.setenv("AGENTCTL_LIVE_JUDGES", "0")


@pytest.fixture(autouse=True)
def _child_contour_linking_on_by_default(monkeypatch):
    """Keep child-contour linking ON for the suite at large, although config.md ships
    `child-contour-linking` as `off`.

    The norm-handoff, own-contour and child-approval tests exist to test linking; with the
    shipped default they would pass only because every spawn is unlinked. AGENTCTL_CHILD_LINKING=1
    is the documented force-on knob. test_child_contour_switch.py proves the switch itself and
    sets or deletes the variable in each test, overriding this default."""
    monkeypatch.setenv("AGENTCTL_CHILD_LINKING", "1")


@pytest.fixture(autouse=True)
def _flagged_fixes_off_by_default(tmp_path, monkeypatch):
    """Keep the flagged fixes OFF for the suite at large and their firing log in tmp.

    config.md ships them `on`; tests written before a fix must keep their base behaviour (a fake
    child without a resumable session, an unmarked condition), and no test may append to the live
    `fix-firing/v1` log. A test of a fix turns its flag on with monkeypatch.setenv(..., "1")."""
    monkeypatch.setenv("AGENTCTL_CHILD_NOANSWER_RECOVERY", "0")
    monkeypatch.setenv("AGENTCTL_CONDITIONS_SECURING", "0")
    monkeypatch.setenv("AGENTCTL_FIX_FIRINGS_LOG", str(tmp_path / "fix-firings.jsonl"))


@pytest.fixture(autouse=True)
def _isolate_self_diagnose_store(tmp_path, monkeypatch):
    """Redirect the self-diagnose findings store to tmp for the suite at large.

    hook-turn-end-gate's build_context reads the store to decide whether an open
    actionable finding blocks this turn. The real store on a live machine
    normally HAS open findings, so without this every unrelated turn-gate test
    would pick up a spurious extra blocker — and a test that writes would corrupt
    live runtime state. Same accommodation as `_isolate_task_quality_ledger`."""
    monkeypatch.setenv(
        "CLAUDE_SELF_DIAGNOSE_STORE", str(tmp_path / "self-diagnose-findings.jsonl")
    )


@pytest.fixture(autouse=True)
def _isolate_judge_ledger(tmp_path, monkeypatch):
    """Redirect the judge execution ledger to tmp for the suite at large.

    lib/judge_ledger.py writes on every hook_start(), so any test that drives one
    of the three judge-calling hooks appends to the live ledger unless the env
    override is set — and that ledger is what a future reader will count real
    judge executions from, so suite lines in it are not clutter but wrong data.
    Same accommodation as `_isolate_self_diagnose_store`."""
    monkeypatch.setenv("AGENTCTL_JUDGE_LEDGER", str(tmp_path / "judge-usage-ledger.jsonl"))
    judge_ledger._state.update(
        {"invocation_id": None, "source": None, "hook": None, "judge": None}
    )


@pytest.fixture(autouse=True)
def _isolate_task_accumulator(tmp_path, monkeypatch):
    """Redirect the cross-session task accumulator to tmp for the suite at large.

    task_accumulator.py has no per-call `root` plumbed through from cli.py (unlike
    the unit tests in test_task_accumulator.py, which pass `root=tmp_path`
    directly) -- cmd_approve/cmd_replan/cmd_record_result/cmd_verify_final all call
    it with the default root. Without this override every test that drives one of
    those commands reads and writes the SAME real `~/.claude-agent/agentctl/
    task-accumulators/` file for whatever task_id it happens to share with other
    tests (a common fixture default), so counts leak across unrelated tests and
    accumulate past `effort-replan-absolute` until `effort.divergence` fires and
    routes an otherwise-passing `cmd_record_result` into DIAGNOSING instead of
    VERIFYING. Same accommodation as `_isolate_judge_ledger`."""
    monkeypatch.setenv("AGENTCTL_TASK_ACCUMULATOR_DIR", str(tmp_path / "task-accumulators"))


@pytest.fixture(autouse=True)
def _isolate_order_approvals(tmp_path, monkeypatch):
    """Redirect the order-keyed permission-approvals ledger to tmp for the
    suite at large, the same accommodation as `_isolate_task_accumulator`
    above and for the same reason: `order_approvals.py` has no per-call
    `root` plumbed through from `cli.py`, so without this override every test
    that drives an approve/resolve-permission path would read and write the
    same real `~/.claude-agent/agentctl/order-approvals/` file the live
    machine uses."""
    monkeypatch.setenv("AGENTCTL_ORDER_APPROVALS_DIR", str(tmp_path / "order-approvals"))


@pytest.fixture(autouse=True)
def _isolate_writer_gate_advisories(tmp_path, monkeypatch):
    """Redirect the published-text gate's fail-open advisory sink to tmp for the
    suite at large.

    `lib/published_body.record_advisory` appends on every UNRESOLVED resolution,
    so every test that drives a fall-through case -- the whole fixture table in
    test_published_body.py, plus each hook-level gate test -- wrote into the live
    sink. That was invisible while nothing read the file; now that
    `self-diagnose.scan_writer_gate_advisories` reports it at session start, the
    suite's own records would be indistinguishable from real unwitnessed
    publications, and the live sink's last week already is: its UNRESOLVED rows
    arrive in near-exact daily `shape 1`/`shape None` pairs whose counts track
    fixture cardinality, not anything a human published.

    Same accommodation as `_isolate_judge_ledger` above, and for its sharper
    reason: suite lines in a file a future reader counts from are not clutter but
    wrong data. The scanner resolves the same `advisory_sink()`, so this one
    setenv isolates writer and reader together; the tests that own the scan pass
    an explicit `sink=` and do not depend on it."""
    monkeypatch.setenv(
        "CLAUDE_PUBLISHED_TEXT_GATE_ADVISORIES",
        str(tmp_path / "published-text-gate-advisories.jsonl"),
    )


@pytest.fixture(autouse=True)
def _no_ambient_recursion_depth(monkeypatch):
    """Drop the ambient AGENT_RECURSION_DEPTH for the suite at large.

    hook-turn-end-gate's decide() returns None outright at depth >= 1 (a spawned
    specialist's turn-end contract is its return marker, not a root obligation),
    so a suite run from inside a spawned specialist silently allows every case
    that asserts a block. The three tests that own that predicate set the var
    themselves, which overrides this."""
    monkeypatch.delenv("AGENT_RECURSION_DEPTH", raising=False)


def spawn_handoff(state_root, record, child_session):
    """The `AGENTCTL_NORM_HANDOFF` value a real spawn exports for `child_session`: the
    record under `<state_root>/handoffs/` plus the child-session record the spawner
    writes, which is what makes the engine adopt it."""
    from agentctl import norm_handoff

    path, sha = norm_handoff.write_record(state_root, record)
    norm_handoff.write_child_session(
        state_root, record["parent_session"], record["stage_index"],
        session=child_session, workdir="/tmp/spawn-workdir")
    return norm_handoff.format_env_value(path, sha)


@pytest.fixture(autouse=True)
def _no_ambient_norm_handoff(monkeypatch):
    """Drop the ambient AGENTCTL_NORM_HANDOFF: a suite run from inside a spawned
    specialist would otherwise link every session an engine test starts to that
    specialist's parent stage. Tests that own the link set the variable themselves."""
    monkeypatch.delenv("AGENTCTL_NORM_HANDOFF", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_own_session(monkeypatch):
    """Drop the ambient AGENTCTL_OWN_SESSION: the topological review driver reads
    it as "run on this contour's session", so a suite run from inside a linked
    child would otherwise put every base-mode driver test into own mode. Tests
    that own the contour set the variable themselves."""
    monkeypatch.delenv("AGENTCTL_OWN_SESSION", raising=False)


@pytest.fixture(autouse=True)
def _no_ambient_project_dir(monkeypatch):
    """Drop the ambient CLAUDE_PROJECT_DIR for the suite at large.

    lib/hook_wiring.settings_chain() appends `$CLAUDE_PROJECT_DIR/.claude/
    settings*.json` to every chain it builds, INCLUDING one built from an
    explicit root. So a suite run under the harness takes two on-disk files
    nobody wrote as input: a project settings file registering a judge hook
    below its minimum, or one that will not parse, flips
    test_canon_guard_wired_check's strict-mode expectations from a fixture the
    test wrote to a file the machine happens to have. Same accommodation as
    `_no_ambient_recursion_depth` above — the tests that own the predicate
    (test_hook_wiring) set the variable themselves,
    which overrides this."""
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)


@pytest.fixture(autouse=True)
def _no_worktree_routing_by_default(request, monkeypatch):
    """Keep every test off the real canonical checkout: a writer script run from a
    test would otherwise route a commit through a worktree cut from the real origin.

    Only the modules that build their own hermetic canon opt out."""
    if request.module.__name__ not in ("test_worktree_route", "test_canon_writers_routing"):
        monkeypatch.setenv("WORKTREE_ROUTE_DISABLE", "1")



_OWNS_ORDER_AGREEMENT_EXEMPTION = frozenset(
    {"test_order_agreement", "test_order_agreement_e2e", "test_plan_presentation"})


@pytest.fixture(autouse=True)
def _no_reported_order_exemption_by_default(request, monkeypatch):
    """Keep a classified session's recorded order-agreement exemption empty for the suite at
    large. Whether the answer hook is wired is a property of the machine, and an
    unwired one records an exemption that a root session's essence must then report
    (`cli_plan._required_exemption_line`); the many tests that present an essence on a fixture
    rendering are not about that line, and would pass or fail with the machine's settings.
    For the same reason the suite at large classifies as on a machine without the hook.

    The modules that own the exemption opt out and set the state they exercise."""
    if request.module.__name__ in _OWNS_ORDER_AGREEMENT_EXEMPTION:
        return
    from agentctl import gates
    from agentctl.state import SessionState

    # Arming itself must not follow the machine either: where the answer hook is wired (an
    # installed machine, the suite gate's sandbox home) every substantive session the suite
    # classifies would arm and be held at submit-plan. The modules that test arming wire the
    # hook through hook_wiring.probe, which this replacement no longer consults, so they opt
    # out above; test_ask_answer_record_hook owns the predicate itself.
    if request.module.__name__ != "test_ask_answer_record_hook":
        monkeypatch.setattr(gates, "answer_hook_registered", lambda: False)

    # Patch the state write without importing command handlers into every test's cache key.
    record = SessionState.record_order_arming

    def arm_without_reported_exemption(state, exemption):
        record(state, exemption)
        state.order_agreement_exemption = ""

    monkeypatch.setattr(SessionState, "record_order_arming", arm_without_reported_exemption)


@pytest.fixture(autouse=True)
def _default_claude_runtime_host(monkeypatch):
    """Default CLAUDE_CODE_SESSION_ID so runtime_host.detect_host() resolves to claude."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "agentctl-test-session")


@pytest.fixture(autouse=True)
def _cursor_key_present_by_default(monkeypatch):
    """A test that drops CLAUDE_CODE_SESSION_ID resolves its host from the Cursor CLI's preflight,
    which needs an API key: without this default the verdict depends on whether the developer's
    real home holds ~/.cursor_api_key. Tests of the key itself set or delete the variable."""
    monkeypatch.setenv("CURSOR_API_KEY", "agentctl-test-key")


@pytest.fixture(autouse=True)
def _no_real_keychain_lookup_by_default(monkeypatch):
    """Default `_lend_auth`'s macOS-Keychain fallback to a clean miss for the
    suite at large, the same accommodation as `_advisor_off_by_default` above
    and for the same reason: on a real dev machine this fallback finds a live,
    working credential and shells out via the bare `subprocess.run` — the same
    module object several unrelated tests monkeypatch directly (e.g.
    `advisor.subprocess.run` in test_enumerate_detach.py /
    test_judge_usage.py). Patching only the subprocess call (rather than this
    whole function) does NOT protect those tests: their own `monkeypatch.
    setattr(advisor.subprocess, "run", fake_run)` runs later in the test body
    and would still intercept the keychain's `security` invocation as an extra,
    uncounted call to their `subprocess.run` stub — which is exactly what broke
    `test_record_result_acceptance_judge_still_uses_plain_subprocess_runner`
    and `test_subprocess_runner_writes_started_before_the_subprocess_call` the
    first time this fallback shipped. Patching the whole function instead means
    no subprocess call happens at all by default, so no later, unrelated
    patch of the shared `subprocess.run` object can pick it up.

    `_read_oauth_token_from_keychain`'s own logic is proven for real by the six
    `test_keychain_lookup_*` tests in test_host_llm.py, which explicitly
    restore the genuine function via that file's own `real_keychain_reader`
    fixture rather than relying on this default."""
    monkeypatch.setattr(
        host_llm, "_read_oauth_token_from_keychain",
        lambda config_dir: (None, host_llm.TOKEN_NONE_KEYCHAIN_ABSENT),
    )


@pytest.fixture(autouse=True)
def _evidence_root_isolated_by_default(_service_dir, monkeypatch):
    """Default $AGENTCTL_EVIDENCE_ROOT (agentctl.cli.evidence_dir_for's
    test-only override) to a fresh directory for the suite at large, so no
    test ever creates or resolves under the REAL default evidence root just
    by calling `cmd_evidence_dir`/`cmd_dispatch`/a developer spawn without
    itself asking for evidence-dir behaviour.

    It is outside the test's own `tmp_path`, so no Edit(//<tmp_path>/**)
    baseline deny for that tree shadows a write grant synthesized for an
    evidence dir nested underneath it.

    Does not touch $AGENTCTL_SCRATCH_ROOTS; `_hermetic_scratch_roots` owns it."""
    root = _service_dir / "evidence-root"
    root.mkdir()
    monkeypatch.setenv("AGENTCTL_EVIDENCE_ROOT", str(root))


@pytest.fixture(autouse=True)
def _hermetic_scratch_roots(tmp_path_factory, monkeypatch):
    """Pin $AGENTCTL_SCRATCH_ROOTS so no verdict depends on where the suite runs.

    Without it exempt_paths.scratch_roots() adds $TMPDIR and gettempdir(), so a
    checkout whose own absolute path sits under the ambient temp root (TMPDIR=/var/tmp
    and a checkout under its realpath) is classified ephemeral and every plan that
    declares it as its venue is refused. `tmp_path` lies under the pytest base temp, so
    it stays scratch; "/tmp" stays scratch by convention. A test exercising
    scratch_roots' own default resolution deletes or sets the variable itself."""
    roots = ["/tmp", str(tmp_path_factory.getbasetemp())]
    monkeypatch.setenv("AGENTCTL_SCRATCH_ROOTS", os.pathsep.join(roots))


@pytest.fixture
def private_slots(tmp_path, monkeypatch) -> Path:
    """The shared test slots of a directory of the test's own, for a test that runs the acceptance
    command. Before a mode runs, the command takes a shared test slot and the heavy reservation of
    the machine, so such a test hands it a private directory: nothing another run of the machine
    holds keeps the command out, and nothing it takes is taken from a run outside the test."""
    slots = tmp_path / "slots"
    monkeypatch.setenv(test_slots.DIR_ENV, str(slots))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    return slots


@pytest.fixture
def store(tmp_path):
    return FileStateStore(tmp_path / "state")


@pytest.fixture
def fixtures_dir():
    return Path(__file__).resolve().parent / "fixtures"


def declare_venue(text: str, venue) -> str:
    """Plan TOML `text` with `repo_root = <venue>` declared in `[meta]`.

    A substantive session refuses a plan that declares no absolute venue (the engine no
    longer falls back to the process cwd), so a test that submits one declares the
    venue it runs under. Idempotent: a text whose `[meta]` already holds an absolute
    `repo_root` or `delivery_worktree` is returned unchanged. "Absolute" is decided by the
    engine's own predicate (`plan._declared_absolute_venue`), so a relative value counts
    as undeclared here exactly as it does at the submission seam. A text without a
    `[meta]` header gains one. The caller owns `AGENTCTL_SCRATCH_ROOTS` for a plan that
    sits under a scratch root and is submitted as substantive."""
    import json
    import re
    import tomllib
    from types import SimpleNamespace

    from agentctl.plan import _declared_absolute_venue

    meta = tomllib.loads(text).get("meta") or {}
    declared = SimpleNamespace(
        delivery_worktree=meta.get("delivery_worktree"), repo_root=meta.get("repo_root")
    )
    if _declared_absolute_venue(declared) is not None:
        return text
    line = f"repo_root = {json.dumps(str(venue))}"
    if "repo_root" in meta:
        return re.sub(r"(?m)^repo_root[ \t]*=.*$", lambda _m: line, text, count=1)
    header = re.search(r"(?m)^\[meta\][ \t]*\n", text)
    if header is None:
        return f"[meta]\n{line}\n\n{text}"
    return text[: header.end()] + line + "\n" + text[header.end():]


def venue_plan(src, dst_dir, venue) -> Path:
    """Copy plan TOML `src` into `dst_dir` with `venue` declared (see `declare_venue`);
    for a module that addresses a fixture plan through a path constant rather than
    `fixtures_dir`. The copy keeps `src`'s file name."""
    src, dst_dir = Path(src), Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    dst.write_text(declare_venue(src.read_text(encoding="utf-8"), venue), encoding="utf-8")
    return dst


@pytest.fixture
def venued_fixtures_dir(tmp_path, tmp_path_factory):
    """`fixtures_dir` for a module that submits the shared plan fixtures to a SUBSTANTIVE
    session, which refuses a plan with no absolute venue.

    `fixtures_dir` itself stays pristine: byte-pinned digests and tests that insert their
    own venue into the fixture text depend on it. This one is a per-test copy, outside
    `tmp_path` (so a plan's artifact paths never sit under the test's own tmp dir), in
    which every top-level plan TOML gains `repo_root = <this test's tmp_path>` — the same
    path a test passes to `declare_venue`, so a replan does not change venue between
    plan versions. Subdirectories and non-plan files are linked, not copied: goldens such
    as `pair_bundle_golden/` and the venue-less `grant_plans/` stay byte-identical."""
    import tomllib

    src = Path(__file__).resolve().parent / "fixtures"
    dst = tmp_path_factory.mktemp("venued-fixtures")
    for entry in src.iterdir():
        target = dst / entry.name
        # A stat here is a traced dependency of this shared fixture. Non-TOML
        # entries only need their names to make links, regardless of type.
        if entry.suffix == ".toml" and entry.is_file():
            text = entry.read_text(encoding="utf-8")
            try:
                is_plan = "meta" in tomllib.loads(text)
            except tomllib.TOMLDecodeError:
                is_plan = False
            target.write_text(declare_venue(text, tmp_path) if is_plan else text, encoding="utf-8")
        else:
            target.symlink_to(entry)
    return dst


@pytest.fixture
def config_row(tmp_path, monkeypatch):
    """Opt-in factory: `config_row(key, value)` points `agentctl.config.CONFIG_MD` at a
    temporary copy of the current file (so two pins compose) whose `key` row holds `value` (a full row line when
    `value` starts with `|`; `None` drops the row)."""
    from agentctl import config as agentctl_config

    copies = itertools.count()

    def set_row(key: str, value) -> Path:
        prefix = f"| `{key}` |"
        current = agentctl_config.CONFIG_MD
        lines = [line for line in current.read_text(encoding="utf-8").splitlines() if not line.startswith(prefix)]
        if value is not None:
            lines.append(value if str(value).startswith("|") else f"| `{key}` | `{value}` | test pin |")
        copy = tmp_path / f"config-{next(copies)}.md"
        copy.write_text("\n".join(lines) + "\n", encoding="utf-8")
        monkeypatch.setattr(agentctl_config, "CONFIG_MD", copy)
        return copy

    return set_row


@pytest.fixture
def pairwise_min_edges_1(config_row):
    """Opt-in: pins `review-pairwise-min-edges` to 1, so a suite exercising pair mechanics
    on a small fixture plan keeps reviewing pairwise."""
    return config_row("review-pairwise-min-edges", 1)
