"""The acceptance command's own contract: which status each outcome gets, that an unknown
clause, a missing input or a default is never a success, and that a run leaves the working
record and spool alone. The command takes the machine's one heavy admission before it runs a
mode: a run that could not be admitted is said to be a run that was not started, and a work
that started and failed is the work's own failure. What the contract families judge about the
product is their report; here the families are small stand-ins with a known outcome, so the
status is read from a cause the test controls.

The shared test slots and the heavy reservation that a mode takes are those of a directory of
each test's own, so that nothing another run of the machine holds keeps the command out of a
test and nothing a test takes is taken from a run outside the test."""
from __future__ import annotations

import errno
import fcntl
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
from lib import test_slots  # noqa: E402
from lib.telemetry import acceptance, acceptance_modes as modes, emit, live  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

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


def _run_epochs(mode, tmp_path: Path, name: str, fault: str = None):
    root = tmp_path / name
    root.mkdir()
    spec = acceptance.Spec(task_epoch=True, root=root)
    return mode(spec) if fault is None else mode(spec, fault)


def test_the_epoch_family_reads_each_event_a_source_held_in_both_merge_orders(tmp_path):
    """The family's evidence is the product's merge: in either order the merged record keeps
    the first-merged store's boundary, one epoch and every event each source held as it was
    held. A deleted event is refused by its absence and by the count; an event replaced by
    another, which leaves the count as it was, is refused by its absence and by the row no
    source held — so the count alone does not stand for the identity of each event. The rows
    the family writes are the recorder's own shape."""
    import re
    import time
    from types import SimpleNamespace

    from lib.telemetry import acceptance_history as history, recorder

    sound = _run_epochs(history.epoch_conservation_positive, tmp_path, "sound")
    assert sound["ok"], sound["diagnostic"]
    assert set(sound) == {"ok", "diagnostic", "a_first", "b_first"}, sorted(sound)
    for order, opened in (("a_first", history.MOMENT), ("b_first", history.LATER)):
        assert sound[order] == {"events": 4, "first_opened": opened, "kept": {"a": 3, "b": 1},
                                "unlinked": ["s-unlinked"]}, sound[order]

    hidden = _run_epochs(history.epoch_conservation_negative, tmp_path, "hidden", "hidden-event")
    replaced = _run_epochs(history.epoch_conservation_negative, tmp_path, "replaced", "replaced-event")
    moment = f"s-a1 at {history.MOMENT}"
    lost = re.compile(r"the merged record holds no event source a held: event [0-9a-f-]{36} of " + re.escape(moment))
    foreign = re.compile(r"the merged record holds an event no source held: event [0-9a-f-]{36} of " + re.escape(moment))
    counted = "the merged record holds 3 events where the sources held 4"
    assert (hidden["fault"], replaced["fault"]) == ("hidden-event", "replaced-event")

    def reasons(result: dict, fault: str) -> dict:
        """The reason of every line the family refused, by the merge order it was read in; a line
        of another fault or another order is no line of this result."""
        by_order = {label: [] for label, _ in history.EPOCH_ORDERS}
        for line in result["rejected"]:
            named, _, rest = line.partition(": ")
            label, _, reason = rest.partition(": ")
            assert named == fault and label in by_order, line
            by_order[label].append(reason)
        return by_order

    hidden_by_order, replaced_by_order = reasons(hidden, "hidden-event"), reasons(replaced, "replaced-event")
    for label, _ in history.EPOCH_ORDERS:
        # A deleted event: its absence, then the count the sources do not hold.
        lost_lines = [reason for reason in hidden_by_order[label] if lost.fullmatch(reason)]
        assert len(lost_lines) == 1 and hidden_by_order[label] == lost_lines + [counted], hidden
        # An event replaced by another at the same count: its absence and the row no source
        # held, and no line about the count.
        lost_there = [reason for reason in replaced_by_order[label] if lost.fullmatch(reason)]
        foreign_lines = [reason for reason in replaced_by_order[label] if foreign.fullmatch(reason)]
        assert (len(lost_there) == 1 and len(foreign_lines) == 1
                and sorted((lost_there + foreign_lines)) == sorted(replaced_by_order[label])), replaced

    # The recorder's writer of a command row names the members of the rows here; the weight
    # class is the one member it adds to the row of a classify verb alone.
    written = recorder._command_fields(
        SimpleNamespace(verb="status", node_before=history.CLASSIFIED, started=time.perf_counter(),
                       recorder_base=live.recorder_total()), "ok", history.CLASSIFIED)
    assert set(written) == {"command", "outcome", "node_before", "node_after", "duration_s", "recorder_s"}
    _, sources = history._merged_epoch_record(tmp_path / "shape", False)
    beyond = sorted(tuple(sorted(set(json.loads(event[-1])) - set(written))) for event in sources["a"].values())
    assert beyond == [(), (), ("weight_class",)], beyond
    assert [json.loads(event[-1])["weight_class"] for event in sources["b"].values()] == ["substantive"]


def test_the_epoch_family_names_a_changed_event_by_its_session_and_time_and_never_by_its_payload(tmp_path):
    """An event a source held is refused when the merged record holds it otherwise under the
    same id: the refusal names the id, the session and the time of the event, and carries no
    member of the payload it holds."""
    from lib.telemetry import acceptance_history as history, store

    record, sources = history._merged_epoch_record(tmp_path, False)
    (event_id,), = [(event_id,) for event_id, event in sources["a"].items()
                      if json.loads(event[-1])["command"] == "status"]
    conn = store.open_for_merge(record)
    try:
        conn.execute("UPDATE events SET fields = ? WHERE event_id = ?",
                     (json.dumps({"command": "A-PHRASE-NO-REFUSAL-MAY-CARRY"}), event_id))
        conn.commit()
    finally:
        conn.close()
    rejections = history._conservation_rejections(record, history.EPOCH_KEY, history._first_opened(False),
                                                  sources)
    assert rejections == [f"the merged record holds an event of source a otherwise: "
                          f"event {event_id} of s-a1 at {history.MOMENT}"], rejections
    assert "A-PHRASE-NO-REFUSAL-MAY-CARRY" not in " ".join(rejections)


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
           ("delivery-chain", "--require-agreed-k1"),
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
    assert code == PROVED
    assert (report["ok"], report["escaped"], report["not_run"], report["diagnostic"]) == (True, [], [], None)
    assert sorted(report["faults"]) == ["first", "second"]
    assert {row["exit"] for row in report["faults"].values()} == {REJECTED}

    escaped = _family("escaped", _prove, _escape, ("third",), flag="verify_populations")
    code, report = acceptance.run_fault_matrix(_spec([caught, escaped]), [caught, escaped])
    assert code == REJECTED and report["escaped"] == ["third"]
    assert report["faults"]["third"]["exit"] == PROVED
    assert (report["ok"], report["not_run"]) == (False, [])


def test_a_fault_whose_run_gave_no_verdict_is_neither_refused_nor_admitted():
    """A negative mode that cannot run gives no verdict. The matrix does not count that fault as
    detected and does not read it as a fault the product admitted: the matrix is missing
    evidence, naming the faults that gave no verdict beside those that ran."""
    caught = _family("caught", _prove, _refuse, ("first",), flag="verify_projection")

    def cannot_run(spec, fault):
        raise acceptance.ContractError("the private fixture could not be made")

    stalled = _family("stalled", _prove, cannot_run, ("second",), flag="verify_populations")
    code, report = acceptance.run_fault_matrix(_spec([caught, stalled]), [caught, stalled])
    assert (code, report["ok"], report["diagnostic"]) == (
        MISSING, False, "faults that gave no verdict: ['second']")
    assert (report["faults"]["first"]["exit"], report["faults"]["second"]["exit"]) == (REJECTED, MISSING)
    # The row of a fault that could not run carries what its run read: no verdict and why.
    assert report["faults"]["second"]["diagnostic"] == (
        "missing evidence: stalled: fault:second: the private fixture could not be made")
    assert (report["escaped"], report["not_run"], report["faultless_families"]) == ([], ["second"], [])

    # A fault that was admitted is still reported beside one that gave no verdict.
    escaped = _family("escaped", _prove, _escape, ("third",), flag="verify_common_mask")
    code, report = acceptance.run_fault_matrix(_spec([caught, stalled, escaped]), [caught, stalled, escaped])
    assert code == MISSING and (report["escaped"], report["not_run"]) == (["third"], ["second"])

    # A family whose negative path is not delivered yet gives no verdict in the same way.
    pending = _family("pending", _prove, None, ("fourth",), flag="verify_note_binding")
    code, report = acceptance.run_fault_matrix(_spec([caught, pending]), [caught, pending])
    assert (code, report["not_run"], report["diagnostic"]) == (
        MISSING, ["fourth"], "faults that gave no verdict: ['fourth']")


def _held_to(fault, families):
    """A fault matrix, held to `fault`, run inside the offline guard. The spec is the one
    `_spec` makes and is changed in place: a copy through the dataclass fields would drop the
    flags of a stand-in family that are no field of the specification."""
    spec = _spec(families)
    spec.fault, spec.fault_matrix = fault, True
    with acceptance.OfflineGuard():
        return acceptance.run_guarded(spec, families)


def test_a_matrix_held_to_one_fault_exits_with_that_fault_s_row():
    """`--fault-matrix` with `--fault NAME` is one run: the negative control of a command line
    the order gives with the matrix. The matrix runs whole and is reported whole. The named
    fault decides the exit only on a completed stand, where every fault gave a verdict and no
    other fault escaped: there the fault its own family refused as the sole cause exits 1 with
    its named diagnostic. A fault no enabled family owns is unknown, as in a run of it alone."""
    caught = _family("caught", _prove, _refuse, ("first", "second"), flag="verify_projection")
    code, report = _held_to("second", [caught])
    assert (code, report["ok"], report["held_to"]) == (REJECTED, False, "second")
    assert report["diagnostic"] == report["faults"]["second"]["diagnostic"] == (
        "second: refused as the order requires")
    assert (report["escaped"], report["not_run"]) == ([], [])
    assert {fault: row["exit"] for fault, row in report["faults"].items()} == {
        "first": REJECTED, "second": REJECTED}
    code, report = _held_to("no-such-fault", [caught])
    assert (code, report["ok"], report["held_to"]) == (MISSING, False, "no-such-fault")
    assert report["diagnostic"] == "unknown fault 'no-such-fault'; known: ['first', 'second']"
    # Without a named fault the same matrix exits with the whole of it.
    code, report = acceptance.run_fault_matrix(_spec([caught]), [caught])
    assert (code, report["ok"]) == (PROVED, True)
    assert "held_to" not in report


