"""Export, merge and round-trip check of telemetry records between machines.

Difficulty removed: each machine keeps its own record, and an analysis that spans machines
needs their rows in one record without duplicating a row, joining two machines' unrelated
tasks, or letting an old copy of a row overwrite a newer one.

An export is a gzip JSON-lines file created 0600: a header (the record's random origin,
taken_at, the version of every enumeration table, the fixture revision of the imported
causes, per-table row counts), then one line per row, grouped by table in MERGE_KEYS order,
with the row's own origin (null when the exporting record cannot resolve it). Text artifacts
and the free-text note of a cause row are exported only with `with_text`, the opt-in of a
transfer to text: True or False when the export is taken, and in the header True, False or
absent (an export taken before the member existed); anything else is refused. A default
export carries a versioned omission marker (OMITTED_NOTE) in a withheld note's place together
with the note's value binding, never the prose and never the opening (the binding salt), and
a merge fills a stored marker back only where an enriched export carries the text together
with the opening of that same stored binding, never replacing a stored real note. Text of a
note that is not yet stored is taken only together with the opening that proves it: text
alone is not a delivery of a withheld note. A causes line is read as a whole against the
stored row: the same origin and the same immutable content, and a state of the note (absent,
withheld or text) that agrees with what the record holds. Every other value a transfer
carries is classified by name in the versioned allowlist (lib/telemetry/allowlist.py): the
columns of the merged tables and the members of an event's payload. Every text a transfer
holds as JSON is read by one reader that takes a member named twice as no JSON. An export
checks each stored row against the allowlist before it projects anything, and a merge
checks each line, and either refuses a column, a kind of event or a member the allowlist does
not name, a value its class does not admit and a payload version it does not hold. So the
default export carries the note a
critique event holds inside its payload, and the reason a check event holds, as the omission
marker. A cause row, and the cause a critique event carries, are checked as a whole before
any write,
against the enumeration tables at the versions the row itself states: a value that is no
member at its version, a field without its version, a mechanism that contradicts the
`machinery_induced` flag, or the fixture's `unknown` mechanism on a row that is not a row of
the fixture this Core holds, each refuses the export. A task row names one opening: an epoch
found under two tasks, here or in the export, is refused. An epoch that ended in this record
is neither reopened nor ended again by a merge, and two different endings of one epoch refuse
the export; an ending the export carries is written whatever the order or the time of the
imports, so the final state of an epoch does not depend on either.
A merge reads the export twice, one line at a time: the
first pass validates the header and every line (table, columns, a row this record could not
store, table versions, per-table counts against the header, a merge key the export names
twice) and writes nothing; the second applies each row by its table's
merge key (MERGE_KEYS, the identity table of the record), store.MERGE_CHUNK_ROWS rows per
transaction, and stores a chunk only where its lines are the bytes the first pass checked.
An ignore-mode row is inserted when its key is absent; an upsert-mode row also
replaces the stored row, but only when the row and the stored row belong to the export's own
origin, that origin is not the receiving record's, and the export was taken after the newest
export of that origin merged before (merge_state). A row of unresolved origin is always
merged in ignore mode. Afterwards every imported event row a live row of the record
supersedes is deleted, as replay does. SQLite access stays in store.py; this module never
imports sqlite3.
A merge holds the record alone while it runs, and holds in the record (store.MergeUndo)
what each of its writes changes. One that fails before the one transaction that stores the
watermark and marks its writes kept takes its writes back and leaves the record as it was;
from that transaction on its writes stay whole, and a merge that ends keeps them. What a
merge that did not end (killed, power loss) left is taken back, or dropped where its writes
were already kept, by the next merge of that record before it stores anything. While a
record holds the rows of a merge that did not end (rows held for undo and no mark that keeps
them), it holds part of an export among its rows, and an export of it is refused and writes
no file; behind that mark its rows are one delivery and are exported.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import hmac
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from lib.telemetry import allowlist, cause, locks, store, tables

FORMAT = "telemetry-export/1"
# The lease that holds a record for one merge at a time is the lock file beside it.
MERGE_LOCK_SUFFIX = ".merge.lock"
# SQLite stores an integer from -SQLITE_INTEGER to SQLITE_INTEGER - 1; one outside that range
# cannot be written, whatever the column it is bound to.
SQLITE_INTEGER = 2 ** 63
EXPORT_MODE = 0o600
HEADER_FIELDS = ("format", "origin", "taken_at", "table_versions", "fixture_sha256", "counts")
# check-roundtrip holds a copy of the record, a second record of about its size and the export.
ROUNDTRIP_DISK_FACTOR = 3

_TASK_KEY = ("task_origin", "task_id", "task_epoch")

# The identity table of the record: each data table's merge key. Tasks come first, so a row
# naming a task key finds its task already merged.
MERGE_KEYS = {
    "tasks": ("origin", "task_id", "epoch"),
    "sessions": ("session_id",),
    "contours": ("contour_id",),
    "events": ("event_id",),
    "stages": _TASK_KEY + ("stage_index",),
    "difficulties": ("difficulty_id",),
    "reviews": ("review_id",),
    "spawns": ("spawn_id",),
    "token_usage": ("message_id",),
    "compactions": ("compaction_id",),
    "context_births": ("birth_id",),
    "judge_usage": ("usage_id",),
    "causes": ("cause_id",),
    "losses": ("session_id", "loss_mode"),
    "standing_surface": ("origin", "core_head"),
    "artifacts": ("sha256",),
}
MERGE_MODE = {
    "tasks": "upsert", "sessions": "upsert", "contours": "upsert", "stages": "upsert",
    "difficulties": "upsert", "reviews": "upsert", "spawns": "upsert", "token_usage": "upsert",
    "losses": "upsert", "standing_surface": "upsert",
    "events": "ignore", "compactions": "ignore", "context_births": "ignore", "judge_usage": "ignore",
    "causes": "ignore", "artifacts": "ignore",
}
LOCAL_ONLY = store.INTERNAL_TABLES | {"session_head_marks"}
TEXT_TABLES = frozenset({"artifacts"})
# The free-text note of a cause row (R3/R9 text boundary): a default export carries the
# omission marker in its place, never the prose and never the opening (the binding salt);
# only `--with-text` exports the text together with the opening, and a merge fills a stored
# marker back only where that opening proves the stored binding. The text members of an event's
# payload are withheld the same way (allowlist.EVENT_MEMBERS), without an opening.
TEXT_COLUMNS = {"causes": ("cause_note",)}
OPENING_COLUMNS = {"causes": ("note_binding_salt",)}
OMITTED_NOTE = cause.OMITTED_NOTE
# The columns that hold the state of a cause's note: the note itself (text, the omission marker
# or absent), the binding of a withheld note and the opening (the salt) a transfer that opted in
# to text carries with text. Every other column of a cause is immutable content.
NOTE_STATE_COLUMNS = frozenset({"cause_note", "note_binding", "note_binding_salt"})
# The members of a line of an export: the table, the origin the exporting record resolved for
# the row, and the row itself.
LINE_MEMBERS = frozenset({"table", "origin", "row"})
# The header members an export states beside the ones every export has carried.
OPTIONAL_HEADER_FIELDS = frozenset({"with_text", "payload_version"})
LOCAL_ROWID_COLUMNS = {"artifacts": ("artifact_id",)}
_TABLE_ORDER = {table: position for position, table in enumerate(MERGE_KEYS)}

# Column storing the enumeration-table version a value was validated against -> that table.
VERSION_COLUMNS = {
    "role_table_version": "roles",
    "phase_table_version": "phases",
    "loss_mode_table_version": "loss_modes",
    "cause_category_table_version": "categories",
    "mechanism_table_version": "registry",
    "functional_place_table_version": "places",
}


def _session_origin(column: str) -> str:
    return f"(SELECT s.origin FROM sessions AS s WHERE s.session_id = t.{column})"


def _event_origin(column: str) -> str:
    return ("(SELECT s.origin FROM events AS e JOIN sessions AS s ON s.session_id = e.session_id "
            f"WHERE e.event_id = t.{column})")


# The origin a row belongs to (the machine that recorded it), an SQL expression over the row
# aliased t; NULL when the record cannot resolve it.
ROW_ORIGIN = {
    "tasks": "t.origin",
    "sessions": "t.origin",
    "causes": "t.origin",
    "standing_surface": "t.origin",
    "stages": "t.task_origin",
    "artifacts": "t.task_origin",
    "events": _session_origin("session_id"),
    "losses": _session_origin("session_id"),
    "compactions": _session_origin("session_id"),
    "context_births": _session_origin("session_id"),
    "judge_usage": _session_origin("session_id"),
    "token_usage": f"COALESCE({_session_origin('session_id')}, t.task_origin)",
    "contours": f"COALESCE({_session_origin('parent_session')}, t.task_origin)",
    "difficulties": f"COALESCE({_event_origin('difficulty_id')}, {_session_origin('session_id')})",
    "reviews": f"COALESCE({_event_origin('review_id')}, {_session_origin('session_id')})",
    "spawns": f"COALESCE({_event_origin('spawn_id')}, {_session_origin('parent_session')})",
}


class Refused(Exception):
    """The export cannot be taken or merged as it is; the message names why."""


def undeclared_tables(conn) -> "list[str]":
    """Tables of the record that are neither merged by a key nor declared machine-local."""
    return [name for name in store.table_names(conn) if name not in MERGE_KEYS and name not in LOCAL_ONLY]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _instant(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(timezone.utc)


def _exported(table: str, row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in LOCAL_ROWID_COLUMNS.get(table, ())}


def _redacted(table: str, row: dict, with_text: bool, history: "dict | None" = None) -> dict:
    """The stored row as a transfer carries it: the text columns and the text members of an
    event's payload hold the omission marker and the opening (the binding salt) is withheld,
    the text carried only with `with_text` explicitly opted in. A stored row may hold text:
    its payload is checked as stored, before anything is projected."""
    if table == "events":
        reason = _payload_reason(row, True, history)
        if reason is not None:
            raise Refused(f"event {row.get('event_id')!r} {reason}")
        row = _carried_event(row, with_text)
    if with_text or table not in TEXT_COLUMNS:
        return row
    row = dict(row)
    for column in TEXT_COLUMNS[table]:
        if row.get(column) is not None:
            row[column] = OMITTED_NOTE
    for column in OPENING_COLUMNS.get(table, ()):
        row[column] = None
    return row


def _event_fields(row: dict) -> "dict | None":
    """The JSON object an event row's fields hold; None when they hold none, or a text that is
    no JSON object as one reader sees it: one that names a member twice, at any depth, is read
    by no value here (lib/telemetry/allowlist.py, json_value)."""
    try:
        fields = allowlist.json_value(row["fields"]) if row.get("fields") is not None else None
    except (TypeError, ValueError, RecursionError):
        fields = None
    return fields if isinstance(fields, dict) else None


def _column_violation(table: str, row: dict, with_text: bool = True) -> "str | None":
    """Why the allowlist refuses a row, column by column; None when every column the row carries
    is classified and admits its value. A stored row (the default) may hold text and an opening;
    a line of a transfer holds either only when that transfer opted in to text."""
    for column, value in row.items():
        reason = allowlist.column_violation(table, column, value, with_text)
        if reason is not None:
            return reason
    return None


def _note_leaked(table: str, row: dict, history: "dict | None" = None) -> bool:
    """Whether a line of a default export carries what a transfer that did not opt in to text
    withholds: text outside the omission marker, the opening of a note's binding, or a column, a
    kind of event, a member or a value the allowlist does not admit. Every column and the
    payload of an event are read here again as the transfer's reader sees them, not as the
    exporter meant them: a column that holds JSON is read whole, so a text that names a member
    twice carries no value here."""
    for column, value in row.items():
        cls = allowlist.column_class(table, column)
        if cls is None:
            return True
        if value is None or cls is allowlist.PAYLOAD:
            continue
        if cls.text:
            if not cause.is_omitted(value):
                return True
        elif cls.opening or not cls(value):
            return True
    return table == "events" and _payload_reason(row, False, history) is not None


def _payload_reason(row: dict, with_text: bool, history: "dict | None" = None) -> "str | None":
    """Why the allowlist refuses the payload of an event row, read in the text mode of a
    transfer (`with_text`); None when the row carries none that is refused. An event that
    holds no payload carries none, whatever member a writer could have put there; its kind is
    still one the allowlist classifies. The cause a critique event carries is read at the
    versions it states and held to the rules of a causes row in every transfer. The kind and
    the members are named; their values never."""
    kind = row.get("kind")
    if row.get("fields") is None:
        return None if allowlist.classified_kind(kind) else allowlist.payload_violation(kind, {}, with_text)
    fields = _event_fields(row)
    if fields is None:
        return "carries fields that are no JSON object"
    reason = allowlist.payload_violation(kind, fields, with_text)
    if reason is not None:
        return reason
    if kind == "critique" and all(fields.get(name) is not None for name in cause.CAUSE_FIELDS):
        return _transferred_cause_reason(fields, history)
    return None


def _carried_event(row: dict, with_text: bool) -> dict:
    """The valid event row with the payload a transfer carries: every member as stored and the
    omission marker in the place of text unless the transfer opted in to text."""
    fields = _event_fields(row)
    if fields is None:
        return row
    carried = allowlist.projected(row.get("kind"), fields, with_text)
    return {**row, "fields": json.dumps(carried, sort_keys=True, separators=(",", ":"))}


def export(record, out, with_text: bool = False, taken_at: "str | None" = None) -> dict:
    """Write the record's structured rows (and text artifacts with `with_text`) into the new file
    `out`, created 0600; the record is read quietly (store.read_record_quietly). A failed export
    leaves no file at `out`. A record that holds the rows of a merge that did not end is not
    exported: the rows it holds for undo are part of an export, not a delivery, and the export
    only reads the record, so the next merge takes them back first. `with_text` is the opt-in of
    the transfer to text, and is True or False and nothing else: a number, a text or None is not
    an opt-in this boundary reads. Returns the header."""
    if not isinstance(with_text, bool):
        raise Refused(f"with_text is the opt-in of a transfer to text, True or False alone, not "
                      f"{type(with_text).__name__}")
    out = Path(out)
    taken_at = taken_at or _now_iso()
    return store.read_record_quietly(record, lambda conn: _write_export(conn, out, with_text, taken_at),
                                     lambda: out.unlink(missing_ok=True))


def _write_export(conn, out: Path, with_text: bool, taken_at: str) -> dict:
    undeclared = undeclared_tables(conn)
    if undeclared:
        raise Refused(f"table(s) {undeclared} have no merge key and are not declared local-only")
    with store.read_snapshot(conn):
        # Read in the transaction the rows are read in, before any file is made: the refusal
        # leaves the record as it is, and what it holds for undo for the next merge.
        if store.unfinished_merge(conn):
            raise Refused("the record holds the rows of a merge that did not end: merge again, which "
                          "takes them back first, then export")
        origin = store.record_origin(conn)
        # The enumeration tables' history is read once for the whole export.
        history = tables.snapshot()
        names = [t for t in MERGE_KEYS if t in store.table_names(conn) and (with_text or t not in TEXT_TABLES)]
        header = {"format": FORMAT, "origin": origin, "taken_at": taken_at,
                  "table_versions": {name: tables.load(name).version for name in tables.TABLE_NAMES},
                  "fixture_sha256": sorted(store.fixture_revisions(conn)), "with_text": with_text,
                  "payload_version": allowlist.PAYLOAD_VERSION,
                  "counts": store.table_counts(conn, names)}
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, EXPORT_MODE)
        try:
            with os.fdopen(fd, "wb") as raw, gzip.open(raw, "wt", encoding="utf-8") as handle:
                handle.write(json.dumps(header, sort_keys=True) + "\n")
                for table in names:
                    for row_origin, row in store.export_rows(conn, table, ROW_ORIGIN[table]):
                        exported = _exported(table, row)
                        # The stored row is checked as stored, before anything is projected.
                        reason = (_column_violation(table, exported) or _enumerated_reason(table, exported, history)
                                  or (_transferred_cause_reason(exported, history) if table == "causes" else None))
                        if reason is not None:
                            raise Refused(f"{table} row {tuple(exported.get(key) for key in MERGE_KEYS[table])} "
                                          f"{reason}")
                        line = {"table": table, "origin": row_origin, "row":
                                _redacted(table, exported, with_text, history)}
                        handle.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
        except BaseException:
            out.unlink(missing_ok=True)
            raise
    return header


def _read_lines(path):
    """Yield every line of the export as the reader read it: its bytes and the value the one
    reader (lib/telemetry/allowlist.py, json_value) decoded them to, the header first. A line
    that names a JSON member twice, at any depth, is read by no value here: the export is
    refused as altered."""
    try:
        with gzip.open(path, "rb") as handle:
            raw = handle.readline()
            if not raw.strip():
                raise Refused(f"{path} is not a {FORMAT} export")
            try:
                yield raw, allowlist.json_value(raw.decode("utf-8"))
            except allowlist.RepeatedName:
                # A header that names the opt-in of a transfer to text twice, or any other
                # member, is read by no value here: a reader that kept the last name would
                # read an opt-in.
                raise Refused(f"{path} names one JSON member twice in its header: altered") from None
            for raw in handle:
                if raw.strip():
                    yield raw, allowlist.json_value(raw.decode("utf-8"))
    except allowlist.RepeatedName:
        raise Refused(f"{path} names one JSON member twice in a line: altered") from None
    except (EOFError, gzip.BadGzipFile, UnicodeDecodeError, ValueError) as err:
        raise Refused(f"{path} is truncated or corrupt: {err}") from None


def read_export(path):
    """Yield the export's header, then its row lines, one decoded line at a time. A line that
    names a JSON member twice, at any depth, is read by no value here: the export is refused
    as altered."""
    for _, line in _read_lines(path):
        yield line


def _header(path, header) -> dict:
    # The header was decoded by the one reader (_read_lines); the member it names twice was
    # refused there.
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise Refused(f"{path} is not a {FORMAT} export")
    # An export taken before the allowlist was versioned names no payload version; its lines are
    # checked member by member as a version 1 export is. A version this Core does not hold is
    # refused, as an unknown table version is.
    payload_version = header.get("payload_version", allowlist.PAYLOAD_VERSION)
    if type(payload_version) is not int or payload_version != allowlist.PAYLOAD_VERSION:
        raise Refused(f"{path}: the export's payload version {payload_version!r} is not held here, "
                      f"which holds {allowlist.PAYLOAD_VERSION}")
    missing = [field for field in HEADER_FIELDS if field not in header]
    if missing:
        raise Refused(f"{path}: the export header has no {missing}")
    unknown = sorted(set(header) - set(HEADER_FIELDS) - OPTIONAL_HEADER_FIELDS)
    if unknown:
        raise Refused(f"{path}: the export header carries {len(unknown)} member(s) this format "
                      "does not declare")
    if not isinstance(header["table_versions"], dict) or not isinstance(header["counts"], dict) \
            or not isinstance(header["fixture_sha256"], list):
        raise Refused(f"{path}: malformed export header")
    if not isinstance(header["origin"], str) or not header["origin"]:
        raise Refused(f"{path}: the export header's origin {header['origin']!r} is not a non-empty string")
    try:
        _instant(header["taken_at"])
    except (TypeError, ValueError, AttributeError):
        raise Refused(f"{path}: taken_at {header['taken_at']!r} is no time") from None
    # The opt-in of the transfer to text is a logical value. An export taken before the header
    # carried it withheld every text, so an absent member reads as False; a member that is
    # neither true nor false is no opt-in this boundary reads.
    with_text = header.get("with_text", False)
    if not isinstance(with_text, bool):
        raise Refused(f"{path}: the export header's with_text {with_text!r} is neither true nor false")
    header["with_text"] = with_text
    return header


class _Versions:
    """Refuses a table version the receiving Core's snapshot history does not hold."""

    def __init__(self):
        self.seen = {}

    def require(self, name: str, version) -> None:
        if (name, version) not in self.seen:
            self.seen[(name, version)] = tables.known_version(name, version)
        if not self.seen[(name, version)]:
            raise Refused(f"unknown version {version!r} of table {name!r}")


