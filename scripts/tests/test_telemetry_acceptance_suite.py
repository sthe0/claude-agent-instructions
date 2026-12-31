"""The `suite` mode of the acceptance command: the telemetry tests of a tree, run fresh and judged by
the nodes the run executed.

A node is executed only by one passed report of each phase, and a report that cannot be read whole
is a defect of it and no result. A test the tree defines and the run did not collect, an audited node
that was not executed, a control the order names that was not executed and a part of a subject that
no test of the tree proves are each refused by name. A run that did not end by itself, a run on a
tree that moved while it went and a collection that differs from pytest's own listing leave missing
evidence, as does a run that was not started because no shared test slot came free or the machine
lacked what the run needs. A tree that is not identified by its commit is not certified.

The pytest runs here are real runs of a private tree under the delivery's own conftest, and they
take the shared test slots of a private directory, so that nothing here queues in the machine's own.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from test_telemetry_acceptance import _parse, _profile, command
from lib import cap_own_tasks as cap
from lib import test_slots
from lib.telemetry import acceptance, acceptance_suite as suite

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
EVERY = ["suite", "--all-telemetry", "--deny-skip", "--offline", "--require-baseline",
         "--require-shared-root-controls", "--verify-executed-nodes"]
TESTS = Path(__file__).resolve().parent  # the delivery's tests: their conftest is the plugin of a private run
FILE = "scripts/tests/test_telemetry_sample.py"
CORE = "scripts/tests/test_core_version_report.py"
GAP = "scripts/tests/test_substrate_adequacy.py"
KEPT = FILE + "::test_privacy_of_a_profile_is_kept"
ISOLATED = FILE + "::test_one_isolated_child_writes_nothing_live"
WORKS = FILE + "::test_automatic_work_reads_the_current_evidence"
TWICE = FILE + "::test_automatic_delivery_runs_twice"
VERSION = CORE + "::test_a_version_is_reported"
INTERVAL = GAP + "::test_an_open_interval_is_unknown"
# The subjects of the private tree, in the form the delivery's table has: a control is named
# by its file's name and its test. None is owed.
PRIVATE = (
    ("permission", "asked", ((Path(KEPT).name, "a private profile"),), ()),
    ("isolation", "asked", ((Path(ISOLATED).name, "an isolated child"),), ()),
    ("automatic work", "asked", ((Path(WORKS).name, "reads the current evidence"),), ()),
    ("independent oracle", "asked", ((Path(TWICE).name, "a parametrized test run for each value"),), ()),
    ("shared roots", "asked", ((Path(VERSION).name, "one root"),), ()),
    ("binding expiry", "asked", ((Path(INTERVAL).name, "an open interval"),), ()),
    ("unknown live intervals", "asked", ((Path(KEPT).name, "named by a second subject"),), ()),
    ("observed meter progress", "asked", ((Path(TWICE).name + "[2]", "one variant by its name"),), ()),
)
SAMPLE = """\
import pytest


def test_privacy_of_a_profile_is_kept():
    pass


def test_one_isolated_child_writes_nothing_live():
    pass


def test_automatic_work_reads_the_current_evidence():
    pass


@pytest.mark.parametrize("value", [1, 2])
def test_automatic_delivery_runs_twice(value):
    assert value in (1, 2)
"""
PER_FILE = {
    FILE: ["test_privacy_of_a_profile_is_kept", "test_one_isolated_child_writes_nothing_live",
           "test_automatic_work_reads_the_current_evidence",
           "test_automatic_delivery_runs_twice[1]", "test_automatic_delivery_runs_twice[2]"],
    CORE: ["test_a_version_is_reported"],
    GAP: ["test_an_open_interval_is_unknown"],
}
MUTANTS = (
    'MUTANTS = [{"name": "one", "file": "scripts/sample.py", "anchor": "VALUE = 1", '
    '"replacement": "VALUE = 2",\n'
    '           "tests": ["' + KEPT + '", "' + TWICE + '"]}]\n')
SLOW = '[[slow]]\nnodes = ["' + TWICE + '[1]"]\nguards = []\ncatalogue_targets = []\n'
NOT_STARTED = "the run was not started: "


def _nodes() -> list:
    return [f"{file}::{name}" for file, names in PER_FILE.items() for name in names]


def _lines(*entries: dict) -> str:
    return "".join(json.dumps(entry) + "\n" for entry in entries)


def _passed(*nodes: str) -> list:
    return ([{"kind": "collected", "nodeid": node} for node in nodes]
            + [{"kind": "report", "nodeid": node, "when": phase, "outcome": "passed"}
               for node in nodes for phase in suite.PHASES])


def _read(entries: list) -> tuple:
    """What the mode's reader makes of a report built here, with every node collected and passed."""
    collected = [entry["nodeid"] for entry in entries if entry["kind"] == "collected"]
    return collected, {node: {"collected": True, **dict.fromkeys(suite.PHASES, "passed")} for node in collected}, []


def _baseline() -> str:
    """A baseline of the nodes of the private tree, in the form of the audited one and hashed as it was."""
    every = [f"{file}::{name}" for file, names in PER_FILE.items() for name in names]
    head = ["# suite-baseline/v1", f"# revision {'0' * 40}", "# run_at_utc 2026-01-01T00:00:00Z",
            "# source a-private-record", f"# source_sha256 {'0' * 64}", f"# ids_sha256 {suite.ids_sha256(every)}",
            f"# files {len(PER_FILE)}", f"# functions {len({suite._stem(node) for node in every})}",
            f"# cases {len(every)}"]
    body = [line for file, names in PER_FILE.items()
            for line in (f"# file {file} cases {len(names)} sha256_sorted_ids "
                         f"{suite.ids_sha256(file + '::' + name for name in names)}", *names)]
    return "\n".join(head + body) + "\n"


def _git(root: Path, *words: str) -> str:
    """One command of git in a repository of the test's own, read with no configuration of this
    machine and no repository named by the environment."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=acceptance test", "-c",
                           "user.email=acceptance@example.invalid", *words],
                          capture_output=True, text=True, check=True, env=env, timeout=60)
    return done.stdout


def _tree(tmp_path: Path, monkeypatch, sample: str = SAMPLE) -> Path:
    """A private tree that holds everything the mode reads: its tests, the two cross-cutting files,
    a slow registry, a mutation control, a baseline of its own and one commit. Its pytest runs
    under the delivery's own conftest, loaded as the plugin it is."""
    root = tmp_path / "tree"
    tests = root / "scripts" / "tests"
    (tests / "telemetry_mutants").mkdir(parents=True)
    (root / "scripts" / suite.BASELINE).parent.mkdir(parents=True)
    (tests / "test_telemetry_sample.py").write_text(sample, encoding="utf-8")
    (tests / Path(CORE).name).write_text("def test_a_version_is_reported():\n    pass\n", encoding="utf-8")
    (tests / Path(GAP).name).write_text("def test_an_open_interval_is_unknown():\n    pass\n", encoding="utf-8")
    (tests / "slow_tests.toml").write_text(SLOW, encoding="utf-8")
    (tests / "telemetry_mutants" / "sample.py").write_text(MUTANTS, encoding="utf-8")
    (root / "scripts" / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "scripts" / suite.BASELINE).write_text(_baseline(), encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "scripts")
    _git(root, "commit", "-q", "-m", "the private tree")
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "slots"))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(TESTS))
    for floor in ("MIN_FREE_MEMORY_GB", "MIN_FREE_DISK_GB"):
        monkeypatch.setattr(suite, floor, 0)  # what the machine has is not what a test stands for
    monkeypatch.setattr(suite, "SCRIPTS", root / "scripts")
    monkeypatch.setattr(suite, "CONTROLS", PRIVATE)
    monkeypatch.setattr(suite, "PYTEST_ARGS", (*suite.PYTEST_ARGS, "--noconftest", "-p", "conftest"))
    return root


