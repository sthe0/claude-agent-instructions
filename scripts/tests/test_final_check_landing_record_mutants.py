"""One mutant for each refusal of the loader of a `kind = "landing_record"` check, for
each refusal and each failure of the check, and for each of the three ways a landing
recorded on the stage can differ from what the engine holds; beside them, the places
that read the stage a check of the kind names. A scratch copy of `scripts/` with that
piece removed (or replaced) makes exactly the named test of
test_final_check_landing_record.py red there, while the same test is green on the
untouched copy.

The copy is made once per session under pytest's temporary directory and removed
afterwards; each mutant changes the lines of one piece in the copy and puts them back.
Every mutant asserts its anchor was found and replaced, so a mutant that matches
nothing is an error, not a pass.

Three mutants stand on the isolation of the tests themselves: a copy of the tests that
starts a Python process outside the helper, a copy of the helper that enters no
namespace, and a copy of the fixture that refuses no connection.
"""
from __future__ import annotations

import ast
import os
import shutil
import socket
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_process  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
TEST_FILE = "scripts/tests/test_final_check_landing_record.py"
MUTANTS_FILE = "scripts/tests/test_final_check_landing_record_mutants.py"
LOADER = "scripts/agentctl/plan.py"
EVALUATION = "scripts/agentctl/cli_common.py"
PRODUCER = "scripts/agentctl/cli_results.py"
READING = "scripts/lib/landing_record.py"
GATES = "scripts/agentctl/gates.py"
STATE = "scripts/agentctl/state.py"
HELPER = "scripts/tests/netns_process.py"

RUN_TIMEOUT_S = 900
#: The tail of the output of the last run of the copy, shown with a failed assertion.
OUTPUT: "list[str]" = []

# --- the named test of each mutant -----------------------------------------------

NAMES_NO_STAGE_TEST = "test_the_loader_refuses_a_check_that_names_no_stage"
NOT_AN_INDEX_TEST = "test_the_loader_refuses_a_stage_that_is_not_an_index_of_a_stage"
NO_LEAST_TEST = "test_the_loader_refuses_a_check_that_names_no_least_free_space"
NOT_WHOLE_TEST = "test_the_loader_refuses_a_least_free_space_that_is_not_a_whole_number_of_bytes"
OTHER_KIND_TEST = "test_the_loader_refuses_the_table_of_the_kind_beside_another_kind"
VERIFY_KIND_TEST = "test_the_loader_refuses_the_kind_as_a_verify_kind_of_a_stage"
TABLE_ON_A_STAGE_TEST = "test_the_loader_refuses_the_table_of_the_kind_on_a_stage"
EXISTING_STAGE_TEST = "test_the_loader_refuses_a_check_that_names_a_stage_the_plan_does_not_hold"
OPTIONAL_STAGE_TEST = "test_the_loader_refuses_a_check_that_rests_on_an_optional_stage"
CARRIED_TEST = "test_the_loader_refuses_a_command_or_an_expected_exit_beside_the_kind"
NO_LANDING_TEST = "test_the_check_refuses_a_stage_that_holds_no_recorded_landing"
NO_RECORD_TEST = "test_the_check_refuses_a_landing_stored_with_no_record"
MISSING_FILE_TEST = "test_the_check_refuses_a_record_whose_file_is_missing"
CLOSED_FILE_TEST = "test_the_check_refuses_a_record_whose_file_cannot_be_read"
NO_STAGE_TEST = "test_the_check_refuses_a_stage_the_session_does_not_hold"
DIGEST_TEST = "test_the_check_fails_when_the_bytes_of_the_file_differ_from_the_stored_digest"
NO_PUSH_TEST = "test_the_check_fails_when_the_record_names_no_commit_that_was_pushed"
NO_COMMIT_OF_A_PUSH_TEST = "test_the_check_fails_when_a_pushed_line_of_the_record_names_no_commit"
FREE_SPACE_TEST = "test_the_check_fails_when_an_attempt_started_with_less_free_space_than_the_check_names"
INCOMPLETE_TEST = "test_the_check_fails_when_the_record_is_not_complete"
NO_ATTEMPT_TEST = "test_the_check_fails_when_the_record_names_no_attempt"
MISSING_READING_TEST = "test_the_check_fails_when_a_reading_the_record_must_hold_is_missing"
MALFORMED_READING_TEST = "test_the_check_fails_when_a_reading_the_record_must_hold_is_malformed"
NOT_AN_OBJECT_TEST = "test_the_check_fails_when_a_line_of_the_record_is_not_an_object"
REFUSED_LATER_TEST = (
    "test_a_landing_recorded_later_whose_record_the_engine_refused_passes_on_the_record_before")
