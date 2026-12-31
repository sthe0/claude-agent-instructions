"""The `suite` mode of `telemetry-acceptance.py`: the telemetry tests of a tree, run fresh and judged by node.

The mode starts one serial run of pytest in the tree under test and reads the report that this run
alone wrote into a private directory. No command of the mode is given the report of another run:
the tree's own plugin opens with a truncation the file it is named by. It reads no stored result
and no earlier run, and reuses nothing: the result of another run, a reused result, a cancelled
job or an intention to run cannot stand for this one, so none is read.

What the run executed is read from the report by node identity. A node is executed and passed when
the report holds one passed report of each of setup, call and teardown for it and no other report.
A skipped node is not an executed one. A line that cannot be read, a node collected twice, a report
of a node the run never collected, a phase or an outcome this reader does not know and a second
report of one phase are each a defect of the report: nothing is concluded from a report that holds
one, because a reader that passes over such a line cannot say what the run did.

The nodes that must be executed are read before the run, from the tree and from the audited
baseline, never from the report they are compared with:

- the files: every ``test_*telemetry*.py`` of the tree's tests and the two cross-cutting files
  the order names, or the files of the baseline alone when the new files are not asked for;
- the functions: every test function the files define. The collection of a run is read after its
  own deselection, so it cannot show that a test was left out: each function the files define must
  have a collected node;
- each node of the audited baseline: a file of it that is gone from the tree is refused unless
  ``SUCCESSORS`` names a reviewed successor, and each of its nodes must be executed;
- the slow tests the tree's registry places in the files, and each test a mutation control names
  for a file of the run. A name that carries a parameter is executed only by the node of that
  name; a bare name by the node of its name or, for a parametrized test, by any variant of it;
- the eight subjects the order names for this run, the last four when
  ``--require-shared-root-controls`` is given. No subject is read by a word or by the name of a
  file: each names the tests that prove it. A named test that the tree does not define or the run
  did not execute is a rejection, and a part of a subject that no test of the tree proves is owed.
  The run is refused, and never proved, while a part is owed.

The collection of the report is held against pytest's own listing of the same files, collected
without a filter by a second command of the same tree in the same environment. The tree is read
by test function, and one variant of a parametrized test hides another: a variant that the listing
names and the report holds nothing of would be lost without the comparison. The tree is read
again after the run: a tree that stands at another commit or is no longer identified by its
commit when the run ends cannot be the tree the run read.

Both commands run under one of the machine's shared test slots, which a serial run needs as one
worker does: taken from the common queue for a bounded time, or held already by a mode that was
itself started under slots, which takes no second one. The mode is then, with the portability
stand, admitted as the one heavy operation of the machine: where another such operation is in
course, the slot is given back at once. Once both are had, the machine is asked in a moment
whether it has the memory and the disk such a run needs. When it has not, or when no slot comes
free, the mode reports a run that was not started: that is no evidence and no rejection of the
tree. Each command of the mode is given the slot and the reservation, so both outlive the mode
where a command of it does.

Each command also runs under the supervisor of cap-run.sh, guarded in what it takes of the
machine while it goes on: the floors the mode was admitted under, the disk read where it writes,
and bounds on the processors and on the storage, each standing well above what a whole run was
measured to take. A command that a guard ended was started and has no result of its own. One that
the supervisor refused to start ends with its own line saying so, and only such a line is read as
a refusal: a command that was started, whatever its exit, is never read as one that was not.

``--deny-skip`` gives the run the tree's own option that makes a skipped test fail it; without it
the reading of the report refuses the skipped node just the same. The mode does not run the
mutation controls: that each mutant is killed is the control's own evidence, read in its own run.

The exit is 1 for a test that failed, was skipped or is missing, for a named control that was not
executed and for a part of a subject that is owed; 0 only when every required node was executed
and passed and nothing is owed; and 2 when the report is missing or defective, the command did
not end, the tree is not identified by its commit, the tree changed while the run went or a read
of the tree failed.
"""
from __future__ import annotations

