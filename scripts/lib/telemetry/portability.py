"""Export, merge and round-trip check of telemetry records between machines.

Difficulty removed: each machine keeps its own record, and an analysis that spans machines
needs their rows in one record without duplicating a row, joining two machines' unrelated
tasks, or letting an old copy of a row overwrite a newer one.

An export is a gzip JSON-lines file created 0600: a header (the record's random origin,
taken_at, the version of every enumeration table, the fixture revision of the imported
causes, per-table row counts), then one line per row, grouped by table in MERGE_KEYS order,
with the row's own origin (null when the exporting record cannot resolve it). Text artifacts
and the free-text note of a cause row are exported only with `with_text`; a default export
carries the omission marker (OMITTED_NOTE) in a withheld note's place together with the
note's value binding, never the prose and never the opening (the binding salt), and a merge
fills a stored marker back only where an enriched export carries the text together with the
opening of that same stored binding, never replacing a stored real note.
A merge reads the export twice, one line at a time: the
first pass validates the header and every line (table, columns, table versions, per-table
counts against the header) and writes nothing; the second applies each row by its table's
merge key (MERGE_KEYS, the identity table of the record), store.MERGE_CHUNK_ROWS rows per
transaction. An ignore-mode row is inserted when its key is absent; an upsert-mode row also
replaces the stored row, but only when the row and the stored row belong to the export's own
origin, that origin is not the receiving record's, and the export was taken after the newest
export of that origin merged before (merge_state). A row of unresolved origin is always
merged in ignore mode. Afterwards every imported event row a live row of the record
supersedes is deleted, as replay does. SQLite access stays in store.py; this module never
imports sqlite3.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from lib.telemetry import cause, store, tables

FORMAT = "telemetry-export/1"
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
# marker back only where that opening proves the stored binding.
TEXT_COLUMNS = {"causes": ("cause_note",)}
OPENING_COLUMNS = {"causes": ("note_binding_salt",)}
OMITTED_NOTE = cause.OMITTED_NOTE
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


def _redacted(table: str, row: dict, with_text: bool) -> dict:
    """The row as a default export carries it: free-text columns hold the omission marker and
    the opening (the binding salt) is withheld, the text carried only with `with_text`
    explicitly opted in."""
    if with_text or table not in TEXT_COLUMNS:
        return row
    row = dict(row)
    for column in TEXT_COLUMNS[table]:
        if row.get(column) is not None:
            row[column] = OMITTED_NOTE
    for column in OPENING_COLUMNS.get(table, ()):
        row[column] = None
    return row


def export(record, out, with_text: bool = False, taken_at: "str | None" = None) -> dict:
    """Write the record's structured rows (and text artifacts with `with_text`) into the new file
    `out`, created 0600; the record is read quietly (store.read_record_quietly). A failed export
    leaves no file at `out`. Returns the header."""
    out = Path(out)
    taken_at = taken_at or _now_iso()
    return store.read_record_quietly(record, lambda conn: _write_export(conn, out, with_text, taken_at),
                                     lambda: out.unlink(missing_ok=True))


def _write_export(conn, out: Path, with_text: bool, taken_at: str) -> dict:
    undeclared = undeclared_tables(conn)
    if undeclared:
        raise Refused(f"table(s) {undeclared} have no merge key and are not declared local-only")
    with store.read_snapshot(conn):
        origin = store.record_origin(conn)
        names = [t for t in MERGE_KEYS if t in store.table_names(conn) and (with_text or t not in TEXT_TABLES)]
        header = {"format": FORMAT, "origin": origin, "taken_at": taken_at,
                  "table_versions": {name: tables.load(name).version for name in tables.TABLE_NAMES},
                  "fixture_sha256": sorted(store.fixture_revisions(conn)), "with_text": with_text,
                  "counts": store.table_counts(conn, names)}
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, EXPORT_MODE)
        try:
            with os.fdopen(fd, "wb") as raw, gzip.open(raw, "wt", encoding="utf-8") as handle:
                handle.write(json.dumps(header, sort_keys=True) + "\n")
                for table in names:
                    for row_origin, row in store.export_rows(conn, table, ROW_ORIGIN[table]):
                        line = {"table": table, "origin": row_origin, "row":
                                _redacted(table, _exported(table, row), with_text)}
                        handle.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
        except BaseException:
            out.unlink(missing_ok=True)
            raise
    return header


def _header(path, text: str) -> dict:
    try:
        header = json.loads(text)
    except ValueError:
        header = None
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise Refused(f"{path} is not a {FORMAT} export")
    missing = [field for field in HEADER_FIELDS if field not in header]
    if missing:
        raise Refused(f"{path}: the export header has no {missing}")
    if not isinstance(header["table_versions"], dict) or not isinstance(header["counts"], dict) \
            or not isinstance(header["fixture_sha256"], list):
        raise Refused(f"{path}: malformed export header")
    if not isinstance(header["origin"], str) or not header["origin"]:
        raise Refused(f"{path}: the export header's origin {header['origin']!r} is not a non-empty string")
    try:
        _instant(header["taken_at"])
    except (TypeError, ValueError, AttributeError):
        raise Refused(f"{path}: taken_at {header['taken_at']!r} is no time") from None
    return header


def read_export(path):
    """Yield the export's header, then its row lines, one decoded line at a time."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            yield _header(path, handle.readline())
            for line in handle:
                if line.strip():
                    yield json.loads(line)
    except (EOFError, gzip.BadGzipFile, UnicodeDecodeError, json.JSONDecodeError) as err:
        raise Refused(f"{path} is truncated or corrupt: {err}") from None


