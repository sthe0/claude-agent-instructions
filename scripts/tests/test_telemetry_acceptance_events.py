"""The `events` mode of the acceptance command: every act of a task is reconciled with one live row
of the record and one line of the spools by event id. Each reading is taken on a private world
through the product's own readers, and the world is then altered in one place at a time. A record
whose counts agree while one of its rows is held by no spool line passes the product's own check
and is refused here; an act without a row is a measured loss and no verdict of the record; a
session whose engine state cannot be read makes the count unknown; and a run in which nothing is
found still answers 2, naming the live evidence the working record owes."""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

import pytest

from test_telemetry_acceptance import _parse, _profile, command
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_events as events  # noqa: E402
from lib.telemetry import report  # noqa: E402

# Every mode the command runs takes the machine's shared test slots and heavy reservation: each
# test hands them a directory of its own.
pytestmark = pytest.mark.usefixtures("private_slots")

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
EVERY = ["events", "--task", "core-telemetry-db", "--sealed", "--require-loss-evidence",
         "--verify-stage-history"]
# The whole world as its reconciliation reads it: thirteen acts, each on one live row that one act
# holds, and the product's own check passing on it.
WHOLE = {"exit": 0, "matched": 13, "acts": 13, "rows": 13, "held": 13}


def _args(**options) -> argparse.Namespace:
    """The command line of the mode with no reading asked but the reconciliation."""
    return argparse.Namespace(**{"require_loss_evidence": False, "sealed": False, "task": "task",
                                "verify_stage_history": False, **options})


def _read(base, alter=None, **options) -> dict:
    """A private world altered in the places `alter` names, read as the options ask: its readings
    by name. Every reading is asked for unless an option says otherwise."""
    asked = {"sealed": True, "require_loss_evidence": True, "verify_stage_history": True, **options}
    world = Path(tempfile.mkdtemp(dir=base))
    return events._run(world, "task", asked, {**(alter or {}), "name": "test"}).readings


def _named(entry: dict) -> str:
    return " ".join(entry["found"])


def _answer_changed_by(monkeypatch, change) -> None:
    """The product's own answer on the world, changed by `change(answer, world)`, in place of the
    product: a stand-in for an answer whose counts or names leave the world it was taken on."""
    real, made = report.check_events, []
    world_class = events.World

    def world_made(*args):
        made.append(world_class(*args))
        return made[-1]

    def changed(*args, **kwargs):
        answer = real(*args, **kwargs)
        change(answer, made[-1])
        return answer

    monkeypatch.setattr(events, "World", world_made)
    monkeypatch.setattr(report, "check_events", changed)


def test_events_proves_each_reading_of_the_private_world_and_names_the_live_evidence_it_owes(
        tmp_path, monkeypatch):
    _profile(tmp_path, monkeypatch)
    code, report = command.run(_parse(EVERY))
    assert code == MISSING and not report["ok"], report
    assert "events" not in command.undelivered()
    assert {name: entry["status"] for name, entry in report["readings"].items()} == {
        name: "proved" for name in events.READINGS}, report["readings"]
    readings = report["readings"]
    assert readings["reconcile"]["observed"] == WHOLE, readings["reconcile"]
    assert readings["loss_evidence"]["observed"]["losses"] == "measured_zero"
    assert readings["sealed"]["observed"]["queued_bytes"] == 0
    assert readings["sealed"]["observed"]["unfinished_bytes"] == 0
    assert readings["sealed"]["observed"]["lines_before_the_offset"] == {"held": 13, "repeated": 0, "in_no_row": 0}
    assert readings["sealed"]["observed"]["rejected_lines"] == {"in_spools": 0, "counted": 0}
    assert readings["stage_history"]["observed"]["R"]["entered"] == [1, 2]
    # each control: a whole world altered in one place, answered as the world counts it
    assert [control["control"] for control in report["controls"]] == [
        name for name, _, _, _ in events.CONTROLS]
    assert all(control["answered"] for control in report["controls"]), [
        control for control in report["controls"] if not control["answered"]]
    assert [(row["source"], row["status"]) for row in report["missing_inputs"]] == [
        (source, "unavailable") for source in events.LIVE]
    assert report["diagnostic"] == f"missing input: live evidence for events: {events.LIVE['record']}"


