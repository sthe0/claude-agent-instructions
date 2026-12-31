"""The `substrate` mode of the acceptance command: difficulty mass per functional place on
private records, read through the product's own command and library and held to numbers
counted by hand, to the fixture's pinned identity and to the calibration the order keeps. The
control of the mode refuses only on proof that the place its fault took from the record is gone
from the ranking and that every other place kept its mass: a fault the control did not catch,
a change the fault did not make and a reading that differs in any other way are no refusal.
The mode reads no working record in this version, so a run in which every private reading holds
answers 2 and names the evidence it still owes."""
from __future__ import annotations

import dataclasses

import pytest

from test_telemetry_acceptance import INVOCATIONS, _holder, _parse, _work_of_the_mode, command
from lib import test_slots  # noqa: E402
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_history as history  # noqa: E402
from lib.telemetry import acceptance_substrate as mode  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
FAMILY_FLAGS = ("difficulty-scope", "fixture-identity")
# The least count of findings the calibration check holds by itself: the check's own number.
OWN_COUNT = next(field.default for field in dataclasses.fields(acceptance.Spec)
                 if field.name == "min_calibration_findings")


def _line(*needed: str) -> list:
    """The order's line of the mode that holds each of `needed`, as the approved plan gives it.
    The plan reads the threshold of its calibration line from the configuration; the mode reads
    the same row."""
    words = next(words for words in INVOCATIONS if words.startswith("substrate ")
                 and all(need in words.split() for need in needed)).split()[1:]
    return [str(int(mode._threshold())) if word == "$V" else word for word in words]


PLAN, CALIBRATION, CONTROL = _line("--verify-fixture-identity"), _line("--expect-threshold"), _line("--fault")


def _run(*words: str) -> "tuple[int, dict]":
    """The mode's exit code and report for one command line."""
    return command.run(_parse(["substrate", *words]))


def _mode(report: dict) -> dict:
    """What the family of the mode gave in a run: the reading or the control that answered."""
    return next(entry for entry in report["families"] if entry["family"] == mode.FAMILY.name)["modes"]


def _answered(monkeypatch, change) -> None:
    """Stand in for the product's command: its exit and answer are changed as `change` says."""
    real = mode._command
    monkeypatch.setattr(mode, "_command", lambda argv: change(argv, *real(argv)))


def _by_another_threshold(argv: list, code: int, payload: dict) -> "tuple[int, dict]":
    """The command ranks by another threshold than it was asked for. The calibration's answer
    ranks by none and carries none, so it is the command's own."""
    at = payload.get("threshold")
    return code, payload if at is None else {**payload, "threshold": at + 1}


def _refusing(argv: list, code: int, payload: dict) -> "tuple[int, dict]":
    """The command refuses and still prints an answer."""
    return 2, payload


def _spend(spend) -> "callable":
    """A command that shows each place's spend as `spend` makes it of the cost of its token rows."""
    return lambda argv, code, payload: (code, {**payload, "findings": [
        {**row, "spend_usd": spend(row["spend_usd"])} for row in payload["findings"]]})


def _check_admitting(argv: list, code: int, payload: dict) -> "tuple[int, dict]":
    """The command's own check admits the least count of findings it must refuse."""
    return (0, payload) if "--check" in argv else (code, payload)


def _census_changed(monkeypatch, at: int, change) -> None:
    """Stand in for the census the control reads before its fault and after it: the reading
    number `at` is changed as `change` says, every other reading is the record's own. `change`
    receives the causes by their row, the tasks, the rows the fault takes and the other rows."""
    real = mode._census
    readings, faulted, outside = [], [], []

    def census(record):
        causes, tasks = real(record)
        readings.append(1)
        if len(readings) == 1:
            faulted.extend(sorted(row for row, value in causes.items() if value[8] == mode.PLACE))
            outside.extend(sorted(row for row, value in causes.items() if value[8] != mode.PLACE))
        if len(readings) == at:
            causes, tasks = change(dict(causes), list(tasks), faulted, outside)
        return causes, tasks

    monkeypatch.setattr(mode, "_census", census)


def _another_row(causes: dict, tasks: list, faulted: list, outside: list) -> tuple:
    """A row outside the fault's differs in a column the fault takes."""
    value = causes[outside[0]]
    causes[outside[0]] = value[:5] + (None if value[5] is None else 1 - value[5],) + value[6:]
    return causes, tasks


