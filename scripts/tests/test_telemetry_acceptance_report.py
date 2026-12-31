"""The `report` mode of the acceptance command: the order's report on both populations of one
record. The comparison runs on private records through the product's own comparison command,
and each way a report can break a reading is refused. The pinned judge rows are reconciled as a
set against their spool lines and the judge ledger lines they name on a private record, and each
way that set can change is refused.
The mode reads no working record in this version, so a run in which every private reading holds
answers 2 and names the live evidence the options ask."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from test_telemetry_acceptance import INVOCATIONS, _parse, command
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_coverage as coverage  # noqa: E402
from lib.telemetry import acceptance_pinned as pinned  # noqa: E402
from lib.telemetry import acceptance_report as mode  # noqa: E402
from lib.telemetry import report, store  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
# The two families the mode runs on a private record beside those its flags enable.
OWN = {coverage.REPORT_FAMILY.name, pinned.PINNED_FAMILY.name}
# The order's report line, as the approved plan gives it.
PLAN = next(words for words in INVOCATIONS if words.startswith("report ")).split()[1:]
# A line that asks for both populations and no contract family: the comparison alone.
BOTH = ["--historical", "--live", "--min-tasks", "5", "--min-historical-tasks", "5"]
FAMILY_FLAGS = {"populations": "--verify-populations", "common-mask": "--verify-common-mask",
                "phase-weights": "--verify-phase-weights", "class-coverage": "--require-class-coverage",
                "metering": "--deadline-scope sessions-and-explicit-tasks"}
# The value the order's line gives each number the pilot's reading is bounded by.
VALUE = {"--hours": "24", "--sessions": "50", "--deadline-s": "600", "--hold-ms": "5000"}


def _run(*words: str) -> "tuple[int, dict]":
    """The mode's exit code and report for one command line."""
    return command.run(_parse(["report", *words]))


def _asked(*words: str) -> dict:
    """The options of the mode as one command line gives them."""
    args = _parse(["report", *words])
    return {name: getattr(args, name) for name in mode.OPTIONS}


def _changed(plan: list, option: str, value: str) -> list:
    """A command line with the value of one option replaced."""
    return [value if index and plan[index - 1] == option else word for index, word in enumerate(plan)]


def _owed(*words: str) -> list:
    """(source, obligation) of the live evidence one command line's run asks."""
    return [(row["source"], row["obligation"]) for row in _run(*words)[1]["missing_inputs"]]


@pytest.fixture(scope="module")
def worlds(tmp_path_factory) -> dict:
    """The private records of the comparison, each holding two populations as its name says."""
    with acceptance.OfflineGuard():
        return coverage._report_worlds(tmp_path_factory.mktemp("report-worlds"))


def test_report_answers_2_naming_the_live_evidence_the_plan_s_line_owes():
    """The order's report line: every private reading holds with its paired controls, and the run
    still answers 2, because this version reads no working record, no frozen snapshot and no
    sealed evidence. Each obligation the line asks is named, the families' first."""
    code, report = _run(*PLAN)
    owed = report["missing_inputs"]
    assert (code, report["ok"]) == (MISSING, False)
    assert [(entry["family"], entry["kind"]) for entry in report["families"] if entry["kind"] != "proved"] == []
    assert {entry["family"] for entry in report["families"]} == set(FAMILY_FLAGS) | OWN
    assert [(row["source"], row["obligation"]) for row in owed] == [
        *[(family.name, obligation) for family in command.FAMILIES if family.name == "metering"
          for obligation in family.live],
        (coverage.REPORT_FAMILY.name, coverage.REPORT_POPULATIONS["live"]),
        (coverage.REPORT_FAMILY.name, coverage.REPORT_POPULATIONS["historical"]),
        (coverage.REPORT_FAMILY.name, coverage.REPORT_ROLE),
        (pinned.PINNED_FAMILY.name, pinned.LIVE),
        *mode.LIVE.items()]
    assert report["diagnostic"] == f"missing input: live evidence for metering: {owed[0]['obligation']}"
    assert owed[0]["obligation"].startswith("the meter's own worker meeting the deadline")


def test_report_runs_each_family_its_flags_enable_beside_the_comparison():
    """A family flag of the mode's row enables its family here as in `contracts`, with the
    reading and its paired controls; a line without a family's flag does not run it."""
    for name, flag in FAMILY_FLAGS.items():
        _, report = _run(*BOTH, *flag.split())
        kinds = {entry["family"]: entry["kind"] for entry in report["families"]}
        assert set(kinds) == {name} | OWN and set(kinds.values()) == {"proved"}, kinds
    _, report = _run(*BOTH)
    assert {entry["family"] for entry in report["families"]} == OWN


def test_report_proves_the_comparison_with_each_of_its_paired_controls():
    """The comparison proves what the product's command answers on the private records, and
    refuses the one reading each fault changes: five faults, five refusals, no escape."""
    code, report = _run(*BOTH)
    verdicts = [entry for entry in report["families"] if entry["family"] == coverage.REPORT_FAMILY.name]
    faults = [f"fault {fault!r} rejected: {fault}: " for fault in coverage.REPORT_FAULTS]
    assert [entry["kind"] for entry in verdicts] == ["proved"] * (1 + len(faults))
    assert [entry["diagnostic"][:len(start)] for entry, start in zip(verdicts[1:], faults)] == faults
    assert code == MISSING and report["ok"] is False


@pytest.mark.parametrize("side, words", [("live", ["--live", "--min-tasks", "5"]),
                                        ("historical", ["--historical", "--min-historical-tasks", "5"])])
def test_report_owes_the_population_a_side_asks_for_and_no_other(side, words):
    owed = [row for row in _owed(*words) if row[0] == coverage.REPORT_FAMILY.name]
    assert owed == [(coverage.REPORT_FAMILY.name, coverage.REPORT_POPULATIONS[side]),
                    (coverage.REPORT_FAMILY.name, coverage.REPORT_ROLE)]


# The numbers that bound the pilot's cohort and its ends, without a switch asking for either.
COHORT = ["--hours", "24", "--sessions", "50", "--deadline-s", "600"]


def _readings(*words: str) -> list:
    """The live evidence of the mode's own readings one command line asks, as (source, obligation)."""
    args = _parse(["report", *words])
    return [(row["source"], row["obligation"])
            for row in mode.owing(mode.spec_of(args), command.FAMILIES, mode.asked_of(args))
            if row["source"] in mode.LIVE]


@pytest.mark.parametrize("source, asking, held", [
    (mode.PILOT, ["--recheck-pilot", *COHORT], COHORT),
    (mode.PILOT, ["--hold-ms", "5000", *COHORT], COHORT),
    (mode.COVERAGE, ["--hours", "24", "--sessions", "50"], []),
    (mode.SESSIONS, ["--deadline-s", "600"], []),
    (mode.DEMAND, ["--require-representative-demand"], []),
])
def test_report_owes_a_reading_only_where_an_option_asks_for_it(source, asking, held):
    """An option of the row asks one reading of the working record; a line without the option
    does not owe it, the one row is added where the mode orders its readings, and the report's
    own two readings are owed by any line."""
    without, added = _readings(*BOTH, *held), _readings(*BOTH, *asking)
    assert source not in [name for name, _ in without]
    assert len(added) == len(without) + 1 and set(without) <= set(added)
    assert set(added) - set(without) == {(source, mode.LIVE[source])}
    held_names = {name for name, _ in added}
    assert added == [(name, mode.LIVE[name]) for name in mode.LIVE if name in held_names]
    assert set(mode.ALWAYS) <= held_names


def test_report_reads_the_hours_as_the_least_continuous_admission():
    """The order asks at least 24 continuous hours and 50 distinct endings. 23 hours and 49
    sessions ask less and are refused; 24 and 50 are the order's own numbers; 25 hours and 51
    sessions ask more and are read. The hours bound no age of the results: a pilot longer than
    the stated hours is read from its first admitted end, and an ending is counted once."""
    assert mode.MINIMA["hours"] == 24 and mode.MINIMA["sessions"] == 50
    assert set(mode.BOUNDS) == {"deadline_s", "hold_ms"}
    for option, less, more in (("--hours", "23", "25"), ("--sessions", "49", "51")):
        assert mode.option_refusals(_asked(*_changed(PLAN, option, less)))
        assert mode.option_refusals(_asked(*_changed(PLAN, option, more))) == []
    for words in ("continuous over at least the stated hours from the first admitted end",
                  "a longer pilot read from that end and cut by none of it",
                  "distinct real endings, a session counted once per origin however often it ended"):
        assert words in mode.LIVE[mode.COVERAGE]
    assert [(name, words) for name, words in _readings(*BOTH, "--hours", "24", "--sessions", "50")
            if name == mode.COVERAGE] == [(mode.COVERAGE, mode.LIVE[mode.COVERAGE])]


