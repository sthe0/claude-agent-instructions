"""The acceptance command's own contract: which status each outcome gets, that an unknown
clause, a missing input or a default is never a success, and that a run leaves the working
record and spool alone. What the contract families judge about the product is their report;
here the families are small stand-ins with a known outcome, so the status is read from a
cause the test controls."""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


command = _load("telemetry-acceptance")

# The same module object the command uses: loading the command put `scripts` on the path.
from lib.telemetry import acceptance  # noqa: E402

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE


def stand_in_entry(*args, **kwargs):
    """The entry a stand-in names. Nothing calls it: a stand-in's status is read from a cause
    the test controls, and the product is judged by the real families
    (test_a_verdict_needs_the_product_entry_the_family_names). The name is one the run can
    reach, so that a stand-in is judged by its outcome and not sent away for an unreachable
    entry."""


# A family may name only an entry the run can reach; a stand-in names this test module's own.
_AN_ENTRY = f"{__name__}.stand_in_entry"


def _family(name, positive, negative=None, faults=(), flag=None):
    return acceptance.Family(name, (flag or f"verify_{name}",), positive, negative, faults,
                              (), (_AN_ENTRY,))


def _spec(families, **options):
    """The spec of a run that enables each family by its first flag, as the command line gives it:
    a switch is on, and the one flag that takes a value carries the order's scope."""
    spec = acceptance.Spec(**options)
    for family in families:
        setattr(spec, family.flags[0], "sessions-and-explicit-tasks" if family.flags[0] == "deadline_scope"
                else True)
    return spec


def _run(families, **options):
    return acceptance.run_contracts(_spec(families, **options), families)


def _prove(spec):
    return {"ok": True}


def _reject(spec):
    return {"ok": False, "diagnostic": "the product left the contract"}


def _refuse(spec, fault):
    return {"rejected": [f"{fault}: refused as the order requires"], "fault": fault}


def _escape(spec, fault):
    return {"rejected": [], "fault": fault}


# --- a family judges the product, not a stand-in ------------------------------------------

def test_the_source_merge_family_reads_the_product_merge_and_its_three_refusals(tmp_path):
    """The family's evidence is the product's merge: the two orders end in the oracle's
    state; the opening under two tasks is refused by the product's own rule; a child linked
    to no task and a message counted twice are found in the merged record in both orders of
    the imports, in the facts named and in no other, with as many rows in each table as the
    sound merge holds."""
    from lib.telemetry import acceptance_safety

    def run(mode, name: str, fault: str = None):
        root = tmp_path / name
        root.mkdir()
        spec = acceptance.Spec(verify_source_merge=True, root=root)
        return mode(spec) if fault is None else mode(spec, fault)

    positive = run(acceptance_safety.source_merge_positive, "positive")
    assert positive["ok"], positive["diagnostic"]
    doubled = run(acceptance_safety.source_merge_negative, "doubled", "duplicate-epoch")["rejected"]
    assert len(doubled) == 2 and all("one opening is one epoch" in line for line in doubled), doubled
    sound = acceptance_safety._merged(acceptance_safety._two_sources(tmp_path / "sound"))
    sound = sound["live_first"]["states"][-1]["rows"]
    for fault, facts in (("orphaned-child", ["links", "unattached"]),
                         ("double-counted-total", ["token_total", "tokens"])):
        result = run(acceptance_safety.source_merge_negative, fault, fault)
        assert len(result["rejected"]) == 2, result
        assert all(form["differing"] == facts and form["rows"] == sound
                   for form in result["forms"].values()), result["forms"]


def _named_entries():
    """(family, product entry) for every entry a family of the command names."""
    return [(family, name) for family in command.FAMILIES for name in family.entries]


def _entry_id(case) -> str:
    return f"{case[0].name}:{case[1]}"


@pytest.mark.parametrize("case", _named_entries(), ids=_entry_id)
def test_a_verdict_needs_the_product_entry_the_family_names(monkeypatch, case):
    """The verdict is the product's. With the function the family names replaced by one that
    fails, the family has no evidence to give: it may neither prove nor reject, in its positive
    mode or in any paired negative one. Each mode without the replacement reaches the product,
    and the replacement is reached in at least one mode, so that nothing here passes by not
    looking."""
    family, name = case
    reached = []
    for fault in (None, *family.faults):
        assert _run([family], fault=fault)[0] in (PROVED, REJECTED)
        module, attribute = acceptance.resolve(name)
        calls = []

        def failing(*args, **kwargs):
            calls.append(1)
            raise RuntimeError(f"the product entry {name} is replaced")

        monkeypatch.setattr(module, attribute, failing)
        try:
            code, report = _run([family], fault=fault)
        finally:
            monkeypatch.undo()
        if calls:
            reached.append(fault)
            assert code == MISSING and name in report["diagnostic"], report["diagnostic"]
    assert reached, "no mode reaches the entry the family names"


def test_a_family_that_reaches_no_product_entry_has_no_verdict_to_give():
    unreached = acceptance.Family("unreached", ("verify_projection",), _prove, _refuse, ("altered",))
    code, report = _run([unreached])
    assert (code, report["diagnostic"]) == (MISSING, "missing evidence: unreached: family unreached "
                                                  f"{acceptance.NO_ENTRY}")
    for option in ({"fault": "altered"}, {"all_modes": True}):
        assert _run([unreached], **option)[0] == MISSING
    code, report = acceptance.run_fault_matrix(_spec([unreached]), [unreached])
    assert code == MISSING and report["families_without_entry"] == ["unreached"]
    assert report["diagnostic"] == ("enabled families that name no product entry point or no fault: "
                                   "['unreached']")


@pytest.mark.parametrize("entry, reason", [
    ("lib.telemetry.store.no_such_attribute", "names no attribute of its module"),
    ("lib.telemetry.no_such_module.entry", "cannot be resolved"),
])
def test_an_entry_that_cannot_be_reached_is_no_verdict_either(entry, reason):
    """A name that resolves to nothing is a family reaching no product path: the same missing
    evidence as no name at all, naming the entry."""
    unreachable = acceptance.Family("unreachable", ("verify_projection",), _prove, _refuse,
                                    ("altered",), (), (entry,))
    code, report = _run([unreachable])
    assert code == MISSING and entry in report["diagnostic"] and reason in report["diagnostic"]
    assert _run([unreachable], fault="altered")[0] == MISSING


# The families that once compared a fixture written in the harness with a rule written beside
# it, and now read the product's own record of the fixture (family, the option that enables it).
REBUILT = (("fixture-identity", "--verify-fixture-identity"),
           ("suite-accounting", "--verify-suite-accounting"),
           ("difficulty-scope", "--verify-difficulty-scope"),
           ("authorization-chain", "--verify-authorization-chain"),
           ("metering", "--require-counter-deltas --deadline-scope sessions-and-explicit-tasks"))