def _standing(monkeypatch, report: str, listed: "list | None" = None, inside=None, **run) -> list:
    """In place of the two commands the mode starts: the report is the one given and the listing
    names every node of the report unless others are given. What `run` holds is given to the run
    alone, and `inside` is called while the run's report is written. Returns what the mode gave
    them."""
    given = []

    def stand(files, path, *_, **__):
        given.append((files, Path(path).name))
        run_only = run if Path(path).name == "report.jsonl" else {}
        if Path(path).name == "report.jsonl":
            Path(path).write_text(report, encoding="utf-8")
            if inside is not None:
                inside()
        names = sorted({line["nodeid"] for line in map(json.loads, report.splitlines())} if listed is None
                       else listed)
        return {"exit": 0, "timed_out": False, "seconds": 0.1, "options": [], "timeout_s": 60,
                "ids": names, "count": len(names), "refused": None, **run_only}

    monkeypatch.setattr(suite, "run_suite", stand)
    monkeypatch.setattr(suite, "collect_only", stand)
    return given


def _squatter(directory: Path, name: str = "slot-0") -> subprocess.Popen:
    """A process of the test that holds the one file `name` of a private slot directory and nothing
    else. A slot it holds as the slots module holds one, by a lock of its own on the file; the heavy
    reservation it holds in the product's own way, by the product's own."""
    directory.mkdir(mode=0o700)
    if name == suite.HEAVY_LOCK:
        program = ("import time\n"
                  "from lib.telemetry import acceptance_suite as suite\n"
                  "with suite._alone():\n"
                  "    print('held', flush=True)\n"
                  "    time.sleep(60)\n")
        where = {"cwd": str(TESTS.parent)}
    else:
        program = (f"import fcntl, time\n"
                  f"fd = open({str(directory / name)!r}, 'w')\n"
                  "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(60)\n")
        where = {}
    holder = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, **where)
    assert holder.stdout.readline().strip() == "held"
    holder.stdout.close()  # nothing of the test stays open to be closed by a later test's garbage collector
    return holder


def test_the_audited_baseline_holds_what_its_header_says():
    path = suite.SCRIPTS / suite.BASELINE
    baseline = suite.load_baseline(path)
    header = dict(line[2:].split(" ", 1) for line in path.read_text(encoding="utf-8").splitlines()
                  if line.startswith("# ") and " " in line[2:])
    assert (len(baseline.by_file), len(baseline.ids)) == (int(header["files"]), int(header["cases"])) == (33, 798)
    assert suite.ids_sha256(baseline.ids) == header["ids_sha256"]


@pytest.mark.parametrize("seen, why", [
    pytest.param({"collected": True, "setup": "passed", "call": "passed", "teardown": "passed"}, None,
                 id="each-phase-passed"),
    pytest.param({"collected": True, "setup": "passed", "call": "passed"}, "no teardown report", id="no-teardown"),
    pytest.param({"collected": True, "setup": "passed"}, "no call report and no teardown report", id="call-only"),
    pytest.param({"collected": True, "setup": "passed", "call": "failed", "teardown": "passed"}, "failed in call",
                 id="failed-in-call"),
    pytest.param({"collected": True, "setup": "skipped"}, "skipped in setup", id="skipped-in-setup"),
    pytest.param({"collected": True, "setup": "passed", "call": "passed", "teardown": "failed"},
                 "failed in teardown", id="failed-in-teardown"),
    pytest.param({"setup": "passed", "call": "passed", "teardown": "passed"}, "never collected", id="never-collected"),
])
def test_a_node_is_executed_only_by_one_passed_report_of_each_phase(seen, why):
    assert suite._state(seen) == why


@pytest.mark.parametrize("run, why", [
    pytest.param({"timed_out": True, "exit": None, "timeout_s": 60},
                 "the run did not end within 120 seconds and was ended by the mode", id="ended-by-mode"),
    pytest.param({"timed_out": False, "exit": -15, "timeout_s": 60},
                 "the run was ended by signal 15 and has no result of its own", id="terminated"),
    pytest.param({"timed_out": False, "exit": 124, "timeout_s": 60},
                 "the run was ended by the limit of 60 seconds its command was given", id="ended-by-limit"),
    pytest.param({"timed_out": False, "exit": 137, "timeout_s": 60},
                 "the run was killed and has no result of its own: by the limit of 60 seconds its command "
                 "was given or by the machine", id="killed"),
    pytest.param({"timed_out": False, "exit": 5, "timeout_s": 60}, None, id="ended-by-itself"),
    pytest.param({"timed_out": False, "exit": None, "timeout_s": 60},
                 "the run's exit is not known and it has no result of its own", id="no-exit"),
    pytest.param({"timed_out": False, "exit": 193, "timeout_s": 60,
                  "guard": "the tree used 9.1 processors on average over the last 5 seconds where it may use 8"},
                 "the run was started and the supervisor of its command ended it: the tree used 9.1 "
                 "processors on average over the last 5 seconds where it may use 8", id="ended-by-a-guard"),
    pytest.param({"timed_out": True, "exit": None, "timeout_s": 60, "guard": "the supervisor failed: OSError(5)"},
                 "the run was started and the supervisor of its command ended it: the supervisor failed: OSError(5)",
                 id="ended-by-the-supervisor-before-its-limit"),
])
def test_a_run_that_did_not_end_by_itself_has_no_result(run, why):
    assert suite._unfinished(run) == why


@pytest.mark.parametrize("change, where", [
    (lambda text: text.replace("test_one_isolated_child_writes_nothing_live\n", "", 1), "the ids of"),
    (lambda text: text.replace("test_one_isolated_child_writes_nothing_live\n", "test_renamed\n", 1),
     "the ids of"),
    (lambda text: text.replace("# cases 7", "# cases 6", 1), "its file or case count"),
    (lambda text: text.replace("# functions 6", "# functions 5", 1), "its function count"),
])
def test_a_baseline_that_differs_from_its_own_record_is_refused_at_the_place(tmp_path, change, where):
    path = tmp_path / "baseline.txt"
    path.write_text(change(_baseline()), encoding="utf-8")
    with pytest.raises(acceptance.ContractError, match=where):
        suite.load_baseline(path)