def test_report_owes_the_rows_of_the_pinned_judge_key_it_cannot_check():
    """The classifier excuses any rows of the pinned judge key inside the window up to 333 and so
    holds which rows the working record keeps no more than a count does. Which rows they are is
    owed as evidence of its own: the working record's rows matched to every line of them in the
    spool and to the call line of the judge ledger each names. This delivery holds no such list
    and reads no working record, and a reading of the private world is never counted as that
    evidence."""
    for words in ("each matched by identifier, session, time and content to every line of it in the spool",
                  "to the call line of the judge ledger it names by path, byte offset and digest",
                  "this delivery reads no working record", "is not established",
                  "holds the bounds of the loss and not which rows it is made of"):
        assert words in pinned.LIVE
    assert pinned.PINNED_FAMILY.live == (pinned.LIVE,)
    assert "pinned" not in mode.LIVE[mode.UNRESOLVED] and "333" not in mode.LIVE[mode.UNRESOLVED]
    assert [row for row in _owed(*BOTH) if row[0] == pinned.PINNED_FAMILY.name] == [
        (pinned.PINNED_FAMILY.name, pinned.LIVE)]


@pytest.mark.parametrize("side, switch, minimum", [("live", "--live", "--min-tasks"),
                                                   ("historical", "--historical", "--min-historical-tasks")])
def test_report_refuses_a_population_asked_without_its_minimum(side, switch, minimum):
    """The least number of real epochs is an input of a population's reading and is given no
    default: a side asked without it is missing input, named before any reading runs."""
    code, report = _run(switch)
    assert code == MISSING and report["ok"] is False
    assert report["refused"] == [f"missing input: {minimum} is not given where {switch} is asked"]
    assert report["diagnostic"] == report["refused"][0]
    assert "families" not in report


def test_report_refuses_a_line_that_asks_for_no_population():
    code, report = _run()
    assert code == MISSING and report["refused"] == [
        "unrecognized options: one of --live and --historical is required"]


@pytest.mark.parametrize("option, value, refused", [
    ("--min-tasks", "4", "unrecognized option value: --min-tasks 4 is below the order's 5"),
    ("--min-historical-tasks", "0", "unrecognized option value: --min-historical-tasks 0 is below the "
                                   "order's 5"),
    ("--sessions", "49", "unrecognized option value: --sessions 49 is below the order's 50"),
    ("--hours", "23", "unrecognized option value: --hours 23 is below the order's 24"),
    ("--hours", "0", "unrecognized option value: --hours 0 is below the order's 24"),
    ("--deadline-s", "601", "unrecognized option value: --deadline-s 601 is above the order's 600"),
    ("--deadline-s", "0", "unrecognized option value: --deadline-s 0 is no bound above zero"),
    ("--hold-ms", "5001", "unrecognized option value: --hold-ms 5001 is above the order's 5000"),
    ("--hold-ms", "0", "unrecognized option value: --hold-ms 0 is no bound above zero"),
])
def test_report_refuses_a_number_that_asks_less_than_the_order(option, value, refused):
    """The order's numbers are thresholds the customer keeps: a minimum below the order's and a
    bound above it would ask less, and the plan's own line with one such number is refused for
    that number alone."""
    assert mode.option_refusals(_asked(*_changed(PLAN, option, value))) == [refused]
    assert mode.option_refusals(_asked(*PLAN)) == []


@pytest.mark.parametrize("option, value", [
    ("--min-tasks", "6"), ("--min-historical-tasks", "6"), ("--sessions", "51"), ("--hours", "25"),
    ("--hours", "48"), ("--deadline-s", "300"), ("--hold-ms", "4000")])
def test_report_reads_a_number_that_asks_more_than_the_order(option, value):
    assert mode.option_refusals(_asked(*_changed(PLAN, option, value))) == []


def _left_out(plan: list, option: str) -> list:
    """A command line with one option and the value after it left out."""
    return [word for index, word in enumerate(plan)
            if word != option and not (index and plan[index - 1] == option)]


@pytest.mark.parametrize("option, asking", [
    ("--hours", "--recheck-pilot"), ("--sessions", "--recheck-pilot"),
    ("--deadline-s", "--recheck-pilot"), ("--hold-ms", "--recheck-pilot")])
def test_report_refuses_the_order_s_line_with_a_number_left_out(option, asking):
    """Each number of the order's line is an input of a reading the line asks for: left out, it is
    missing input named once, before any reading runs. On the order's line the pilot's recheck is
    the first reading to need each of the four."""
    assert _left_out(PLAN, option) == [word for word in PLAN if word != option and word != VALUE[option]]
    code, report = _run(*_left_out(PLAN, option))
    refused = f"missing input: {option} is not given where {asking} is asked"
    assert (code, report["ok"]) == (MISSING, False)
    assert report["refused"] == [refused] and report["diagnostic"] == refused
    assert "families" not in report


@pytest.mark.parametrize("words, refused", [
    (["--live", "--min-tasks", "5", "--hours", "24"],
     ["missing input: --sessions is not given where --hours is asked"]),
    (["--live", "--min-tasks", "5", "--sessions", "50"],
     ["missing input: --hours is not given where --sessions is asked"]),
    (["--live", "--min-tasks", "5", "--hold-ms", "5000"],
     ["missing input: --hours is not given where --hold-ms is asked",
      "missing input: --sessions is not given where --hold-ms is asked",
      "missing input: --deadline-s is not given where --hold-ms is asked"]),
    (["--live", "--min-tasks", "5", "--deadline-s", "600"], []),
])
def test_report_refuses_a_reading_asked_without_the_numbers_it_is_bounded_by(words, refused):
    """The cohort is read over its hours and its sessions together; the pilot's ends over the
    cohort, the deadline and the write hold. A number given alone asks its reading, and a reading
    asked without a number of its own is missing that input."""
    assert mode.option_refusals(_asked(*words)) == refused


def test_report_names_the_first_missing_number_first():
    """A line that leaves out several numbers of one reading is refused for each of them, in the
    order the reading is bounded by, and names the first. No reading runs on a refused line."""
    code, report = _run("--live", "--min-tasks", "5", "--hold-ms", "5000")
    assert (code, report["ok"]) == (MISSING, False)
    assert report["refused"] == [
        "missing input: --hours is not given where --hold-ms is asked",
        "missing input: --sessions is not given where --hold-ms is asked",
        "missing input: --deadline-s is not given where --hold-ms is asked"]
    assert report["diagnostic"] == report["refused"][0] and "families" not in report


def test_the_family_flags_the_report_reads_are_those_of_its_own_row():
    """The families a run of the mode can enable are read from the flags among the options of the
    mode's own row: a flag added to the row reaches the mode, and none outside the row does."""
    row = {option.rstrip("=#")[2:].replace("-", "_") for option in command.MODES["report"].split()}
    # `--deadline-scope` is no switch of a family: its value enables the metering family.
    assert set(mode.FAMILY_FLAGS) == (row & set(command.FAMILY_FLAGS)) | {"deadline_scope"}
    assert [family.name for family in command.FAMILIES
            if acceptance.Spec(deadline_scope="sessions-and-explicit-tasks").enabled(family)] == ["metering"]
    assert [family.name for family in mode.enableable(command.FAMILIES)] == (
        [*FAMILY_FLAGS, coverage.REPORT_FAMILY.name, pinned.PINNED_FAMILY.name])


def test_report_answers_1_naming_a_reading_that_found_a_defect(monkeypatch):
    """A private reading that finds a defect in the product answers 1 and names the defect, and
    still reports the live evidence it could not take."""
    found = "the comparison hid a difference beyond the tolerance"
    monkeypatch.setattr(coverage.REPORT_FAMILY, "positive", lambda spec: {"ok": False, "diagnostic": found})
    code, report = _run(*BOTH)
    assert (code, report["ok"]) == (REJECTED, False)
    assert report["diagnostic"] == found
    assert [row["source"] for row in report["missing_inputs"]] == (
        [coverage.REPORT_FAMILY.name] * 3 + [pinned.PINNED_FAMILY.name] + list(mode.ALWAYS))


def test_report_answers_1_naming_a_control_that_escapes(monkeypatch):
    """A report that reads the altered answer as it reads the real one refuses nothing: its fault
    escapes, the paired control fails, and the run answers 1 and never 0."""
    monkeypatch.setattr(coverage, "_altered_report", lambda fault, code, answer: (code, answer))
    code, report = _run(*BOTH)
    assert (code, report["ok"]) == (REJECTED, False)
    assert report["diagnostic"] == ("the paired negative control failed: fault escaped detection in "
                                    + coverage.REPORT_FAMILY.name)


def test_report_owes_its_live_evidence_to_the_command():
    """What no run of the mode can take is a row of what the command owes: the evidence of each
    family the row can enable, of the comparison and of every reading of the mode."""
    rows = {(row["mode"], row["kind"], row["source"], row["obligation"]) for row in command.owed()}
    expected = {("report", "live evidence", family.name, obligation) for family in command.FAMILIES
                if family.name in FAMILY_FLAGS for obligation in family.live}
    expected |= {("report", "live evidence", coverage.REPORT_FAMILY.name, obligation)
                 for obligation in coverage.REPORT_FAMILY.live}
    expected |= {("report", "live evidence", source, obligation) for source, obligation in mode.LIVE.items()}
    expected |= {("report", "live evidence", pinned.PINNED_FAMILY.name, obligation)
                 for obligation in pinned.PINNED_FAMILY.live}
    assert expected <= rows
    assert "report" not in command.undelivered()


