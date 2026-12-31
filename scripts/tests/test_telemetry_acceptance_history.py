"""The `history` mode of the acceptance command: each reading it is asked for is taken on a private
world through the product's own path; a product at fault answers 1 naming what it differs by, a
reading the stand cannot give answers 2, and a run in which nothing is found still answers 2: the
working record is live evidence this version does not take, and the mode names the four
obligations it owes. Totals are not enough for a reading: a repetition that changes a row already
there, or a cause filed under another row's labels, is found although every count is met. The two
lines of the order run as they read: stage 17 reads one frozen slice twice and no copy of every
source, and final check 9 imports the full source once, the slice twice, since the first delivery
its line names no other."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest

from test_telemetry_acceptance import _parse, _profile, command
from lib.telemetry import acceptance, reconcile, snapshot  # noqa: E402
from lib.telemetry import acceptance_history as history  # noqa: E402
from lib.telemetry import acceptance_sources as sources  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
BOUNDED = ["--full-once", "--max-rss-mib", "256", "--timeout-s", "9000"]
SLICE = ["--require-slice", "--slice-after-pr", "1"]
EVERY = BOUNDED + ["--reconcile", "--cause-count", "235"] + SLICE + ["--repeat", "--verify-fixture-identity"]
# The final check 9 of the order, as its line reads: it asks for the slice and names no delivery.
CHECK_9 = ["--full-once", "--reconcile", "--cause-count", "235", "--max-rss-mib", "256", "--timeout-s", "9000",
           "--require-slice", "--verify-fixture-identity"]
# The line of the mode at the end of stage 17's verify command: one frozen slice, read twice.
STAGE_17 = ["--slice-after-pr", "1", "--repeat", "--reconcile", "--max-rss-mib", "256"]
LANDED = {"head": "1" * 40, "landed_at": "2026-11-07T18:23:10Z"}


def _landing_record(tmp_path, held=LANDED) -> Path:
    """The landing record of the first delivery, in the plans directory of the profile the test
    stands up for the agent's home, or — `held` being `None` — the path it would have."""
    path = tmp_path / "profile" / "plans" / f"{sources.TASK}.landed-pr{sources.FIRST_DELIVERY}.json"
    path.parent.mkdir(exist_ok=True)
    if held is not None:
        path.write_text(json.dumps(held) if isinstance(held, dict) else held, encoding="utf-8")
    return path


def _history(tmp_path, monkeypatch, argv, record=LANDED) -> "tuple[int, dict]":
    """One run of the mode on a profile of the test's own whose telemetry directory stands for the
    working one and whose plans directory holds the landing record `record`, when it holds one."""
    _profile(tmp_path, monkeypatch)
    _landing_record(tmp_path, record)
    return command.run(_parse(argv))


def _statuses(report: dict) -> dict:
    return {name: entry["status"] for name, entry in report["readings"].items()}


def _record_of(stats: dict) -> None:
    """The product reported a repetition as adding no row: the reading that follows must not
    rest on that alone."""
    assert stats["rows_added"] == 0, stats
    assert not any(entry["rows"] for entry in stats["per_source"].values()), stats


def test_history_proves_each_reading_of_the_private_world_and_names_the_live_evidence_it_owes(
        tmp_path, monkeypatch):
    code, report = _history(tmp_path, monkeypatch, ["history"] + EVERY)
    assert code == MISSING and not report["ok"], report
    assert _statuses(report) == {name: "proved" for name in sources.READINGS}, report["readings"]
    assert [(row["source"], row["status"]) for row in report["missing_inputs"]] == [
        (source, "unavailable") for source in sources.LIVE]
    assert report["diagnostic"].startswith("missing input: live evidence for history: ")
    readings = report["readings"]
    causes = readings["cause_count"]["observed"]
    # the shipped fixture, row by row: 235 rows, the 22 its hand rows overrode, the 120 with no place
    assert (causes["count"], causes["fixture_rows"], causes["rows_at_fault"]) == (235, 235, 0), causes
    assert causes["overrides"] == {"fixture": 22, "record": 22}
    assert causes["without_place"] == {"fixture": 120, "record": 120}
    assert causes["product"]["ok"] and causes["product"]["fixtures"] == 1
    reconciled = readings["reconcile"]["observed"]["reconciled"]
    assert set(reconciled) == {"copy", "slice"}, reconciled
    assert all(entry["later_bytes"] > 0 and entry["later_unknown"] == 0 for entry in reconciled.values())
    assert readings["slice"]["observed"]["first_import_rows_added"] > 0
    assert readings["repeat"]["observed"]["rows_added"] == 0
    assert readings["landing_record"]["observed"]["landed_ms"] == 1794075790000


@pytest.mark.parametrize("options, imported", [(CHECK_9, ["copy", "slice", "slice"]), (STAGE_17, ["slice", "slice"])],
                         ids=["check-9-line", "stage-17-line"])
