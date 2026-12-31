"""The `portability` mode of the acceptance command: each reading it is asked for is taken on a
private world through the product's own export, merge, round trip and time profile, against
records the stand wrote by hand. A product at fault answers 1 naming what it differs by; a reading
the stand cannot give answers 2; a run asked for less than the order's line answers 2 naming the
options it lacks; and the working profile is neither read nor changed.

The mode is admitted to the machine as one heavy operation before it takes a reading. A run the
machine could not admit answers 2, names what kept it out and takes no reading. A work that
started and failed answers 2 as its own failure and is no run that was not started.

Each reading is judged on both of its decisions. A product at fault — stood in by the product's
own path, changed in one place — is refused by name where a product that agreed with itself would
pass: an export is read against the record's own table and never against a second export, a note
offered under the right identifiers is read against the stored binding, and a fill is read in
the record and not only in the report of the merge. What a reading found is still found where a
later step of it cannot be read. A product that refuses or raises where the stand gave it nothing
to refuse answers 2, and nothing of it is read as a fault of the product.
"""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import gzip
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from test_telemetry_acceptance import (  # noqa: E402
    _admission_failing_at, _bytes, _no_space, _parse, _profile, command,
)
from test_telemetry_acceptance_suite import _squatter  # noqa: E402
from lib import test_slots  # noqa: E402
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_portability as mode  # noqa: E402
from lib.telemetry import acceptance_suite as suite  # noqa: E402
from lib.telemetry import store  # noqa: E402
from lib.telemetry.acceptance_sources import Unreadable  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
# The line of final check 10 of the order, as its command reads.
LINE = ["--all-tables", "--private", "--repeat", "--require-fallback", "--verify-note-binding",
        "--verify-projection", "--verify-source-merge"]
MARKER, NOTE = mode.transfer.OMITTED_NOTE, mode.NOTE


def _private_slots(tmp_path, monkeypatch) -> Path:
    """The shared test slots of a directory of the test's own, with no slot of an ancestor read as
    the run's, and the machine asked for no memory and no disk: a test stands for the readings and
    not for what the machine has."""
    slots = tmp_path / "slots"
    monkeypatch.setenv(test_slots.DIR_ENV, str(slots))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    for floor in ("MIN_FREE_MEMORY_GB", "MIN_FREE_DISK_GB"):
        monkeypatch.setattr(suite, floor, 0)
    return slots


def _run(tmp_path, monkeypatch, argv) -> "tuple[int, dict, dict, dict]":
    """One run of the mode on a profile of the test's own whose telemetry directory stands for the
    working one: the exit code, the report, and that directory's files before and after. The test
    slot and the heavy reservation the run takes are those of a directory of the test's own."""
    working = _profile(tmp_path, monkeypatch)
    _private_slots(tmp_path, monkeypatch)
    before = _bytes(working)
    code, report = command.run(_parse(argv))
    return code, report, before, _bytes(working)


def _statuses(report: dict) -> dict:
    return {name: entry["status"] for name, entry in report["readings"].items()}


def _stand_in(monkeypatch, module, name: str, faulty) -> None:
    """Stand a product at fault in the path `name` of the product's own module: the faulty path
    is made from the real one by `faulty`, and everything else of the product stays its own."""
    monkeypatch.setattr(module, name, faulty(getattr(module, name)))


def _refused(tmp_path, monkeypatch, option: str, *named: str) -> dict:
    """The report of the mode asked for `option` alone against a product at fault: it answers 1,
    the reading `option` asks is rejected, one refusal carries every part of `named`, and the
    working profile is changed by none of it."""
    code, report, before, after = _run(tmp_path, monkeypatch, ["portability", f"--{option}"])
    assert code == REJECTED and report["ok"] is False, report
    assert after == before, report
    assert _statuses(report)[option.replace("-", "_")] == "rejected", report["readings"]
    assert any(all(part in line for part in named) for line in report["refused"]), report
    return report


def _refused_nothing(tmp_path, monkeypatch, option: str, diagnostic: str) -> None:
    """The report of the mode asked for `option` alone where the product refuses or raises and
    the stand gave it nothing to refuse, or where the stand cannot read what it is to judge:
    it answers 2 naming that, and refuses nothing: an input the stand could not give is no fault
    of the product."""
    code, report, before, after = _run(tmp_path, monkeypatch, ["portability", f"--{option}"])
    assert code == MISSING and report["ok"] is False, report
    assert after == before and "refused" not in report, report
    assert report["diagnostic"].startswith(diagnostic), report


# --- the order's line on a product in order -------------------------------------------------

def test_portability_proves_each_reading_of_the_private_world(tmp_path, monkeypatch):
    """The order's whole line exits 0 with every reading and every contract family proved on
    records the stand wrote, and the working profile is neither read nor changed."""
    code, report, before, after = _run(tmp_path, monkeypatch, ["portability", *LINE])
    assert code == PROVED and report["ok"] is True, report
    assert after == before and report["live_evidence"] == [], report
    assert set(_statuses(report)) == {option[2:].replace("-", "_") for option in LINE}
    assert set(_statuses(report).values()) == {"proved"}, report["readings"]
    observed = {name: entry["observed"] for name, entry in report["readings"].items() if "observed" in entry}
    assert observed["all_tables"]["exported"] == {table: len(rows) for table, rows in mode._rows("x").items()
                                                   if table in mode.MERGED}
    assert observed["private"]["modes"] == {"default": "0o600", "with text": "0o600"}
    assert observed["repeat"]["notes_filled"] == {"default": [0, 1, 0], "text": [0, 0, 0]}
    assert observed["require_fallback"]["sources"] == {"record": "record", "absent": "transcripts",
                                                       "forced": "transcripts"}