def test_report_owes_each_product_function_a_family_names_and_the_delivery_lacks():
    """A product function a family names that the delivery does not hold is a row of what the
    command owes, under the family that names it; a function the delivery holds is no row."""
    held = acceptance.Family("a family", (), None, None, (), (), coverage.REPORT_FAMILY.entries)
    lacking = acceptance.Family("a family", (), None, None, (), (), ("no.such.module.function",))
    assert mode.unreached_rows([held]) == []
    assert mode.unreached_rows([lacking]) == [{
        "mode": "report", "kind": "product entry", "source": "a family",
        "obligation": "entry 'no.such.module.function' cannot be resolved: "
                      "ModuleNotFoundError(\"No module named 'no'\")"}]


# --- the comparison of both populations on a private record ---------------------------------

def test_report_comparison_reads_both_populations_of_each_private_record(tmp_path):
    """Five real epochs in each population agree; a record whose live transcripts place two
    phases beyond the tolerance is reported whole with the exit of a difference while the other
    population still answers; four epochs and one without a transcript leave each population short
    on its own, and three beside three are never pooled to five. The command reports no role of
    any session, and nothing starts the synthetic top-up."""
    with acceptance.OfflineGuard():
        reading = coverage.report_positive(acceptance.Spec(report=True, root=tmp_path))
    assert reading["ok"] is True and reading["diagnostic"] is None
    assert reading["agreeing"] == {"exit": 0, "synthesized": 0, "populations": {
        side: {"tasks": 5, "ok": True, "error": None} for side in ("live", "historical")}}
    assert reading["differing"]["exit"] == 1
    assert {side: reading["differing"]["populations"][side]["ok"] for side in ("live", "historical")} == {
        "live": False, "historical": True}
    for name, count, error in (("unmatched", 4, "4 live task(s), fewer than 5"),
                               ("judged", 4, "4 live task(s), fewer than 5"),
                               ("pooled", 3, "3 live task(s), fewer than 5")):
        assert reading[name]["exit"] == 2 and reading[name]["synthesized"] == 0
        assert {side: reading[name]["populations"][side]["tasks"]
                for side in ("live", "historical")} == {"live": count, "historical": count}
        assert reading[name]["populations"]["live"]["error"] == error
    assert reading["unmatched"]["populations"]["historical"]["error"] == (
        "4 task(s) join the snapshot, fewer than 5")
    assert reading["role_breakdown"] == "the command reports no breakdown of either population by role"


@pytest.mark.parametrize("name, change, named", [
    ("agreeing", lambda code, answer: (code, {**answer, "live": {**answer["live"], "tasks": 4}}),
     ("the live population counts 4 epochs where the record holds 5",)),
    ("agreeing", lambda code, answer: (code, {**answer, "historical": {**answer["historical"], "tasks": 6}}),
     ("the historical population counts 6 epochs where the record holds 5",)),
    ("unmatched", lambda code, answer: (code, {**answer, "live": {**answer["live"],
                                                            "live_tasks_without_transcript": 0}}),
     ("the live census excludes {'live_tasks_without_transcript': 0} where the record holds "
      "{'live_tasks_without_transcript': 1}",)),
    ("pooled", lambda code, answer: (code, {**answer, "live": {**answer["live"], "live_tasks_imported_only": 0}}),
     ("the live census excludes {'live_tasks_imported_only': 0} where the record holds "
      "{'live_tasks_imported_only': 3}",)),
    ("unmatched", lambda code, answer: (code, {**answer, "live": {**answer["live"], "error": "fewer than 5",
                                                                "phases": {}}}),
     ("a live population of 4 real epochs is not named short and left uncompared: fewer than 5",)),
    ("agreeing", lambda code, answer: (code, {**answer, "live": {**answer["live"], "error": "short"}}),
     ("a live population of 5 real epochs is refused: short",)),
    ("agreeing", lambda code, answer: (1, {**answer, "live": {**answer["live"], "ok": False}}),
     ("the live population differs where the record lays out no difference",)),
    ("differing", lambda code, answer: (0, {**answer, "live": {**answer["live"], "ok": True}}),
     ("the live population agrees where the record lays out a difference",)),
    ("agreeing", lambda code, answer: (code, {**answer, "live": {**answer["live"], "ok": False}}),
     ("the live population differs where the record lays out no difference",
      "the exit is 0 where the worst population gives 1")),
    ("agreeing", lambda code, answer: (code, {**answer, "live": {**answer["live"], "phases": {}}}),
     ("the live comparison is not whole: phases [], fields missing []",)),
    ("agreeing", lambda code, answer: (code, {**answer, "live": {**answer["live"], "synthesized": 1}}),
     ("a synthesized epoch joins the live population: 1",)),
    ("agreeing", lambda code, answer: (1, answer), ("the exit is 1 where the worst population gives 0",)),
    ("differing", lambda code, answer: (0, answer), ("the exit is 0 where the worst population gives 1",)),
    ("pooled", lambda code, answer: (0, answer), ("the exit is 0 where the worst population gives 2",)),
    ("agreeing", lambda code, answer: (code, {"live": answer["live"]}),
     ("the answer holds ['live'] where the report asks for both populations",)),
], ids=["live-count-changed", "historical-count-changed", "hidden-exclusion",
        "imported-only-hidden", "short-named-otherwise", "five-refused", "differs-on-agreement",
        "agrees-on-difference", "differs-with-exit-kept", "no-phase", "synthesized-joined",
        "exit-raised", "exit-lowered-on-difference", "exit-lowered-on-short", "one-population"])
def test_report_comparison_names_each_way_an_answer_leaves_its_record(worlds, name, change, named):
    """The reading is judged on both of its decisions: the product's own answer on the record is
    accepted, and the same answer changed in one place is refused, naming that place and, where
    the change leaves the exit behind, the exit too."""
    world = worlds[name]
    with acceptance.OfflineGuard():
        code, answer = world.answer(acceptance.load_script("telemetry-compare"))
        assert coverage._report_rejections(world, code, answer) == []
        assert coverage._report_rejections(world, *change(code, answer)) == list(named)


# What each paired control refuses on its own record, each for the reading its fault changes.
REFUSED = {
    "pooled-population": ["the live population counts 6 epochs where the record holds 3",
                          "the historical population counts 6 epochs where the record holds 3"],
    "per-version-floor": ["the live population counts 1 epochs where the record holds 5",
                          "a live population of 5 real epochs is refused: 1 live task(s) under head h1, "
                          "fewer than 5",
                          "the exit is 2 where the worst population gives 0"],
    "hidden-exclusion": ["the live census excludes {'live_tasks_without_transcript': 0} where the record "
                        "holds {'live_tasks_without_transcript': 1}"],
    "synthetic-filler": ["the live population counts 5 epochs where the record holds 4",
                         "a synthesized epoch joins the live population: 1"],
    "difference-hidden": ["the live population agrees where the record lays out a difference"],
}


@pytest.mark.parametrize("fault", coverage.REPORT_FAULTS)
def test_report_refuses_each_way_a_report_can_break_a_reading(tmp_path, monkeypatch, fault):
    """Each fault is the product's own answer with one reading changed where the report is read,
    and the reading refuses it, each time for the reading it changed. The reading first accepts
    the answer as the product gave it; a report that leaves that answer unchanged refuses
    nothing, and the fault escapes."""
    (tmp_path / "unchanged").mkdir()
    with acceptance.OfflineGuard():
        verdict = coverage.report_negative(acceptance.Spec(report=True, root=tmp_path), fault)
        assert verdict["rejected"] == [f"{fault}: {refused}" for refused in REFUSED[fault]]
        monkeypatch.setattr(coverage, "_altered_report", lambda fault, code, answer: (code, answer))
        escaped = coverage.report_negative(acceptance.Spec(report=True, root=tmp_path / "unchanged"), fault)
        assert escaped["rejected"] == []


def test_report_names_a_fault_it_does_not_know(tmp_path):
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError,
                                                  match="the report family knows no fault 'no-such'"):
        coverage.report_negative(acceptance.Spec(report=True, root=tmp_path), "no-such")


def _answers(monkeypatch, change):
    """Make each private record answer as the product answers it, with `change` laid over the
    answer."""
    answer = coverage._ReportRecord.answer
    monkeypatch.setattr(coverage._ReportRecord, "answer",
                        lambda self, compare: change(*answer(self, compare)))