def test_history_imports_the_full_source_once_and_the_slice_twice(tmp_path, monkeypatch, options, imported):
    """Each line of the order imports what the order reads in it and nothing more: final check 9
    the full source once and the slice since the first delivery twice, stage 17 the slice twice and
    no copy of every source."""
    real, taken = sources._import, []

    def counted(world, copy, live=False):
        taken.append("live" if live else Path(copy).name)
        return real(world, copy, live)
    monkeypatch.setattr(sources, "_import", counted)
    code, report = _history(tmp_path, monkeypatch, ["history"] + options)
    assert code == MISSING, report
    assert taken == imported + ["live"], (taken, report["diagnostic"])
    assert _statuses(report)["import"] == ("proved" if "copy" in imported else "not asked")
    reconciled = report["readings"]["reconcile"]["observed"]["reconciled"]
    assert set(reconciled) == ({"copy", "slice"} if "copy" in imported else {"slice"}), reconciled


@pytest.mark.parametrize("options, read", [
    (["--repeat"], ("import", "repeat")),
    (SLICE, ("landing_record", "slice", "repeat")),
    (["--reconcile"], ("import", "reconcile")),
    (["--cause-count", "235"], ("import", "cause_count")),
    (STAGE_17, ("landing_record", "slice", "repeat", "reconcile")),
], ids=["repeat", "slice", "reconcile", "causes", "stage-17-line"])
def test_history_reads_only_what_is_asked_and_owes_the_rest(tmp_path, monkeypatch, options, read):
    code, report = _history(tmp_path, monkeypatch, ["history"] + options)
    assert code == MISSING, report
    assert _statuses(report) == {**{name: "not asked" for name in sources.READINGS},
                                 "cut_control": "proved", **{name: "proved" for name in read}}
    assert [row["source"] for row in report["missing_inputs"]] == list(sources.LIVE)


def test_history_reads_the_slice_since_the_first_delivery_on_the_line_of_final_check_9(tmp_path, monkeypatch):
    """The line of final check 9 asks for a slice and names no delivery. The order bounds that
    slice itself, by the landing of the first delivery, so no option of the line is refused: the
    run answers 2 for the live evidence it lacks and for nothing else."""
    code, report = _history(tmp_path, monkeypatch, ["history"] + CHECK_9)
    assert code == MISSING and "refused" not in report, report
    assert _statuses(report) == {name: "proved" for name in sources.READINGS}, report["readings"]
    assert [row["source"] for row in report["missing_inputs"]] == list(sources.LIVE)