@pytest.mark.parametrize("text, defect", [
    pytest.param("{torn\n", "not one JSON object", id="torn"),
    pytest.param("[1, 2]\n", "not an object", id="not-an-object"),
    pytest.param('{"kind": "collected", "nodeid": "%s", "nodeid": "%s"}\n' % (KEPT, KEPT), "given twice",
                 id="key-given-twice"),
    pytest.param(lambda: _lines({"kind": "collected", "nodeid": KEPT}, {"kind": "collected", "nodeid": KEPT}),
                 "collected twice", id="collected-twice"),
    pytest.param(lambda: _lines({"kind": "collect", "nodeid": KEPT}), "neither a collection nor a report of one node",
                 id="neither"),
    pytest.param(lambda: _lines(*_passed(KEPT), {"kind": "report", "nodeid": KEPT, "when": "collect",
                                                 "outcome": "passed"}),
                 "a phase or an outcome the reader does not know", id="unknown-phase"),
    pytest.param(lambda: _lines(*_passed(KEPT), {"kind": "report", "nodeid": KEPT, "when": "call", "outcome": "done"}),
                 "a phase or an outcome the reader does not know", id="unknown-outcome"),
    pytest.param(lambda: _lines(*_passed(KEPT), {"kind": "report", "nodeid": KEPT, "when": "call", "outcome": "passed"}),
                 "call reported twice", id="call-twice"),
    pytest.param(lambda: _lines({"kind": "report", "nodeid": KEPT, "when": "call", "outcome": "passed"}, *_passed(KEPT)),
                 "reported for a node the run never collected", id="never-collected"),
    (lambda: _lines({"kind": "report", "nodeid": KEPT, "when": "call", "outcome": "passed"}, *_passed(KEPT)),
     "reported for a node the run never collected"),
    pytest.param(lambda: _lines(*_passed(KEPT), {"kind": "report", "nodeid": KEPT, "when": "setup",
                                                "outcome": "passed"}),
                 "setup reported twice", id="setup-twice"),
    pytest.param(lambda: _lines(*_passed(KEPT)[:1], {"kind": "report", "nodeid": KEPT, "when": "teardown",
                                                    "outcome": "passed"},
                               {"kind": "report", "nodeid": KEPT, "when": "setup", "outcome": "passed"}),
                 "setup reported after teardown", id="setup-after-teardown"),
    pytest.param(lambda: _lines({"kind": "collected", "nodeid": KEPT, "outcome": "passed"}), "the keys", id="keys"),
])
def test_a_report_that_cannot_be_read_whole_is_a_defect_and_no_result(tmp_path, text, defect):
    path = tmp_path / "report.jsonl"
    path.write_text(text() if callable(text) else text, encoding="utf-8")
    collected, phases, defects = suite.read_report(path)
    assert any(defect in found for found in defects), defects
    # The judge keeps every defect of the reader and adds its own behind them: nothing of a report
    # that holds one is read as an executed node.
    judged = suite.judge((collected, phases, defects), {KEPT: FILE}, None)
    assert judged.defects[:len(defects)] == defects and judged.executed == frozenset()