def _column_beside(causes: dict, tasks: list, faulted: list, outside: list) -> tuple:
    """A row of the fault's differs in a column the fault leaves as it was."""
    value = causes[faulted[0]]
    causes[faulted[0]] = value[:3] + (None if value[3] is not None else "another category",) + value[4:]
    return causes, tasks


def _row_lost(causes: dict, tasks: list, faulted: list, outside: list) -> tuple:
    """A row of the fault's is gone from the record."""
    del causes[faulted[0]]
    return causes, tasks


def _task_added(causes: dict, tasks: list, faulted: list, outside: list) -> tuple:
    """The record holds a task it did not hold."""
    return causes, [*tasks, ("live", "one-more", 0, "resolved", "medium", 0)]


def _apart(tmp_path_factory, *words: str) -> "tuple[int, dict]":
    """One command line of the mode run apart from the machine's shared test slots and heavy
    reservation: the line takes both from a directory of its own. A run at the scope of a module
    comes before the slots a test's fixture hands it, so a line every test of the module reads is
    run this way."""
    with pytest.MonkeyPatch.context() as patch:
        slots = tmp_path_factory.mktemp("substrate-slots")
        patch.setenv(test_slots.DIR_ENV, str(slots))
        patch.delenv(test_slots.HELD_ENV, raising=False)
        return _run(*words)


@pytest.fixture(scope="module")
def plan_line(tmp_path_factory) -> "tuple[int, dict]":
    """The order's line run once on private records: every reading of it shares the one run."""
    return _apart(tmp_path_factory, *PLAN)


def test_substrate_line_shared_by_the_module_takes_slots_and_reservation_apart_from_the_machine(
        tmp_path, monkeypatch, tmp_path_factory):
    """A line every test of the module reads is taken while another operation keeps the heavy
    reservation of the machine's directory of slots, as it is kept while the whole test set runs
    with this module inside it. Run apart, the line takes a slot and the reservation of a
    directory of its own and ends as its work ends. Run on the machine's directory, it is not
    started, and its report has neither the families nor the missing inputs that the readings of
    the module need."""
    machine = tmp_path / "machine"
    monkeypatch.setenv(test_slots.DIR_ENV, str(machine))
    answered = (0, {"families": [], "missing_inputs": []})
    _work_of_the_mode(monkeypatch, "substrate", lambda arguments: answered)
    other = _holder(machine, command.acceptance_suite.HEAVY_LOCK)
    try:
        assert _apart(tmp_path_factory, *PLAN) == answered
        code, report = _run(*PLAN)
    finally:
        other.kill()
        other.wait(timeout=30)
    assert code == MISSING
    assert report["not_started"] == f"another heavy operation is in course (held by pid {other.pid})"
    assert not {"families", "missing_inputs"} & set(report)


def test_substrate_answers_2_naming_the_live_evidence_the_plan_s_line_owes(plan_line):
    """The order's line: every private reading holds with its paired controls — the mass of
    every place against numbers counted by hand, the fixture's identity, the three places at
    the threshold, the scope of an exit — and the run still answers 2, because this version reads
    no working record and a private record is no report of it. What is still owed is named: the
    working record, each rule the product's readers do not hold yet and what each family the
    line enables owes."""
    code, report = plan_line
    owed = report["missing_inputs"]
    assert (code, report["ok"]) == (MISSING, False)
    assert [entry for entry in report["families"] if entry["kind"] != "proved"] == []
    assert {entry["family"] for entry in report["families"]} == set(FAMILY_FLAGS) | {mode.FAMILY.name}
    assert [(row["source"], row["obligation"]) for row in owed] == [
        *[(mode.FAMILY.name, obligation) for obligation in mode.LIVE.values()],
        *[(mode.FAMILY.name, case["rule"]) for case in mode.RULE_CASES],
        *[(family.name, obligation) for family in command.FAMILIES if family.name in FAMILY_FLAGS
          for obligation in family.live]]
    assert report["diagnostic"] == f"missing input: live evidence for {mode.FAMILY.name}: {mode.LIVE[mode.RECORD]}"