def test_no_family_judges_only_a_fixture_of_its_own():
    """Every family reaches the product: one that names no product entry point has no verdict
    to give, and a run that enables it reports missing evidence instead of a result."""
    assert not [family.name for family in command.FAMILIES if not family.entries]


@pytest.mark.parametrize("name, option", REBUILT)
def test_a_rebuilt_family_reads_the_product_and_refuses_its_own_fault(name, option):
    """The family proves through the product in its positive mode, and refuses its fault when
    the private record the product reads is altered."""
    family = next(family for family in command.FAMILIES if family.name == name)
    argv = ["contracts", "--offline", *option.split()]
    code, report = command.run(_parse(argv))
    assert (code, report.get("diagnostic")) == (PROVED, None), report
    code, report = command.run(_parse([*argv, "--fault", family.faults[0]]))
    assert code == REJECTED, report
    assert report["diagnostic"].startswith(f"{family.faults[0]}: "), report["diagnostic"]


def _every_fault():
    return [(family, fault) for family in command.FAMILIES for fault in family.faults]


@pytest.mark.parametrize("family, fault", _every_fault(), ids=lambda value: getattr(value, "name", value))
def test_every_fault_a_family_declares_is_refused_alone_through_the_command(family, fault):
    """Each fault a family declares, and not only the first of a family, is refused when it is
    run alone: the rejection names that fault first, with or without the order it showed in."""
    flags = [command.FAMILY_FLAGS[flag] for flag in family.flags if flag in command.FAMILY_FLAGS]
    code, report = command.run(_parse(["contracts", "--offline", *flags, "--deadline-scope",
                                       "sessions-and-explicit-tasks", "--fault", fault]))
    assert code == REJECTED, report
    assert report["diagnostic"].split(":", 1)[0].split(" ", 1)[0] == fault, report["diagnostic"]


SUITE_FAULT = ["contracts", "--offline", "--verify-suite-accounting", "--fault"]


def _suite_family(report: dict) -> dict:
    return next(entry for entry in report["families"] if entry["family"] == "suite-accounting")


def test_a_bench_that_times_a_failed_command_lets_the_fault_escape_and_refuses_nothing_else(
        monkeypatch):
    """With the bench's own rule timing a pair whose command failed, the family reports the
    fault as escaped and names the pair: its refusal is the product's and not a rule of the
    family's own, and the gate's sound refusals of an unfinished command are no refusal of this
    fault's."""
    bench = acceptance.load_script("telemetry-bench")
    monkeypatch.setattr(bench, "pair_excess",
                        lambda verb, on, off: (on["cost"][0] - off["cost"][0], None))
    code, report = command.run(_parse([*SUITE_FAULT, "failed-command-counted"]))
    assert code == PROVED, report  # an escaped fault proves, and so fails the negative control
    assert report["diagnostic"] == "fault 'failed-command-counted' escaped detection in suite-accounting"
    modes = _suite_family(report)["modes"]
    assert modes["rejected"] == [] and modes["escaped"] == (
        "fault 'failed-command-counted' was not detected: a measured pair whose command failed: "
        "the bench refused {'status': 0}, not 1 of 20 pairs"), modes


@pytest.mark.parametrize("fault, name, exit_as_written", [
    ("failed-command-as-pass", "a failed command", "exited 2"),
    ("cancelled-command-as-pass", "a cancelled command", "exited None"),
    ("cancelled-exit-as-text", "a cancelled command whose exit is written as text", "exited '0'"),
])
def test_an_unfinished_command_claiming_a_pass_is_refused_for_its_command_alone(fault, name, exit_as_written):
    """Each of the three records the fault relabels is refused alone and for its command: the
    family's one line of rejection is the gate's own, naming the exit the record carries."""
    code, report = command.run(_parse([*SUITE_FAULT, fault]))
    assert code == REJECTED, report
    modes = _suite_family(report)["modes"]
    assert modes["rejected"] == [report["diagnostic"]] and modes["escaped"] is None, modes
    assert report["diagnostic"].startswith(
        f"{fault}: {name}: record claims PASS for a test command that {exit_as_written}: "), report["diagnostic"]


def test_a_record_the_gate_reads_as_a_pass_lets_its_fault_escape(monkeypatch):
    """With the gate's rule that reads a pass replaced by one that asks nothing of the command,
    the relabelled record is admitted and the fault escapes: the refusal read in the sound case
    is that rule's."""
    from lib import suite_gate

    monkeypatch.setattr(suite_gate, "_pass_has_a_test_result", lambda record: True)
    code, report = command.run(_parse([*SUITE_FAULT, "cancelled-exit-as-text"]))
    assert code == PROVED, report
    assert report["diagnostic"] == ("fault 'cancelled-exit-as-text' escaped detection "
                                    "in suite-accounting")
    assert _suite_family(report)["modes"]["escaped"] == (
        "fault 'cancelled-exit-as-text' was not detected: "
        "a cancelled command whose exit is written as text")


def test_the_order_s_negative_command_is_refused_for_the_timing_of_the_failed_command_alone():
    """The negative command of the order as it is written: exit 1, with the timing of the pair
    whose command failed as the one cause at the top. The family refuses nothing else, and
    every other family proves over the same command."""
    code, report = command.run(_parse(INVOCATIONS[12].split()))
    assert code == REJECTED, report
    assert report["diagnostic"] == ("failed-command-counted: a measured pair whose command failed: "
                                    "status: 'status' exited 2 on the recording-on side: not timed")
    modes = _suite_family(report)["modes"]
    assert modes["rejected"] == [report["diagnostic"]] and modes["escaped"] is None, modes
    assert all(entry["kind"] == "proved" for entry in report["families"]
               if entry["family"] != "suite-accounting"), [e for e in report["families"] if e["kind"] != "proved"]


def test_a_fault_refused_on_one_path_and_admitted_on_another_has_not_been_rejected():
    """Refusals on the other paths do not make the negative command pass: a path the product
    admitted is the finding."""

    def partly(spec, fault):
        return {"rejected": [f"{fault}: one record was refused"], "escaped": "another record was admitted"}

    code, report = _run([_family("partly", _prove, partly, ("counted",))], fault="counted")
    assert code == PROVED, report
    assert report["diagnostic"] == "fault 'counted' escaped detection in partly"
    assert "another record was admitted" in json.dumps(report)


# --- the status of each outcome ------------------------------------------------------------

def test_a_proving_family_is_proved_and_a_rejecting_one_is_the_rejection():
    good, bad = _family("good", _prove), _family("bad", _reject)
    assert _run([good])[0] == PROVED
    code, report = _run([bad])
    assert (code, report["diagnostic"]) == (REJECTED, "the product left the contract")