def test_events_runs_the_controls_of_the_readings_it_is_asked_for(tmp_path):
    code, report = events.events(_args())
    assert code == MISSING and "unreadable" not in report, report.get("unreadable")
    assert {name: entry["status"] for name, entry in report["readings"].items()} == {
        "reconcile": "proved", "sealed": "not asked", "loss_evidence": "not asked", "stage_history": "not asked"}
    assert [control["control"] for control in report["controls"]] == [
        name for name, reading, _, _ in events.CONTROLS if reading == "reconcile"]


@pytest.mark.parametrize("option, asked", [("sealed", "sealed"), ("require_loss_evidence", "loss_evidence"),
                                           ("verify_stage_history", "stage_history")],
                         ids=["sealed", "losses", "stages"])
def test_events_proves_each_reading_on_its_own(option, asked):
    code, report = events.events(_args(**{name: name == option for name in events.OPTIONS if name != "task"}))
    assert code == MISSING, report
    assert {name: entry["status"] for name, entry in report["readings"].items()} == {
        "reconcile": "proved", asked: "proved",
        **{name: "not asked" for name in events.READINGS if name not in ("reconcile", asked)}}
    # the reconciliation is asked by every reading, so its controls run beside those of the reading
    assert [control["control"] for control in report["controls"]] == [
        name for name, reading, _, _ in events.CONTROLS if reading in (asked, "reconcile")]


@pytest.mark.parametrize("task", ["", " "], ids=["empty", "blank"])
def test_events_refuses_a_task_that_is_not_named_before_any_world_is_read(task):
    code, report = events.events(_args(sealed=True, task=task))
    assert code == MISSING and report["refused"] == ["missing input: --task names no task"], report
    assert "readings" not in report and report["diagnostic"] == report["refused"][0]


def test_the_command_takes_a_task_for_the_mode(capsys):
    assert command.main(["events", "--sealed"]) == MISSING
    report = json.loads(capsys.readouterr().out)
    assert report["refused"] == ["missing input: --task names no task"], report


@pytest.mark.parametrize("alter, row", [({"replaced": True}, "R-replaced"), ({"doubled": True}, "R-doubled")],
                         ids=["replaced-by-another-at-a-near-time", "second-copy-beside-a-missing-row"])
def test_events_refuses_a_live_row_that_no_spool_line_holds_though_every_count_agrees(tmp_path, alter, row):
    """The product's own check passes on this record: the acts, the rows and the matches count
    alike, and only the spools tell that one row of the record came from nowhere."""
    readings = _read(tmp_path, alter)
    entry = readings["reconcile"]
    assert entry["status"] == "rejected" and entry["observed"] == WHOLE, entry
    assert len(entry["found"]) == 1 and "no spool holds" in entry["found"][0] and f"['{row}']" in entry["found"][0]
    lost = readings["sealed"]
    assert lost["status"] == "rejected" and "are not in the record" in _named(lost), lost


def test_events_keeps_each_of_two_acts_two_seconds_apart_on_its_own_row(tmp_path):
    """Two evaluations of one gate two seconds apart lie each within the tolerance of the other's
    row. On the whole world each keeps its own; with the later row gone, the earlier row holds
    one act and the later one is named."""
    whole = _read(tmp_path)["reconcile"]
    assert whole["status"] == "proved" and whole["observed"] == WHOLE, whole
    later = _read(tmp_path, {"gap": events.GATES[1]})["reconcile"]
    assert later["status"] == "rejected", later
    assert (later["observed"]["matched"], later["observed"]["held"]) == (12, 12), later
    assert "no live row" in _named(later) and "'gate:difficulty'" in _named(later), later


def test_events_counts_two_acts_of_one_second_as_two(tmp_path):
    """A history logged to the second holds two acts of one key at one time. With one row for both
    the row holds one act and the other is named as without a row; with two rows each act keeps
    its own. Neither reading blames the product's count, which is the world's own."""
    one = _read(tmp_path, {"twice": events.TWICE})
    entry = one["reconcile"]
    assert entry["status"] == "rejected", entry
    assert len(entry["found"]) == 1 and "1 act(s) of the task have no live row" in entry["found"][0] \
        and "'cli:dispatch'" in entry["found"][0], entry
    assert entry["observed"] == {**WHOLE, "exit": 1, "acts": 14}, entry
    assert one["loss_evidence"]["observed"]["losses"] == {"measured": 1}, one["loss_evidence"]
    assert one["sealed"]["status"] == "proved", one["sealed"]
    two = _read(tmp_path, {"twice": events.TWICE, "twice_row": True})
    assert two["reconcile"]["status"] == "proved", two["reconcile"]
    assert two["reconcile"]["observed"] == {**WHOLE, "acts": 14, "rows": 14, "matched": 14, "held": 14}, two["reconcile"]
    assert two["loss_evidence"]["observed"]["losses"] == "measured_zero", two["loss_evidence"]