def test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand():
    """The order asks first for a completed harness and a valid control beside the named
    fault. A fault that could not run, a family with no fault or no product path, another fault
    that escaped or a positive mode of the owning family that did not prove leaves the run
    with no answer about the named fault, even where its own row was refused: the run answers 2
    and names what the stand lacks. The named fault's own escape is the one case that answers
    0."""
    caught = _family("caught", _prove, _refuse, ("first", "second"), flag="verify_projection")
    escaped = _family("escaped", _prove, _escape, ("third",), flag="verify_populations")

    def cannot_run(spec, fault):
        raise acceptance.ContractError("the private fixture could not be made")

    stalled = _family("stalled", _prove, cannot_run, ("fourth",), flag="verify_common_mask")
    # A family whose own positive mode fails while its negative mode refuses its fault.
    weak = _family("weak", _reject, _refuse, ("weak-fault",), flag="verify_note_binding")
    faultless = _family("faultless", _prove)
    no_verdict = "faults that gave no verdict: "

    # Another fault escaped beside the named one: an unrelated failure.
    code, report = _held_to("first", [caught, escaped])
    assert (code, report["ok"], report["held_to"]) == (MISSING, False, "first")
    assert report["diagnostic"] == "faults escaped detection beside the fault held to: ['third']"
    # The named fault escaped and nothing else is wrong: that is the one answer of 0.
    code, report = _held_to("third", [caught, escaped])
    assert (code, report["ok"], report["held_to"]) == (PROVED, True, "third")
    assert report["diagnostic"] == "fault 'third' escaped detection in escaped"

    # A fault that could not start beside the refused named fault, and the named one itself.
    for fault in ("first", "fourth"):
        code, report = _held_to(fault, [caught, stalled])
        assert (code, report["ok"], report["held_to"]) == (MISSING, False, fault)
        assert report["diagnostic"] == no_verdict + "['fourth']"
        # The named fault was refused in its own row, and that is still no control.
        assert (report["faults"]["first"]["exit"], report["faults"]["fourth"]["exit"]) == (REJECTED, MISSING)

    # The target family's positive mode fails in the row of each other fault: no control, though
    # the target's own fault was refused.
    code, report = _held_to("weak-fault", [caught, weak])
    assert (code, report["ok"], report["held_to"]) == (MISSING, False, "weak-fault")
    assert report["diagnostic"] == no_verdict + "['first', 'second']"
    assert report["faults"]["weak-fault"]["exit"] == REJECTED
    # The family that owns the named fault is the one family on the stand, and its positive mode
    # fails while its negative mode refuses: the row of its own fault ran the negative mode
    # alone, so that refusal is no control. A family that has a negative mode and no positive
    # one yet is in the same case.
    def stalled_positive(spec):
        raise acceptance.ContractError("the private fixture could not be made")

    for positive, why in ((_reject, "the product left the contract"),
                          (stalled_positive, "positive: the private fixture could not be made"),
                          (None, "family weak names no positive path")):
        weak = _family("weak", positive, _refuse, ("weak-fault",), flag="verify_note_binding")
        code, report = _held_to("weak-fault", [weak])
        assert (code, report["ok"], report["held_to"]) == (MISSING, False, "weak-fault")
        assert report["diagnostic"] == f"the positive control of weak did not prove: {why}"
        assert report["faults"]["weak-fault"]["exit"] == REJECTED
    # An enabled family with no fault to run leaves the matrix with a validation left out.
    code, report = _held_to("first", [caught, faultless])
    assert code == MISSING and report["held_to"] == "first"
    assert report["diagnostic"] == ("enabled families that name no product entry point or no fault: "
                                    "['faultless']")
    # Two families name one fault. The family whose run decided the row is the one whose
    # positive mode is the control: the earlier family's refusal is not the row's answer.
    early = _family("early", _prove, _refuse, ("shared",), flag="verify_note_binding")
    late = _family("late", _reject, _escape, ("shared",), flag="verify_source_merge")
    code, report = _held_to("shared", [early, late])
    assert (code, report["faults"]["shared"]["family"]) == (MISSING, "late")
    assert report["diagnostic"] == "the positive control of late did not prove: the product left the contract"
    late = _family("late", _prove, _escape, ("shared",), flag="verify_source_merge")
    code, report = _held_to("shared", [early, late])
    assert (code, report["diagnostic"]) == (PROVED, "fault 'shared' escaped detection in late")
    # Nothing else on the stand and the positive mode in order: the refusal is the control.
    code, report = _held_to("first", [caught])
    assert (code, report["diagnostic"]) == (REJECTED, "first: refused as the order requires")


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


def test_an_unknown_option_is_refused():
    for argv in (["contracts", "--no-such-option"], ["automatic", "--offline", "--no-such-option"]):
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
    "signal-integrity --offline --command-recorder --marker-only",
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
    argv = _argv(mode)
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
    """The parsers are built from the table, `contracts` by hand: each parser takes what its row
    names and an integer where the row marks one. A row's fault and its fault matrix are both
    options of its parser, and one command line takes both."""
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


# The admission of a mode to the machine. The modes the command admits are named here and are not
# read from the command, so that one the command stops admitting is found here.
ADMITTED = ("automatic", "budget", "contracts", "deliveries", "events", "history", "privacy", "report",
            "substrate", "tokens")
NOT_STARTED = "the run was not started: "


def _work_of_the_mode(monkeypatch, mode: str, work) -> None:
    """Stand `work` in for what the mode runs: the adapter of every mode but `contracts`, whose
    contract run is the command's own."""
    if mode == "contracts":
        monkeypatch.setattr(acceptance, "run_guarded", work)
    else:
        monkeypatch.setitem(command.ADAPTERS, mode, work)


def _argv_of(mode: str) -> list:
    """The line of the mode that reaches its work with nothing else refused: the contract run
    offline, so that no live evidence is a missing input before the work."""
    return [mode] if mode != "contracts" else [mode, "--offline"]


def _reservation_taken(slots: Path) -> bool:
    """Whether a heavy operation keeps the heavy reservation of the private slot directory `slots`
    now. Asked for in the product's own way, by a lock of its own on the file: another holder
    refuses it and nothing else does."""
    fd = os.open(slots / command.acceptance_suite.HEAVY_LOCK, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _holder(slots: Path, name: str = "slot-0"):
    """A process of the test that holds the one file `name` of the private slot directory `slots`
    until the test ends it: a slot as the slots library holds one, the heavy reservation in the
    product's own way. The holder the tests of the suite mode use; imported here inside the
    function and not at the top, because that module imports this one."""
    from test_telemetry_acceptance_suite import _squatter

    return _squatter(slots, name)


def _one_slot(monkeypatch, slots: Path) -> None:
    """A private slot directory with one slot, so that one holder leaves no slot free."""
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))


def _no_space(error) -> "callable":
    """A stand-in that raises `error` whenever it is called."""

    def refusing(*arguments, **keywords):
        raise error

    return refusing


def _admission_failing_at(monkeypatch, place: str, number: int) -> None:
    """Make the part `place` of the admission fail with the error `number` of a disk that is full,
    over its quota or short of locks, in memory and for as long as the patch lasts: the machine
    is out of nothing. `acquire` is the taking of the shared test slot; `open`, `flock` and
    `write` the making, the locking and the marking of the heavy reservation, each left alone
    for every other file and every other call."""
    error = OSError(number, os.strerror(number))
    if place == "acquire":
        monkeypatch.setattr(test_slots, "acquire", _no_space(error))
        return
    marked = command.acceptance_suite.HEAVY_LOCK
    marker = f"{os.getpid()}\n".encode("ascii")
    if place == "flock":
        real = fcntl.flock

        def failing(descriptor, *arguments, **keywords):
            if os.readlink(f"/proc/self/fd/{descriptor}").endswith(marked):
                raise error
            return real(descriptor, *arguments, **keywords)

        monkeypatch.setattr(fcntl, "flock", failing)
        return
    real = getattr(os, place)

    def failing(first, *arguments, **keywords):
        if str(first).endswith(marked) or arguments and arguments[0] == marker:
            raise error
        return real(first, *arguments, **keywords)

    monkeypatch.setattr(os, place, failing)


def test_each_mode_the_command_admits_runs_its_work_under_the_heavy_reservation(private_slots, monkeypatch):
    """Every mode the command admits starts its work only under the heavy reservation of the
    machine, so two final checks that go side by side never run two heavy operations at once, and
    the reservation is no longer held once the work has answered. The two modes that take the
    admission inside themselves are admitted by it there and not a second time by the command:
    run through a second admission, each would find its own reservation as another operation in
    course. A mode this delivery does not provide is refused before any admission, so it takes
    no slot of the machine."""
    # `contracts` has no adapter: its contract run is the command's own.
    assert set(command.ADAPTERS) - set(command.SELF_ADMITTED) == set(ADMITTED) - {"contracts"}
    for mode in ADMITTED:
        _work_of_the_mode(monkeypatch, mode,
                          lambda *arguments: (PROVED, {"under the reservation": _reservation_taken(private_slots)}))
        code, report = command.run(_parse(_argv_of(mode)))
        assert (code, report["under the reservation"], _reservation_taken(private_slots)) == (PROVED, True, False), mode
    with monkeypatch.context() as patched:
        patched.setattr(command.acceptance_suite, "heavy_operation",
                        _no_space(AssertionError("a second admission was asked for")))
        for mode in command.SELF_ADMITTED:
            patched.setitem(command.ADAPTERS, mode, lambda arguments: (PROVED, {"ok": True}))
            assert command.run(_parse([mode])) == (PROVED, {"ok": True}), mode
        for mode in command.undelivered():
            assert command.run(_parse([mode]))[0] == MISSING, mode