REFUSED_START_TEST = "test_the_command_refuses_a_path_that_names_no_file_and_stores_nothing"
NO_PATH_TEST = "test_a_recording_without_the_path_stores_no_record"
OPEN_TO_THE_KIND_TEST = "test_the_command_is_open_to_a_stage_the_new_kind_names_and_to_no_other"
NEW_HEAD_KEPT_TEST = (
    "test_a_new_head_clears_the_landing_before_any_second_landing_so_the_check_refuses")
NEW_HEAD_RECORD_TEST = (
    "test_a_new_head_clears_the_landing_the_path_and_the_digest_and_the_same_head_keeps_them")
RECORDED_RESULT_TEST = (
    "test_a_new_head_delivered_when_the_result_of_the_stage_is_recorded_clears_the_landing_and_its_record")
PROVIDER_TOKEN_TEST = (
    "test_a_new_delivery_token_clears_the_landing_and_its_record_a_provider_check_shares_with_the_kind")
READER_TEST = ("test_a_change_of_the_stage_or_of_the_least_free_space_moves_the_check_"
               "in_each_reader")
ASSERTS_LANDING_TEST = "test_a_check_of_the_kind_asserts_the_landing_of_a_delivery_worktree_plan"
REFUSED_CONNECTION_TEST = "test_a_connection_made_in_the_test_process_is_refused"

# --- the anchors: the delivered lines each mutant removes or replaces -------------

#: The refusals of the loader (`agentctl/plan.py`).
TABLE_OF_ANOTHER_KIND = "    if kind != CheckKind.LANDING_RECORD.value:\n"
NO_TABLE = '''    if not isinstance(raw_table, dict):
        raise PlanError(
'''
NAMES_NO_STAGE = '''    if "delivered_stage" not in raw_table:
        raise PlanError(f"{context}: kind = \\"landing_record\\" names no stage — "
'''
NOT_AN_INDEX = '''    if type(raw_table["delivered_stage"]) is not int:
        raise PlanError(
            f"{context}: landing_record.delivered_stage {raw_table['delivered_stage']!r} "
            "is not an index of a stage")
'''
NOT_AN_INDEX_AS_NONE = (
    '    if type(raw_table["delivered_stage"]) is not int:\n'
    "        delivered_stage = 0\n")
EXISTING_STAGE = '''    if delivered_stage not in stage_indices:
        raise PlanError(
            f"{context}: landing_record.delivered_stage'''
NO_LEAST_FREE_SPACE = '''    if "least_free_bytes" not in raw_table:
        raise PlanError(
'''
NOT_A_WHOLE_NUMBER = "    if type(least) is not int or least < 0:\n"
#: The stage a final check reads, as the rule on optional stages finds it.
STAGE_OF_THE_CHECK = '''    if check.kind == CheckKind.LANDING_RECORD.value and check.landing_record is not None:
        return check.landing_record.delivered_stage
'''
CARRIED = ('        if fc_kind == CheckKind.LANDING_RECORD.value and '
           '(fc.get("command") or "expected_exit" in fc):\n')