def test_what_the_run_collected_is_judged_against_the_tree_and_the_baseline(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    nodes = _nodes()
    expected = {suite._stem(node): FILE for node in nodes}
    assert suite.judge(_read(_passed(*nodes)), expected, None).rejected == []
    short = _read(_passed(*nodes[1:]))
    assert suite.judge(short, expected, None).rejected == [
        f"{suite._stem(nodes[0])} is defined by the tree and was not collected"]
    foreign = _read((*_passed(*nodes), {"kind": "collected", "nodeid": FILE + "::test_not_defined"}))
    assert suite.judge(foreign, expected, None).rejected == [
        f"the run collected {FILE}::test_not_defined, which the files do not define"]
    baseline = suite.load_baseline(root / "scripts" / suite.BASELINE)
    assert suite.judge(short, expected, baseline).rejected == [
        f"{suite._stem(nodes[0])} is defined by the tree and was not collected",
        f"an audited node was not executed: {nodes[0]}"]
    (root / CORE).unlink()
    assert suite.judge(_read(_passed(*nodes)), expected, baseline).rejected == [
        f"the audited file {CORE} is gone from the tree"]
    assert suite.judge(_read([]), expected, None).defects == ["the report holds no collected node"]


def test_a_subject_is_met_by_its_named_tests_and_refused_for_a_control_not_run_or_a_part_owed():
    executed = frozenset(_nodes())
    defined = {suite._stem(node) for node in _nodes()}
    for subject in PRIVATE:
        assert suite.subject_findings(subject, executed, defined) == (
            [], [f"scripts/tests/{name}" for name, _ in subject[2]], [])
    assert suite.subject_findings(PRIVATE[0], frozenset(), defined) == (
        [f"the control {KEPT} of the subject permission was not executed"], [], [])
    variant = ("permission", "asked", ((Path(KEPT).name, "kept"), (Path(TWICE).name + "[9]", "a variant the "
                                                                   "tree does not hold")), ())
    assert suite.subject_findings(variant, executed, defined)[:2] == (
        [f"the control {TWICE}[9] of the subject permission was not executed"], [KEPT])
    renamed = ("permission", "asked", ((Path(KEPT).name.replace("is_kept", "is_lost"), "kept"),), ())
    assert suite.subject_findings(renamed, executed, defined)[:2] == (
        ["the control " + KEPT.replace("is_kept", "is_lost") + " of the subject permission is not defined by the tree"],
        [])
    owed = ("permission", "asked", (), ("two bound roots on one epoch",))
    assert suite.subject_findings(owed, executed, defined) == (
        ["the subject permission is owed: two bound roots on one epoch"], [],
        ["two bound roots on one epoch"])


def test_a_name_with_a_parameter_is_executed_only_by_that_node_and_a_bare_name_by_its_function(
        tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    executed = frozenset(_nodes())
    assert suite._uncovered([KEPT, TWICE, TWICE + "[2]"], executed) == []
    assert suite._uncovered([TWICE + "[3]"], executed) == [TWICE + "[3]"]
    mutant = {"name": "one", "file": "scripts/sample.py", "anchor": "VALUE = 1", "tests": [KEPT, TWICE]}
    assert suite.mutation_findings([mutant], executed, root) == ([], 1)
    assert suite.mutation_findings([{**mutant, "tests": [TWICE + "[3]"]}], executed, root) == (
        [f"the mutation control one names {TWICE}[3], which the run did not execute"], 0)
    twice = suite.mutation_findings([{**mutant, "file": FILE, "anchor": "test_"}], executed, root)[0]
    assert twice == [f"the mutation control one has an anchor that occurs {SAMPLE.count('test_')} times in {FILE}"]


def test_the_collection_of_the_report_is_held_against_pytest_s_own_listing():
    nodes = _nodes()
    listing = {"exit": 0, "timed_out": False, "timeout_s": 600, "ids": nodes, "count": len(nodes)}
    assert suite.collection_gap(listing, nodes) == []
    assert suite.collection_gap(listing, nodes[1:]) == [
        "the collection of the report differs from pytest's own listing of the same files: "
        f"1 listed and not in the report ({nodes[0]}) and 0 in the report and not listed ()"]
    extra = suite.collection_gap(listing, [*nodes, KEPT + "_false"])[0]
    assert "0 listed and not in the report () and 1 in the report and not listed (" + KEPT + "_false)" in extra
    assert suite.listing_defects(listing) == []
    assert suite.listing_defects({**listing, "timed_out": True}) == [
        "pytest's own listing of the collection did not end within 660 seconds"]
    assert suite.listing_defects({**listing, "exit": 3}) == [
        "pytest's own listing of the collection ended with exit 3"]
    ended = {**listing, "exit": 193, "guard": "the tree wrote 33 GiB to the storage where it may write 32 GiB"}
    assert suite.listing_defects(ended) == [  # started, and ended by no limit of its own
        "pytest's own listing of the collection was started and the supervisor of its command ended it: "
        "the tree wrote 33 GiB to the storage where it may write 32 GiB"]
    assert suite.listing_defects({**listing, "count": 8}) == [
        "pytest's own listing cannot be read as one list: it counts 8 and prints 7 node ids"]


def test_a_tree_that_moved_while_the_run_went_is_named():
    same = {"head": "a", "tree": "b", "identified": True, "changes": []}
    assert suite._moved(same, dict(same)) is None
    assert suite._moved(same, {**same, "head": "c"}) == "the tree stands at another commit than when the run started"
    after = {**same, "identified": False, "changes": ["an untracked path under scripts/: scripts/later.py"]}
    assert suite._moved(same, after) == (
        "the tree is no longer identified by its commit: ['an untracked path under scripts/: scripts/later.py']")


def test_no_command_of_the_mode_is_given_addopts_a_session_or_the_report_of_another_run(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-coordinator")
    monkeypatch.setenv("CORE_TEST_REPORT", str(tmp_path / "report of another run.jsonl"))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    seen = []

    def popen(argv, **kwargs):
        seen.append((argv, kwargs["env"], kwargs["pass_fds"]))
        raise OSError("no process is started by this test")

    monkeypatch.setattr(suite.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        suite.run_suite([FILE], tmp_path / "report.jsonl", tmp_path / "log", deny_skip=True, timeout_s=5)
    with pytest.raises(OSError):
        suite.collect_only([FILE], tmp_path / "collect", timeout_s=5)
    (run_argv, run_env, run_fds), (list_argv, list_env, _) = seen
    assert run_env.pop("CORE_TEST_REPORT") == str(tmp_path / "report.jsonl")
    for env in (run_env, list_env):
        assert not {name for name in env if name.startswith("PYTEST_")}
        assert "CORE_TEST_REPORT" not in env and "CLAUDE_CODE_SESSION_ID" not in env
    for argv in (run_argv, list_argv):
        cut = argv.index("--")
        asked, tail = argv[:cut], argv[cut + 1:]
        # The floors of the admission stay floors while the command runs; the bounds stand well above
        # what a whole run was measured to take: 3.8 processors, 8 MiB read and 6.3 GiB written.
        assert asked == [str(suite.CAP_RUN), "--own-tasks", "512", "--timeout", "5", "--min-free-memory-gb", "8.0",
                         "--min-free-disk-gb", "10", "--guard-dir", tempfile.gettempdir(), "--cpu-cores", "8",
                         "--max-read-gb", "8", "--max-written-gb", "32"]
        assert tail[:3] == [sys.executable, "-m", "pytest"]
    assert run_argv[-len(suite.PYTEST_ARGS) - 3:] == [*suite.PYTEST_ARGS, "--run-slow", "--telemetry-no-skip", FILE]
    assert list_argv[-len(suite.PYTEST_ARGS) - 3:] == [*suite.PYTEST_ARGS, "--run-slow", "--collect-only", FILE]
    assert run_fds == () and test_slots.HELD_ENV not in run_env  # nothing is held here, so nothing is named
    taken = test_slots.Holder(2, test_slots.ACQUIRED, 0.0, 0.0)
    assert suite._env(None, taken)[test_slots.HELD_ENV] == "2"  # a pytest a test starts inherits the slot


MEASURE = ("cap-run.sh: own-tasks: the tree used up to 3.8 processors on average and 1397.2 processor seconds; "
           "its processes seen together had at most 8 MiB read from the storage and 6.3 GiB written to it; "
           "0 reading(s) of what a process moved failed and 0 of the floors")
NESTED_REFUSAL = "cap_own_tasks: a guard's size must be a number; nothing is started"


@pytest.mark.parametrize("why", ["--own-tasks unsupported away from Linux", "--own-tasks needs python3",
                                 "--own-tasks needs resource.prlimit"])
def test_the_line_by_which_cap_run_itself_refuses_a_command_is_read_as_a_refusal(why):
    """cap-run.sh refuses a command that asked for guards where the supervisor behind it cannot run,
    in one line that ends by saying that nothing is started."""
    said = f"cap-run.sh: {why}; the guards asked for need that supervisor, so nothing is started"
    assert suite._refused_by_supervisor(2, [said]) == said


@pytest.mark.parametrize("code, lines, refused", [
    pytest.param(2, [NESTED_REFUSAL], NESTED_REFUSAL, id="the-supervisor-refused"),
    pytest.param(2, ["cap_own_tasks: unexpected argument 'none'; nothing is started"],
                 "cap_own_tasks: unexpected argument 'none'; nothing is started", id="an-argument-it-does-not-read"),
    # A command that was started and ended with the code of a refusal: it is never one that was not started.
    pytest.param(2, [MEASURE], None, id="a-tree-that-ended-in-silence"),
    pytest.param(2, ["scripts/tests/test_x.py:4 KeyboardInterrupt", MEASURE], None, id="a-tree-with-its-own-line"),
    pytest.param(2, [MEASURE, NESTED_REFUSAL], None, id="a-nested-launch-refused-after-the-measure"),
    pytest.param(2, [NESTED_REFUSAL, MEASURE], None, id="a-nested-launch-refused-before-the-measure"),
    pytest.param(2, [MEASURE, "a line of the run's own"], None, id="the-run-wrote-last"),
    pytest.param(2, [], None, id="nothing-written"),
    pytest.param(2, ["", "  "], None, id="blank-lines-alone"),
    pytest.param(2, ["a line of the run's own, saying: nothing is started"], None,
                 id="a-line-of-the-run-that-ends-as-a-refusal"),
    pytest.param(0, [NESTED_REFUSAL], None, id="not-the-code-of-a-refusal"),
    pytest.param(None, [NESTED_REFUSAL], None, id="no-exit"),
])
def test_only_a_log_that_is_one_line_saying_nothing_was_started_is_read_as_a_refusal(code, lines, refused):
    """The line of what a tree took is written when a started tree ends, whatever its exit: it says
    that the tree was started, and so does any line of the tree's own or of a launch nested in it."""
    assert suite._refused_by_supervisor(code, lines) == refused


def test_a_command_that_the_real_supervisor_refuses_before_its_start_is_a_run_that_was_not_started(
        tmp_path, monkeypatch, capsys,
):
    """The real supervisor refuses a guard that is no size before it starts anything. The mode reads
    the listing as a command that was not started, prints one report that says so, and runs nothing;
    whoever runs the mode reads that report as a run to be made again."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    monkeypatch.setattr(suite, "RUN_CPU_CORES", "none")
    listing = suite.collect_only([FILE], tmp_path / "collect", timeout_s=5)
    said = "cap_own_tasks: a guard's size must be a number; nothing is started"
    assert (listing["exit"], listing["guard"], listing["refused"]) == (2, None, said), listing
    assert (tmp_path / "collect").read_text(encoding="utf-8").splitlines() == [said]  # the whole of the log
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    monkeypatch.setattr(suite, "collect_only", lambda *_, **__: listing)
    code, report = command.run(_parse(EVERY))
    assert (code, given) == (MISSING, []), report  # the run's command was given to no process
    assert report["diagnostic"] == NOT_STARTED + said
    assert command.main(EVERY) == MISSING
    assert suite.not_started_reason(MISSING, capsys.readouterr().out) == said


def test_a_command_that_cap_run_itself_refuses_before_its_start_is_a_run_that_was_not_started(
        tmp_path, monkeypatch,
):
    """Where the supervisor behind cap-run.sh cannot run, cap-run.sh itself refuses a command that
    asked for guards, before it starts it, in one line of its own. The listing the mode reads from
    such a command is one that was not started."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "python3").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (fake / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    listing = suite.collect_only([FILE], tmp_path / "collect", timeout_s=5)
    said = ("cap-run.sh: --own-tasks needs resource.prlimit; the guards asked for need that supervisor, "
            "so nothing is started")
    assert (listing["exit"], listing["refused"]) == (2, said), listing
    assert (tmp_path / "collect").read_text(encoding="utf-8").splitlines() == [said]


@pytest.mark.parametrize("listing, diagnostic", [
    pytest.param({"exit": 2}, "pytest's own listing of the collection ended with exit 2", id="ended-in-silence"),
    pytest.param({"exit": cap.GUARD_EXIT, "guard": "the tree wrote 33 GiB to the storage where it may write 32 GiB"},
                 "pytest's own listing of the collection was started and the supervisor of its command "
                 "ended it: the tree wrote 33 GiB to the storage where it may write 32 GiB",
                 id="ended-by-a-guard"),
])
def test_a_listing_that_was_started_however_it_ended_is_no_run_that_was_not_started(tmp_path, monkeypatch,
                                                                                    listing, diagnostic):
    """The report of a listing that was started holds no mark of a run that was not started, whatever
    its exit, so the mode is run no second time on its account; and no run is made after it."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    given = _standing(monkeypatch, "")
    monkeypatch.setattr(suite, "collect_only",
                        lambda *_, **__: {"timed_out": False, "timeout_s": 600, "ids": [], "count": 0, **listing})
    code, report = command.run(_parse(EVERY))
    assert (code, given) == (MISSING, []), report
    assert report["diagnostic"] == diagnostic
    assert "not_started" not in report


def test_a_listing_that_the_real_supervisor_ends_for_a_guard_is_read_as_started_and_ended(tmp_path, monkeypatch):
    """The real supervisor of a command ends a tree that stays short of the memory the run needs,
    and says why. The listing it ended was started: it is not a fault of the collection and not a
    command that was never started."""
    _profile(tmp_path, monkeypatch)
    root = _tree(tmp_path, monkeypatch)
    (root / FILE).write_text("import time\n\ntime.sleep(12)\n\n\ndef test_waits_at_import():\n    pass\n",
                             encoding="utf-8")
    monkeypatch.setattr(suite, "MIN_FREE_MEMORY_GB", 10**5)
    listing = suite.collect_only([FILE], tmp_path / "collect", timeout_s=60)
    assert (listing["exit"], listing["timed_out"], listing["seconds"] < 10) == (cap.GUARD_EXIT, False, True), listing
    assert listing["guard"].endswith("of memory is free where the run needs 100000 GiB"), listing
    assert listing["refused"] is None  # the log holds the lines of a tree that was started
    assert suite.listing_defects(listing) == [  # and no fault of the collection is read from it
        "pytest's own listing of the collection was started and the supervisor of its command ended it: "
        f"{listing['guard']}"]
    assert cap.GUARD_PREFIX in (tmp_path / "collect").read_text(encoding="utf-8")


@pytest.mark.parametrize("code, written, guard", [
    pytest.param(cap.GUARD_EXIT, "cap-run.sh: guard: the tree wrote 33 GiB to the storage where it may write 32 GiB\n",
                 "the tree wrote 33 GiB to the storage where it may write 32 GiB", id="said-by-the-supervisor"),
    pytest.param(cap.GUARD_EXIT, "cap-run.sh: guard: the tree wrote 33 GiB to the storage where it may write 32 GiB\n"
                                 "a line the run wrote after it\n",
                 "the tree wrote 33 GiB to the storage where it may write 32 GiB", id="said-before-the-run-wrote-more"),
    pytest.param(cap.GUARD_EXIT, "", "the supervisor ended the tree and said no more than its exit",
                 id="said-by-no-line"),
    pytest.param(1, "cap-run.sh: guard: a line of the run's own\n", None, id="a-line-of-the-run-with-another-exit"),
])
def test_why_a_guard_ended_a_command_is_read_from_its_own_line_with_its_own_exit(tmp_path, monkeypatch, code,
                                                                                 written, guard):
    def start(argv, env, log, timeout_s, fds=()):
        Path(log).write_text(written, encoding="utf-8")
        return code, False, 1.0

    monkeypatch.setattr(suite, "_start", start)
    run = suite.run_suite([FILE], tmp_path / "report.jsonl", tmp_path / "log", deny_skip=True, timeout_s=5)
    assert (run["exit"], run["guard"]) == (code, guard)


@pytest.mark.parametrize("started_under", [None, "3"], ids=["own-slot", "started-under-slots"])
def test_each_command_of_the_mode_is_given_the_slot_and_the_reservation(tmp_path, monkeypatch, started_under):
    """Both descriptors reach both commands of the mode, by what they are open on: with a slot the
    mode took itself and with three it was started under, where it takes none and the reservation
    alone is its own."""
    slots = tmp_path / "slots"
    monkeypatch.setenv(test_slots.DIR_ENV, str(slots))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    if started_under:
        monkeypatch.setenv(test_slots.HELD_ENV, started_under)
    seen = []

    def popen(argv, **kwargs):
        held = kwargs["env"].get(test_slots.HELD_ENV)
        opened = sorted(Path(os.readlink(f"/proc/self/fd/{fd}")).name for fd in kwargs["pass_fds"])
        seen.append((held, opened))
        raise OSError("no process is started by this test")

    monkeypatch.setattr(suite.subprocess, "Popen", popen)
    with pytest.raises(OSError), suite.heavy_operation() as admitted:
        suite.run_suite([FILE], tmp_path / "report.jsonl", tmp_path / "log", deny_skip=True, timeout_s=5,
                        admitted=admitted)
    with pytest.raises(OSError), suite.heavy_operation() as admitted:
        suite.collect_only([FILE], tmp_path / "collect", timeout_s=5, admitted=admitted)
    opened = sorted([suite.HEAVY_LOCK] if started_under else ["slot-0", suite.HEAVY_LOCK])
    assert seen == [("3" if started_under else "1", opened)] * 2
    assert test_slots.held(slots) == []


def test_the_report_of_another_run_reaches_no_command_of_the_mode(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    sentinel = tmp_path / "report of another run.jsonl"
    sentinel.write_text('{"kind": "collected", "nodeid": "a node of another run"}\n', encoding="utf-8")
    monkeypatch.setenv("CORE_TEST_REPORT", str(sentinel))
    code, report = command.run(_parse(EVERY))
    assert (code, report["diagnostic"]) == (PROVED, None), report
    assert sentinel.read_text(encoding="utf-8") == '{"kind": "collected", "nodeid": "a node of another run"}\n'


def test_without_all_telemetry_the_run_takes_the_audited_files_alone(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    (root / "scripts" / "tests" / "test_telemetry_later.py").write_text("def test_later():\n    pass\n", encoding="utf-8")
    baseline = suite.load_baseline(root / "scripts" / suite.BASELINE)
    assert suite.suite_files(baseline, False) == [FILE, CORE, GAP]
    assert "scripts/tests/test_telemetry_later.py" in suite.suite_files(baseline, True)


def test_the_mode_takes_one_shared_slot_and_gives_it_back(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    code, report = command.run(_parse(EVERY))
    assert code == PROVED and report["diagnostic"] is None, report
    assert report["slots"] == {"source": test_slots.ACQUIRED, "count": 1, "wait_s": 0.0}
    assert test_slots.held(tmp_path / "slots") == []


def test_a_mode_started_under_slots_holds_them_and_takes_no_second_one(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    monkeypatch.setenv(test_slots.HELD_ENV, "3")
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    code, report = command.run(_parse(EVERY))
    assert (code, len(given)) == (PROVED, 2), report
    assert report["slots"] == {"source": test_slots.INHERITED, "count": 3, "wait_s": 0.0}
    assert test_slots.held(tmp_path / "slots") == []  # the three it was started under are its ancestor's
    assert [path.name for path in (tmp_path / "slots").iterdir()] == [suite.HEAVY_LOCK]  # and no slot is its own


def test_a_second_competitor_whose_slot_is_taken_is_not_started_and_takes_nothing(tmp_path, monkeypatch, capsys):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    slots = tmp_path / "slots"
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))
    monkeypatch.setattr(suite, "SLOT_WAIT_S", 1)
    given = _standing(monkeypatch, "")
    squatter = _squatter(slots)
    try:
        code, report = command.run(_parse(EVERY))
        assert (code, given) == (MISSING, []), report
        assert report["diagnostic"] == NOT_STARTED + f"no test slots came free within 1 s (held by pid {squatter.pid})"
        assert len(test_slots.held(slots)) == 1  # the first competitor keeps its own slot
        assert capsys.readouterr().err.splitlines() == [
            f"test slots: waiting for 1 of 1 in {slots} (1 held by pid {squatter.pid})"]  # said as the wait began
    finally:
        squatter.kill()
        squatter.wait(timeout=30)
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    code, report = command.run(_parse(EVERY))
    assert (code, len(given)) == (PROVED, 2), report  # the slot came free and was taken, then given back
    assert report["slots"] == {"source": test_slots.ACQUIRED, "count": 1, "wait_s": 0.0}
    assert test_slots.held(slots) == []


def test_what_the_mode_prints_when_it_was_not_started_is_one_report_and_its_reader_reads_it(
    tmp_path, monkeypatch, capsys,
):
    """A command that was not started is known to whoever runs it by its exit code and its whole
    output. The reader of that reads what `main` prints for a run that was not started; a run
    that was started, by whatever it ended, prints no such report and is never read as one that
    was not."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    slots = tmp_path / "slots"
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))
    monkeypatch.setattr(suite, "SLOT_WAIT_S", 1)
    _standing(monkeypatch, "")
    squatter = _squatter(slots)
    try:
        assert command.main(EVERY) == MISSING
        assert suite.not_started_reason(MISSING, capsys.readouterr().out) == (
            f"no test slots came free within 1 s (held by pid {squatter.pid})")
    finally:
        squatter.kill()
        squatter.wait(timeout=30)
    code = command.main(EVERY)  # started this time, and it proved nothing of the tree
    out = capsys.readouterr().out
    assert (code, "not_started" in json.loads(out)) == (MISSING, False)
    assert suite.not_started_reason(code, out) is None


REPORT = json.dumps({"ok": False, "not_started": "the test slots were taken"})


@pytest.mark.parametrize("code, out, why", [
    pytest.param(MISSING, REPORT, "the test slots were taken", id="the-report-of-the-run-itself"),
    pytest.param(REJECTED, REPORT, None, id="a-failure-that-prints-the-mark"),
    pytest.param(0, REPORT, None, id="a-pass-that-prints-the-mark"),
    pytest.param(MISSING, "a line of the run\n" + REPORT, None, id="a-line-before-the-report"),
    pytest.param(MISSING, REPORT + "\n" + REPORT, None, id="two-reports"),
    pytest.param(MISSING, json.dumps({"ok": False, "results": [{"not_started": "a part says so"}]}),
                 None, id="a-mark-inside-the-report"),
    pytest.param(MISSING, json.dumps({"ok": False, "not_started": ""}), None, id="an-empty-mark"),
    pytest.param(MISSING, json.dumps({"ok": False, "not_started": 5}), None, id="a-mark-that-is-no-text"),
    pytest.param(MISSING, json.dumps(["not started"]), None, id="not-an-object"),
    pytest.param(MISSING, "not a report", None, id="not-a-report"),
])
def test_a_run_is_read_as_not_started_only_from_its_own_whole_report(code, out, why):
    assert suite.not_started_reason(code, out) == why


def test_two_heavy_operations_admitted_at_once_enter_one_after_the_other(tmp_path, monkeypatch):
    """Two operations that ask for admission while a second shared test slot is free: the
    reservation alone keeps the second out while the first runs, and it is admitted once the
    first has left."""
    slots = tmp_path / "slots"
    _two_free_slots(monkeypatch, slots)
    events = []
    lock = threading.Lock()
    inside = threading.Event()

    def attempt():
        try:
            with suite.heavy_operation():
                with lock:
                    events.append("entered")
                inside.set()
                time.sleep(0.2)
        except suite.UNAVAILABLE as refused:
            with lock:
                events.append(type(refused).__name__)

    first = threading.Thread(target=attempt)
    first.start()
    assert inside.wait(30)
    attempt()
    first.join(timeout=30)
    assert events == ["entered", "HeavyBusy"]
    attempt()
    assert events[-1] == "entered" and test_slots.held(slots) == []


@pytest.mark.parametrize("inherited", [False, True], ids=["own-slot", "inherited-slot"])
@pytest.mark.parametrize("refusal", ["a-link", "another-user"])
def test_a_slot_directory_that_is_not_this_users_own_refuses_the_mode_before_anything_is_taken(
        tmp_path, monkeypatch, refusal, inherited):
    """The heavy reservation is made in the directory of the shared test slots only where the slot
    library would take a slot in it: a directory that is a link, or another user's, is refused as
    the library refuses it, and before the mode reads it: the acquisition of the library reads a
    directory before it refuses it. A run started under slots it inherited comes to the same
    refusal, though its acquisition takes none and so checks nothing. Nothing is read or made in the
    directory, no command is started and no slot is held."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    where, owner = tmp_path / "slots", os.getuid()
    if refusal == "a-link":
        real = tmp_path / "real"
        real.mkdir(mode=0o700)
        where.symlink_to(real)
    else:
        where.mkdir(mode=0o700)
        owner += 1
    monkeypatch.setenv(test_slots.DIR_ENV, str(where))
    if inherited:
        monkeypatch.setenv(test_slots.HELD_ENV, "3")
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    read = []
    scandir = os.scandir

    def counting(path=".", *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == str(where):
            read.append(path)
        return scandir(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        if refusal == "another-user":
            patched.setattr(test_slots.os, "getuid", lambda: owner)  # the directory is another user's
        patched.setattr(os, "scandir", counting)
        code, report = command.run(_parse(EVERY))
    assert (code, given) == (MISSING, []), report
    assert report["diagnostic"] == NOT_STARTED + f"slot directory {where} is not a directory owned by uid {owner}"
    assert read == []  # not read before it was refused: the acquisition of the library looks in it for held slots
    assert test_slots.held(where) == []
    assert [path.name for path in where.iterdir()] == []  # nothing was made in the directory the mode refused


@pytest.mark.parametrize("inherited", [False, True], ids=["own-slot", "inherited-slot"])
def test_a_slot_directory_that_became_a_link_while_a_slot_was_taken_refuses_the_reservation(
        tmp_path, monkeypatch, inherited):
    """The directory of the slots is looked at again where the heavy reservation is made, after
    the slot was taken or found to be inherited: one that was this user's own at the first look
    and a link at the second is refused there too. The reservation is made neither in the link
    nor in what it points to, no command is started, and a slot of the run's own is given back."""
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    if inherited:
        monkeypatch.setenv(test_slots.HELD_ENV, "3")
    slots, moved = tmp_path / "slots", tmp_path / "moved"
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    acquire, taken = test_slots.acquire, []

    def taken_then_moved(*args, **kwargs):
        held = acquire(*args, **kwargs)
        taken.append(held.count)
        slots.rename(moved)
        slots.symlink_to(real)  # a link by the time the reservation is made in it
        return held

    monkeypatch.setattr(test_slots, "acquire", taken_then_moved)
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    code, report = command.run(_parse(EVERY))
    assert taken == [3 if inherited else 1]
    assert (code, given) == (MISSING, []), report
    assert report["diagnostic"] == (
        NOT_STARTED + f"slot directory {slots} is not a directory owned by uid {os.getuid()}")
    assert list(real.iterdir()) == []  # the reservation is made in neither the link nor what it points to
    assert test_slots.held(moved) == [] and test_slots.held(real) == []  # a slot of the run's own was given back


def test_the_reservation_alone_is_not_made_in_a_slot_directory_that_is_a_link(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "link"))
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(suite.SlotDirectoryRefused, match="is not a directory owned by uid"):
        with suite._alone():
            pass
    assert list(real.iterdir()) == []


def _two_free_slots(monkeypatch, slots: Path) -> None:
    """A private slot directory with two slots and no holder: a slot is free for a second heavy
    operation, so it is the reservation alone that keeps it out."""
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(2, 2, slots))