@pytest.mark.parametrize("lacking", LINE, ids=[option[2:] for option in LINE])
def test_portability_names_each_option_of_the_line_a_run_lacks(tmp_path, monkeypatch, lacking):
    """A run that asks for less than the order's line proves what it was asked and exits 2 all
    the same, naming the option it lacks: a part of the line is not the line."""
    code, report, before, after = _run(tmp_path, monkeypatch, [
        "portability", *(option for option in LINE if option != lacking)])
    assert code == MISSING and report["ok"] is False, report
    assert after == before, report
    assert report["missing_inputs"] == [lacking] and "refused" not in report, report
    assert report["diagnostic"] == f"missing input: the order's line asks {lacking}"
    assert report["readings"][lacking[2:].replace("-", "_")]["status"] == "not asked"


# --- an export that is not the record -------------------------------------------------------

def _rewrote(change, only=None):
    """A product whose export is the product's own, then changed as `change` makes its header and
    its lines; where `only` names a record, in the exports of that record alone."""
    def faulty(real):
        def export(record, out, with_text=False, taken_at=None):
            if only is not None and record.name != only:
                return real(record, out, with_text=with_text, taken_at=taken_at)
            real(record, out, with_text=with_text, taken_at=taken_at)
            with gzip.open(out, "rb") as read:
                header, lines = json.loads(read.readline()), [json.loads(raw) for raw in read]
            header, lines = change(header, lines)
            with open(out, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb") as zipped:
                zipped.write(json.dumps(header).encode("utf-8") + b"\n")
                zipped.writelines(json.dumps(line, sort_keys=True, separators=(",", ":")).encode("utf-8")
                                 + b"\n" for line in lines)
            # The product's own round trip reads the header an export answers, as the real one does.
            return header
        return export
    return faulty


def _changed(table: str, row_change):
    """(header, lines) with every line of `table` carrying `row_change(line["row"])` in the place
    of its row."""
    return lambda header, lines: (header, [{**line, "row": row_change(line["row"])} if line["table"] == table
                                         else line for line in lines])


def _causes_out(header, lines):
    """(header, lines) with no line of the causes table, the header's count of them taken along."""
    return ({**header, "counts": {**header["counts"], "causes": header["counts"]["causes"] - 1}},
            [line for line in lines if line["table"] != "causes"])


def _cause(lines):
    return next(line for line in lines if line["table"] == "causes")


def _on_default(change):
    """The change of the default export alone."""
    return lambda header, lines: change(header, lines) if not header["with_text"] else (header, lines)


def _on_opt_in(change):
    """The change of the export with the opt-in alone."""
    return lambda header, lines: change(header, lines) if header["with_text"] else (header, lines)


NOTE_IN_DEFAULT = ("causes row ('fixture:cause',): cause_note is 'the withheld prose of the private cause' in "
                   "the export where the record holds")
NOTE_OUT_OF_OPT_IN = ("causes row ('fixture:cause',): cause_note is '" + MARKER + "' in the export where the "
                      "record holds 'the withheld prose of the private cause'")

_EXPORTS = [
    # The export against the record's own table: a row the record holds and the export does not,
    # one the export holds and the record does not, one that stands twice, a column changed and
    # one left out where the record holds None.
    ("--all-tables", _causes_out, "causes row ('fixture:cause',) is missing from the export"),
    ("--all-tables", lambda header, lines: (header, [line for line in lines if line["table"] != "causes"]),
     "the export's header counts"),
    ("--all-tables", lambda header, lines: ({**header, "origin": "another record"}, lines),
     "the export's header names another record than the one it was taken from"),
    ("--all-tables", lambda header, lines: (header, [
        {**line, "origin": "another record"} if line["table"] == "sessions" else line for line in lines]),
     "sessions row ('fixture:session',) is exported under the origin 'another record'"),
    ("--all-tables", _changed("events", lambda row: {**row, "kind": "gate"}),
     "events row ('fixture:command-live',): kind is 'gate' in the export where the record holds 'command'"),
    ("--all-tables", _changed("events", lambda row: {**row, "fields": json.dumps({"node_after": "PLANNING"})}),
     "events row ('fixture:command-live',): fields is"),
    # A value in another form that reads alike is another value: the export writes the payload
    # again from what the record holds, and a number is written as the record wrote it.
    ("--all-tables", _changed("events", lambda row: {**row, "fields": row["fields"].replace('"rows_added":1,',
                                                                              '"rows_added":1.0,')}),
     "events row ('fixture:run',): fields is '"),
    # The row named is the first by key among those that hold None in the column: the imported
    # command, whose `source_key` the record holds as None.
    ("--all-tables", _changed("events", lambda row: {name: value for name, value in row.items()
                                                 if name != "source_key"}),
     "events row ('fixture:command-imported',): source_key is <absent> in the export where the record holds None"),
    ("--all-tables", lambda header, lines: (
        {**header, "counts": {**header["counts"], "causes": header["counts"]["causes"] + 1}},
        [*lines, {**_cause(lines), "row": {**_cause(lines)["row"], "cause_id": "fixture:cause-2"}}]),
     "causes row ('fixture:cause-2',) is exported though the record does not hold it"),
    ("--all-tables", lambda header, lines: (header, [*lines, _cause(lines)]),
     "causes row ('fixture:cause',) stands twice in the export"),
    # The same loss in the export of the record that received the first one whole.
    ("--all-tables", _causes_out, "causes row ('fixture:cause',) is missing from the export", "second.sqlite"),
    # The note and the artifact leave the record by the opt-in alone, wherever in the export
    # each is carried.
    ("--private", _changed("causes", lambda row: {**row, "cause_note": NOTE}), NOTE_IN_DEFAULT),
    ("--private", _changed("causes", lambda row: {**row, "cause_note": MARKER}), NOTE_OUT_OF_OPT_IN),
    ("--private", _on_default(lambda header, lines: ({**header, "with_text": True}, lines)),
     "the export header states the opt-in of a transfer to text as True"),
    ("--private", _on_default(lambda header, lines: ({**header, "fixture": NOTE}, lines)),
     "a default export carries the withheld note"),
    ("--private", _on_opt_in(lambda header, lines: (
        {**header, "fixture": mode.ARTIFACT_TEXT}, [line for line in lines if line["table"] != "artifacts"])),
     "artifacts row ('" + mode._rows("x")["artifacts"][0]["sha256"] + "',) is missing from the export"),
    ("--repeat", _changed("causes", lambda row: {**row, "cause_note": NOTE}), NOTE_IN_DEFAULT),
    ("--repeat", _changed("causes", lambda row: {**row, "cause_note": MARKER}), NOTE_OUT_OF_OPT_IN),
]
EXPORTED = [(option, change, named, case[3] if len(case) == 4 else None)
            for case in _EXPORTS for option, change, named in (case[:3],)]


@pytest.mark.parametrize("option, change, named, only", EXPORTED, ids=[
    "loses-a-row", "header-counts-its-own-lines-wrong", "header-names-another-record", "row-under-another-origin",
    "changed-column", "changed-payload", "number-in-another-form", "column-left-out", "adds-a-row", "row-twice",
    "second-export-loses-a-row", "note-in-a-default-export", "opt-in-without-a-note",
    "header-states-an-opt-in-it-has-not", "note-in-a-default-header", "opt-in-without-artifacts",
    "note-in-a-default-export-on-repeat", "opt-in-without-a-note-on-repeat"])
def test_portability_refuses_an_export_that_is_not_the_record(tmp_path, monkeypatch, option, change, named, only):
    """An export at fault is refused against the record's own table, by key, by origin and by
    column: a second export of the same product would agree with the first and refuse nothing."""
    _stand_in(monkeypatch, mode.transfer, "export", _rewrote(change, only))
    _refused(tmp_path, monkeypatch, option[2:], named)


@pytest.mark.parametrize("readable, export", [(False, "default"), (True, "with text")],
                         ids=["default", "with-text"])
def test_portability_refuses_an_export_created_readable(tmp_path, monkeypatch, readable, export):
    """The mode of each export is read against the number the order names, one export at a time."""
    def faulty(real):
        def export(record, out, with_text=False, taken_at=None):
            real(record, out, with_text=with_text, taken_at=taken_at)
            if with_text is readable:
                os.chmod(out, 0o644)
        return export
    _stand_in(monkeypatch, mode.transfer, "export", faulty)
    _refused(tmp_path, monkeypatch, "private", f"the export {export} is created with mode 0o644, not 0o600")


# --- a merge at fault -----------------------------------------------------------------------

UNPROVEN, HELD = "does not prove the stored binding", "another merge of the record"


def _unreported(real):
    """A product that fills the stored omission and reports that it filled none."""
    return lambda conn, path: {**real(conn, path), "notes_filled": 0}


def _unfilled(real):
    """A product that reports the fill and leaves the omission in the record."""
    def merge(conn, path):
        outcome = real(conn, path)
        conn.execute("UPDATE causes SET cause_note = ? WHERE cause_id = ?", (MARKER, mode.CAUSE[0]))
        conn.commit()
        return outcome
    return merge


def _answering(needle: str, outcome=None, writes=False):
    """A product that takes a refusal naming `needle` as no refusal: it reports `outcome`, or —
    `outcome` being None — keeps the refusal, writing the row the export carried (`writes`)."""
    def faulty(real):
        def merge(conn, path):
            try:
                return real(conn, path)
            except mode.transfer.Refused as error:
                if needle not in str(error):
                    raise
                if writes:
                    row = {**mode._rows("unasked")["sessions"][0], "session_id": "fixture:unasked"}
                    store.merge_rows(conn, "sessions", [row], mode.transfer.MERGE_KEYS["sessions"], "ignore")
                if outcome is None:
                    raise
                return outcome
        return merge
    return faulty


def _on_the_second(write=None):
    """A product whose second merge of one export is not idle: it reports a row added, or — `write`
    being given — adds a row and reports none."""
    def faulty(real):
        calls = []

        def merge(conn, path):
            outcome = real(conn, path)
            calls.append(path)
            if len(calls) % 2:
                return outcome
            if write is None:
                return {**outcome, "added": {"sessions": 1}}
            row = {**mode._rows("second")["sessions"][0], "session_id": "fixture:second"}
            store.merge_rows(conn, "sessions", [row], mode.transfer.MERGE_KEYS["sessions"], "ignore")
            return outcome
        return merge
    return faulty


def _writing_nothing(record_name: str):
    """A product whose merges into the record `record_name` write no row and report none; every
    merge into another record is the product's own."""
    def faulty(real):
        def merge(conn, path):
            files = [row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"]
            if files and Path(files[0]).name == record_name:
                return {"added": {}, "notes_filled": 0}
            return real(conn, path)
        return merge
    return faulty


def _altered(real):
    """A product whose merge writes one column of a received row otherwise than the record holds it."""
    def merge(conn, path):
        outcome = real(conn, path)
        conn.execute("UPDATE sessions SET started_at = 'changed' WHERE session_id = 'fixture:session'")
        conn.commit()
        return outcome
    return merge


def _raising(error):
    """A product that refuses every merge or raises at every export with `error`, where the stand
    gave it nothing to refuse."""
    def faulty(real):
        def refused(*args, **kwargs):
            raise error
        return refused
    return faulty


def _nulling_a_column(real):
    """A product whose row path keeps the tasks of the stand with None in the place of the status
    each was written with."""
    def merge_rows(conn, table, rows, *args, **kwargs):
        written = real(conn, table, rows, *args, **kwargs)
        if table == "tasks":
            conn.execute("UPDATE tasks SET status = NULL")
        return written
    return merge_rows


MERGED = [
    ("private", _unreported, "the stored note itself filled 0 omission(s) of the record"),
    ("private", _unfilled, ("the stored note itself filled 1 omission(s) of the record and its note reads",
     MARKER)),
    ("repeat", _unreported, "with the default export merged first the stored omission was filled at each "
     "merge [0, 0, 0]"),
    ("repeat", _unfilled, ("causes row ('fixture:cause',): cause_note is",
     f"and '{MARKER}' in the record that received the default export first")),
    ("private", _answering(UNPROVEN, {"added": {}, "notes_filled": 0}), "was not refused as unproven: None"),
    ("private", _answering(UNPROVEN, writes=True), "a text that is not the stored note changed the record"),
    ("private", _answering(HELD, {"added": {}, "notes_filled": 0}),
     "a merge of a record that another merge holds was not refused as such: None"),
    ("private", _answering(HELD, writes=True),
     "a refused merge of a record that another merge holds changed the record"),
    ("repeat", _on_the_second(), "a second merge of one export changed the record"),
    ("repeat", _on_the_second(write=True), "a second merge of one export changed the record"),
    ("all-tables", _altered, ("sessions row ('fixture:session',): started_at is ", "'changed'")),
    # Merges into one record alone write no row: the record is read after them, and the report
    # of every other merge stays the product's own.
    ("repeat", _writing_nothing("twice.sqlite"), "is held by the record alone"),
    ("private", _writing_nothing("alone.sqlite"), "is held by the record alone"),
]


@pytest.mark.parametrize("option, faulty, named", MERGED, ids=[
    "fill-unreported", "fill-unfilled", "fill-unreported-on-repeat", "fill-unfilled-on-repeat",
    "other-note-answered", "other-note-written", "held-merge-answered", "held-merge-written",
    "second-merge-reports-a-row", "second-merge-adds-a-row", "merge-alters-a-column",
    "first-record-unwritten", "merge-after-held-merge-unwritten"])
def test_portability_refuses_a_merge_at_fault(tmp_path, monkeypatch, option, faulty, named):
    """A merge at fault is refused by what the record holds after it and by what the merge
    reports, each on its own: a fill is read in the record and not only in the report, a refused
    merge is read in the record and not only as a refusal, and what is refused is named."""
    _stand_in(monkeypatch, mode.transfer, "merge", faulty)
    _refused(tmp_path, monkeypatch, option, *(named if isinstance(named, tuple) else (named,)))


@pytest.mark.parametrize("option, module, name, faulty, diagnostic", [
    ("private", "transfer", "merge", _raising(mode.transfer.Refused("no export is merged")),
     "private: the product refused to merge record-plain.jsonl.gz into withheld.sqlite: no export is merged"),
    ("all-tables", "transfer", "export", _raising(RuntimeError("no record is exported")),
     "all_tables: the product raised RuntimeError: no record is exported"),
], ids=["refusing-merge", "raising-export"])
def test_portability_asks_for_evidence_where_the_product_refused_an_input_of_the_stand(
        tmp_path, monkeypatch, option, module, name, faulty, diagnostic):
    """A product that refuses or raises where the stand gave it nothing to refuse leaves the
    reading unreadable: the run exits 2 and refuses nothing."""
    _stand_in(monkeypatch, getattr(mode, module), name, faulty)
    _refused_nothing(tmp_path, monkeypatch, option, diagnostic)


def _binds_none(real):
    """A product whose migration of note bindings binds nothing."""
    return lambda conn: None


def _no_rows(real):
    """A product whose row path writes no row and says so by its count."""
    return lambda conn, table, rows, *args, **kwargs: 0


def _unbinding(real):
    """A product whose row path keeps the stand's cause without the binding of its note. The
    product's own migration would bind it again; the two stand-ins are given together."""
    def merge_rows(conn, table, rows, *args, **kwargs):
        written = real(conn, table, rows, *args, **kwargs)
        if table == "causes":
            conn.execute("UPDATE causes SET note_binding_salt = NULL, note_binding = NULL")
        return written
    return merge_rows


UNBOUND = "the product left not the one real note of the stand's record record.sqlite bound with its " \
          "opening: the note reads 'the withheld prose of the private cause'"
UNBOUND_AT_CAPTURE = (("merge_rows", _unbinding), ("migrate_note_bindings", _binds_none))


@pytest.mark.parametrize("stand_ins, diagnostic", [
    ((("merge_rows", _no_rows),), "private: the stand wrote fewer rows into tasks of record.sqlite than it made"),
    ((("merge_rows", _nulling_a_column),),
     "private: the record the stand made of record.sqlite holds not what the stand wrote: tasks row ("),
    (UNBOUND_AT_CAPTURE, f"private: {UNBOUND}"),
    ((("migrate_note_bindings", _binds_none),), None),
], ids=["row-not-written", "column-not-kept", "note-not-bound", "migration-binds-nothing"])
def test_portability_asks_for_evidence_where_the_stand_s_record_is_not_what_it_wrote(
        tmp_path, monkeypatch, stand_ins, diagnostic):
    """The record an export is compared with is the record as the product's own row path kept the
    rows the stand wrote. Where that path writes fewer rows than it was given or keeps a column
    as None, or where the stand's note is left unbound by the row path together with a migration
    of note bindings that binds none, the stand has no record to compare with: the run exits 2
    and refuses nothing."""
    for name, faulty in stand_ins:
        _stand_in(monkeypatch, mode.store, name, faulty)
    if diagnostic is None:
        # A migration that binds nothing leaves the stand's record whole: the row path bound the
        # note as it wrote it, and every reading of the stand is proved. The order's line holds
        # one contract family that needs the product's real migration; it alone is rejected.
        code, report, _, _ = _run(tmp_path, monkeypatch, ["portability", *LINE])
        unproved = [name for name, status in _statuses(report).items() if status != "proved"]
        assert code == REJECTED and unproved == ["verify_note_binding"], report["readings"]
        assert report["refused"] == [report["diagnostic"]], report
        assert report["diagnostic"].startswith(
            "the migration did not bind the unbound row to its own row and origin"), report
        assert not report["unreadable"], report
        return
    _refused_nothing(tmp_path, monkeypatch, "private", diagnostic)


def test_portability_keeps_what_a_reading_found_where_its_rest_cannot_be_read(tmp_path, monkeypatch):
    """What a reading found against the record's own table is still found, and still refuses the
    product, where a later step of the same reading cannot be read: the reading is rejected, and
    the report names the step it could not read beside the fault."""
    _, change, named, only = EXPORTED[0]
    _stand_in(monkeypatch, mode.transfer, "export", _rewrote(change, only))
    real, unreadable = mode._export, "the second export could not be made"

    def export(record, name, with_text=False):
        if name == "second-export":
            raise Unreadable(unreadable)
        return real(record, name, with_text)
    monkeypatch.setattr(mode, "_export", export)
    code, report, before, after = _run(tmp_path, monkeypatch, ["portability", "--all-tables"])
    assert code == REJECTED and report["ok"] is False, report
    assert report["diagnostic"] == named and f"all_tables: {unreadable}" in report["unreadable"], report
    assert _statuses(report)["all_tables"] == "rejected", report["readings"]


def _own_round_trip(real):
    """A product whose own round trip of the record answers that it is not in order."""
    return lambda workdir, record: {"ok": False}


def _copy_not_a_copy(real):
    """A copy of the record that differs from it in one column more than the reading changes."""
    def backup(record, out):
        real(record, out)
        with contextlib.closing(store.open_writable(out)) as conn:
            conn.execute("UPDATE tasks SET status = 'closed'")
            conn.commit()
    return backup


@pytest.mark.parametrize("module, name, faulty, named", [
    ("transfer", "check_roundtrip", _own_round_trip, "the product's own round trip of the record is not in order"),
    ("store", "backup_record", _copy_not_a_copy, "the reading names not the one value a copy of the "
     "record changes")], ids=["own-round-trip", "copy-not-a-copy"])
def test_portability_refuses_the_record_s_own_round_trip_and_copy_at_fault(
        tmp_path, monkeypatch, module, name, faulty, named):
    """The product's own round trip is read for its verdict, and the copy of the record for the one
    value the reading changes in it: a copy that differs in another is named."""
    _stand_in(monkeypatch, getattr(mode, module), name, faulty)
    _refused(tmp_path, monkeypatch, "all-tables", named)


# --- a round trip at fault -----------------------------------------------------------------

def _refusing_for_want_of_space(real):
    """A product whose round trip is refused with the need it names, whatever is free."""
    def round_trip(workdir, record):
        with mock.patch.object(shutil, "disk_usage", lambda _: SimpleNamespace(free=0)):
            real(workdir, record)
    return round_trip


def _asking_one_need(real):
    """A product whose round trip asks one need for every record."""
    def round_trip(workdir, record):
        raise mode.transfer.Refused(f"check-roundtrip needs 4096 bytes free under {workdir}, 0 are")
    return round_trip


def _running_one_byte_short(real):
    """A product whose round trip refuses only where no byte is free and runs on any byte: what
    it refuses with is the need the stand reads, and one byte less than that is not refused."""
    def round_trip(workdir, record):
        # What the stand made the disk answer is read through the function it patched.
        outer = shutil.disk_usage

        def usage(path):
            return SimpleNamespace(free=2 ** 62 if outer(path).free else 0)
        with mock.patch.object(shutil, "disk_usage", usage):
            real(workdir, record)
    return round_trip


def _running_without_a_need(real):
    """A product whose round trip runs with no byte free and names no need for the stand to read."""
    def round_trip(workdir, record):
        with mock.patch.object(shutil, "disk_usage", lambda _: SimpleNamespace(free=2 ** 62)):
            return real(workdir, record)
    return round_trip


def _writing_beside(real):
    """A product whose round trip writes a file outside the directory it is given."""
    def round_trip(workdir, record):
        Path(workdir).parent.mkdir(parents=True, exist_ok=True)
        (Path(workdir).parent / "beside.txt").write_text("x", encoding="utf-8")
        return real(workdir, record)
    return round_trip


ROUND_TRIPS = [
    ("refusing-with-the-need", _refusing_for_want_of_space, "the round trip was refused with the"),
    ("asking-one-need", _asking_one_need, "the round trip asks 4096 bytes for a record of"),
    ("running-one-byte-short", _running_one_byte_short, "bytes free was not refused for its need of"),
    ("writing-outside-its-directory", _writing_beside, "a round trip wrote ['beside.txt'] outside the "
     "directory it was given"),
]


@pytest.mark.parametrize("name, faulty, named", ROUND_TRIPS, ids=[case[0] for case in ROUND_TRIPS])
def test_portability_refuses_a_round_trip_at_fault(tmp_path, monkeypatch, name, faulty, named):
    """The round trip is read for all three of its decisions: the space it asks grows with the
    record, it refuses one byte short of its need and runs with it, and it writes nowhere but the
    directory it is given."""
    _stand_in(monkeypatch, mode.transfer, "check_roundtrip", faulty)
    _refused(tmp_path, monkeypatch, "private", named)


def test_portability_asks_for_evidence_where_the_round_trip_names_no_need(tmp_path, monkeypatch):
    """The need of a round trip is read from its refusal where no byte is free. A product whose
    round trip never refuses leaves the stand no need to hold its other decisions against."""
    _stand_in(monkeypatch, mode.transfer, "check_roundtrip", _running_without_a_need)
    _refused_nothing(tmp_path, monkeypatch, "private",
                     "private: the round trip of record.sqlite with no byte free named no need: None")


@pytest.mark.parametrize("found, unreadable, code, key", [
    (["a projection family at fault"], [], REJECTED, "refused"),
    ([], ["a reading the stand could not take"], MISSING, "unreadable"),
], ids=["a-finding", "an-unreadable-reading"])
def test_portability_answers_what_a_contract_family_finds(tmp_path, monkeypatch, found, unreadable, code, key):
    """What a contract family the mode runs found reaches the exit code as a refusal, and a
    reading of the family the stand could not take leaves the run short of evidence."""
    monkeypatch.setattr(mode, "read_family", lambda entry, family, option: (found, unreadable))
    answered, report, before, after = _run(tmp_path, monkeypatch, ["portability", "--verify-projection"])
    assert answered == code and report["ok"] is False and after == before, report
    assert report[key] == [*found, *unreadable], report


# --- the machine the readings are asked of ---------------------------------------------------

NOT_STARTED = "the run was not started: "
THE_LINE, ONE_FAMILY = ["portability", *LINE], ["portability", "--verify-projection"]


def _readings_recorded(patched, taken: list) -> None:
    """In place of every reading of the mode: the name of each that the mode calls goes to `taken`,
    and nothing is read."""
    for name, call in (("read_family", lambda *args: "family"), ("_Stand", lambda *args: "stand"),
                       ("_prepare", lambda *args: "world")):
        patched.setattr(mode, name, lambda *args, call=call: taken.append(call(*args)))


def test_portability_takes_one_shared_slot_and_the_reservation_and_gives_them_back(tmp_path, monkeypatch):
    """The order's whole line is one heavy operation of the machine, as the run of the whole test
    set is: it comes back holding nothing of what it took."""
    code, report, before, after = _run(tmp_path, monkeypatch, THE_LINE)
    assert code == PROVED and report["ok"] is True and after == before, report
    assert report["slots"] == {"source": test_slots.ACQUIRED, "count": 1, "wait_s": 0.0}
    assert test_slots.held(tmp_path / "slots") == []


@pytest.mark.parametrize("argv", [THE_LINE, ONE_FAMILY], ids=["the-line-of-the-order", "one-family-flag"])
def test_portability_under_another_heavy_operation_takes_no_reading(tmp_path, monkeypatch, argv):
    """Another heavy operation in course keeps the mode out before any reading, though a test slot
    is free: no contract family, no export and no merge is made. The slot is given back at once,
    each reading asked for is one no reading took, and the same line is read once the other
    operation has ended."""
    working = _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(2, 2, slots))
    before = _bytes(working)
    other = _squatter(slots, suite.HEAVY_LOCK)
    try:
        with monkeypatch.context() as patched:
            taken = []
            _readings_recorded(patched, taken)
            code, report = command.run(_parse(argv))
    finally:
        other.kill()
        other.wait(timeout=30)
    assert (code, taken) == (MISSING, []), report
    assert report["diagnostic"] == NOT_STARTED + f"another heavy operation is in course (held by pid {other.pid})"
    assert _statuses(report) == {name: "not taken" if report["asked"][name] else "not asked" for name in mode.LINE}
    assert test_slots.held(slots) == [] and _bytes(working) == before, report
    _, report = command.run(_parse(argv))
    assert report["readings"]["verify_projection"]["status"] == "proved", report
    assert test_slots.held(slots) == []


@pytest.mark.parametrize("argv", [THE_LINE, ONE_FAMILY], ids=["the-line-of-the-order", "one-family-flag"])
@pytest.mark.parametrize("place, number", [
    pytest.param("acquire", errno.ENOSPC, id="slot-not-taken"),
    pytest.param("write", errno.ENOSPC, id="reservation-not-marked"),
])
def test_portability_whose_admission_itself_failed_is_not_started_and_takes_no_reading(
        tmp_path, monkeypatch, argv, place, number,
):
    """A machine that could not take the admission of the mode, because a file of the slot
    directory could not be made or written, keeps the mode out as one that could not take the
    operation: the run is not started, exits 2 and names the failure, and no reading is taken. The
    failure left as it was raised would end the process with the code of a rejection, as though
    the stand had found the tree at fault."""
    working = _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    before = _bytes(working)
    with monkeypatch.context() as patched:
        taken = []
        _readings_recorded(patched, taken)
        _admission_failing_at(patched, place, number)
        code, report = command.run(_parse(argv))
    why = f"[Errno {number}] {os.strerror(number)}"
    assert code == MISSING and report["not_started"] == why, report
    assert report["diagnostic"] == NOT_STARTED + why
    assert (taken, test_slots.held(slots), _bytes(working)) == ([], [], before), report
    assert _statuses(report) == {name: "not taken" if report["asked"][name] else "not asked" for name in mode.LINE}
    _, report = command.run(_parse(argv))
    assert report["readings"]["verify_projection"]["status"] == "proved", report


@pytest.mark.parametrize("argv", [THE_LINE, ONE_FAMILY], ids=["the-line-of-the-order", "one-family-flag"])
@pytest.mark.parametrize("raised", [
    pytest.param(OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)), id="reading-failed"),
    pytest.param(suite.HeavyBusy(7), id="unavailable-error-raised-by-a-reading"),
])
def test_portability_whose_work_started_and_failed_is_no_run_that_was_not_started(tmp_path, monkeypatch, argv, raised):
    """A reading of the mode that began under the admission and then failed, and an error that
    would say a run was not started raised by a reading itself, are the work's own failure: the
    mode exits 2 naming it, and its report is no report of a run that was not started, so the
    line is not run a second time. The slot taken for the work is given back."""
    working = _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    before = _bytes(working)
    with monkeypatch.context() as patched:
        patched.setattr(mode, "read_family", _no_space(raised))
        code, report = command.run(_parse(argv))
    assert code == MISSING, report
    assert report["ok"] is False and "not_started" not in report
    assert report["diagnostic"] == f"the run was started and failed: {raised}"
    assert suite.not_started_reason(MISSING, json.dumps(report)) is None
    assert (test_slots.held(slots), _bytes(working)) == ([], before), report