def test_no_enabled_family_and_an_unknown_fault_are_not_a_success():
    assert _run([]) == (MISSING, {"ok": False, "acceptance": acceptance.ACCEPTANCE_VERSION,
                                  "diagnostic": "no contract family is enabled"})
    code, report = _run([_family("good", _prove)], fault="no-such-fault")
    assert code == MISSING and "unknown fault 'no-such-fault'" in report["diagnostic"]


@pytest.mark.parametrize("outcome", [{"unavailable": True, "diagnostic": "the live record is closed"},
                                     {"defect": True, "diagnostic": "the fixture was not built"}])
def test_an_unavailable_or_defective_check_is_missing_evidence(outcome):
    code, report = _run([_family("absent", lambda spec: outcome)])
    assert code == MISSING
    assert report["diagnostic"].startswith("missing evidence: absent: ")
    assert "the live record is closed" in report["diagnostic"] or "the fixture was not built" in report["diagnostic"]


def test_a_check_that_crashes_cannot_judge_anything():
    def crash(spec):
        raise RuntimeError("fixture root removed")

    code, report = _run([_family("crashed", crash)])
    assert code == MISSING and "harness defect" in report["diagnostic"]


def test_a_paired_negative_passes_when_its_fault_is_refused_and_fails_when_it_escapes():
    caught = _family("caught", _prove, _refuse, ("altered",))
    code, report = _run([caught], all_modes=True)
    assert code == PROVED
    assert [f["kind"] for f in report["families"]] == ["proved", "proved"]
    assert "fault 'altered' rejected" in report["families"][1]["diagnostic"]
    escaped = _family("escaped", _prove, _escape, ("altered",))
    code, report = _run([escaped], all_modes=True)
    assert code == REJECTED
    assert report["diagnostic"] == "the paired negative control failed: fault escaped detection in escaped"


def test_a_named_fault_is_the_rejection_only_when_it_is_the_sole_cause():
    caught = _family("caught", _prove, _refuse, ("altered",))
    bystander = _family("bystander", _prove)
    code, report = _run([caught, bystander], fault="altered")
    assert code == REJECTED and report["diagnostic"] == "altered: refused as the order requires"
    assert [f["kind"] for f in report["families"]] == ["rejected", "proved"]

    code, report = _run([caught, _family("bad", _reject)], fault="altered")
    assert code == MISSING and report["diagnostic"] == "the fault 'altered' is not the sole cause"

    code, report = _run([_family("escaped", _prove, _escape, ("altered",))], fault="altered")
    assert code == PROVED and report["diagnostic"] == "fault 'altered' escaped detection in escaped"


def test_a_negative_check_that_cannot_run_is_missing_evidence():
    def crash(spec, fault):
        raise RuntimeError("fixture root removed")

    code, report = _run([_family("crashed", _prove, crash, ("altered",))], fault="altered")
    assert code == MISSING and "harness defect" in report["diagnostic"]


def test_the_fault_matrix_passes_only_when_every_fault_is_refused_alone():
    # The matrix copies the command line per fault, so a stand-in family is enabled by a
    # flag the command line knows.
    caught = _family("caught", _prove, _refuse, ("first", "second"), flag="verify_projection")
    code, report = acceptance.run_fault_matrix(_spec([caught]), [caught])
    assert code == PROVED and (report["ok"], report["escaped"], report["diagnostic"]) == (True, [], None)
    assert sorted(report["faults"]) == ["first", "second"]
    assert {row["exit"] for row in report["faults"].values()} == {REJECTED}

    escaped = _family("escaped", _prove, _escape, ("third",), flag="verify_populations")
    code, report = acceptance.run_fault_matrix(_spec([caught, escaped]), [caught, escaped])
    assert code == REJECTED and report["escaped"] == ["third"]
    assert report["faults"]["third"]["exit"] == PROVED


def test_a_matrix_or_a_family_with_no_fault_to_run_proves_nothing():
    code, report = acceptance.run_fault_matrix(_spec([]), [])
    assert (code, report["diagnostic"]) == (MISSING, "the fault matrix ran no fault")
    faultless = _family("faultless", _prove)
    code, report = acceptance.run_fault_matrix(_spec([faultless]), [faultless])
    assert code == MISSING and report["faultless_families"] == ["faultless"]

    # Without a fault the paired negative would be skipped, so its result is owed and missing.
    assert _run([faultless])[0] == PROVED
    for option in ("all_modes", "require_positive_and_negative"):
        code, report = _run([faultless], **{option: True})
        assert code == MISSING and report["diagnostic"].startswith("missing evidence: faultless: ")


# --- the expected results the coverage families judge the product against ------------------
# Computed here by hand from the order's text, never read from the code under judgement.

from lib.telemetry import acceptance_coverage as coverage  # noqa: E402


def test_the_common_mask_drops_only_the_span_another_epoch_of_the_same_session_covers():
    # [0, 100000) and [80000, 140000) ms in one session: both sides lose [80000, 100000) once.
    assert coverage.mask_width((0, 100000), [(80000, 140000)]) == 80000
    assert coverage.mask_width((80000, 140000), [(0, 100000)]) == 40000
    # Windows that only touch remove nothing.
    assert coverage.mask_width((200000, 300000), [(300000, 320000)]) == 100000
    # A window inside another loses all of its time; the outer one keeps the rest.
    assert coverage.mask_width((400000, 500000), [(420000, 440000)]) == 80000
    assert coverage.mask_width((420000, 440000), [(400000, 500000)]) == 0
    # Three overlapping windows, counted once each.
    assert coverage.mask_width((600000, 700000), [(680000, 740000), (690000, 710000)]) == 80000
    assert coverage.mask_width((680000, 740000), [(600000, 700000), (690000, 710000)]) == 30000
    assert coverage.mask_width((690000, 710000), [(600000, 700000), (680000, 740000)]) == 0
    assert coverage.mask_width((0, 100000), []) == 100000


def _stated_windows():
    """The mask fixture's windows in milliseconds as the order states them, per (epoch, session)."""
    stated = {}
    for task, lo, hi, session in (("mask-a", 0, 100, "s-overlap"), ("mask-b", 80, 140, "s-overlap"),
                                  ("mask-touch-a", 200, 300, "s-touch"), ("mask-touch-b", 300, 320, "s-touch"),
                                  ("mask-outer", 400, 500, "s-contained"), ("mask-inner", 420, 440, "s-contained"),
                                  ("mask-triple-a", 600, 700, "s-triple"), ("mask-triple-b", 680, 740, "s-triple"),
                                  ("mask-triple-c", 690, 710, "s-triple"),
                                  ("mask-kept", 800, 900, "s-excluded"), ("mask-excluded", 880, 940, "s-excluded")):
        stated[(("fixture", task, "epoch"), session)] = (float(1000 * lo), float(1000 * hi))
    return stated