def test_events_takes_a_line_delivered_twice_unchanged_as_one_event(tmp_path):
    readings = _read(tmp_path, {"again": 1})
    assert readings["reconcile"]["status"] == "proved" and readings["reconcile"]["observed"] == WHOLE
    sealed = readings["sealed"]
    assert sealed["status"] == "proved", sealed
    assert sealed["observed"]["lines_before_the_offset"] == {"held": 14, "repeated": 1, "in_no_row": 0}


def test_events_names_a_line_sharing_an_event_id_and_disagreeing_with_the_first(tmp_path):
    """The product's replay holds the first line of an event id alone and its check passes: the
    record holds one row that one line of the spool holds. A second line of that id carries another
    event, which no count of acts, rows or matches tells."""
    readings = _read(tmp_path, {"conflict": 1})
    for name in ("reconcile", "sealed"):
        entry = readings[name]
        assert entry["status"] == "rejected", entry
        assert any("share an event id with an earlier line and disagree with it" in line and "('R', 'R-1', 1)" in line
                   for line in entry["found"]), entry
    assert readings["reconcile"]["observed"] == WHOLE, readings["reconcile"]


def test_events_names_a_live_row_that_differs_from_the_line_of_its_event_id(tmp_path):
    """The counts of a record whose one row was changed after the replay still agree with its
    spool; only the columns of the row beside those of the line of its event id tell it."""
    readings = _read(tmp_path, {"apart": 1})
    finding = ("1 live row(s) of the record differ from the spool line of their event id in the column named, "
               "as (session, event id, column): [('R', 'R-1', 'kind')]")
    for name in ("reconcile", "sealed"):
        assert readings[name]["status"] == "rejected" and readings[name]["found"] == [finding], readings[name]


@pytest.mark.parametrize("alter", [{"gap": 2}, {"torn": 1}, {"foreign": True}, {"covered": True}],
                         ids=["not-written", "torn-in-the-spool", "under-another-session", "covered-by-another-call"])
def test_events_names_an_act_that_has_no_live_row_of_its_own(tmp_path, alter):
    entry = _read(tmp_path, alter)["reconcile"]
    assert entry["status"] == "rejected" and "no live row" in _named(entry), entry


def test_events_names_a_live_row_written_outside_the_tolerance_of_every_act(tmp_path):
    entry = _read(tmp_path, {"late": 0})["reconcile"]
    assert entry["status"] == "rejected" and "no act holds" in _named(entry), entry
    assert _read(tmp_path, {"near": 0})["reconcile"]["status"] == "proved"


def test_events_names_a_second_live_row_of_one_act(tmp_path):
    entry = _read(tmp_path, {"duplicate": 1})["reconcile"]
    assert entry["status"] == "rejected", entry
    assert any("second live row" in line and "['R-2']" in line for line in entry["found"]), entry


def test_events_names_an_imported_row_a_live_row_supersedes_left_in_the_record(tmp_path):
    entry = _read(tmp_path, {"superseded": True})["reconcile"]
    assert entry["status"] == "rejected" and "supersedes are still in the record" in _named(entry), entry


def test_events_reconciles_an_act_through_the_known_loss_entry_that_excuses_it(tmp_path):
    readings = _read(tmp_path, {"excuse": "named"})
    assert readings["reconcile"]["status"] == "proved", readings["reconcile"]
    assert readings["loss_evidence"]["observed"]["excused_by_known_loss"] == {"measured": 1}


def test_events_names_an_act_the_product_covers_by_another_command_as_unreconciled(tmp_path):
    """The product counts an act that a live row of another command covers as no loss. That row is
    not the act's own, so the reconciliation names the product's coverage beside the missing row."""
    entry = _read(tmp_path, {"covered": True})["reconcile"]
    assert entry["status"] == "rejected", entry
    assert (entry["observed"]["matched"], entry["observed"]["held"]) == (12, 12), entry
    assert any("as covered by a live row of another command, which is no live row of their own" in line
               and "'cli:approve'" in line for line in entry["found"]), entry