def test_another_heavy_operation_keeps_the_mode_out_though_a_slot_is_free(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    slots = tmp_path / "slots"
    _two_free_slots(monkeypatch, slots)
    given = _standing(monkeypatch, _lines(*_passed(*_nodes())))
    other = _squatter(slots, suite.HEAVY_LOCK)
    try:
        code, report = command.run(_parse(EVERY))
        assert (code, given) == (MISSING, []), report  # the mode waits for no reservation
        assert report["diagnostic"] == NOT_STARTED + f"another heavy operation is in course (held by pid {other.pid})"
        assert test_slots.held(slots) == []  # and holds no slot once it has answered
    finally:
        other.kill()
        other.wait(timeout=30)
    code, report = command.run(_parse(EVERY))
    assert (code, len(given)) == (PROVED, 2), report  # the reservation came free and was taken, then given back
    assert report["slots"] == {"source": test_slots.ACQUIRED, "count": 1, "wait_s": 0.0}
    assert test_slots.held(slots) == []


def test_while_its_commands_run_the_mode_keeps_the_slot_and_the_reservation(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    slots = tmp_path / "slots"
    _two_free_slots(monkeypatch, slots)
    refused = []

    def second_operation():
        with pytest.raises(suite.HeavyBusy) as second:
            with suite.heavy_operation():  # another heavy operation: the second slot is free for it
                pass
        refused.append((second.value.pid, [pid for _, pid in test_slots.held(slots)]))

    _standing(monkeypatch, _lines(*_passed(*_nodes())), inside=second_operation)
    code, report = command.run(_parse(EVERY))
    assert code == PROVED, report
    assert refused == [(os.getpid(), [os.getpid()])]  # refused while the mode's own slot is kept, the other's given back
    assert test_slots.held(slots) == []


# What a command of the mode is: it prints that it runs, then waits for the file it is given to
# appear, and ends by itself after a minute where nothing appears.
WAITING = ("import os, sys, time\n"
           "print('running', flush=True)\n"
           "deadline = time.time() + 60\n"
           "while not os.path.exists(sys.argv[1]) and time.time() < deadline:\n"
           "    time.sleep(0.02)\n")
# A process in the place of the mode: admitted to the machine, then it starts one command.
ROLE = ("import sys\n"
        "from lib.telemetry import acceptance_suite as suite\n"
        "with suite.heavy_operation() as admitted:\n"
        "    print('admitted', flush=True)\n"
        "    suite._start([sys.executable, '-c', sys.argv[2], sys.argv[3]], suite._env(None, admitted),\n"
        "                 sys.argv[1], 60, admitted.fds)\n")


def _until(what, seconds: float = 30) -> None:
    """Waits for the state `what` tells of; the test fails where a process of it never reaches it."""
    deadline = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < deadline, "a process of the test did not reach the state awaited"
        time.sleep(0.02)


def test_a_command_keeps_the_slot_and_the_reservation_where_the_mode_ends_before_it_does(tmp_path, monkeypatch):
    """The descriptors are the command's while it lives. A mode ended by force while its command
    still runs leaves both to it: a second operation is refused and names that command, and the
    slot and the reservation are had again when the last copy of them is closed."""
    slots = tmp_path / "slots"
    slots.mkdir(mode=0o700)
    log, release = tmp_path / "log", tmp_path / "release"
    monkeypatch.setenv(test_slots.DIR_ENV, str(slots))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    mode = subprocess.Popen([sys.executable, "-c", ROLE, str(log), WAITING, str(release)],
                            cwd=str(TESTS.parent), env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                            stdout=subprocess.PIPE, text=True)
    try:
        assert mode.stdout.readline().strip() == "admitted"
        mode.stdout.close()
        _until(lambda: log.exists() and "running" in log.read_text(encoding="utf-8", errors="replace"))
        mode.kill()  # the command, still running, is left to hold both
        mode.wait(timeout=30)
        [(slot, running)] = test_slots.held(slots)
        assert running != mode.pid  # the slot is the command's now, and not the ended mode's
        with pytest.raises(suite.HeavyBusy) as second:
            with suite.heavy_operation():  # another heavy operation, with a slot free for it
                pass
        assert second.value.pid == running  # refused by the command that keeps the reservation
        assert test_slots.held(slots) == [(slot, running)]  # and the second gave its own slot back
        release.touch()  # the command comes to its end, where the last copy of both is closed
        _until(lambda: test_slots.held(slots) == [])
        with suite.heavy_operation():
            pass
    finally:
        release.touch()  # the command ends, whatever came of the test
        if mode.poll() is None:
            mode.kill()
        mode.wait(timeout=30)
        mode.stdout.close()


@pytest.mark.parametrize("floor, lacked", [
    pytest.param("MIN_FREE_MEMORY_GB", "GiB of memory is available where a run of the whole set needs", id="memory"),
    pytest.param("MIN_FREE_DISK_GB", "GiB of disk is free where a run of the whole set needs", id="disk"),
])
def test_when_the_machine_lacks_what_the_run_needs_the_slot_is_given_back_at_once(
        tmp_path, monkeypatch, floor, lacked):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch)
    monkeypatch.setattr(suite, floor, 10 ** 9)
    given = _standing(monkeypatch, "")
    code, report = command.run(_parse(EVERY))
    assert (code, given) == (MISSING, []), report
    assert report["diagnostic"].startswith(NOT_STARTED) and lacked in report["diagnostic"]
    assert test_slots.held(tmp_path / "slots") == []
    assert suite.resources_busy(tmp_path / "nowhere").startswith("the memory and the disk of the machine cannot be read")


def test_the_mode_runs_the_tree_and_proves_by_the_nodes_it_executed(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(EVERY))
    assert code == PROVED, report
    assert report["diagnostic"] is None and report["reused"] == []
    assert report["nodes"]["collected"] == report["nodes"]["executed"] == len(_nodes())
    assert report["nodes"]["by_file"] == {CORE: 1, FILE: 5, GAP: 1}
    assert [(row["subject"], row["owed"]) for row in report["subjects"]] == [(s[0], []) for s in PRIVATE]
    assert all(row["proved"] for row in report["subjects"])
    assert report["listing"]["count"] == len(_nodes())
    assert report["mutation_controls"] == {"in_the_files_of_the_run": 1, "tests_met_by_their_function": 1}
    assert report["slow_tests_in_the_files"] == 1
    assert report["run"]["options"][-2:] == ["--run-slow", "--telemetry-no-skip"]
    assert _git(root, "status", "--porcelain") == ""


@pytest.mark.parametrize("body", [pytest.param("    pytest.skip('not today')\n", id="skipped"),
                                 pytest.param("    assert False\n", id="failed")])
def test_a_test_that_skips_or_fails_in_a_real_run_is_refused_by_its_node(tmp_path, monkeypatch, body):
    kept = "def test_privacy_of_a_profile_is_kept():\n    pass\n"
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch, sample=SAMPLE.replace(kept, kept.replace("    pass", body), 1))
    code, report = command.run(_parse(EVERY))
    assert (code, report["diagnostic"].startswith(KEPT)) == (REJECTED, True), report