def test_substrate_names_what_the_readers_give_where_they_do_not_hold_a_rule(plan_line):
    """Each rule the order asks and the product's readers do not hold yet is owed with what
    they gave on its own record, and is never counted as covered: the reading holds, and what
    the reader weighs or the places it credits are not what the order's case requires."""
    reading = _mode(plan_line[1])
    assert (reading["ok"], reading["violations"]) == (True, [])
    owed = {row["obligation"]: row for row in reading["owed"]}
    assert list(owed) == [case["rule"] for case in mode.RULE_CASES]
    for case in mode.RULE_CASES:
        row = owed[case["rule"]]
        assert (row["kind"], row["source"]) == ("rule", mode.FAMILY.name)
        assert row["gaps"] or row["reading"]["places"] != case["places"]
        # Each difficulty whose weighing the reader gives differs from what the order requires
        # is named for the part that differs, its case or its mass, and for no other part; a rule
        # may be unheld in the places it credits alone, with nothing wanting in the weighing.
        weighed = dict(row["reading"]["weighed"])
        wanted = sorted((name, part) for name, held in case["required"].items()
                        for part, index in (("case", 0), ("mass", 1))
                        if (weighed.get(name) or (None, None))[index] != held[index])
        assert sorted(map(tuple, row["gaps"])) == wanted
        assert weighed != dict(case["required"]) or row["reading"]["places"] != case["places"]


def test_the_family_flags_the_substrate_reads_are_those_of_its_own_row():
    """The families a run of the mode can enable are read from the flags among the options of
    the mode's own row: a flag added to the row reaches the mode, and none outside the row does."""
    row = {option.rstrip("=#")[2:].replace("-", "_") for option in command.MODES["substrate"].split()}
    assert set(mode.FAMILY_FLAGS) == row & set(command.FAMILY_FLAGS)
    assert [family.name for family in mode.enableable(command.FAMILIES)] == list(FAMILY_FLAGS)


def test_substrate_holds_the_calibration_to_the_order_s_numbers_and_its_control_to_the_place():
    """The order's calibration line holds the calibration to the order's threshold and to three
    places; every private reading holds and the run answers 2 for the working record. The
    order's control answers 1: the place the fault took from the record is gone from the
    ranking at the threshold, and the refusal names each fact of it apart — the ranking, the
    score the places keep and the rows counted without a place."""
    code, report = _run(*CALIBRATION)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["diagnostic"] == f"missing input: live evidence for {mode.FAMILY.name}: {mode.LIVE[mode.RECORD]}"
    assert {entry["family"] for entry in report["families"]} == {mode.FAMILY.name}
    code, report = _run(*CONTROL)
    assert (code, report["ok"]) == (REJECTED, False)
    control = _mode(report)
    assert next(entry for entry in report["families"] if entry["family"] == mode.FAMILY.name)["kind"] == "rejected"
    # By hand from the fixture alone: the rows at the place score the fallback each.
    rows, rest = divmod(mode.IDENTITY["mass_at_28"][mode.PLACE], mode.FALLBACK)
    assert (rows, rest) == (14, 0)
    kept = [place for place, _mass in sorted(mode.IDENTITY["mass_at_28"].items(), key=lambda row: (-row[1], row[0]))
            if place != mode.PLACE]
    assert control["rejected"] == [
        f"{mode.FAULT}: the record no longer ranks {mode.PLACE} at {mode.THRESHOLD}; it ranks {kept}",
        f"{mode.FAULT}: {rows} rows no longer score at {mode.PLACE}; the fixture's places score "
        f"{mode.IDENTITY['placed_score'] - rows * mode.FALLBACK}, not {mode.IDENTITY['placed_score']}",
        f"{mode.FAULT}: {rows} rows more are counted without a place and ranked nowhere: "
        f"{mode.IDENTITY['unplaced_counted_only'] + rows}, not {mode.IDENTITY['unplaced_counted_only']}"]
    assert control["fault"] == mode.FAULT
    assert control["observed"]["rows at the place"] == rows
    assert [place for place, _mass in control["observed"]["ranking"]][:2] == kept
    assert mode.PLACE not in [place for place, _mass in control["observed"]["ranking"]]
    census = control["observed"]["census"]
    assert census["ranked_at_28"] == sorted(kept)
    assert (census["placed_score"], census["without_place"]) == (
        mode.IDENTITY["placed_score"] - rows * mode.FALLBACK,
        mode.IDENTITY["unplaced_counted_only"] + rows)


@pytest.mark.parametrize("words, refused", [
    (["--expect-threshold", "28"], "unrecognized options: --expect-threshold is given without --calibration"),
    (["--min-calibration-findings", "3"],
     "unrecognized options: --min-calibration-findings is given without --calibration"),
    (["--calibration", "--expect-threshold", "27"],
     f"unrecognized option value: --expect-threshold 27.0 is not the order's {mode._threshold()}"),
    (["--calibration", "--expect-threshold", "twenty-eight"],
     f"unrecognized option value: --expect-threshold twenty-eight is not the order's {mode._threshold()}"),
    (["--calibration", "--min-calibration-findings", "0"],
     "unrecognized option value: --min-calibration-findings 0 is no count of findings"),
], ids=["threshold-without-calibration", "count-without-calibration", "another-threshold",
        "threshold-as-text", "no-count"])
