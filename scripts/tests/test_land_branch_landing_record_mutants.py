"""One mutant for each line of the landing record that the tests of the record pin: the path
printed, the options in the line start, the measurement of each attempt, the line pushed, the
lines of an attempt in its line attempt_end, the line end, the handover once for each stage, no
handover when nothing was pushed, the command printed for a stage whose record the engine does
not take, the path under the state directory given, no record from --check and the exit code.
A scratch copy of the delivered `scripts/` directory with that piece removed (or replaced) makes
exactly the named test of test_land_branch_landing_record.py red, while a copy with nothing
rewritten runs the same tests green.

The copy is made once per session and each mutant changes the lines of one piece in the copy
and puts them back. Every mutant asserts its anchor was found, so a mutant that matches nothing
is an error, not a pass.

Two tests of this file decide that the namespace holds a process started through the helper,
and that every start of the landing tool in the tests of the tool goes through that helper.
"""
from __future__ import annotations

import ast
import os
import shutil
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_process  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
TOOL = "scripts/land-branch.py"
MODULE = "scripts/lib/landing_record.py"
TEST_FILE = "scripts/tests/test_land_branch_landing_record.py"
TOOL_TEST_FILES = ("test_land_branch.py", "test_land_branch_supervise.py",
                   "test_land_branch_moved_trunk.py", "test_land_branch_smoke_gate.py",
                   "test_land_branch_suite_gate.py", "test_land_branch_landing_record.py",
                   "test_land_branch_landing_record_mutants.py")

RUN_TIMEOUT_S = 900
#: The tail of the output of the last run of the copy, shown with a failed assertion.
OUTPUT: "list[str]" = []


# --- the namespace of the helper and the starts of the tool in the tests -----------------