import ast
import contextlib
import dataclasses
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from lib import test_slots
from lib.telemetry import acceptance, acceptance_automatic

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "suite"
# The tree under test is the tree of this checkout: its `scripts/` directory. A test of this module
# points the name at a private tree; the two tools below stay where the checkout holds them.
SCRIPTS = acceptance.SCRIPTS
CAP_RUN = acceptance.SCRIPTS / "cap-run.sh"
CONTROL = acceptance.SCRIPTS / "tests" / "telemetry_mutation_control.py"
SLOW_SELECTION = acceptance.SCRIPTS / "tests" / "slow_selection.py"
PATTERN = "test_*telemetry*.py"
CROSS_CUTTING = ("test_core_version_report.py", "test_substrate_adequacy.py")
BASELINE = "lib/telemetry/fixtures/suite_baseline_f6740e22.txt"
# A file of the audited baseline that this delivery replaced, and the file that replaced it. The
# order allows a successor only when it was reviewed; none was, so the table is empty.
SUCCESSORS: dict = {}
# What the mode cannot certify a run without. The first three options are what the command gives;
# the mode reads each test it judges by node, so it has no weaker reading to fall back to.
UNSAID = {
    "all_telemetry": "a file added to the tree would not be run",
    "require_baseline": "a test removed from the audited files would not be named",
    "verify_executed_nodes": "the mode judges a run by the nodes it executed and cannot certify one it did not read",
}
# What a run must not be given from outside: pytest's own variables (an addopts or a plugin
# changes what the command names), the report of another run and the session of the coordinator
# that started the mode.
DROP_ENV = ("CORE_TEST_REPORT", "CLAUDE_CODE_SESSION_ID")
RUN_TIMEOUT_S = 7200  # config.md: suite-gate-timeout-s
COLLECT_TIMEOUT_S = 600  # the collection alone of the files the run takes
KILL_GRACE_S = 10
OWN_TASKS = 512  # config.md: fanout-cap-extra-tasks
SLOT_WAIT_S = 120  # the longest this mode waits for a shared test slot before it reports none came free
HEAVY_LOCK = "heavy-operation"  # beside the shared slots: the one heavy operation of this machine in course
# What a run of the whole set needs of the machine: the floors other tools of this tree keep.
MIN_FREE_MEMORY_GB = 8.0  # scripts/claude-recover.py starts no session below it
MIN_FREE_DISK_GB = 10  # below it a suite run reads failures that are no fault of the tree
# What a run may take of the machine while it goes on. A whole run was measured once on one machine:
# its highest average over five seconds was 3.8 processors, and it had 6.3 GiB written to the
# storage and 8 MiB read from it. Each bound stands well above that measure.
RUN_CPU_CORES = 8
RUN_MAX_READ_GB = 8
RUN_MAX_WRITTEN_GB = 32
PYTEST_ARGS = ("-q", "-p", "no:cacheprovider", "-p", "no:xdist", "-W", "error", "--tb=short")
RUN_SLOW = "--run-slow"
NO_SKIP = "--telemetry-no-skip"
PHASES = ("setup", "call", "teardown")
OUTCOMES = ("passed", "failed", "skipped")
# (the subject, what the order asks of it, the tests that prove it with what each proves, the parts
# of it that no test of the tree proves yet). A subject is not read by a word or by the name of a
# file: each test is named for what it asserts. A part that is owed refuses the run until a test of
# it is named here and passes, so a run is never proved by tests that merely share a word with it.
CONTROLS = (
    ("permission", "the profile and what the product writes are readable by the owner alone",
     (("test_telemetry_acceptance.py::test_the_privacy_mode_admits_a_private_profile_and_what_the_product_creates",
       "a private profile is admitted together with what the product creates"),
      ("test_telemetry_acceptance.py::test_the_privacy_mode_refuses_a_readable_entry_a_public_directory_and_a_link",
       "a readable entry, a public directory and a link are refused"),
      ("test_telemetry_store.py::test_record_created_owner_only_under_config_root",
       "the record is created for the owner alone, which is its work and not the absence of a reader"),
      ("test_telemetry_portability.py::test_export_file_mode_0600", "an export is written with mode 0600"),
      ("test_telemetry_portability.py::test_the_text_of_any_kind_is_withheld_by_default_and_carried_with_text",
       "the prose of a cause is withheld by default and carried only where text is asked for"),
      ("test_telemetry_portability.py::test_an_unavailable_opening_keeps_the_omission_withheld",
       "an omission whose opening cannot be had stays withheld")),
     ()),
    ("isolation", "a run of the command and the tests of it write nothing live",
     (("test_telemetry_acceptance.py::test_inside_a_run_the_record_and_spool_resolve_to_a_private_directory",
       "inside a run the record and the spool resolve to a private directory"),
      ("test_telemetry_acceptance.py::test_a_child_that_would_start_without_the_private_paths_does_not_start",
       "a child that would start without the private paths does not start"),
      ("test_telemetry_live_shape.py::test_isolation_tests_write_no_live_engine_state",
       "the isolation tests write no live engine state"),
      ("test_telemetry_shared_store.py::test_test_run_without_isolation_writes_no_live_row",
       "a test run without isolation writes no live row"),
      ("test_telemetry_shared_store.py::test_test_run_writes_no_live_judge_line",
       "a test run writes no live judge line"),
      ("test_telemetry_hook_isolation.py::test_no_hook_entry_point_imports_sqlite3_or_the_writer",
       "no hook entry point imports the record or the writer")),
     ()),
    ("automatic work", "the automatic consumer runs only where it is asked to and takes nothing twice",
     (("test_telemetry_acceptance_automatic.py::test_an_attempt_on_the_working_telemetry_fails_the_run_as_a_whole",
       "an attempt on the working telemetry fails the run as a whole"),
      ("test_telemetry_acceptance_automatic.py::test_a_run_that_enables_no_family_is_no_success",
       "a run that enables no family is no success"),
      ("test_telemetry_acceptance_automatic.py::test_a_fault_no_enabled_family_owns_is_unknown",
       "a fault that no enabled family owns is unknown and not a success"),
      ("test_telemetry_acceptance_automatic.py::test_a_proof_on_a_tree_that_is_not_identified_is_missing_evidence",
       "a proof on a tree not identified by its commit is missing evidence"),
      ("test_telemetry_acceptance_automatic.py::test_a_tree_that_moved_while_the_run_read_it_leaves_no_verdict",
       "a tree that moved while the run read it leaves no verdict"),
      ("test_telemetry_meter_worker.py::test_synthetic_environment_cannot_enable_real_work",
       "a synthetic environment cannot enable real work"),
      ("test_telemetry_importer.py::test_second_import_adds_no_row", "a second import adds no row"),
      ("test_telemetry_importer.py::test_undelivered_spool_of_ended_session_imported",
       "the undelivered spool of an ended session is imported")),
     ("the work of the bounded owner itself, which delivers the archive of its profile incrementally: "
      "no test of the tree names it before the implementation of stage 47",)),
    ("independent oracle", "a verdict is judged by a product entry and never by the fixture of the judge alone",
     (("test_telemetry_acceptance.py::test_no_family_judges_only_a_fixture_of_its_own",
       "no family judges only a fixture of its own"),
      ("test_telemetry_acceptance.py::test_a_rebuilt_family_reads_the_product_and_refuses_its_own_fault",
       "a rebuilt family reads the product and refuses its own fault"),
      ("test_telemetry_acceptance.py::test_a_verdict_needs_the_product_entry_the_family_names",
       "a verdict needs the product entry the family names"),
      ("test_telemetry_acceptance.py::test_a_family_that_reaches_no_product_entry_has_no_verdict_to_give",
       "a family that reaches no product entry has no verdict to give")),
     ()),
    ("shared roots", "two roots bound to one epoch and the closing of the epoch they share", (),
     ("two bound roots on one epoch", "the closing of that epoch, once, for both")),
    ("binding expiry", "a binding that went stale when another root resumed", (),
     ("new activity on a stale binding", "a resumed root inherits no identity of the one it replaced")),
    ("unknown live intervals", "a live interval that is unknown carries no weight of its own", (),
     ("a live interval that is unknown and has no mass assigned to it", "the ranking disclosed as "
      "incomplete, and the mass recalculated after recovery")),
    ("observed meter progress", "what the meter committed is read from its rows and not from a beat",
     (("test_telemetry_meter.py::test_interrupted_transaction_does_not_advance_cursor",
       "an interrupted transaction advances no cursor and the data is taken by the next run"),
      ("test_telemetry_meter.py::test_slow_discovery_does_not_hold_back_small_changes",
       "a discovery cut by its limit holds back no small change already read"),
      ("test_telemetry_meter.py::test_skip_overlapping_collector",
       "a collector that overlaps one holding the lock takes nothing and charges nothing")),
     ("with a live process hung, the confirmed boundary of the counter shown unmoving and the delay "
      "it leaves shown growing, and no progress read from a sign of life",)),
)
ALWAYS_SUBJECTS = 4  # the rows read whatever the command line asks; the rest by --require-shared-root-controls
LIMITS = (
    "a parameter that a test of the tree adds after the baseline is not told from one the baseline "
    "held: the nodes the run executed are compared with the baseline and with the tree, and their "
    "hash is printed for a reading against a record kept apart",
    "the controls are this delivery's reading of the order's words; the test named for each is "
    "printed with what it is taken to prove, so that another reading can be judged",
    "that each mutant is killed is not shown here: the mutation control reads it in its own run",
)