def test_substrate_refuses_the_options_it_cannot_read(words, refused):
    """A number bounding the calibration is read only beside the calibration, the threshold the
    check is held to is the order's own and the least count of findings is at least one. Each
    is refused before any reading runs, by what the line says."""
    code, report = _run(*words)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["refused"] == [refused] and report["diagnostic"] == refused
    assert "families" not in report


def test_substrate_asks_the_check_for_the_order_s_numbers_however_the_line_carries_them():
    """The threshold the line names is a number, however the line writes it; a number the line
    leaves out is the check's own and never an absent one; the coverage of an exit is the
    difficulty-scope family's to read."""
    own = {field.name: field.default for field in dataclasses.fields(acceptance.Spec)}
    assert (own["expect_threshold"], own["min_calibration_findings"]) == (None, OWN_COUNT)
    for word in ("28", "28.0"):
        spec = mode.spec_of(_parse(["substrate", "--calibration", "--expect-threshold", word,
                                    "--min-calibration-findings", "4"]))
        assert (spec.expect_threshold, spec.min_calibration_findings) == (mode._threshold(), 4)
    spec = mode.spec_of(_parse(["substrate", "--calibration"]))
    assert (spec.expect_threshold, spec.min_calibration_findings) == (None, OWN_COUNT)
    spec = mode.spec_of(_parse(["substrate"]))
    assert (spec.expect_threshold, spec.min_calibration_findings,
            spec.substrate, spec.require_positive_and_negative, spec.verify_difficulty_scope) == (
                None, OWN_COUNT, True, True, False)
    assert mode.spec_of(_parse(["substrate", "--require-exit-coverage"])).verify_difficulty_scope is True


def test_substrate_names_a_fault_it_does_not_know():
    code, report = _run("--fault", "no-such-fault")
    assert (code, report["ok"]) == (MISSING, False)
    assert "unknown fault 'no-such-fault'" in report["diagnostic"] and mode.FAULT in report["diagnostic"]


def test_substrate_answers_2_for_a_fault_the_control_did_not_catch(monkeypatch):
    """A command that answers after the fault as it answered before it ranks the place the
    fault took from the record: the control escaped. A miss is neither a refusal nor a proof:
    the run answers 2 and names the fault."""
    real, answers = mode._command, []

    def as_before(argv):
        code, payload = real(argv)
        answers.append(payload)
        return code, answers[0]

    monkeypatch.setattr(mode, "_command", as_before)
    code, report = _run(*CONTROL)
    assert (code, report["ok"], report["escaped"]) == (MISSING, False, mode.FAULT)
    assert report["diagnostic"] == f"fault {mode.FAULT!r} escaped detection in {mode.FAMILY.name}"
    assert f"still read ranking it at {mode.THRESHOLD}" in _mode(report)["escaped"]


def test_substrate_answers_2_for_a_fault_beside_which_another_reading_differs(monkeypatch):
    """A fault beside which another reading of the line differs is no answer about the fault:
    the run answers 2 and does not report the fault as caught or as missed."""
    other = next(family for family in command.FAMILIES if family.name == "fixture-identity")
    monkeypatch.setattr(other, "positive", lambda spec: {"ok": False, "diagnostic": "the fixture moved"})
    code, report = _run("--verify-fixture-identity", "--fault", mode.FAULT)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["diagnostic"] == f"the fault {mode.FAULT!r} is not the sole cause"
    assert "escaped" not in report


@pytest.mark.parametrize("at, change, when, named", [
    (2, _another_row, "as it was applied", "rows moved ["),
    (2, _column_beside, "as it was applied", "rows moved outside the columns the fault takes ["),
    (2, _row_lost, "as it was applied", "rows lost ["),
    (2, _task_added, "as it was applied", "tasks moved"),
    (3, _another_row, "after the readings", "rows moved ["),
], ids=["another-row", "column-beside", "row-lost", "task-added", "after-the-readings"])
def test_substrate_control_is_no_refusal_for_a_change_the_fault_did_not_make(monkeypatch, at, change, when, named):
    """The control reads the record's rows before its fault, as the fault was applied and after
    its readings. A row outside the fault's that moved, a column the fault leaves, a row lost,
    a task added — each is a change the fault did not make: the control cannot say what it
    read, so it is a defect of the control and never a refusal of the fault."""
    _census_changed(monkeypatch, at, change)
    code, report = _run(*CONTROL)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["diagnostic"].startswith(
        f"missing evidence: {mode.FAMILY.name}: fault:{mode.FAULT}: the record differs from the one read "
        f"before the fault by more than the fault {when}: ")
    assert named in report["diagnostic"]