def _validate_note_line(conn, path, line: dict, columns) -> None:
    """The R9 note boundary of a causes line, checked before any write. The state of the note
    is read as a whole: the note (text, the omission marker or absent), the binding of a
    withheld note and the opening (the salt) that travels only with text. An opening without
    text is refused, whatever the record holds. A line that reaches a row this record does
    not hold delivers the cause: text is stored only with the opening that proves its own
    binding, and a binding without a note is refused. A line that reaches a stored row may
    change nothing here but fill a stored omission: it names the origin the row is stored
    under and the same immutable content, and its note state agrees with the stored one.
    A row of the fixture is held by every record that imported that fixture, each under
    the origin of its own import: for it the origin is not compared and the rest of the row
    is. Text offered to an absent note, text that differs from a stored real note, a wrong value
    under correct identifiers, an altered opening, a binding that is not the stored one and a
    row merged under another origin are refused. Where the opening is unavailable the stored
    omission stays withheld, and a line that carries less than the record holds (a marker for
    a stored text) changes nothing. A partial copy cannot erase text: the state columns are
    the only ones a line may differ in, and none of them is written by a merge but the fill
    of a stored omission. Immutable content is compared column by column where the line
    carries the column: a line of an older format that holds fewer columns names no conflict."""
    row = line["row"]
    cause_id = row["cause_id"]
    note = row.get("cause_note")
    salt, binding = row.get("note_binding_salt"), row.get("note_binding")
    offered = isinstance(note, str) and not cause.is_omitted(note)
    if not offered and salt is not None:
        raise Refused(f"{path}: cause {cause_id!r} carries the opening of a binding without text")
    stored = _stored_cause(conn, cause_id)
    if stored is None:
        if note is None and binding is not None:
            raise Refused(f"{path}: the first delivery of cause {cause_id!r} carries a binding "
                          "without a note")
        if offered:
            # A first full transfer verifies the binding too (R9): text alone, or text under an
            # opening that proves nothing, is unsolicited prose. The opening proves the note for
            # this field of this row under the origin the line names; under another origin, or
            # for another row, the same opening proves nothing.
            reason = cause.verify_note_binding(note, salt, binding, line.get("origin"), cause_id)
            if reason is not None:
                raise Refused(f"{path}: the first delivery of cause {cause_id!r} offers text "
                              f"that no opening proves: {reason}")
        return
    # The origin is content, with one exception: a row of the fixture is filed by every record
    # that imported that fixture, each under the origin of its own import.
    shared_fixture = _same_fixture_row(stored, row)
    if line.get("origin") != stored.get("origin") and not shared_fixture:
        raise Refused(f"{path}: cause {cause_id!r} is stored under origin {stored.get('origin')!r}, "
                      f"the export carries it under {line.get('origin')!r}")
    # A column the line does not carry is one its format did not hold: nothing of it is compared.
    content = set(columns) - NOTE_STATE_COLUMNS - ({"origin"} if shared_fixture else set())
    changed = sorted(column for column in set(row) & content if row[column] != stored.get(column))
    if changed:
        raise Refused(f"{path}: cause {cause_id!r} is stored here with other content in "
                      f"column(s) {changed}: immutable content conflicts")
    stored_note, stored_binding = stored.get("cause_note"), stored.get("note_binding")
    if stored_note is None:
        if note is None:
            return
        raise Refused(f"{path}: cause {cause_id!r} holds an absent optional note, not an "
                      f"omission; identifiers alone cannot fill it")
    if offered:
        if cause.is_omitted(stored_note):
            if salt is None:
                # No opening: nothing can be filled and the stored omission stays withheld.
                pass
            else:
                if stored_binding is None:
                    raise Refused(f"{path}: the stored omission of cause {cause_id!r} carries no "
                                  f"binding to prove the offered text")
                reason = cause.verify_note_binding(note, salt, stored_binding, stored.get("origin"),
                                                   cause_id)
                if reason is not None:
                    raise Refused(f"{path}: the opening of cause {cause_id!r} does not prove the "
                                   f"stored binding: {reason}")
        else:
            # A stored real note is never replaced. Where the record holds its opening too, a
            # text under an opening that proves nothing for the stored binding is not its delivery.
            if salt is not None and stored_binding is not None:
                reason = cause.verify_note_binding(note, salt, stored_binding, stored.get("origin"),
                                                   cause_id)
                if reason is not None:
                    raise Refused(f"{path}: the opening of cause {cause_id!r} does not prove the "
                                   f"stored binding: {reason}")
            if note != stored_note:
                raise Refused(f"{path}: a stored real note is never replaced; cause {cause_id!r} "
                              f"offers a different text")
    if binding is not None and stored_binding is not None and binding != stored_binding:
        raise Refused(f"{path}: cause {cause_id!r} is stored here under another binding: the "
                      "binding of a note is never replaced")