@pytest.mark.parametrize("change, diagnostic", [
    (lambda code, answer: (code, {**answer, "live": {**answer["live"], "ok": True}}),
     "differing: the live population agrees where the record lays out a difference"),
    (lambda code, answer: ((code, {**answer, "live": {**answer["live"], "phases": {
        phase: {**fields, "record": 0} for phase, fields in answer["live"]["phases"].items()}}})
                           if "phases" in answer["live"] and answer["live"]["ok"] is False
                           else (code, answer)),
     "differing: order record is 0 where the fixture lays out " + repr(coverage.BEYOND["order"]["record"])),
], ids=["difference-laid-out-as-none", "share-of-a-phase-changed"])
def test_report_comparison_names_a_defect_the_product_s_comparison_shows(tmp_path, monkeypatch, change,
                                                                         diagnostic):
    """A comparison of the product that answers otherwise than the record lays out is a defect the
    reading names with its record: a difference laid out as none, and the share of a differing
    phase changed, which only the reading of the laid-out numbers refuses."""
    _answers(monkeypatch, change)
    with acceptance.OfflineGuard():
        reading = coverage.report_positive(acceptance.Spec(report=True, root=tmp_path))
    assert (reading["ok"], reading["diagnostic"]) == (False, diagnostic)


def test_report_control_does_not_run_on_a_record_it_does_not_read_as_laid_out(tmp_path, monkeypatch):
    """A paired control changes one reading of an answer the reading has first accepted. An answer
    the reading does not accept is no base for a control: none runs, and the harness defect is
    named."""
    _answers(monkeypatch, lambda code, answer: (code, {**answer, "live": {**answer["live"], "tasks": 4}}))
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError, match=(
            "pooled-population: the control's own record is not read as laid out: "
            "the live population counts 4 epochs")):
        coverage.report_negative(acceptance.Spec(report=True, root=tmp_path), "pooled-population")


def test_report_comparison_starts_no_synthetic_top_up(tmp_path, monkeypatch):
    """A comparison that reaches for the synthetic driver is stopped and named before the driver
    runs: the order's report never invokes a synthetic top-up. The driver the record's answer
    reaches for is a stand-in that only counts the call."""
    compare = acceptance.load_script("telemetry-compare")
    reached = []
    monkeypatch.setattr(compare, "load_driver", lambda: reached.append(1))
    _answers(monkeypatch, lambda code, answer: (compare.load_driver(), answer)[1])
    with acceptance.OfflineGuard(), pytest.raises(AssertionError, match="a synthetic top-up started"):
        coverage.report_positive(acceptance.Spec(report=True, root=tmp_path))
    assert reached == []


# --- the pinned judge rows on a private record ------------------------------------------------

# The order's own numbers, as the user's decision pinned them.
ORDER = {"key": "judge:method_statement", "loss": "foreign_judge_residual:judge:method_statement",
         "window": ("2026-12-08T07:58:10.864006+00:00", "2026-12-14T20:02:39.119172+00:00"), "rows": 333}
EDGES = list(ORDER["window"])
# The time of the row each control changes, at the middle of the window.
MIDDLE = "2026-12-11T14:00:24.991589+00:00"
ADDED = "2026-12-08T07:58:11.364006+00:00"
SUBSTITUTED = "2026-12-11T14:00:31.991589+00:00"
# The control whose ledger ends before the changed row's call lies in it.
UNREAD = "judge-row-ledger-unread"
# What the whole world and a control that changes nothing but one row count in the spool, the
# record, the classifier's excuse, the ledger and of lines written twice.
WHOLE = (333, 333, 333, 333, [], 0)
ADMITTED = "the classifier fails no row of the pinned key and excuses {count} of them as the pinned loss " \
           "where {finding}"
# Where the lines a refusal names lie: the spool line of the changed row, the second line of that
# row where it is written twice, the line of the row added above the count, and the ledger line of
# the changed row. Each is filled from the bytes of the world a control wrote.
AT, AGAIN, ADDED_AT = "{AT}", "{AGAIN}", "{ADDED}"


def _ALTERED(line: str, record: "str | None", where: str = AT) -> list:
    """The findings of a control whose one change leaves the changed row's spool line, and where
    `record` is not None the record's row, different from the pinned row, while the classifier
    still excuses every row."""
    line = f"the line {where} of pinned row pinned-judge-166 differs from the pinned row in {line}"
    named = [line]
    if record is not None:
        named.append("the record's row of pinned row pinned-judge-166 differs from the pinned row in "
                     + record)
    return named + [ADMITTED.format(count=333, finding=line)]


# What each control is refused for: its findings by class; what the reading counts in the spool,
# in the record, in the classifier's excuse, in the ledger, in the classifier's refusal and of
# lines written twice; and every finding it names.
REFUSED_ROWS = {
    "judge-row-missing": (
        ["classifier-admits", "pinned-row-not-held"], (333, 332, 332, 333, [], 0),
        ["the record holds no row of pinned row pinned-judge-166, which the line " + AT + " holds",
         ADMITTED.format(count=332, finding="the record holds no row of pinned row pinned-judge-166, "
                                             "which the line " + AT + " holds")]),
    "judge-row-added": (
        ["record-row-foreign", "source-row-foreign"], (334, 334, None, 333, ["above_pinned_count"], 0),
        ["a line " + ADDED_AT + " holds event pinned-judge-added of the pinned key at " + ADDED +
         ", which is not one of the pinned rows",
         "the record holds row pinned-judge-added of the pinned key at " + ADDED +
         ", which is not one of the pinned rows"]),
    "judge-row-substituted": (
        ["classifier-admits", "pinned-row-not-held", "pinned-row-unsourced", "record-row-foreign",
         "source-row-foreign"], WHOLE,
        ["pinned row pinned-judge-166 at " + MIDDLE + " is held by no line of the pinned key, nor by any "
         "row of the record",
         "the record holds no row of pinned row pinned-judge-166, which no line of the pinned key holds",
         "a line " + AT + " holds event pinned-judge-substituted of the pinned key at " + SUBSTITUTED +
         ", which is not one of the pinned rows",
         "the record holds row pinned-judge-substituted of the pinned key at " + SUBSTITUTED +
         ", which is not one of the pinned rows",
         ADMITTED.format(count=333, finding="pinned row pinned-judge-166 at " + MIDDLE + " is held by no "
                                            "line of the pinned key, nor by any row of the record")]),
    "judge-row-wrong-layer": (
        ["pinned-row-altered", "record-row-altered"], (333, 333, 332, 333, ["unresolved"], 0),
        ["the line " + AT + " of pinned row pinned-judge-166 differs from the pinned row in "
         "['fields.layer']",
         "the record's row of pinned row pinned-judge-166 differs from the pinned row in ['fields']"]),
    "judge-row-wrong-marker": (
        ["classifier-admits", "pinned-row-altered", "record-row-altered"], WHOLE,
        _ALTERED("['fields.writer_marker']", "['fields']")),
    "judge-row-written-otherwise": (
        ["classifier-admits", "pinned-row-altered"], (333, 333, 333, 333, [], 1),
        _ALTERED("['fields.layer']", None, AGAIN)),
    "judge-row-under-another-key": (
        ["classifier-admits", "pinned-row-altered"], (333, 333, 333, 333, [], 1),
        _ALTERED("['fields.source_key']", None, AGAIN)),
    "judge-row-first-written-under-another-key": (
        ["classifier-admits", "pinned-row-altered", "record-row-altered"], (333, 332, 332, 333, [], 1),
        ["the line " + AT + " of pinned row pinned-judge-166 differs from the pinned row in "
         "['fields.source_key']",
         "the record's row of pinned row pinned-judge-166 differs from the pinned row in "
         "['source_key', 'fields']",
         ADMITTED.format(count=332, finding="the line " + AT + " of pinned row pinned-judge-166 differs "
                                             "from the pinned row in ['fields.source_key']")]),
    "judge-row-of-another-session": (
        ["classifier-admits", "pinned-row-altered", "record-row-altered"], WHOLE,
        _ALTERED("['session_id']", "['session_id']")),
    "judge-row-of-another-provenance": (
        ["classifier-admits", "record-row-altered"], (333, 333, 332, 333, [], 0),
        ["the record's row of pinned row pinned-judge-166 differs from the pinned row in ['provenance']",
         ADMITTED.format(count=332, finding="the record's row of pinned row pinned-judge-166 differs "
                                             "from the pinned row in ['provenance']")]),
    "judge-row-field-of-another-type": (
        ["classifier-admits", "pinned-row-altered", "record-row-altered"], WHOLE,
        _ALTERED("['fields.timed_out']", "['fields']")),
    "judge-row-unlinked": (
        ["classifier-admits", "pinned-row-altered", "record-row-altered"], WHOLE,
        _ALTERED("['backref']", "['backref_id']")),
    "judge-row-ledger-otherwise": (
        ["classifier-admits", "ledger-line-unread", "ledger-row-altered"], (333, 333, 333, 332, [], 0),
        ["the ledger line {LEDGER} that pinned row pinned-judge-166 names is held under the digest "
         "{HELD}, not {NAMED}",
         "the ledger line {LEDGER} of pinned row pinned-judge-166 differs from the row in "
         "['fields.returncode']",
         "the classifier fails no row of the pinned key and excuses 333 of them as the pinned loss "
         "where the ledger line {LEDGER} that pinned row pinned-judge-166 names is held under the "
         "digest {HELD}, not {NAMED}"]),
    "judge-row-changed-in-record": (
        ["classifier-admits", "record-row-altered"], WHOLE,
        ["the record's row of pinned row pinned-judge-166 differs from the pinned row in ['time']",
         ADMITTED.format(count=333, finding="the record's row of pinned row pinned-judge-166 differs "
                                             "from the pinned row in ['time']")]),
    "judge-row-doubled": (
        ["record-row-foreign"], (333, 334, None, 333, ["above_pinned_count"], 0),
        ["the record holds row pinned-judge-again of the pinned key at " + MIDDLE +
         ", which is not one of the pinned rows, and no line of the spool holds it"]),
    # Its findings are summed from the rows' own text by `_unread`: one for each row from the
    # changed one on, whose call no line of the ledger holds any more.
    UNREAD: (["classifier-admits", "ledger-line-unread"], (333, 333, 333, 166, [], 0), []),
}