def test_the_mask_keeps_the_order_s_cases_in_milliseconds():
    masked = {name[0][1]: width for name, width in coverage.masked_widths(_stated_windows()).items()}
    assert masked == coverage.MASKED_MS
    # The same two windows in two sessions do not mask each other.
    apart = {(("fixture", "one", "epoch"), "s-1"): (0.0, 100000.0),
             (("fixture", "two", "epoch"), "s-2"): (80000.0, 140000.0)}
    assert set(coverage.masked_widths(apart).values()) == {100000.0, 60000.0}


def _census_laid_out_by_fixture() -> dict:
    """What the census must count in the mask fixture: every live reason, each left-out
    epoch under its reason."""
    counts = dict.fromkeys(coverage.LIVE_REASONS, 0)
    for reason in coverage.MASK_LEFT_OUT.values():
        counts[reason] += 1
    return counts


def test_a_rejection_names_the_epoch_whose_time_is_not_what_the_mask_leaves():
    # Every epoch but one keeps its whole window, as the product does without the mask: the time
    # the mask removes is still there, so each epoch that lost a span is refused for what it kept.
    # The one left out is an epoch with common time that the census lost.
    widths = {name[0][1]: value[1] - value[0] for name, value in _stated_windows().items()
              if name[0][1] != "mask-kept"}
    whole = {task: {"paths": coverage._kept(order=width), "removed": []} for task, width in widths.items()}
    reasons = coverage._mask_rejections(coverage.MASK_KEPT, coverage.MASK_LEFT_OUT, whole,
                                        _census_laid_out_by_fixture())
    assert "mask-a is given {'order': 100000.0} on the record path where the mask leaves {'order': 80000}" in reasons
    # Four seconds of the call path that the mask takes off a touching window are refused there.
    assert ("mask-touch-b is given {'order': 20000.0} on the call path where the mask leaves "
            "{'order': 19996, 'execution': 4}") in reasons
    assert "mask-inner is chosen though the census must leave it out under live_tasks_without_common_time" in reasons
    assert "mask-excluded is chosen though the census must leave it out under live_tasks_synthetic" in reasons
    # Windows that only touch remove nothing, and the epochs the fixture adds beyond the stated
    # windows are missing rather than agreed.
    assert not any(reason.startswith("mask-touch-a") for reason in reasons)
    assert "mask-kept has common time yet leaves the census" in reasons
    assert "mask-uncovered has common time yet leaves the census" in reasons
    assert sum(reason.endswith("has common time yet leaves the census") for reason in reasons) == 6
    assert not any(reason.startswith("the census counts") for reason in reasons)
    # A census that loses one of the epochs left out is refused with what the fixture lays out.
    shortened = dict(_census_laid_out_by_fixture(), live_tasks_without_common_time=1)
    reasons = coverage._mask_rejections(coverage.MASK_KEPT, coverage.MASK_LEFT_OUT, whole, shortened)
    assert [reason for reason in reasons if reason.startswith("the census counts")] == [
        f"the census counts {shortened} where the fixture lays out {_census_laid_out_by_fixture()}"]
    # Only the epochs that still have time, each with the masked span, raise no rejection.
    masked = {task: {"paths": sides[0], "removed": sides[1]} for task, sides in coverage.MASK_KEPT.items()}
    assert coverage._mask_rejections(coverage.MASK_KEPT, coverage.MASK_LEFT_OUT, masked,
                                     _census_laid_out_by_fixture()) == []
    # The right time with the removed span left unreported is refused as well.
    unreported = dict(masked, **{"mask-a": {"paths": masked["mask-a"]["paths"], "removed": []}})
    assert coverage._mask_rejections(coverage.MASK_KEPT, coverage.MASK_LEFT_OUT, unreported,
                                     _census_laid_out_by_fixture()) == [
        "mask-a has [] removed where the mask removes [('epoch_overlap', 80000, 100000)]"]


def test_a_census_accounts_for_every_epoch_opened_inside_the_frame():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE events (kind TEXT)")
    conn.executemany("INSERT INTO events VALUES ('task')", [()] * 14)
    chosen = [(("fixture", f"chosen-{index}", "epoch"), {}) for index in range(5)]
    assert coverage._census_gaps(conn, chosen, {"a": 6, "b": 1}, outside=2) == []
    # One excluded epoch is no longer counted: 5 chosen and 6 excluded stand for 12 opened.
    assert coverage._census_gaps(conn, chosen, {"a": 6}, outside=2) == [
        "12 epochs are opened inside the frame and the census accounts for 11 of them: 5 chosen and 6 excluded"]
    assert coverage._census_gaps(conn, chosen[:4], {"a": 7}, outside=2) == [
        "12 epochs are opened inside the frame and the census accounts for 11 of them: 4 chosen and 7 excluded"]


def test_a_class_is_covered_only_by_an_epoch_that_ended_by_the_cutoff():
    arrived, late = {("h1", "small"): 1, ("h1", "medium"): 1}, {("h1", "large")}
    shown = {("h1", "small"): 1, ("h1", "medium"): 1, ("h1", "large"): 1}
    assert coverage._coverage_rejections(shown, arrived, late) == [
        "large under h1 stands covered only by an epoch that ended after the cutoff"]
    assert coverage._coverage_rejections(arrived, arrived, late) == []
    assert coverage._coverage_rejections({**arrived, ("h1", "large"): 2}, arrived, late) == [
        "large under h1 stands covered only by an epoch that ended after the cutoff"]
    counted_twice = {**shown, ("h1", "small"): 2}
    assert coverage._coverage_rejections(counted_twice, arrived, late) == [
        "large under h1 stands covered only by an epoch that ended after the cutoff",
        "small under h1 counts 2 epochs where 1 ended by the cutoff"]
    assert coverage._coverage_rejections({("h1", "medium"): 1}, arrived, late) == [
        "small under h1 counts 0 epochs where 1 ended by the cutoff"]


# --- the command line ----------------------------------------------------------------------

def _parse(argv):
    return command.build_parser().parse_args(argv)