def test_events_reads_the_products_count_of_matched_acts_against_the_world(tmp_path, monkeypatch):
    """On every altered world the product's count of matched acts equals the count the world takes
    by act, row and spool line, so a count alone cannot tell a sound record from another. An answer
    whose count leaves the world is named."""
    _answer_changed_by(monkeypatch, lambda answer, world: answer.update(matched=answer["matched"] + 1))
    entry = _read(tmp_path)["reconcile"]
    assert entry["status"] == "rejected", entry
    assert entry["found"] == ["the product matches 14 act(s) where the world counts 13 held by a live row"], entry
    assert (entry["observed"]["matched"], entry["observed"]["held"]) == (14, 13), entry


def test_events_names_a_loss_the_product_reports_for_an_act_that_has_its_row(tmp_path, monkeypatch):
    def lost(answer, world):
        session, key, at, *_ = events.ACTS[0]
        answer["missing"].append({"session": session, "act": key, "time_ms": world.ms(at)})

    _answer_changed_by(monkeypatch, lost)
    entry = _read(tmp_path)["reconcile"]
    assert entry["status"] == "rejected", entry
    assert len(entry["found"]) == 1 and "1 act(s) of the task missing where the record holds each a live row" \
        in entry["found"][0] and "'cli:classify'" in entry["found"][0], entry


def test_events_names_a_loss_before_the_first_live_row_the_record_does_not_hold(tmp_path, monkeypatch):
    _answer_changed_by(monkeypatch, lambda answer, world: answer.update(lost_before_first_live=1))
    entry = _read(tmp_path)["loss_evidence"]
    assert entry["status"] == "rejected", entry
    assert entry["found"] == ["the product counts 1 act(s) lost before the first live row of their sessions "
                              "where the world counts 0: []"], entry
    assert entry["observed"]["losses"] == {"product": 1, "world": 0}, entry


def test_events_names_a_known_loss_entry_excusing_an_act_it_does_not_name(tmp_path, monkeypatch):
    """Two evaluations of one gate two seconds apart are each excused by an entry. An answer that
    hands each entry to the other act excuses as many acts and is still not what the file says."""
    def swapped(answer, world):
        first, second = answer["known_losses"]
        first["loss"], second["loss"] = second["loss"], first["loss"]

    _answer_changed_by(monkeypatch, swapped)
    entry = _read(tmp_path, {"excuse": "gates"})["loss_evidence"]
    assert entry["status"] == "rejected", entry
    assert len(entry["found"]) == 1 and "the product excuses" in entry["found"][0], entry
    assert entry["observed"]["losses"] == {"product": 2, "world": 2}, entry


@pytest.mark.parametrize("alter, named", [({"state": "unreadable"}, "engine state"),
                                         ({"state": "absent"}, "engine state"),
                                         ({"gate_log": "absent"}, "gate log")],
                         ids=["engine-state-unreadable", "engine-state-absent", "gate-log-absent"])
def test_events_cannot_count_losses_where_an_act_may_be_unread(tmp_path, alter, named):
    entry = _read(tmp_path, alter)["loss_evidence"]
    assert entry["status"] == "unreadable" and named in entry["why"], entry


@pytest.mark.parametrize("alter, lost", [({"no_rows": events.CHILD}, 4), ({"loss": True}, 1)],
                         ids=["a-sessions-rows-left-out", "an-act-before-the-first-live-row"])
def test_events_measures_the_losses_of_the_task(tmp_path, alter, lost):
    entry = _read(tmp_path, alter)["loss_evidence"]
    assert entry["status"] == "proved" and entry["observed"]["losses"] == {"measured": lost}, entry
    assert sum(entry["observed"]["by_class"].values()) == lost, entry


def test_events_names_a_loss_the_product_covers_by_another_command(tmp_path):
    entry = _read(tmp_path, {"covered": True})["loss_evidence"]
    assert entry["status"] == "rejected", entry
    assert entry["observed"]["losses"] == {"product": 0, "world": 1}, entry


def test_events_cannot_read_a_count_that_leaves_a_loss_class_out(tmp_path):
    entry = _read(tmp_path, {"omit": "known_losses"})["loss_evidence"]
    assert entry["status"] == "unreadable", entry
    assert "no count for the class(es) ['known_losses']" in entry["why"], entry