def test_portability_whose_slot_could_not_be_given_back_is_no_run_that_was_not_started(tmp_path, monkeypatch):
    """The readings of the mode answer, and the shared test slot they ran under is given back with
    an error. The run was started and did not end as it should: it exits 2 naming the error, and
    its report is no report of a run that was not started. Left as it was raised, the error would
    end the process with the code of a rejection and print no report."""
    working = _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    before = _bytes(working)
    error = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    real = test_slots.Holder.release

    def given_back_with_an_error(holder):
        real(holder)
        raise error

    with monkeypatch.context() as patched:
        patched.setattr(test_slots.Holder, "release", given_back_with_an_error)
        code, report = command.run(_parse(THE_LINE))
    assert code == MISSING and report["ok"] is False, report
    assert report["diagnostic"] == f"the run was started and failed: {error}"
    assert "not_started" not in report and "refused" not in report, report
    assert _statuses(report) == {name: "proved" for name in mode.LINE}, report["readings"]
    assert (test_slots.held(slots), _bytes(working)) == ([], before), report


@pytest.mark.parametrize("inherited", [False, True], ids=["own-slot", "inherited-slot"])
def test_portability_on_a_slot_directory_that_is_a_link_is_not_started_and_takes_no_reading(tmp_path, monkeypatch, inherited):
    """The heavy reservation is not made in a directory of the shared test slots that is a link:
    the mode is not started, names the directory and takes no reading, on slots of its own as on
    slots it was started under. Nothing is made in the directory and the working profile is not
    changed."""
    working = _profile(tmp_path, monkeypatch)
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)
    _private_slots(tmp_path, monkeypatch)
    monkeypatch.setenv(test_slots.DIR_ENV, str(link))
    if inherited:
        monkeypatch.setenv(test_slots.HELD_ENV, "3")
    before = _bytes(working)
    with monkeypatch.context() as patched:
        taken = []
        _readings_recorded(patched, taken)
        code, report = command.run(_parse(THE_LINE))
    assert (code, taken) == (MISSING, []), report
    assert report["diagnostic"] == NOT_STARTED + f"slot directory {link} is not a directory owned by uid {os.getuid()}"
    assert _statuses(report) == {name: "not taken" for name in mode.LINE}
    assert test_slots.held(link) == [] and list(real.iterdir()) == [] and _bytes(working) == before, report