VERIFY_KIND = '''        if verify_kind == CheckKind.LANDING_RECORD.value:
            raise PlanError(
                f"{stage_ctx}: verify_kind = \\"landing_record\\" is not a verify kind — "
                "the check reads the engine's own records of a landing, "
                "so it is valid only in a [[final_check]]")
'''

#: A table of the kind on a stage, which no stage reads.
TABLE_ON_A_STAGE = '        if s.get("landing_record"):\n'

#: The refusals and the failures of the check (`agentctl/cli_common.py`).
NO_LANDING = "    if not (outcome.landed_head and outcome.landed_base):\n"
NO_RECORD = "    if not path or not digest:\n"
UNREADABLE = '''    except OSError as exc:
        return None, None, f"the landing record {path} cannot be read: {exc.strerror or exc}"
'''
UNREADABLE_RAISED = '''    except RuntimeError as exc:
        return None, None, f"the landing record {path} cannot be read: {exc.strerror or exc}"
'''
NO_STAGE = '''    except KeyError:
        return None, None, f"stage {spec.delivered_stage} does not exist"
'''
NO_STAGE_RAISED = '''    except RuntimeError:
        return None, None, f"stage {spec.delivered_stage} does not exist"
'''
DIGEST_DIFFERS = "    if hashlib.sha256(content).hexdigest() != digest:\n"
NO_PUSH = "    if pushed is None:\n"
OTHER_COMMIT = "    if pushed != outcome.landed_head:\n"
SHORT_FREE_SPACE = "    if short is not None:\n"
INCOMPLETE = '    if not record["complete"]:\n'
NO_ATTEMPT = '    if not record["attempts"]:\n'

#: The readings of the record (`lib/landing_record.py`).
NOT_AN_OBJECT = '        if not isinstance(line, dict) or not isinstance(line.get("kind"), str):\n'
MISSING_READING = '        if "free_bytes" not in line:\n'
MALFORMED_READING = '        if type(line["free_bytes"]) is not int:\n'
NO_COMMIT_OF_A_PUSH = (
    '        if not isinstance(commit, str) or not commit:\n'
    '            raise ReadingError("a pushed line names no commit")\n')
NO_COMMIT_KEPT_EMPTY = (
    '        if not isinstance(commit, str):\n'
    '            raise ReadingError("a pushed line names no commit")\n')
NO_COMMIT_KEPT_NUMBER = (
    '        if not commit:\n'
    '            raise ReadingError("a pushed line names no commit")\n')

#: The command that records a landing (`agentctl/cli_results.py`).
REFUSED_RECORD_STORED = '''            return refuse(f"the landing record {given} cannot be read: {exc.strerror or exc}")
        path, digest = str(Path(given).resolve()), hashlib.sha256(content).hexdigest()
'''
REFUSED_RECORD_KEPT = '''            pass
        path, digest = str(given), "0" * 64
'''
NO_PATH = '''    path, digest = None, None
    given = getattr(args, "landing_record", None)
'''
EARLIER_RECORD_KEPT = '''    path, digest = stage.outcome.landing_record_path, stage.outcome.landing_record_digest
    given = getattr(args, "landing_record", None)
'''
CLOSED_TO_LANDED = "            and not _final_check_reads_landing(state, args.stage)):\n"
CLOSED_TO_LANDED_ONLY = "            and True):\n"

#: The clearing at a new head (`agentctl/cli_results.py`).
NEW_HEAD_KEEPS = '''    if head != previous_head:
        _clear_recorded_landing(stage)
'''
SAME_HEAD = "    if False:\n        _clear_recorded_landing(stage)\n"
RECORD_KEPT = '''    stage.outcome.landing_record_path = None
    stage.outcome.landing_record_digest = None
'''
FREEZE_GATE = '''    return (_landed_spec_for_stage(state, stage_index) is not None
            or _final_check_reads_landing(state, stage_index))
'''
FREEZE_GATE_LANDED_ONLY = "    return _landed_spec_for_stage(state, stage_index) is not None\n"
PROVIDER_BRANCH = '''        if (_final_check_reads_landing(state, stage.index)
                and stage.outcome.delivered_head != previous_token):
            _clear_recorded_landing(stage)
        return
'''
PROVIDER_BRANCH_NO_CLEARING = "        return\n"
READS_ONLY_SUITE_RECORD = '''        or fc.kind == CheckKind.LANDING_RECORD.value and fc.landing_record
        and fc.landing_record.delivered_stage == stage_index
'''

