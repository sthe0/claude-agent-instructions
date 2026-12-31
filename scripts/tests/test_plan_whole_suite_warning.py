"""Whole-suite advisory: a plan whose checks run the whole test suite more than once, or
that declares verify_reads on a whole-suite check, gets a warning at submit-plan.

Warn-only, with no blocker twin: whether a whole-suite run is justified is the plan
author's judgement; the detector only reads each command segment's program and
arguments.
"""
from __future__ import annotations

import pytest

from agentctl import check_cache
from agentctl import cli
from agentctl import plan as plan_module
from agentctl.plan import parse_plan
from agentctl.store import FileStateStore

from test_submit_plan_surfaces import _PLAN_WITH_DUPLICATE_FC, _session

MARK = "whole-suite"
CAP_RUN = "bash scripts/cap-run.sh -- python3 -m pytest -q -p no:cacheprovider -n 4"


def _stage(command, index=1, reads=None):
    stage = {
        "index": index, "title": f"s{index}", "executor": "in_thread",
        "expected_result_image": "i", "done_criterion": "d", "verify_command": command,
    }
    if reads is not None:
        stage["verify_reads"] = reads
    return stage


def _warnings(stage_commands, final_commands=(), *, stage_reads=None, final_reads=None):
    final = []
    for command in final_commands:
        entry = {"command": command}
        if final_reads is not None:
            entry["verify_reads"] = final_reads
        final.append(entry)
    doc = parse_plan({
        "meta": {"task_id": "t"},
        "stage": [_stage(c, i, stage_reads) for i, c in enumerate(stage_commands, 1)],
        "final_check": final,
    })
    return plan_module.whole_suite_warnings(doc.stages, doc.meta.final_check)


def test_two_distinct_whole_suite_checks_warn_once():
    found = _warnings(["python3 -m pytest -q"], ["python3 -m pytest -q -x"])
    assert len(found) == 1
    assert MARK in found[0]
    assert "stage 1" in found[0] and "final_check 1" in found[0]


def test_two_whole_suite_stages_warn():
    assert len(_warnings(["pytest -q", "python3 scripts/verify-all.py"])) == 1


def test_one_whole_suite_check_is_silent():
    assert _warnings(["python3 -m pytest -q"]) == []
    assert _warnings(["pytest tests/unit_a.py"], ["python3 -m pytest -q"]) == []


def test_a_final_check_identical_to_a_whole_suite_stage_counts_once():
    assert _warnings(["python3 -m pytest -q"], ["python3 -m pytest -q"]) == []
    assert _warnings(["python3 -m pytest -q"], ["python3   -m  pytest -q"]) == []


@pytest.mark.parametrize("command", [
    "pytest -q tests/test_a.py",
    "python3 -m pytest scripts/tests/test_a.py",
    "pytest scripts/tests/test_a.py::test_one",
    "pytest -k needle",
    "pytest -m slow",
    "pytest -q -k 'a or b' -n 4",
    "pytest scripts/tests/sub",
    "python3 scripts/verify-all.py --staged",
    "python3 status.py",
    "make test",
])
def test_scoped_or_unrelated_commands_are_not_whole_suite(command):
    assert _warnings([command], ["python3 -m pytest -q"]) == []
    assert _warnings([command, "pytest -q tests/other.py"], [command]) == []


@pytest.mark.parametrize("command", [
    "pytest",
    "python3 -m pytest -q",
    "py.test -q",
    CAP_RUN,
    "export LC_ALL=C.UTF-8 && " + CAP_RUN,
    "pytest scripts/tests",
    "pytest scripts/tests/",
    "pytest ./scripts/tests",
    "pytest .",
    "pytest -n 4 -p no:cacheprovider",
    "pytest -x --maxfail 2",
    "python3 scripts/verify-all.py",
    "echo start && pytest -q && echo done",
])
def test_whole_suite_forms_are_detected(command):
    assert len(_warnings([command], ["python3 -m pytest --tb=short -q"])) == 1


def test_verify_reads_on_a_whole_suite_check_warns_even_alone():
    found = _warnings(["python3 -m pytest -q"], stage_reads=["docs/a.md"])
    assert len(found) == 1
    assert "verify_reads" in found[0]
    assert len(_warnings(["pytest tests/a.py"], ["python3 -m pytest -q"], final_reads=[])) == 1


def test_verify_reads_on_a_targeted_check_is_silent():
    assert _warnings(["pytest tests/a.py"], ["pytest tests/b.py"], stage_reads=["docs/a.md"], final_reads=[]) == []