@pytest.mark.parametrize("excuse, excused", [("named", 1), ("edge", 1), ("gates", 2)],
                         ids=["the-act-it-names", "two-seconds-away", "two-acts-two-seconds-apart"])
def test_events_reads_which_act_a_known_loss_entry_excuses(tmp_path, excuse, excused):
    entry = _read(tmp_path, {"excuse": excuse})["loss_evidence"]
    assert entry["status"] == "proved", entry
    assert entry["observed"]["excused_by_known_loss"] == {"measured": excused}, entry
    assert entry["observed"]["losses"] == {"measured": excused}, entry


@pytest.mark.parametrize("excuse, refused", [("past", "matches no history act"), ("duplicate", "excuses no act"),
                                           ("rowed", "excuses no act")],
                         ids=["two-seconds-and-a-millisecond-away", "a-second-entry-naming-one-act",
                              "an-act-that-has-its-row"])
def test_events_reads_the_product_refusing_a_known_loss_entry_that_excuses_nothing(tmp_path, excuse, refused):
    entry = _read(tmp_path, {"excuse": excuse})["loss_evidence"]
    assert entry["status"] == "refused" and refused in entry["why"], entry


def test_events_counts_a_second_act_one_entry_cannot_excuse_as_lost(tmp_path):
    entry = _read(tmp_path, {"excuse": "one_of_two"})["loss_evidence"]
    assert entry["status"] == "proved" and entry["observed"]["losses"] == {"measured": 2}, entry
    counted = entry["observed"]["by_class"]
    assert (counted["known_losses"], counted["missing"]) == (1, 1), counted


def test_events_names_bytes_of_the_task_queued_after_the_cut(tmp_path):
    entry = _read(tmp_path, {"queued": True})["sealed"]
    assert entry["status"] == "rejected" and entry["observed"]["queued_bytes"] > 0, entry
    assert "are queued past the record's offset, unread by it" in _named(entry), entry


UNFINISHED = "40 byte(s) of the task's spools end no newline: an unfinished line ends the spool(s) {'R': 40}"
UNLINED = "the record's offset of the spool(s) ['R'] ends no line"


@pytest.mark.parametrize("alter, found, queued", [
    # after an unfinished line: 1 byte, the newline the unfinished write began with
    ({"tail": True}, [UNFINISHED], 1),
    ({"mid_line": events.ROOT}, ["1 complete line(s) of the task's spools, 5 byte(s), are queued past the record's "
                                 "offset, unread by it: {'R': 1}", UNLINED], 5),
    ({"tail": True, "cursor": 10}, [UNFINISHED, UNLINED], 0)],
    ids=["an-unfinished-line-ending-a-spool", "an-offset-inside-a-line", "a-cursor-inside-the-unfinished-line"])
def test_events_names_an_offset_that_does_not_end_a_line(tmp_path, alter, found, queued):
    """An offset ends a line only where the byte before it is a newline. A spool can hold no
    complete line past its offset and still be cut inside one, where the product's count of
    unread bytes alone would not tell it."""
    entry = _read(tmp_path, alter)["sealed"]
    assert entry["status"] == "rejected" and entry["found"] == found, entry
    assert entry["observed"]["unfinished_bytes"] == (40 if alter.get("tail") else 0), entry
    assert entry["observed"]["queued_lines"] == (1 if alter.get("mid_line") else 0), entry
    assert entry["observed"]["queued_bytes"] == queued, entry


@pytest.mark.parametrize("uncounted, in_record", [(False, 1), (True, 0)],
                         ids=["counted-by-the-record", "no-longer-counted"])
def test_events_names_a_line_that_carries_no_event(tmp_path, uncounted, in_record):
    """A line the spool holds torn is an event lost whoever counts it. The record's own count of
    the lines its replay rejected is read beside the lines the spools hold, which tells a count
    that no longer covers them from one that does."""
    entry = _read(tmp_path, {"torn": 1, "uncounted": uncounted})["sealed"]
    assert entry["status"] == "rejected", entry
    assert entry["found"] == [
        "1 torn line(s) of the task's spools lie before the record's offset, at the byte each starts, and the "
        f"record counts {in_record} of the task's sessions: {{session: [bytes]: {{'R': [180]}}, counted: "
        f"{{'K': 0, 'R': {in_record}}}}}"], entry
    assert entry["observed"]["rejected_lines"] == {"in_spools": 1, "counted": in_record}
    assert entry["observed"]["lines_before_the_offset"]["in_no_row"] == 0