def test_a_run_that_finds_the_heavy_reservation_taken_is_not_started_and_reads_nothing(
        private_slots, monkeypatch,
):
    """Another heavy operation in course keeps the command out, whatever the mode and however free
    the machine is: the run is not started, its work reads nothing and the report names the
    operation that kept it out. The same lines run once that operation has ended."""
    asked = []
    for mode in ADMITTED:
        _work_of_the_mode(monkeypatch, mode, lambda *arguments: asked.append(arguments) or (PROVED, {}))
    other = _holder(private_slots, command.acceptance_suite.HEAVY_LOCK)
    try:
        for mode in ADMITTED:
            code, report = command.run(_parse(_argv_of(mode)))
            assert code == MISSING and report["ok"] is False, (mode, report)
            assert report["not_started"] == f"another heavy operation is in course (held by pid {other.pid})"
        assert asked == []
    finally:
        other.kill()
        other.wait(timeout=30)
    assert [command.run(_parse(_argv_of(mode)))[0] for mode in ADMITTED] == [PROVED] * len(ADMITTED)
    assert len(asked) == len(ADMITTED) and _reservation_taken(private_slots) is False


def test_a_run_that_finds_no_shared_test_slot_free_is_not_started_and_prints_one_report(
        private_slots, monkeypatch, capsys,
):
    """No shared test slot free keeps the command out for as long as the mode waits and no
    longer: the run is not started, names who holds the slot, holds no slot of its own, and
    prints the one report that whoever runs the command reads as a run not started."""
    _one_slot(monkeypatch, private_slots)
    monkeypatch.setattr(command.acceptance_suite, "SLOT_WAIT_S", 1)
    _work_of_the_mode(monkeypatch, "budget", lambda arguments: (PROVED, {}))
    holder = _holder(private_slots)
    try:
        assert command.main(["budget"]) == MISSING
        why = f"no test slots came free within 1 s (held by pid {holder.pid})"
        assert command.acceptance_suite.not_started_reason(MISSING, capsys.readouterr().out) == why
        assert len(test_slots.held(private_slots)) == 1  # the holder's own: the run holds none
    finally:
        holder.kill()
        holder.wait(timeout=30)
    assert command.run(_parse(["budget"])) == (PROVED, {})
    assert test_slots.held(private_slots) == []


@pytest.mark.parametrize("place, number", [
    pytest.param("acquire", errno.ENOSPC, id="slot-not-taken"),
    pytest.param("open", errno.ENOSPC, id="reservation-not-opened"),
    pytest.param("flock", errno.ENOLCK, id="reservation-not-locked"),
    pytest.param("write", errno.ENOSPC, id="reservation-not-marked"),
    pytest.param("write", errno.EDQUOT, id="reservation-over-quota"),
])
def test_a_failure_of_the_admission_itself_is_a_run_that_was_not_started(
        private_slots, monkeypatch, capsys, place, number,
):
    """A machine that could not take the admission, because a file of the slot directory could
    not be made, opened or written, keeps the command out as one that could not take the
    operation: the run is not started, exits 2, prints one report that names the failure and
    takes no work. Left as it was raised, the failure would end the process with the code of a
    rejection and print no report, as though the tree had been judged. The slot taken before the
    failure is given back with it."""
    why = f"[Errno {number}] {os.strerror(number)}"
    with monkeypatch.context() as patched:
        _admission_failing_at(patched, place, number)
        asked = []
        for mode in ADMITTED[:3]:
            _work_of_the_mode(patched, mode, lambda *arguments: asked.append(arguments) or (PROVED, {}))
        for mode in ADMITTED[:3]:
            assert command.main(_argv_of(mode)) == MISSING, mode
            out = capsys.readouterr().out
            assert json.loads(out) == {"acceptance": acceptance.ACCEPTANCE_VERSION, "command": mode, "ok": False,
                                        "not_started": why, "diagnostic": NOT_STARTED + why}
            assert command.acceptance_suite.not_started_reason(MISSING, out) == why
        assert asked == []
        assert test_slots.held(private_slots) == []
    _work_of_the_mode(monkeypatch, "budget", lambda arguments: (PROVED, {"ok": True}))
    assert command.run(_parse(["budget"])) == (PROVED, {"ok": True})
    assert _reservation_taken(private_slots) is False