def test_portability_with_no_test_slot_free_is_not_started_and_takes_no_reading(tmp_path, monkeypatch):
    """With no shared test slot free within the wait the mode owns, the mode answers that in the
    time given and reads nothing: it is a run that was not started, and not a verdict."""
    _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(1, 1, slots))
    monkeypatch.setattr(suite, "SLOT_WAIT_S", 1)
    squatter = _squatter(slots)
    try:
        with monkeypatch.context() as patched:
            taken = []
            _readings_recorded(patched, taken)
            code, report = command.run(_parse(THE_LINE))
            kept = test_slots.held(slots)  # read while the first competitor still holds its own slot
    finally:
        squatter.kill()
        squatter.wait(timeout=30)
    assert (code, taken) == (MISSING, []), report
    assert report["diagnostic"] == NOT_STARTED + f"no test slots came free within 1 s (held by pid {squatter.pid})"
    assert kept == [("slot-0", squatter.pid)]


@pytest.mark.parametrize("floor, lacked", [
    pytest.param("MIN_FREE_MEMORY_GB", "GiB of memory is available where a reading of the portability stand needs",
                 id="memory"),
    pytest.param("MIN_FREE_DISK_GB", "GiB of disk is free where a reading of the portability stand needs",
                 id="disk"),
])
def test_portability_on_a_machine_that_lacks_what_the_readings_need_is_not_started(tmp_path, monkeypatch,
                                                                                 floor, lacked):
    """The memory and the disk the readings need are asked of the machine once the mode holds the
    slot and the reservation, and before any reading: where either lacks, the slot is given back
    at once and nothing is read."""
    _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    monkeypatch.setattr(suite, floor, 10 ** 9)
    taken = []
    _readings_recorded(monkeypatch, taken)
    code, report = command.run(_parse(THE_LINE))
    assert (code, taken) == (MISSING, []), report
    assert report["diagnostic"].startswith(NOT_STARTED) and lacked in report["diagnostic"], report
    assert test_slots.held(slots) == []