def _same_fixture_row(stored: dict, row: dict) -> bool:
    """Whether `row` is the fixture row this record holds: a row of the fixture this Core holds
    by its content — the digest, the index and the id that is a function of the two — and the
    same one as the stored row. Labels alone name no fixture row. The id of a fixture row is a
    function of that content and that index alone, so each record that imported the fixture
    holds the row under the origin of its own import. A merge keeps the stored copy and
    compares the rest of the row as it does for any other."""
    return (stored.get("fixture_sha256") is not None
            and row.get("fixture_sha256") == stored["fixture_sha256"]
            and row.get("fixture_row") == stored.get("fixture_row")
            and _fixture_row(row) is not None)


def _stored_cause(conn, cause_id) -> "dict | None":
    """The stored causes row by its id, column by column; None when this record holds no such
    cause."""
    cursor = conn.execute("SELECT * FROM causes WHERE cause_id = ?", (cause_id,))
    row = cursor.fetchone()
    return None if row is None else {name: value for name, value in zip((d[0] for d in cursor.description), row)}


def _member_at(name: str, value, version, history: "dict | None" = None) -> bool:
    """True when `value` is a member of `name` at `version`, one retired since included. The
    version is the integer the record stores; a value of another type names no version."""
    if type(version) is not int:
        return False
    at = (tables.snapshot() if history is None else history).get(name, {}).get(str(version), {})
    return isinstance(value, str) and value in at.get("members", ())