def test_the_worlds_late_sources_carry_the_whole_second_its_landing_record_names(tmp_path):
    """The product reads the time of a landing to whole milliseconds and keeps a source written
    at that time. The world stamps its two late sources with one whole second, later than its other
    files, and its landing record names that second: the copy taken since the landing then holds
    exactly them. A time taken from the files as the filesystem stamped them can name the
    millisecond after the write, and the copy then holds none of them."""
    from lib.telemetry import phases

    world = sources.World(tmp_path / "world")
    world.write()
    older = [path.stat().st_mtime_ns for path in tmp_path.rglob("*") if path.is_file()]
    world.write_late(1)
    late = {path.stat().st_mtime_ns for path in (world.ledgers["gate"], world.transcript)}
    landed = json.loads(world.landing.read_text(encoding="utf-8"))["landed_at"]
    assert len(late) == 1 and min(late) % 10 ** 9 == 0 and min(late) > max(older)
    assert landed == datetime.fromtimestamp(min(late) // 10 ** 9, timezone.utc).isoformat()
    assert phases._ms(landed) * 10 ** 6 == min(late)


@pytest.mark.parametrize("held, named", [
    (None, "the plans directory holds no landing record of delivery 1: core-telemetry-db.landed-pr1.json is not there"),
    ({"head": "1" * 40}, "core-telemetry-db.landed-pr1.json is no landing record the product reads: KeyError"),
    ({**LANDED, "landed_at": "soon"}, "core-telemetry-db.landed-pr1.json names no time of landing the product reads"),
    ("not a record", "core-telemetry-db.landed-pr1.json is no landing record the product reads: JSONDecodeError"),
], ids=["absent", "no-time", "unreadable-time", "not-an-object"])
def test_history_cannot_read_a_slice_since_a_landing_no_record_holds(tmp_path, monkeypatch, held, named):
    """Which delivery bounds the slice is the order's; that a record of its landing exists is read
    and not presumed. A plans directory that holds none, or none the product can read the time of,
    leaves the landing unread, and nothing is imported of the slice: missing evidence, neither a
    rejection nor a refused option. The full source is still read, as the same line asks."""
    code, report = _history(tmp_path, monkeypatch, ["history"] + CHECK_9, record=held)
    statuses = _statuses(report)
    assert code == MISSING and "refused" not in report, report
    assert statuses["landing_record"] == "unreadable", report
    assert (statuses["slice"], statuses["repeat"], statuses["reconcile"]) == ("not read",) * 3, report["readings"]
    assert (statuses["import"], statuses["full_once"], statuses["cause_count"]) == ("proved",) * 3, report["readings"]
    assert named in report["diagnostic"], report["diagnostic"]


@pytest.mark.parametrize("options, refusal", [
    (["--full-once"], ["missing input: --full-once bounds no memory: --max-rss-mib is not given",
                      "missing input: --full-once bounds no time: --timeout-s is not given"]),
    (["--full-once", "--max-rss-mib", "256"],
     ["missing input: --full-once bounds no time: --timeout-s is not given"]),
    (["--full-once", "--max-rss-mib", "0", "--timeout-s", "9000"],
     ["unrecognized option value: --max-rss-mib 0 is no positive number"]),
    (["--cause-count", "0"], ["unrecognized option value: --cause-count 0 is no count of causes"]),
    (["--slice-after-pr", "0"], ["unrecognized option value: --slice-after-pr 0 is no delivery"]),
], ids=["no-bound", "no-time-bound", "zero-memory", "zero-count", "zero-landing"])
def test_history_refuses_options_it_cannot_run_and_takes_no_reading(tmp_path, monkeypatch, options, refusal):
    code, report = _history(tmp_path, monkeypatch, ["history"] + options)
    assert code == MISSING, report
    assert report["refused"] == refusal and report["diagnostic"] == refusal[0]
    assert set(_statuses(report).values()) == {"not asked"}


def test_history_refuses_a_count_the_record_does_not_hold(tmp_path, monkeypatch):
    code, report = _history(tmp_path, monkeypatch, ["history", "--cause-count", "236"])
    assert code == REJECTED and _statuses(report)["cause_count"] == "rejected", report
    assert "235 of 236" in report["diagnostic"]


def test_history_refuses_a_short_copy_the_product_lists_as_whole(tmp_path, monkeypatch):
    """A product that copies what is left of a cut source and reports the size it measured lists a
    short copy as whole: the whole lines it lost would import cleanly. The control finds it."""
    monkeypatch.setattr(snapshot, "_copy_prefix",
                        lambda source, target, size: (snapshot.shutil.copyfile(source, target), size)[1])
    code, report = _history(tmp_path, monkeypatch, ["history", "--repeat"])
    assert code == REJECTED and _statuses(report)["cut_control"] == "rejected", report
    assert "is listed as copied" in report["diagnostic"]


def test_history_refuses_a_cut_source_the_product_drops_without_naming_it(tmp_path, monkeypatch):
    """A product that loses a cut source and prints nothing of it, with exit 0, is refused."""
    real = snapshot.take
    monkeypatch.setattr(snapshot, "take", lambda *args, **options: {**real(*args, **options), "skipped": []})
    code, report = _history(tmp_path, monkeypatch, ["history", "--repeat"])
    assert code == REJECTED, report
    assert "is neither listed as copied nor named skipped" in report["diagnostic"]


def test_history_cannot_read_when_its_control_fails_to_cut_a_source(tmp_path, monkeypatch):
    """A stand that cannot cut a source after the product's measure of it has no copy to judge:
    its reading is missing evidence, and no rejection is read from it."""
    real, usage = snapshot.take, snapshot.shutil.disk_usage

    def uncut(*args, **options):
        with mock.patch.object(snapshot.shutil, "disk_usage", usage):
            return real(*args, **options)
    monkeypatch.setattr(snapshot, "take", uncut)
    code, report = _history(tmp_path, monkeypatch, ["history", "--repeat"])
    assert code == MISSING and _statuses(report)["cut_control"] == "unreadable", report
    assert report["diagnostic"].startswith("cut_control: "), report


def test_history_refuses_a_copy_that_is_not_the_source_and_reads_no_record_of_it(tmp_path, monkeypatch):
    real = snapshot._copy_prefix

    def padded(source, target, size):
        copied = real(source, target, size)
        with open(target, "ab") as handle:
            handle.write(b"\n")
        return copied
    monkeypatch.setattr(snapshot, "_copy_prefix", padded)
    code, report = _history(tmp_path, monkeypatch, ["history", "--reconcile"])
    statuses = _statuses(report)
    assert code == REJECTED, report
    assert (statuses["cut_control"], statuses["import"], statuses["reconcile"]) == (
        "proved", "rejected", "not read"), report["readings"]
    assert "is not the source of the world" in report["diagnostic"]


def test_history_refuses_a_row_of_the_copy_missing_from_the_record(tmp_path, monkeypatch):
    real = sources._import

    def lost(world, copy, live=False):
        stats = real(world, copy, live)
        if live:
            with sqlite3.connect(os.environ["AGENTCTL_TELEMETRY_DB"]) as conn:
                conn.execute("DELETE FROM events WHERE kind = 'gate'")
        return stats
    monkeypatch.setattr(sources, "_import", lost)
    code, report = _history(tmp_path, monkeypatch, ["history", "--reconcile"])
    assert code == REJECTED and _statuses(report)["reconcile"] == "rejected", report
    assert "rows of the scratch import of source kind ledger are missing from the record" in report["diagnostic"]


def test_history_refuses_a_horizon_judged_at_the_clock_of_the_check(tmp_path, monkeypatch):
    """The world's rows are timed from now, so a check that judges retention by its own clock
    passes itself: the mode reads the time the check says it judged at against the snapshot's."""
    monkeypatch.setattr(reconcile, "_snapshot_moment", lambda frozen, directory: datetime.now(timezone.utc))
    code, report = _history(tmp_path, monkeypatch, ["history", "--reconcile"])
    assert code == REJECTED, report
    assert "not at the snapshot's time" in report["diagnostic"]


@pytest.mark.parametrize("field, value, named", [("peak_rss_mib", 9999.0, "peak RSS 9999.0 MiB passes the bound"),
                                                 ("elapsed_s", 90000.0, "took 90000.0 s where the bound is")])
def test_history_refuses_a_full_import_beyond_its_bounds(tmp_path, monkeypatch, field, value, named):
    real = sources._first_import
    monkeypatch.setattr(sources, "_first_import", lambda stand: {**real(stand), field: value})
    code, report = _history(tmp_path, monkeypatch, ["history"] + BOUNDED)
    assert code == REJECTED and _statuses(report)["full_once"] == "rejected", report
    assert named in report["diagnostic"]


@pytest.mark.parametrize("options", [STAGE_17, CHECK_9], ids=["stage-17-line", "check-9-line"])
def test_history_refuses_a_slice_import_beyond_the_memory_bound(tmp_path, monkeypatch, options):
    """A bound of memory given on the command line bounds the import of the slice as it bounds
    the import of the copy: stage 17's line gives it for the slice alone."""
    real = sources._import

    def heavy(world, copy, live=False):
        stats = real(world, copy, live)
        if not live and Path(copy).name == "slice":
            stats["peak_rss_mib"] = 9999.0
        return stats
    monkeypatch.setattr(sources, "_import", heavy)
    code, report = _history(tmp_path, monkeypatch, ["history"] + options)
    assert code == REJECTED and _statuses(report)["slice"] == "rejected", report
    assert "the first import of the slice: the import's peak RSS 9999.0 MiB passes the bound 256 MiB" \
        in report["diagnostic"], report["diagnostic"]


def test_history_cannot_read_the_memory_of_an_import_the_stand_already_outgrew(tmp_path, monkeypatch):
    """The peak the product measures is the process's, the stand's memory included. Where that
    already passes the bound before the import starts, the import's own peak is not read: the
    reading is missing evidence and no rejection is taken from it."""
    code, report = _history(tmp_path, monkeypatch, ["history", "--slice-after-pr", "1", "--repeat", "--reconcile",
                                                    "--max-rss-mib", "1"])
    statuses = _statuses(report)
    assert code == MISSING and statuses["slice"] == "unreadable", report
    assert (statuses["repeat"], statuses["reconcile"]) == ("not read", "not read"), report["readings"]
    assert report["diagnostic"].startswith(
        "slice: the stand's own memory already passes the bound: "), report["diagnostic"]


def test_history_refuses_a_row_of_the_slice_missing_from_the_record(tmp_path, monkeypatch):
    """The row the landing's slice alone holds is looked for in the record under the id its source
    gave it: stage 17's line reads no copy of every source and still reconciles its slice."""
    real = sources._import

    def lost(world, copy, live=False):
        stats = real(world, copy, live)
        if live:
            with sqlite3.connect(os.environ["AGENTCTL_TELEMETRY_DB"]) as conn:
                conn.execute("DELETE FROM events WHERE kind = 'gate' AND fields LIKE '%late%'")
        return stats
    monkeypatch.setattr(sources, "_import", lost)
    code, report = _history(tmp_path, monkeypatch, ["history"] + STAGE_17)
    assert code == REJECTED and _statuses(report)["reconcile"] == "rejected", report
    assert "the import of the slice: 1 rows of the scratch import of source kind ledger are missing " \
        "from the record" in report["diagnostic"], report["diagnostic"]


@pytest.mark.parametrize("whose, raised", [("stand", "the stand raised"), ("product", "the product raised")],
                         ids=["stand", "product"])
def test_history_names_whose_error_left_a_reading_unread(tmp_path, monkeypatch, whose, raised):
    """A reading whose path raised gave no reading: it is missing evidence. The error is named
    with the side that raised it, so a fault of the stand is not read as one of the product's."""
    if whose == "stand":
        monkeypatch.setattr(sources, "KEPT", None)
    else:
        from lib.telemetry import importer

        def broken(expected):
            raise TypeError(f"{whose} broke")
        monkeypatch.setattr(importer, "check_fixture_causes", broken)
    code, report = _history(tmp_path, monkeypatch, ["history", "--cause-count", "235"])
    assert code == MISSING and _statuses(report)["cause_count"] == "unreadable", report
    assert f"cause_count: {raised} TypeError" in report["diagnostic"], report["diagnostic"]


CHANGED = "UPDATE events SET provenance = 'replayed' WHERE kind = 'gate'"
ADDED = ("INSERT INTO events SELECT 'extra-' || event_id, session_id, kind, source_key, provenance, time, "
         "backref_id, child_session_id, fields FROM events WHERE kind = 'gate' LIMIT 1")


@pytest.mark.parametrize("options, what", [(BOUNDED + ["--repeat"], "the second import of the copy"),
                                           (SLICE, "the second import of the slice")], ids=["copy", "slice"])
@pytest.mark.parametrize("statement", [CHANGED, ADDED], ids=["field-changed", "row-added"])
def test_history_refuses_a_repetition_that_is_not_idle_though_it_reports_no_row(
        tmp_path, monkeypatch, options, what, statement):
    """The product reports the repetition as adding no row, source by source; the record holds
    another row, or another field of a row it held. The run journal of the imports is left out of
    the comparison, since one entry per import is what a repetition writes."""
    real, seen = sources._import, {}

    def changed(world, copy, live=False):
        stats = real(world, copy, live)
        record = os.environ["AGENTCTL_TELEMETRY_DB"]
        seen[record] = seen.get(record, 0) + 1
        if not live and seen[record] == 2:
            _record_of(stats)
            with sqlite3.connect(record) as conn:
                conn.execute(statement)
        return stats
    monkeypatch.setattr(sources, "_import", changed)
    code, report = _history(tmp_path, monkeypatch, ["history"] + options)
    assert code == REJECTED, report
    assert f"{what} changed the rows of tables ['events']" in report["diagnostic"]


def test_history_refuses_a_repetition_that_reports_a_row_added(tmp_path, monkeypatch):
    real, seen = sources._import, {}

    def reported(world, copy, live=False):
        stats = real(world, copy, live)
        if not live:
            seen[0] = seen.get(0, 0) + 1
            if seen[0] == 2:
                stats["rows_added"] = 1
        return stats
    monkeypatch.setattr(sources, "_import", reported)
    code, report = _history(tmp_path, monkeypatch, ["history"] + BOUNDED + ["--repeat"])
    assert code == REJECTED, report
    assert "the second import of the copy added 1 rows beyond its run journal: []" in report["diagnostic"]


def test_history_refuses_rows_the_product_reads_other_than_the_world_counts(tmp_path, monkeypatch):
    """The rows of the world are counted here by hand from its lines; a report that reads a
    source to another count is refused."""
    real = sources._import

    def miscounted(world, copy, live=False):
        stats = real(world, copy, live)
        if not live:
            stats["per_source"]["gate"]["rows"] = 1
        return stats
    monkeypatch.setattr(sources, "_import", miscounted)
    code, report = _history(tmp_path, monkeypatch, ["history"] + BOUNDED)
    assert code == REJECTED, report
    assert "the import of the copy: source gate reads 1 rows where the world counts 2" in report["diagnostic"]


@pytest.mark.parametrize("statement, other, named", [
    ("UPDATE causes SET cause_category = CASE fixture_row WHEN 0 THEN "
     "(SELECT cause_category FROM causes WHERE fixture_row = 5) "
     "ELSE (SELECT cause_category FROM causes WHERE fixture_row = 0) END WHERE fixture_row IN (0, 5)",
     "cause_category", "row 0 of the fixture is filed with another cause_category"),
    ("UPDATE causes SET fixture_sha256 = '0000000000000000000000000000000000000000000000000000000000000000'",
     None, "row 0 of the fixture is filed with another fixture_sha256"),
    ("UPDATE causes SET fixture_row = 0 WHERE fixture_row = 1", None,
     "the record files 235 rows of the fixture under 234 indexes where the fixture has 235 rows"),
], ids=["two-labels-permuted", "one-digest-for-all", "one-index-twice"])
def test_history_refuses_cause_rows_not_filed_as_the_fixture_rows(tmp_path, monkeypatch, statement, other, named):
    """The product's own count judges totals. A record whose rows carry two valid labels
    permuted between their indexes, one digest for all of them, or one index twice meets every
    total; each row is read against the fixture of the tree under the index it names."""
    from lib.telemetry import importer
    real = sources._import

    def misfiled(world, copy, live=False):
        stats = real(world, copy, live)
        if not live:
            with sqlite3.connect(os.environ["AGENTCTL_TELEMETRY_DB"]) as conn:
                conn.execute(statement)
            assert importer.check_fixture_causes(235)["ok"], "the product's own count sees no difference"
        return stats
    monkeypatch.setattr(sources, "_import", misfiled)
    code, report = _history(tmp_path, monkeypatch, ["history", "--cause-count", "235"])
    assert code == REJECTED and _statuses(report)["cause_count"] == "rejected", report
    assert named in report["diagnostic"], report["diagnostic"]


def _sums_none(frozen) -> "tuple[int, list]":
    """The reading a check gave before it named a damaged source: a source gone or shorter than
    its copy is summed as none, and nothing says so."""
    later = 0
    for path, entry in frozen.files.items():
        if Path(path).exists():
            later += max(0, Path(path).stat().st_size - entry["size"])
    return later, []


@pytest.mark.parametrize("how, twin", [("gone", None), ("shorter", None), ("gone", "sums_none"),
                                       ("shorter", "zero"), ("none", "sums_none")])
def test_history_reads_the_bytes_after_the_snapshot_against_the_sources_themselves(
        tmp_path, monkeypatch, how, twin):
    """One live source goes, or is cut shorter than its copy, after the copy: its later size is
    not known. A check that names it is proved, since a source that vanished is no fault of the
    record. A check that sums it as none and names nothing is refused, whether it counts the
    other sources or not: zero is a reading, and this is not one. With no source damaged the
    same check is proved, so the refusal is the gap's and not the check's."""
    real = sources._append_gate_line

    def damaged(world):
        written = real(world)
        if how == "gone":
            world.ledgers["judge"].unlink()
        elif how == "shorter":
            path = world.ledgers["judge"]
            path.write_bytes(path.read_bytes()[:10])
        return written
    monkeypatch.setattr(sources, "_append_gate_line", damaged)
    if twin == "sums_none":
        monkeypatch.setattr(reconcile, "_later_bytes", _sums_none)
    elif twin == "zero":
        monkeypatch.setattr(reconcile, "_later_bytes", lambda frozen: (0, []))
    code, report = _history(tmp_path, monkeypatch, ["history", "--reconcile"])
    observed = report["readings"]["reconcile"]
    if how == "none" or twin is None:
        assert code == MISSING and observed["status"] == "proved", report
        later = observed["observed"]["reconciled"]["copy"]["later_unknown"]
        assert later == (0 if how == "none" else 1), observed
        return
    assert code == REJECTED and observed["status"] == "rejected", report
    assert "0 live sources of a size it cannot take" in report["diagnostic"], report["diagnostic"]


def test_history_owes_its_live_evidence_to_the_command():
    rows = [row for row in command.owed() if row["mode"] == "history"]
    assert [(row["kind"], row["source"], row["obligation"]) for row in rows] == [
        ("live evidence", source, obligation) for source, obligation in sorted(sources.LIVE.items())]
    assert all(row["status"] == "unavailable" for row in sources.owed_rows())


# --- how the history reads git -----------------------------------------------------------------------------


def _plain_git(root: Path, *words: str) -> str:
    """What one command of git prints in a repository of the test's own, read as git reads it by
    default, with the repository's replacement refs, grafts and local configuration and with no
    configuration of this machine: the control that a stand the test built stands, which the
    command's own reading must not follow."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run(["git", "-C", str(root), *words], capture_output=True, text=True, check=True,
                          env=env, timeout=60)
    return done.stdout


def _files_of(root: Path) -> dict:
    """{relative path: the bytes of the file} of every file under `root`."""
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*"))
            if path.is_file()}


def test_git_acts_on_the_private_repository_alone_and_no_command_is_waited_for_beyond_one_limit(
        monkeypatch, tmp_path):
    """Each command of git the history runs acts on the private repository alone: nothing the
    environment of the run names for git reaches it, neither a repository, an index and a
    configuration nor replacement refs, a namespace and a graft file. Each command has one limit
    of time."""
    elsewhere = str(tmp_path / "elsewhere")
    named = {"GIT_DIR": f"{elsewhere}/.git", "GIT_WORK_TREE": elsewhere, "GIT_INDEX_FILE": f"{elsewhere}/index",
             "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "trailer.separators", "GIT_CONFIG_VALUE_0": "%",
             "GIT_REPLACE_REF_BASE": "refs/replace/", "GIT_NAMESPACE": "another", "GIT_NO_REPLACE_OBJECTS": "0",
             "GIT_GRAFT_FILE": f"{elsewhere}/grafts"}
    for name, value in named.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SSH_AUTH_SOCK", f"{elsewhere}/agent")
    real = history.subprocess.run
    seen = []

    def run(command, **options):
        seen.append(options)
        return real(command, **options)

    monkeypatch.setattr(history.subprocess, "run", run)
    repo, base, side = history._chain_fixture(tmp_path / "chain", "missing")
    assert history.chain_refusals(history.walked_trailers(repo, base)) == [f"{side[:12]} carries no Task trailer"]
    assert history.parsed_trailers("Side\n\nTask: fixture\n") == [("Task", "fixture")]
    outside = {name for name in os.environ if not name.startswith("GIT_") and name != "SSH_AUTH_SOCK"}
    own = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_GRAFT_FILE": os.devnull, "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
    of_the_helper = {"GIT_DIR", "GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE", "GIT_OBJECT_DIRECTORY",
                     "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
    assert len(seen) > 10
    for options in seen:
        env = options["env"]
        assert set(env) - outside <= set(own) | of_the_helper
        assert all(env.get(name) == value for name, value in own.items())
        assert "SSH_AUTH_SOCK" not in env
        assert options["timeout"] == history.GIT_LIMIT_S
    # The trailer parse needs no repository: named to git is one no repository can be at.
    assert seen[-1]["env"]["GIT_DIR"] == history.NO_REPOSITORY


def test_a_repository_the_environment_names_is_left_as_it_was_while_a_private_chain_is_built_and_read(
        monkeypatch, tmp_path):
    """A chain is built and read in a private repository while the environment of the run names
    another repository's index and object store. Nothing of the chain lands there: the files of
    that repository are the same before and after."""
    other = tmp_path / "other"
    other.mkdir()
    _plain_git(other, "init", "-q")
    (other / "file.txt").write_text("file\n")
    _plain_git(other, "add", "file.txt")
    _plain_git(other, "-c", "user.name=acceptance test", "-c", "user.email=acceptance@example.invalid",
               "commit", "-q", "-m", "one file")
    before = _files_of(other)
    objects = str(other / ".git" / "objects")
    for name, value in {"GIT_INDEX_FILE": str(other / ".git" / "index-of-the-run"),
                        "GIT_OBJECT_DIRECTORY": objects, "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}.items():
        monkeypatch.setenv(name, value)
    repo, base, _ = history._chain_fixture(tmp_path / "chain")
    assert len(history.walked_trailers(repo, base)) == 3
    assert _files_of(other) == before


def test_a_replacement_ref_of_the_private_repository_changes_nothing_the_walk_reads(tmp_path):
    """A replacement ref can stand another commit with another tree and another message under a
    commit's id. The history reads the commit the repository holds, not the replacement: the side
    delivery without a Task trailer is listed without one and refused for it, and its tree is the
    tree the repository holds for it."""
    repo, base, side = history._chain_fixture(tmp_path / "chain", "missing")
    side_tree = _plain_git(repo, "rev-parse", f"{side}^{{tree}}").strip()
    base_tree = _plain_git(repo, "rev-parse", f"{base}^{{tree}}").strip()
    assert side_tree != base_tree
    trailed = _plain_git(repo, "-c", "user.name=acceptance test", "-c", "user.email=acceptance@example.invalid",
                         "commit-tree", base_tree, "-p", base, "-m", "Side\n\nTask: fixture\n").strip()
    _plain_git(repo, "replace", side, trailed)
    # The control: read as git reads it by default, the commit carries the replacement's message
    # and stands at the replacement's tree.
    read = _plain_git(repo, "log", "--format=%H%x01%T%x01%B%x00", f"{base}..HEAD")
    assert f"{side}\x01{base_tree}\x01Side\n\nTask: fixture\n\x00" in read
    walked = history.walked_trailers(repo, base)
    assert len(walked) == 3 and walked[side] is None
    assert sum(1 for trailer in walked.values() if trailer) == 2
    assert history.chain_refusals(walked) == [f"{side[:12]} carries no Task trailer"]
    assert history._git(repo, "rev-parse", f"{side}^{{tree}}") == side_tree


def test_a_graft_file_of_the_private_repository_cuts_no_commit_out_of_the_walk(tmp_path):
    """A graft file can take a parent away from a merge, so that the commit only that parent
    reaches is no longer listed. The walk reads the history the objects hold: the side delivery a
    graft would cut out is listed, and its missing Task trailer is refused."""
    repo, base, side = history._chain_fixture(tmp_path / "chain", "missing")
    merge = history._git(repo, "rev-parse", "HEAD")
    first = history._git(repo, "rev-parse", "HEAD^")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / ".git" / "info" / "grafts").write_text(f"{merge} {first}\n")
    # The control: read as git reads it by default, the merge has one parent and the side delivery
    # is reached by none.
    assert side not in _plain_git(repo, "rev-list", f"{base}..HEAD").split()
    assert history.chain_refusals(history.walked_trailers(repo, base)) == [f"{side[:12]} carries no Task trailer"]


@pytest.mark.parametrize("raised, named", [(subprocess.TimeoutExpired(["git"], 1), "TimeoutExpired"),
                                           (OSError("no git"), "OSError")])
def test_a_command_of_git_that_cannot_be_run_or_does_not_end_in_time_is_no_reading(monkeypatch, raised, named):
    """A command of git that cannot be run or does not end within the limit ends the reading with
    one defect of the input that names what happened. It is neither waited for nor read as an
    answer."""
    seen = []

    def run(command, **options):
        seen.append(options)
        raise raised

    monkeypatch.setattr(history.subprocess, "run", run)
    with pytest.raises(acceptance.ContractError, match=f"could not finish: {named}"):
        history.walked_trailers(Path("/nowhere"), "1" * 40)
    assert seen[0]["timeout"] == history.GIT_LIMIT_S


def test_trailers_are_read_as_git_reads_them_by_default_whatever_the_repository_of_the_run_configures(
        tmp_path, monkeypatch):
    """The trailer parse needs no repository and reads none: run from inside a repository whose
    local configuration redefines what separates a trailer's key from its value, it still tells
    the trailer block as git tells it by default. A line that stands before a paragraph is no
    trailer."""
    repo = tmp_path / "run"
    repo.mkdir()
    history._git(repo, "init", "-q")
    history._git(repo, "config", "trailer.separators", "%")
    message = "Side\n\nTask: fixture\n"
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    monkeypatch.chdir(repo)
    # The control: in that repository the same message, read as git reads it by default, has no
    # trailer.
    plain = subprocess.run(["git", "interpret-trailers", "--parse"], input=message, capture_output=True,
                           text=True, check=True, env=env, timeout=60).stdout
    assert plain == ""
    assert history.parsed_trailers(message) == [("Task", "fixture")]
    assert history.parsed_trailers(message + "A paragraph follows.\n") == []


def test_a_merge_whose_second_parent_is_the_base_is_read_inside_the_delivery(tmp_path):
    """The shape of the first two pinned merges: the merge took the base of its delivery in as
    its own second parent, so the base is no ancestor of the first parent. The reading holds
    the merge inside the delivery, as `git rev-list BASE..HEAD` lists it, and the pin that
    names the delivery of the receipt admits it. A pin that names another pair holding the
    merge as well is refused for that pair alone."""
    case = tmp_path / "model"
    model = history._merge_model(case)
    repo, merge = case / "repo", model["merge"]
    assert history._git(repo, "show", "-s", "--format=%P", merge).split() == [model["first"], model["base"]]
    assert not history._ancestor(repo, model["base"], model["first"])
    listed = history._git(repo, "rev-list", f"{model['base']}..{model['head']}").split()
    assert sorted(listed) == sorted([merge, model["first"]])
    reading = history.merge_reading(case, merge)
    assert (reading["delivery"], reading["is_range"], reading["in_range"]) == (
        (model["base"], model["head"]), True, True)
    pin = ("a private merge", merge, (model["first"], model["second"]), reading["tree"],
           (model["base"], model["head"]), reading["receipt"])
    assert history.merge_refusals(reading, pin, (merge,)) == []
    another = (model["first"], model["head"])
    assert history.merge_refusals(reading, (*pin[:4], another, pin[5]), (merge,)) == [
        f"a private merge: the task receipt names the delivery {model['base'][:12]}..{model['head'][:12]}, "
        f"not the pinned {model['first'][:12]}..{model['head'][:12]}"]


def test_a_merge_that_took_no_base_in_is_read_inside_the_delivery_below_the_merge_that_did(tmp_path):
    """The shape of the third pinned merge: the base of the delivery is no ancestor of the
    merge; a later merge of the delivery line took it in. The reading holds the merge inside
    the delivery all the same — a rule asking the base to be the merge's ancestor refuses
    this pinned merge — and holds the later merge, whose second parent the base is, inside
    it as well. The family's own proofs on the three pins, one shape for each merge as its
    pin says, find nothing to admit."""
    case = tmp_path / "model"
    model = history._merge_model(case, joined=True)
    repo, merge = case / "repo", model["merge"]
    assert not history._ancestor(repo, model["base"], merge)
    assert history._git(repo, "show", "-s", "--format=%P", model["head"]).split() == [merge, model["base"]]
    listed = history._git(repo, "rev-list", f"{model['base']}..{model['head']}").split()
    assert sorted(listed) == sorted([model["head"], merge, model["first"], model["second"]])
    for commit in (merge, model["head"]):
        assert history.merge_reading(case, commit)["in_range"]
    assert history.merge_pin_refusals(tmp_path / "pins") == []


@pytest.mark.parametrize("base_key, head_key", [
    ("alone", "head"), ("root", "first"), ("merge", "head"), ("base", "tag")])
def test_a_receipt_naming_another_pair_or_a_tag_is_refused_for_that_pair_alone(tmp_path, base_key, head_key):
    """The receipt read with a merge names the delivery the merge must lie in. A pair that is
    no range, one the head of which does not hold the merge, one the base of which already
    holds it, and an annotated tag's own object in the place of a commit are each refused
    for what that pair lacks, though the pin agrees with the receipt on the pair and on
    its hash. The receipt the model was built with is back in its place afterwards."""
    case = tmp_path / "model"
    model = history._merge_model(case, joined=True)
    history._git(case / "repo", "tag", "-a", "-m", "a tag", "pointed", model["merge"])
    model["tag"] = history._git(case / "repo", "rev-parse", "pointed")
    base, head = model[base_key], model[head_key]
    built = (case / "receipt.json").read_bytes()
    reading = history._other_reading(case, model["merge"], base, head)
    assert (case / "receipt.json").read_bytes() == built
    assert reading["in_range"] is False
    refusals = history.merge_refusals(
        reading, ("a private merge", model["merge"], (model["first"], model["second"]), reading["tree"],
                  (base, head), reading["receipt"]), (model["merge"],))
    named = f"{base[:12]}..{head[:12]}"
    outside = f"a private merge: the commit lies outside the delivery {named}"
    first = {"alone": f"a private merge: the delivery {named} is no range: its base is no ancestor of its head",
             "root": outside, "merge": outside,
             "base": "a private merge: the task receipt names no delivery of two commits the repository holds"}
    assert refusals == [first[base_key]]


def test_the_refusal_of_a_merge_outside_names_the_delivery_the_receipt_names(tmp_path):
    """A receipt naming another pair than the pin is compared with the pin and judged on
    its own pair: the first refusal names both pairs, the second names the pair that was
    read. A receipt that names no pair of commits is refused for that alone: the pair of
    the pin is not judged in its place."""
    case = tmp_path / "model"
    model = history._merge_model(case, joined=True)
    merge = model["merge"]
    read = (model["root"][:12], model["first"][:12])
    pinned = (model["base"][:12], model["head"][:12])
    reading = history._other_reading(case, merge, model["root"], model["first"])
    assert history.merge_refusals(
        reading, ("a private merge", merge, (model["first"], model["second"]), reading["tree"],
                  (model["base"], model["head"]), reading["receipt"]), (merge,)) == [
        f"a private merge: the task receipt names the delivery {read[0]}..{read[1]}, "
        f"not the pinned {pinned[0]}..{pinned[1]}",
        f"a private merge: the commit lies outside the delivery {read[0]}..{read[1]}"]
    (case / "receipt.json").write_text(json.dumps({"base": "not a commit", "head": model["head"]}))
    unread = history.merge_reading(case, merge)
    assert unread["delivery"] is None
    assert history.merge_refusals(
        unread, ("a private merge", merge, (model["first"], model["second"]), unread["tree"],
                 (model["base"], model["head"]), unread["receipt"]), (merge,)) == [
        "a private merge: the task receipt names no delivery of two commits the repository holds"]