def _stem(node: str) -> str:
    """The node without its parameters: what a collected node and the name of a parametrized test share."""
    return node.split("[", 1)[0]


def ids_sha256(nodes) -> str:
    """The hash of a set of node ids: sorted, each followed by one line feed (how the baseline was hashed)."""
    return hashlib.sha256("".join(node + "\n" for node in sorted(set(nodes))).encode()).hexdigest()


@dataclass(frozen=True)
class Baseline:
    revision: str
    files: dict  # file -> (its case count, the hash of its node ids)
    by_file: dict  # file -> the node ids the audit recorded for it

    @property
    def ids(self) -> frozenset:
        return frozenset().union(*self.by_file.values())


_FILE_LINE = re.compile(r"# file (\S+) cases (\d+) sha256_sorted_ids ([0-9a-f]{64})")
_HEADER = ("suite-baseline/v1", "revision", "run_at_utc", "source", "source_sha256", "ids_sha256",
           "files", "functions", "cases")


def load_baseline(path: Path) -> Baseline:
    """The audited node ids of the file at `path`. A file whose content does not agree with its
    own header and hashes, in any count, is refused: the baseline is read, never repaired."""
    header: dict = {}
    cases: dict = {}
    ids: dict = {}
    current = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("# file "):
            match = _FILE_LINE.fullmatch(raw)
            if match is None:
                raise acceptance.ContractError(f"the baseline {path.name} holds a file line it does not define")
            current = match[1]
            if current in cases:
                raise acceptance.ContractError(f"the baseline {path.name} names {current} twice")
            cases[current], ids[current] = (int(match[2]), match[3]), []
        elif raw.startswith("# "):
            key, _, value = raw[2:].partition(" ")
            header[key] = value
        elif raw:
            if current is None:
                raise acceptance.ContractError(f"the baseline {path.name} holds an id before any file")
            ids[current].append(raw)

    def refuse(what: str) -> None:
        raise acceptance.ContractError(f"the baseline {path.name} is not what its header says: {what}")

    if set(header) != set(_HEADER) or len(header) != len(_HEADER):
        refuse("its header keys")
    # A file's lines are the names of its nodes; the file named above them makes each a node id.
    for file, (count, sha) in cases.items():
        if any("::" in name for name in ids[file]):
            refuse(f"a name that carries a file of its own, placed under {file}")
        if len(ids[file]) != count or ids_sha256(f"{file}::{name}" for name in ids[file]) != sha:
            refuse(f"the ids of {file}")
    every = [f"{file}::{name}" for file in cases for name in ids[file]]
    if len(cases) != int(header["files"]) or len(every) != int(header["cases"]) or len(set(every)) != len(every):
        refuse("its file or case count")
    if len({_stem(node).rsplit("::", 1)[-1] for node in every}) != int(header["functions"]):
        refuse("its function count")
    if ids_sha256(every) != header["ids_sha256"]:
        refuse("the hash of every id")
    return Baseline(header["revision"], cases,
                    {file: frozenset(f"{file}::{name}" for name in names) for file, names in ids.items()})