def test_substrate_control_is_no_refusal_for_a_baseline_it_does_not_read_as_the_fixture(monkeypatch):
    """The control shows its baseline first: the fixture filed whole, ranked as the order says.
    A command that reads the baseline by another threshold makes the control a defective one;
    that is no refusal of the fault."""
    _answered(monkeypatch, _by_another_threshold)
    code, report = _run(*CONTROL)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["diagnostic"].startswith(
        f"missing evidence: {mode.FAMILY.name}: fault:{mode.FAULT}: the fault's baseline is not read as the "
        "fixture is: the command's reading of the baseline: threshold is ")


def test_substrate_control_is_no_refusal_for_a_reading_after_the_fault_that_differs_otherwise(monkeypatch):
    """The altered record is read by the order's arithmetic, the library and the command. A
    command that weighs a place otherwise after the fault differs from that arithmetic in a way
    the fault does not explain: the control is defective and is no refusal."""
    real, answers = mode._command, []

    def heavier(argv):
        code, payload = real(argv)
        answers.append(1)
        if len(answers) == 2:
            first = {**payload["ranking"][0], "mass": payload["ranking"][0]["mass"] + 1}
            return code, {**payload, "ranking": [first, *payload["ranking"][1:]]}
        return code, payload

    monkeypatch.setattr(mode, "_command", heavier)
    code, report = _run(*CONTROL)
    assert (code, report["ok"]) == (MISSING, False)
    # By hand: the place ranked first on the altered fixture keeps the fixture's own score.
    mass = mode.IDENTITY["mass_at_28"]["plan_review"]
    assert report["diagnostic"] == (
        f"missing evidence: {mode.FAMILY.name}: fault:{mode.FAULT}: the altered record is not read as it is: "
        f"the command's reading of the altered record: ranking[0] is ['plan_review', {mass + 1}], "
        f"not ['plan_review', {mass}]")


def test_substrate_control_is_no_refusal_for_a_census_that_differs_from_the_hand_count(monkeypatch):
    """The census of the altered fixture is counted by hand. A reader that gives another score
    than that count differs by more than the fault: the control is defective and is no refusal."""
    real, readings = mode.filed_fixture, []

    def census(*args, **kwargs):
        reading = real(*args, **kwargs)
        readings.append(1)
        if len(readings) == 2:
            return {**reading, "placed_score": reading["placed_score"] + 1}
        return reading

    monkeypatch.setattr(mode, "filed_fixture", census)
    code, report = _run(*CONTROL)
    assert (code, report["ok"]) == (MISSING, False)
    assert report["diagnostic"].startswith(
        f"missing evidence: {mode.FAMILY.name}: fault:{mode.FAULT}: the altered record's census differs from "
        "the fixture's by more than the fault: placed_score is ")


@pytest.mark.parametrize("kind", ["threshold", "refusal", "spend", "unbounded"])
def test_substrate_names_a_reading_that_differs_from_the_answer_it_is_held_to(tmp_path, monkeypatch, kind):
    """The command's answer is held to what the order asks and to the cost of the declaration's
    token rows counted by hand, never to the answer's own numbers: the threshold is the one the
    answer prints and not the one the line asked for, an exit other than 0 is no reading
    whatever was printed behind it, a spend is compared with the hand cost and a number that is
    no finite number is named where it lies."""
    changes = {"threshold": _by_another_threshold, "refusal": _refusing,
               "spend": _spend(lambda cost: cost * 10), "unbounded": _spend(lambda _cost: float("nan"))}
    named = {
        "threshold": ["the command's reading of the declared record: default.threshold is 29.0, not 28.0"],
        "refusal": ["the command's reading of the declared record exits 2, not 0",
                    "the command's reading of the declared record: default is None, not "],
        "spend": [f"the spend of {place} is {cost * 10}, not {cost}"
                  for place, cost in mode.HAND_SPEND.items() if cost],
        "unbounded": ["the command's answer boundary.findings[0].spend_usd is nan"],
    }[kind]
    _answered(monkeypatch, changes[kind])
    violations, _evidence = mode._independent(tmp_path)
    assert violations and all(any(line.startswith(start) for line in violations) for start in named), violations