def _places(root: Path) -> dict:
    """Where the lines a refusal names lie in the world a control wrote, each read from the
    world's bytes and not from its reading: the spool lines of the changed row and of the row
    added above the count, the ledger line of the changed row, and the digest of the line the
    ledger holds there beside the digest of the line the row names."""
    rows = list(pinned._pinned().values())
    source = pinned._source(root / "spool", pinned._pinned())
    raw = (root / "judge-ledger.jsonl").read_bytes()
    # Each ledger line is as long as the record's sorted JSON text and a newline.
    offset = sum(len((json.dumps(row["ledger"], ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))
                 for row in rows[:pinned.CHANGED])
    # Where the changed row's own line lies: under its event id, or under the id the control
    # wrote it with where it replaced the row.
    changed = source.get("pinned-judge-166") or source["pinned-judge-substituted"]

    def place(event_id: str, which: int) -> "str | None":
        return pinned._where(source[event_id][which]) if event_id in source else None

    return {"AT": pinned._where(changed[0]),
            "AGAIN": place("pinned-judge-166", -1) if len(source.get("pinned-judge-166", [])) > 1 else None,
            "ADDED": place("pinned-judge-added", 0),
            "LEDGER": f"judge-ledger.jsonl at byte {offset}",
            "HELD": hashlib.sha256(raw[offset:raw.index(b"\n", offset) + 1]).hexdigest(),
            "NAMED": hashlib.sha256((json.dumps(rows[pinned.CHANGED]["ledger"], ensure_ascii=True,
                                                 sort_keys=True) + "\n").encode("utf-8")).hexdigest()}


def _unread(root: Path) -> list:
    """The findings of the control whose ledger ends before the changed row's call: no line lies
    where that row and each row after it names its call. Each offset is summed from the row's
    own JSON text, and the rows are named in the order the reading names them."""
    rows, offset, offsets = pinned._pinned(), 0, {}
    for event_id, row in rows.items():
        offsets[event_id] = offset
        offset += len((json.dumps(row["ledger"], ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))
    path = root / "judge-ledger.jsonl"
    named = [f"no line lies in {path} at byte {offsets[event_id]} where pinned row {event_id} names "
             "its call" for event_id in sorted(rows) if int(event_id.rsplit("-", 1)[1]) >= pinned.CHANGED]
    assert len(named) == ORDER["rows"] - pinned.CHANGED
    return named + [ADMITTED.format(count=333, finding=named[0])]


def _refused(fault: str, root: Path) -> list:
    if fault == UNREAD:
        return _unread(root)
    return [entry.format(**_places(root)) for entry in REFUSED_ROWS[fault][2]]


def test_report_pinned_judge_rows_hold_as_the_product_writes_them(tmp_path):
    """The reading first proves the world it lays out. The order counts 333 rows; the first and
    the last lie on the edges of the window and no two share a time. Each is written as a spool
    line and read into the record by the product's own replay, the record holds one row to a
    line and names by each row the ledger line the runner wrote before the event, and the
    product's classifier excuses all 333 under the name of the loss. The product pins the key,
    the loss, the window and the count as the order gives them."""
    assert pinned.ORDER == ORDER
    rows = [row["time"] for row in pinned._pinned().values()]
    assert len(rows) == len(set(rows)) == 333 and rows == sorted(rows)
    assert (rows[0], rows[-1]) == ORDER["window"]
    ledger = [row["ledger"] for row in pinned._pinned().values()]
    # Each row is one call: no two rows hold one call. The calls of one run of the hook share
    # its invocation, so an invocation alone does not tell one row from another.
    assert len({(call["ts"], call["invocation_id"], call["duration"]) for call in ledger}) == 333
    assert len({call["invocation_id"] for call in ledger}) == 167
    # A row is the runner's own as the product files it: of the spool's session and live. Its
    # ledger line is the call of that row, written under the spool's session.
    rows = list(pinned._pinned().values())
    assert {(row["session_id"], row["provenance"], row["kind"]) for row in rows} == {
        (pinned.SESSION, "live", "judge")}
    assert {(call["kind"], call["source"]) for call in ledger} == {("call", pinned.SESSION)}
    assert [call["invocation_id"] for call in ledger] == [row["fields"]["invocation_id"] for row in rows]
    with acceptance.OfflineGuard():
        reading = pinned.positive(acceptance.Spec(report=True, root=tmp_path))
        conn = store.open_record_readonly(tmp_path / "pinned-judge" / "record.sqlite")
        held = conn.execute("SELECT count(*), count(backref_id), count(DISTINCT backref_id) FROM events "
                            "WHERE source_key = ?", (ORDER["key"],)).fetchone()
        conn.close()
    spool = (tmp_path / "pinned-judge" / "spool" / "unknown.jsonl").read_bytes()
    written = (tmp_path / "pinned-judge" / "judge-ledger.jsonl").read_bytes()
    assert spool.count(b"\n") == 335 * 2 and written.count(b"\n") == 333 and held == (333, 333, 333)
    assert reading == {"ok": True, "diagnostic": None, "findings": [], "pinned": 333, "source": 333,
                       "record": 333, "excused": 333, "ledger": 333, "refused": [], "repeated": 0,
                       "edges": EDGES}


def test_report_pinned_judge_compares_a_line_with_its_pinned_row_field_by_field():
    """Where a spool line is told from the pinned row of its event id: by the session it belongs
    to, its provenance, time, kind, the ledger line it names and any field one holds and the
    other does not, or holds otherwise. A line that names neither a session nor a provenance
    belongs to the spool file that holds it and is live. Python reads `false` and `0` as equal;
    the reading does not."""
    row = {"time": MIDDLE, "kind": "judge", "session_id": "unknown", "provenance": "live",
           "backref": {"path": "/ledger", "offset": 4, "sha256": "a"},
           "fields": {"source_key": ORDER["key"], "judge": "method_statement", "timed_out": False}}
    event = {"time": row["time"], "kind": "judge", "fields": dict(row["fields"]), "backref": dict(row["backref"]),
             "session_id": "unknown", "provenance": "live"}

    def line(**named):
        return {"file": "unknown.jsonl", "event": {**event, **named}}

    assert pinned._line_apart(line(), row) == []
    unnumbered = {name: value for name, value in event.items() if name not in ("session_id", "provenance")}
    assert pinned._line_apart({"file": "unknown.jsonl", "event": unnumbered}, row) == []
    for named, apart in (({"time": "2026-12-11T14:00:31.991589+00:00"}, ["time"]),
                         ({"time": "not a time"}, ["time"]), ({"kind": "command"}, ["kind"]),
                         ({"session_id": "another-session"}, ["session_id"]),
                         ({"provenance": "imported"}, ["provenance"]),
                         ({"backref": None}, ["backref"]),
                         ({"backref": {**row["backref"], "offset": 5}}, ["backref"]),
                         ({"fields": {**row["fields"], "layer": "arc"}}, ["fields.layer"]),
                         ({"fields": {**row["fields"], "writer_marker": 1}}, ["fields.writer_marker"]),
                         ({"fields": {**row["fields"], "judge": "another"}}, ["fields.judge"]),
                         ({"fields": {name: value for name, value in row["fields"].items() if name != "judge"}},
                          ["fields.judge"]),
                         ({"fields": {**row["fields"], "timed_out": 0}}, ["fields.timed_out"]),
                         ({"fields": {**row["fields"], "timed_out": "false"}}, ["fields.timed_out"]),
                         ({"fields": None}, ["fields.judge", "fields.source_key", "fields.timed_out"])):
        assert pinned._line_apart(line(**named), row) == apart, named
    assert [pinned._alike(first, second) for first, second in ((False, 0), (1, 1.0), (True, 1), ("1", 1))] \
        == [False, False, False, False]
    assert pinned._alike({"a": [1, 2]}, {"a": [1, 2]})


def test_report_pinned_judge_compares_a_record_row_with_its_pinned_row_column_by_column(tmp_path):
    """Where the record's row is told from the pinned row of its event id: by the key it is filed
    under, its session, kind, provenance, time, the ledger line it names and its fields. The row
    is the product's own, read from the world its replay wrote, and the ledger line's id is the
    product's own naming of the line."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world")
        world.write()
        rows, _, origin = world.read()
    held = next(row for row in rows if row[0] == "pinned-judge-166")
    row = world.pinned["pinned-judge-166"]
    assert held[6] == pinned._ledger_id(row["backref"], origin)
    assert pinned._row_apart(held, row, origin) == []
    for column, value, apart in ((1, "another-session", ["session_id"]), (2, "command", ["kind"]),
                                 (3, "judge:another", ["source_key"]), (4, "imported", ["provenance"]),
                                 (5, "2026-12-11T14:00:31.991589+00:00", ["time"]),
                                 (6, pinned._ledger_id({**row["backref"], "offset": 5}, origin), ["backref_id"]),
                                 (6, None, ["backref_id"]), (7, "{}", ["fields"]), (7, "{", ["fields"])):
        altered = list(held)
        altered[column] = value
        assert pinned._row_apart(tuple(altered), row, origin) == apart, column


def test_report_pinned_judge_reads_the_ledger_line_each_row_names(tmp_path):
    """Each row names by path, byte offset and digest the line the runner wrote to the judge
    ledger before the event. The reading takes that line from the ledger's bytes, and it holds
    the row: the same invocation, source and call, written before the event. A call's time is
    its own; the event's is later. Where the ledger holds another line there, the reading names
    the digest it finds; where it holds none, the reading finds no line."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world")
        world.write()
        ledger = pinned._ledger(world.pinned)
        elsewhere = pinned._World(tmp_path / "other", "judge-row-ledger-otherwise")
    assert len(ledger) == 333 and ledger["pinned-judge-166"]["record"] == world.pinned["pinned-judge-166"]["ledger"]
    assert all(line["sha256"] == row["backref"]["sha256"] and line["record"]["ts"] < datetime.fromisoformat(
        row["time"]).timestamp() for line, row in zip(ledger.values(), world.pinned.values()))
    # Each line is read from the ledger's bytes at the offset the row names, and is as long as
    # the line the runner wrote, its newline included.
    raw = (tmp_path / "world" / "judge-ledger.jsonl").read_bytes()
    assert {line["file"] for line in ledger.values()} == {"judge-ledger.jsonl"}
    assert all(raw[line["offset"]:line["offset"] + line["length"]] == pinned._ledger_line(row["ledger"])
               for line, row in zip(ledger.values(), world.pinned.values()))
    assert all(line["offset"] == row["backref"]["offset"] and line["length"] == len(pinned._ledger_line(
        row["ledger"])) for line, row in zip(ledger.values(), world.pinned.values()))
    row, altered = world.pinned["pinned-judge-166"], elsewhere.pinned["pinned-judge-166"]
    assert {name: altered["backref"][name] for name in ("offset", "sha256")} == \
        {name: row["backref"][name] for name in ("offset", "sha256")}
    assert pinned._ledger(elsewhere.pinned)["pinned-judge-166"]["record"]["returncode"] == 1
    assert pinned._ledger_apart(row["ledger"], row) == []
    for record, apart in ((None, ["line"]), ({**row["ledger"], "kind": "hook_start"}, ["kind"]),
                          ({**row["ledger"], "invocation_id": "another"}, ["invocation_id"]),
                          ({**row["ledger"], "source": "manual"}, ["source"]),
                          *(({**row["ledger"], name: 1}, [f"fields.{name}"]) for name in pinned.CALLED),
                          ({**row["ledger"], "prompt_chars": "120"}, ["fields.prompt_chars"]),
                          *(({key: value for key, value in row["ledger"].items() if key != name},
                             [f"fields.{name}"]) for name in pinned.CALLED),
                          ({**row["ledger"], "ts": row["ledger"]["ts"] + 1}, ["time"]),
                          ({**row["ledger"], "ts": True}, ["time"]),
                          ({k: v for k, v in row["ledger"].items() if k != "ts"}, ["time"])):
        assert pinned._ledger_apart(record, row) == apart, record
    for backref in ({"path": "/no/ledger", "offset": 0, "sha256": "a"},
                   {**row["backref"], "offset": 10 ** 9},
                   {**row["backref"], "offset": -1}, {**row["backref"], "offset": "0"}):
        assert pinned._ledger({"pinned-judge-166": {**row, "backref": backref}}) == {"pinned-judge-166": None}
    assert pinned._ledger({"pinned-judge-166": {**row, "backref": None}}) == {}
    # A ledger line is linked to its row by the digest of its bytes and not by its fields alone:
    # a line that holds the row's call under another digest is no line the row names, and the
    # count of the linked rows leaves it out.
    with acceptance.OfflineGuard(), pinned._resolved(world):
        rows, answer, origin = world.read()
        source = pinned._source(world.spool, world.pinned)
    held = {**ledger, "pinned-judge-166": {**ledger["pinned-judge-166"], "sha256": "0" * 64}}
    found, observed = pinned.reconcile(world.pinned, source, rows, answer, held, origin)
    unread = (f"the ledger line judge-ledger.jsonl at byte {row['backref']['offset']} that pinned row "
              f"pinned-judge-166 names is held under the digest {'0' * 64}, not {row['backref']['sha256']}")
    assert [(entry["class"], entry["event_id"], entry["finding"]) for entry in found] == [
        ("ledger-line-unread", "pinned-judge-166", unread),
        ("classifier-admits", None, ADMITTED.format(count=333, finding=unread))]
    assert observed["ledger"] == 332 and observed["excused"] == 333
    # A row no line of the pinned key holds, where the record still holds a row of it, is named
    # with the record's row beside it: the two accounts of the row are read one from the other.
    without = {event_id: lines for event_id, lines in source.items() if event_id != "pinned-judge-166"}
    found, observed = pinned.reconcile(world.pinned, without, rows, answer, ledger, origin)
    unsourced = ("pinned row pinned-judge-166 at " + MIDDLE + " is held by no line of the pinned key, "
                 "while the record holds a row of it")
    assert [(entry["class"], entry["event_id"], entry["finding"]) for entry in found] == [
        ("pinned-row-unsourced", "pinned-judge-166", unsourced),
        ("classifier-admits", None, ADMITTED.format(count=333, finding=unsourced))]
    assert observed["source"] == 332 and observed["record"] == 333 and observed["ledger"] == 333


def test_report_pinned_judge_reads_one_ledger_line_and_never_the_whole_ledger(tmp_path, monkeypatch):
    """The working judge ledger is larger than a reading should hold at once. A line the row
    names is read from its own offset, in pieces no longer than the line, and the file is never
    read whole. A line no newline ends within the limit is no line: the reading names none."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world")
        ledger = pinned._ledger(world.pinned)
    taken, opened = [], open

    class Piece:
        """A ledger as the reading opens it: every piece it takes is counted, and none is taken to
        the end of the file."""

        def __init__(self, handle):
            self.handle = handle

        def seek(self, *args):
            return self.handle.seek(*args)

        def read(self, size=-1):
            assert size > 0, "the ledger was read to its end"
            part = self.handle.read(size)
            taken.append(len(part))
            return part

        def close(self):
            self.handle.close()

    def counting(path, *args, **kwargs):
        return Piece(opened(path, *args, **kwargs))

    def whole(*args, **kwargs):
        raise AssertionError("the ledger was read whole")

    monkeypatch.setattr(pinned, "open", counting, raising=False)
    monkeypatch.setattr(Path, "read_bytes", whole)
    with acceptance.OfflineGuard():
        assert pinned._ledger(world.pinned) == ledger
        # One piece, of a few kilobytes, is taken for each of the 333 lines: no more than the
        # first piece's size for a line, and far less than a ledger read whole for each of them.
        assert len(taken) == 333 and sum(taken) <= 333 * 4096
        # Another ledger is read by its own path and not through the one read before it.
        altered = pinned._World(tmp_path / "altered", "judge-row-ledger-otherwise")
        assert pinned._ledger(altered.pinned) == pinned._ledger(
            pinned._World(tmp_path / "again", "judge-row-ledger-otherwise").pinned)
        assert pinned._ledger(altered.pinned)["pinned-judge-166"]["record"]["returncode"] == 1
    # The limit is written here as a number, one line at most a mebibyte, and is not read from
    # the module this test judges: the fixture is built to the number, so a module that reads
    # longer lines is seen here and not built into its own world.
    limit = 1 << 20
    beyond = tmp_path / "beyond.jsonl"
    beyond.write_bytes(b"x" * (limit + 1) + b"\n" + b"{}\n")
    row = world.pinned["pinned-judge-166"]
    unended = {"path": str(beyond), "offset": 0, "sha256": "a"}
    with acceptance.OfflineGuard():
        assert pinned._ledger({"pinned-judge-166": {**row, "backref": unended}}) == {"pinned-judge-166": None}
        # A line one byte past the limit is no line either, a line the limit holds whole is one,
        # and the line after it is read by its own offset.
        one_past = pinned._ledger({"pinned-judge-166": {**row, "backref": {**unended, "offset": 1}}})
        at_limit = pinned._ledger({"pinned-judge-166": {**row, "backref": {**unended, "offset": 2}}})
        held = pinned._ledger({"pinned-judge-166": {**row, "backref": {
            **unended, "offset": limit + 2}}})["pinned-judge-166"]
    assert one_past == {"pinned-judge-166": None}
    assert (at_limit["pinned-judge-166"]["offset"], at_limit["pinned-judge-166"]["length"]) == (2, limit)
    assert at_limit["pinned-judge-166"]["record"] is None
    assert (held["record"], held["length"]) == ({}, 3)


def test_report_pinned_judge_names_a_product_whose_replay_loses_a_row(tmp_path, monkeypatch):
    """The reading is judged on a product that loses one row on the way from the spool to the
    record: the run answers 1 and names the row and the line that holds it. A reading that found
    nothing there would prove a record that is not the one the runner wrote."""
    replay, places = store.replay, []

    def losing(session_id, *args, **kwargs):
        taken = replay(session_id, *args, **kwargs)
        seventh = pinned._source(Path(os.environ["AGENTCTL_TELEMETRY_SPOOL"]), pinned._pinned())["pinned-judge-7"]
        places.append(pinned._where(seventh[0]))
        conn = sqlite3.connect(os.environ["AGENTCTL_TELEMETRY_DB"])
        try:
            with conn:
                conn.execute("DELETE FROM events WHERE event_id = ?", ("pinned-judge-7",))
        finally:
            conn.close()
        return taken

    monkeypatch.setattr(store, "replay", losing)
    with acceptance.OfflineGuard():
        code, run = acceptance.run_guarded(acceptance.Spec(report=True), [pinned.PINNED_FAMILY])
    seventh = places[0]
    found = ("the record holds no row of pinned row pinned-judge-7, which the line "
             f"{seventh} holds")
    assert (code, run["ok"], run["diagnostic"]) == (REJECTED, False, found)
    reading = run["families"][0]
    assert (reading["family"], reading["kind"]) == (pinned.PINNED_FAMILY.name, "rejected")
    assert reading["modes"]["findings"] == [
        found, "the classifier fails no row of the pinned key and excuses 332 of them as the pinned "
               "loss where " + found]


def test_report_pinned_judge_names_a_replay_that_left_lines_unread(tmp_path, monkeypatch):
    """A replay that reports fewer rows inserted than the spool holds distinct events has left lines
    unread. The world is not read as the pinned rows then: the harness defect is named, and no
    finding is made of a record the product did not finish writing."""
    monkeypatch.setattr(store, "replay", lambda session_id, *args, **kwargs: {
        "inserted": 0, "deferred": False, "torn": 0, "superseded": 0, "drained": False, "failed": False})
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError, match=(
            r"the product's replay left the spool unread: \{'inserted': 0, ")):
        pinned.positive(acceptance.Spec(report=True, root=tmp_path))


def test_report_pinned_judge_names_each_line_by_its_place_in_the_file(tmp_path):
    """A spool line is named by its file, the byte it starts at, its length and the digest of its
    bytes without the newline that ends it, each as read again from the file by hand. A line named
    at another byte names another line."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world")
        world.write()
        source = pinned._source(world.spool, world.pinned)
        # A line of the pinned key is read under whatever event id it lies, and one of another
        # key under another event id is not: the row a control adds above the count is read by
        # its line alone, with no list that names it.
        added = pinned._World(tmp_path / "added", "judge-row-added")
        added.write()
        keyed = pinned._source(added.spool, {})
    path = world.spool / "unknown.jsonl"
    raw = path.read_bytes()
    assert set(source) == set(world.pinned) and len(source) == 333
    assert set(keyed) == set(world.pinned) | {"pinned-judge-added"}
    for event_id, lines in sorted(source.items()):
        assert len(lines) == 1
        for line in lines:
            held = raw[line["offset"]:line["offset"] + line["length"]]
            assert held.endswith(b"\n") and b"\n" not in held[:-1]
            assert len(held) == line["length"]
            assert hashlib.sha256(held[:-1]).hexdigest() == line["sha256"]
            assert json.loads(held) == line["event"] and line["key"] == ORDER["key"]
            assert line["event"]["event_id"] == event_id and line["file"] == path.name
    starts = sorted(lines[0]["offset"] for lines in source.values())
    assert starts[0] == 1 and len(starts) == 333 and raw.count(b"\n") == 335 * 2


