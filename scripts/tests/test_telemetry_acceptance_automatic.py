"""The `automatic` mode of the acceptance command. The flags it shares with `contracts` reach the
same contract families in an isolated profile; the control of the profile's one archive owner is
pending until the delivery holds its product path, and a pending control answers 2 where a result
would be read, never 0 or 1; a proof is a proof of the candidate only when the delivery tree is
identified by its commit."""
from __future__ import annotations

import json
import os
import subprocess
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_telemetry_acceptance import (
    _AN_ENTRY, _bytes, _escape, _parse, _profile, _prove, _refuse, _reject, command)
from lib.telemetry import acceptance, acceptance_automatic as automatic

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
OWNED = ["--isolate", "--require-singleton", "--preserve-meter"]
DEADLINE = ["--deadline-scope", "sessions-and-explicit-tasks", "--meter-deadline-s", "600"]
IDENTIFIED = {"head": "1" * 40, "tree": "2" * 40, "identified": True, "changes": []}
TRACKED = "a tracked path differs from the commit:  M scripts/unit.py"
PENDING = ("missing evidence: archive-owner: family archive-owner entry 'lib.telemetry.automatic.deliver' "
           "cannot be resolved")


def _live(name: str) -> object:
    """A stand-in family of one flag the mode's row carries, owing live evidence."""
    return acceptance.Family(name, ("task_epoch",), _prove, _refuse, ("kept-fault",),
                             (f"the live evidence of {name}",), (_AN_ENTRY,))


def _run(argv: list, families: "list | None" = None, candidate: dict = IDENTIFIED,
         readings: "list | None" = None) -> "tuple[int, dict]":
    """One run of the mode. With `families` the mode runs those stand-in families in place of the
    command's; the candidate is read as `candidate` names it, so the test's own tree is not, or
    as each reading of `readings` names it, one before the run and one after it. What the run
    substituted is put back when the run is over."""
    patch = pytest.MonkeyPatch()
    try:
        if families is not None:
            patch.setitem(command.ADAPTERS, "automatic",
                          partial(automatic.automatic, families=families))
        left = list(readings or [candidate, candidate])

        def reading(tree=None):
            return left.pop(0) if len(left) > 1 else left[0]

        patch.setattr(automatic, "candidate_tree", reading)
        return command.run(_parse(["automatic", *argv]))
    finally:
        patch.undo()


def _refusing_owner(monkeypatch):
    """The owner's control with a path of its own that refuses its fault, as the delivery will
    hold it: reached through an entry the run can reach."""
    monkeypatch.setattr(automatic.OWNER, "entries", (_AN_ENTRY,))
    monkeypatch.setattr(automatic.OWNER, "positive", _prove)
    monkeypatch.setattr(automatic.OWNER, "negative", _refuse)


# --- the owner's control is pending until its product path is delivered --------------------

def test_the_owner_s_control_is_pending_while_the_delivery_holds_no_path_for_it():
    """The three switches ask the owner's control. A delivery without the product functions that
    control goes through has no verdict to give: the run answers 2 and names what it lacks."""
    code, report = _run([*OWNED, "--offline", *DEADLINE], families=[])
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"].startswith(PENDING)
    assert [(family["family"], family["kind"]) for family in report["families"]] == [("archive-owner",
                                                                                     "missing")]
    assert [reason.split("'")[1] for reason in report["owner"]["unreached"]] == list(automatic.ENTRIES)
    assert report["owner"]["switches"] == {"isolate": True, "preserve_meter": True,
                                           "require_singleton": True}
    assert (report["live_evidence"], report["acceptance"]) == ([automatic.LIVE[0]], "r49h")
    code, report = _run([*OWNED, "--offline", *DEADLINE])
    assert code == MISSING and report["diagnostic"].startswith(PENDING)
    assert [(family["family"], family["kind"]) for family in report["families"]
            if family["kind"] != "proved"] == [("archive-owner", "missing")]


def test_the_order_s_negative_control_answers_2_while_the_owner_is_absent():
    """A fault that could not be run was not refused, and it was not admitted either: the second
    owner of the order's negative control answers 2 until the control has a path, never 0 or 1."""
    code, report = _run([*OWNED, "--offline", *DEADLINE, "--fault",
                                               "overlapping-writers"])
    assert code == MISSING and report["fault"] == "overlapping-writers"
    assert "escaped" not in report["diagnostic"]
    assert report["diagnostic"].startswith(PENDING)


def test_the_fault_matrix_names_the_owner_s_fault_as_unreachable_not_as_refused():
    """In the fault matrix a fault that could not run is a row with no verdict to give: it is
    neither refused nor an escaped fault. Another family's fault is run beside the owner's
    control in the same matrix, and that run gives no verdict either while the control has no
    path. A run that does not ask for the control holds no row of the control's fault."""
    code, report = _run([*OWNED, "--offline", "--task-epoch", *DEADLINE,
                        "--fault-matrix"], families=[_live("kept")])
    assert code == MISSING and report["ok"] is False
    assert {fault: row["exit"] for fault, row in report["faults"].items()} == {
        "kept-fault": MISSING, "overlapping-writers": MISSING}
    assert report["not_run"] == ["kept-fault", "overlapping-writers"] and report["escaped"] == []
    assert report["families_without_entry"] == ["archive-owner"]
    assert report["diagnostic"] == ("enabled families that name no product entry point or no fault: "
                                   "['archive-owner']")
    code, report = _run(["--offline", "--task-epoch", *DEADLINE, "--fault-matrix"],
                        families=[_live("kept")])
    assert (code, list(report["faults"])) == (PROVED, ["kept-fault"])