@pytest.mark.parametrize("raised", [
    pytest.param(OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)), id="input-output-failed"),
    pytest.param(command.acceptance_suite.HeavyBusy(7), id="unavailable-error-raised-by-the-work"),
])
def test_a_work_that_started_and_failed_is_the_failure_of_the_work_and_no_run_not_started(
        private_slots, monkeypatch, capsys, raised,
):
    """A work that began under the admission and then failed is the work's own failure. It is
    never read as a run that was not started: the command ends with the code of no rejection, its
    report says that the run was started and whoever runs the command finds in it no run to be
    repeated. An error that would say a run was not started, raised by the work itself, is the
    work's failure as well. The reservation is given back whatever became of the work."""
    _work_of_the_mode(monkeypatch, "budget", _no_space(raised))
    assert command.main(["budget"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert report == {"acceptance": acceptance.ACCEPTANCE_VERSION, "command": "budget", "ok": False,
                      "diagnostic": f"the run was started and failed: {raised}"}
    assert command.acceptance_suite.not_started_reason(MISSING, json.dumps(report)) is None
    assert _reservation_taken(private_slots) is False
    _work_of_the_mode(monkeypatch, "budget", lambda arguments: (PROVED, {"ok": True}))
    assert command.run(_parse(["budget"])) == (PROVED, {"ok": True})


def test_a_slot_that_could_not_be_given_back_ends_the_run_as_one_that_started_and_failed(
        private_slots, monkeypatch, capsys,
):
    """The work of the mode answers, and the shared test slot it ran under cannot be given back.
    The run was started and did not end as it should: it is the failure of a run that started and
    no run that was not started. Left to itself the failure would end the process with the code
    of a rejection and print no report."""
    error = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    real = test_slots.Holder.release

    def given_back_with_an_error(holder):
        real(holder)
        raise error

    _work_of_the_mode(monkeypatch, "budget", lambda arguments: (PROVED, {"ok": True}))
    with monkeypatch.context() as patched:
        patched.setattr(test_slots.Holder, "release", given_back_with_an_error)
        assert command.main(["budget"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert report == {"acceptance": acceptance.ACCEPTANCE_VERSION, "command": "budget", "ok": False,
                      "diagnostic": f"the run was started and failed: {error}"}
    assert command.acceptance_suite.not_started_reason(MISSING, json.dumps(report)) is None
    assert command.run(_parse(["budget"])) == (PROVED, {"ok": True})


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


def _enabled_by(flag: list) -> list:
    """The families that owe live evidence and that the line of `flag` enables, read as the
    command's own run reads it: one switch can stand for two families."""
    parsed = _parse(["contracts", *flag])
    return [family for family in command.FAMILIES if family.live
            and any(getattr(parsed, name, None) for name in family.flags)]


@pytest.mark.parametrize("family,flag", _owing(), ids=lambda value: getattr(value, "name", value))
def test_each_live_obligation_is_a_missing_input_unless_the_run_is_offline(family, flag):
    owing = _enabled_by(flag)
    assert family in owing
    code, report = command.run(_parse(["contracts", *flag]))
    assert code == MISSING and report["ok"] is False
    assert report["missing_inputs"] == [{"family": other.name, "obligation": obligation}
                                        for other in owing for obligation in other.live]
    assert report["diagnostic"].startswith(
        f"missing input: live evidence for {owing[0].name}: {owing[0].live[0]}")
    # the same obligations are rows of what no run can take in this version
    for obligation in family.live:
        assert {"mode": "contracts", "kind": "live evidence", "source": family.name,
                "obligation": obligation} in command.owed()

    code, report = command.run(_parse(["contracts", "--offline", *flag]))
    assert code != MISSING or "missing evidence" in report["diagnostic"]
    assert set(report["live_evidence"]) == {obligation for other in owing for obligation in other.live}


def test_the_report_is_json_on_stdout(capsys):
    assert command.main(["contracts", "--offline", "--verify-projection", "--fault", "no-such-fault"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert report["command"] == "contracts" and report["acceptance"] == "r49h"


def test_what_no_run_can_take_is_printed_row_by_row(capsys):
    """`--owed` prints one row per item no run can take in this version and exits. A mode
    without an adapter is a row, and a run of that mode says the same; each row is one item,
    and the rows come in one order."""
    with pytest.raises(SystemExit) as stopped:
        command.main(["--owed"])
    assert stopped.value.code == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["acceptance"] == acceptance.ACCEPTANCE_VERSION
    rows = listed["rows"]
    assert rows and rows == sorted(rows, key=lambda row: (row["mode"], row["kind"], row["source"],
                                                          row["obligation"]))
    assert len({(row["mode"], row["kind"], row["source"], row["obligation"]) for row in rows}) == len(rows)
    assert {row["kind"] for row in rows} == {"adapter", "live evidence", "product entry"}
    assert {(row["mode"], row["obligation"]) for row in rows if row["kind"] == "adapter"} == {
        (mode, "the mode is not delivered in this version") for mode in command.undelivered()}
    for mode in command.undelivered():
        assert command.run(_parse([mode]))[0] == MISSING


def test_the_live_evidence_the_adapters_owe_is_read_from_their_own_lists():
    """The live obligations of the adapters that have a list of them are rows under their
    mode's name, each named by the source that would hold it where the adapter names one."""
    from lib.telemetry import acceptance_automatic, acceptance_tokens

    rows = {(row["mode"], row["kind"], row["source"], row["obligation"]) for row in command.owed()}
    assert {("budget", "live evidence", "the working profile", obligation) for obligation in modes.LIVE} <= rows
    assert {("tokens", "live evidence", source, obligation)
            for source, obligation in acceptance_tokens.LIVE.items()} <= rows
    assert {row[1] for row in rows if row[0] in ("budget", "tokens")} == {"live evidence"}
    # the automatic mode's live rows are the obligations of the families its flags can enable
    assert {row[2:] for row in rows if row[0] == "automatic" and row[1] == "live evidence"} == {
        (family.name, obligation) for family in command.FAMILIES for obligation in family.live} | {
        ("archive-owner", obligation) for obligation in acceptance_automatic.LIVE}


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

    with pytest.raises(acceptance.ContractError, match="a child would start without"):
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


@pytest.fixture(params=[0o022, 0o077], ids=["mask-022", "mask-077"])
def creation_mask(request):
    """The file creation mask of the process for one test. Every entry a creating call makes is
    cut down by it, as it would be on a user's shell: 022 is the common mask and 077 the
    strictest one. The mask is the process's own setting, so the one found here is put back
    when the test ends, whichever way it ends."""
    found = os.umask(request.param)
    try:
        yield request.param
    finally:
        os.umask(found)


def _readable_pipe(working: Path) -> Path:
    """A pipe under `working` that all users may read, as a careless writer might leave one. Its
    mode is set after the making: the creating call is cut down by the mask of the process, and
    on a strict one the refusal staged here would not exist."""
    pipe = working / "pipe"
    os.mkfifo(pipe, 0o644)
    os.chmod(pipe, 0o644)
    return pipe


def test_the_privacy_mode_admits_a_private_profile_and_what_the_product_creates(tmp_path, monkeypatch,
                                                                               creation_mask):
    """A profile that holds its record as the order requires is admitted, the meter's own pipe
    among its entries, and the files the product's own writers create on a disposable copy are
    owner-only, under the common mask and under the strictest one. The profile's own entries
    are the same files with the same modes after the check."""
    home = _private_profile(tmp_path, monkeypatch)
    before = _modes(home)
    code, report = command.run(_parse(PRIVACY))
    assert (code, report.get("diagnostic"), report.get("refused")) == (PROVED, None, []), report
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
    (lambda working: _readable_pipe(working),
     "pipe: it is neither a regular file nor a directory, and it is of mode 0644, not owner-only"),
])
def test_the_privacy_mode_refuses_a_readable_entry_a_public_directory_and_a_link(tmp_path, monkeypatch,
                                                                                 creation_mask,
                                                                                 change, refused):
    """A readable record, a public directory, a link and a readable pipe are refused, each by
    its own mode or kind, under either mask: the refusals are staged by the entries themselves
    and not by the mask the test began with."""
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
    _private_profile(tmp_path, monkeypatch)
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


def test_a_file_the_product_creates_readable_is_refused_as_the_products(tmp_path, monkeypatch,
                                                                        creation_mask):
    """The rule for what the product creates is read from the product's own writer: with the
    record's creation mode changed to a readable one, the scratch record it writes and its
    side file are refused. The product makes the record by a creating call, which the mask of
    the process cuts down: for the while of the creation the mask is the test's own, none, so
    that the readable record is the product's mode and not the caller's mask, whatever mask
    the test began with. The product's own requirement is not changed: its record is made
    owner-only."""
    from lib.telemetry import store

    _private_profile(tmp_path, monkeypatch)
    monkeypatch.setattr(store, "RECORD_MODE", 0o644)
    found = os.umask(0)
    try:
        code, report = command.run(_parse(PRIVACY))
    finally:
        os.umask(found)
    assert code == REJECTED, report
    readable = ": its mode is 0644, not 0600 (the owner-only file mode)"
    assert report["refused"] == [f"created: scratch.sqlite{readable}", f"created: scratch.sqlite.origin{readable}"]


@pytest.mark.parametrize("value", ["600x", "", "77777", "0o600"])
def test_a_mode_that_is_no_four_octal_digits_is_no_option_value(value):
    code, report = command.run(_parse(["privacy", "--owner", "--file-mode", value, "--directory-mode", "0700"]))
    assert code == MISSING and report["diagnostic"].startswith("unrecognized option value: "), report


# --- the budget mode -----------------------------------------------------------------------

BUDGET = ["budget", "--offline", "--hook-runs", "1000", "--hook-cpu-ms", "20", "--pairs", "20",
          "--command-cpu-ms", "250", "--lock-wait-ms", "250"]
STATUS = "status --session telemetry-bench"
CLASSIFY = "classify --session telemetry-bench --title bench"
HELD = {"inserted": 0, "deferred": True, "torn": 0, "superseded": 0, "drained": False, "failed": False}
APPLIED = {"inserted": 1, "deferred": False, "torn": 0, "superseded": 0, "drained": True, "failed": False}
NO_LINE = ("1 of the 1000 hook emission(s) the bench made appended other than one line of its own to the run's "
           "private spool; the first is emission 500")
BOUNDED_DEADLINE_S = 0.25


def _own_row(verb: tuple) -> dict:
    """The spool row a recording-on run of `verb` leaves when it did its work."""
    bench = acceptance.load_script("telemetry-bench")
    return {"kind": "command", "session_id": bench.BENCH_SESSION,
            "fields": {"command": verb[0], "outcome": "ok", "node_after": bench.REACHED[verb[0]]}}


def _stand_in_bench(monkeypatch, hook=lambda call: (2.0, 3.0), on=(300.0, 400.0, 0), off=(280.0, 390.0, 0),
                    emitter=None):
    """The bench with what it reads of each run replaced by an answer of this test. Each hook
    call appends to the private spool what `emitter(call)` appends (by default one line of the
    bench's own, as its fresh interpreter does) and answers `hook`; a command run answers its
    cost with recording on or off and leaves one row with recording on and none with it off.
    Each run is made in a real copy of a stand-in registered state, as the bench's own
    preparation would have it."""
    bench = acceptance.load_script("telemetry-bench")
    emitter = emitter or (lambda call: live.emit_event(modes.HOOK_SESSION, "decision", modes.HOOK_SOURCE,
                                                      {"bench": True}))
    calls = []

    def emission(env):
        call = len(calls) + 1
        emitter(call)
        calls.append(1)
        return hook(call)

    def timed(verb, env, registered, base):
        bench.fresh(registered, base)
        recorded = env.get(bench.OFF_ENV) != "off"
        return {"cost": on if recorded else off, "node": bench.REACHED[verb[0]],
                "rows": [_own_row(verb)] if recorded else []}

    def registered(_off, base):
        (base / "registered").mkdir()
        return base / "registered"

    from lib.telemetry import store

    # The suite's fixture gives every store call made in a test 30 s to reach a lock instead of the
    # product's deadline, so that a loaded machine does not lose a write. A mode that reads that
    # deadline would refuse every run of the test for the fixture's value and none for the product's.
    monkeypatch.setattr(store, "DEADLINE_S", BOUNDED_DEADLINE_S)
    monkeypatch.setattr(bench, "hook_run", emission)
    monkeypatch.setattr(bench, "timed_run", timed)
    monkeypatch.setattr(bench, "registered_root", registered)
    return bench


def _own_clock_call(delay_ms: float, left_waits_at_ms: float = 200.0) -> dict:
    """A call of the interactive path read on the product's own clock as the test states it for
    the product, which keeps WAKE_RESERVE_S of DEADLINE_S in reserve: `delay_ms` passed before
    its first attempt at the spool lock, which it leaves `left_waits_at_ms` into the call,
    answering that the line is left for later."""
    return {"delay_ms": delay_ms, "answer": dict(HELD), "deadline_ms": 200.0, "wait_ms": left_waits_at_ms,
            "left_waits_at_ms": left_waits_at_ms, "busy": [], "call_ms": None}


def _real_call(answer: dict, wait_ms: float, busy=(), deadline_ms: float = 200.0) -> dict:
    """A call of the interactive path read in elapsed time as the test states it: it waited
    `wait_ms` for the lock and answered `answer`; it asked SQLite for each wait named in
    `busy`, as (how far into the call it asked, the wait in ms)."""
    return {"answer": answer, "deadline_ms": deadline_ms, "wait_ms": wait_ms, "left_waits_at_ms": wait_ms,
            "busy": [list(pair) for pair in busy], "call_ms": wait_ms + 1.5}


def _lock_reading(monkeypatch, **changes) -> list:
    """The waits of an interactive path for its two locks as the test states them instead of
    the measured ones, each within the bound, for the product, which keeps 50 ms of the 250 ms
    in reserve and gives up 200 ms into a call: on the product's own clock it gives up on the
    spool lock 200 ms into the call whatever time passed before its first attempt; in elapsed
    time it answers that the line is left for later while a lock is held elsewhere, which it
    waits for a little past 200 ms, and applies that line in full on the next call; and let go
    100 ms into the call, halfway through the time it gives up after, it gets the lock after
    waiting 103 ms and applies the new line in full. A change named for a lock (`spool_lock`
    or `record_lock`) is applied to that lock's reading alone; one named for a reading of a
    lock (`own_clock`, `held`, `after` or `released`) is applied to that reading of both
    locks."""
    waits = []
    for name, session, spool in modes.LOCK_WAITS:
        waits.append({
            "lock": name, "session": session,
            "own_clock": [_own_clock_call(delay_ms) for delay_ms in modes.FIRST_ATTEMPT_MS] if spool else [],
            "held": _real_call(dict(HELD), 200.4 if spool else 201.1, () if spool else [[0.5, 199], [1.8, 198]]),
            "after": {"answer": dict(APPLIED)},
            "released": {"let_go_after_ms": 100.0, "let_go_at_ms": 100.3, **_real_call(
                dict(APPLIED), 103.0, [[103.3, 96], [104.5, 95]] if spool else [[0.5, 199]])}})
    for name, change in changes.items():
        if name in ("spool_lock", "record_lock"):
            index = 0 if name == "spool_lock" else 1
            waits[index] = {**waits[index], **{part: alter(waits[index][part]) for part, alter in change.items()}}
        else:
            for wait in waits:
                wait[name] = change(wait[name])
    monkeypatch.setattr(modes, "_lock_waits", lambda lock_wait_ms: waits)
    return waits


def _budget(tmp_path, monkeypatch, argv=BUDGET) -> "tuple[int, dict]":
    """One run of the mode on a profile of the test's own whose telemetry directory stands
    for the working one."""
    _profile(tmp_path, monkeypatch)
    return command.run(_parse(argv))


def _asking(option: str, value: str) -> list:
    """The mode's command line with the value of one option that takes a number replaced."""
    return [value if BUDGET[index - 1] == option else word for index, word in enumerate(BUDGET)]


def _other_report(bench, monkeypatch, change):
    """The bench as it is, except that one figure of the report it gives is changed by `change`."""
    real = bench.bench
    monkeypatch.setattr(bench, "bench", lambda **arguments: change(real(**arguments)))


def _assert_asked_waits_are_the_time_left(call: dict) -> None:
    """Each wait the product asked SQLite for in this call is the whole milliseconds left until
    the call's deadline, as the product worked the wait out. Worked out no later than the moment
    read before the product's own reading of the clock, the wait ends by the deadline; set no
    earlier than the moment read when it was set, it ends less than a millisecond before it."""
    deadline_ms, asked = call["deadline_ms"], call["busy"]
    assert len(call["worked_out_ms"]) == len(asked), call
    for (set_at_ms, busy_ms), worked_out_ms in zip(asked, call["worked_out_ms"]):
        assert type(busy_ms) is int and 0 <= busy_ms, call
        assert worked_out_ms <= set_at_ms, call
        assert worked_out_ms + busy_ms <= deadline_ms + modes.ROUNDING_MS, call
        assert set_at_ms + busy_ms > deadline_ms - 1 - modes.ROUNDING_MS, call


def test_the_budget_mode_reads_the_bench_s_own_run_and_the_real_lock_waits(tmp_path, monkeypatch):
    """The bench's figures are the readings of the runs it took, each percentile counted again
    here, and each of its 1,000 hook emissions left one line of its own in the private spool
    and a time; the bench's own rule refuses each pair it must not time and refuses recording
    switched off before its first run; the interactive path, measured for real on the run's
    private record, gives up on the spool lock at the deadline on its own clock whatever time
    passed before its first attempt, applies nothing while either lock is held elsewhere and
    the waiting line in full once it is free, and gets either lock let go before it gives up,
    within the bound. The wait is read apart from the whole call, and the moment a lock is let
    go apart from the call too. The working record of the test is not written and the switch is
    as it was."""
    from lib.telemetry import store

    _stand_in_bench(monkeypatch)
    working = _profile(tmp_path, monkeypatch)
    before = _bytes(working)
    switch = os.environ.get("AGENTCTL_TELEMETRY")
    code, report = command.run(_parse(BUDGET))
    assert (code, report.get("diagnostic"), report.get("refused")) == (PROVED, None, []), report
    assert report["asked"] == {"hook_runs": 1000, "hook_cpu_ms": 20, "pairs": 20, "command_cpu_ms": 250,
                               "lock_wait_ms": 250}
    assert report["emissions"] == {"made": 1000, "timed": 1000, "own": 1000, "distinct": 1000}
    assert report["measured"] == {
        "ok": True, "clock": "cpu", "failures": [], "hook_p95_ms": 2.0, "hook_wall_p95_ms": 3.0, "hook_runs": 1000,
        "pairs": 20, "command_excess_p95_ms": {STATUS: 20.0, CLASSIFY: 20.0},
        "command_excess_wall_p95_ms": {STATUS: 10.0, CLASSIFY: 10.0}, "refused_pairs": {STATUS: 0, CLASSIFY: 0}}
    for name, node in ((STATUS, "CLASSIFIED"), (CLASSIFY, "ROUTED")):
        assert report["controls"][name] == {
            "as it ran": (20.0, None),
            "a failed command": (None, f"'{name}' exited 2 on the recording-on side: not timed"),
            "a command that did not reach its node": (
                None, f"'{name}' left the bench's session at None, not '{node}', on the recording-on side: "
                      "not timed"),
            "no positive emission": (
                None, f"'{name}' appended 0 command row(s) of its own at '{node}' and 0 of another run with "
                      "recording on, where 1 and 0 are due: not timed"),
            "a disabled control that recorded": (None, f"'{name}' appended 1 row(s) with recording off: not timed")}
    assert report["switch"] == {
        "refused": True, "runs": 0, "switch": "AGENTCTL_TELEMETRY",
        "diagnostic": "recording is off in this environment (AGENTCTL_TELEMETRY=off): the recording-on side "
                      "would run with recording off as well, and nothing of the recording would be timed"}
    waits = {wait["lock"]: wait for wait in report["lock_waits"]}
    assert list(waits) == [name for name, _, _ in modes.LOCK_WAITS]
    # The product keeps WAKE_RESERVE_S of DEADLINE_S in reserve for the delay of waking: a call
    # which names no deadline of its own gives up that long before DEADLINE_S.
    gives_up_after_ms = (store.DEADLINE_S - store.WAKE_RESERVE_S) * 1000
    for name, wait in waits.items():
        assert (wait["held"]["answer"], wait["after"]["answer"], wait["released"]["answer"]) == (
            HELD, APPLIED, APPLIED), wait
        for call in (wait["held"], wait["released"]):
            # The deadline is read as two readings of the clock, a few microseconds apart.
            assert call["deadline_ms"] == pytest.approx(gives_up_after_ms, abs=0.1), call
            # The wait is a part of the call, which is longer by the call's other work.
            assert 0 < call["wait_ms"] <= call["call_ms"] + modes.ROUNDING_MS, call
            # Each wait the product asks SQLite for is the time left until its own deadline.
            _assert_asked_waits_are_the_time_left(call)
        # With the lock held elsewhere the call lasts until the deadline it read, so that the
        # wait is the longest one the product makes, and that wait is within the bound.
        assert gives_up_after_ms - 0.5 <= wait["held"]["call_ms"], wait
        assert 0 < wait["held"]["wait_ms"] <= report["asked"]["lock_wait_ms"], wait
        released = wait["released"]
        # A lock let go in time is let go halfway through the time the call gives up after, and
        # no later than halfway through the bound. The moment is read no earlier than that and
        # before the deadline, and the call takes the lock and applies its line.
        assert released["let_go_after_ms"] == pytest.approx(
            min(report["asked"]["lock_wait_ms"], wait["held"]["deadline_ms"]) / 2, abs=0.01), released
        # The holder's timer starts a moment before the call does, so the lock is let go a moment
        # before the time planned from the call's start, and never at once: the call waited for it.
        assert released["let_go_after_ms"] / 2 <= released["let_go_at_ms"] <= released["deadline_ms"], released
        assert 0 < released["wait_ms"] <= report["asked"]["lock_wait_ms"], released
    # The spool lock is polled, so a call waiting for it never reaches the record; the wait for
    # the record's lock is SQLite's, asked for twice in a call: on opening the record and at
    # BEGIN IMMEDIATE.
    assert waits["spool lock"]["held"]["busy"] == [], waits["spool lock"]["held"]
    assert len(waits["record lock"]["held"]["busy"]) == 2, waits["record lock"]["held"]
    assert len(waits["spool lock"]["own_clock"]) == len(modes.FIRST_ATTEMPT_MS)
    assert waits["record lock"]["own_clock"] == []
    for own in waits["spool lock"]["own_clock"]:
        assert (own["answer"], own["call_ms"]) == (HELD, None)
        assert own["left_waits_at_ms"] == pytest.approx(gives_up_after_ms), own
    assert report["live_evidence"] == [{"obligation": modes.LIVE[0], "status": "unavailable"}]
    assert "budget" not in command.undelivered()
    assert _bytes(working) == before
    assert os.environ.get("AGENTCTL_TELEMETRY") == switch


@pytest.mark.parametrize("change, refused", [
    (lambda result: {**result, "hook_p95_ms": result["hook_p95_ms"] + 1},
     "the bench's hook_p95_ms is 3.0, and the nearest rank of the CPU time of its 1000 hook emission(s) is 2.0"),
    (lambda result: {**result, "hook_wall_p95_ms": result["hook_wall_p95_ms"] + 1},
     "the bench's hook_wall_p95_ms is 4.0, and the nearest rank of the elapsed time of its 1000 hook "
     "emission(s) is 3.0"),
    (lambda result: {**result, "command_excess_p95_ms": dict(result["command_excess_p95_ms"], **{STATUS: 21.0})},
     f"the bench's command_excess_p95_ms of '{STATUS}' is 21.0, and the nearest rank of the CPU excess of "
     "its 20 timed pair(s) is 20.0"),
    (lambda result: {**result, "command_excess_wall_p95_ms": dict(result["command_excess_wall_p95_ms"],
                                                                 **{CLASSIFY: 11.0})},
     f"the bench's command_excess_wall_p95_ms of '{CLASSIFY}' is 11.0, and the nearest rank of the elapsed "
     "excess of its 20 timed pair(s) is 10.0"),
    (lambda result: {**result, "hook_runs": result["hook_runs"] - 1},
     "the bench reports 999 hook emission(s) and made 1000, where the command line asks for 1000"),
    (lambda result: {**result, "pairs": result["pairs"] - 1},
     "the bench reports 19 pair(s), where the command line asks for 20"),
    (lambda result: {**result, "refused_pairs": dict(result["refused_pairs"], **{STATUS: 1})},
     [f"'{STATUS}' has a pair the bench could not time",
      f"the bench reports 1 pair(s) of '{STATUS}' it could not time, where it refused 0",
      "the bench names 0 failure(s), and 1 breach(es) are counted here",
      "the bench's verdict ok is True over 1 breach(es) counted here"]),
], ids=["hook-cpu", "hook-elapsed", "command-cpu", "command-elapsed", "hook-runs", "pairs", "refused-pairs"])
def test_a_figure_of_the_bench_s_report_that_its_runs_do_not_say_is_refused(tmp_path, monkeypatch, change,
                                                                               refused):
    """One figure of the bench's report is changed after the bench made it. Each percentile and
    each count is counted again here from what the bench's own calls gave, and the changed
    figure, with what follows from it, is refused; nothing else is."""
    _lock_reading(monkeypatch)
    bench = _stand_in_bench(monkeypatch)
    _other_report(bench, monkeypatch, change)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (REJECTED, refused if isinstance(refused, list) else [refused]), report


@pytest.mark.parametrize("hook, on, argv, refused", [
    ((21.0, 30.0), (300.0, 400.0, 0), BUDGET,
     ["the hook emission's p95 is 21.0 ms of CPU, above the 20 ms bound"]),
    ((2.0, 3.0), (305.0, 400.0, 0), _asking("--command-cpu-ms", "20"),
     [f"'{name}' adds a p95 of 25.0 ms of CPU over its disabled control, above the 20 ms bound"
      for name in (STATUS, CLASSIFY)]),
], ids=["hook-emission", "commands"])
def test_what_recording_costs_above_the_bound_of_the_command_line_is_refused(tmp_path, monkeypatch, hook, on,
                                                                            argv, refused):
    """A cost above the bound of the command line is refused here once for each figure that is
    above it, with the bound it is above; the bench's own verdict names the same breaches."""
    _stand_in_bench(monkeypatch, hook=lambda call: hook, on=on)
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch, argv)
    assert (code, report["refused"]) == (REJECTED, refused), report
    assert (report["measured"]["ok"], len(report["measured"]["failures"])) == (False, len(refused))


def test_a_bench_that_passes_a_run_over_a_breach_is_refused(tmp_path, monkeypatch):
    """The bench's verdict is read against the breaches counted here: a bench that reports no
    failure over an emission above its bound is refused, for the breach and for its verdict."""
    bench = _stand_in_bench(monkeypatch, hook=lambda call: (21.0, 30.0))
    real = bench.bench
    monkeypatch.setattr(bench, "bench", lambda **arguments: {**real(**arguments), "ok": True, "failures": []})
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert code == REJECTED, report
    assert report["refused"] == [
        "the hook emission's p95 is 21.0 ms of CPU, above the 20 ms bound",
        "the bench names 0 failure(s), and 1 breach(es) are counted here",
        "the bench's verdict ok is True over 1 breach(es) counted here"]


def _undone(case: str, verb: tuple, on: dict, off: dict) -> tuple:
    """The pair with the fault of `case` undone, as the bench's rule would read it if it had
    forgotten that fault."""
    if case == "a failed command":
        return {**on, "cost": (*on["cost"][:2], 0)}, off
    if case == "a command that did not reach its node":
        return {**on, "node": _own_row(verb)["fields"]["node_after"]}, off
    if case == "no positive emission":
        return {**on, "rows": [_own_row(verb)]}, off
    return on, {**off, "rows": []}


@pytest.mark.parametrize("case", [entry[0] for entry in modes.UNTIMABLE])
def test_a_rule_of_the_bench_that_times_a_pair_it_must_not_time_is_refused(tmp_path, monkeypatch, case):
    """Each way a pair must not be timed is read from the bench's own rule, asked about a pair it
    really ran with one field changed. A rule that forgot one of these ways and timed the pair
    is refused for that way alone, for each command."""
    bench = _stand_in_bench(monkeypatch)
    real = bench.pair_excess
    monkeypatch.setattr(bench, "pair_excess", lambda verb, on, off: real(verb, *_undone(case, verb, on, off)))
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert code == REJECTED, report
    assert report["refused"] == [f"'{name}': {case} is timed at 20.0 ms, and not refused"
                                for name in (STATUS, CLASSIFY)]


def test_a_bench_that_runs_on_with_recording_switched_off_around_it_is_refused(tmp_path, monkeypatch):
    """The bench must refuse an environment with recording switched off before its first run:
    there the recording-on side would run with recording off as well. The bench is asked for
    that answer with every source it reads replaced by a count, so that nothing is timed and
    nothing records. A bench that runs on is refused for the runs it made."""
    bench = _stand_in_bench(monkeypatch)
    real = bench.bench

    def recording_anyway(**arguments):
        with modes._recording(bench, "on"):
            return real(**arguments)

    monkeypatch.setattr(bench, "bench", recording_anyway)
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    runs = modes.MINIMUM_HOOK_RUNS + 2 * modes.MINIMUM_PAIRS * 2
    assert (code, report["refused"]) == (
        REJECTED, [f"with recording switched off around it the bench made {runs} run(s) and refused nothing"]), report


def test_a_bench_that_refuses_recording_switched_off_without_naming_the_switch_is_refused(tmp_path, monkeypatch):
    """A refusal of an environment with recording switched off must name the switch: a bench
    that refuses it for another reason has not shown that it knows what it refuses."""
    bench = _stand_in_bench(monkeypatch)
    real = bench.bench

    def refuses_otherwise(**arguments):
        if os.environ.get(bench.OFF_ENV) == "off":
            raise ValueError("no target")
        return real(**arguments)

    monkeypatch.setattr(bench, "bench", refuses_otherwise)
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (
        REJECTED, ["the bench refused an environment with recording off as 'no target', and did not name the "
                   "switch"]), report
    assert report["switch"] == {"refused": True, "runs": 0, "switch": "AGENTCTL_TELEMETRY",
                                "diagnostic": "no target"}


@pytest.mark.parametrize("name", modes.INHERITED)
def test_a_switch_the_bench_would_inherit_is_refused_before_anything_is_measured(tmp_path, monkeypatch, name):
    """A switch that would change what a recording child does is refused before the bench is
    asked to run: what it would then time is not the recording."""
    bench = _stand_in_bench(monkeypatch)
    monkeypatch.setattr(bench, "bench", lambda **arguments: pytest.fail("the bench was asked to run"))
    monkeypatch.setenv(name, "1")
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["diagnostic"]) == (REJECTED, f"the bench would inherit {name}='1'"), report
    assert (report["inherited"], "measured" in report) == ({name: "1"}, False)


@pytest.mark.parametrize("argv, expected, diagnostic", [
    (["budget", "--offline"], MISSING, "unrecognized option value: --hook-runs is not given"),
    (_asking("--hook-runs", "500"), MISSING, "unrecognized option value: --hook-runs 500 is below the order's 1000"),
    (_asking("--pairs", "19"), MISSING, "unrecognized option value: --pairs 19 is below the order's 20"),
    (_asking("--hook-cpu-ms", "0"), MISSING, "unrecognized option value: --hook-cpu-ms 0 is no bound above zero"),
    (_asking("--command-cpu-ms", "0"), MISSING,
     "unrecognized option value: --command-cpu-ms 0 is no bound above zero"),
    (_asking("--lock-wait-ms", "0"), MISSING, "unrecognized option value: --lock-wait-ms 0 is no bound above zero"),
    ([word for word in BUDGET if word != "--offline"], MISSING,
     "missing input: live evidence for budget: " + modes.LIVE[0]),
], ids=["not-given", "hook-runs", "pairs", "hook-cpu-ms", "command-cpu-ms", "lock-wait-ms", "not-offline"])
def test_a_number_below_the_order_s_or_not_given_and_a_run_that_is_not_offline_are_no_measurement(
        tmp_path, monkeypatch, argv, expected, diagnostic):
    """No number of the command line has a default, none below the order's is accepted and the
    bench is asked to run only offline: each answers a missing input before any run."""
    bench = _stand_in_bench(monkeypatch)
    monkeypatch.setattr(bench, "bench", lambda **arguments: pytest.fail("the bench was asked to run"))
    code, report = _budget(tmp_path, monkeypatch, argv)
    assert (code, report["diagnostic"]) == (expected, diagnostic), report
    if diagnostic.startswith("missing input:"):
        assert report["missing_inputs"] == [{"obligation": modes.LIVE[0]}]
        # what the run could not take is a row of what the command owes
        assert ("budget", "live evidence", "the working profile", modes.LIVE[0]) in {
            (row["mode"], row["kind"], row["source"], row["obligation"]) for row in command.owed()}


FAILED = dict(HELD, failed=True)
DRAINED_WHILE_HELD = dict(HELD, inserted=1, deferred=False, drained=True)


@pytest.mark.parametrize("lock, change, refused", [
    ("spool_lock", {"own_clock": lambda own: [{**own[0], "left_waits_at_ms": 250.5}, *own[1:]]},
     "the spool lock held elsewhere with 0 ms passing before the first attempt: the interactive path gave "
     "up 250.500 ms into the call on its own clock, above the 250 ms bound"),
    ("spool_lock", {"own_clock": lambda own: [{**own[0], "deadline_ms": 400.0}, *own[1:]]},
     "the interactive path gives up waiting for a lock after 400 ms, above the 250 ms bound"),
    ("spool_lock", {"own_clock": lambda own: [*own[:2], {**own[2], "answer": dict(FAILED)}, *own[3:]]},
     "the spool lock held elsewhere on the product's own clock: the interactive path answered "
     f"{FAILED}, where nothing is applied and nothing fails"),
    ("spool_lock", {"held": lambda held: {**held, "answer": dict(FAILED)}},
     f"the spool lock held elsewhere: the interactive path answered {FAILED}, where nothing is applied and "
     "nothing fails"),
    ("spool_lock", {"held": lambda held: {**held, "answer": dict(DRAINED_WHILE_HELD)}},
     "the spool lock held elsewhere: the interactive path answered "
     f"{DRAINED_WHILE_HELD}, where nothing is applied and nothing fails"),
    ("spool_lock", {"held": lambda held: {**held, "wait_ms": 250.001}},
     "the spool lock held elsewhere: the interactive path waited 250.001 ms for the lock, above the 250 ms "
     "bound"),
    ("record_lock", {"held": lambda held: {**held, "busy": [[130.0, 249]]}},
     "the record lock held elsewhere: the interactive path asked SQLite to wait 249 ms 130.000 ms into the "
     "call, which ends after the 250 ms bound"),
    ("record_lock", {"released": lambda let_go: {**let_go, "wait_ms": 250.5}},
     "the record lock let go in time: the interactive path waited 250.5 ms for the lock, above the 250 ms bound"),
    ("spool_lock", {"after": lambda after: {**after, "answer": dict(HELD)}},
     "the spool lock let go after the call gave up: the interactive path answered "
     f"{HELD} on the next call, where the one line left for later is applied in full"),
    ("record_lock", {"released": lambda let_go: {**let_go, "answer": dict(APPLIED, failed=True)}},
     "the record lock let go: the interactive path answered "
     f"{dict(APPLIED, failed=True)}, where the one waiting line is applied in full or left for later and "
     "nothing fails"),
], ids=["gave-up-after-the-bound", "deadline-of-a-call-above-the-bound", "applied-on-own-clock",
        "failed-while-held", "drained-while-held", "waited-250.001-ms-while-held",
        "asked-sqlite-past-the-deadline", "waited-too-long-when-let-go", "line-not-applied-after-give-up",
        "failed-when-let-go"])
def test_a_lock_wait_outside_the_bound_is_refused(tmp_path, monkeypatch, lock, change, refused):
    """One reading of one lock is changed. The deadline a call runs under, the moment it gives
    up on the product's own clock, the wait it asks SQLite for and each wait in elapsed time,
    whether it ends in giving up or in getting the lock, must all stay within the bound and
    never go past it, by a thousandth of a millisecond too; a call with the lock held
    elsewhere must apply and fail nothing, a call with the lock free must apply the one line
    left for later in full, and a call whose lock is let go while it waits must apply the
    waiting line or leave it for later and fail nothing. The changed reading alone is refused."""
    _stand_in_bench(monkeypatch)
    _lock_reading(monkeypatch, **{lock: change})
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (REJECTED, [refused]), report


def test_a_wait_which_ends_exactly_at_the_bound_is_within_it(tmp_path, monkeypatch):
    """Nothing is added to the bound of 250 ms and nothing is taken from it. A wait is within
    it which ends at exactly 250 ms on the product's own clock, which lasts exactly 250 ms in
    elapsed time while the lock is held elsewhere and again while it is let go in time, and
    which asks SQLite for a wait ending exactly at the bound."""
    _stand_in_bench(monkeypatch)
    _lock_reading(
        monkeypatch,
        own_clock=lambda own: [{**call, "deadline_ms": 250.0, "left_waits_at_ms": 250.0} for call in own],
        held=lambda held: {**held, "deadline_ms": 250.0, "wait_ms": 250.0, "busy": [[1.0, 249]]},
        released=lambda let_go: {
            **let_go, "deadline_ms": 250.0, "wait_ms": 250.0, "let_go_at_ms": 249.0, "busy": [[1.0, 249]]})
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (PROVED, []), report


def test_a_product_with_a_deadline_longer_than_the_bound_is_refused_as_read(tmp_path, monkeypatch):
    """The interactive path must give up waiting for a lock within the bound of the command
    line. The readings of a product whose call runs under 390 ms are refused for that deadline,
    for giving up after the bound on its own clock, for the wait it asks SQLite for, which ends
    after the bound, and for its wait in elapsed time while the lock is held elsewhere. A lock
    let go in time is let go halfway through the time such a call gives up after."""
    _stand_in_bench(monkeypatch)
    _lock_reading(
        monkeypatch,
        own_clock=lambda own: [{**call, "deadline_ms": 390.0, "left_waits_at_ms": 390.0} for call in own],
        held=lambda held: {**held, "deadline_ms": 390.0, "wait_ms": 390.5, "busy": [[0.1, 389]]},
        released=lambda let_go: {**let_go, "deadline_ms": 390.0, "let_go_after_ms": 195.0, "let_go_at_ms": 195.2})
    own = ("the spool lock held elsewhere with {delay:g} ms passing before the first attempt: the interactive "
           "path gave up 390.000 ms into the call on its own clock, above the 250 ms bound")
    waited = "the {name} held elsewhere: the interactive path waited 390.5 ms for the lock, above the 250 ms bound"
    asked = ("the {name} held elsewhere: the interactive path asked SQLite to wait 389 ms 0.100 ms into the call, "
             "which ends after the 250 ms bound")
    names = [name for name, _, _ in modes.LOCK_WAITS]
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (REJECTED, [
        "the interactive path gives up waiting for a lock after 390 ms, above the 250 ms bound",
        *(own.format(delay=delay) for delay in modes.FIRST_ATTEMPT_MS), waited.format(name=names[0]),
        asked.format(name=names[0]), waited.format(name=names[1]), asked.format(name=names[1])]), report


def test_a_product_which_really_waits_longer_than_the_bound_is_refused_by_its_real_waits(
        tmp_path, monkeypatch):
    """The same refusal on the waits the product really makes: the product is given a deadline
    of 400 ms and its waits are measured on the run's private record. It is refused for the
    deadline read from its call, for giving up after the bound on its own clock, for its calls
    while a lock is held elsewhere, which last until that deadline, for the waits for the lock
    in them, which last longer than the bound, and for each wait it asks SQLite for, which ends
    after the bound. What it answers is as it must be, so no answer is refused."""
    from lib.telemetry import store

    _stand_in_bench(monkeypatch)
    monkeypatch.setattr(store, "DEADLINE_S", 0.4)
    code, report = _budget(tmp_path, monkeypatch)
    assert code == REJECTED, report
    waits = {wait["lock"]: wait for wait in report["lock_waits"]}
    gives_up_after_ms = (0.4 - store.WAKE_RESERVE_S) * 1000
    assert all(wait["held"]["deadline_ms"] == pytest.approx(gives_up_after_ms, abs=0.1)
               for wait in waits.values()), report["lock_waits"]
    assert all(wait["held"]["call_ms"] >= gives_up_after_ms - 0.5 for wait in waits.values()), report["lock_waits"]
    # A lock is let go in time in this run as well: halfway through the bound, the shorter of
    # the two, and the call takes it.
    assert all((wait["released"]["answer"], wait["released"]["let_go_after_ms"]) == (APPLIED, 125.0)
               for wait in waits.values()), report["lock_waits"]
    assert all(0 < wait["released"]["let_go_at_ms"] <= wait["released"]["deadline_ms"]
               for wait in waits.values()), report["lock_waits"]
    # Each wait the product asks SQLite for is the time left until its deadline, which is past
    # the bound, and so ends after the bound.
    asked = [(into_call, busy_ms) for wait in waits.values() for call in (wait["held"], wait["released"])
             for into_call, busy_ms in call["busy"]]
    for wait in waits.values():
        for call in (wait["held"], wait["released"]):
            _assert_asked_waits_are_the_time_left(call)
            assert all(into_call + busy_ms > 250 for into_call, busy_ms in call["busy"]), call
    assert asked
    # The refusal names the longest deadline read from any call; each was read as 350 ms within
    # a tenth of a millisecond.
    deadlines = [call["deadline_ms"] for wait in waits.values()
                 for call in (*wait["own_clock"], wait["held"], wait["released"])]
    assert all(gives_up_after_ms - 0.1 < deadline <= gives_up_after_ms + 0.1 for deadline in deadlines), deadlines
    expected = [f"the interactive path gives up waiting for a lock after {max(deadlines):g} "
                "ms, above the 250 ms bound"]
    expected += [f"the spool lock held elsewhere with {delay:g} ms passing before the first attempt: the "
                  "interactive path gave up 350.000 ms into the call on its own clock, above the 250 ms bound"
                  for delay in modes.FIRST_ATTEMPT_MS]
    for name, wait in waits.items():
        for case, key in (("held elsewhere", "held"), ("let go in time", "released")):
            call = wait[key]
            if call["wait_ms"] > 250:
                expected.append(f"the {name} {case}: the interactive path waited {call['wait_ms']:g} ms for the "
                                 "lock, above the 250 ms bound")
            expected += [f"the {name} {case}: the interactive path asked SQLite to wait {wait_ms:g} ms "
                         f"{into_call:.3f} ms into the call, which ends after the 250 ms bound"
                         for into_call, wait_ms in call["busy"]]
    assert report["refused"] == expected, report["refused"]


def test_the_record_s_lock_holder_closes_its_pipes_once_it_has_ended(tmp_path, monkeypatch):
    """The record's write lock is held by another process, which the mode talks to over two
    pipes. Once that process has ended the mode closes both: a pipe left open is closed when
    the holder is dropped, wherever in a run that is, and the warning of it fails whichever
    test runs there. A holder which held the lock closes them as the lock is let go, after the
    moment its transaction ended was read over them, and a holder which could not take the
    lock, because another one held it, closes them as it refuses."""
    import subprocess

    from lib import config_root

    _profile(tmp_path, monkeypatch)
    assert config_root.telemetry_db() == tmp_path / "profile" / "telemetry" / "telemetry.sqlite"
    made = []

    class Held(subprocess.Popen):
        def __init__(self, *arguments, **keywords):
            super().__init__(*arguments, **keywords)
            made.append(self)

    monkeypatch.setattr(modes.subprocess, "Popen", Held)
    holder = modes._LockHeld("telemetry:holder", spool=False)
    assert (len(made), made[0].poll()) == (1, None), "the other process holds the lock"
    assert [pipe.closed for pipe in (made[0].stdin, made[0].stdout)] == [False, False]
    with pytest.raises(acceptance.ContractError, match="another holder could not take the write lock"):
        modes._LockHeld("telemetry:holder", spool=False)
    assert len(made) == 2 and made[1].poll() is not None, "the second holder has ended"
    assert [pipe.closed for pipe in (made[1].stdin, made[1].stdout)] == [True, True], \
        "the pipes of the holder which could not take the lock"
    holder.let_go()
    holder.let_go()
    assert (made[0].returncode, type(holder.let_go_at)) == (0, float)
    assert [pipe.closed for pipe in (made[0].stdin, made[0].stdout)] == [True, True], \
        "the pipes of the holder which let the lock go"
    # The lock is let go: another holder takes it at once and ends the same way.
    later = modes._LockHeld("telemetry:holder", spool=False)
    later.let_go()
    assert (len(made), later.let_go_at is not None, made[2].returncode) == (3, True, 0)
    assert [pipe.closed for pipe in (made[2].stdin, made[2].stdout)] == [True, True]


@pytest.mark.parametrize("reading, gap", [
    ({"held": lambda held: {**held, "wait_ms": float("nan")}}, "a wait for the spool lock has no length"),
    ({"held": lambda held: {**held, "call_ms": None}},
     "the call with the spool lock held elsewhere has no length in elapsed time"),
    ({"released": lambda let_go: {**let_go, "call_ms": None}},
     "the call with the spool lock let go in time has no length in elapsed time"),
    ({"held": lambda held: {**held, "deadline_ms": None}},
     "the deadline of a call waiting for the spool lock was not read"),
    ({"own_clock": lambda own: []}, "the spool lock was not measured on the product's own clock"),
    ({"released": lambda let_go: {**let_go, "let_go_at_ms": None}},
     "the moment the spool lock was let go was not read"),
], ids=["wait-not-a-number", "call-with-the-lock-held-not-timed", "call-with-the-lock-let-go-not-timed",
        "deadline-not-read", "own-clock-not-measured", "let-go-not-read"])
def test_a_lock_wait_which_was_not_measured_is_missing_evidence(tmp_path, monkeypatch, reading, gap):
    """A wait the rule reads which has no measurement is not a wait within the bound. The run
    has a measurement of the bench and no complete evidence."""
    _stand_in_bench(monkeypatch)
    _lock_reading(monkeypatch, **{"spool_lock": reading})
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["diagnostic"]) == (MISSING, f"the lock waits could not be measured: {gap}"), report
    assert report["measured"]["ok"] is True and report["lock_waits"][0]["lock"] == "spool lock"


@pytest.mark.parametrize("failure, diagnostic", [
    (ValueError("no command then has a target"), "the bench refused to run: no command then has a target"),
    (KeyError("node"), "the bench could not be measured: KeyError: 'node'"),
])
def test_a_bench_that_cannot_run_or_crashes_is_missing_evidence(tmp_path, monkeypatch, failure, diagnostic):
    """A bench that refuses to run or crashes gave no report to read. That is missing evidence
    and not a measurement, whether it refused for a reason of its own or failed in its code."""
    bench = _stand_in_bench(monkeypatch)
    monkeypatch.setattr(bench, "registered_root", lambda off, base: (_ for _ in ()).throw(failure))
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["diagnostic"]) == (MISSING, diagnostic), report