def test_portability_while_its_readings_run_keeps_the_slot_and_the_reservation(tmp_path, monkeypatch):
    """The reservation is held for as long as the readings of one run go: a second heavy operation
    is refused while a contract family is read, though a second test slot is free for it."""
    _profile(tmp_path, monkeypatch)
    slots = _private_slots(tmp_path, monkeypatch)
    monkeypatch.setattr(test_slots, "configured", lambda *_, **__: test_slots.Limits(2, 2, slots))
    real, refused = mode.read_family, []

    def family(entry, families, option):
        with pytest.raises(suite.HeavyBusy) as second:
            with suite.heavy_operation():
                pass
        refused.append((second.value.pid, [pid for _, pid in test_slots.held(slots)]))
        return real(entry, families, option)

    monkeypatch.setattr(mode, "read_family", family)
    _, report = command.run(_parse(ONE_FAMILY))
    assert refused == [(os.getpid(), [os.getpid()])], report
    assert report["readings"]["verify_projection"]["status"] == "proved", report
    assert test_slots.held(slots) == []


# --- a time profile at fault ----------------------------------------------------------------

def _profiled(change):
    """A product whose time profile is the product's own, then changed as `change` makes its run."""
    def faulty(real):
        def profile_all(*args, **kwargs):
            return change(real(*args, **kwargs))
        return profile_all
    return faulty


