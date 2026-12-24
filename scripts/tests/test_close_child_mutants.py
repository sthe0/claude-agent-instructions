"""One mutant per refusal of a closed child and per change of the transcript lookup: a
scratch copy of the delivered `scripts/` directory with that change removed makes exactly
the test of the change red, while a copy with nothing removed runs the same tests green.

The copy is made once per session under pytest's temporary directory and removed afterwards;
each mutant changes the lines of one command or lookup in the copy and puts them back.

* each refusal of `close-child` (`agentctl/cli_control.py`): one of the six tests of the
  command turns red;
* each command that refuses a closed child (`start`, the plugin, ledger, question and order
  writers, `submit-plan`, `present-plan`, `confirm-delivery`): with the store's guard
  removed as well, the test of that command turns red; without its refusal alone, the
  command reaches a save that the store refuses, and `present-plan` and `confirm-delivery`
  write their stamp first, the one only through a delivery channel that answers;
* `pr-round` (`agentctl/pr_round.py`): the lock it takes before it reads the state is a
  file of the state directory, so without its refusal the table test finds that file in a
  closed child's directory;
* the judge of a linked child's act (`agentctl/cli_common.py`, `judge_on_parent`): the lock it
  takes on the child's parent is a file of the state directory too, so without the read of the
  parent's record that comes first, the test of an act of a child of a closed child finds that
  file in the closed child's directory; and without the condition on the record that is read
  again under the lock, the judge runs for a parent closed while the lock was being taken;
* the store's refusal of a save over a closed record (`agentctl/store.py`): without it the
  four commands that reach their save, a state read before the closure and a resumed child
  closed after its load are saved over the closed record;
* the second way of the transcript lookup and the rank of a refusal in the publication gate:
  the test of the lookup or of the gate turns red.
"""
from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_close_child import (  # noqa: E402
    REACHES_SAVE, REFUSALS, REFUSAL_TESTS, STAMP_WRITERS, WRITERS)