@pytest.fixture
def listener():
    """A port of the loopback interface that answers in the test and nowhere else."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def test_a_process_started_through_the_helper_reaches_no_listener(listener):
    netns_process.require()
    probe = ("import socket\n"
             "try:\n"
             f"    socket.create_connection(('127.0.0.1', {listener}), timeout=5).close()\n"
             "    print('reached')\n"
             "except OSError as exc:\n"
             "    print(f'unreachable: {exc.errno}')\n")

    result = netns_process.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() != "reached", "the process reached the listener"


def _interpreters_started(source: str) -> "list[str]":
    """The ``subprocess`` calls of a file that start a Python interpreter, as written."""
    started = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)):
            continue
        call = ast.get_source_segment(source, node)
        if node.func.value.id != "netns_process" and "sys.executable" in call:
            started.append(call)
    return started


def test_every_start_of_a_python_process_in_the_tests_of_the_tool_goes_through_the_helper():
    for name in TOOL_TEST_FILES:
        source = (SCRIPTS / "tests" / name).read_text(encoding="utf-8")
        started = _interpreters_started(source)
        assert started == [], f"{name} starts a Python process outside the namespace: {started[0]}"


# --- the named test of each mutant -----------------------------------------------

OPTIONS_TEST = "test_a_start_in_the_plain_form_writes_one_record_holding_the_options"
ATTEMPT_TEST = "test_an_attempt_holds_its_times_its_exit_code_its_free_space_and_its_printed_lines"
GATE_REFUSED_TEST = "test_a_start_a_gate_refused_pushes_nothing_and_ends_on_the_code_of_its_attempt"
PUSHED_TEST = "test_an_attempt_that_pushes_and_ends_on_exit_3_still_names_its_commit"
TWO_STARTS_TEST = "test_two_starts_write_two_records_and_the_first_does_not_change"
CHECK_TEST = "test_a_report_made_with_check_writes_no_record"
NOTHING_PUSHED_TEST = "test_a_start_a_gate_refused_that_names_a_session_hands_over_no_record"
HANDED_TEST = "test_the_record_is_handed_to_the_engine_once_for_each_stage_and_the_branch_is_removed"
NOT_TAKEN_TEST = "test_a_record_the_engine_does_not_take_keeps_the_branch_and_prints_the_command"
NO_STATE_DIRECTORY_TEST = "test_a_start_that_names_no_state_directory_writes_under_the_one_of_the_user"
SUPERVISED_TEST = "test_a_start_in_the_form_with_the_supervisor_writes_one_record_and_the_launcher_names_it_last"
SUPERVISED_HANDED_TEST = (
    "test_the_record_of_a_start_in_the_form_with_the_supervisor_is_handed_to_the_engine_and_the_branch_is_removed")
SUPERVISED_DEFAULT_TEST = (
    "test_a_start_in_the_form_with_the_supervisor_that_names_no_branch_removes_the_remote_branch")
SUPERVISED_ONE_BRANCH_TEST = (
    "test_each_attempt_of_a_start_that_names_no_branch_lands_the_branch_checked_out_at_the_start")
SUPERVISED_DETACHED_TEST = (
    "test_a_start_made_with_the_supervisor_on_a_detached_head_that_names_no_branch_is_refused")
SUPERVISED_NO_REPOSITORY_TEST = (
    "test_a_start_made_with_the_supervisor_outside_a_repository_is_refused")
TWO_ATTEMPTS_TEST = "test_each_attempt_holds_its_own_measurement_and_the_pushed_commit_its_parents"
LOW_READING_TEST = "test_the_free_space_reading_made_to_fall_below_a_figure_is_written_as_read"

PATH_PRINTED = '    print(f"[land-branch] landing record {record.path}")\n'
START_LINE = '    record.append("start", time=landing_record.now(), options=vars(args))\n'
NEW_RECORD = '    record = landing_record.Record(landing_record.new_path(args.branch or assessment.branch or "current"))\n'
CHECK = "    if args.check:\n        return _report_check(repo_root, assessment)\n"
FREE_SPACE = "free_bytes=landing_record.free_bytes(repo_dir)"
STATE_DIRECTORY = '    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")\n'
PUSHED_LINES = (
    "    if record is not None:\n"
    "        record.append(\"pushed\", attempt=record.attempts_started(), commit=sha,\n"
    "                      parents=_git([\"rev-parse\", sha + \"^@\"], repo_root).stdout.split(),\n"
    "                      trunk_tip=remote_tip)\n"
)
PARENTS_LINE = PUSHED_LINES.splitlines(keepends=True)[2]

MUTANTS = {
    # Each value: the named test, (file, the function whose body holds the lines, or None for
    # the file's only match, lines), what replaces the lines.
    "path printed": (OPTIONS_TEST, (TOOL, "main", PATH_PRINTED), ""),
    "options of the start": (OPTIONS_TEST, (TOOL, "main", START_LINE),
                             START_LINE.replace("vars(args)", "{}")),
    "state directory given": (OPTIONS_TEST, (MODULE, None, STATE_DIRECTORY),
                              '    return Path(Path.home() / ".local" / "state")\n'),
    "directory of the user": (NO_STATE_DIRECTORY_TEST, (MODULE, None, STATE_DIRECTORY),
                              '    return Path(os.environ.get("XDG_STATE_HOME") or "/tmp")\n'),
    "new path for each start": (TWO_STARTS_TEST, (MODULE, None,
                                'f"{time.time_ns()}-{os.getpid()}.jsonl"'), '"one.jsonl"'),
    "free space read from the file": (LOW_READING_TEST, (MODULE, None,
                                      "    if given:\n        return int(Path(given).read_text())\n"), ""),
    "free space of the attempt": (ATTEMPT_TEST, (TOOL, "_attempt", FREE_SPACE), "free_bytes=0"),
    "lines of the attempt": (ATTEMPT_TEST, (TOOL, "_attempt",
                             "                  exit_code=exit_code, lines=[line for chunk in chunks for line in chunk.splitlines()])\n"),
                             "                  exit_code=exit_code, lines=[])\n"),
    "line pushed": (PUSHED_TEST, (TOOL, "_do_land", PUSHED_LINES), ""),
    "parents of the pushed commit": (TWO_ATTEMPTS_TEST, (TOOL, "_do_land", PARENTS_LINE),
                                    "                      parents=[],\n"),
    "branch kept until the handover": (NOT_TAKEN_TEST, (TOOL, "_do_land",
                                       "    keep_branch = assessment.keep_branch or session is not None\n"),
                                       "    keep_branch = assessment.keep_branch\n"),
    "record from --check": (CHECK_TEST, (TOOL, "main", CHECK),
                            NEW_RECORD + START_LINE + CHECK),
    "line end": (OPTIONS_TEST, (TOOL, "_end_start",
                 '    record.append("end", time=landing_record.now(), exit_code=exit_code)\n'), ""),
    "exit code of the start": (GATE_REFUSED_TEST, (TOOL, "_end_start", "    return exit_code\n"),
                              "    return 0\n"),
    "no handover when nothing was pushed": (NOTHING_PUSHED_TEST, (TOOL, "_end_start",
                                            "    if session is not None and record.pushed() is not None:\n"),
                                            "    if session is not None:\n"),
    "handover for each stage": (HANDED_TEST, (TOOL, "_hand_over", "    for stage in stages:\n"),
                               "    for stage in stages[:1]:\n"),
    "record with the handover": (NOT_TAKEN_TEST, (TOOL, "_hand_over",
                                 '                "--landing-record", str(record.path)]\n'),
                                "                ]\n"),
    "branch removed after the handover": (HANDED_TEST, (TOOL, "_end_start",
                                          "            _remove_branch(*branch_to_remove)\n"),
                                          "            pass\n"),
    "path printed by the launcher": (SUPERVISED_TEST, (TOOL, "_supervise_main", PATH_PRINTED), ""),
    "record given to the attempt": (SUPERVISED_TEST, (TOOL, "_landing_env",
                                   "        env[ATTEMPT_OF] = str(record.path)\n"), "        pass\n"),
    "free space of each attempt": (TWO_ATTEMPTS_TEST, (TOOL, "_run_supervised", FREE_SPACE),
                                  "free_bytes=0 if attempt > 1 else landing_record.free_bytes(repo_dir)"),
    "lines of the attempt started by the supervisor": (
        SUPERVISED_TEST, (TOOL, "_run_supervised",
                          "                          exit_code=rc, lines=output.splitlines())\n"),
        "                          exit_code=rc, lines=[])\n"),
    "handover of the form with the supervisor": (
        SUPERVISED_HANDED_TEST, (TOOL, "_supervise_main",
                                 "                rc = _end_start(record, rc, args.session, args.stage, branch_to_remove)\n"),
        "                rc = _end_start(record, rc, None, args.stage, branch_to_remove)\n"),
    "branch removed after the handover of the form with the supervisor": (
        SUPERVISED_HANDED_TEST, (TOOL, "_supervise_main",
                                 "    branch_to_remove = None if args.keep_branch else (args.repo_dir, args.remote, landed)\n"),
        "    branch_to_remove = None\n"),
    "branch found from the checkout removed after the handover": (
        SUPERVISED_DEFAULT_TEST, (TOOL, "_supervise_main",
                                 "    branch_to_remove = None if args.keep_branch else (args.repo_dir, args.remote, landed)\n"),
        "    branch_to_remove = (args.repo_dir, args.remote, landed) if args.branch else None\n"),
    "branch checked out at the start given to each attempt": (
        SUPERVISED_ONE_BRANCH_TEST, (TOOL, "_landing_argv", "    elif branch is not None:\n"),
        "    elif None:\n"),
    "start on a detached HEAD refused on the code of a landing": (
        SUPERVISED_DETACHED_TEST, (TOOL, "_supervise_main",
                                  '        print(f"NOT-LANDABLE: {refusal}", file=sys.stderr)\n        return 2\n'),
        '        print(f"NOT-LANDABLE: {refusal}", file=sys.stderr)\n        return 0\n'),
    "start outside a repository refused by the launcher": (
        SUPERVISED_NO_REPOSITORY_TEST, (TOOL, "_supervise_main",
                                       "    if _repository_root(args.repo_dir) is None:\n        return 2\n"),
        ""),
}


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` with `config.md` beside it, without the compiled bytecode."""
    copy = tmp_path_factory.mktemp("landing-record-scratch") / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copy2(SCRIPTS.parent / "config.md", copy.parent / "config.md")
    yield copy
    shutil.rmtree(copy.parent, ignore_errors=True)