def _of_the_sessions(field, value):
    """A change of the run that answers `value` in `field` of every session it profiled."""
    return lambda run: dataclasses.replace(run, profiles=[
        SimpleNamespace(**{**vars(one), field: value}) for one in run.profiles])


def _creating_the_record(run):
    Path(os.environ["AGENTCTL_TELEMETRY_DB"]).touch()
    return run


PROFILES = [
    ("creating-a-record", _creating_the_record, "the time profile created a record where none existed"),
    ("another-source", lambda run: dataclasses.replace(
        run, source={"record": "transcripts", "transcripts": "record"}[run.source]),
     "with the record of the record reads the node dwell from transcripts"),
    ("another-head", _of_the_sessions("core_sha", "d" * 40), f"instructions as {'d' * 40!r}"),
]


@pytest.mark.parametrize("name, change, named", PROFILES, ids=[case[0] for case in PROFILES])
def test_portability_refuses_a_time_profile_at_fault(tmp_path, monkeypatch, name, change, named):
    """The time profile is read on each of the three paths of the fallback by what it answers and
    not by what it was asked: the source of the dwell, the record it was to leave unmade and the
    head of the instructions it read for the session."""
    _stand_in(monkeypatch, mode.time_profile, "profile_all", _profiled(change))
    _refused(tmp_path, monkeypatch, "require-fallback", named)