class _Versions:
    """Refuses a table version the receiving Core's snapshot history does not hold."""

    def __init__(self):
        self.seen = {}

    def require(self, name: str, version) -> None:
        if (name, version) not in self.seen:
            self.seen[(name, version)] = tables.known_version(name, version)
        if not self.seen[(name, version)]:
            raise Refused(f"unknown version {version!r} of table {name!r}")


def _validate_note_line(conn, path, line: dict) -> None:
    """The R9 note boundary of a causes line, checked before any write: an offered text with
    its opening must prove itself against the stored row's binding; a conflict with a stored
    real note, a wrong value under correct identifiers, an altered opening, a replaced binding
    and a row merged under another origin are refused. Where the opening is unavailable the
    stored omission stays withheld."""
    row = line["row"]
    note = row.get("cause_note")
    if note is None or note == OMITTED_NOTE:
        return
    stored = conn.execute("SELECT cause_note, note_binding, origin FROM causes WHERE cause_id = ?",
                         (row["cause_id"],)).fetchone()
    if stored is None:
        # A first delivery: the opening travels with the row; an internally inconsistent row
        # (its own binding contradicts its opening) is malformed.
        salt, binding = row.get("note_binding_salt"), row.get("note_binding")
        if salt is not None and binding is not None:
            reason = cause.verify_note_binding(note, salt, binding)
            if reason is not None:
                raise Refused(f"{path}: the opening of cause {row['cause_id']!r} does not prove "
                              f"its own note: {reason}")
        return
    stored_note, stored_binding, stored_origin = stored
    if line.get("origin") != stored_origin:
        raise Refused(f"{path}: cause {row['cause_id']!r} is stored under origin {stored_origin!r}, "
                      f"the export carries it under {line.get('origin')!r}")
    if stored_note is None:
        raise Refused(f"{path}: cause {row['cause_id']!r} holds an absent optional note, not an "
                      f"omission; identifiers alone cannot fill it")
    salt = row.get("note_binding_salt")
    if salt is None:
        # No opening: nothing can be filled; only a conflict with a stored real note is refused.
        if stored_note != OMITTED_NOTE and stored_note != note:
            raise Refused(f"{path}: cause {row['cause_id']!r} offers a note that conflicts with "
                           f"its stored real note")
        return
    if stored_binding is None:
        raise Refused(f"{path}: the stored omission of cause {row['cause_id']!r} carries no "
                      f"binding to prove the offered text")
    reason = cause.verify_note_binding(note, salt, stored_binding)
    if reason is not None:
        raise Refused(f"{path}: the opening of cause {row['cause_id']!r} does not prove the stored "
                      f"binding: {reason}")
    if stored_note != OMITTED_NOTE and stored_note != note:
        raise Refused(f"{path}: a stored real note is never replaced; cause {row['cause_id']!r} "
                      f"offers a different text")


def _validate(conn, path) -> dict:
    """The first pass: every check a merge makes, over the whole export, before any write.
    Returns the header."""
    lines = read_export(path)
    header = next(lines)
    versions = _Versions()
    for name, version in header["table_versions"].items():
        versions.require(name, version)
    theirs = set(header["fixture_sha256"])
    ours = store.fixture_revisions(conn)
    if len(theirs) > 1 or (theirs and ours and theirs != ours):
        raise Refused(f"fixture revision {sorted(theirs)} differs from this record's {sorted(ours)}")
    columns: "dict[str, set[str]]" = {}
    counts: "dict[str, int]" = {}
    last = -1
    for line in lines:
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
        missing_keys = [k for k in MERGE_KEYS[table] if k not in row]
        if missing_keys:
            raise Refused(f"a {table} row has no merge-key column(s) {missing_keys}")
        if table not in columns:
            columns[table] = store.table_columns(conn, table)
        unknown = set(row) - columns[table]
        if unknown:
            raise Refused(f"{table} has no column(s) {sorted(unknown)} here")
        for column, name in VERSION_COLUMNS.items():
            if row.get(column) is not None:
                versions.require(name, row[column])
        if table in TEXT_COLUMNS:
            _validate_note_line(conn, path, line)
        counts[table] = counts.get(table, 0) + 1
    declared = {table: n for table, n in header["counts"].items() if n}
    if counts != declared:
        raise Refused(f"{path} holds {counts} rows, its header declares {declared}: truncated or altered")
    return header


