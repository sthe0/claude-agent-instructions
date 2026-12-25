"""The way of a landing in one line: the tool, the command that records, the check of the
final verification, and the command that runs the checks before their record."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentctl import toml_emit  # noqa: E402
import test_final_check_landing_record as recorded  # noqa: E402
import test_run_final_checks as checks  # noqa: E402
from test_land_branch_landing_record import world  # noqa: E402,F401

SHORT = "an attempt of the landing started with"


def _plan_file(tmp_path, least_free_bytes):
    """The plan file of the session: one stage and one check of the kind that reads
    the record of the landing of that stage."""
    path = tmp_path / "plan.toml"
    path.write_text(toml_emit.dumps(recorded._plan({
        "kind": "landing_record",
        "landing_record": {"delivered_stage": 1, "least_free_bytes": least_free_bytes},
    })), encoding="utf-8")
    return path


def _run(landing, plan):
    return checks._run(landing.world.root, "--session", recorded.SID, "--plan", str(plan))


def test_the_tool_then_the_command_then_the_check_pass_and_the_new_command_passes_on_the_same_record(
        world, tmp_path):
    landing = recorded._landed(world, tmp_path, [recorded._check()])
    plan = _plan_file(tmp_path, 1)

    evaluator = recorded.verify(landing)
    run = _run(landing, plan)

    assert evaluator.ok is True, evaluator.detail

    assert run.code == 0, run.stderr
    assert run.lines[0].startswith("final_check:1 'stage 1' PASSED"), run.lines
    assert f"form=file plan={recorded._digest(plan)} " in run.lines[-1], run.lines[-1]


def test_a_record_written_with_less_free_space_fails_in_the_check_and_in_the_lines_of_the_command(
        world, tmp_path):
    landing = recorded._landed(world, tmp_path, [recorded._check(least_free_bytes=5000)],
                                free_space=4321)
    plan = _plan_file(tmp_path, 5000)

    evaluator = recorded.verify(landing)
    run = _run(landing, plan)

    assert evaluator.ok is False and evaluator.data.get("failures"), evaluator.detail
    [failure] = evaluator.data["failures"]
    assert failure.startswith(SHORT), failure
    assert run.code == 1, run.stderr
    assert run.lines[0] == f"final_check:1 'stage 1' FAILED: {failure}", run.lines
    assert " exit=1 " in run.lines[-1], run.lines[-1]