#: The places that read the stage a check of the kind names.
PLACE_ENTRY = '''         *((("landing_record", fc.landing_record.delivered_stage, fc.landing_record.least_free_bytes),)
           if fc.landing_record else ()),
'''
IDENTITY_ENTRY = '''            *(("landing_record", check.landing_record.delivered_stage, check.landing_record.least_free_bytes)
              if check.landing_record else ()))
'''
IDENTITY_ENTRY_CUT = "            )\n"
OPERATIVE_ENTRY = "            _landing_record_key(fc.landing_record),\n"
SURFACE_ENTRY = "         _suite_record_stage(fc.suite_record), _landing_record_key(fc.landing_record))\n"
SURFACE_ENTRY_CUT = "         _suite_record_stage(fc.suite_record))\n"
ASSERTS_LANDING = (
    "    ) or any(fc.kind in KINDS_READING_LANDING for fc in final_check or [])\n")
ASSERTS_ONLY_SUITE_RECORD = (
    "    ) or any(fc.kind in (CheckKind.LANDED.value, CheckKind.SUITE_RECORD.value)\n"
    "             for fc in final_check or [])\n")

READER_MUTANTS = {
    "final_check_digest": (LOADER, "_final_check_place", PLACE_ENTRY, ""),
    "identity": (LOADER, "_final_check_identity", IDENTITY_ENTRY, IDENTITY_ENTRY_CUT),
    "operative_surface": (GATES, "_operative_surface", OPERATIVE_ENTRY, ""),
    "final_check_surface": (GATES, "_final_check_surface", SURFACE_ENTRY, SURFACE_ENTRY_CUT),
}

#: The isolation of the tests: a start outside the helper, a helper that enters no
#: namespace and a fixture that refuses nothing, each in the copy alone.
STARTED_OUTSIDE_HELPER = "import netns_process  # noqa: E402\n"
STARTED_OUTSIDE_HELPER_ADDED = (
    "import netns_process  # noqa: E402\n"
    "import subprocess  # noqa: E402\n"
    "\n"
    'subprocess.run([sys.executable, "-c", "pass"])\n')
NO_NAMESPACE = "    completed = subprocess.run(args, preexec_fn=_enter_namespace, **kwargs)\n"
OUTSIDE_NAMESPACE = "    completed = subprocess.run(args, **kwargs)\n"
REFUSED_CONNECTION = '''    monkeypatch.setattr(socket.socket, "connect", refused)
    monkeypatch.setattr(socket.socket, "connect_ex", refused)
'''

START_OUTSIDE_HELPER_TEST = (
    "test_every_start_of_a_python_process_in_the_tests_of_the_check_goes_through_the_helper")
HELPER_TEST = "test_a_process_started_through_the_helper_reaches_no_listener"


def _mutant(test, change, replacement=""):
    return test, change, replacement