def test_a_lock_wait_that_cannot_be_measured_is_missing_evidence(tmp_path, monkeypatch):
    """The waits of the interactive path are a part of what the order asks. A run that measured
    the bench and not them has a measurement and no complete evidence."""
    _stand_in_bench(monkeypatch)
    monkeypatch.setattr(modes, "_lock_waits", lambda lock_wait_ms: (_ for _ in ()).throw(OSError("no spool")))
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["diagnostic"]) == (MISSING, "the lock waits could not be measured: OSError: no spool")
    assert report["measured"]["ok"] is True


@pytest.mark.parametrize("let_go_at_ms, expected, answer, text", [
    (200.0, PROVED, APPLIED, ""),
    (199.9, MISSING, HELD, "the spool lock was let go by 199.900 ms into the call, before the 200 ms the "
                           "interactive path gives up after, and the call still did not take it: a lock let go "
                           "early enough for the call to take it was not measured"),
    (200.001, MISSING, HELD, "the spool lock was let go 200.001 ms into the call at the latest, later than the 200 ms "
                            "the interactive path gives up after: a lock let go in time was not measured"),
    (200.001, MISSING, APPLIED, "the spool lock was let go 200.001 ms into the call at the latest, later than the 200 "
                                "ms the interactive path gives up after: a lock let go in time was not measured"),
    (100.3, MISSING, HELD, "the spool lock was let go by 100.300 ms into the call, before the 200 ms the "
                           "interactive path gives up after, and the call still did not take it: a lock let go "
                           "early enough for the call to take it was not measured"),
    (100.3, REJECTED, FAILED, ""),
], ids=["let-go-on-the-deadline-and-taken", "let-go-in-time-and-not-taken", "let-go-after-the-deadline",
        "let-go-after-the-deadline-and-taken", "let-go-early-and-left-for-later", "let-go-in-time-and-failed"])