def test_a_control_whose_product_path_is_held_that_names_no_path_is_still_no_verdict(monkeypatch):
    """The product functions named are held, and the control still names no path of its own: the
    family is declared, not delivered. Neither mode of it gives a verdict."""
    resolve = acceptance.resolve
    monkeypatch.setattr(acceptance, "resolve",
                        lambda entry: (SimpleNamespace(deliver=_prove, status=_prove),
                                       entry.rsplit(".")[-1]) if entry in automatic.ENTRIES else resolve(entry))
    assert automatic.unreached() == []
    code, report = _run([*OWNED, "--offline", *DEADLINE], families=[])
    assert (code, report["diagnostic"]) == (MISSING, "missing evidence: archive-owner: family "
                                                    "archive-owner names no positive path")
    code, report = _run([*OWNED, "--offline", *DEADLINE, "--fault", "overlapping-writers"], families=[])
    assert (code, report["diagnostic"]) == (MISSING, "missing evidence: archive-owner: family "
                                                    "archive-owner declares fault "
                                                    "'overlapping-writers' but no path")
    code, report = _run([*OWNED, "--offline", "--task-epoch", *DEADLINE, "--fault-matrix"],
                        families=[_live("kept")])
    assert {fault: row["exit"] for fault, row in report["faults"].items()} == {
        "kept-fault": MISSING, "overlapping-writers": MISSING}
    assert (report["not_run"], report["escaped"], report["families_without_entry"]) == (
        ["kept-fault", "overlapping-writers"], [], [])
    assert report["diagnostic"] == "faults that gave no verdict: ['kept-fault', 'overlapping-writers']"


def test_an_attempt_on_the_working_telemetry_fails_the_run_as_a_whole(monkeypatch, tmp_path):
    """The families and the owner's control run inside the offline guard. A family that tries to
    write where the working profile writes is refused as it tries, and what it would have proved
    does not become the run's result."""
    working = _profile(tmp_path, monkeypatch)
    before = _bytes(working)

    def appending(spec):
        with (working / "spool" / "unknown.jsonl").open("a") as out:
            out.write("{}\n")
        return {"ok": True}

    kept = acceptance.Family("kept", ("task_epoch",), appending, None, (), (), (_AN_ENTRY,))
    code, report = _run(["--offline", "--task-epoch", *DEADLINE], families=[kept])
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"].startswith("production paths the run tried to write; each attempt "
                                           "was refused")
    assert _bytes(working) == before
    # A refused run still names the tree it read and the owner it asked for.
    assert (report["candidate"], report["command"]) == (IDENTIFIED, "automatic")
    assert list(report["owner"]) == ["switches", "unreached"]
    # The mode answers the refusal itself, reading the real tree: it is not left to the command
    # around it to answer.
    code, own = automatic.automatic(_parse(["automatic", "--offline", "--task-epoch", *DEADLINE]), [kept])
    assert (code, own["diagnostic"], own["candidate"]) == (MISSING, report["diagnostic"],
                                                           automatic.candidate_tree())


# --- the options -----------------------------------------------------------------------------

@pytest.mark.parametrize("argv, refused", [
    (["--require-counter-deltas"], "missing input: --meter-deadline-s is not given"),
    (["--meter-deadline-s", "0"],
     "unrecognized option value: --meter-deadline-s 0 is no positive number of seconds"),
    (["--meter-deadline-s", "-5"],
     "unrecognized option value: --meter-deadline-s -5 is no positive number of seconds"),
])
def test_a_meter_deadline_that_is_no_ask_runs_no_family(argv, refused):
    """The meter deadline is an input here and has no default: a run whose command line names
    none, or a number that is no duration, judges nothing and says what it lacks."""
    code, report = _run(["--offline", *argv])
    assert code == MISSING and report["refused"] == [refused]
    assert report["diagnostic"] == refused and "families" not in report
    assert "candidate" not in report


@pytest.mark.parametrize("fault", ["unknown-field-state", "no-such-fault"])
def test_a_fault_no_enabled_family_owns_is_unknown(fault):
    """The owner's control and the families the mode can enable own the faults the mode knows:
    a fault of a family the run does not enable is unknown here, and known once it is asked
    for."""
    code, report = _run(["--offline", "--task-epoch", *DEADLINE, "--fault", fault],
                        families=[_live("kept")])
    assert (code, report["diagnostic"]) == (MISSING, "unknown fault " + repr(fault) +
                                            "; known: ['kept-fault']")
    code, report = _run(["--offline", "--task-epoch", *OWNED, *DEADLINE, "--fault", fault],
                        families=[_live("kept")])
    assert (code, report["diagnostic"]) == (
        MISSING, "unknown fault " + repr(fault) + "; known: ['kept-fault', 'overlapping-writers']")