MUTANTS = {
    # Each value: the named test, (file, the function whose body holds the lines, or None for
    # the file's only match, lines), what replaces the lines.
    "the table of the kind beside a check of another kind": _mutant(
        OTHER_KIND_TEST, (LOADER, "_parse_landing_record_spec", TABLE_OF_ANOTHER_KIND),
        "    if False:\n"),
    "a check of the kind without a table": _mutant(
        f"{NAMES_NO_STAGE_TEST}[without-table]",
        (LOADER, "_parse_landing_record_spec", NO_TABLE), "    if False:\n        raise PlanError(\n"),
    "a table that names no stage": _mutant(
        f"{NAMES_NO_STAGE_TEST}[without-delivered-stage]",
        (LOADER, "_parse_landing_record_spec", NAMES_NO_STAGE),
        '    if False:\n        raise PlanError(f"{context}: kind = \\"landing_record\\" names no stage — "\n'),
    "a stage that is not an index": _mutant(
        f"{NOT_AN_INDEX_TEST}[a-truth-value]",
        (LOADER, "_parse_landing_record_spec", NOT_AN_INDEX), NOT_AN_INDEX_AS_NONE),
    "a stage the plan does not hold": _mutant(
        EXISTING_STAGE_TEST, (LOADER, "_parse_landing_record_spec", EXISTING_STAGE),
        "    if False:\n        raise PlanError(\n"
        '            f"{context}: landing_record.delivered_stage'),
    "no least free space": _mutant(
        NO_LEAST_TEST, (LOADER, "_parse_landing_record_spec", NO_LEAST_FREE_SPACE),
        "    if False:\n        raise PlanError(\n"),
    "a least free space that is a word": _mutant(
        f"{NOT_WHOLE_TEST}[many]", (LOADER, "_parse_landing_record_spec", NOT_A_WHOLE_NUMBER),
        "    if False:\n"),
    "a least free space that is not whole": _mutant(
        f"{NOT_WHOLE_TEST}[4.5]", (LOADER, "_parse_landing_record_spec", NOT_A_WHOLE_NUMBER),
        "    if False:\n"),
    "a least free space below zero": _mutant(
        f"{NOT_WHOLE_TEST}[-1]", (LOADER, "_parse_landing_record_spec", NOT_A_WHOLE_NUMBER),
        "    if type(least) is not int:\n"),
    "a command beside the kind": _mutant(
        f"{CARRIED_TEST}[command]", (LOADER, "parse_plan", CARRIED), "        if False:\n"),
    "an expected exit beside the kind": _mutant(
        f"{CARRIED_TEST}[expected_exit]", (LOADER, "parse_plan", CARRIED), "        if False:\n"),
    "a check on an optional stage": _mutant(
        OPTIONAL_STAGE_TEST, (LOADER, "_final_check_delivered_stage", STAGE_OF_THE_CHECK), ""),
    "the kind as a verify kind of a stage": _mutant(
        VERIFY_KIND_TEST, (LOADER, "parse_plan", VERIFY_KIND),
        '        if False:\n            raise PlanError("never")\n'),
    "the table of the kind on a stage": _mutant(
        TABLE_ON_A_STAGE_TEST, (LOADER, "parse_plan", TABLE_ON_A_STAGE), "        if False:\n"),
    "the check with no recorded landing": _mutant(
        NO_LANDING_TEST, (EVALUATION, "_landing_record_check_result", NO_LANDING), "    if False:\n"),
    "a landing stored with no record": _mutant(
        NO_RECORD_TEST, (EVALUATION, "_landing_record_check_result", NO_RECORD), "    if False:\n"),
    "a missing record file": _mutant(
        MISSING_FILE_TEST, (EVALUATION, "_landing_record_check_result", UNREADABLE), UNREADABLE_RAISED),
    "a record file that cannot be read": _mutant(
        CLOSED_FILE_TEST, (EVALUATION, "_landing_record_check_result", UNREADABLE), UNREADABLE_RAISED),
    "a stage the session does not hold": _mutant(
        NO_STAGE_TEST, (EVALUATION, "_landing_record_check_result", NO_STAGE), NO_STAGE_RAISED),
    "the digest of the record": _mutant(
        DIGEST_TEST, (EVALUATION, "_landing_record_check_result", DIGEST_DIFFERS), "    if False:\n"),
    "no commit pushed": _mutant(
        NO_PUSH_TEST, (EVALUATION, "_landing_record_check_result", NO_PUSH), "    if False:\n"),
    "a pushed line that names no commit": _mutant(
        f"{NO_COMMIT_OF_A_PUSH_TEST}[absent]", (READING, "landing", NO_COMMIT_OF_A_PUSH), "        pass\n"),
    "a pushed line that names an empty commit": _mutant(
        f"{NO_COMMIT_OF_A_PUSH_TEST}[empty]", (READING, "landing", NO_COMMIT_OF_A_PUSH), NO_COMMIT_KEPT_EMPTY),
    "a pushed line whose commit is not a word": _mutant(
        f"{NO_COMMIT_OF_A_PUSH_TEST}[a-number]", (READING, "landing", NO_COMMIT_OF_A_PUSH),
        NO_COMMIT_KEPT_NUMBER),
    "another commit than the one landed": _mutant(
        "test_a_landing_of_another_commit_recorded_by_hand_on_the_same_head_fails_on_its_commit",
        (EVALUATION, "_landing_record_check_result", OTHER_COMMIT), "    if False:\n"),
    "the least free space": _mutant(
        f"{FREE_SPACE_TEST}[less]", (EVALUATION, "_landing_record_check_result", SHORT_FREE_SPACE),
        "    if False:\n"),
    "the end of the record": _mutant(
        INCOMPLETE_TEST, (EVALUATION, "_landing_record_check_result", INCOMPLETE), "    if False:\n"),
    "no attempt": _mutant(
        NO_ATTEMPT_TEST, (EVALUATION, "_landing_record_check_result", NO_ATTEMPT), "    if False:\n"),
    "a line that is not an object": _mutant(
        NOT_AN_OBJECT_TEST, (READING, "decode", NOT_AN_OBJECT), "        if False:\n"),
    "a reading missing": _mutant(
        MISSING_READING_TEST, (READING, "landing", MISSING_READING), "        if False:\n"),
    "a reading malformed": _mutant(
        MALFORMED_READING_TEST, (READING, "landing", MALFORMED_READING), "        if False:\n"),
    "a record the engine refused, kept by the landing before": _mutant(
        REFUSED_LATER_TEST, (PRODUCER, "cmd_record_landing", REFUSED_RECORD_STORED),
        REFUSED_RECORD_KEPT),
    "a record the engine refused, stored": _mutant(
        REFUSED_START_TEST, (PRODUCER, "cmd_record_landing", REFUSED_RECORD_STORED),
        REFUSED_RECORD_KEPT),
    "the record of the recording before, kept": _mutant(
        NO_PATH_TEST, (PRODUCER, "cmd_record_landing", NO_PATH), EARLIER_RECORD_KEPT),
    "the command closed to the landed check": _mutant(
        OPEN_TO_THE_KIND_TEST, (PRODUCER, "cmd_record_landing", CLOSED_TO_LANDED),
        CLOSED_TO_LANDED_ONLY),
    "the predicate closed to the kind suite_record": _mutant(
        OPEN_TO_THE_KIND_TEST, (PRODUCER, "_final_check_reads_landing", READS_ONLY_SUITE_RECORD), ""),
    "the landing of a new head kept": _mutant(
        NEW_HEAD_KEPT_TEST, (PRODUCER, "_freeze_delivered_head", NEW_HEAD_KEEPS), SAME_HEAD),
    "the record of a new head kept": _mutant(
        NEW_HEAD_RECORD_TEST, (PRODUCER, "_clear_recorded_landing", RECORD_KEPT), ""),
    "the freeze closed to the landed check": _mutant(
        RECORDED_RESULT_TEST, (PRODUCER, "_needs_delivered_head_freeze", FREEZE_GATE),
        FREEZE_GATE_LANDED_ONLY),
    "the landing of a new token kept": _mutant(
        PROVIDER_TOKEN_TEST, (PRODUCER, "_freeze_delivered_head", PROVIDER_BRANCH),
        PROVIDER_BRANCH_NO_CLEARING),
    "a plan with a check of the kind asserting no landing": _mutant(
        ASSERTS_LANDING_TEST, (STATE, "asserts_landing", ASSERTS_LANDING),
        ASSERTS_ONLY_SUITE_RECORD),
    "a fixture that refuses no connection": _mutant(
        REFUSED_CONNECTION_TEST, (TEST_FILE, None, REFUSED_CONNECTION), ""),
    "a process of the tests started outside the helper": _mutant(
        f"{MUTANTS_FILE}::{START_OUTSIDE_HELPER_TEST}", (TEST_FILE, None, STARTED_OUTSIDE_HELPER),
        STARTED_OUTSIDE_HELPER_ADDED),
    "a helper that enters no namespace": _mutant(
        f"{MUTANTS_FILE}::{HELPER_TEST}", (HELPER, None, NO_NAMESPACE), OUTSIDE_NAMESPACE),
}
for _reader, _change in READER_MUTANTS.items():
    MUTANTS[f"the reader {_reader} closed to the kind suite_record"] = _mutant(
        f"{READER_TEST}[{_reader}]", _change[:3], _change[3])