SCRIPTS = Path(__file__).resolve().parent.parent
MUTATED = Path("agentctl") / "cli_control.py"
STORE_FILE = "agentctl/store.py"
CHECK_LINE = {
    "no-resolved-sibling": '    "no-resolved-sibling": _no_resolved_sibling,\n',
    "already-closed": '    "already-closed": _already_closed,\n',
    "already-resolved": '    "already-resolved": _already_resolved,\n',
    "not-a-child": '    "not-a-child": _not_a_child,\n',
    "conversation-still-running": '    "conversation-still-running": _conversation_still_running,\n',
}
GUARD_TESTS = (
    "test_closure_record_is_copied_before_the_node_changes",
    *(REFUSAL_TESTS[refusal] for refusal in REFUSALS),
)
COMMAND_TESTS = "test_close_child.py"
GATES_TESTS = "test_linked_child_gates.py"
#: The refusal of a closed child as the three modules that hold it spell it.
REFUSAL = (
    "    refused = closed_child_refusal(state)\n"
    "    if refused is not None:\n"
    "        return refused\n"
)
BAG_REFUSAL = (
    "    if (refused := _closed_child(store, args.session)) is not None:\n"
    "        return refused\n"
)
START_REFUSAL = (
    "    refused = closed_child_refusal(existing)\n"
    "    if refused is not None:\n"
    "        return refused\n"
)
PR_ROUND_REFUSAL = (
    "    if (refused := closed_child_refusal(_require(store, args.session))) is not None:\n"
    "        return refused\n"
)
SEARCH_REFUSAL = (
    "    closed = closed_child_refusal(state)\n"
    "    if closed is not None:\n"
    "        return closed\n"
)
#: The read of the parent's record that precedes the lock of the parent, with the comment
#: that tells it from the read under the lock.
PARENT_READ = (
    "        # The lock is a file beside the parent's record, so a parent that is absent or closed\n"
    "        # is left before the lock is taken.\n"
    "        parent = store.load(parent_id)\n"
    "        if parent is None or parent.node == Node.CLOSED.value:\n"
    "            return\n"
)
#: command -> (file, function, the refusal's lines)
WRITER_CHANGES = {
    "start": ("agentctl/cli_session.py", "cmd_start", START_REFUSAL),
    "submit-plan": ("agentctl/cli_plan.py", "cmd_submit_plan", REFUSAL),
    "present-plan": ("agentctl/cli_plan.py", "cmd_present_plan", REFUSAL),
    "plan-review": ("agentctl/cli_review.py", "cmd_plan_review", REFUSAL),
    **{command: ("agentctl/cli_session.py", f"cmd_{command.replace('-', '_')}", REFUSAL)
       for command in WRITERS if command.startswith(("plugin-", "ledger-"))},
    "confirm-delivery": ("agentctl/cli_plan.py", "cmd_confirm_delivery", REFUSAL),
    **{command: ("agentctl/cli_questions.py", f"cmd_{command.replace('-', '_')}", BAG_REFUSAL)
       for command in WRITERS if command.startswith(("question-", "order-"))},
    "order-search": ("agentctl/cli_order.py", "cmd_order_search", SEARCH_REFUSAL),
}
#: The store's refusal of a save over a closed record (`agentctl/store.py`).
STORE_GUARD = (
    "        if not _replacing_closed.get():\n"
    "            on_disk = self.load(state.session_id)\n"
    "            if on_disk is not None and on_disk.node == Node.CLOSED.value:\n"
    "                raise ClosedChildSave(on_disk)\n"
)
TABLE_TEST = "test_no_command_moves_a_closed_child"
PARENT_TEST = "test_an_act_of_a_child_of_a_closed_child_adds_no_file_beside_its_record"
#: The condition on the parent's record that is read again under the lock, and the same
#: condition without its clause for a closed parent.
PARENT_RECHECK = (
    "            parent = store.load(parent_id)\n"
    "            if parent is None or parent.node == Node.CLOSED.value:\n"
    "                return\n"
)
PARENT_RECHECK_OPEN_ONLY = (
    "            parent = store.load(parent_id)\n"
    "            if parent is None:\n"
    "                return\n"
)
RACE_TEST = "test_a_parent_closed_before_the_judge_takes_its_lock_is_not_judged"
WRITER_TEST = "test_writer_refuses_a_closed_child"
ARM_TEST = "test_without_its_own_refusal_the_store_stops_the_writer"
STAMP_WRITER_TEST = "test_without_its_own_refusal_a_stamp_writer_writes_only_its_stamp"
SAVE_TESTS = {
    "test_no_command_moves_a_closed_child[False]",
    "test_no_command_moves_a_closed_child[True]",
    "test_store_refuses_the_save_of_a_closed_record",
    "test_store_saves_the_transitions_out_of_and_into_a_closed_record",
    "test_store_refuses_a_state_read_before_the_closure",
    "test_a_resumed_child_closed_after_its_load_is_not_saved_over",
    *("test_command_reaching_its_save_changes_no_file_of_a_closed_child"
      f"[{command}]" for command in REACHES_SAVE),
    *(f"{ARM_TEST}[{command}]" for command in WRITERS),
    *(f"{STAMP_WRITER_TEST}[{command}]" for command in STAMP_WRITERS),
}
STAMP_TEST = "test_confirm_delivery_leaves_no_stamp_for_a_closed_child"
CHANNEL_STAMP_TEST = "test_present_plan_leaves_no_stamp_for_a_closed_child_when_a_channel_answers"
LOOKUP = ("lib/engine_session_binding.py", (
    "    found = _newest_transcript(own)\n"
    "    if found is not None:\n"
    "        return found\n"
), (
    "    if own:\n"
    "        return _newest_transcript(own)\n"
))
RANK = ("agentctl/cli_plan.py", (
    "    **dict.fromkeys(writer_pass.REFUSING_STRENGTHS, 1),\n"
    "    writer_pass.UNREADABLE: 2,\n"
), "    writer_pass.UNREADABLE: 1,\n")
OUTPUT_KEEP = 6000
RANK_TEST = "test_publication_gate_refuses_on_a_refusal_read_in_a_readable_transcript"
LOOKUP_TEST = "test_lookup_takes_the_second_way_when_the_first_names_no_transcript"
RUN_TIMEOUT_S = 600
#: The tail of the output of the last run of the copy, shown with a failed assertion.
OUTPUT: "list[str]" = []


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` with `config.md` beside it, without the compiled bytecode."""
    copy = tmp_path_factory.mktemp("close-child-scratch") / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copy2(SCRIPTS.parent / "config.md", copy.parent / "config.md")
    yield copy
    shutil.rmtree(copy.parent, ignore_errors=True)


def _failed(scratch: Path, arguments: "list[str]") -> "set[str]":
    """The tests a run of the scratch copy reports as failed."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", "-rf",
         *arguments],
        cwd=scratch, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert completed.returncode in (0, 1), completed.stdout[-2000:] + completed.stderr[-2000:]
    OUTPUT.append(completed.stdout[-OUTPUT_KEEP:])
    return {line.split("::", 1)[1].split(" - ")[0].split()[0]
            for line in completed.stdout.splitlines() if line.startswith("FAILED ")}


def run_tests(scratch: Path) -> "dict[str, str]":
    """Test name -> `passed` or `failed`, for the six tests of the scratch copy."""
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=no", "-rf",
         str(scratch / "tests" / COMMAND_TESTS), "-k", "test_refuses_ or closure_record"],
        cwd=scratch, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert completed.returncode in (0, 1), completed.stdout[-2000:] + completed.stderr[-2000:]
    failed = {line.split("::", 1)[1].split(" - ")[0].split()[0]
              for line in completed.stdout.splitlines() if line.startswith("FAILED ")}
    tail = completed.stdout.splitlines()[-1]
    assert tail.startswith(("6 passed", "1 failed", "2 failed")), tail + "\n" + completed.stdout[-1500:]
    return {test: "failed" if test in failed else "passed" for test in GUARD_TESTS}


@pytest.mark.parametrize("refusal", REFUSALS)
def test_without_one_refusal_only_its_own_test_is_red(scratch, refusal):
    mutated = scratch / MUTATED
    original = mutated.read_text(encoding="utf-8")
    assert original.count(CHECK_LINE[refusal]) == 1
    try:
        mutated.write_text(original.replace(CHECK_LINE[refusal], ""), encoding="utf-8")
        outcomes = run_tests(scratch)
    finally:
        mutated.write_text(original, encoding="utf-8")

    assert outcomes == {
        test: "failed" if test == REFUSAL_TESTS[refusal] else "passed" for test in GUARD_TESTS}


@contextmanager
def _without(scratch: Path, change: "tuple", replacement: str = ""):
    """Rewrites `change`'s lines in the copy for the body of the `with` block, then restores
    them. With `function`, the lines are the first match inside that function's body;
    without it, the file's only match."""
    file, function, lines = change
    mutated = scratch / file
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


def _failed_k(scratch: Path, test_file: str, expression: str) -> "set[str]":
    """The tests of one file a run of the copy reports as failed, among those `expression` selects."""
    return _failed(scratch, [str(Path("tests") / test_file), "-k", expression])


def _node(test_file: str, test: str) -> "list[str]":
    return [str(Path("tests") / test_file) + "::" + test]


@pytest.mark.parametrize("command", WRITERS, ids=WRITERS)
def test_without_its_refusal_the_writer_changes_a_closed_child(scratch, command):
    """With the command's refusal gone, the store's refusal alone keeps the closed child as it
    was; so the mutant takes the store's guard away with the refusal, and then the command
    writes for the closed child."""
    file, function, lines = WRITER_CHANGES[command]
    test = f"{WRITER_TEST}[{command}]"
    with _without(scratch, (STORE_FILE, None, STORE_GUARD)), \
            _without(scratch, (file, function, lines)):
        failed = _failed(scratch, _node(COMMAND_TESTS, test))

    assert failed == {test}


def test_without_the_store_guard_nothing_stops_a_save_over_a_closed_record(scratch):
    """Without the guard, the four commands that reach their save, every writer whose own
    refusal is gone in the run, and a state read before the closure are saved over the
    closed record."""
    with _without(scratch, (STORE_FILE, None, STORE_GUARD)):
        failed = _failed_k(scratch, COMMAND_TESTS, TABLE_TEST + " or reaching_its_save or "
                          "refuses_the_save_of or transitions_out_of or state_read_before or "
                          "resumed_child_closed or " + ARM_TEST + " or stamp_writer_writes")

    assert failed == SAVE_TESTS


def test_without_its_refusal_confirm_delivery_writes_its_stamp(scratch):
    with _without(scratch, WRITER_CHANGES["confirm-delivery"]):
        failed = _failed_k(scratch, COMMAND_TESTS, "confirm_delivery or writer_refuses_a_closed_child")

    assert failed == {STAMP_TEST, f"{WRITER_TEST}[confirm-delivery]"}
    assert "AssertionError: confirm-delivery wrote its stamp for the closed child" in OUTPUT[-1]


def test_without_its_refusal_present_plan_writes_its_stamp(scratch):
    """The row of the writer test is red for the stamp it wrote, which only a channel
    that answers can have written, not for the text of its answer."""
    with _without(scratch, WRITER_CHANGES["present-plan"]):
        failed = _failed_k(scratch, COMMAND_TESTS, "present_plan or writer_refuses_a_closed_child")

    assert failed == {CHANNEL_STAMP_TEST, f"{WRITER_TEST}[present-plan]"}
    assert "AssertionError: present-plan wrote its stamp for the closed child" in OUTPUT[-1]


@pytest.mark.parametrize("if_absent", ["if_absent0", "if_absent1"])
def test_without_its_refusal_start_answers_for_a_closed_child(scratch, if_absent):
    """As for the writers: the store's refusal alone still stops `start`, so the mutant takes
    the guard away with the refusal."""
    test = f"test_start_refuses_a_closed_child[{if_absent}]"
    with _without(scratch, (STORE_FILE, None, STORE_GUARD)), \
            _without(scratch, WRITER_CHANGES["start"], ""):
        failed = _failed(scratch, _node(COMMAND_TESTS, test))

    assert failed == {test}


def test_without_its_refusal_pr_round_locks_the_state_directory_of_a_closed_child(scratch):
    """`pr-round` takes the session's lock before it reads the state, and the lock is a file
    in the state directory: only the command's own refusal keeps it out of a closed child's."""
    with _without(scratch, ("agentctl/pr_round.py", "cmd_pr_round", PR_ROUND_REFUSAL)):
        failed = _failed(scratch, _node(COMMAND_TESTS, TABLE_TEST))

    assert failed == {f"{TABLE_TEST}[False]", f"{TABLE_TEST}[True]"}


def test_without_the_read_before_the_lock_the_judge_locks_a_closed_parent(scratch):
    """The judge of a linked child's act takes the lock of the child's parent, and the lock
    is a file in the state directory: only the read of the parent's record that comes
    first keeps it out of a closed child's."""
    with _without(scratch, ("agentctl/cli_common.py", "judge_on_parent", PARENT_READ)):
        failed = _failed(scratch, _node(COMMAND_TESTS, PARENT_TEST))

    assert failed == {PARENT_TEST}


def test_without_the_condition_under_the_lock_a_parent_closed_meanwhile_is_judged(scratch):
    """The record of the parent is read again under the lock: only the condition on that read
    keeps the judge from a parent that was closed while the lock was being taken."""
    with _without(scratch, ("agentctl/cli_common.py", "judge_on_parent", PARENT_RECHECK),
                  PARENT_RECHECK_OPEN_ONLY):
        failed = _failed(scratch, _node(COMMAND_TESTS, RACE_TEST))

    assert failed == {f"{RACE_TEST}[True]"}


@pytest.mark.parametrize(
    "change, test",
    [(LOOKUP, LOOKUP_TEST), (RANK, RANK_TEST)],
    ids=["lookup-second-way", "gate-rank-of-a-refusal"],
)
def test_without_its_change_the_lookup_or_the_gate_loses_it(scratch, change, test):
    file, lines, replacement = change
    mutated = scratch / file
    original = mutated.read_text(encoding="utf-8")
    assert original.count(lines) == 1
    try:
        mutated.write_text(original.replace(lines, replacement), encoding="utf-8")
        failed = _failed(scratch, _node(GATES_TESTS, test))
    finally:
        mutated.write_text(original, encoding="utf-8")

    assert failed == {test}


def test_the_untouched_copy_runs_the_tests_green(scratch):
    assert run_tests(scratch) == {test: "passed" for test in GUARD_TESTS}
    command_tests = [f"{WRITER_TEST}[{command}]" for command in WRITERS] + [
        "test_start_refuses_a_closed_child", STAMP_TEST, CHANNEL_STAMP_TEST,
        *(f"{STAMP_WRITER_TEST}[{command}]" for command in STAMP_WRITERS)]
    for test_file, names in ((COMMAND_TESTS, command_tests), (GATES_TESTS, [RANK_TEST, LOOKUP_TEST])):
        failed = _failed(scratch, [str(Path("tests") / test_file), "-k", " or ".join(names)])
        assert failed == set(), OUTPUT[-1]