def test_the_version_names_the_interface(capsys):
    with pytest.raises(SystemExit) as stopped:
        command.main(["--version"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.strip() == "telemetry-acceptance r49h"


def test_an_unknown_option_or_two_fault_modes_are_refused():
    for argv in (["contracts", "--no-such-option"], ["contracts", "--offline", "--fault", "a",
                                                      "--fault-matrix"]):
        with pytest.raises(SystemExit) as stopped:
            command.main(argv)
        assert stopped.value.code == MISSING


# Every argument set the approved plan invokes, one per line and in the plan's order. `I` is the
# directory of the order's inputs and `$V` the threshold the calibration reads from the
# configuration. The plan makes 39 invocations with these 35 argument sets: `events` is one set
# on five stages.
I = "/home/the0/claude-agent-instructions-core-telemetry-db.inputs/core-telemetry-db.r49h"
CLOCK = "--deadline-scope sessions-and-explicit-tasks --meter-deadline-s 600"
DEMAND = f"--require-class-coverage {CLOCK} --require-counter-deltas --require-representative-demand"
VERIFY = ("--offline --all-modes --require-positive-and-negative --task-epoch --conserve-versions "
          "--require-class-coverage --deadline-scope sessions-and-explicit-tasks --meter-deadline-s 600 "
          "--require-counter-deltas --verify-phase-weights --verify-projection --verify-populations "
          "--verify-common-mask --verify-difficulty-scope --verify-fixture-identity --verify-note-binding "
          "--verify-source-merge --verify-authorization-chain --verify-suite-accounting")
AUTOMATIC = ("--offline --isolate --fault-matrix --require-singleton --preserve-meter --task-epoch "
             f"--conserve-versions --require-class-coverage {CLOCK} --require-counter-deltas "
             "--verify-phase-weights --verify-difficulty-scope --verify-fixture-identity "
             "--verify-suite-accounting")
PILOT_INPUTS = f"--authorization {I}/pilot.json --observation {I}/observation.json --safety {I}/safety.json"
INVOCATIONS = (
    f"signal-integrity --offline --command-recorder --marker-only",
    "signal-integrity --offline --command-recorder --marker-only --fault missing-recorder",
    "substrate --calibration --expect-threshold $V --min-calibration-findings 3 --independent",
    "substrate --calibration --fault missed-qualifying-place",
    "events --task core-telemetry-db --sealed --require-loss-evidence --verify-stage-history",
    "history --slice-after-pr 1 --repeat --reconcile --max-rss-mib 256",
    "writer-compatibility --offline --historical-bound-pr 6 --pinned-judge-count 15 "
    "--min-original-deliveries 6",
    f"judge {PILOT_INPUTS} --hours 24 --sessions 50 --deadline-s 600 --hold-ms 5000 --read-only {DEMAND}",
    f"judge {PILOT_INPUTS} --hours 24 --sessions 50 --deadline-s 600 --hold-ms 5000 --read-only "
    f"{DEMAND} --fault queue-601s-instant-transfer",
    "premerge --offline --private-copy --source 7a85cb09 --expect-failed-test "
    "test_launcher_limits_old_checkouts_without_their_own_conftest",
    "premerge --offline --private-copy --source e0d3cf33 --expect-failed-test "
    "test_only_large_automatic_requests_can_start_up_to_two_short_after_waiting",
    f"contracts {VERIFY}",
    f"contracts {VERIFY} --fault failed-command-counted",
    f"automatic {AUTOMATIC}",
    f"automatic {AUTOMATIC} --fault overlapping-writers",
    f"safety --evidence {I}/safety.json --read-only --require-baseline --require-rollback {DEMAND} "
    "--verify-admitted-load",
    f"safety --evidence {I}/safety.json --read-only --require-baseline --require-rollback {DEMAND} "
    "--verify-admitted-load --fault hold-5001ms",
    f"pilot-evidence {PILOT_INPUTS} --read-only --require-continuity {DEMAND}",
    f"pilot-evidence {PILOT_INPUTS} --read-only --require-continuity {DEMAND} --fault omitted-end",
    f"service --authorization-and-evidence {I}/service.json --observation {I}/observation.json "
    f"--safety {I}/safety.json --read-only --require-active-profile --require-singleton "
    "--deadline-s 600 --hold-ms 5000 --meter-deadline-s 600 --verify-authorization-chain",
    f"service --authorization-and-evidence {I}/service.json --observation {I}/observation.json "
    f"--safety {I}/safety.json --read-only --require-active-profile --require-singleton "
    "--deadline-s 600 --hold-ms 5000 --meter-deadline-s 600 --verify-authorization-chain "
    "--fault stale-receipt-stopped-owner",
    "deliveries --task core-telemetry-db --through-pr 16 --require-agreed-k1",
    "suite --all-telemetry --require-baseline --deny-skip --offline --require-shared-root-controls "
    "--verify-executed-nodes",
    "hook-trace --offline --require-detection",
    "events --task core-telemetry-db --sealed --require-loss-evidence",
    "tokens --task core-telemetry-db --require-spawn --require-compaction --imported-coverage "
    "--bound-pr 7 --task-epoch-totals",
    "substrate --independent --calibration --boundary --above-max --require-exit-coverage "
    "--verify-difficulty-scope --verify-fixture-identity",
    "report --historical --live --min-tasks 5 --min-historical-tasks 5 --recheck-pilot --hours 24 "
    "--sessions 50 --deadline-s 600 --hold-ms 5000 --require-class-coverage "
    "--deadline-scope sessions-and-explicit-tasks --verify-phase-weights --require-representative-demand "
    "--verify-populations --verify-common-mask",
    "history --full-once --reconcile --cause-count 235 --max-rss-mib 256 --timeout-s 9000 "
    "--require-slice --verify-fixture-identity",
    "portability --all-tables --repeat --require-fallback --private --verify-projection "
    "--verify-note-binding --verify-source-merge",
    "privacy --owner --file-mode 0600 --directory-mode 0700",
    "budget --hook-runs 1000 --hook-cpu-ms 20 --pairs 20 --command-cpu-ms 250 --lock-wait-ms 250 --offline",
    "cost --task core-telemetry-db --through-pr 16 --by-delivery --require-resource-coverage "
    "--verify-suite-accounting",
    "integration --import-receipts 1,2,3 --require-safety --verify-rollback --read-only "
    "--meter-deadline-s 600 --require-counter-deltas --require-representative-demand "
    f"--terminal-state active-profile --service-evidence {I}/service.json --recheck-current-health "
    "--verify-authorization-chain",
    "versions --min-heads 2 --require-other --no-synthetic --registry --task-epoch --conserve-versions",
)


def _options(mode: str) -> set:
    return {option.rstrip("=#") for option in command.MODES[mode].split()}


def _argv(mode: str, *without: str) -> list:
    """The command line of a mode that switches on each option of its row, a value where the
    row asks one, and leaves out the options named."""
    argv = [mode]
    for option in command.MODES[mode].split():
        name = option.rstrip("=#")
        if name in without:
            continue
        argv += [name, "600" if option.endswith("#") else "x"] if option[-1] in "=#" else [name]
    return argv


def test_the_modes_the_plan_invokes_and_their_options_are_the_command_s_interface():
    """Every argument set of the approved plan is the command line of a mode, and the table of
    modes holds exactly the modes and the option names those sets use."""
    modes, options = set(), set()
    for invocation in INVOCATIONS:
        words = invocation.replace("$V", "28").split()
        modes.add(_parse(words).command)
        options.update(word for word in words if word.startswith("--"))
    assert (len(modes), len(options), len(INVOCATIONS)) == (23, 107, 35)
    assert modes == set(command.MODES)
    assert options == set().union(*(_options(mode) for mode in command.MODES))


@pytest.mark.parametrize("mode", sorted(command.MODES))
def test_a_mode_parses_the_options_of_its_row_and_no_other(mode):
    """The command line of a mode takes each option of its row with the kind of value the row
    names, and refuses an option of another mode and an abbreviation of its own."""
    # the two fault modes of `contracts` are exclusive, so one of them is left out of its line
    argv = _argv(mode, *(("--fault-matrix",) if mode == "contracts" else ()))
    assert _parse(argv).command == mode
    with pytest.raises(SystemExit) as stopped:
        _parse([*argv, "--no-such-option"])
    assert stopped.value.code == MISSING
    foreign = next(option for other in sorted(command.MODES) if other != mode
                  for option in _options(other) if option not in _options(mode))
    switch = next(option.rstrip("=#") for option in command.MODES[mode].split()
                  if option[-1] not in "=#")
    for refused in (foreign, switch[:6]):
        with pytest.raises(SystemExit) as stopped:
            command.main([mode, refused])
        assert stopped.value.code == MISSING


def test_the_options_a_mode_declares_are_those_of_its_row():
    """The parsers are built from the table, `contracts` by hand: its parser takes what its row
    names, an integer where the row marks one, and its two fault modes stay exclusive."""
    choices = command.build_parser()._subparsers._group_actions[0].choices
    for mode, sub in choices.items():
        assert set(sub._option_string_actions) == _options(mode) | {"-h", "--help"}
    assert _parse(["contracts", "--meter-deadline-s", "7"]).meter_deadline_s == 7
    assert _parse(["budget", "--pairs", "20", "--lock-wait-ms", "250"]).pairs == 20
    assert _parse(["privacy", "--file-mode", "0600"]).file_mode == "0600"
    with pytest.raises(SystemExit) as stopped:
        _parse(["contracts", "--meter-deadline-s", "soon"])
    assert stopped.value.code == MISSING


@pytest.mark.parametrize("subcommand", command.undelivered())
def test_a_mode_without_an_adapter_is_reported_as_not_delivered(subcommand):
    """A mode this delivery cannot run reports that, whichever options it was given: a result
    the command cannot reach is not a success."""
    for argv in ([subcommand], _argv(subcommand)):
        code, report = command.run(_parse(argv))
        assert code == MISSING and report["ok"] is False
        assert report["diagnostic"] == (f"the {subcommand!r} subcommand is not delivered in this "
                                        "version")


def test_an_unknown_subcommand_is_refused_by_the_command_line():
    with pytest.raises(SystemExit) as stopped:
        command.main(["no-such-command"])
    assert stopped.value.code == MISSING
    with pytest.raises(SystemExit):
        command.main([])


def test_contracts_without_a_family_are_not_a_success():
    code, report = command.run(_parse(["contracts", "--offline"]))
    assert code == MISSING and report["diagnostic"] == "no contract family is enabled"


def test_the_metering_family_without_its_scope_is_a_missing_input():
    """The scope of the meter deadline is an input of its family. A run that enables the family
    and names no scope has nothing to judge and says which input it lacks; it does not refuse
    the empty scope as though the product had failed."""
    code, report = command.run(_parse(["contracts", "--offline", "--require-counter-deltas"]))
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == ("missing evidence: metering: positive: missing input: --deadline-scope names "
                                    "the waiters the meter deadline covers")


def _owing():
    """(family, the arguments of one of its flags) for each family that owes live evidence."""
    return [(family, ["--deadline-scope", "sessions-and-explicit-tasks"] if name == "deadline_scope"
             else ["--" + name.replace("_", "-")])
            for family in command.FAMILIES if family.live for name in family.flags]


@pytest.mark.parametrize("family,flag", _owing(), ids=lambda value: getattr(value, "name", value))
def test_each_live_obligation_is_a_missing_input_unless_the_run_is_offline(family, flag):
    code, report = command.run(_parse(["contracts", *flag]))
    assert code == MISSING and report["ok"] is False
    assert report["missing_inputs"] == [{"family": family.name, "obligation": obligation}
                                        for obligation in family.live]
    assert report["diagnostic"].startswith(f"missing input: live evidence for {family.name}: ")

    code, report = command.run(_parse(["contracts", "--offline", *flag]))
    assert code != MISSING or "missing evidence" in report["diagnostic"]
    assert set(report["live_evidence"]) == set(family.live)


def test_the_report_is_json_on_stdout(capsys):
    assert command.main(["contracts", "--offline", "--verify-projection", "--fault", "no-such-fault"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "contracts" and report["acceptance"] == "r49h"


# --- the run stays away from the working record and spool -----------------------------------

def _resolvers():
    import sys
    sys.path.insert(0, str(SCRIPTS))
    from lib import config_root
    return config_root.telemetry_db, config_root.telemetry_spool_dir


def test_inside_a_run_the_record_and_spool_resolve_to_a_private_directory(monkeypatch):
    record, spool = _resolvers()
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", "/elsewhere/record.sqlite")
    with acceptance.OfflineGuard() as guard:
        assert record() == Path(guard._private.name) / "telemetry.sqlite"
        assert spool() == Path(guard._private.name) / "spool"
    assert os.environ["AGENTCTL_TELEMETRY_DB"] == "/elsewhere/record.sqlite"
    monkeypatch.delenv("AGENTCTL_TELEMETRY_DB")
    with acceptance.OfflineGuard():
        pass
    assert "AGENTCTL_TELEMETRY_DB" not in os.environ


def test_inside_a_run_the_meter_records_nothing(monkeypatch):
    """The resource meter keeps a run out by the same private paths. With the harness's marker
    gone, a command outside the run would be recorded in the working journal; inside it, none."""
    from lib.telemetry.meter import activity

    monkeypatch.delenv("PYTEST_CURRENT_TEST")  # the meter keeps tests out by this name alone
    for name in ("AGENTCTL_METER", "AGENT_TELEMETRY_TEST", "AGENTCTL_TELEMETRY_SYNTHETIC",
                 *acceptance.ISOLATION_ENV):  # whatever the session around the test carries
        monkeypatch.delenv(name, raising=False)
    assert activity.allowed() is True
    with acceptance.OfflineGuard():
        assert activity.allowed() is False
    assert activity.allowed() is True


def _profile(tmp_path, monkeypatch):
    """A profile of the test's own whose telemetry directory stands for the working one, with a
    record and a spool entry a run could append to. The test's real files stand in for the
    working ones, so the guard is driven by a change and not by a state handed to it."""
    home = tmp_path / "profile"
    working = home / "telemetry"
    (working / "spool").mkdir(parents=True)
    (working / "spool" / "unknown.jsonl").write_text("{}\n")
    (working / "telemetry.sqlite").touch()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    for name in acceptance.ISOLATION_ENV:
        monkeypatch.delenv(name, raising=False)
    return working


def _bytes(root) -> dict:
    """The bytes of every file under a root, as a run finds them."""
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.mark.parametrize("act", [
    lambda root: open(root / "spool" / "unknown.jsonl", "a").write("{}\n"),
    lambda root: open(root / "telemetry.sqlite-wal", "a").write("x"),
    lambda root: sqlite3.connect(root / "telemetry.sqlite").close(),
    lambda root: (root / "spool" / "new.jsonl").write_text("{}\n"),
    lambda root: os.replace(root / "spool" / "unknown.jsonl", root / "spool" / "moved.jsonl"),
    lambda root: os.remove(root / "spool" / "unknown.jsonl"),
    lambda root: (root / "spool" / "entry").mkdir(),
], ids=["append to a spool entry", "write beside the record", "connect to the record",
        "create a spool entry", "move a spool entry", "remove a spool entry", "make a directory"])
def test_an_act_of_the_run_on_the_working_telemetry_is_refused_before_it_writes(tmp_path, monkeypatch, act):
    root = _profile(tmp_path, monkeypatch)
    before = _bytes(root)
    with pytest.raises(acceptance.ContractError, match="each attempt was refused: \\[") as failed:
        with acceptance.OfflineGuard():
            with pytest.raises(acceptance.ContractError, match="refused"):
                act(root)
    assert _bytes(root) == before
    assert str(root) in str(failed.value)


def test_a_refusal_the_run_hides_still_leaves_the_file_as_it_was_and_fails_the_run(tmp_path, monkeypatch):
    root = _profile(tmp_path, monkeypatch)
    entry = root / "spool" / "unknown.jsonl"

    def hidden():
        try:
            with open(entry, "a") as stream:
                stream.write("{}\n")
        except Exception:  # the run's own code hides an error and goes on
            pass

    with pytest.raises(acceptance.ContractError, match="each attempt was refused: \\['open "):
        with acceptance.OfflineGuard():
            hidden()
    assert entry.read_bytes() == b"{}\n"


def test_a_run_may_read_the_working_directory_and_writes_where_its_own_paths_resolve(tmp_path, monkeypatch):
    root = _profile(tmp_path, monkeypatch)
    record, spool = _resolvers()
    with acceptance.OfflineGuard():
        assert (root / "spool" / "unknown.jsonl").read_text() == "{}\n"  # a read reaches no write
        spool().mkdir()
        (spool() / "unknown.jsonl").write_text("{}\n")
        sqlite3.connect(record()).close()
        assert acceptance._WATCHED["hits"] == []


CHILD_WRITE = (
    "import os, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from lib import config_root\n"
    "os.makedirs(config_root.telemetry_spool_dir(), exist_ok=True)\n"
    "with open(config_root.telemetry_spool_dir() / 'child.jsonl', 'a') as stream:\n"
    "    stream.write('{}\\n')\n"
)


def test_a_child_of_the_run_writes_where_the_paths_it_inherits_resolve(tmp_path, monkeypatch):
    """A child inherits the run's private paths: what it appends by the product's own spool
    path lands in the private directory, and the working files keep their bytes."""
    import subprocess
    import sys

    root = _profile(tmp_path, monkeypatch)
    before = _bytes(root)
    with acceptance.OfflineGuard() as guard:
        subprocess.run([sys.executable, "-c", CHILD_WRITE, str(SCRIPTS)], check=True)
        assert (Path(guard._private.name) / "spool" / "child.jsonl").read_bytes() == b"{}\n"
    assert _bytes(root) == before


def test_a_child_that_would_start_without_the_private_paths_does_not_start(tmp_path, monkeypatch):
    """A launch that replaces the environment leaves the private paths out unless it carries
    them: such a child would resolve the working telemetry, so the launch is refused. A launch
    that inherits this process's environment starts."""
    import subprocess
    import sys

    root = _profile(tmp_path, monkeypatch)
    before = _bytes(root)
    started = tmp_path / "started"

    def launch(environment):
        return subprocess.run([sys.executable, "-c", f"open({str(started)!r}, 'w').close()"],
                              env=environment, check=True)

    with pytest.raises(acceptance.ContractError, match="a child would start without") as failed:
        with acceptance.OfflineGuard():
            launch({"PATH": os.environ["PATH"]})
    assert not started.exists() and _bytes(root) == before
    with acceptance.OfflineGuard():
        launch(None)
    assert started.exists() and _bytes(root) == before


def test_a_process_that_began_before_the_run_is_not_charged_to_the_run(tmp_path, monkeypatch):
    """A process started outside the run is no child of it. Its write to the stand-in's spool
    entry is neither watched nor charged: no state of the directory could tell it from a
    write of the run, and the guard compares none."""
    import subprocess
    import sys
    import time

    root = _profile(tmp_path, monkeypatch)
    entry = root / "spool" / "unknown.jsonl"
    signal = tmp_path / "write-now"
    neighbour = subprocess.Popen([sys.executable, "-c", (
        "import os, sys, time\n"
        "while not os.path.exists(sys.argv[1]):\n"
        "    time.sleep(0.01)\n"
        "open(sys.argv[2], 'a').write('{}\\n')\n"), signal, str(entry)])
    try:
        with acceptance.OfflineGuard():
            signal.touch()
            deadline = time.monotonic() + 10
            while entry.read_text() == "{}\n" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entry.read_text() == "{}\n{}\n"  # the neighbour wrote while the run was on
        assert acceptance._WATCHED is None  # the watch ended with the run
    finally:
        neighbour.wait(timeout=10)


# --- mode adapters --------------------------------------------------------------------------

PRIVACY = ["privacy", "--owner", "--file-mode", "0600", "--directory-mode", "0700"]


def _private_profile(tmp_path, monkeypatch) -> Path:
    """A private profile whose telemetry directory is as the order requires it: the profile
    root stands for the working one, and each entry is made here with its mode, the meter's
    pipe as the meter's worker makes it. The check itself is allowed to change none."""
    home = tmp_path / "profile"
    working = _profile(tmp_path, monkeypatch)
    (working / "meter").mkdir()
    os.mkfifo(working / "meter" / "notify", 0o600)
    for path, mode in ((working, 0o700), (working / "meter", 0o700), (working / "spool", 0o700),
                       (working / "telemetry.sqlite", 0o600), (working / "spool" / "unknown.jsonl", 0o600)):
        os.chmod(path, mode)
    return home


def _modes(root: Path) -> dict:
    """The mode of every entry under `root`, by its path from `root`."""
    import stat

    return {path.relative_to(root).as_posix(): oct(stat.S_IMODE(path.lstat().st_mode))
            for path in sorted(root.rglob("*"))}


def test_the_privacy_mode_admits_a_private_profile_and_what_the_product_creates(tmp_path, monkeypatch):
    """A profile that holds its record as the order requires is admitted, the meter's own pipe
    among its entries, and the files the product's own writers create on a disposable copy are
    owner-only. The profile's own entries are the same files with the same modes after the
    check."""
    home = _private_profile(tmp_path, monkeypatch)
    before = _modes(home)
    code, report = command.run(_parse(PRIVACY))
    assert (code, report["diagnostic"], report["refused"]) == (PROVED, None, []), report
    assert (report["root"], report["directory"]) == (str(home), str(home / "telemetry"))
    assert _modes(home) == before
    assert (home / "telemetry" / "telemetry.sqlite").read_bytes() == b""
    assert "privacy" not in command.undelivered()


@pytest.mark.parametrize("change, refused", [
    (lambda working: os.chmod(working / "telemetry.sqlite", 0o644),
     "telemetry.sqlite: its mode is 0644, not 0600 (the owner-only file mode)"),
    (lambda working: os.chmod(working / "spool", 0o755),
     "spool: its mode is 0755, not 0700 (the private directory mode)"),
    (lambda working: os.symlink("telemetry.sqlite", working / "copy.sqlite"),
     "copy.sqlite: it is a link, and not a regular file or a directory"),
    (lambda working: os.mkfifo(working / "pipe", 0o644),
     "pipe: it is neither a regular file nor a directory, and it is of mode 0644, not owner-only"),
])
def test_the_privacy_mode_refuses_a_readable_entry_a_public_directory_and_a_link(tmp_path, monkeypatch,
                                                                                 change, refused):
    home = _private_profile(tmp_path, monkeypatch)
    change(home / "telemetry")
    code, report = command.run(_parse(PRIVACY))
    assert code == REJECTED, report
    assert refused in report["refused"], report
    assert report["diagnostic"] == report["refused"][0]


def test_the_record_must_be_a_regular_file_inside_a_directory(tmp_path, monkeypatch):
    """What stands in the place of the record or in the place of its directory is refused for
    what it is, whatever its mode."""
    import shutil
    import stat

    home = _private_profile(tmp_path, monkeypatch)
    working = home / "telemetry"
    (working / "telemetry.sqlite").unlink()
    (working / "telemetry.sqlite").mkdir(mode=0o700)
    assert stat.S_IMODE(os.lstat(working / "telemetry.sqlite").st_mode) == 0o700
    code, report = command.run(_parse(PRIVACY))
    assert (code, report["diagnostic"]) == (REJECTED, "telemetry.sqlite: it is not a regular file"), report
    shutil.rmtree(working)
    working.touch(mode=0o600)
    code, report = command.run(_parse(PRIVACY))
    assert (code, report["diagnostic"]) == (REJECTED, ".: it is not a directory"), report
    assert "telemetry.sqlite: it cannot be read: Not a directory" in report["refused"], report


def test_the_owner_is_read_for_every_entry_when_the_owner_is_asked(tmp_path, monkeypatch):
    """With an owner asked for, every entry is read for its owner, the meter's pipe among them;
    without it no owner is read. Another user is put in the place of the reading user: the
    check has no right to change who owns a file of the profile."""
    home = _private_profile(tmp_path, monkeypatch)
    uid = os.geteuid()
    monkeypatch.setattr(os, "geteuid", lambda: uid + 1)
    code, report = command.run(_parse(PRIVACY))
    assert code == REJECTED, report
    owned = f": it is owned by user {uid}, not by {uid + 1}"
    assert report["refused"] == [name + owned for name in (".", "meter", "meter/notify", "spool",
                                                             "spool/unknown.jsonl", "telemetry.sqlite")]
    assert command.run(_parse([option for option in PRIVACY if option != "--owner"]))[0] == PROVED


def test_a_redirected_record_is_refused_and_a_missing_one_is_a_missing_input(tmp_path, monkeypatch):
    home = _private_profile(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere" / "telemetry.sqlite"
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", str(elsewhere))
    code, report = command.run(_parse(PRIVACY))
    assert (code, report["redirected"]) == (REJECTED, {"AGENTCTL_TELEMETRY_DB": str(elsewhere)})
    assert report["diagnostic"] == ("the record or the spool is redirected from the profile's own: "
                                     f"AGENTCTL_TELEMETRY_DB names {elsewhere}")
    monkeypatch.delenv("AGENTCTL_TELEMETRY_DB")
    (home / "telemetry" / "telemetry.sqlite").unlink()
    code, report = command.run(_parse(PRIVACY))
    assert code == MISSING, report
    assert report["diagnostic"] == ("missing input: the record cannot be read: "
                                    f"{home}/telemetry/telemetry.sqlite: No such file or directory")


@pytest.mark.parametrize("changed, name", [("telemetry.sqlite", "telemetry.sqlite"), ("", ".")])
def test_a_record_or_its_directory_that_changes_while_it_is_read_gives_stale_evidence(tmp_path,
                                                                                       monkeypatch,
                                                                                       changed, name):
    """The modes are read from files that must still be the same files when the reading ends.
    Every reading after the first sees the file as it would be after a write in between."""
    home = _private_profile(tmp_path, monkeypatch)
    path = home / "telemetry" / changed
    lstat, reads = os.lstat, []

    def later(target, *args, **kwargs):
        state = lstat(target, *args, **kwargs)
        if Path(target) == path:
            reads.append(1)
            if reads != [1]:
                fields = list(state)
                fields[8] += 1  # st_mtime
                return os.stat_result(fields)
        return state

    monkeypatch.setattr(os, "lstat", later)
    code, report = command.run(_parse(PRIVACY))
    assert code == REJECTED, report
    assert report["refused"] == [f"{name}: it changed while it was read; its evidence is stale"]


def test_a_file_the_product_creates_readable_is_refused_as_the_products(tmp_path, monkeypatch):
    """The rule for what the product creates is read from the product's own writer: with the
    record's creation mode changed to a readable one, the scratch record it writes and its
    side file are refused."""
    from lib.telemetry import store

    home = _private_profile(tmp_path, monkeypatch)
    monkeypatch.setattr(store, "RECORD_MODE", 0o644)
    code, report = command.run(_parse(PRIVACY))
    assert code == REJECTED, report
    readable = ": its mode is 0644, not 0600 (the owner-only file mode)"
    assert report["refused"] == [f"created: scratch.sqlite{readable}", f"created: scratch.sqlite.origin{readable}"]


@pytest.mark.parametrize("value", ["600x", "", "77777", "0o600"])
def test_a_mode_that_is_no_four_octal_digits_is_no_option_value(value):
    code, report = command.run(_parse(["privacy", "--owner", "--file-mode", value, "--directory-mode", "0700"]))
    assert code == MISSING and report["diagnostic"].startswith("unrecognized option value: "), report