def test_a_run_that_enables_no_family_is_no_success():
    code, report = _run(["--offline", *DEADLINE], families=[])
    assert code == MISSING and report["diagnostic"] == "no contract family is enabled"
    assert report["candidate"] == IDENTIFIED


# --- the contract families and the live evidence ---------------------------------------------

def test_the_flags_shared_with_contracts_reach_the_same_families_in_an_isolated_profile(monkeypatch):
    """A family is enabled by the flag it shares with `contracts` and reads the scope and the
    deadline as they were given, with none of the owner's switches. It runs inside the offline
    guard: the record resolves to the private profile of the run."""
    seen = []

    def positive(spec):
        seen.append((spec, os.environ["AGENTCTL_TELEMETRY_DB"]))
        return {"ok": True}

    kept = acceptance.Family("kept", ("task_epoch",), positive, _refuse, ("kept-fault",), (), (_AN_ENTRY,))
    code, report = _run(["--offline", "--task-epoch", "--conserve-versions", *DEADLINE],
                        families=[kept])
    assert code == PROVED and report["ok"] is True and "candidate" in report
    spec, record = seen[0]
    assert (spec.offline, spec.task_epoch, spec.conserve_versions) == (True, True, True)
    assert (spec.deadline_scope, spec.meter_deadline_s) == ("sessions-and-explicit-tasks", 600)
    assert (spec.isolate, spec.require_singleton, spec.preserve_meter) == (False, False, False)
    assert (spec.fault, spec.fault_matrix) == (None, False)
    assert isinstance(spec.root, Path) and "telemetry-acceptance-profile-" in record
    # the owner is asked by its own switches alone
    assert [family["family"] for family in report["families"]] == ["kept"]


def test_what_a_family_finds_is_the_mode_s_verdict(monkeypatch):
    code, report = _run(["--offline", "--task-epoch", *DEADLINE],
                        families=[acceptance.Family("kept", ("task_epoch",), _reject, _refuse,
                                                     ("kept-fault",), (), (_AN_ENTRY,))])
    assert code == REJECTED and report["diagnostic"] == "the product left the contract"


def test_the_live_evidence_of_the_enabled_families_is_owed_unless_the_run_is_offline(monkeypatch):
    """Without `--offline` the live evidence each enabled family owes is a missing input, the
    owner's control's included; with it the obligations are reported and not required."""
    owed = [{"family": "kept", "obligation": "the live evidence of kept"},
            {"family": "archive-owner", "obligation": automatic.LIVE[0]}]
    code, report = _run(["--task-epoch", *DEADLINE], families=[_live("kept")])
    assert code == MISSING and report["missing_inputs"] == owed[:1]
    assert report["diagnostic"] == "missing input: live evidence for kept: the live evidence of kept"
    code, report = _run(["--task-epoch", *OWNED, *DEADLINE], families=[_live("kept")])
    assert code == MISSING and report["missing_inputs"] == owed
    assert report["diagnostic"] == "missing input: live evidence for kept: the live evidence of kept"
    # what the run could not take is what the mode's rows of owed evidence name
    assert {("automatic", "live evidence", item["family"], item["obligation"]) for item in owed[1:]} <= {
        (row["mode"], row["kind"], row["source"], row["obligation"]) for row in command.owed()}
    code, report = _run(["--offline", "--task-epoch", *OWNED, *DEADLINE],
                        families=[_live("kept")])
    assert code == MISSING and "missing_inputs" not in report
    assert report["live_evidence"] == sorted(obligation["obligation"] for obligation in owed)


def test_a_family_of_the_command_runs_as_contracts_runs_it():
    """On the command's own families: the metering family without its scope is the same missing
    input it is under `contracts`, and the report carries the command's reading of the tree."""
    code, report = _run(["--offline", "--require-counter-deltas", "--meter-deadline-s",
                                               "600"])
    assert code == MISSING
    assert report["diagnostic"] == ("missing evidence: metering: positive: missing input: "
                                    "--deadline-scope names the waiters the meter deadline covers")
    candidate = report["candidate"]
    assert set(candidate) == {"head", "tree", "identified", "changes"}
    assert candidate["identified"] == (not candidate["changes"])
    for name in ("head", "tree"):
        assert candidate[name] is None or len(candidate[name]) == 40