def _run(scratch: Path, arguments: "list[str]") -> "tuple[set[str], set[str]]":
    """(failed, passed): the tests a run of the copy reports as failed and as passed.
    The run is not told it is the worker of the suite this test belongs to."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTEST_XDIST_WORKER", None)
    completed = netns_process.run_outside(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", *arguments],
        cwd=scratch, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert completed.returncode in (0, 1), completed.stdout[-2000:] + completed.stderr[-2000:]
    OUTPUT.append(completed.stdout[-4000:])

    def named(outcome: str) -> "set[str]":
        return {line.split("::", 1)[1].split(" - ")[0].split()[0]
                for line in completed.stdout.splitlines() if line.startswith(outcome)}

    return named("FAILED "), named("PASSED ")


@pytest.fixture(scope="session")
def green(scratch) -> "set[str]":
    """The tests green on the copy with nothing rewritten: the whole file, and no failure."""
    failed, passed = _run(scratch, ["tests/test_land_branch_landing_record.py"])
    assert not failed and passed, OUTPUT[-1][-3000:]
    return passed


def _node(test: str) -> "list[str]":
    return ["tests/test_land_branch_landing_record.py::" + test]


@contextmanager
def _without(scratch: Path, change: "tuple", replacement: str = ""):
    """Rewrites `change`'s lines in the copy for the body of the `with` block, then restores
    them. With `function`, the lines are the first match inside that function's body;
    without it, the file's only match."""
    file, function, lines = change
    mutated = scratch.parent / file
    original = mutated.read_text(encoding="utf-8")
    if function is None:
        assert original.count(lines) == 1, file
        rewritten = original.replace(lines, replacement)
    else:
        start = original.index(f"def {function}(")
        head, body = original[:start], original[start:]
        assert lines in body, (file, function)
        rewritten = head + body.replace(lines, replacement, 1)
    try:
        mutated.write_text(rewritten, encoding="utf-8")
        yield
    finally:
        mutated.write_text(original, encoding="utf-8")


def named_tests() -> "list[str]":
    """Repository-relative ids of the tests that must kill a mutant."""
    return sorted({f"{TEST_FILE}::{test}" for test, _, _ in MUTANTS.values()})


def rewritten_files() -> "list[str]":
    """Repository-relative files the catalogue rewrites."""
    return sorted({TOOL, MODULE})


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_mutant(mutant, scratch, green):
    test, change, replacement = MUTANTS[mutant]
    assert test in green, test
    with _without(scratch, change, replacement):
        failed, _ = _run(scratch, _node(test))
    assert failed == {test}, OUTPUT[-1][-3000:]


def test_the_control_is_green_on_the_untouched_copy(green):
    assert OPTIONS_TEST in green