def test_report_pinned_judge_writes_its_lines_as_the_product_s_emitter_does(tmp_path):
    """The private world's lines are written as the product's own emitter writes a line: the same
    bytes for one event, between the same newlines. A world written in another form would be read
    by the product otherwise than the working spool is."""
    from lib.telemetry import emit

    world = pinned._World(tmp_path / "world")
    world.spool.mkdir(parents=True)
    world.state.mkdir()
    with acceptance.OfflineGuard(), pinned._resolved(world):
        assert emit.emit(pinned.SESSION, "judge", {"source_key": ORDER["key"]}) is not None
        written = emit.spool_path(pinned.SESSION).read_bytes()
    event = json.loads(written.strip(b"\n"))
    assert written == pinned._line(event) and written.startswith(b"\n") and written.endswith(b"\n")


def test_report_pinned_judge_fault_escapes_where_its_own_cause_is_not_found(tmp_path, monkeypatch):
    """A fault is refused only for the finding its own change raises. Where the reading finds
    beside it only what the classifier answers, and not that finding, the fault has escaped and
    nothing pretends to a refusal."""
    reconcile = pinned.reconcile

    def without_the_cause(pinned_rows, source, rows, answer, ledger, origin):
        found, observed = reconcile(pinned_rows, source, rows, answer, ledger, origin)
        return [entry for entry in found if entry["class"] != "pinned-row-not-held"], observed

    monkeypatch.setattr(pinned, "reconcile", without_the_cause)
    with acceptance.OfflineGuard():
        verdict = pinned.negative(acceptance.Spec(report=True, root=tmp_path), "judge-row-missing")
    assert verdict["rejected"] == [] and verdict["classes"] == ["classifier-admits"]


