"""One mutant per refusal of `run-final-checks`, one for each line of its run that the
tests pin (the event it appends, its exit codes on the last line and on a refusal, its
run after a refused check, its count of equal checks read from the calls of a stand-in
and from the marks a command leaves, the cache it leaves as it was and the commands of
verification of stages it does not run), and one for each sentence of the manual.
A scratch copy of the delivered `scripts/` directory with that piece
rewritten makes the named test of the command red, while on an untouched copy every
named test passes.

The suite of the copy is started outside the namespace: the tests of the copy start
each process of the engine through the helper that isolates it, and the kernel refuses
a second namespace made inside the first.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import netns_process  # noqa: E402
import test_manual_run_final_checks as manual  # noqa: E402

RUN_TIMEOUT_S = 600
COMMAND_FILE = "tests/test_run_final_checks.py"
MANUAL_TEST_FILE = "tests/test_manual_run_final_checks.py"
SOURCE = "agentctl/cli_run_checks.py"
MANUAL_SOURCE = "agentctl/README.md"
OUTPUT_KEEP = 4000
OUTPUT: "list[str]" = []

EVENT_TEST = "test_the_installed_checks_pass_each_on_its_own_line_and_the_run_is_kept_in_the_history"
FAILED_TEST = "test_a_failed_check_gives_the_exit_code_1_and_the_run_goes_on"
EQUAL_TEST = "test_equal_checks_run_once_and_checks_that_differ_run_each"
MARK_TEST = ("test_a_command_leaves_one_mark_for_two_equal_checks_and_two_for_checks_"
             "differing_in_one_part")
AFTER_RUN_TEST = ("test_after_a_run_the_final_verification_decides_each_check_as_it_would_have_"
                  "without_the_run")
GOES_ON_TEST = "test_a_refused_check_does_not_stop_the_run_and_the_next_check_runs"
DIGEST_TEST = "test_a_file_with_another_digest_than_the_plan_the_session_accepted_is_refused"
NODE_TEST = "test_the_plan_installed_on_a_session_at_another_node_is_refused_with_the_flag"
CLOSED_TEST = "test_a_plan_file_on_a_closed_session_is_refused"
LOADER_TEST = "test_a_file_the_loader_refuses_is_refused_on_an_open_session"
MANUAL_TEST = "test_the_manual_holds_each_sentence_of_the_command"

LOADER = '''    except (PlanError, OSError) as exc:
        return "", "", [], f"the plan file '{args.plan}' was refused by the loader: {exc}"
'''
LOADER_SWALLOWED = '''    except (PlanError, OSError):
        return "file", "", [], None
'''
READ_REFUSAL = '''    verdict, failure, refusal = _landing_record_check_result(state, fc.landing_record)
    if refusal is not None:
        return REFUSED, refusal
'''
READ_STOPPED = '''    verdict, failure, refusal = _landing_record_check_result(state, fc.landing_record)
    if refusal is not None:
        raise SystemExit(f"run-final-checks: refused: {refusal}")
'''

#: name of the mutant: ((file, function or None, delivered lines), their replacement,
#: file of the named test, its name, the reason only the command gives).
MUTANTS = {
    "digest-refusal": ((SOURCE, "_load_checks",
                        "    if (state.node in INSTALLED_NODES and state.accepted_plan_digest\n"
                        "            and state.accepted_plan_digest != digest):\n"),
                       "    if False:\n", COMMAND_FILE, DIGEST_TEST, "NOT RUN: a check with a command runs only with --installed"),
    "node-refusal": ((SOURCE, "_load_checks", "    if state.node not in INSTALLED_NODES:\n"),
                     "    if False:\n", COMMAND_FILE, NODE_TEST, "form=installed plan="),
    "closed-session-refusal": ((SOURCE, "_load_checks", "    if state.node == Node.CLOSED.value:\n"),
                               "    if False:\n", COMMAND_FILE, CLOSED_TEST, "(1, '')"),
    "loader-refusal": ((SOURCE, "_load_checks", LOADER), LOADER_SWALLOWED,
                       COMMAND_FILE, LOADER_TEST, "form=file plan= started="),
    "event-without-its-checks": ((SOURCE, "cmd_run_final_checks",
                                 "              exit_code=exit_code, checks=recorded)\n"),
                                "              exit_code=exit_code, checks=[])\n",
                                COMMAND_FILE, EVENT_TEST, "{'checks': []} !="),
    "last-line-with-another-exit-code": ((SOURCE, "cmd_run_final_checks",
                                          'f"run-final-checks: form={form} plan={digest} started={started} exit={exit_code} "\n'),
                                         'f"run-final-checks: form={form} plan={digest} started={started} exit=0 "\n',
                                         COMMAND_FILE, FAILED_TEST, "exit=1"),
    "refusal-on-another-exit-code": ((SOURCE, "_refusal", "    return _answer(state, 2, ["),
                                     "    return _answer(state, 1, [",
                                     COMMAND_FILE, DIGEST_TEST, "run-final-checks: refused"),
    "run-stopped-by-a-refused-check": ((SOURCE, "_read", READ_REFUSAL), READ_STOPPED,
                                      COMMAND_FILE, GOES_ON_TEST, "run-final-checks: refused"),
    "equal-checks-run-again": ((SOURCE, "_run_with_command",
                               "        if decision.decision == check_cache.DEDUP:\n"),
                              "        if False:\n", COMMAND_FILE, EQUAL_TEST, "('false', 1)"),
    "equal-checks-marked-twice": ((SOURCE, "_run_with_command",
                                  "        if decision.decision == check_cache.DEDUP:\n"),
                                 "        if False:\n", COMMAND_FILE, MARK_TEST, "('mark-1', 2)"),
    "stage-command-run": ((SOURCE, "_run_with_command",
                          "    decisions = {d.spec.id: d for d in check_cache.decide(list(specs.values()), {})}\n"),
                         "    for command in sorted(stage_commands):\n"
                         "        _run_check(command, 0, runner, cwd=next(iter(specs.values())).venue)\n"
                         "    decisions = {d.spec.id: d for d in check_cache.decide(list(specs.values()), {})}\n",
                         COMMAND_FILE, MARK_TEST, "the command of verification of a stage left"),
    "cache-shortened-by-a-run": ((SOURCE, "cmd_run_final_checks", "    store.save(state)\n"),
                                "    state.check_cache.pop(next(iter(state.check_cache)), None)\n"
                                "    store.save(state)\n",
                                COMMAND_FILE, AFTER_RUN_TEST, "Right contains 1 more item"),
}
for _place, _sentence in enumerate(manual.SENTENCES):
    MUTANTS[f"manual-sentence-{_place}"] = (
        (MANUAL_SOURCE, None, _sentence), "", MANUAL_TEST_FILE, MANUAL_TEST, _sentence)


def named_tests() -> "list[str]":
    """Repository-relative ids of the tests that must kill a mutant."""
    return sorted({f"scripts/{file}::{test}" for _, _, file, test, _ in MUTANTS.values()})


def rewritten_files() -> "list[str]":
    """Repository files the catalogue rewrites."""
    return sorted({"scripts/" + change[0] for change, *_ in MUTANTS.values()})


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` with `config.md` beside it, without the compiled bytecode."""
    copy = tmp_path_factory.mktemp("final-checks-scratch") / "scripts"
    shutil.copytree(Path(__file__).resolve().parent.parent, copy,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copy2(Path(__file__).resolve().parent.parent.parent / "config.md", copy.parent / "config.md")
    yield copy
    shutil.rmtree(copy.parent, ignore_errors=True)


def _run(scratch: Path, node: str) -> "tuple[int, int]":
    """Counts of the tests a run of the scratch copy reports as failed and as passed."""
    done = netns_process.run_outside(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", node],
        cwd=scratch, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert done.returncode in (0, 1), done.stdout[-2000:] + done.stderr[-2000:]
    OUTPUT.append(done.stdout[-OUTPUT_KEEP:] + done.stderr[-OUTPUT_KEEP:])
    return (int(re.search(r"(\d+) failed", done.stdout).group(1)) if " failed" in done.stdout else 0,
            int(re.search(r"(\d+) passed", done.stdout).group(1)) if " passed" in done.stdout else 0)


@contextmanager
def _rewritten(scratch: Path, change: "tuple", replacement: str):
    """Rewrites `change`'s lines in the copy for the body of the `with` block, then restores
    them. With a function, the lines are its first match; without it, the file's only match."""
    file, function, lines = change
    mutated = scratch / file
    original = mutated.read_text(encoding="utf-8")
    if function is None:
        assert original.count(lines) == 1, file
        rewritten = original.replace(lines, replacement)
    else:
        start = original.index(f"def {function}(")
        tail = original.find("\ndef ", start + 1)
        end = len(original) if tail < 0 else tail
        body = original[start:end]
        assert body.count(lines) == 1, (file, function)
        rewritten = original[:start] + body.replace(lines, replacement, 1) + original[end:]
    try:
        mutated.write_text(rewritten, encoding="utf-8")
        yield
    finally:
        mutated.write_text(original, encoding="utf-8")


def _expected(test: str) -> "tuple[int, int]":
    """The failures and the passes the named test shows when its mutant is in place."""
    return (1, len(manual.SENTENCES) - 1) if test == MANUAL_TEST else (1, 0)


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_mutant(mutant, scratch, green):
    change, replacement, file, test, reason = MUTANTS[mutant]
    assert f"{file}::{test}" in green
    with _rewritten(scratch, change, replacement):
        failed, passed = _run(scratch, f"{file}::{test}")
    assert (failed, passed) == _expected(test), OUTPUT[-1][-2500:]
    assert reason in OUTPUT[-1], OUTPUT[-1][-2500:]


def test_the_named_tests_pass_on_the_untouched_copy(green):
    assert {f"{COMMAND_FILE}::{EVENT_TEST}", f"{COMMAND_FILE}::{GOES_ON_TEST}",
            f"{MANUAL_TEST_FILE}::{MANUAL_TEST}"} <= green


@pytest.fixture(scope="session")
def green(scratch) -> "set[str]":
    """The tests green on the copy with nothing rewritten, each named by its file and its name."""
    passed: "set[str]" = set()
    for file in (COMMAND_FILE, MANUAL_TEST_FILE):
        done = netns_process.run_outside(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", "-rA", file],
            cwd=scratch, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
        assert done.returncode == 0, done.stdout[-3000:]
        for line in done.stdout.splitlines():
            if line.startswith("PASSED "):
                passed.add(f"{file}::{line.split('::', 1)[1].split(' ')[0].split('[')[0]}")
    return passed