def _load(path: Path, name: str):
    """The module at `path`, loaded by its file: nothing under `lib/` imports the tree's test tools."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a module that resolves its own annotations needs to be findable
    spec.loader.exec_module(module)
    return module


def suite_files(baseline: Baseline, all_telemetry: bool) -> list:
    """The test files the run takes, in a fixed order, as paths from the root of the tree."""
    tests = SCRIPTS / "tests"
    absent = [name for name in CROSS_CUTTING if not (tests / name).is_file()]
    if absent:
        raise acceptance.ContractError(f"the tree holds no {absent}")
    names = sorted(path.name for path in tests.glob(PATTERN) if path.is_file()) + list(CROSS_CUTTING)
    files = [f"scripts/tests/{name}" for name in names]
    if not all_telemetry:
        files = [file for file in files if file in baseline.by_file]
    if not files:
        raise acceptance.ContractError("the tree holds no test file of the telemetry tests")
    return files


def static_functions(path: Path) -> list:
    """`Class::test_name` of every test function the file defines, as pytest names it without parameters."""
    def functions(node, prefix=""):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                yield from functions(child, prefix + child.name + "::")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_"):
                yield prefix + child.name
    return list(functions(ast.parse(path.read_text(encoding="utf-8"))))


def expected_functions(files: list) -> dict:
    """`file::Class::name` of every test function the files define: each must have a collected node."""
    return {f"{file}::{name}": file for file in files for name in static_functions(SCRIPTS.parent / file)}


def _object(pairs: list) -> dict:
    """One JSON object whose keys are each given once: a key given twice hides what was given first."""
    answer: dict = {}
    for key, value in pairs:
        if key in answer:
            raise ValueError(f"its key {key!r} is given twice")
        answer[key] = value
    return answer


def read_report(path: Path) -> "tuple[list, dict, list]":
    """(the collected nodes in their order, the phases reported for each node, the defects of the report)."""
    collected, phases, defects = [], {}, []
    last: dict = {}  # each node -> the place in PHASES of the last phase the report gave for it
    with path.open(encoding="utf-8") as lines:
        for number, raw in enumerate(lines, 1):
            try:
                line = json.loads(raw, object_pairs_hook=_object)
            except ValueError as error:
                defects.append(f"line {number}: not one JSON object, {error}: {raw[:80]!r}")
                continue
            if not isinstance(line, dict):
                defects.append(f"line {number}: not an object")
                continue
            kind, node, when, outcome = (line.get(key) for key in ("kind", "nodeid", "when", "outcome"))
            if kind not in ("collected", "report") or not isinstance(node, str) or not node:
                defects.append(f"line {number}: neither a collection nor a report of one node")
                continue
            keys = {"kind", "nodeid"} | (set() if kind == "collected" else {"when", "outcome"})
            if set(line) != keys:
                defects.append(f"line {number}: the keys {sorted(line)} where {sorted(keys)} are expected")
                continue
            seen = phases.setdefault(node, {})
            if kind == "collected":
                if "collected" in seen:
                    defects.append(f"{node}: collected twice")
                seen["collected"] = True
                collected.append(node)
                continue
            if when not in PHASES or outcome not in OUTCOMES:
                defects.append(f"{node}: a phase or an outcome the reader does not know: {when!r} {outcome!r}")
                continue
            if "collected" not in seen:
                defects.append(f"{node}: reported for a node the run never collected")
            if when in seen:
                defects.append(f"{node}: {when} reported twice")
            elif last.get(node, 0) > PHASES.index(when):
                defects.append(f"{node}: {when} reported after {PHASES[last[node]]}")
            else:
                last[node] = PHASES.index(when)
            seen[when] = outcome
    return collected, phases, defects


def _state(seen: dict) -> "str | None":
    """None when the node passed each phase once; else why it is not an executed and passed node."""
    if all(seen.get(phase) == "passed" for phase in PHASES) and set(seen) == {"collected", *PHASES}:
        return None
    for phase in PHASES:
        if seen.get(phase) in ("failed", "skipped"):
            return f"{seen[phase]} in {phase}"
    if "collected" not in seen:
        return "never collected"
    return "no " + " report and no ".join(phase for phase in PHASES if phase not in seen) + " report"


@dataclass(frozen=True)
class Verdict:
    rejected: list  # the tests of the tree the run did not execute and pass, each named
    defects: list  # what leaves nothing to conclude from the report
    executed: frozenset  # the nodes the report shows as passed in each phase once
    failed: list  # the nodes the report shows as failed or skipped


def judge(read: "tuple[list, dict, list]", expected: dict, baseline: Baseline | None) -> Verdict:
    """What one report says against what the tree defines and the baseline audited. The expected
    nodes come from the tree: a collection read after its own deselection cannot show a test left out."""
    collected, phases, defects = read[0], read[1], list(read[2])
    stems = {_stem(node) for node in collected}
    rejected = [f"the run collected {node}, which the files do not define" for node in collected
                if _stem(node) not in expected]
    rejected += [f"{name} is defined by the tree and was not collected" for name in sorted(set(expected) - stems)]
    if not collected:
        defects.append("the report holds no collected node")
    rejected += [f"{node}: {why}" for node, seen in phases.items() if (why := _state(seen))]
    executed = frozenset(node for node, seen in phases.items() if _state(seen) is None)
    failed = sorted(node for node, seen in phases.items()
                    if any(seen.get(phase) in ("failed", "skipped") for phase in PHASES))
    if defects:
        executed, failed = frozenset(), []  # nothing is concluded from a report that holds a defect
    if baseline is not None:
        lost = sorted(file for file in baseline.by_file
                      if not (SCRIPTS.parent / file).is_file() and file not in SUCCESSORS)
        rejected += [f"the audited file {file} is gone from the tree" for file in lost]
        absent = sorted(baseline.ids - executed)
        rejected += [f"an audited node was not executed: {node}" for node in absent[:5]]
        if len(absent) > 5:
            rejected.append(f"and {len(absent) - 5} more audited nodes were not executed")
    return Verdict(rejected, defects, executed, failed)


def subject_findings(subject: tuple, executed: "frozenset[str]", defined: "frozenset[str]") -> list:
    """Of one subject, in this order: what the run leaves to refuse, its named tests that were
    executed, and its parts that no test of the tree proves. A test is met by the node of its own
    name or by any variant of it; that every variant passed is read separately, node by node."""
    _, _, controls, owed = subject
    stems = {_stem(node) for node in executed}
    full = [(f"scripts/tests/{name}", proves) for name, proves in controls]
    met = [name for name, _ in full if name in executed or name in stems]
    # The tree is read by function, so a control that names one variant of a parametrized test is
    # defined by the function it names.
    in_the_tree = [name for name, _ in full if _stem(name) in defined]
    refused = [f"the control {name} of the subject {subject[0]} is not defined by the tree"
               for name, _ in full if name not in in_the_tree]
    refused += [f"the control {name} of the subject {subject[0]} was not executed"
                for name in in_the_tree if name not in met]
    refused += [f"the subject {subject[0]} is owed: {part}" for part in owed]
    return refused, met, list(owed)


def _uncovered(names, executed: "frozenset[str]") -> list:
    """The named nodes the run did not execute. A name that carries a parameter is executed only by
    the node of that name: one variant cannot stand for another. A bare name is executed by the
    node of its own name or, for a parametrized test, by any variant of its function."""
    stems = {_stem(node) for node in executed}
    return sorted({name for name in names
                   if name not in executed and ("[" in name or _stem(name) not in stems)})


def mutation_findings(mutants: list, executed: "frozenset[str]", tree: Path) -> "tuple[list, int]":
    """(what the catalogue of mutation controls refuses of this run, how many of the bare names it
    holds for a parametrized test were executed by a variant of their function)."""
    stems = {_stem(node) for node in executed}
    refused, by_function = [], 0
    for mutant in mutants:
        by_function += sum(1 for test in mutant["tests"]
                           if "[" not in test and test not in executed and _stem(test) in stems)
        refused += [f"the mutation control {mutant['name']} names {test}, which the run did not execute"
                    for test in _uncovered(mutant["tests"], executed)]
        found = (tree / mutant["file"]).read_text(encoding="utf-8").count(mutant["anchor"])
        if found != 1:
            refused.append(f"the mutation control {mutant['name']} has an anchor that occurs {found} times "
                           f"in {mutant['file']}")
    return refused, by_function


def slow_members(files: list) -> list:
    """The slow tests the tree's registry places in the files of the run."""
    entries = _load(SLOW_SELECTION, "slow_selection").load_registry(SCRIPTS / "tests" / "slow_tests.toml")
    return sorted({entry.node for entry in entries if entry.node.partition("::")[0] in files})