def test_the_report_is_json_on_stdout(capsys):
    assert command.main(["automatic", "--offline"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert (report["command"], report["acceptance"]) == ("automatic", "r49h")
    assert report["diagnostic"] == "missing input: --meter-deadline-s is not given"


# --- what the mode owes ----------------------------------------------------------------------

def test_what_the_mode_owes_is_its_live_evidence_and_each_product_function_it_lacks():
    """The mode owes the live evidence of every family it can enable, its owner's control's
    included, and each product function the control names that the delivery does not hold."""
    rows = automatic.owed([_live("kept")])
    assert rows == [{"mode": "automatic", "kind": "live evidence", "source": "kept",
                     "obligation": "the live evidence of kept"},
                    {"mode": "automatic", "kind": "live evidence", "source": "archive-owner",
                     "obligation": automatic.LIVE[0]}] + [
        {"mode": "automatic", "kind": "product entry", "source": "archive-owner", "obligation": reason}
        for reason in automatic.unreached()]
    assert [row["obligation"].split("'")[1] for row in rows[2:]] == list(automatic.ENTRIES)
    assert automatic.owed([])[0]["source"] == "archive-owner"


# --- the candidate ---------------------------------------------------------------------------

UNIDENTIFIED = {**IDENTIFIED, "identified": False, "changes": [TRACKED]}
MOVED = {"head": "3" * 40, "tree": "4" * 40, "identified": True, "changes": []}
REFUSED = "overlapping-writers: refused as the order requires"
FAULT = [*OWNED, "--offline", *DEADLINE, "--fault", "overlapping-writers"]


def test_a_proof_on_a_tree_that_is_not_identified_is_missing_evidence(monkeypatch):
    """The proof was read on files that are not the commit's: about the candidate it is no
    evidence, and the first way the tree differs is named."""
    code, report = _run(["--offline", "--task-epoch", *DEADLINE], families=[_live("kept")],
                        candidate=UNIDENTIFIED)
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == f"the candidate is not identified by its tree: {TRACKED}"
    assert (report["candidate"], report["found"]) == (UNIDENTIFIED, {"exit": PROVED, "diagnostic": None})


def test_a_refusal_of_the_fault_on_a_tree_that_is_not_identified_is_no_negative_control(monkeypatch):
    """The order's negative control is the refusal of the second owner's fault. On files that are
    not the candidate's that refusal says nothing about the candidate: the run answers 2, names
    the fault and the tree, and keeps the refusal it read under `found`. On the candidate's own
    tree the refusal stands as the control's expected answer, with its own diagnostic."""
    _refusing_owner(monkeypatch)
    code, report = _run(FAULT, candidate=UNIDENTIFIED)
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == ("the fault 'overlapping-writers' was refused on a tree that is not "
                                    "the candidate's, so the refusal is no evidence about the "
                                    f"candidate: {TRACKED}")
    assert (report["found"], report["candidate"]) == (
        {"exit": REJECTED, "diagnostic": REFUSED}, UNIDENTIFIED)
    code, report = _run(FAULT)
    assert (code, report["ok"], report["diagnostic"]) == (REJECTED, False, REFUSED)
    assert "found" not in report


@pytest.mark.parametrize("order", [(["--fault-matrix"], ["--fault", "overlapping-writers"]),
                                   (["--fault", "overlapping-writers"], ["--fault-matrix"])])
def test_the_order_s_negative_control_line_is_one_run_held_to_its_fault(monkeypatch, order):
    """The order's negative control is its positive command line, which runs the fault matrix,
    with the fault added. One command line takes both, in either order: the matrix runs whole
    and is reported whole, and on a completed stand the exit is that of the named fault's row.
    The refusal is a statement about the candidate alone, as it is on the line without the
    matrix."""
    _refusing_owner(monkeypatch)
    first, second = order
    base = [*OWNED, "--offline", "--task-epoch", *DEADLINE]
    matrix, line = [*base, "--fault-matrix"], [*base, *first, *second]
    code, report = _run(line, families=[_live("kept")])
    assert (code, report["ok"], report["held_to"]) == (REJECTED, False, "overlapping-writers")
    assert sorted(report["faults"]) == ["kept-fault", "overlapping-writers"]
    assert (report["escaped"], report["not_run"], report["diagnostic"]) == ([], [], REFUSED)
    assert report["faults"]["kept-fault"]["exit"] == REJECTED
    code, report = _run(line, families=[_live("kept")], candidate=UNIDENTIFIED)
    assert code == MISSING and report["ok"] is False
    assert (report["found"], report["candidate"]) == (
        {"exit": REJECTED, "diagnostic": REFUSED}, UNIDENTIFIED)
    assert report["diagnostic"] == ("the fault 'overlapping-writers' was refused on a tree that "
                                    "is not the candidate's, so the refusal is no evidence about "
                                    f"the candidate: {TRACKED}")
    # The positive line of the order, without the fault, exits with the whole of the matrix.
    code, report = _run(matrix, families=[_live("kept")])
    assert (code, report["ok"], report["diagnostic"]) == (PROVED, True, None)
    assert "held_to" not in report
    # A fault the matrix does not own gives no exit 1.
    code, report = _run([*matrix, "--fault", "no-such-fault"], families=[_live("kept")])
    assert (code, report["held_to"], report["diagnostic"]) == (
        MISSING, "no-such-fault",
        "unknown fault 'no-such-fault'; known: ['kept-fault', 'overlapping-writers']")


@pytest.mark.parametrize("order", [(["--fault-matrix"], ["--fault", "overlapping-writers"]),
                                   (["--fault", "overlapping-writers"], ["--fault-matrix"])])
def test_the_negative_control_line_answers_2_on_a_stand_that_is_not_completed(monkeypatch, order):
    """The second owner is refused while something else on the same stand is wrong: the other
    family's fault could not start, or was not detected, or that family's own positive check
    fails, or the owner's own positive check fails, with another family on the stand and
    without one. The refusal is then no control of the candidate: the line answers 2 and names
    what the stand lacks, in either order of the two options. The owner's own fault escaping,
    with all else well, is the one answer of 0; with another fault not refused it answers 2."""
    _refusing_owner(monkeypatch)
    first, second = order
    line = [*OWNED, "--offline", "--task-epoch", *DEADLINE, *first, *second]

    def cannot_start(spec, fault):
        raise acceptance.ContractError("the private fixture could not be made")

    kept = ("task_epoch",)
    kept_cannot = acceptance.Family("kept", kept, _prove, cannot_start, ("kept-fault",), (), (_AN_ENTRY,))
    kept_missed = acceptance.Family("kept", kept, _prove, _escape, ("kept-fault",), (), (_AN_ENTRY,))
    stands = (
        # The other family's fault could not start.
        (kept_cannot,
         "faults that gave no verdict: ['kept-fault']", REJECTED),
        # The other family's fault was not detected.
        (kept_missed,
         "faults escaped detection beside the fault held to: ['kept-fault']", REJECTED),
        # The other family's own positive check fails.
        (acceptance.Family("kept", kept, _reject, _refuse, ("kept-fault",), (), (_AN_ENTRY,)),
         "faults that gave no verdict: ['overlapping-writers']", MISSING),
    )
    for family, why, own_row in stands:
        code, report = _run(line, families=[family])
        assert (code, report["ok"], report["held_to"]) == (MISSING, False, "overlapping-writers")
        assert (report["diagnostic"], report["faults"]["overlapping-writers"]["exit"]) == (why, own_row)
        assert "found" not in report
    # The owner's own positive check fails. With another family on the stand its rows gave no
    # verdict; with the owner alone on the stand the row of its fault ran its negative check
    # alone, and that is no control either.
    monkeypatch.setattr(automatic.OWNER, "positive", _reject)
    for families, why in (([_live("kept")], "faults that gave no verdict: ['kept-fault']"),
                           ([], "the positive control of archive-owner did not prove: "
                                "the product left the contract")):
        code, report = _run(line, families=families)
        assert (code, report["ok"], report["held_to"]) == (MISSING, False, "overlapping-writers")
        assert report["diagnostic"] == why
        assert "found" not in report
    # The owner's fault escaped while another fault could not start, or escaped too: not the one
    # case of 0.
    monkeypatch.setattr(automatic.OWNER, "positive", _prove)
    monkeypatch.setattr(automatic.OWNER, "negative", _escape)
    for family, why in ((kept_cannot, "faults that gave no verdict: ['kept-fault']"),
                        (kept_missed, "faults escaped detection beside the fault held to: ['kept-fault']")):
        code, report = _run(line, families=[family])
        assert (code, report["ok"], report["held_to"]) == (MISSING, False, "overlapping-writers")
        assert (report["diagnostic"], report["faults"]["overlapping-writers"]["exit"]) == (why, PROVED)
    # All else is well: the owner's fault escaping is the one answer of 0.
    code, report = _run(line, families=[_live("kept")])
    assert (code, report["ok"], report["held_to"]) == (PROVED, True, "overlapping-writers")
    assert report["diagnostic"] == "fault 'overlapping-writers' escaped detection in archive-owner"


def test_a_refusal_of_another_run_on_a_tree_that_is_not_identified_is_withdrawn_too(monkeypatch):
    """A proof is not the only verdict: a refusal a run gives on files that are not the
    candidate's is no statement about the candidate either, and what it found is kept."""
    code, report = _run(["--offline", "--task-epoch", *DEADLINE],
                        families=[acceptance.Family("kept", ("task_epoch",), _reject, None, (), (),
                                                     (_AN_ENTRY,))], candidate=UNIDENTIFIED)
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == f"the candidate is not identified by its tree: {TRACKED}"
    assert report["found"] == {"exit": REJECTED, "diagnostic": "the product left the contract"}


@pytest.mark.parametrize("before, after, how", [
    (IDENTIFIED, MOVED, f"its head read {'1' * 40} before the run and {'3' * 40} after it"),
    (MOVED, IDENTIFIED, f"its head read {'3' * 40} before the run and {'1' * 40} after it"),
    (IDENTIFIED, UNIDENTIFIED, f"a difference was read after the run and not before it: {TRACKED}"),
    (UNIDENTIFIED, IDENTIFIED, f"a difference was read before the run and not after it: {TRACKED}"),
], ids=["commit-landed", "commit-replaced", "difference-appeared", "difference-went-away"])
def test_a_tree_that_moved_while_the_run_read_it_leaves_no_verdict(monkeypatch, before, after, how):
    """The tree is read before and after the run. One that moved meanwhile was no single candidate
    while the files were read: what the run found is kept under `found` and answers 2."""
    _refusing_owner(monkeypatch)
    code, report = _run(FAULT, families=[_live("kept")], readings=[before, after])
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == f"the delivery tree changed during the run: {how}"
    assert (report["found"], report["candidate"]) == (
        {"exit": REJECTED, "diagnostic": REFUSED}, after)
    code, report = _run([*OWNED, "--offline", *DEADLINE], families=[_live("kept")],
                        readings=[before, after])
    assert code == MISSING and report["found"] == {"exit": PROVED, "diagnostic": None}
    assert report["diagnostic"] == f"the delivery tree changed during the run: {how}"


def test_the_same_differences_read_in_another_order_are_no_move(monkeypatch):
    """Two readings that name the same ways the tree differs, in another order, read one and the
    same tree: the order is no change, and the run's answer is about that tree as it read it."""
    second = "an untracked path under scripts/: scripts/lib/loose.py"
    first_read = {**UNIDENTIFIED, "changes": [TRACKED, second]}
    second_read = {**UNIDENTIFIED, "changes": [second, TRACKED]}
    code, report = _run(["--offline", "--task-epoch", *DEADLINE], families=[_live("kept")],
                        readings=[first_read, second_read])
    assert code == MISSING and report["candidate"] == second_read
    assert report["diagnostic"] == f"the candidate is not identified by its tree: {second}"


def test_a_missing_evidence_on_a_tree_that_is_not_identified_keeps_its_own_diagnostic(monkeypatch):
    """A run that found no evidence says what it lacks; the tree it read is in the report beside
    that, and the answer stays 2."""
    code, report = _run([*OWNED, "--offline", *DEADLINE], candidate=UNIDENTIFIED)
    assert code == MISSING and report["candidate"] == UNIDENTIFIED
    assert report["diagnostic"].startswith(PENDING) and "found" not in report


def _git(root: Path, *words: str) -> str:
    """One command of git in a repository of the test's own, read with no configuration of this
    machine and no repository named by the environment."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=acceptance test", "-c",
                           "user.email=acceptance@example.invalid", *words],
                          capture_output=True, text=True, check=True, env=env, timeout=60)
    return done.stdout.strip()


def _repo(path: Path, commit: bool = True) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    if commit:
        _write(path, "scripts/unit.py")
        _git(path, "add", "scripts/unit.py")
        _git(path, "commit", "-q", "-m", "one file")
    return path


def _write(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("VALUE = 1\n")


def test_a_clean_checkout_is_identified_by_its_commit_and_its_tree(tmp_path):
    root = _repo(tmp_path / "tree")
    assert automatic.candidate_tree(root) == {"head": _git(root, "rev-parse", "HEAD"),
                                             "tree": _git(root, "rev-parse", "HEAD^{tree}"),
                                             "identified": True, "changes": []}


def test_an_untracked_path_outside_scripts_changes_nothing_a_run_loads(tmp_path):
    """A directory of evidence beside the tree, as another session leaves one, is not a file a run
    of the command loads: the candidate stays identified."""
    root = _repo(tmp_path / "tree")
    (root / "evidence").mkdir()
    (root / "evidence" / "runs.txt").write_text("kept by its owner\n")
    assert automatic.candidate_tree(root)["identified"] is True


@pytest.mark.parametrize("change, expected", [
    (lambda root: (root / "scripts" / "unit.py").write_text("VALUE = 2\n"), [TRACKED]),
    (lambda root: (root / "scripts" / "unit.py").unlink(),
     ["a tracked path differs from the commit:  D scripts/unit.py"]),
    (lambda root: (_write(root, "scripts/added.py"), _git(root, "add", "scripts/added.py")),
     ["a tracked path differs from the commit: A  scripts/added.py"]),
    (lambda root: _write(root, "scripts/lib/loose.py"),
     ["an untracked path under scripts/: scripts/lib/loose.py"]),
    (lambda root: _write(root, "docs/loose.md"), []),
])
def test_a_path_a_run_could_load_beside_the_commit_leaves_the_candidate_unidentified(tmp_path, change,
                                                                                     expected):
    root = _repo(tmp_path / "tree")
    change(root)
    candidate = automatic.candidate_tree(root)
    assert candidate["changes"] == expected
    assert candidate["identified"] == (not expected)
    assert candidate["head"] == _git(root, "rev-parse", "HEAD")


MARKED = "a tracked path is marked so git reports no change of it"


@pytest.mark.parametrize("mark, name", [("--assume-unchanged", "assume-unchanged"),
                                        ("--skip-worktree", "skip-worktree")])
def test_a_path_git_is_told_not_to_report_changes_of_is_not_read_as_unchanged(tmp_path, mark, name):
    """A path marked so is one status does not check: a file a run loads may differ from the
    commit while status names no difference. The reading names the mark, whether the path
    differs or not, and reads the path as unchanged again once the mark is taken off."""
    root = _repo(tmp_path / "tree")
    path = root / "scripts" / "unit.py"
    path.write_text("VALUE = 2\n")
    _git(root, "update-index", mark, "scripts/unit.py")
    assert _git(root, "status", "--porcelain", "--untracked-files=no") == ""
    difference = f"{MARKED}: {name}: scripts/unit.py"
    assert automatic.candidate_tree(root)["changes"] == [difference]
    path.write_text("VALUE = 1\n")
    assert automatic.candidate_tree(root)["changes"] == [difference]
    for taken_off in ("--no-assume-unchanged", "--no-skip-worktree"):
        _git(root, "update-index", taken_off, "scripts/unit.py")
    assert _git(root, "ls-files", "-v") == "H scripts/unit.py"
    assert automatic.candidate_tree(root)["identified"] is True


def test_a_path_that_carries_both_marks_is_read_as_marked_with_both(tmp_path):
    """A path with assume-unchanged and skip-worktree at once is printed with a tag that is
    neither mark's own: a lowercase `s`. The status and the difference against the commit name
    nothing of a file that differs, and the reading names the path with both marks."""
    root = _repo(tmp_path / "tree")
    (root / "scripts" / "unit.py").write_text("VALUE = 2\n")
    for mark in ("--skip-worktree", "--assume-unchanged"):
        _git(root, "update-index", mark, "scripts/unit.py")
    assert _git(root, "ls-files", "-v") == "s scripts/unit.py"
    assert _git(root, "status", "--porcelain", "--untracked-files=no") == ""
    assert _git(root, "diff-files", "--name-only") == ""
    candidate = automatic.candidate_tree(root)
    assert (candidate["changes"], candidate["identified"]) == (
        [f"{MARKED}: assume-unchanged, skip-worktree: scripts/unit.py"], False)


def test_a_tag_of_the_listing_is_read_by_what_it_tells_and_not_by_its_letter():
    """Of the listing's tags a lowercase one is assume-unchanged whatever its letter, `S` and `s`
    are skip-worktree, and the tags of the other states of a path tell nothing of the kind."""
    listing = ["H scripts/unit.py", "S docs/one.md", "h docs/two.md", "s docs/three.md",
               "K docs/four.md", "? docs/five.md", "M docs/six.md"]
    assert automatic._marked(listing) == [
        "skip-worktree: docs/one.md", "assume-unchanged: docs/two.md",
        "assume-unchanged, skip-worktree: docs/three.md"]


def test_a_path_outside_scripts_marked_so_is_not_read_as_the_commit_s_either(tmp_path):
    """The whole delivery tree is the candidate's, not the part a run loads alone: a marked path
    anywhere under it leaves the candidate unidentified."""
    root = _repo(tmp_path / "tree")
    _write(root, "docs/readme.md")
    _git(root, "add", "docs/readme.md")
    _git(root, "commit", "-q", "-m", "one more file")
    _git(root, "update-index", "--skip-worktree", "docs/readme.md")
    assert automatic.candidate_tree(root)["changes"] == [f"{MARKED}: skip-worktree: docs/readme.md"]


def test_a_product_function_the_delivery_holds_is_not_owed(monkeypatch):
    """Of the functions the control names, only those the delivery does not hold are owed. One the
    delivery holds is left out of the list, and no empty row is kept in its place."""
    held = "os.path.join"
    monkeypatch.setattr(automatic, "ENTRIES", (held, *automatic.ENTRIES))
    owed = automatic.unreached()
    assert len(owed) == len(automatic.ENTRIES) - 1
    assert all(reason and held not in reason for reason in owed)
    rows = [row["obligation"] for row in automatic.owed([]) if row["kind"] == "product entry"]
    assert rows == owed


def test_a_repository_with_no_commit_is_unidentified(tmp_path):
    candidate = automatic.candidate_tree(_repo(tmp_path / "empty", commit=False))
    assert candidate == {"head": None, "tree": None, "identified": False,
                          "changes": ["git names no commit and tree for this directory"]}


def test_a_directory_that_is_no_repository_is_unidentified_and_no_refusal_is_raised(monkeypatch, tmp_path):
    """git runs, refuses and prints why: the refusal is an answer of the read, code and text, and
    is not raised into the run. No repository above the directory, and none named by the
    environment of this machine, is read in its place."""
    empty = tmp_path / "not-a-repository"
    empty.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    for name in ("GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)
    code, out, err = automatic._git(empty, "log", "-1", "--format=%H%n%T")
    assert (code, out) == (128, "") and "not a git repository" in err.lower()
    assert automatic.candidate_tree(empty) == {"head": None, "tree": None, "identified": False,
                                              "changes": ["git names no commit and tree for this "
                                                          "directory"]}


_READS = ("git could not be run", "git could not read whether a tracked path differs from the commit",
          "git could not read whether an untracked path under scripts/",
          f"git could not read whether {MARKED}")


@pytest.mark.parametrize("failing, answer, change", [
    (0, "raises", _READS[0]), (0, "no code", "git names no commit and tree for this directory"),
    (1, "raises", _READS[1]), (1, "no code", _READS[1]),
    (2, "raises", _READS[2]), (2, "no code", _READS[2]),
    (3, "raises", _READS[3]), (3, "no code", _READS[3]),
])
def test_a_read_of_git_that_fails_or_cannot_answer_leaves_the_candidate_unidentified(monkeypatch, failing,
                                                                                     answer, change):
    """A read that raises, and one that answers no code: neither is read as no difference. The
    reads after the one that failed are still made."""
    calls = []

    def answering(command, **options):
        calls.append(command[-1])
        if len(calls) != failing + 1:
            ids = "1" * 40 + "\n" + "2" * 40 + "\n" if len(calls) == 1 else ""
            return subprocess.CompletedProcess(command, 0, ids, "")
        if answer == "raises":
            raise OSError("git could not be run")
        return subprocess.CompletedProcess(command, 128, "", "")
    monkeypatch.setattr(automatic.subprocess, "run", answering)
    candidate = automatic.candidate_tree(Path("/tree"))
    assert candidate["changes"] == [change] and candidate["identified"] is False
    assert (candidate["head"] is None) == (failing == 0)
    assert len(calls) == (1 if failing == 0 else 4)


@pytest.mark.parametrize("answer", ["1" * 40 + "\n", "1" * 40 + "\n" + "2" * 40 + "\n" + "3" * 40 + "\n"],
                         ids=["one name", "three names"])
def test_a_commit_read_that_answers_no_commit_and_tree_is_not_read_as_one(monkeypatch, answer):
    """git answers and prints one name, or three: neither is a commit with the tree it holds,
    and no later read makes the candidate of it."""
    reads = []
    monkeypatch.setattr(automatic, "_git", lambda root, *words: reads.append(words) or (0, answer, ""))
    assert automatic.candidate_tree(Path("/tree")) == {
        "head": None, "tree": None, "identified": False,
        "changes": ["git names no commit and tree for this directory"]}
    assert reads == [("log", "-1", "--format=%H%n%T")]


def test_a_read_of_git_that_takes_too_long_is_not_waited_for(monkeypatch):
    def slow(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(automatic.subprocess, "run", slow)
    assert automatic.candidate_tree(Path("/tree")) == {
        "head": None, "tree": None, "identified": False, "changes": ["git could not be run"]}


def test_a_repository_the_environment_names_is_not_read_in_place_of_the_tree(monkeypatch, tmp_path):
    """The repository is the directory the command is given. One named by the environment of the
    run, as a shell of another checkout may leave, points no read elsewhere."""
    root = _repo(tmp_path / "tree")
    other = _repo(tmp_path / "other")
    _git(other, "commit", "-q", "--allow-empty", "-m", "a second commit")
    assert _git(other, "rev-parse", "HEAD") != _git(root, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(root))
    assert automatic.candidate_tree(root)["head"] == _git(root, "rev-parse", "HEAD")


def test_git_is_run_with_the_environment_of_the_run_minus_the_paths_it_names(monkeypatch):
    """Nothing of the environment of the run that git reads is git's to read, whatever its name:
    no repository, index, configuration, history or namespace the run names. The read takes no
    optional lock whatever the environment asks, and no replacement ref or graft file stands in
    for a commit."""
    seen = {}

    def run(command, **options):
        seen.update(command=command, **options)
        return subprocess.CompletedProcess(command, 0, "", "")

    for name, value in {"GIT_DIR": "/elsewhere/.git", "GIT_COMMON_DIR": "/elsewhere", "GIT_WORK_TREE": "/elsewhere",
                        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "1",
                        "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/elsewhere",
                        "GIT_REPLACE_REF_BASE": "refs/replace/", "GIT_NAMESPACE": "another",
                        "GIT_OPTIONAL_LOCKS": "1"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(automatic.subprocess, "run", run)
    assert automatic._git(Path("/tree"), "log", "-1") == (0, "", "")
    assert seen["command"] == ["git", "-C", "/tree", "log", "-1"]
    assert seen["env"] == ({name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
                           | automatic.GIT_OWN)
    assert seen["env"]["GIT_OPTIONAL_LOCKS"] == "0"
    assert automatic.GIT_OWN == {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1",
                                "GIT_GRAFT_FILE": os.devnull}
    assert seen["timeout"] == automatic.GIT_TIMEOUT_S and seen["check"] is False


def test_a_replacement_ref_of_the_repository_is_no_part_of_the_candidate(tmp_path):
    """A ref of the repository can stand another commit under the one the tree stands at, one
    that holds another tree. The candidate is read from the commit itself: its tree is the tree
    the repository holds for it and no path differs from it."""
    root = _repo(tmp_path / "tree")
    head, tree = _git(root, "log", "-1", "--format=%H %T").split()
    # The empty tree: a tree git names without holding it.
    bare = _git(root, "commit-tree", "-m", "another commit", "4b825dc642cb6eb9a060e54bf8d69288fbee4904")
    _git(root, "replace", head, bare)
    # The control: read as git reads it by default, the commit stands at the empty tree.
    assert _git(root, "log", "-1", "--format=%T") != tree
    assert automatic.candidate_tree(root) == {"head": head, "tree": tree, "identified": True, "changes": []}


def test_the_command_reads_its_own_tree_by_default(monkeypatch):
    """Without a directory the candidate is the delivery tree the command is part of."""
    seen = []

    def reader(root, *words):
        seen.append((root, words))
        ids = "1" * 40 + "\n" + "2" * 40 + "\n" if words[0] == "log" else ""
        return 0, ids, ""

    monkeypatch.setattr(automatic, "_git", reader)
    assert automatic.candidate_tree() == IDENTIFIED
    assert [root for root, _ in seen] == [acceptance.SCRIPTS.parent] * 4