def test_substrate_answers_1_naming_a_reading_that_found_a_defect(monkeypatch):
    """A private reading that finds a defect in the product answers 1 and names the defect
    first: the command's own check admits the least count of findings it must refuse. The run
    still names the live evidence it could not take."""
    _answered(monkeypatch, _check_admitting)
    code, report = _run()
    assert (code, report["ok"]) == (REJECTED, False)
    assert report["diagnostic"] == "the command's check more answers 0, not 1"
    assert next(entry for entry in report["families"] if entry["family"] == mode.FAMILY.name)["kind"] == "rejected"
    assert [(row["source"], row["obligation"]) for row in report["missing_inputs"]] == [
        *[(mode.FAMILY.name, obligation) for obligation in mode.LIVE.values()],
        *[(mode.FAMILY.name, case["rule"]) for case in mode.RULE_CASES]]


def test_substrate_answers_2_where_the_defect_leaves_its_control_no_baseline(monkeypatch):
    """A command that ranks by another threshold than it was asked for is a defect, and the
    reading names it. The control of the same run reads its baseline through the same command:
    a baseline that is not the fixture's own leaves it no verdict, and the run answers 2
    naming that — never 1, which would read as the control's refusal of its fault. The
    rejection the reading found stays in the report with what it found."""
    _answered(monkeypatch, _by_another_threshold)
    code, report = _run()
    assert (code, report["ok"]) == (MISSING, False)
    another = float(mode.THRESHOLD) + 1
    assert report["diagnostic"] == (
        f"missing evidence: {mode.FAMILY.name}: fault:{mode.FAULT}: the fault's baseline is not read as the "
        f"fixture is: the command's reading of the baseline: threshold is {another}, not {mode.THRESHOLD}")
    entries = [entry for entry in report["families"] if entry["family"] == mode.FAMILY.name]
    assert [entry["kind"] for entry in entries] == ["rejected", "missing"]
    assert entries[0]["modes"]["violations"][0] == (
        f"the command's reading of the declared record: default.threshold is {another}, "
        f"not {mode._threshold()}")


def test_substrate_owes_its_live_evidence_and_each_product_function_to_the_command():
    """What no run of the mode can take is a row of what the command owes: the live evidence of
    the mode and of each family its row can enable, and a product function a family names that
    the delivery does not hold."""
    rows = {(row["mode"], row["kind"], row["source"], row["obligation"]) for row in command.owed()}
    expected = {("substrate", "live evidence", mode.FAMILY.name, obligation) for obligation in mode.LIVE.values()}
    expected |= {("substrate", "live evidence", family.name, obligation)
                 for family in command.FAMILIES if family.name in FAMILY_FLAGS for obligation in family.live}
    assert expected <= rows
    assert "substrate" not in command.undelivered()
    held = acceptance.Family("a family", (), None, None, (), (), mode.FAMILY.entries)
    lacking = acceptance.Family("a family", (), None, None, (), (), ("no.such.module.function",))
    assert mode.unreached_rows([held]) == []
    assert mode.unreached_rows([lacking]) == [{
        "mode": "substrate", "kind": "product entry", "source": "a family",
        "obligation": "entry 'no.such.module.function' cannot be resolved: "
                      "ModuleNotFoundError(\"No module named 'no'\")"}]


def test_the_fixture_s_rows_are_read_as_its_own_whatever_order_the_report_lists_them_in():
    """A later filing adds its rows after the earlier ones. The rows are read as the fixture's
    own by what each row is and not by its place in the report; a row that is not the
    fixture's, or one of its rows held in the place of another, is not the fixture's. How many
    rows the record holds is read apart from this."""
    own = [str(history.uuid.uuid5(history.uuid.NAMESPACE_URL, f"{history.FIXTURE_SHA256}:{index}"))
           for index in range(history.IDENTITY["unaligned_rows"])]
    rows = lambda names: [{"difficulty": name} for name in names]  # noqa: E731
    assert history._content_id(rows(own)) == history._content_id(rows(own[5:] + own[:5])) == "pinned-by-content"
    assert history._content_id(rows(own[:234])) == "pinned-by-content"
    assert history._content_id(rows(own[:-1] + ["another row"])) == "not the fixture's own row ids"
    assert history._content_id(rows([*own[:-1], own[0]])) == "not the fixture's own row ids"
    assert history._content_id([]) == "not the fixture's own row ids"