def test_a_lock_let_go_only_after_the_product_gives_up_is_no_control_of_one_let_go_in_time(
        tmp_path, monkeypatch, let_go_at_ms, expected, answer, text):
    """A lock let go in time is one let go by the time the product gives up after, and then
    taken by the call. Let go a thousandth of a millisecond later, the reading says nothing
    about a lock let go in time, whether the call took it or left its line for later: that is
    no measurement of one, and the run has no complete evidence. Let go by that time and still
    not taken, it does not tell a lock let go too late for the call to see it from a call which
    does not take one: that is missing evidence as well, and the answer of a line left for
    later is not refused on top of it. A call which fails with its lock let go is refused."""
    _stand_in_bench(monkeypatch)
    _lock_reading(monkeypatch, spool_lock={"released": lambda let_go: {
        **let_go, "let_go_at_ms": let_go_at_ms, "answer": dict(answer)}})
    code, report = _budget(tmp_path, monkeypatch)
    if expected == MISSING:
        assert (code, report["diagnostic"]) == (MISSING, f"the lock waits could not be measured: {text}"), report
    elif expected == REJECTED:
        assert (code, report["refused"]) == (
            REJECTED, [f"the spool lock let go: the interactive path answered {FAILED}, where the one waiting line "
                       "is applied in full or left for later and nothing fails"]), report
    else:
        assert (code, report["refused"], report["diagnostic"]) == (PROVED, [], None), report


