"""The manual names the command that runs the final checks before their record, and
the command runs as the manual prints it."""
from __future__ import annotations

import re
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import netns_process  # noqa: E402
from agentctl import toml_emit  # noqa: E402
from agentctl.state import Node  # noqa: E402
import test_final_check_landing_record as recorded  # noqa: E402
import test_run_final_checks as checks  # noqa: E402
from test_land_branch_landing_record import world  # noqa: E402,F401
from test_run_final_checks import repo  # noqa: E402,F401

MANUAL = Path(__file__).resolve().parent.parent / "agentctl" / "README.md"
COMMAND = "run-final-checks --session <session id>"
WITH_A_PLAN = f"python3 scripts/agentctl-cli.py {COMMAND} --plan <plan.toml>"
INSTALLED = f"python3 scripts/agentctl-cli.py {COMMAND} --installed"
SECTION = "### Final checks before their record"
KIND_SECTION = "### Recorded-landing checks"

#: Each sentence of the manual that the command keeps true: its two forms, its flag,
#: its four refusals, its three exit codes, its run after a refused check and its two
#: moments. The mutants of the manual remove each one from the manual in turn.
SENTENCES = (
    WITH_A_PLAN,
    INSTALLED,
    "keeps no rule of its own about a check",
    "**Four refusals.**",
    "a plan file whose digest differs from the digest of the plan the session accepted",
    "the plan installed on a session at another node, given with the flag",
    "a plan file given without the flag on a closed session",
    "a plan file the loader refuses, given without the flag",
    "The exit code is `0` when every check passed or was not run",
    "`1` when a check failed, was refused or could not end",
    "`2` when the command was refused",
    "A refused or failed check does not stop the run",
    "with `--installed` before a stage is recorded as passed by `record-result`",
    "without the flag on a plan file before the approval of a plan",
    "`final_checks_run`",
)


def _manual() -> str:
    return MANUAL.read_text(encoding="utf-8")


def _section(heading: str) -> str:
    readme = _manual()
    assert heading in readme, heading
    return readme.split(heading, 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]


def _printed(block: str, session_id: str, tmp_path, plan=None):
    """The command as the manual prints it, with the engine of this tree and its
    placeholders filled, run as its own process through the helper that isolates it."""
    filled = (block.replace("python3 ", f"{sys.executable} ", 1)
              .replace("scripts/agentctl-cli.py", str(recorded.ENGINE))
              .replace("<session id>", session_id))
    if plan is not None:
        filled = filled.replace("<plan.toml>", str(plan))
    checks._namespace()
    done = netns_process.run(
        shlex.split(filled), env=checks._environment(tmp_path), capture_output=True,
        text=True, timeout=checks.RUN_TIMEOUT_S)
    return SimpleNamespace(code=done.returncode, lines=done.stderr)


def test_the_command_stands_in_the_three_places_of_the_manual():
    recorded_landing = _manual().split("**Recorded landing (`record-landing`).**", 1)[1]
    assert "run-final-checks" in recorded_landing.split("\n\n", 1)[0]
    assert "run-final-checks" in _section(KIND_SECTION)

    section = _section("### Suite-record checks")
    blocks = re.findall(r"```bash\n(.*?)\n```", section, flags=re.S)
    assert [block.rsplit(" ", 1)[-1] for block in blocks] == ["<plan.toml>", "--installed"]
    assert WITH_A_PLAN in blocks and INSTALLED in blocks
    assert "python3 - <<" not in section, "the recipe stands in the place of the command"
    assert "The run before a stage is recorded as passed.**" in section


@pytest.mark.parametrize("sentence", SENTENCES)
def test_the_manual_holds_each_sentence_of_the_command(sentence):
    manual = _manual() if sentence in (WITH_A_PLAN, INSTALLED) else _section(SECTION)
    assert sentence in manual, f"the manual does not hold: {sentence}"


def test_the_command_with_its_flag_runs_as_printed_before_a_stage_is_recorded(repo, tmp_path):
    """The root runs the installed checks before the record of a stage: on a session
    at EXECUTING whose checks pass, the line of the manual ends on exit 0, with one line
    for each installed check."""
    command_checks = checks._checks({"label": "green"}, {"label": "code", "command": "exit 3",
                                                          "expected_exit": 3})
    recorded._store(tmp_path).save(checks._session(repo, command_checks, digest="a" * 64))

    done = _printed(INSTALLED, checks.SID, tmp_path)

    assert done.code == 0, done.lines
    assert [line for line in done.lines.splitlines() if line.startswith("final_check:")] == [
        "final_check:1 'green' PASSED", "final_check:2 'code' PASSED"]
    assert "form=installed" in done.lines and "exit=0 not_run=0" in done.lines


def test_the_command_without_its_flag_runs_as_printed_in_the_place_of_the_recipe(world, tmp_path):
    """The author runs the command on a plan file before its approval: on a session that
    has accepted no plan and holds a recorded landing, the line of the manual ends on
    exit 0 and names the check of the file as passed."""
    landing = recorded._landed(world, tmp_path, [recorded._check()])
    plan = tmp_path / "plan.toml"
    plan.write_text(toml_emit.dumps(recorded._plan({
        "kind": "landing_record",
        "landing_record": {"delivered_stage": 1, "least_free_bytes": 1},
    })), encoding="utf-8")
    store = recorded._store(tmp_path)
    state = replace(store.load(recorded.SID), session_id=checks.SID, node=Node.PLAN_READY.value,
                    accepted_plan_digest=None)
    state.check_invariants()
    store.save(state)

    done = _printed(WITH_A_PLAN, checks.SID, tmp_path, plan)

    assert done.code == 0, done.lines
    assert done.lines.splitlines()[0].startswith("final_check:1 'stage 1' PASSED"), done.lines
    assert f"form=file plan={recorded._digest(plan)} " in done.lines