def test_existing_scope_warning_is_unchanged():
    doc = parse_plan({"meta": {"task_id": "t"}, "stage": [_stage("pytest")]})
    assert len(plan_module.verify_command_scope_warnings(doc.stages)) == 1


def test_submit_plan_carries_the_warning_and_accepts_the_plan(tmp_path):
    plan = tmp_path / "plan.toml"
    plan.write_text(
        _PLAN_WITH_DUPLICATE_FC.format(
            root=str(tmp_path), verify="python3 -m pytest --version",
            final_cmd="python3 -m pytest --version -q",
        ),
        encoding="utf-8",
    )
    store = FileStateStore(tmp_path / "state")
    _session(store, "ws")
    directive = cli.cmd_submit_plan(type("A", (), {"session": "ws", "plan": str(plan)})(), store=store)
    assert directive.ok is True, directive.data.get("problems")
    assert directive.marker == "PLAN-READY"
    assert [a for a in directive.data.get("advisories", []) if MARK in a]


# --- heavy telemetry operations under verify-final -------------------------------
# One such operation at a time: the scheduler of the final checks asks here which commands
# start one. The answer comes from the program each segment starts and from the files it is
# given, so a command that only names a telemetry file or a launch in text is not taken for one.
DIRECT_CAP_RUN = "scripts/cap-run.sh --timeout 600 -- python3 -m pytest -q -rs --telemetry-no-skip"


@pytest.mark.parametrize("command", [
    DIRECT_CAP_RUN + " scripts/tests/test_telemetry_events.py || exit 1; echo ok",
    DIRECT_CAP_RUN + " scripts/tests/test_core_version_report.py",
    "scripts/cap-run.sh --timeout 600 -- python3 -m pytest -q",
    "bash scripts/cap-run.sh --timeout 600 -- python3 -m pytest -q -p no:xdist"
    " scripts/tests/test_telemetry_store.py",
    "python3 scripts/telemetry-acceptance.py contracts --offline --all-modes",
    "env PYTHONDONTWRITEBYTECODE=1 python3 scripts/telemetry-acceptance.py suite --offline",
    "python3 scripts/lib/test_slots.py run --all --max-wait 3600 -- bash -c 'pytest -q scripts/tests/test_slots.py'",
    "H=scripts/tests/telemetry_mutation_control.py; for m in a b; do scripts/cap-run.sh --timeout 900 --"
    " python3 $H --mutant \"$m\"; test $? -eq 3 || exit 1; done",
    "echo start && scripts/cap-run.sh --timeout 60 -- python3"
    " scripts/tests/telemetry_mutation_control.py --control && echo done",
])
def test_heavy_telemetry_launches_are_recognized(command):
    assert plan_module.runs_heavy_telemetry(command) is True


@pytest.mark.parametrize("command", [
    "echo " + DIRECT_CAP_RUN + " scripts/tests/test_telemetry_events.py",
    "grep -q mode scripts/telemetry-acceptance.py",
    "python3 -c \"import pathlib; print(pathlib.Path('scripts/tests/test_telemetry_events.py').name)\"",
    "python3 -m pytest -q --rootdir scripts/tests/test_telemetry_events.py scripts/tests/test_a.py",
    "python3 -m pytest -q -k test_telemetry_events scripts/tests/test_a.py",
    "python3 -m pytest -q scripts/tests/test_a.py scripts/tests/test_slots.py",
    "python3 scripts/lib/test_slots.py run --slots 2 -- pytest -q scripts/tests/test_slots.py",
    # The `--all` of the command it runs is not its own.
    "python3 scripts/lib/test_slots.py run --slots 1 -- git branch --all",
    "python3 scripts/lib/test_slots.py --help",
    # A wrapper with no command after it.
    "scripts/cap-run.sh --help",
    "scripts/cap-run.sh --",
    # A variable is read by what the command gave it before the call, never after.
    "python3 $H --control; H=scripts/tests/telemetry_mutation_control.py",
    "H=scripts/tests/test_a.py; python3 $H; H=scripts/tests/telemetry_mutation_control.py",
    "H=scripts/tests/telemetry_mutation_control.py; echo $H",
    "H=scripts/tests/telemetry_mutation_control.py; python3 -c \"print('$H')\"",
    "H=scripts/tests/test_a.py; python3 $H",
    # What a directory or the text of a `-c` command holds is not in the command.
    "python3 -m pytest -q scripts/tests",
    "python3 -c 'import subprocess; subprocess.run([\"pytest\", \"scripts/tests/test_telemetry_events.py\"])'",
])
def test_a_command_that_only_names_a_telemetry_launch_is_not_heavy(command):
    assert plan_module.runs_heavy_telemetry(command) is False