def test_a_refusal_read_from_a_measurement_is_not_hidden_by_a_reading_which_is_missing(
        tmp_path, monkeypatch):
    """One wait measured as longer than the bound is refused, though another reading was not
    taken: the refusal is read from what was measured, and the reading which is missing is
    named with it. Only where nothing measured was refused does the missing reading leave the
    evidence incomplete."""
    _stand_in_bench(monkeypatch)
    waited = ("the spool lock held elsewhere: the interactive path waited 250.001 ms for the lock, above the "
              "250 ms bound")
    _lock_reading(monkeypatch, spool_lock={"held": lambda held: {**held, "wait_ms": 250.001}},
                  record_lock={"released": lambda let_go: {**let_go, "let_go_at_ms": None}})
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"], report["diagnostic"]) == (REJECTED, [waited], waited), report
    assert report["unmeasured"] == ["the moment the record lock was let go was not read"], report


def test_what_the_bench_measured_is_refused_though_the_lock_waits_could_not_be_measured(
        tmp_path, monkeypatch):
    """The bench measured a cost above the bound and the lock waits could not be measured at
    all. The cost measured is refused: that the waits were not measured takes nothing from it."""
    _stand_in_bench(monkeypatch, hook=lambda call: (21.0, 30.0))
    monkeypatch.setattr(modes, "_lock_waits", lambda lock_wait_ms: (_ for _ in ()).throw(OSError("no spool")))
    refused = ["the hook emission's p95 is 21.0 ms of CPU, above the 20 ms bound"]
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"], report["diagnostic"]) == (REJECTED, refused, refused[0]), report
    assert report["lock_waits"] == []