def _enumerated_reason(table: str, row: dict, history: "dict | None" = None) -> "str | None":
    """Why a row of a table with enumerated columns is refused; None when every enumerated
    value the row carries is a member of its table at the version the row itself states. A
    value without its version is a field whose state is unknown. The value is never named."""
    for column, (name, version_column) in store.ENUM_COLUMNS.get(table, {}).items():
        value, version = row.get(column), row.get(version_column)
        if value is not None and not _member_at(name, value, version, history):
            return f"{column} is not a member of {name} at the {version_column} the row states"
    return None


def _fixture_provenance() -> str:
    from lib.telemetry import align

    return align.SOURCE


_FIXTURE: dict = {}


def _fixture_row(row: dict) -> "dict | None":
    """The row of the historical fixture that a causes row naming the fixture names, None when
    it is no row of the fixture this Core holds (another content, no such index, another id)."""
    from lib.telemetry import align

    path = align.fixture_path(".jsonl")
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _FIXTURE.get("key") != key:
        _FIXTURE.update(key=key, loaded=(align.sha256_file(path), align.read_jsonl(path)))
    digest, rows = _FIXTURE["loaded"]
    index = row.get("fixture_row")
    if (row.get("fixture_sha256") != digest or not isinstance(index, int) or isinstance(index, bool)
            or not 0 <= index < len(rows)):
        return None
    if row.get("cause_id") != align.fixture_cause_id(digest, index):
        return None
    return rows[index]