# --- the namespace of the helper and the starts of the engine in the tests --------------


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


def test_every_start_of_a_python_process_in_the_tests_of_the_check_goes_through_the_helper():
    for name in ("test_final_check_landing_record.py",
                 "test_final_check_landing_record_mutants.py",
                 "test_landed_check_recorded_landing.py"):
        source = (SCRIPTS / "tests" / name).read_text(encoding="utf-8")
        started = _interpreters_started(source)
        assert started == [], f"{name} starts a Python process outside the namespace: {started[0]}"


# --- the copy of the code and its runs ---------------------------------------------


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` with `config.md` beside it, without the compiled bytecode."""
    copy = tmp_path_factory.mktemp("landing-record-check-scratch") / "scripts"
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
        cwd=scratch.parent, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert completed.returncode in (0, 1), completed.stdout[-2000:] + completed.stderr[-2000:]
    OUTPUT.append(completed.stdout[-4000:])

    def named(outcome: str) -> "set[str]":
        return {line.split("::", 1)[1].split(" - ")[0].split()[0]
                for line in completed.stdout.splitlines() if line.startswith(outcome)}

    return named("FAILED "), named("PASSED ")


@pytest.fixture(scope="session")
def green(scratch) -> "set[str]":
    """The tests green on the copy with nothing rewritten: the whole file of the check
    and the tests of the isolation, and no failure among them."""
    failed, passed = _run(scratch, [TEST_FILE, f"{MUTANTS_FILE}::{START_OUTSIDE_HELPER_TEST}",
                                     f"{MUTANTS_FILE}::{HELPER_TEST}"])
    assert not failed and passed, OUTPUT[-1][-3000:]
    return passed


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
        rewritten_text = original.replace(lines, replacement)
    else:
        start = original.index(f"def {function}(")
        head, body = original[:start], original[start:]
        assert lines in body, (file, function)
        rewritten_text = head + body.replace(lines, replacement, 1)
    try:
        mutated.write_text(rewritten_text, encoding="utf-8")
        yield
    finally:
        mutated.write_text(original, encoding="utf-8")


def named_tests() -> "list[str]":
    """Repository-relative ids of the tests that must kill a mutant."""
    return sorted({test if "::" in test else f"{TEST_FILE}::{test}"
                   for test, _, _ in MUTANTS.values()})


def rewritten_files() -> "list[str]":
    """Repository-relative files the catalogue rewrites."""
    return sorted({change[0] for _, change, _ in MUTANTS.values()})


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_mutant(mutant, scratch, green):
    test, change, replacement = MUTANTS[mutant]
    file = TEST_FILE if "::" not in test else test.split("::", 1)[0]
    test = test.split("::", 1)[-1]
    assert test in green, test
    with _without(scratch, change, replacement):
        failed, _ = _run(scratch, [f"{file}::{test}"])
    assert failed == {test}, OUTPUT[-1][-3000:]


def test_the_control_is_green_on_the_untouched_copy(green):
    assert f"{NAMES_NO_STAGE_TEST}[without-delivered-stage]" in green