def test_a_run_cut_short_by_its_limit_is_missing_evidence_and_leaves_no_process(tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    _tree(tmp_path, monkeypatch, sample=SAMPLE + "\n\ndef test_hangs():\n    import time\n    time.sleep(120)\n")
    monkeypatch.setattr(suite, "RUN_TIMEOUT_S", 2)
    code, report = command.run(_parse(EVERY))
    assert code == MISSING, report
    assert report["diagnostic"] == "the run was ended by the limit of 2 seconds its command was given"
    left = subprocess.run(["pgrep", "-f", "test_telemetry_sample.py"], capture_output=True, text=True, timeout=30)
    assert left.stdout.strip() == ""
    assert test_slots.held(tmp_path / "slots") == []


def test_the_options_that_make_the_check_are_required_and_no_run_starts_without_them(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    for option in ("--all-telemetry", "--require-baseline", "--verify-executed-nodes"):
        given = _standing(monkeypatch, "")
        code, report = command.run(_parse([word for word in EVERY if word != option]))
        assert (code, given) == (MISSING, []), option
        assert report["diagnostic"].startswith(f"{option} is not given")


def test_a_tree_that_is_not_identified_by_its_commit_is_not_certified_and_no_run_starts(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    (root / "scripts" / "later.py").write_text("LATER = 1\n", encoding="utf-8")
    given = _standing(monkeypatch, "")
    code, report = command.run(_parse(EVERY))
    assert (code, given) == (MISSING, [])
    assert report["diagnostic"] == (
        "the tree is not identified by its commit: ['an untracked path under scripts/: scripts/later.py']")


def test_a_tree_that_moved_while_the_run_read_it_leaves_no_verdict(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    _profile(tmp_path, monkeypatch)
    _standing(monkeypatch, _lines(*_passed(*_nodes())))
    stand = suite.run_suite

    def moving(*args, **kwargs):
        (root / "scripts" / "later.py").write_text("LATER = 1\n", encoding="utf-8")
        return stand(*args, **kwargs)

    monkeypatch.setattr(suite, "run_suite", moving)
    code, report = command.run(_parse(EVERY))
    assert code == MISSING, report
    assert report["diagnostic"] == (
        "the tree is no longer identified by its commit: ['an untracked path under scripts/: scripts/later.py']")


def test_a_part_of_a_subject_that_no_test_proves_refuses_the_run_whatever_else_passed(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    _standing(monkeypatch, _lines(*_passed(*_nodes())))
    owed = (*PRIVATE[0][:3], ("a part no test proves",))
    monkeypatch.setattr(suite, "CONTROLS", (owed, *PRIVATE[1:]))
    code, report = command.run(_parse(EVERY))
    assert (code, report["refused"]) == (REJECTED, ["the subject permission is owed: a part no test proves"]), report
    assert [(row["subject"], row["owed"]) for row in report["subjects"][:2]] == [
        ("permission", ["a part no test proves"]), ("isolation", [])]


def test_a_debt_of_the_last_four_subjects_is_read_only_when_their_controls_are_asked_for(tmp_path, monkeypatch):
    """The first four subjects are read by every run and the four after them only by a run that
    asks for the controls of the shared roots; for both kinds the rule is one: an owed part
    refuses the run."""
    _tree(tmp_path, monkeypatch)
    _standing(monkeypatch, _lines(*_passed(*_nodes())))
    owed = (*PRIVATE[4][:3], ("two bound roots on one epoch",))
    monkeypatch.setattr(suite, "CONTROLS", (*PRIVATE[:4], owed, *PRIVATE[5:]))
    code, report = command.run(_parse([word for word in EVERY if word != "--require-shared-root-controls"]))
    assert (code, [row["subject"] for row in report["subjects"]]) == (
        PROVED, ["permission", "isolation", "automatic work", "independent oracle"]), report
    code, report = command.run(_parse(EVERY))
    assert (code, report["refused"]) == (REJECTED, ["the subject shared roots is owed: two bound roots on one epoch"]), (
        report)


def test_an_exit_of_the_run_that_its_report_does_not_explain_is_no_verdict(tmp_path, monkeypatch):
    _tree(tmp_path, monkeypatch)
    _standing(monkeypatch, _lines(*_passed(*_nodes())), exit=5)
    code, report = command.run(_parse(EVERY))
    assert (code, report["diagnostic"]) == (
        MISSING, "the run ended with exit 5 and its report names no failed or skipped test"), report


def test_every_control_the_table_names_is_defined_by_the_tree_and_every_debt_is_named():
    """The table of the delivery, against the tree of the delivery: a control that names a test the
    tree does not hold would refuse every run, and a subject left without a named test and without
    an owed part would be read as proved by nothing."""
    defined = set(suite.expected_functions(suite.suite_files(suite.load_baseline(suite.SCRIPTS / suite.BASELINE), True)))
    for subject, asked, controls, owed in suite.CONTROLS:
        missing = {f"scripts/tests/{name}" for name, _ in controls} - defined
        assert not missing, (subject, sorted(missing))
        assert controls or owed, subject
        assert len({name for name, _ in controls}) == len(controls), subject
    assert [(subject, len(owed)) for subject, _, _, owed in suite.CONTROLS if owed] == [
        ("automatic work", 1), ("shared roots", 2), ("binding expiry", 2), ("unknown live intervals", 2),
        ("observed meter progress", 1)]
    assert [suite.CONTROLS[i][0] for i in range(suite.ALWAYS_SUBJECTS)] == [
        "permission", "isolation", "automatic work", "independent oracle"]


def test_suite_is_delivered():
    assert "suite" not in command.undelivered()


def _state(pid: int) -> "str | None":
    """The state letter of the process in /proc, or None when there is none. One that ended and
    was not yet waited for by its parent reads as Z and holds nothing of a run."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except OSError:
        return None
    return text[text.rindex(")") + 2:].split(" ", 1)[0]


@pytest.mark.parametrize("reply, soon", [
    pytest.param("pass", True, id="ends-on-request"),
    pytest.param("import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)", False, id="ignores-the-request"),
])
def test_what_a_run_leaves_behind_it_is_ended_with_it(monkeypatch, reply, soon):
    """A run may leave a process of its own behind its command: the whole group of it is ended
    together, at once when it listens to the request to end and by force after the grace
    when it does not. What the parent ignores, its child ignores with it."""
    monkeypatch.setattr(suite, "KILL_GRACE_S", 1)
    child = subprocess.Popen(
        [sys.executable, "-c", reply + "\nimport subprocess, sys, time\n"
         "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']).pid\n"
         "print(g, flush=True)\ntime.sleep(120)"],
        start_new_session=True, stdout=subprocess.PIPE, text=True)
    try:
        grandchild = int(child.stdout.readline())
        child.stdout.close()
        time.sleep(1.5)
        assert (_state(child.pid), _state(grandchild)) == ("S", "S")
        started = time.monotonic()
        suite._end_group(child)
        ended_soon = time.monotonic() - started < 1.0
        assert (_state(child.pid), _state(grandchild) in (None, "Z"), ended_soon) == (None, True, soon)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=30)
