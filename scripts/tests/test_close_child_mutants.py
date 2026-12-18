"""One mutant per refusal of `close-child`: a scratch copy of the delivered `scripts/`
directory with that refusal removed makes exactly that refusal's test red, while the tests
of the other four refusals and of the closure record stay green. A copy with nothing removed
runs the six tests green.

The copy is made once per session under pytest's temporary directory and removed afterwards;
each mutant changes one line of the copy's `agentctl/cli_control.py` and puts the line back.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_close_child import REFUSALS, REFUSAL_TESTS  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
MUTATED = Path("agentctl") / "cli_control.py"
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
RUN_TIMEOUT_S = 600


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` without the tests and the compiled bytecode."""
    copy = tmp_path_factory.mktemp("close-child-scratch") / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    (copy / "tests" / "fixtures").mkdir(parents=True)
    for name in ("test_close_child.py", "fixtures/plan_two_stage.toml"):
        shutil.copy2(Path(__file__).parent / name, copy / "tests" / name)
    yield copy
    shutil.rmtree(copy.parent, ignore_errors=True)


def run_tests(scratch: Path) -> "dict[str, str]":
    """Test name -> `passed` or `failed`, for the six tests of the scratch copy."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=no", "-rf",
         str(scratch / "tests" / "test_close_child.py"), "-k", "refuses or closure_record"],
        cwd=scratch, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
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


def test_the_untouched_copy_runs_the_six_tests_green(scratch):
    assert run_tests(scratch) == {test: "passed" for test in GUARD_TESTS}