def test_a_direct_cap_run_is_opened_by_the_heavy_reader_alone():
    # The other readers keep their own reading of a wrapper the command starts with.
    assert plan_module.pytest_segments(DIRECT_CAP_RUN + " scripts/tests/test_telemetry_events.py") == []
    assert plan_module.runs_whole_suite(DIRECT_CAP_RUN) is False
    assert plan_module.runs_heavy_telemetry(DIRECT_CAP_RUN) is True


def test_the_heavy_reader_names_the_telemetry_tests_as_the_telemetry_suite_does():
    assert plan_module._is_telemetry_test("test_telemetry_events.py") is True
    assert plan_module._is_telemetry_test("test_core_version_report.py") is True
    assert plan_module._is_telemetry_test("test_a.py") is False


# --- a Python program that is given an archive -----------------------------------
# The check of the first stage reads two archives of the inputs, of gigabytes, whole, and so
# does its negative control, seven times. Such a check takes the lane of heavy operations like a
# program of the telemetry work does, though it starts no program of the work.
ARCHIVE_PROGRAM = "python3 -c 'import tarfile; tarfile.open(x).getnames()' /work.inputs/state-snapshot.tar /work"


@pytest.mark.parametrize("command", [
    ARCHIVE_PROGRAM,
    'test "$(git -C /work rev-parse --abbrev-ref HEAD)" = task && test -z "$(git -C /work status --porcelain)"'
    " && " + ARCHIVE_PROGRAM,
    "I=/work.inputs; python3 -c 'import sys; sys.exit(0)' $I/state-snapshot.tar /work",
    "python3 scripts/telemetry.py check-profile-unchanged"
    " --transcripts-snapshot /work.inputs/transcripts-snapshot.tar",
    "python3 scripts/read.py /work/inputs.tgz",
])
def test_a_python_program_that_is_given_an_archive_is_heavy(command):
    assert plan_module.runs_heavy_telemetry(command) is True
    assert check_cache.heavy_lane(command) == check_cache.HEAVY_LANE


@pytest.mark.parametrize("command", [
    "echo report.tar",
    "test -e output.tar",
    'git ls-files -- "*.tar"',
    # The text of a `-c` program names a file and gives none.
    "python3 -c 'import tarfile; tarfile.open(\"state-snapshot.tar\").getnames()'",
    "python3 scripts/read.py /work/inputs.jsonl",
])
def test_a_command_that_only_names_an_archive_is_not_heavy(command):
    assert plan_module.runs_heavy_telemetry(command) is False
    assert check_cache.heavy_lane(command) is None


# --- the programs that report a run that was not started -------------------------
# Only a program that reports, itself, that the machine took no run gives a check the right to be
# tried once more. Being heavy gives no such right, and the right is no sign of heavy work: a
# launch that takes one slot of the machine starts no heavy operation.
@pytest.mark.parametrize("command", [
    "python3 scripts/telemetry-acceptance.py contracts --offline",
    "env PYTHONDONTWRITEBYTECODE=1 python3 scripts/tests/telemetry_mutation_control.py --control",
    # The subcommand follows the script, whether an interpreter or the shell starts it.
    "python3 scripts/lib/test_slots.py run --all --max-wait 3600 -- bash -c 'pytest -q'",
    "scripts/lib/test_slots.py run --all -- bash -c 'pytest -q'",
    "python3 scripts/lib/test_slots.py run --slots 1 -- git branch --all",
    "scripts/lib/test_slots.py pytest -q scripts/tests/test_a.py",
])
def test_the_programs_that_report_a_run_not_started_are_named(command):
    assert plan_module.reports_a_run_not_started(command) is True


@pytest.mark.parametrize("command", [
    "python3 -m pytest -q scripts/tests/test_telemetry_events.py",
    ARCHIVE_PROGRAM,
    "python3 scripts/lib/test_slots.py --help",
    "python3 scripts/lib/test_slots.py",
    "echo python3 scripts/telemetry-acceptance.py contracts",
])
def test_other_programs_report_no_run_not_started_however_heavy_or_alike(command):
    assert plan_module.reports_a_run_not_started(command) is False


def test_heavy_work_and_the_right_to_a_second_attempt_are_two_signs():
    one_slot = "python3 scripts/lib/test_slots.py run --slots 1 -- git branch --all"
    assert plan_module.runs_heavy_telemetry(one_slot) is False
    assert plan_module.reports_a_run_not_started(one_slot) is True
    assert plan_module.runs_heavy_telemetry(ARCHIVE_PROGRAM) is True
    assert plan_module.reports_a_run_not_started(ARCHIVE_PROGRAM) is False