def _flush(conn, pending: dict, source: str) -> None:
    for (table, mode), rows in pending.items():
        if rows:
            owner = (ROW_ORIGIN[table], source) if mode == "upsert" else None
            store.merge_rows(conn, table, rows, MERGE_KEYS[table], mode, owner=owner)
    pending.clear()


def _apply(conn, path, source: str, fresh: bool) -> int:
    """The second pass: apply the rows table by table, at most store.MERGE_CHUNK_ROWS held at
    once. An offered note is filled row by row, never collected in a list, as its line is
    reached. Returns the count of stored omission markers filled from this export."""
    pending: "dict[tuple[str, str], list[dict]]" = {}
    filled = 0
    current = None
    lines = read_export(path)
    next(lines)
    for line in lines:
        table = line["table"]
        if table != current:
            _flush(conn, pending, source)
            current = table
        upsert = fresh and MERGE_MODE[table] == "upsert" and line["origin"] == source
        row = line["row"]
        if (table in TEXT_COLUMNS and row.get("note_binding_salt") is not None
                and row.get("cause_note") not in (None, OMITTED_NOTE)):
            binding = store.stored_note_binding(conn, row["cause_id"], OMITTED_NOTE)
            if binding is not None:
                filled += store.fill_omitted_note(conn, row["cause_id"], row["cause_note"],
                                                   row.get("note_binding_salt"), binding, OMITTED_NOTE)
        batch = pending.setdefault((table, "upsert" if upsert else "ignore"), [])
        batch.append(line["row"])
        if len(batch) >= store.MERGE_CHUNK_ROWS:
            _flush(conn, pending, source)
    _flush(conn, pending, source)
    return filled


def merge(conn, path) -> dict:
    """Merge the export at `path` into the record behind the writable `conn`. Returns the
    origin, whether the export was fresh (its own rows replace stored ones), the rows added
    per table, the imported rows superseded and the stored omission markers an enriched
    export filled. Raises Refused before writing anything."""
    header = _validate(conn, path)
    source = header["origin"]
    watermark = store.merge_watermark(conn, source)
    fresh = source != store.record_origin(conn) and (
        watermark is None or _instant(header["taken_at"]) > _instant(watermark))
    names = [t for t in MERGE_KEYS if t in store.table_names(conn)]
    before = store.table_counts(conn, names)
    filled = _apply(conn, path, source, fresh)
    superseded = store.delete_superseded_imported_events(conn)
    if fresh:
        store.set_merge_watermark(conn, source, header["taken_at"])
    after = store.table_counts(conn, names)
    return {"origin": source, "fresh": fresh, "superseded": superseded, "notes_filled": filled,
            "added": {t: after[t] - before[t] for t in names if after[t] != before[t]}}


def _record_bytes(record: Path) -> int:
    return sum(part.stat().st_size for part in (record, record.with_name(record.name + "-wal")) if part.exists())


def check_roundtrip(workdir, record) -> dict:
    """Copy the record (opened read-only) into `workdir` with the backup API, export the copy,
    merge the export twice into a new record under `workdir`, and compare the row counts per
    table. ok is false on a count mismatch, a row the second merge added, or a text row in the
    export. Refuses when `workdir`'s disk has less free space than ROUNDTRIP_DISK_FACTOR times
    the record. Writes nothing outside `workdir`."""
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
    lines = read_export(export_path)
    next(lines)
    text_rows = sum(1 for line in lines if line["table"] in TEXT_TABLES)
    note_leaks = sum(1 for line in lines
                     if line["table"] in TEXT_COLUMNS
                     and line["row"].get("cause_note") not in (None, OMITTED_NOTE))
    return {"ok": not mismatches and not again["added"] and not text_rows and not note_leaks,
            "mismatches": mismatches,
            "first_merge_added": first["added"], "second_merge_added": again["added"], "text_rows": text_rows,
            "note_leaks": note_leaks, "export": str(export_path)}