@pytest.mark.parametrize("fault", pinned.FAULTS)
def test_report_refuses_each_way_the_pinned_rows_differ_from_what_the_runner_wrote(tmp_path, fault):
    """Each control changes the private world in one way and the reading refuses it for that cause
    alone: it names the row, the spool line or the ledger line that holds it and what the
    classifier then answered. Both edges of the window stay where they were. The classifier of the
    product, which excuses any rows of the key inside the window up to 333, still excuses the rows
    where one was lost, where one was replaced by another at the same count, where one carries a
    writer marker, where one is written a second time with a layer, where one lies under another
    session or provenance or names no ledger line, where the ledger holds another line where the
    row's lies, where the ledger ends before a row's call lies in it and where the record moved
    one off its line; where one row carries a layer the classifier refuses the key as unresolved
    rows, and by itself it refuses only the others."""
    _, (source, record, excused, ledger, refused, repeated), _ = REFUSED_ROWS[fault]
    with acceptance.OfflineGuard():
        verdict = pinned.negative(acceptance.Spec(report=True, root=tmp_path), fault)
        # The lines the refusal names are read from the bytes of the altered world after it ran.
        named = _refused(fault, tmp_path / f"pinned-judge-{fault}" / "altered")
    assert verdict["rejected"] == [f"{fault}: {finding}" for finding in named]
    assert verdict["classes"] == REFUSED_ROWS[fault][0]
    assert verdict["answered"] == {"pinned": 333, "source": source, "record": record, "excused": excused,
                                   "ledger": ledger, "refused": refused, "repeated": repeated,
                                   "edges": EDGES}