@pytest.mark.parametrize("alter, counted", [({"after_cut": True}, "rows_after_cut"),
                                           ({"act_after_cut": True}, "acts_after_cut")],
                         ids=["a-live-row", "an-act"])
def test_events_names_what_happened_after_the_cut(tmp_path, alter, counted):
    entry = _read(tmp_path, alter)["sealed"]
    assert entry["status"] == "rejected" and entry["observed"][counted] == 1, entry
    assert len(entry["found"]) == 1 and "after the cut" in entry["found"][0], entry


@pytest.mark.parametrize("alter, event_id", [({"ahead": 1}, "R-1"), ({"replaced": True}, "R-0")],
                         ids=["an-offset-ahead-of-the-record", "a-row-replaced-after-the-replay"])
def test_events_names_a_spool_line_below_the_offset_that_the_record_no_longer_holds(tmp_path, alter, event_id):
    entry = _read(tmp_path, alter)["sealed"]
    assert entry["status"] == "rejected", entry
    assert any("lie before the record's offset and are not in the record, each at the byte it starts" in line
               and f"'{event_id}': [" in line for line in entry["found"]), entry
    assert entry["observed"]["lines_before_the_offset"]["in_no_row"] == 1, entry


def test_events_names_an_act_that_names_a_stage_its_session_never_entered(tmp_path):
    entry = _read(tmp_path, {"stage": 7})["stage_history"]
    assert entry["status"] == "rejected", entry
    assert "stage(s) [7] that no transition of it entered" in _named(entry), entry


def test_events_names_a_current_stage_the_history_of_its_session_does_not_hold(tmp_path):
    entry = _read(tmp_path, {"current": events.OTHER_STAGE})["stage_history"]
    assert entry["status"] == "rejected" and "holds stage 9 as its current stage" in _named(entry), entry


def test_events_names_a_transition_row_its_history_does_not_hold(tmp_path):
    entry = _read(tmp_path, {"gap": 2})["stage_history"]
    assert entry["status"] == "rejected", entry
    assert "row(s) of a stage transition of session R where its history holds 2" in _named(entry), entry


def test_events_answers_1_naming_what_the_whole_world_differs_by(tmp_path, monkeypatch):
    monkeypatch.setattr(events, "_reconcile", lambda stand: (["the record holds another act"], {}))
    code, report = events.events(_args())
    assert code == REJECTED and not report["ok"], report
    assert report["refused"] == ["the record holds another act"] == [report["diagnostic"]]


def test_events_answers_2_naming_each_control_that_escapes(tmp_path, monkeypatch):
    """A reading that finds nothing turns its controls into escaped faults: the run answers 2 and
    names each of them, never 0."""
    monkeypatch.setattr(events, "_reconcile", lambda stand: ([], {}))
    code, report = events.events(_args())
    escaped = [control["control"] for control in report["controls"] if not control["answered"]]
    assert code == MISSING and not report["ok"], report
    assert set(escaped) == {name for name, reading, _, expect in events.CONTROLS
                            if reading == "reconcile" and expect[0] == "finding"}
    assert len(report["unreadable"]) == len(escaped), report["unreadable"]
    assert all(line.startswith(f"{name}: the control escaped") for line, name in zip(report["unreadable"], escaped))


@pytest.mark.parametrize("how, named", [("own", "the stand raised"), ("called", "a path the stand called raised")],
                         ids=["in-the-stand", "in-a-path-it-called"])
def test_events_names_whose_error_left_a_reading_unread(tmp_path, monkeypatch, how, named):
    def broken(*_):
        raise ValueError("an input the reader cannot take")

    monkeypatch.setattr(events, "_sources", (lambda *_: (None, {}, {}, {}, {})) if how == "own" else broken)
    entry = _read(tmp_path)["reconcile"]
    assert entry["status"] == "unreadable" and entry["why"].startswith(named), entry


def test_events_owes_its_live_evidence_to_the_command():
    rows = [row for row in command.owed() if row["mode"] == "events"]
    assert [(row["kind"], row["source"], row["obligation"]) for row in rows] == [
        ("live evidence", source, obligation) for source, obligation in sorted(events.LIVE.items())]
    assert all(row["status"] == "unavailable" for row in events.owed_rows())