def _tail(path: Path, lines: int = 30) -> list:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


@contextlib.contextmanager
def _stopped_on_sigterm():
    """SIGTERM and SIGHUP end the run as an interruption: the exception unwinds through the `finally`
    that ends the process group, so no test process outlives the run on an error of any kind."""
    def stop(signum, frame):
        raise KeyboardInterrupt(f"signal {signum}")

    saved = {}
    for signum in (signal.SIGTERM, signal.SIGHUP):
        try:
            saved[signum] = signal.signal(signum, stop)
        except (ValueError, OSError):  # not the main thread of the process
            pass
    try:
        yield
    finally:
        for signum, previous in saved.items():
            signal.signal(signum, previous)


def _end_group(child: subprocess.Popen) -> None:
    """Ends what is left of the run's process group: a pytest that held a grandchild, or a supervisor
    cut short by its own limit, leaves nothing behind."""
    def left():
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            return False
        return True

    if not left():
        return
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + KILL_GRACE_S
    while left() and time.monotonic() < deadline:
        child.poll()  # takes note of the leader's own end; the group's other members end on their own
        time.sleep(0.1)
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        child.poll()
        return
    # A process killed by force ends a moment after the signal reaches it, and one the kernel holds
    # may end later still: the mode waits for the group to go, but never past the same grace.
    deadline = time.monotonic() + KILL_GRACE_S
    while left() and time.monotonic() < deadline:
        child.poll()
        time.sleep(0.01)


class HeavyBusy(Exception):
    """Another heavy operation of this machine is in course; ``pid`` is the live process that keeps
    its reservation."""

    def __init__(self, pid: int):
        super().__init__(f"another heavy operation is in course (held by pid {pid})")
        self.pid = pid


class SlotDirectoryRefused(Exception):
    """The directory of the shared test slots is a link or another user's: no slot is taken in such
    a one, and the heavy reservation that is made beside the slots is not made in it."""


class AdmissionFailed(Exception):
    """A file of the slot directory could not be made, opened or written while the admission was
    taken, so the machine could not take the operation and no work under the admission started.
    What a work started under the admission raises is not this: that failure is the work's own."""


# What the admission raises when the machine cannot take the operation: it is no fault of the tree.
UNAVAILABLE = (test_slots.SlotWaitExpired, HeavyBusy, SlotDirectoryRefused, AdmissionFailed)


def _heavy_holder(directory: Path) -> int:
    """The live process that keeps the heavy reservation of ``directory``: the one that took it or,
    where that one has ended, one that holds its descriptor, as the holder of a slot is read. A
    taker that ended and left none is named as it was; 0 names none."""
    try:
        named = int((directory / HEAVY_LOCK).read_text(encoding="ascii") or 0)
        key = test_slots._file_key(os.lstat(directory / HEAVY_LOCK))
    except (OSError, ValueError):
        return 0
    takers = {pid for pid, _ in test_slots._slot_locks({key: HEAVY_LOCK}, test_slots.PROC_LOCKS)} | {named}
    live = {pid for pid in takers if pid and os.path.exists(f"/proc/{pid}")} or test_slots._live_pids_with_open(key)
    return min(live or (takers - {0}) or {0})


def _slot_directory() -> Path:
    """The directory of the shared test slots, made and checked as the slot library checks it before
    it takes a slot: refused when it is a link or another user's. A run started under slots it
    inherited is checked here and not by its acquisition, which takes none."""
    try:
        return test_slots._private_dir(test_slots.configured().directory)
    except OSError as error:
        raise SlotDirectoryRefused(str(error)) from None