def test_report_pinned_judge_reads_a_row_written_twice_alike_as_one_row(tmp_path):
    """A spool line written a second time alike is one row written twice: the product's replay
    keeps one row of it and the reading refuses nothing, while it counts the second line. A
    reading that dropped the later lines would also drop the one that differs."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world", pinned.REPEATED)
        world.write()
        found, observed = pinned._findings(world)
        lines = pinned._source(world.spool, world.pinned)["pinned-judge-166"]
    assert found == []
    assert observed == {"pinned": 333, "source": 333, "record": 333, "excused": 333, "ledger": 333,
                        "refused": [], "repeated": 1, "edges": EDGES}
    assert len(lines) == 2 and lines[0]["offset"] < lines[1]["offset"]
    assert (lines[0]["sha256"], lines[0]["event"]) == (lines[1]["sha256"], lines[1]["event"])


@pytest.mark.parametrize("changed, cls, named", [
    ({"excused": {ORDER["loss"]: 332}}, "classifier-count",
     "the classifier excuses 332 rows of the pinned key as the pinned loss where the pinned rows are 333"),
    ({"excused": {}}, "classifier-count",
     "the classifier excuses None rows of the pinned key as the pinned loss where the pinned rows "
     "are 333"),
    ({"failures": [{"source_key": ORDER["key"], "class": "above_pinned_count"}]}, "classifier-refuses",
     "the classifier fails the pinned key where the record's rows are the pinned rows: "
     "[{'source_key': 'judge:method_statement', 'class': 'above_pinned_count'}]"),
], ids=["count-lower", "excuse-absent", "refused-though-held"])
def test_report_pinned_judge_names_a_classifier_that_answers_otherwise_than_its_record(tmp_path, changed,
                                                                                       cls, named):
    """The rows agree across the pinned list, the ledger, the spool and the record while the
    product's own answer, changed in one place, does not: a count of the excuse other than the
    number of the pinned rows, and a refusal of a key whose rows the record holds as the runner
    wrote them."""
    with acceptance.OfflineGuard():
        world = pinned._World(tmp_path / "world")
        world.write()
        rows, answer, origin = world.read()
        accounts = (world.pinned, pinned._source(world.spool, world.pinned), rows, answer,
                    pinned._ledger(world.pinned), origin)
        assert pinned.reconcile(*accounts)[0] == []
    found, observed = pinned.reconcile(*accounts[:3], {**answer, **changed}, *accounts[4:])
    assert [(entry["class"], entry["finding"]) for entry in found] == [(cls, named)]
    assert (observed["pinned"], observed["source"], observed["record"], observed["ledger"],
            observed["edges"]) == (333, 333, 333, 333, EDGES)


def test_report_pinned_judge_control_does_not_run_on_a_world_it_does_not_read_as_pinned(tmp_path,
                                                                                       monkeypatch):
    """A paired control changes one thing in a world the reading has first read as the pinned
    rows. A world it does not so read is no base for a control: none runs, and the harness
    defect is named."""
    stray = pinned._finding("pinned-row-unsourced", "pinned row pinned-judge-166 is held by no line")
    monkeypatch.setattr(pinned, "reconcile", lambda *accounts: ([stray], {}))
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError, match=(
            "judge-row-missing: the control's own whole world is not read as the pinned rows: "
            "pinned row pinned-judge-166 is held by no line")):
        pinned.negative(acceptance.Spec(report=True, root=tmp_path), "judge-row-missing")


def test_report_pinned_judge_control_is_no_refusal_for_a_cause_its_change_did_not_make(tmp_path,
                                                                                     monkeypatch):
    """A finding of a class the control's change cannot raise, and a classifier that answers
    otherwise than the change makes it, are other causes: the fault is not refused for them, and
    the harness defect names what was found."""
    reconcile = pinned.reconcile
    stray = pinned._finding("source-row-foreign", "a line holds an event that is not one of the pinned rows")

    def with_a_stray_line(pinned_rows, source, rows, answer, ledger, origin):
        """The reading of the world whose line carries a layer, with a finding of a class that
        change alone cannot raise."""
        found, observed = reconcile(pinned_rows, source, rows, answer, ledger, origin)
        layered = any("layer" in line["event"].get("fields", {})
                      for lines in source.values() for line in lines)
        return found + ([stray] if layered else []), observed

    monkeypatch.setattr(pinned, "reconcile", with_a_stray_line)
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError, match=(
            r"judge-row-wrong-layer: refused for another cause: \['a line holds an event that is not "
            r"one of the pinned rows'\]")):
        pinned.negative(acceptance.Spec(report=True, root=tmp_path), "judge-row-wrong-layer")
    monkeypatch.setattr(pinned, "reconcile", reconcile)
    real = report.classify_unresolved

    def under_another_name(conn, live, bound):
        """The product's own answer, with each refusal of a row named as another failure: the
        whole world still answers as the record holds it, and the layered one refuses otherwise."""
        answer = real(conn, live, bound)
        return {**answer, "failures": [{**failure, "class": "above_pinned_count"}
                                       for failure in answer["failures"]]}

    monkeypatch.setattr(report, "classify_unresolved", under_another_name)
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError, match=(
            r"judge-row-wrong-layer: the classifier fails the pinned key with \['above_pinned_count'\] "
            r"where the change makes it \['unresolved'\]")):
        (tmp_path / "answered").mkdir()
        pinned.negative(acceptance.Spec(report=True, root=tmp_path / "answered"), "judge-row-wrong-layer")


UNEXCUSED = "the classifier excuses None rows of the pinned key as the pinned loss where the pinned " \
             "rows are 333"


@pytest.mark.parametrize("name, value, findings", [
    ("FOREIGN_JUDGE_KEY", "judge:other",
     ["the product pins the key as 'judge:other' where the order gives 'judge:method_statement'", UNEXCUSED]),
    ("FOREIGN_JUDGE_LOSS", "another:loss",
     ["the product pins the loss as 'another:loss' where the order gives "
      "'foreign_judge_residual:judge:method_statement'", UNEXCUSED]),
    ("FOREIGN_JUDGE_WINDOW", (EDGES[0], "2026-12-14T20:02:39.119173+00:00"),
     ["the product pins the window as ('2026-12-08T07:58:10.864006+00:00', "
      "'2026-12-14T20:02:39.119173+00:00') where the order gives "
      "('2026-12-08T07:58:10.864006+00:00', '2026-12-14T20:02:39.119172+00:00')"]),
    ("FOREIGN_JUDGE_ROWS", 334, ["the product pins the count as 334 where the order gives 333"]),
], ids=["key", "loss", "window", "count"])
def test_report_pinned_judge_names_a_product_that_pins_other_rows_than_the_order(tmp_path, monkeypatch,
                                                                               name, value, findings):
    """The rows are the order's: the key, the loss, the window and the count are read from the
    order and the product's own are held against them. A product that pins any of them otherwise
    is named first, whatever its rows then read: under another key or loss its classifier excuses
    no row, and that is read beside the product's own pins."""
    monkeypatch.setattr(report, name, value)
    with acceptance.OfflineGuard():
        reading = pinned.positive(acceptance.Spec(report=True, root=tmp_path))
    assert (reading["ok"], reading["diagnostic"]) == (False, findings[0])
    assert reading["findings"] == findings


def test_report_pinned_judge_names_a_fault_it_does_not_know(tmp_path):
    with acceptance.OfflineGuard(), pytest.raises(acceptance.ContractError,
                                                  match="the pinned judge family knows no fault 'no-such'"):
        pinned.negative(acceptance.Spec(report=True, root=tmp_path), "no-such")


def test_report_pinned_judge_verdict_goes_through_the_product_s_own_paths():
    """The family's verdict is the product's own: it names the lookup, the classifier and the
    replay, each of which the delivery holds, and it runs wherever the report does."""
    assert pinned.PINNED_FAMILY.name == "report-pinned-judge"
    assert pinned.PINNED_FAMILY.flags == ("report",) and pinned.PINNED_FAMILY.faults == pinned.FAULTS
    assert pinned.PINNED_FAMILY.entries == (
        "lib.telemetry.report.unresolved_source_keys", "lib.telemetry.report.classify_unresolved",
        "lib.telemetry.store.replay")
    assert acceptance.Spec(report=True).enabled(pinned.PINNED_FAMILY)
    assert not acceptance.Spec(report=False).enabled(pinned.PINNED_FAMILY)
    assert acceptance._unentered(pinned.PINNED_FAMILY) is None
    assert mode.unreached_rows([pinned.PINNED_FAMILY]) == []
    assert mode.unreached_rows([dataclasses.replace(pinned.PINNED_FAMILY, entries=("no.such.function",))]) == [{
        "mode": "report", "kind": "product entry", "source": pinned.PINNED_FAMILY.name,
        "obligation": "entry 'no.such.function' cannot be resolved: ModuleNotFoundError(\"No module named 'no'\")"}]


def test_report_proves_the_pinned_judge_rows_with_each_of_its_paired_controls():
    """In the mode's own run the pinned judge rows prove what the product's replay and
    classifier do on the private record and refuse each of the sixteen changes: sixteen
    refusals, no escape."""
    _, run = _run(*BOTH)
    verdicts = [entry for entry in run["families"] if entry["family"] == pinned.PINNED_FAMILY.name]
    starts = [f"fault {fault!r} rejected: {fault}: " for fault in pinned.FAULTS]
    assert len(starts) == 16
    assert [entry["kind"] for entry in verdicts] == ["proved"] * (1 + len(starts))
    assert [entry["diagnostic"][:len(start)] for entry, start in zip(verdicts[1:], starts)] == starts


def test_report_answers_1_naming_a_pinned_judge_control_that_escapes(monkeypatch):
    """A reading that refuses nothing reads every altered world as it reads the whole one: each
    fault escapes, the paired control fails, and the run answers 1 and never 0."""
    reconcile = pinned.reconcile
    monkeypatch.setattr(pinned, "reconcile", lambda *accounts: ([], reconcile(*accounts)[1]))
    code, run = _run(*BOTH)
    assert (code, run["ok"]) == (REJECTED, False)
    assert run["diagnostic"] == ("the paired negative control failed: fault escaped detection in "
                                 + pinned.PINNED_FAMILY.name)


def test_report_answers_1_naming_a_reading_that_finds_the_rows_are_not_the_pinned_rows(monkeypatch):
    """A reading that finds the record's rows are not the pinned rows answers 1 and names the
    row, and still reports the live evidence it could not take."""
    found = "the record holds no row of pinned row pinned-judge-166"
    monkeypatch.setattr(pinned.PINNED_FAMILY, "positive", lambda spec: {"ok": False, "diagnostic": found})
    code, run = _run(*BOTH)
    assert (code, run["ok"]) == (REJECTED, False)
    assert run["diagnostic"] == found
    assert (pinned.PINNED_FAMILY.name, pinned.LIVE) in [(row["source"], row["obligation"])
                                                        for row in run["missing_inputs"]]