def _transferred_cause_reason(row: dict, history: "dict | None" = None) -> "str | None":
    """Why a transferred cause row is refused; None when it is valid (R9: the declared format
    and every structured R3 field are validated before any write). Each enumerated field is
    read at the table version the row itself states, so a row written under an earlier table
    stays valid, and a value absent at that version, or a field without its version, is
    refused. The rules between the fields are those of creation (cause.validate_cause). The
    one privilege of the historical fixture, an induced cause whose mechanism is `unknown`,
    is granted by content — a row that is a fixture row of the fixture this Core holds, field
    for field — never by a row's claim to the fixture's provenance. The labels of a fixture row
    are read on every row that carries them: an ordinary row that carries them, and a row of the
    fixture offered a note, which no record holds for it, are refused. A category is refused
    unless its note or the omission marker travels with it in the same export. `history`, the
    enumeration tables' snapshot history read once by the caller, spares a read of the tables
    per row."""
    fields = {name: row.get(name) for name in cause.CAUSE_FIELDS}
    versions = {}
    for field, (name, column) in cause.VERSION_FIELDS.items():
        version = row.get(column)
        if str(version) not in (tables.snapshot() if history is None else history).get(name, {}) \
                or type(version) is not int:
            return f"{column}: {version!r} is no version of {name}; the state of {field} is unknown"
        versions[field] = version
    machinery, mechanism, place = (fields[name] for name in ("machinery_induced", "mechanism",
                                                             "functional_place"))
    if machinery not in (0, 1):
        return f"machinery_induced: must be 0 or 1, got {machinery!r}"
    fixture = None
    if row.get("fixture_sha256") is not None or row.get("fixture_row") is not None:
        # The labels of a fixture row name one of its rows, whatever else the row claims. An
        # ordinary row that carries them would take the exception from the origin of a stored
        # row, which is the fixture row's, and one with a digest of its own would enter the
        # fixture revisions the record holds.
        fixture = _fixture_row(row)
        if fixture is None:
            return ("the row carries the labels of a row of the fixture and is no row of the "
                    "fixture this Core holds")
    if row.get("imported") == 1 and row.get("provenance") == _fixture_provenance():
        if fixture is None:
            return ("provenance: the row claims the historical fixture and is no row of the "
                    "fixture this Core holds")
        held = {"cause_category": fixture["category"], "machinery_induced": fixture["machinery_induced"],
                "mechanism": fixture["mechanism"], "functional_place": fixture["functional_place"]}
        if any(fields[name] != held[name] for name in cause.CAUSE_FIELDS):
            return "a row that claims the historical fixture with fields the fixture does not hold"
    if fixture is not None and row.get("cause_note") is not None:
        # A row of the fixture holds no note in any record: one of the rows records share
        # would come to hold a note of its own, and its absence would read as a withholding.
        return "cause_note: a row of the fixture holds no note, and one is offered to it"
    for field in ("cause_category", "functional_place"):
        name, version = cause.VERSION_FIELDS[field][0], versions[field]
        if not _member_at(name, fields[field], version, history):
            return f"{field}: {fields[field]!r} is not a member of {name} at version {version}"
    note = row.get("cause_note")
    if isinstance(note, str) and not cause.is_omitted(note) and not note.strip():
        # As creation reads a note (cause.complete_cause): a blank text is no note. Carried as
        # text it would count as the note a category needs, and projected it would read as a
        # withheld note that never was.
        return ("cause_note: an empty or blank text is no note; an absent optional note is null, "
                f"and a cause of category {cause.OTHER_CATEGORY!r} needs the text of its note")
    if fields["cause_category"] == cause.OTHER_CATEGORY and note is None:
        return (f"cause_note: required when cause_category is {cause.OTHER_CATEGORY!r}; the row "
                "carries neither a note nor the omission marker")
    if machinery == 0:
        return (None if mechanism == cause.NO_MECHANISM else
                f"mechanism: must be {cause.NO_MECHANISM!r} when machinery_induced is false, got {mechanism!r}")
    if mechanism == cause.UNKNOWN_MECHANISM:
        if fixture is None:
            return (f"mechanism: {cause.UNKNOWN_MECHANISM!r} belongs to the historical fixture alone; "
                    "a cause outside it names a registry id")
        return None
    if mechanism == cause.NO_MECHANISM:
        return f"mechanism: a registry id is required when machinery_induced is true, got {mechanism!r}"
    if not _member_at("registry", mechanism, versions["mechanism"], history):
        return (f"mechanism: {mechanism!r} is not a member of registry at version "
                f"{versions['mechanism']}; a registry id is required when machinery_induced is true")
    # A registry entry's place is fixed when the entry is added: the tables grow and retire
    # members and never edit one, so the entry's place now is its place at the row's version.
    expected = cause.registry_place(mechanism)
    return (None if place == expected else
            f"functional_place: must be {expected!r}, the place of registry entry {mechanism!r}, got {place!r}")