@contextlib.contextmanager
def _alone():
    """The heavy reservation of this machine for as long as the block lasts. It is a lock on a
    file beside the shared slots, so a slot directory a test makes its own keeps it the test's
    own too; it is made in that directory only where the slot library would take a slot in it.
    Yields the descriptor: it is the reservation, and a command of the operation that is given
    it keeps the reservation where this process ends before the command does."""
    directory = _slot_directory()
    try:
        fd = os.open(directory / HEAVY_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as error:
        raise AdmissionFailed(str(error)) from None
    with contextlib.ExitStack() as kept:
        kept.callback(os.close, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # The descriptor of this attempt is closed before the holder is looked for: a scan of
            # the processes that have the file open would else name this one among them.
            kept.close()
            raise HeavyBusy(_heavy_holder(directory)) from None
        except OSError as error:
            raise AdmissionFailed(str(error)) from None
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError as error:
            raise AdmissionFailed(str(error)) from None
        yield fd


@dataclasses.dataclass(frozen=True)
class Admission:
    """A heavy operation admitted to the machine: ``held`` is the shared test slot it holds, as a
    serial worker is one, and ``lock`` the descriptor of the heavy reservation. ``fds`` gives both to
    each command the operation starts, so the slot and the reservation are the command's while it
    lives: neither ends where this process does, and no other heavy operation enters between two
    commands of this one."""
    held: test_slots.Holder
    lock: int

    @property
    def source(self) -> str:
        return self.held.source

    @property
    def count(self) -> int:
        return self.held.count

    @property
    def wait_s(self) -> float:
        return self.held.wait_s

    @property
    def fds(self) -> "tuple[int, ...]":
        return (*self.held.fds, self.lock)


def _waiting(holders: "list[tuple[str, int]]") -> None:
    """Said to stderr while the wait for a slot lasts, when it starts and a minute after: what is
    waited for and who holds it, so that a shortage is seen as long as it lasts."""
    print(test_slots.describe_wait(1, test_slots.configured(), holders), file=sys.stderr, flush=True)


@contextlib.contextmanager
def heavy_operation():
    """Admission of one heavy operation of the acceptance command to the machine. The whole test
    set and the portability stand are admitted by it, so that one of them runs at a time even where
    two final checks go side by side. One of the machine's shared test slots comes first — a serial
    worker is one — waited for in the common queue for a bounded time while nothing else is held.
    The heavy reservation is then taken without waiting: one that another operation holds gives
    the slot back at once and raises ``HeavyBusy``. A mode that was itself started under slots holds
    those and takes no second one. What was taken is given back whatever happens. A slot directory
    that is a link or another user's is refused before any read of it or any wait in it, as the slot
    library refuses it, whether the slots are this run's own or ones it was started under: the
    acquisition of the library reads the directory before it refuses it, and under slots it was
    started under it takes none and checks nothing. A failure of the
    admission itself, a file of the slot directory that the machine could not make or write, ends
    the admission before any work starts: it is the admission's own and is raised as one of the
    ways the machine could not take the operation. What a work started under the admission raises
    is the work's own and is never read as an admission that failed."""
    limits = dataclasses.replace(test_slots.configured(), max_wait_s=SLOT_WAIT_S)
    _slot_directory()
    try:
        held = test_slots.acquire(1, limits=limits, on_wait=_waiting)
    except OSError as error:
        raise AdmissionFailed(str(error)) from None
    try:
        with _alone() as lock:
            yield Admission(held, lock)
    finally:
        held.release()


def resources_busy(where: Path, work: str = "a run of the whole set") -> "str | None":
    """What the machine lacks for `work`, read in a moment and written nowhere: the memory
    available and the disk free at `where`. None when both are had."""
    try:
        fields = dict(re.findall(r"^(\w+):\s+(\d+) kB$", Path("/proc/meminfo").read_text(encoding="ascii"), re.M))
        stat = os.statvfs(where)
        memory = int(fields["MemAvailable"]) / 2**20
        disk = stat.f_bavail * stat.f_frsize / 1024**3
    except (OSError, ValueError, KeyError) as error:
        return f"the memory and the disk of the machine cannot be read: {error}"
    if memory < MIN_FREE_MEMORY_GB:
        return f"{memory:.1f} GiB of memory is available where {work} needs {MIN_FREE_MEMORY_GB:g}"
    if disk < MIN_FREE_DISK_GB:
        return f"{disk:.1f} GiB of disk is free where {work} needs {MIN_FREE_DISK_GB}"
    return None


def _env(report: "Path | None", held=None) -> dict:
    """What a run is given from outside. The report is named only to the run that writes its own:
    the tree's plugin truncates whatever file the variable names, so a report of another run that
    reached this mode must not reach a command of it. A slot this mode took is the run's own: a
    pytest that a test of the run starts inherits it and queues for none."""
    env = {name: value for name, value in os.environ.items()
           if not name.startswith("PYTEST_") and name not in DROP_ENV}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if report is not None:
        env["CORE_TEST_REPORT"] = str(report)
    if held is not None and held.source == test_slots.ACQUIRED:
        env[test_slots.HELD_ENV] = str(held.count)
    return env


def _guards() -> list:
    """The guards a command of the mode runs under, read by the supervisor of the command while
    it goes on: the floors the run was admitted under stay floors while it runs, the disk read
    where the run writes, and what the run may take of the processors and of the storage bounded."""
    return ["--min-free-memory-gb", str(MIN_FREE_MEMORY_GB), "--min-free-disk-gb", str(MIN_FREE_DISK_GB),
            "--guard-dir", tempfile.gettempdir(), "--cpu-cores", str(RUN_CPU_CORES),
            "--max-read-gb", str(RUN_MAX_READ_GB), "--max-written-gb", str(RUN_MAX_WRITTEN_GB)]


def _argv(options: list, timeout_s: int, files: list) -> list:
    """The command of one pytest of the mode under the supervisor of cap-run.sh: bounded in its
    tasks and in its time, and guarded in what it takes of the machine while it goes on."""
    return [str(CAP_RUN), "--own-tasks", str(OWN_TASKS), "--timeout", str(timeout_s), *_guards(), "--",
            sys.executable, "-m", "pytest", *options, *files]


def _of_supervisor(line: str) -> bool:
    """Whether a line of a command's log is the supervisor's own, as cap-run.sh and the supervisor
    behind its --own-tasks write them, and not the run's."""
    return line.startswith(("cap-run.sh: ", "cap_own_tasks: "))


def _refused_by_supervisor(code: "int | None", lines: list) -> "str | None":
    """Why the supervisor of a command started nothing, or None. cap-run.sh and the supervisor
    behind its --own-tasks refuse before they start anything, with the code of a refusal and one line
    of their own, the whole of the log, that ends by saying that nothing is started. A log that holds
    anything beside that one line is not the log of a refused command: the supervisor's line of what
    a tree took says that the tree was started, whatever the exit beside it, and a line of a refusal
    that a nested launch wrote late comes after it or beside lines of the tree's own. A command that
    ended with the code of a refusal after it was started, silently or not, is so never read as one
    that was not: none of them is run a second time."""
    from lib import cap_own_tasks  # the supervisor's own words: read as it writes them, not as guessed

    said = [line for line in lines if line.strip()]
    if code == 2 and len(said) == 1 and _of_supervisor(said[0]) and said[0].endswith(cap_own_tasks.NOTHING_STARTED):
        return said[0]
    return None


def _ended_by_guard(code: "int | None", log: Path) -> "str | None":
    """Why a guard of the machine ended the command, or None. The supervisor of the command ends a
    tree that passed a guard with one exit and says why in a line of its own, looked for here in
    the whole log: it is written just before the tree is killed, and a process of the tree may
    write after it. The same exit with no such line is reported as what it is, and a line of the
    run's own stands for no guard whatever the exit."""
    from lib import cap_own_tasks  # the supervisor's own words: read as it writes them, not as guessed

    if code != cap_own_tasks.GUARD_EXIT:
        return None
    said = [line for line in _tail(log, lines=10**9) if line.startswith(cap_own_tasks.GUARD_PREFIX)]
    return (said[-1][len(cap_own_tasks.GUARD_PREFIX):].strip() if said
            else "the supervisor ended the tree and said no more than its exit")


def _start(argv: list, env: dict, log: Path, timeout_s: int, fds=()) -> "tuple[int | None, bool, float]":
    """(the exit of the command, whether this mode ended it, the seconds it took). The process group
    is ended whatever the outcome: on its own exit, by the limit of the supervisor, by the limit of
    this mode or on an interruption. The log is created for the owner alone. The descriptors of the
    slot and of the heavy reservation are the command's while it lives, so both outlive this mode
    and not the run."""
    started = time.monotonic()
    log_fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with _stopped_on_sigterm(), os.fdopen(log_fd, "wb") as stream:
        child = subprocess.Popen(argv, cwd=str(SCRIPTS.parent), env=env, stdout=stream, pass_fds=fds,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        try:
            try:
                code, timed_out = child.wait(timeout=timeout_s + 60), False
            except subprocess.TimeoutExpired:
                code, timed_out = None, True
        finally:
            _end_group(child)
    return code, timed_out, round(time.monotonic() - started, 1)


def run_suite(files: list, report: Path, log: Path, *, deny_skip: bool, timeout_s: int = RUN_TIMEOUT_S,
              admitted: "Admission | None" = None) -> dict:
    """One fresh serial run of pytest in the tree under test, with its report and log in a private
    directory. The slot this mode took and its heavy reservation are the run's own while it lives."""
    options = [*PYTEST_ARGS, RUN_SLOW, *([NO_SKIP] if deny_skip else [])]
    kept = () if admitted is None else admitted.fds
    code, timed_out, seconds = _start(_argv(options, timeout_s, files), _env(report, admitted), log, timeout_s, kept)
    return {"exit": code, "timed_out": timed_out, "seconds": seconds, "options": options,
            "timeout_s": timeout_s, "guard": _ended_by_guard(code, log)}


def collect_only(files: list, log: Path, timeout_s: int = COLLECT_TIMEOUT_S, admitted: "Admission | None" = None) -> dict:
    """What pytest itself lists when it collects the same files with no filter, in the environment
    of the run: an account of the collection that does not pass through the writer of the report.
    The slot and the heavy reservation are the listing's own while it lives."""
    options = [*PYTEST_ARGS, RUN_SLOW, "--collect-only"]
    kept = () if admitted is None else admitted.fds
    code, timed_out, seconds = _start(_argv(options, timeout_s, files), _env(None, admitted), log, timeout_s, kept)
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    counted = re.search(r"^(\d+) tests? collected", text, re.MULTILINE)
    return {"exit": code, "timed_out": timed_out, "seconds": seconds, "timeout_s": timeout_s,
            "ids": [line.strip() for line in text.splitlines() if line.partition("::")[0] in files],
            "count": 0 if re.search(r"^no tests collected", text, re.MULTILINE) else
            int(counted[1]) if counted else None,
            "guard": _ended_by_guard(code, log), "refused": _refused_by_supervisor(code, text.splitlines())}


def listing_defects(listing: dict) -> list:
    """Why pytest's own listing of the collection cannot be read as one list, if it cannot."""
    if listing["timed_out"]:
        return [f"pytest's own listing of the collection did not end within {listing['timeout_s'] + 60} seconds"]
    if listing.get("guard") is not None:
        return [f"pytest's own listing of the collection was started and the supervisor of its command "
                f"ended it: {listing['guard']}"]
    if listing["exit"] != 0:
        return [f"pytest's own listing of the collection ended with exit {listing['exit']}"]
    if len(set(listing["ids"])) != len(listing["ids"]) or listing["count"] != len(listing["ids"]):
        return [f"pytest's own listing cannot be read as one list: it counts {listing['count']} and "
                f"prints {len(listing['ids'])} node ids"]
    return []


def collection_gap(listing: dict, collected: list) -> list:
    """How the collection of the report differs from pytest's own listing of the same files, if it
    does. A report whose collection was cut short cannot be read as the collection of the run."""
    listed, held = set(listing["ids"]), set(collected)
    if listed != held:
        missing, extra = sorted(listed - held), sorted(held - listed)
        return ["the collection of the report differs from pytest's own listing of the same files: "
                f"{len(missing)} listed and not in the report ({', '.join(missing[:3])}) and "
                f"{len(extra)} in the report and not listed ({', '.join(extra[:3])})"]
    return []


def _unfinished(run: dict) -> "str | None":
    """Why the command cannot be read as a run that ended by itself, or None."""
    if run.get("guard") is not None:
        return f"the run was started and the supervisor of its command ended it: {run['guard']}"
    if run["timed_out"]:
        return f"the run did not end within {run['timeout_s'] + 60} seconds and was ended by the mode"
    if run["exit"] is None:
        return "the run's exit is not known and it has no result of its own"
    if run["exit"] < 0:
        return f"the run was ended by signal {-run['exit']} and has no result of its own"
    # 124 is what the supervisor of the command answers when its limit ended the command; 137 is
    # what it answers when the command had to be killed after, or what a run killed by the machine left.
    if run["exit"] == 124:
        return f"the run was ended by the limit of {run['timeout_s']} seconds its command was given"
    if run["exit"] == 137:
        return (f"the run was killed and has no result of its own: by the limit of {run['timeout_s']} "
                "seconds its command was given or by the machine")
    return None


def _moved(before: dict, after: dict) -> "str | None":
    """How the tree differs from what it was when the run started, or None when the run ended on
    the tree it started with."""
    if after["head"] != before["head"] or after["tree"] != before["tree"]:
        return "the tree stands at another commit than when the run started"
    if not after["identified"]:
        return f"the tree is no longer identified by its commit: {after['changes'][:3]}"
    return None


NOT_STARTED = test_slots.NOT_STARTED


def not_started(report: dict, why) -> "tuple[int, dict]":
    """A heavy operation that was not started: no slot came free, another one is in course, the
    machine lacks what it needs, or the directory of the shared test slots is not this user's own.
    Whatever was taken is given back before this returns."""
    return MISSING, {**report, "ok": False, "not_started": str(why),
                      "diagnostic": f"the run was not started: {why}"}


def unfinished(report: dict, started: bool, why) -> "tuple[int, dict]":
    """How a run that raised ``why`` around its admission ends. A run whose work had not started
    when the error came is one that was not started, and is reported as that. A work that started
    and then failed is its own failure: it ends with the code of no rejection, and whoever reads
    the report finds in it no run that was not started, so it is run no second time."""
    if started:
        return MISSING, {**report, "ok": False, "diagnostic": f"the run was started and failed: {why}"}
    return not_started(report, why)


def not_started_reason(code: int, stdout: str) -> "str | None":
    """Why the operation a command was to start was not started; None unless the command ended
    with the code of a run that was not started and printed, as its whole output, the one report
    whose own top level says so. The reader of what `not_started` writes: who runs the command
    reads here that the machine could not take the work, and keeps that apart from a fault of
    the tree that the work would have found. A report of a run that was started is never read
    as one that was not, whatever a line of it or a part before the report says: a check that
    failed is run no second time."""
    if code != MISSING:
        return None
    try:
        report = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(report, dict):
        return None
    why = report.get(NOT_STARTED)
    return why if isinstance(why, str) and why else None


def slot_record(held: test_slots.Holder) -> dict:
    """How the operation came to hold the test slot it holds."""
    return {"source": held.source, "count": held.count, "wait_s": round(held.wait_s, 1)}


def suite(args) -> "tuple[int, dict]":
    """(R1–R13, a–m) The telemetry tests of the tree, run fresh under the offline guard."""
    base = {"command": COMMAND}
    for option, why in UNSAID.items():
        if not getattr(args, option):
            return MISSING, {**base, "ok": False,
                             "diagnostic": f"--{option.replace('_', '-')} is not given: {why}"}
    try:
        baseline = load_baseline(SCRIPTS / BASELINE)
        files = suite_files(baseline, args.all_telemetry)
        expected = expected_functions(files)
        slow = slow_members(files)
        controls = _load(CONTROL, "telemetry_mutation_control").discover(SCRIPTS.parent)
        mutants = [mutant for mutant in controls if any(test.partition("::")[0] in files for test in mutant["tests"])]
        if not mutants:
            raise acceptance.ContractError("the catalogue holds no mutation control for the files of the run")
    except (acceptance.ContractError, OSError, SyntaxError, ValueError) as error:
        return MISSING, {**base, "ok": False, "diagnostic": str(error)}
    candidate = acceptance_automatic.candidate_tree(SCRIPTS.parent)
    report = {**base, **candidate, "files": files, "reused": [],
              "baseline": {"revision": baseline.revision, "files": len(baseline.by_file),
                           "cases": len(baseline.ids), "successors": SUCCESSORS}}
    if not expected:
        return MISSING, {**report, "ok": False, "diagnostic": "the files of the run define no test"}
    if not candidate["identified"]:
        return MISSING, {**report, "ok": False,
                         "diagnostic": f"the tree is not identified by its commit: {candidate['changes'][:3]}"}
    try:
        with tempfile.TemporaryDirectory(prefix="telemetry-acceptance-suite-") as private, acceptance.OfflineGuard():
            path = Path(private)
            started = False
            try:
                with heavy_operation() as held:
                    busy = resources_busy(path)
                    if busy:
                        return not_started(report, busy)
                    started = True
                    report = {**report, "slots": slot_record(held)}
                    # The listing is read before the run: one that cannot be read is found without a wait.
                    listing = collect_only(files, path / "collect", admitted=held)
                    # The supervisor of a command is asked the same for the listing and for the run: one
                    # that refused to start the first would refuse the second, so the run was not started.
                    if listing.get("refused") is not None:
                        return not_started(report, listing["refused"])
                    unreadable = listing_defects(listing)
                    if unreadable:
                        return MISSING, {**report, "ok": False, "diagnostic": unreadable[0]}
                    run = run_suite(files, path / "report.jsonl", path / "log", deny_skip=args.deny_skip,
                                    timeout_s=RUN_TIMEOUT_S, admitted=held)
                    tail = _tail(path / "log")
                    try:
                        read = read_report(path / "report.jsonl")
                    except OSError as error:
                        read = ([], {}, [f"the report cannot be read: {error}"])
            except UNAVAILABLE as error:
                return unfinished(report, started, error)
    except (acceptance.ContractError, OSError) as error:
        return MISSING, {**report, "ok": False, "diagnostic": str(error)}
    try:
        moved = _moved(candidate, acceptance_automatic.candidate_tree(SCRIPTS.parent))
    except OSError as error:
        moved = f"the tree could not be read again after the run: {error}"
    verdict = judge(read, expected, baseline)
    subjects = CONTROLS[:ALWAYS_SUBJECTS if not args.require_shared_root_controls else len(CONTROLS)]
    findings = [subject_findings(subject, verdict.executed, set(expected)) for subject in subjects]
    refused = [why for row in findings for why in row[0]]
    refused += [f"the slow test {node} was not executed" for node in _uncovered(slow, verdict.executed)]
    mutation_refused, by_function = mutation_findings(mutants, verdict.executed, SCRIPTS.parent)
    refused += mutation_refused
    by_file: dict = {}
    for node in verdict.executed:
        by_file[node.partition("::")[0]] = by_file.get(node.partition("::")[0], 0) + 1
    report.update({"run": {**run, "kind": "verification", "selection": "whole files, no filter",
                           "log_tail": tail},
                   "listing": {key: listing[key] for key in ("exit", "seconds", "count")},
                   "nodes": {"collected": len(read[0]), "executed": len(verdict.executed),
                             "by_file": dict(sorted(by_file.items())),
                             "sha256_sorted_ids": ids_sha256(verdict.executed)},
                   "subjects": [{"subject": subject[0], "asked": subject[1],
                                  "proved": [{"test": name, "proves": proves} for name, proves in subject[2]
                                             if f"scripts/tests/{name}" in met],
                                  "owed": owed} for subject, (_, met, owed) in zip(subjects, findings)],
                   "slow_tests_in_the_files": len(slow),
                   "mutation_controls": {"in_the_files_of_the_run": len(mutants),
                                         "tests_met_by_their_function": by_function}})
    diagnostics = ([why for why in (moved, _unfinished(run)) if why] + collection_gap(listing, read[0])
                   + verdict.defects)[:50]
    if diagnostics:
        return MISSING, {**report, "ok": False, "diagnostic": diagnostics[0], "diagnostics": diagnostics}
    if run["exit"] != 0 and not verdict.failed:
        return MISSING, {**report, "ok": False,
                         "diagnostic": f"the run ended with exit {run['exit']} and its report names no failed or skipped test"}
    if verdict.rejected or refused:
        refused_all = verdict.rejected + refused
        return REJECTED, {**report, "ok": False, "refused": refused_all[:50], "diagnostic": refused_all[0]}
    return PROVED, {**report, "ok": True, "diagnostic": None, "limits": LIMITS}