def test_an_emitter_that_appends_no_line_for_a_lock_control_is_missing_evidence(tmp_path, monkeypatch):
    """Each lock control of the interactive path needs one waiting line. An emitter that appends
    none leaves the control unmeasured."""
    _stand_in_bench(monkeypatch)
    monkeypatch.setattr(live, "emit_event", lambda *arguments: None)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["diagnostic"]) == (
        MISSING, "the emitter appended no line for the spool lock control to the run's private spool"), report


def _one_line(call: int):
    """What the bench's fresh interpreter appends for one hook emission."""
    return live.emit_event(modes.HOOK_SESSION, "decision", modes.HOOK_SOURCE, {"bench": True})


def _first_line_again(call: int):
    """The first line of the bench's hook session in the run's private spool, appended once more
    in place of the emission of one call."""
    if call != 500:
        return _one_line(call)
    stream = emit.spool_path(modes.HOOK_SESSION)
    with open(stream, "rb") as handle:
        first = next(line for line in handle.read().split(b"\n") if line.strip())
    with open(stream, "ab") as handle:
        handle.write(b"\n" + first + b"\n")
    return None


@pytest.mark.parametrize("emitter, refused", [
    (lambda call: None if call == 500 else _one_line(call), NO_LINE),
    (lambda call: live.emit_event(modes.HOOK_SESSION, "note", modes.HOOK_SOURCE, {"bench": True})
     if call == 500 else _one_line(call), NO_LINE),
    (lambda call: [_one_line(call) for _ in range(2)] if call == 500 else _one_line(call), NO_LINE),
    (_first_line_again, "1 line(s) the hook emissions appended carry the event id of an earlier line; the first is "
                        "emission 500"),
], ids=["no-line", "line-of-another-kind", "two-lines", "line-left-earlier"])
def test_one_hook_emission_that_left_no_line_of_its_own_is_refused(tmp_path, monkeypatch, emitter, refused):
    """Each hook emission the bench made must leave one line of its own in the run's private
    spool. One that left none, one of another kind or two, or a line an earlier emission already
    left, is refused though its time reads like the others': a percentile alone would let it
    disappear among them."""
    _lock_reading(monkeypatch)
    _stand_in_bench(monkeypatch, emitter=emitter)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (REJECTED, [refused]), report


def test_a_hook_child_that_failed_is_refused_though_it_printed_a_time(tmp_path, monkeypatch):
    """The bench's own reading of a fresh interpreter is asked for one emission with a program
    that prints a time and then fails. What it printed is no time of an emission: the reading
    here refuses that emission instead of letting it disappear among the others."""
    bench = acceptance.load_script("telemetry-bench")
    real = bench.hook_run
    _stand_in_bench(monkeypatch, hook=lambda call: real(dict(os.environ)) if call == 7 else (2.0, 3.0))
    monkeypatch.setattr(bench, "EMIT_SNIPPET", "print('%r'); import sys; sys.exit(2)")
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (
        REJECTED, ["1 of the 1000 hook emission(s) the bench made gave no time; the first is emission 7"]), report


def test_a_hook_emission_whose_time_is_not_a_finite_number_is_refused(tmp_path, monkeypatch):
    """A hook emission that answered a time which is no finite number is refused as one that
    gave no time. A percentile over such a sample would read the bound as kept where nothing
    was measured."""
    _lock_reading(monkeypatch)
    _stand_in_bench(monkeypatch, hook=lambda call: (float("inf"), 3.0) if call == 500 else (2.0, 3.0))
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (
        REJECTED, ["1 of the 1000 hook emission(s) the bench made gave no time; the first is emission 500"]), report


def test_a_command_the_order_asks_for_that_the_bench_did_not_run_is_refused(tmp_path, monkeypatch):
    """The commands the bench must time are named in the mode and not read from the bench's own
    sequence. A bench whose sequence lost one of them is refused for that command alone: read
    against its own run and report, it would pass with the command missing."""
    bench = _stand_in_bench(monkeypatch)
    real = bench.bench
    monkeypatch.setattr(bench, "bench",
                        lambda **arguments: real(**{**arguments, "sequence": bench.SEQUENCE[1:]}))
    _lock_reading(monkeypatch)
    code, report = _budget(tmp_path, monkeypatch)
    assert (code, report["refused"]) == (
        REJECTED, [f"the bench did not run '{STATUS}', which the order asks it to time"]), report
    assert list(report["controls"]) == [CLASSIFY]