# The statuses in which an epoch has ended. The product ends an epoch only from `open`
# (lib/telemetry/sync.py), so none of them is ever left again. `ambiguous` is an end at one
# time by a resolution and by an abandonment, whose kind the record cannot order.
TERMINAL_TASK_STATUSES = frozenset({"resolved", "abandoned", "ambiguous"})


def _validate_task_line(conn, path, row: dict, bindings: dict, keys: set) -> None:
    """The opening a transferred task row names (R1, R9), checked before any write. The epoch is
    the id of the opening event and names one task of one origin: an export that names one task
    and epoch twice, or one epoch under two tasks, counts one opening twice. An epoch ends by
    one act: a second, different ending of an epoch that already ended here is conflicting
    content. The epoch against the tasks of this record is _validate_task_epochs, which runs
    once the export has named them all."""
    binding = (row["origin"], row["task_id"])
    epoch = row["epoch"]
    key = binding + (epoch,)
    if key in keys:
        raise Refused(f"{path}: the export names task {binding} epoch {epoch!r} more than once")
    keys.add(key)
    if bindings.setdefault(epoch, binding) != binding:
        raise Refused(f"{path}: epoch {epoch!r} names task {bindings[epoch]} and {binding} in this "
                      f"export: one opening is one epoch")
    if row.get("status") not in TERMINAL_TASK_STATUSES:
        return
    stored = conn.execute("SELECT status FROM tasks WHERE origin IS ? AND task_id IS ? AND epoch IS ?",
                          (*binding, epoch)).fetchone()
    if stored and stored[0] in TERMINAL_TASK_STATUSES and stored[0] != row["status"]:
        raise Refused(f"{path}: task {binding} epoch {epoch!r} is {stored[0]} in this record and "
                      f"{row['status']} in the export: an epoch ends by one act")


def _validate_task_epochs(conn, path, bindings: dict) -> None:
    """No task of this record holds an epoch the export names under another task. The product
    reads a task by its epoch alone (lib/telemetry/sync.py, _task_row), so such a record would
    answer with either of two tasks."""
    for origin, task_id, epoch in conn.execute("SELECT origin, task_id, epoch FROM tasks"):
        if epoch in bindings and (origin, task_id) != bindings[epoch]:
            raise Refused(f"{path}: epoch {epoch!r} is the opening of task {(origin, task_id)} in this "
                          f"record and of {bindings[epoch]} in the export: one opening is one epoch")


def _apply_task_row(conn, row: dict, upsert: bool, source: str, undo: "store.MergeUndo") -> tuple:
    """The task row as a merge may write it, and whether it may replace the stored row. An ending
    this record holds is kept whole, as the product keeps it (lib/telemetry/importer.py), so a
    later export does not reopen the epoch or end it again; an ending the export carries is
    written while this record still shows the epoch open and the row is the export's own (a row
    of another origin changes nothing here, as in the rest of the merge), whether or not the rest
    of the row may replace the stored one, so that the outcome does not depend on the order or
    the time of the imports."""
    key = (row["origin"], row["task_id"], row["epoch"])
    stored = conn.execute("SELECT status, ended_at FROM tasks WHERE origin = ? AND task_id = ? "
                          "AND epoch = ?", key).fetchone()
    if stored is None:
        return row, upsert
    if stored[0] in TERMINAL_TASK_STATUSES:
        return {**row, "status": stored[0], "ended_at": stored[1]}, upsert
    if row.get("status") in TERMINAL_TASK_STATUSES and row["origin"] == source:
        store.update_row(conn, undo, "tasks", ("origin", "task_id", "epoch"),
                         {"status": row["status"], "ended_at": row.get("ended_at")},
                         "origin = ? AND task_id = ? AND epoch = ?", key)
    return row, upsert


def _file_identity(path) -> tuple:
    """What names the export file and its content as last written: its device and inode, its
    size and its modification time in nanoseconds."""
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class _Keys:
    """The merge keys one export names, held in a table of the connection's own temporary
    database: outside the record, which the first pass does not write, and outside Python
    memory, which stays the same whatever the size of the export."""

    def __init__(self, conn):
        conn.execute("CREATE TEMP TABLE export_keys (key TEXT PRIMARY KEY) WITHOUT ROWID")
        self.conn = conn

    def add(self, table: str, row: dict) -> bool:
        """Hold the merge key of `row`; False when the export named it before."""
        key = json.dumps([table, *(row[name] for name in MERGE_KEYS[table])], separators=(",", ":"))
        return self.conn.execute("INSERT INTO temp.export_keys (key) VALUES (?) "
                                 "ON CONFLICT DO NOTHING", (key,)).rowcount == 1

    def close(self) -> None:
        self.conn.execute("DROP TABLE IF EXISTS temp.export_keys")


def _chunks(lines, fresh: bool, source: str):
    """The row lines of an export as both passes of a merge read them: one chunk per run of one
    table and merge mode, of at most store.MERGE_CHUNK_ROWS lines. A line's mode is fixed by the
    line alone: a row replaces stored rows in a fresh merge alone, and only a row of the
    export's own origin. Each chunk comes with the SHA-256 of its lines' bytes in their order,
    so the second pass stores a chunk only where it read the bytes the first pass checked."""
    held, digest = [], hashlib.sha256()
    table = mode = None
    for raw, line in lines:
        name = line.get("table") if isinstance(line, dict) else None
        replace = (fresh and isinstance(name, str) and MERGE_MODE.get(name) == "upsert"
                   and line.get("origin") == source)
        if held and (name != table or replace != mode):
            yield table, mode, held, digest.digest()
            held, digest = [], hashlib.sha256()
        table, mode = name, replace
        held.append(line)
        digest.update(raw)
        if len(held) >= store.MERGE_CHUNK_ROWS:
            yield table, mode, held, digest.digest()
            held, digest = [], hashlib.sha256()
    if held:
        yield table, mode, held, digest.digest()


