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


# A stand-in names an entry it never calls: its status is read from a cause the test controls,
# and the product is judged by the real families (test_a_verdict_needs_the_product_entry_...).
_AN_ENTRY = "lib.telemetry.fixture.entry"


def _family(name, positive, negative=None, faults=(), flag=None):
    return acceptance.Family(name, (flag or f"verify_{name}",), positive, negative, faults,
                              (), (_AN_ENTRY,))


def _spec(families, **options):
    spec = acceptance.Spec(**options)
    for family in families:
        setattr(spec, family.flags[0], True)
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


def test_the_families_that_reach_no_product_entry_are_named_until_they_reach_it():
    """The families whose fixture and rule are both written in the harness. A run that enables
    one of them reports missing evidence, so that their agreement with themselves is never
    read as a statement about the product."""
    owed = [family.name for family in command.FAMILIES if not family.entries]
    assert owed == ["metering", "difficulty-scope", "fixture-identity", "authorization-chain",
                    "suite-accounting"]
    argv = ["contracts", "--offline", "--deadline-scope=sessions-and-explicit-tasks",
            "--verify-difficulty-scope", "--verify-fixture-identity", "--verify-authorization-chain",
            "--verify-suite-accounting"]
    code, report = command.run(_parse(argv))
    assert code == MISSING
    assert [(family["family"], family["kind"]) for family in report["families"]] == \
        [(name, "missing") for name in owed]
    assert all(family["diagnostic"].endswith(acceptance.NO_ENTRY) for family in report["families"])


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


def test_a_rejection_names_the_epoch_whose_time_is_not_what_the_mask_leaves():
    windows = _stated_windows()
    given = {name: value[1] - value[0] for name, value in windows.items()}
    # Every epoch keeps its whole window, as the product does without the mask.
    reasons = coverage._mask_rejections(windows, given)
    assert "mask-a is given 100000 ms where the mask leaves 80000 ms of its 100000 ms" in reasons
    assert "mask-inner keeps no time under the mask yet stays in the census" in reasons
    assert not any(reason.startswith("mask-touch") for reason in reasons)
    # Only the epochs that still have time, each with the masked span, raise no rejection.
    masked = coverage.masked_widths(windows)
    assert coverage._mask_rejections(windows, {name: width for name, width in masked.items() if width}) == []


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


@pytest.mark.parametrize("subcommand", command.PENDING_SUBCOMMANDS)
def test_a_subcommand_of_a_later_stage_is_reported_as_not_delivered(subcommand):
    code, report = command.run(_parse([subcommand]))
    assert code == MISSING and report["ok"] is False
    assert report["diagnostic"] == f"the {subcommand!r} subcommand is not delivered in this version"


def test_an_unknown_subcommand_is_refused_by_the_command_line():
    with pytest.raises(SystemExit) as stopped:
        command.main(["no-such-command"])
    assert stopped.value.code == MISSING
    with pytest.raises(SystemExit):
        command.main([])


def test_contracts_without_a_family_are_not_a_success():
    code, report = command.run(_parse(["contracts", "--offline"]))
    assert code == MISSING and report["diagnostic"] == "no contract family is enabled"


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


def test_the_guard_fails_the_run_when_a_working_path_changed(monkeypatch):
    states = iter([{"record": (10, 1)}, {"record": (12, 2)}])
    monkeypatch.setattr(acceptance, "_production_writers", lambda: next(states))
    with pytest.raises(acceptance.ContractError, match="production paths changed during the run: \\['record'\\]"):
        with acceptance.OfflineGuard():
            pass


def test_the_working_paths_are_stated_as_the_profile_resolves_them_not_as_this_run_does(monkeypatch):
    record, spool = _resolvers()
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", "/private/record.sqlite")
    monkeypatch.setenv("AGENTCTL_TELEMETRY_SPOOL", "/private/spool")
    stated = acceptance._production_writers()
    working = acceptance._without_isolation(lambda: [str(record()), str(spool())])
    assert set(stated) == set(working)
    assert not any(name.startswith("/private/") for name in stated)
