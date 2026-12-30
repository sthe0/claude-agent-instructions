"""The versioned allowlist of the text boundary (lib/telemetry/allowlist.py).

Every value a transfer carries out of a record is classified by its name: a column of a merged
table or a member of an event's payload. A column, a kind, a member or a payload version the
lists do not name is refused, as is a value outside its class, and free prose is carried only by
a transfer that opted in to text. The lists are held to the record's schema here, and to the
product's writers by scripts/tests/conftest.py: every event a writer stores during the test
suite is one these lists classify."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from lib import opencode_cost
from lib.telemetry import acceptance, allowlist, cause, emit, importer, portability, store

TESTS_DIR = str(Path(__file__).resolve().parent)

SENTINEL = "SENTINEL private prose of a value no refusal may name 47a2"
PHRASE = "a usual short phrase"
T1 = "2026-03-01T10:00:00.000000+00:00"
MARKER = allowlist.ANY_MEMBERS[emit.WRITER_MARKER]


# --- the classes of values -----------------------------------------------------------

@pytest.mark.parametrize("cls, admitted, refused", [
    (allowlist.NUMBER, (0, -1, 1.5, 10 ** 30), (True, False, "1", None, float("nan"), float("inf"))),
    (allowlist.IDENT,
     ("a", "cli:record-result", T1, "z-ai/glm-5.4", "PLAN-READY", "stage:12", "a" * allowlist.IDENT_LIMIT),
     ("", "x y", PHRASE, "lock wait", "a" * (allowlist.IDENT_LIMIT + 1), " x", "x ", "a,b", "a(b)", "a;b",
      "a\nb", 1, None, True)),
    (allowlist.INSTANT, ("", T1, "cli:start"), (PHRASE, "x y", " x", "x ", 1, None, True, "a,b",
                                               "a" * (allowlist.IDENT_LIMIT + 1))),
    (allowlist.PATH, ("/home/u/a b.jsonl", "a" * allowlist.PATH_LIMIT),
     ("", " a", "a ", "a" * (allowlist.PATH_LIMIT + 1), "a\nb", 1, None)),
    (allowlist.FLAG, (True, False, 0, 1), (2, -1, 1.0, "1", None)),
    (allowlist.TEXT, ("", " a\nb ", "x" * 10 ** 5), (1, None, {}, [])),
    (allowlist.OPENING, ("ab" * 16, "0" * 64), ("", "a", "f", "AB", "abc", "a b", "g1", None, 1)),
    (allowlist.TOKEN_COUNTS,
     ('{"input": 12, "output": 3, "reasoning": null, "cache_read": 0, "cache_write": 7}', '{"input": 0}',
      "{}"),
     (SENTINEL, PHRASE, '{"input": 1', "123", '"word"', "null", '{"a": 1}', '{"input": "two words"}',
      '{"input": {"nested": 1}}', '{"input": [1]}', '{"input": -1}', '{"input": true}', '{"input": NaN}',
      '{"input": 1, "Input": 2}', "[" * 12 + "]" * 12, 1, None)),
    (allowlist.MODEL_NAMES, ('["m-1", "z-ai/glm-5.4"]', "[]"),
     (SENTINEL, PHRASE, '{"m": 1}', '["two words"]', '"m-1"', '[["m"]]', 1, None)),
    (MARKER, (1,), (True, 1.0, 0, 2, None, "1")),
])
def test_a_class_admits_its_shape_and_refuses_the_rest(cls, admitted, refused):
    for value in admitted:
        assert cls(value), (cls.name, value)
    for value in refused:
        assert not cls(value), (cls.name, value)


def test_a_phrase_is_refused_by_every_position_that_is_not_text():
    """A short phrase passes no class but text: whatever position a writer fills with prose,
    the value is withheld by the default transfer or the transfer is refused."""
    classes = [allowlist.column_class(table, column) for table, columns in allowlist.COLUMNS.items()
               for column in columns]
    classes += [cls for members in allowlist.EVENT_MEMBERS.values() for cls in members.values()]
    classes += list(allowlist.ANY_MEMBERS.values())
    assert allowlist.TEXT in classes and allowlist.TEXT(PHRASE)
    # Three classes are not judged here: text, which carries the phrase by design; the payload
    # of an event, the one position read inside member by member (asserted to cover events.fields
    # alone); and the path of a link, an address in the file system that may hold a space but
    # never a line break.
    assert [name for name, cls in allowlist.OWN_CLASSES.items() if cls is allowlist.PAYLOAD] == [
        ("events", "fields")]
    assert not allowlist.PATH("a usual short phrase\nwith a line break")
    for cls in classes:
        if cls not in (allowlist.TEXT, allowlist.PAYLOAD, allowlist.PATH):
            assert not cls(PHRASE), cls.name


def test_an_event_whose_time_is_not_read_is_carried_with_its_empty_time(tmp_path):
    """The importer stores the time of an event it could read none of as the empty text, in the
    column and in the member of the payload that carries it (lib/telemetry/importer.py,
    _gate_part), and a later import that reads the time fills both (lib/telemetry/store.py,
    fill_empty_time). A transfer carries such a row as it is, in either text mode: refused here,
    it would refuse every record that holds a gate line without a time. Every other value of
    these positions is held to its class."""
    row = {"event_id": "e-unread", "session_id": "R", "kind": "gate", "source_key": "gate:plan",
           "provenance": "imported", "time": "",
           "fields": json.dumps({"session": "R", "verb": None, "gate": "plan", "outcome": "pass",
                                 "time": ""})}
    for with_text in (False, True):
        record = tmp_path / f"record-{with_text}.sqlite"
        conn = store.open_scratch(record)
        try:
            store.merge_rows(conn, "events", [row], portability.MERGE_KEYS["events"], "ignore")
            assert conn.execute("SELECT count(*) FROM events").fetchone() == (1,)
            out = tmp_path / f"export-{with_text}.jsonl.gz"
            portability.export(record, out, with_text=with_text, taken_at=T1)
            header, *lines = portability.read_export(out)
            assert header["counts"]["events"] == 1, with_text
            (carried,) = [line["row"] for line in lines if line["table"] == "events"]
            named = ("event_id", "session_id", "kind", "source_key", "provenance", "time")
            assert {name: carried[name] for name in named} == {name: row[name] for name in named}, with_text
            assert json.loads(carried["fields"]) == json.loads(row["fields"]), with_text
            copy = store.open_scratch(tmp_path / f"copy-{with_text}.sqlite")
            try:
                portability.merge(copy, out)
                (merged,) = copy.execute("SELECT event_id, session_id, kind, source_key, provenance, time, fields "
                                        "FROM events").fetchall()
                assert merged[:-1] == tuple(row[name] for name in named), with_text
                assert json.loads(merged[-1]) == json.loads(row["fields"]), with_text
            finally:
                copy.close()
        finally:
            conn.close()
    for refused in (
            allowlist.column_violation("events", "time", PHRASE),
            allowlist.payload_violation("gate", {"time": PHRASE}, True),
            allowlist.payload_violation("sync.end", {"time": PHRASE}, True)):
        assert refused is not None and "time" in refused, refused
    # The time is the one column that admits the empty text.
    for column in ("source_key", "session_id", "kind", "provenance"):
        assert allowlist.column_violation("events", column, "") is not None, column


def test_the_names_of_the_token_fields_are_the_ones_the_usage_reader_sums():
    """The token counts a session stores are keyed by the fields the usage reader sums
    (lib/opencode_cost.py): a field it adds is classified here in the change that adds it."""
    assert allowlist.TOKEN_FIELDS == frozenset(opencode_cost.TOKEN_FIELDS)
    assert allowlist.TOKEN_FIELDS == {"input", "output", "reasoning", "cache_read", "cache_write"}


def test_the_one_json_reader_refuses_a_name_twice_and_every_number_that_is_not_finite():
    """A text a transfer carries is read as one reader sees it: an object that names one member
    twice, at any depth, is no JSON here, whichever value came first or last, and so are NaN and
    the two infinities, which a JSON reader admits by default."""
    for text in ('{"input": 1, "input": 2}', '{"a": {"b": 1, "B": 2, "b": 3}}', '[{"x": 1}, {"x": 1, "x": 2}]',
                 '{"a": [{"x": 1, "x": 2}]}'):
        with pytest.raises(allowlist.RepeatedName):
            allowlist.json_value(text)
    for text in ('{"input": NaN}', '{"input": Infinity}', '{"input": -Infinity}', 'NaN', '[Infinity]'):
        with pytest.raises(ValueError) as refused:
            allowlist.json_value(text)
        assert not isinstance(refused.value, allowlist.RepeatedName), text
    assert allowlist.json_value('{"a": [1, {"b": null}], "c": "NaN"}') == {"a": [1, {"b": None}], "c": "NaN"}


def test_a_link_is_a_ledger_line_and_nothing_more():
    assert allowlist.LINK({"path": "/ledger/a.jsonl", "offset": 12, "sha256": "a" * 64})
    assert allowlist.LINK({"path": "/ledger/a b.jsonl"})
    for refused in ({"path": "p", "excerpt": SENTINEL}, {"offset": 1}, {"path": "p", "offset": -1},
                    {"path": "p", "sha256": "two words"}, {"path": "p", "sha256": "A" * 64},
                    {"path": "p", "offset": True}, "p", None):
        assert not allowlist.LINK(refused), refused


def test_a_vocabulary_holds_the_names_core_fixes_for_one_position():
    weight = allowlist.column_class("tasks", "weight_class")
    assert weight is allowlist.column_class("contours", "weight_class")
    assert weight is allowlist.EVENT_MEMBERS["command"]["weight_class"]
    for name in ("chat", "small_change", "substantive", "SUBSTANTIVE"):
        assert weight(name), name
    for refused in (PHRASE, "heavy", "", None, 1):
        assert not weight(refused), refused
    purpose = allowlist.EVENT_MEMBERS["note"]["purpose"]
    assert purpose("lock wait")
    for refused in (PHRASE.replace("short", "lock"), "privacy", "", None):
        assert not purpose(refused), refused


# --- refusals name the position, never the value -------------------------------------

def test_a_refusal_names_the_position_and_never_the_value():
    reasons = (
        (allowlist.column_violation("sessions", "unheard_of", SENTINEL), "sessions.unheard_of"),
        (allowlist.column_violation("sessions", "depth", SENTINEL), "sessions.depth"),
        (allowlist.column_violation("causes", "cause_note", SENTINEL, with_text=False),
         "causes.cause_note"),
        (allowlist.column_violation("sessions", "tokens", SENTINEL), "sessions.tokens"),
        (allowlist.column_violation("sessions", "models", SENTINEL), "sessions.models"),
        (allowlist.column_violation("sessions", "host", SENTINEL), "sessions.host"),
        (allowlist.column_violation("tasks", "weight_class", SENTINEL), "tasks.weight_class"),
        (allowlist.column_violation("causes", "note_binding_salt", "ab" * 16, with_text=False),
         "causes.note_binding_salt"),
        (allowlist.payload_violation("check", {"reason": SENTINEL}, False), "'reason'"),
        (allowlist.payload_violation("check", {"exit": SENTINEL}, True), "'exit'"),
        (allowlist.payload_violation("check", {"unheard_of": SENTINEL}, True), "['unheard_of']"),
        (allowlist.payload_violation("check", {emit.WRITER_MARKER: True}, True), emit.WRITER_MARKER),
        (allowlist.payload_violation("note", {"purpose": SENTINEL}, True), "'purpose'"),
        (allowlist.payload_violation("command", {"weight_class": SENTINEL}, True), "'weight_class'"),
        (allowlist.payload_violation("tool", {"purpose": SENTINEL}, True), "'tool'"),
    )
    for reason, position in reasons:
        assert reason is not None and position in reason, reason
        assert SENTINEL not in reason, reason
    assert "did not opt in to text" in allowlist.column_violation(
        "causes", "note_binding_salt", "ab" * 16, with_text=False)
    for none in (
            allowlist.column_violation("sessions", "depth", None),
            allowlist.column_violation("causes", "note_binding_salt", None, with_text=False),
            allowlist.column_violation("causes", "note_binding_salt", "ab" * 16, with_text=True),
            allowlist.column_violation("events", "fields", SENTINEL),
            allowlist.column_violation("causes", "cause_note", SENTINEL, with_text=True),
            allowlist.column_violation("causes", "cause_note", cause.OMITTED_NOTE, with_text=False),
            allowlist.column_violation("sessions", "tokens", '{"input": 1, "output": null}'),
            allowlist.payload_violation("check", {"reason": None}, False),
            allowlist.payload_violation("check", {"reason": cause.OMITTED_NOTE}, False),
            allowlist.payload_violation("check", {"reason": SENTINEL}, True),
            allowlist.payload_violation("check", {emit.WRITER_MARKER: 1}, False),
            allowlist.payload_violation("gate", {}, False)):
        assert none is None, none


def test_a_payload_is_read_by_kind_member_class_and_text_mode():
    for fields, with_text in (
            ({"check": "suite_gate", "reason": SENTINEL}, False),
            ({"check": ["suite_gate"]}, True),
            ({"check": "suite_gate", "exit": True}, True),
            ({"check": "suite_gate", "unheard_of": 1}, True),
            ({"check": "suite_gate", "backref": {"path": "p", "excerpt": "x"}}, True),
            ("null", True), (None, True), ([], True)):
        assert allowlist.payload_violation("check", fields, with_text) is not None, (fields, with_text)
    for kind in ("tool", "", None, ["check"]):
        assert allowlist.payload_violation(kind, {}, True) is not None, kind
        assert allowlist.payload_violation(kind, None, False) is not None, kind
    every_member = {name for members in allowlist.EVENT_MEMBERS.values() for name in members}
    assert every_member and not every_member & set(allowlist.ANY_MEMBERS)
    for kind, members in allowlist.EVENT_MEMBERS.items():
        assert members, kind
        assert allowlist.payload_violation(
            kind, {name: None for name in members} | {name: None for name in allowlist.ANY_MEMBERS},
            False) is None, kind


# --- the lists are held to the record's schema ---------------------------------------

def test_every_column_of_the_record_is_classified_and_every_numeric_column_by_its_type(tmp_path):
    conn = store.open_scratch(tmp_path / "record.sqlite")
    try:
        merged = set(portability.MERGE_KEYS)
        assert set(allowlist.COLUMNS) == merged
        assert merged == set(store.table_names(conn)) - portability.LOCAL_ONLY
        for table, columns in allowlist.COLUMNS.items():
            declared = conn.execute(f"PRAGMA table_info({table})").fetchall()
            assert len(columns) == len(set(columns)), table
            assert set(columns) == {row[1] for row in declared}, table
            numeric = {row[1] for row in declared if row[2].upper() in ("INTEGER", "REAL")}
            # A column of a number type holds a number or a flag (0 or 1, False or True) and
            # nothing else: the lists declare each such column as one or as the other.
            flags = set(allowlist.FLAG_COLUMNS.get(table, ()))
            assert numeric == set(allowlist.NUMBER_COLUMNS[table]) | flags, table
            assert all(allowlist.column_class(table, column) is allowlist.FLAG for column in flags), table
            for column in columns:
                assert allowlist.column_class(table, column) is not None, (table, column)
    finally:
        conn.close()


def test_the_positions_that_hold_prose_and_an_opening_are_the_declared_ones():
    assert allowlist.text_members() == {"check": ("reason",), "critique": (cause.NOTE_FIELD,)}
    assert {table: set(columns) for table, columns in portability.TEXT_COLUMNS.items()} == {
        "causes": {cause.NOTE_FIELD}}
    assert portability.TEXT_TABLES == {"artifacts"}
    assert allowlist.column_class("artifacts", "text") is allowlist.TEXT
    assert {table: set(columns) for table, columns in portability.OPENING_COLUMNS.items()} == {
        "causes": {"note_binding_salt"}}
    opening = allowlist.column_class("causes", "note_binding_salt")
    assert opening.opening and not opening.text and not allowlist.column_class("causes", "note_binding").opening
    assert allowlist.OMITTED_NOTE == cause.OMITTED_NOTE and allowlist.PAYLOAD_VERSION == 1


@pytest.mark.parametrize("kind, fields", [
    ("check", {"check": "suite_gate", "reason": "prose", "exit": 1}),
    ("check", {"check": "suite_gate", "reason": None, "exit": 1}),
    ("critique", {cause.NOTE_FIELD: "prose", "mechanism": "none"}),
    ("gate", {"verb": "classify", "session": None, "time": T1}),
])
def test_projection_withholds_text_once_and_leaves_an_absent_value_absent(kind, fields):
    withheld = {name: cause.OMITTED_NOTE for name in allowlist.text_members().get(kind, ())
                if isinstance(fields.get(name), str)}
    default = allowlist.projected(kind, fields, False)
    assert default == {**fields, **withheld}, kind
    assert allowlist.projected(kind, default, False) == default
    # A marker stays a marker under the opt-in: a projection cannot put text back.
    assert allowlist.projected(kind, default, True) == default
    assert allowlist.projected(kind, fields, True) == fields


# --- the lists are held to the product's writers (scripts/tests/conftest.py) ----------

def _stored(member: str, value) -> dict:
    return {"event_id": "e", "session_id": "s", "kind": "gate", "provenance": "live", "time": T1,
            "fields": {"verb": "classify", member: value}}


def _writes(conn, member: str, value):
    """The in-process write paths of the events table, each given the same event."""
    row = _stored(member, value)
    return (
        lambda: store._insert_live_event(conn, row, "s", "origin"),
        lambda: store.merge_rows(conn, "events", [row], ("event_id",), "ignore"),
        lambda: store.merge_rows(conn, "events", (row for _ in range(1)), ("event_id",), "ignore"),
        lambda: importer._put_event(conn, "e", "s", "gate", "k", T1, {"verb": "classify", member: value}))


def _stored_events(conn) -> int:
    return conn.execute("SELECT count(*) FROM events").fetchone()[0]


def test_the_suite_refuses_to_store_an_event_the_allowlist_does_not_classify(
        tmp_path, _hold_event_writers_to_the_allowlist):
    """The guard of the test suite fails, by name, the write that stores a kind or a member
    nobody classified, a value outside its class or a phrase where an identifier belongs, on
    each write path; a classified event is stored, also when the rows reach the writer as a
    generator."""
    conn = store.open_scratch(tmp_path / "guard.sqlite")
    try:
        for write in _writes(conn, "outcome", "ok"):
            conn.execute("DELETE FROM events")
            write()
            stored = json.loads(conn.execute("SELECT fields FROM events").fetchone()[0])
            # The importer adds the key of the line it read; the live writers store the payload.
            assert {"verb": "classify", "outcome": "ok"}.items() <= stored.items()
        for member, value in (("unheard_of", SENTINEL), ("verb", ["classify"]), ("verb", PHRASE)):
            for write in _writes(conn, member, value):
                with pytest.raises(AssertionError, match="does not classify") as refused:
                    write()
                assert SENTINEL not in str(refused.value)
                assert _stored_events(conn) == 1
        conn.execute("DELETE FROM events")
        for kind in ("tool", ["gate"]):
            with pytest.raises(AssertionError, match="does not classify"):
                store._insert_live_event(conn, {**_stored("outcome", "ok"), "kind": kind}, "s", "origin")
        assert _stored_events(conn) == 0
    finally:
        conn.close()
    # The guard keeps every refusal for the end of the test; this test refused these on purpose.
    assert len(_hold_event_writers_to_the_allowlist) == 14
    _hold_event_writers_to_the_allowlist.clear()


def test_the_guard_holds_the_direct_writers_and_fails_a_test_whose_replay_swallowed_a_refusal(
        tmp_path, _hold_event_writers_to_the_allowlist):
    """The two writers that commit rows to the record without a connection of their own are
    held like the rest: a classified event is stored, an event nobody classified is refused
    by name and written nowhere, and a row of another table is not read. A test that stores
    such an event through the product's replay sees a failed write that names nothing; the
    guard fails that test at its end, naming the event and the reason."""
    offset = {"source": "fixture", "generation": "g", "consumer": "guard", "byte_offset": 0,
              "last_start": 0, "last_sha256": "", "read_size": 0, "carry": None}
    stored = store.insert_rows("events", [_stored("outcome", "ok")])
    assert stored == {"inserted": 1, "deferred": 0, "failed": 0}
    with_offset = store.insert_rows_with_offset(
        [("events", _stored("outcome", "ok") | {"event_id": "e-2"}),
         ("tasks", {"origin": "live", "task_id": "CORE-1", "epoch": "first"})], offset)
    assert (with_offset["inserted"], with_offset["failed"], with_offset["committed"]) == (2, 0, True)
    conn = store.open_record()
    try:
        assert _stored_events(conn) == 2
    finally:
        conn.close()
    for refused in (lambda: store.insert_rows("events", [_stored("verb", PHRASE)]),
                   lambda: store.insert_rows_with_offset([("events", _stored("verb", PHRASE))], offset)):
        with pytest.raises(AssertionError, match="does not classify"):
            refused()
    conn = store.open_record()
    try:
        assert _stored_events(conn) == 2
    finally:
        conn.close()
    assert len(_hold_event_writers_to_the_allowlist) == 2
    _hold_event_writers_to_the_allowlist.clear()

    (tmp_path / "test_sample.py").write_text(textwrap.dedent("""\
        from lib.telemetry import emit, store

        def test_replay_of_an_event_nobody_classified():
            emit.emit("s", "tick", {"i": 1})
            taken = store.replay("s")
            assert (taken["inserted"], taken["failed"]) == (0, True)
        """))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTEST_ADDOPTS")}
    env["PYTHONPATH"] = TESTS_DIR
    child = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
         "--noconftest", "-p", "conftest", "test_sample.py"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    assert child.returncode != 0, child.stdout[-500:]
    report = child.stdout[child.stdout.index("ERROR at teardown of"):]
    assert "1 event(s) the export allowlist does not classify were written in this test" in report
    assert "'tick'" in report and "does not classify" in report
    assert "1 passed" in child.stdout


def test_a_row_a_contract_family_declares_passes_the_guard_and_no_other_row_does(
        tmp_path, _hold_event_writers_to_the_allowlist):
    """A contract family of the product declares, for the block in which its own writer stores
    them, the rows the export allowlist does not classify: by kind, a member and that member's
    value (lib/telemetry/acceptance.py, `fed_events`). Inside the declaration a row of that
    kind holding exactly that member is stored by the product's writer. A row of that kind is
    still refused inside the declaration when it holds the member at another value, when it
    holds another member nobody classified, when it holds the declared member beside a second
    member nobody classified, when it names the declared member twice, when another member of
    the row holds a value outside its class, when the member holds the declared value of
    another type, and when it is of another kind. Once the declaration has ended the row is
    refused again."""
    conn = store.open_scratch(tmp_path / "declared.sqlite")

    def layered(event_id, **changed) -> dict:
        return {**_stored("layer", "arc"), "event_id": event_id, **changed}

    def named_twice(event_id) -> dict:
        return layered(event_id, fields='{"verb": "classify", "layer": "arc", "layer": "arc"}')

    def refused(row: dict) -> None:
        with pytest.raises(AssertionError, match="does not classify"):
            store._insert_live_event(conn, row, "s", "origin")

    try:
        refused(layered("e-0"))
        with acceptance.fed_events(("gate", "layer", "arc")):
            assert store._insert_live_event(conn, layered("e-1"), "s", "origin") == (1, 0)
            for still_refused in (
                    layered("e-2", fields={"verb": "classify", "layer": "other"}),
                    _stored("unheard_of", 1) | {"event_id": "e-3"},
                    layered("e-4", fields={"verb": "classify", "layer": "arc", "unheard_of": 1}),
                    named_twice("e-8"),
                    layered("e-9", fields={"verb": 1, "layer": "arc"}),
                    layered("e-3", kind="check")):
                refused(still_refused)
        refused(layered("e-5"))
        with acceptance.fed_events(("gate", "unheard_of", 1)):
            assert store._insert_live_event(
                conn, _stored("unheard_of", 1) | {"event_id": "e-6"}, "s", "origin") == (1, 0)
            for other_type in (True, 1.0):
                refused(_stored("unheard_of", other_type) | {"event_id": "e-7"})
        assert _stored_events(conn) == 2
    finally:
        conn.close()
    assert len(_hold_event_writers_to_the_allowlist) == 10
    _hold_event_writers_to_the_allowlist.clear()