def _validate(conn, path) -> tuple:
    """The first pass: every check a merge makes, over the whole export, before any write.
    Returns the header, whether the export is fresh (its own rows replace stored ones), the
    digest of every chunk of lines it checked and the identity of the file as it read it."""
    lines = _read_lines(path)
    identity = _file_identity(path)
    header = _header(path, next(lines)[1])
    versions = _Versions()
    for name, version in header["table_versions"].items():
        versions.require(name, version)
    theirs = set(header["fixture_sha256"])
    ours = store.fixture_revisions(conn)
    if len(theirs) > 1 or (theirs and ours and theirs != ours):
        raise Refused(f"fixture revision {sorted(theirs)} differs from this record's {sorted(ours)}")
    columns: "dict[str, set[str]]" = {}
    counts: "dict[str, int]" = {}
    bindings: "dict[str, tuple]" = {}
    task_keys: set = set()
    # The enumeration tables' history is read once for the whole export.
    history = tables.snapshot()
    with_text = header["with_text"]
    # A row of the export's own origin replaces a stored row only when the export is fresh:
    # its origin is not this record's, and it was taken after the newest export of that origin
    # merged before (merge_state).
    source = header["origin"]
    watermark = store.merge_watermark(conn, source)
    fresh = source != store.record_origin(conn) and (
        watermark is None or _instant(header["taken_at"]) > _instant(watermark))
    required: "dict[str, tuple]" = {}
    digests = []
    keys = _Keys(conn)
    try:
        last = -1
        for _, _, held, digest in _chunks(lines, fresh, source):
            digests.append(digest)
            for line in held:
                table = line.get("table") if isinstance(line, dict) else None
                if table not in MERGE_KEYS:
                    raise Refused(f"table {table!r} has no merge key here")
                if _TABLE_ORDER[table] < last:
                    raise Refused(f"table {table!r} out of order in the export")
                last = _TABLE_ORDER[table]
                row = line.get("row")
                if not isinstance(row, dict):
                    raise Refused(f"a {table} line has no row")
                if "origin" not in line:
                    raise Refused(f"a {table} line has no origin")
                # A line carries the three members this format declares, and the origin it names
                # is an identifier or nothing: a member or a value the format does not name is
                # refused here.
                if set(line) != LINE_MEMBERS:
                    raise Refused(f"{path}: a {table} line carries member(s) other than "
                                  f"{sorted(LINE_MEMBERS)}")
                if line["origin"] is not None and not allowlist.IDENT(line["origin"]):
                    raise Refused(f"{path}: a {table} line carries an origin that is no identifier")
                if table == "causes" and line["origin"] != row.get("origin"):
                    raise Refused(f"{path}: a causes line carries its row under another origin "
                                  "than the row names")
                missing_keys = [k for k in MERGE_KEYS[table] if k not in row]
                if missing_keys:
                    raise Refused(f"a {table} row has no merge-key column(s) {missing_keys}")
                null_keys = [k for k in MERGE_KEYS[table] if row[k] is None]
                if null_keys:
                    raise Refused(f"a {table} row holds NULL in its merge-key column(s) {null_keys}: "
                                  "a row without its key cannot be told from another")
                if table not in columns:
                    columns[table] = store.table_columns(conn, table)
                unknown = set(row) - columns[table]
                if unknown:
                    raise Refused(f"{table} has no column(s) {sorted(unknown)} here")
                # A row this record could not store is refused here, not left to an insert that
                # would fail after rows before it were written.
                if table not in required:
                    required[table] = store.required_columns(conn, table)
                needed, never_null = required[table]
                absent = [c for c in needed if c not in row]
                null = sorted(c for c in never_null if c in row and row[c] is None)
                if absent or null:
                    raise Refused(f"a {table} row carries no value for required column(s) {absent} "
                                  f"and NULL in {null}; the record stores no such row")
                wide = sorted(c for c, v in row.items()
                              if type(v) is int and not -SQLITE_INTEGER <= v < SQLITE_INTEGER)
                if wide:
                    raise Refused(f"{path}: a {table} row carries an integer outside the range the "
                                  f"record stores in column(s) {wide}")
                reason = (_column_violation(table, row, with_text) or _enumerated_reason(table, row, history))
                if reason is not None:
                    raise Refused(f"{path}: a {table} row {reason}")
                for column, name in VERSION_COLUMNS.items():
                    if row.get(column) is not None:
                        versions.require(name, row[column])
                if table == "events":
                    reason = _payload_reason(row, with_text, history)
                    if reason is not None:
                        raise Refused(f"{path}: event {row.get('event_id')!r} {reason}")
                if table == "causes":
                    reason = _transferred_cause_reason(row, history)
                    if reason is not None:
                        raise Refused(f"{path}: cause {row.get('cause_id')!r}: {reason}")
                if table == "tasks":
                    _validate_task_line(conn, path, row, bindings, task_keys)
                if table in TEXT_COLUMNS:
                    _validate_note_line(conn, path, line, columns[table])
                if not keys.add(table, row):
                    key = tuple(row[name] for name in MERGE_KEYS[table])
                    raise Refused(f"{path}: the export names a row of {table} with the key {key} "
                                  "more than once")
                counts[table] = counts.get(table, 0) + 1
        declared = {table: n for table, n in header["counts"].items() if n}
        if counts != declared:
            raise Refused(f"{path} holds {counts} rows, its header declares {declared}: "
                          "truncated or altered")
        _validate_task_epochs(conn, path, bindings)
    finally:
        keys.close()
    if _file_identity(path) != identity:
        raise Refused(f"{path} changed while it was read: take one export and merge that")
    return header, fresh, digests, identity


def _apply(conn, path, source: str, fresh: bool, checked: tuple, undo: "store.MergeUndo") -> int:
    """The second pass: apply the rows table by table, at most store.MERGE_CHUNK_ROWS held at
    once, each chunk only where its lines are the bytes the first pass checked. An offered note
    is filled row by row, as its line is reached, and only where its opening proves the binding
    the record holds at that moment. `undo` holds what every write changes, for the merge to take
    back when it fails. Returns the count of stored omission markers filled from this export."""
    identity, digests = checked
    if _file_identity(path) != identity:
        raise Refused(f"{path} changed after it was checked: nothing of it was stored; take one "
                      "export and merge that")
    lines = _read_lines(path)
    next(lines)
    filled = 0
    stored = 0
    for table, replace, held, digest in _chunks(lines, fresh, source):
        if stored == len(digests) or not hmac.compare_digest(digest, digests[stored]):
            raise Refused(f"{path} changed after it was checked: its rows from {table} on are "
                          "not the rows that were checked, and none of them was stored")
        for line in held:
            row = line["row"]
            if (table in TEXT_COLUMNS and row.get("note_binding_salt") is not None
                    and isinstance(row.get("cause_note"), str) and not cause.is_omitted(row["cause_note"])):
                for marker in (OMITTED_NOTE,) + cause.LEGACY_OMITTED_NOTES:
                    # An omission this Core withheld, or one withheld before the marker carried
                    # its version, is filled alike where its stored binding is proven: here,
                    # by the opening, against the binding the record holds now.
                    binding, origin = store.stored_note_binding(conn, row["cause_id"], marker)
                    if binding is not None:
                        if cause.verify_note_binding(row["cause_note"], row.get("note_binding_salt"),
                                                     binding, origin, row["cause_id"]) is None:
                            filled += store.fill_omitted_note(
                                conn, row["cause_id"], row["cause_note"], row.get("note_binding_salt"),
                                binding, marker, undo)
                        break
            if table == "tasks":
                line["row"], replace = _apply_task_row(conn, line["row"], replace, source, undo)
        owner = (ROW_ORIGIN[table], source) if replace else None
        store.merge_rows(conn, table, [line["row"] for line in held], MERGE_KEYS[table],
                         "upsert" if replace else "ignore", owner=owner, undo=undo)
        stored += 1
    if stored != len(digests):
        raise Refused(f"{path} changed after it was checked: it holds fewer rows now")
    return filled


@contextlib.contextmanager
def _one_merge_at_a_time(conn):
    """Hold the record for one merge alone: the lease on the lock file beside it, held by this
    process and released when the merge ends. A second merge of the same record is refused while
    the first runs, since a merge takes back what an interrupted one left. A record without a
    file is its one connection's own."""
    file = store.record_file(conn)
    if file is None:
        yield None
        return
    with locks.lease(Path(file).with_name(Path(file).name + MERGE_LOCK_SUFFIX)) as held:
        if held is None:
            raise Refused(f"another merge of the record {file} is running: wait for it to end, "
                          "then merge again")
        yield held


def merge(conn, path) -> dict:
    """Merge the export at `path` into the record behind the writable `conn`. Returns the
    origin, whether the export was fresh (its own rows replace stored ones), the rows added
    per table, the imported rows superseded, the stored omission markers an enriched export
    filled and the rows this merge took back from one that was interrupted before it.
    Raises Refused before writing anything of the export. A merge that fails before the one
    transaction that stores the watermark and marks its writes kept stores nothing of the
    export: its writes are taken back before the error is raised, and what cannot be taken
    back at that moment stays held in the record, for the next merge to take back first. A
    merge that fails after that transaction keeps its export whole, and the next merge drops
    the rows it was held for; the error is raised either way."""
    with _one_merge_at_a_time(conn):
        undo = store.MergeUndo(conn)
        undone = undo.begin()
        try:
            header, fresh, digests, identity = _validate(conn, path)
            source = header["origin"]
            names = [t for t in MERGE_KEYS if t in store.table_names(conn)]
            before = store.table_counts(conn, names)
            filled = _apply(conn, path, source, fresh, (identity, digests), undo)
            superseded = store.delete_superseded_imported_events(conn, undo)
            after = store.table_counts(conn, names)
            undo.finish((source, header["taken_at"]) if fresh else None)
        except BaseException:
            undo.restore()
            raise
    return {"origin": source, "fresh": fresh, "superseded": superseded, "notes_filled": filled,
            "undone": undone,
            "added": {t: after[t] - before[t] for t in names if after[t] != before[t]}}


def _record_bytes(record: Path) -> int:
    return sum(part.stat().st_size for part in (record, record.with_name(record.name + "-wal")) if part.exists())


def check_roundtrip(workdir, record) -> dict:
    """Copy the record (opened read-only) into `workdir` with the backup API, export the copy,
    merge the export twice into a new record under `workdir`, and compare the row counts per
    table. ok is false on a count mismatch, a row the second merge added, a text row in the
    export, or a line of the export that carries text a default export withholds or a value
    the allowlist does not admit (_note_leaks reads every line again as a reader of the
    transfer would), or a line of another shape than this format declares. Refuses when
    `workdir`'s disk has less free space than ROUNDTRIP_DISK_FACTOR times the record. Writes
    nothing outside `workdir`. The text rows and the leaks are counted in one streaming pass
    over every line of the export, read again as a reader of the transfer would read it."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    record = Path(record)
    needed, free = ROUNDTRIP_DISK_FACTOR * _record_bytes(record), shutil.disk_usage(workdir).free
    if free < needed:
        raise Refused(f"check-roundtrip needs {needed} bytes free under {workdir}, {free} are")
    store.backup_record(record, workdir / "copy.sqlite")
    export_path = workdir / "export.jsonl.gz"
    header = export(workdir / "copy.sqlite", export_path)
    second = store.open_scratch(workdir / "second.sqlite")
    try:
        first = merge(second, export_path)
        again = merge(second, export_path)
        counts = store.table_counts(second, header["counts"])
    finally:
        second.close()
    expected = header["counts"]
    mismatches = {t: {"exported": expected[t], "merged": counts[t]} for t in expected if counts[t] != expected[t]}
    # One streaming pass reads the export to its last line and counts both: the reader here is
    # the same stream, which a first count would spend (a second count over it then read no line
    # and found no leak).
    lines = read_export(export_path)
    next(lines)
    history = tables.snapshot()
    text_rows = note_leaks = 0
    for line in lines:
        table, row = line["table"], line["row"]
        if table in TEXT_TABLES:
            text_rows += 1
        if (set(line) != LINE_MEMBERS or (line["origin"] is not None and not allowlist.IDENT(line["origin"]))
                or (table == "causes" and line["origin"] != row.get("origin"))
                or _note_leaked(table, row, history)):
            note_leaks += 1
    return {"ok": not mismatches and not again["added"] and not text_rows and not note_leaks,
            "mismatches": mismatches,
            "first_merge_added": first["added"], "second_merge_added": again["added"], "text_rows": text_rows,
            "note_leaks": note_leaks, "export": str(export_path)}
