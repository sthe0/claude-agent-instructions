"""The `portability` mode of the acceptance command: export, merge and round trip of records
between machines, on a private world.

Difficulty removed: the order's line on portability could be read as passed from the
product's own exit alone, over records the product itself had written and then compared.
Here the stand writes its records by hand, counts what they hold and reads what the product
answers.

The three family flags run their contract families as `contracts` runs them (`projection`,
`note-binding` and `source-merge`, lib/telemetry/acceptance_safety.py). The four readings go
through the product's own export, merge, round-trip check and time profile:

- `--all-tables`: a record holding one row in every merged table exports whole; its export
  merges into a record of another origin with the same rows by key and by content, and the
  product's own round-trip check agrees. One changed value in a copy is named by the reading
  alone.
- `--private`: a default export is created 0600 and carries no text, no opening and no
  artifact; text leaves a record only by the explicit opt-in; text that is not the stored
  note is refused under correct identifiers and writes nothing; the round trip asks for space
  that grows with the record and refuses one byte short of its need; a record is merged by
  one alone; the copies a check makes stay under the directory it is given.
- `--repeat`: a second merge of one export adds no row and changes none; an enriched export
  fills a stored omission once, whichever of the two exports is merged first, and the note
  ends as the record's own.
- `--require-fallback`: the time profile reads the record where it holds a session's command
  events, falls back to the engine state where no record exists and creates none, and reads
  the state alone when the fallback is forced.

A reading that finds the product at fault is a rejection (1) naming it. A reading whose input
the stand cannot give is missing evidence (2), as is a run that asks for less of the order's
line than the line carries. The working profile is not read: the mode owes no live evidence.

The readings are one heavy operation of the machine, taken by the same admission as the run of
the whole test set: a shared test slot, then a reservation that one heavy operation holds at a
time. A run that was not started for want of a slot, of that reservation or of the memory and
the disk the machine has is missing evidence (2) naming what it lacked, and no verdict on the
tree.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lib import time_profile
from lib.telemetry import acceptance, acceptance_suite, locks, store, tables
from lib.telemetry import portability as transfer
from lib.telemetry.acceptance_safety import FAMILIES as SAFETY_FAMILIES
from lib.telemetry.acceptance_sources import Unreadable, World, read_family, read_one

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "portability"
WORK = "a reading of the portability stand"  # the work the machine is asked to have the room for
# Each family flag runs its contract family, as `contracts` runs it.
FAMILY_FLAGS = {"verify_projection": "projection", "verify_note_binding": "note-binding",
                 "verify_source_merge": "source-merge"}
FAMILIES = {family.name: family for family in SAFETY_FAMILIES}
# The readings of the world, by the name of the option that asks for each.
READINGS = ("all_tables", "private", "require_fallback", "repeat")
# The whole line of the order, as options of this mode. A run that asks for less of it proves
# less and exits 2.
OPTIONS = (*READINGS, *FAMILY_FLAGS)
LINE = OPTIONS
NOTE = "the withheld prose of the private cause"
OTHER_NOTE = "a prose that is not the withheld note"
ARTIFACT_TEXT = "the text of the private artifact"
T0 = "2026-03-01T10:00:00.000000+00:00"
CAUSE = ("fixture:cause",)
# The mode every export is created in. Written here by hand: the reading takes the number from
# the order's word "private", never from a constant of the product's own.
PRIVATE_MODE = 0o600
# The table of the text artifacts, which a default export leaves out.
ARTIFACTS = "artifacts"
MERGED = ("tasks", "sessions", "contours", "events", "stages", "difficulties", "reviews", "spawns",
          "token_usage", "compactions", "context_births", "judge_usage", "causes", "losses",
          "standing_surface")
ALL_TABLES = (*MERGED, ARTIFACTS)
class _Absent:
    """A column a line or a row lacks. Not a value of None, and named the same at every reading."""

    def __repr__(self) -> str:
        return "<absent>"


# What no export holds of a column: a column a line lacks, which is not a value of None.
_MISSING = _Absent()


def _rows(origin: str) -> dict:
    """One row in every table a transfer merges, of the record's own `origin`, as the stand
    counts them. The events are one live and one imported of a session and one run of an import;
    the cause holds a real note; the artifact holds text."""
    key = {"task_origin": origin, "task_id": "fixture:task", "task_epoch": "fixture:opening"}
    return {
        "tasks": [{"origin": origin, "task_id": "fixture:task", "epoch": "fixture:opening",
                   "status": "open", "synthetic": 0, "opened_at": T0}],
        "sessions": [{"session_id": session, "origin": origin, **key, "started_at": T0}
                     for session in ("fixture:session", "fixture:child", "fixture:importer")],
        "contours": [{"contour_id": "fixture:contour", "parent_session": "fixture:session", **key}],
        "events": [{"event_id": "fixture:command-live", "session_id": "fixture:session",
                    "kind": "command", "provenance": "live", "time": T0,
                    "fields": json.dumps({"node_after": "EXECUTING"})},
                   {"event_id": "fixture:command-imported", "session_id": "fixture:session",
                    "kind": "command", "provenance": "imported", "time": T0,
                    "fields": json.dumps({"node_after": "EXECUTING"})},
                   {"event_id": "fixture:run", "session_id": "fixture:importer", "kind": "import.run",
                    "source_key": "fixture:source", "provenance": "live", "time": T0,
                    "fields": json.dumps({"source_key": "fixture:source", "rows_added": 1, "errors": 0,
                                          "malformed_lines": 0, "complete": 1, "duration_s": 1.0,
                                          "origin": origin})}],
        "stages": [{**key, "stage_index": 1, "status": "open"}],
        "difficulties": [{**key, "difficulty_id": "fixture:difficulty", "session_id": "fixture:session",
                          "opened_at": T0}],
        "reviews": [{**key, "review_id": "fixture:review", "session_id": "fixture:session",
                     "verdict": "pass", "reviewed_at": T0}],
        "spawns": [{"spawn_id": "fixture:spawn", "parent_session": "fixture:session",
                    "child_session_id": "fixture:child", "spawned_at": T0}],
        "token_usage": [{"message_id": "fixture:message", "session_id": "fixture:session", **key,
                         "input_tokens": 3}],
        "compactions": [{"compaction_id": "fixture:compaction", "session_id": "fixture:session",
                         "compacted_at": T0, "pre_tokens": 5, "post_tokens": 2}],
        "context_births": [{"birth_id": "fixture:birth", "session_id": "fixture:child", "kind": "spawn",
                            "born_at": T0, **key}],
        "judge_usage": [{"usage_id": "fixture:judge", "session_id": "fixture:child", "judge": "thinker",
                         "has_usage": 1, "input_tokens": 11, **key}],
        "causes": [{"cause_id": CAUSE[0], "session": "fixture:session", "difficulty_index": 0,
                    "cause_category": "implementation_defect",
                    "cause_category_table_version": tables.load("categories").version,
                    "machinery_induced": 0, "mechanism": "none",
                    "mechanism_table_version": tables.load("registry").version,
                    "functional_place": "verification",
                    "functional_place_table_version": tables.load("places").version,
                    "cause_note": NOTE, "origin": origin}],
        "losses": [{"session_id": "fixture:session", "loss_mode": "torn_event", "count": 1,
                    "loss_mode_table_version": tables.load("loss_modes").version}],
        "standing_surface": [{"origin": origin, "core_head": "h1", "bytes": 1, "static_bytes": 1,
                              "hook_bytes": 1, "session_id": "fixture:session"}],
        "artifacts": [{"sha256": hashlib.sha256(b"fixture:artifact").hexdigest(), "kind": "plan", **key,
                       "text": ARTIFACT_TEXT}],
    }


def _open_record(path: Path, extra=None, after=None) -> "tuple[Path, dict]":
    """(a new private record at `path`, the rows it holds): one in every merged table, written
    by the product's own row path under the origin the record takes, with the rows of `extra`
    — a dict, or a function of that origin — in the place of their tables'. `after`, when
    given, is the product's own act on the record while the stand holds it open, before it is
    closed. The record is read back once it is closed: it holds what the stand wrote, column by
    column, or the stand has no record to compare an export with."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(path)
    try:
        origin = store.record_origin(conn)
        rows = {**_rows(origin), **(extra(origin) if callable(extra) else extra or {})}
        for table, held in rows.items():
            if held and store.merge_rows(conn, table, held, transfer.MERGE_KEYS[table], "ignore") != len(held):
                raise Unreadable(f"the stand wrote fewer rows into {table} of {path.name} than it made")
        if after is not None:
            after(conn)
    finally:
        conn.close()
    lost = _unkept(_held(path), rows)
    if lost:
        raise Unreadable(f"the record the stand made of {path.name} holds not what the stand wrote: {lost[0]}")
    return path, rows


def _unkept(stored: dict, written: dict) -> list:
    """Why `stored` does not hold the rows of `written` as they were written, column by column."""
    found = []
    for table, held in written.items():
        for row in held:
            key = tuple(row[name] for name in transfer.MERGE_KEYS[table])
            kept = stored.get(table, {}).get(key)
            if kept is None:
                found.append(f"{table} row {key} is not held")
                continue
            found += [f"{table} row {key}: {name} holds {kept.get(name, _MISSING)!r} where {value!r} was written"
                      for name, value in row.items() if kept.get(name, _MISSING) != value]
    return found


def _with(record: Path, work):
    """What the stand's own change `work` makes of the private `record` — one it does not ask
    the product to make — through a connection closed after it."""
    conn = store.open_writable(record)
    try:
        return work(conn)
    finally:
        conn.close()


class _Receiver:
    """A new private record, of an origin of its own and holding no row, and the connection the
    stand keeps on it for the merges it asks the product to make into it. The connection is the
    kind the product opens for a merge (the kind its own round trip opens): each write of the
    product begins and ends its own transaction, so none may be open when it starts. The
    connection is closed by `close`; a reading holds the record in a `closing` block."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = store.open_scratch(path)

    def merge(self, export: Path) -> dict:
        """The product's own merge of `export` into the record; `refused` names a refusal."""
        try:
            outcome = transfer.merge(self.conn, export)
        except transfer.Refused as error:
            return {"refused": str(error)}
        return {"added": outcome.get("added"), "notes_filled": outcome.get("notes_filled")}

    def take(self, export: Path) -> dict:
        """The product's merge of `export` into the record, which the stand has made so that
        nothing refuses it: a refusal here is no verdict of the product on what the order asks,
        but an input the stand failed to give."""
        outcome = self.merge(export)
        if "refused" in outcome:
            raise Unreadable(f"the product refused to merge {export.name} into {self.path.name}: "
                             f"{outcome['refused']}")
        return outcome

    def held(self) -> dict:
        return _held(self.path)

    def close(self) -> None:
        self.conn.close()


def _held(record: Path, tables: "tuple[str, ...]" = ALL_TABLES) -> dict:
    """Every row the private `record` holds in its `tables`, by table and merge key: each
    column by its name. Every table a transfer merges is read, the artifacts with their text
    among them, unless other tables are named: a reading's reference is the record's own table,
    whole."""
    conn = store.open_record_readonly(record)
    try:
        held = {}
        for table in tables:
            cursor = conn.execute(f'SELECT * FROM "{table}"')
            names = [column[0] for column in cursor.description]
            at = [names.index(name) for name in transfer.MERGE_KEYS[table]]
            held[table] = {tuple(row[index] for index in at): dict(zip(names, row)) for row in cursor}
        return held
    finally:
        conn.close()


def _differ(one: dict, other: dict, first: str, second: str) -> list:
    """Why the rows of `other` are not those of `one`, by table and merge key: a key one of the
    two holds alone, or a column whose values differ — a column one of them lacks is no None.
    Two writings of one event payload are one content."""
    found = []
    for table in sorted(set(one) | set(other)):
        keys = set(one.get(table, {})) | set(other.get(table, {}))
        for key in sorted(keys, key=repr):
            here, there = one.get(table, {}).get(key), other.get(table, {}).get(key)
            if here is None or there is None:
                found.append(f"{table} row {key} is held by {first if here is not None else second} alone")
                continue
            for name in sorted(set(here) | set(there)):
                if not _same(table, name, here.get(name, _MISSING), there.get(name, _MISSING)):
                    found.append(f"{table} row {key}: {name} is {here.get(name, _MISSING)!r} in {first} "
                                 f"and {there.get(name, _MISSING)!r} in {second}")
    return found


def _content(held: dict) -> dict:
    """The rows of a record without the columns that are local to it alone (the artifact's own
    number): what a record holds so is what a copy of it holds, or it is no copy."""
    return {table: {key: {name: value for name, value in row.items()
                          if name not in transfer.LOCAL_ROWID_COLUMNS.get(table, ())}
                    for key, row in rows.items()}
            for table, rows in held.items()}


def _as_carried(stored: dict) -> dict:
    """The rows of a record as a default export carries them to the record that receives it: no
    table of text artifacts, text as the omission marker and no opening."""
    return {table: {key: {name: _carried(table, name, value, False) for name, value in row.items()}
                    for key, row in held.items()}
            for table, held in stored.items() if table != ARTIFACTS}


def _export(record: Path, name: str, with_text: bool = False) -> Path:
    """The product's own export of `record` to a new file of `name` beside it."""
    out = record.with_name(f"{name}.jsonl.gz")
    try:
        transfer.export(record, out, with_text=with_text)
    except transfer.Refused as error:
        raise Unreadable(f"the product refused to export the stand's record {record.name}: {error}") from None
    return out


def _read(export: Path) -> "tuple[dict, dict, list]":
    """(the header of `export`, its lines by table and merge key, the keys that stand twice):
    each line's own origin and its row. A key is not replaced: its first line is kept and the
    second is named."""
    read = transfer.read_export(export)
    header = next(read)
    held, twice = {}, []
    for line in read:
        table = line["table"]
        key = tuple(line["row"][name] for name in transfer.MERGE_KEYS[table])
        if key in held.setdefault(table, {}):
            twice.append((table, key))
        else:
            held[table][key] = (line["origin"], line["row"])
    return header, held, twice


def _carried(table: str, name: str, value, with_text: bool):
    """What a transfer carries of a column of `table` where the record holds `value`: the value
    itself, but for the text and the opening a default export withholds."""
    if with_text:
        return value
    if name in transfer.TEXT_COLUMNS.get(table, ()):
        return transfer.OMITTED_NOTE if value is not None else None
    return None if name in transfer.OPENING_COLUMNS.get(table, ()) else value


def _same(table: str, name: str, one, other) -> bool:
    """Whether two values of one column are one content. An event's payload is compared as read:
    two writings of one JSON object are one content, and two values that read alike but for their
    form or type (1 and 1.0, 1 and true) are two: the export of a record is written again from
    what the record holds, never from another writing of it."""
    if table == "events" and name == "fields" and isinstance(one, str) and isinstance(other, str):
        try:
            return _canonical(one) == _canonical(other)
        except ValueError:
            return False
    return one == other


def _canonical(text: str) -> str:
    """A JSON text as one writer writes it: members sorted, no spacing, each value in the form
    its type writes."""
    return json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))


def _against(export: Path, stored: dict, origin: str, with_text: bool) -> list:
    """Why the lines of one export are not the rows of the record they were taken from, as a
    transfer carries them. The reference is the record's own table, which holds what the stand
    wrote (`_open_record`), never another export. Named are: a key the record holds and the
    export does not, a key the export holds though the record does not, a key that stands twice,
    a line under an origin other than that of the rows the stand wrote,
    and a column whose value is not the record's — every column on both sides, since a column
    a line lacks is no value of None. A default export carries the omission marker in the place
    of a text and no opening, and leaves the table of text artifacts out whole; one with the
    opt-in carries all."""
    header, held, twice = _read(export)
    found = [f"{table} row {key} stands twice in the export" for table, key in twice]
    if header.get("with_text") is not with_text:
        found.append(f"the export header states the opt-in of a transfer to text as {header.get('with_text')!r}")
    expected = set(stored) if with_text else set(stored) - {ARTIFACTS}
    for table in sorted(set(held) | expected):
        kept, rows = held.get(table, {}), stored.get(table, {})
        local = transfer.LOCAL_ROWID_COLUMNS.get(table, ())
        for key in sorted(set(kept) | set(rows), key=repr):
            if key not in kept or key not in rows:
                # Said apart from what a merge holds (`_differ`), so that the report names
                # whether the export or the merge lost the row.
                lost = "missing from the export" if key in rows else "exported though the record does not hold it"
                found.append(f"{table} row {key} is {lost}")
                continue
            carried, row = kept[key], {name: _carried(table, name, value, with_text)
                                       for name, value in rows[key].items() if name not in local}
            if carried[0] != origin:
                found.append(f"{table} row {key} is exported under the origin {carried[0]!r} where the "
                             f"stand wrote {origin!r}")
            for name in sorted(set(row) | set(carried[1])):
                if not _same(table, name, carried[1].get(name, _MISSING), row.get(name, _MISSING)):
                    found.append(f"{table} row {key}: {name} is {carried[1].get(name, _MISSING)!r} in the "
                                 f"export where the record holds {row.get(name, _MISSING)!r}")
    return found


def _cause(record: Path) -> tuple:
    """(the note, the opening and the binding) of the stand's cause as `record` holds it, read
    without a write."""
    conn = store.open_record_readonly(record)
    try:
        return tuple(conn.execute("SELECT cause_note, note_binding_salt, note_binding FROM causes "
                                  "WHERE cause_id = ?", CAUSE).fetchone())
    finally:
        conn.close()


def _source(root: Path, name: str) -> "tuple[Path, dict, Path, Path]":
    """(a record whose cause holds a real note, the rows it holds, its default export and its
    export with text). The note is bound by the product's own row path as it writes the cause, and
    the product's own migration of note bindings runs after it, so the record holds the note with
    its opening and its binding."""
    record, rows = _open_record(root / f"{name}.sqlite", after=store.migrate_note_bindings)
    note, opening, binding = _cause(record)
    if note != NOTE or opening is None or binding is None:
        raise Unreadable(f"the product left not the one real note of the stand's record {record.name} "
                         f"bound with its opening: the note reads {note!r}")
    return record, rows, _export(record, f"{name}-plain"), _export(record, f"{name}-text", with_text=True)


def _other_note(source: Path, name: str) -> Path:
    """A private copy of the export `source` with another text in the place of the cause's note.
    The identifiers are the export's own — the key, the origin, the opening and the binding:
    the text alone is another."""
    out = source.with_name(f"{name}.jsonl.gz")
    with gzip.open(source, "rb") as read, gzip.open(out, "wb") as write:
        for raw in read:
            line = json.loads(raw)
            if line.get("table") == "causes":
                line["row"]["cause_note"] = OTHER_NOTE
                raw = json.dumps(line, separators=(",", ":")).encode("utf-8") + b"\n"
            write.write(raw)
    os.chmod(out, PRIVATE_MODE)
    return out


@contextlib.contextmanager
def _free(free: int):
    """Every path's disk reads `free` bytes free for the block."""
    with mock.patch.object(shutil, "disk_usage", lambda _: SimpleNamespace(free=free)):
        yield


def _round_trip(workdir: Path, record: Path) -> "str | None":
    """The product's refusal of the round trip of `record` under `workdir`, or None where it ran."""
    try:
        transfer.check_roundtrip(workdir, record)
    except transfer.Refused as error:
        return str(error)
    return None


class _Trips:
    """The product's round trips of one reading, each under a directory of the reading's root:
    what each wrote, and which of it lies outside the directory that call was given."""

    def __init__(self, root: Path) -> None:
        self.root, self.made, self.stray = root, set(), set()

    def __call__(self, workdir: Path, record: Path) -> "str | None":
        before = _paths(self.root)
        refused = _round_trip(workdir, record)
        written = _paths(self.root) - before
        self.made |= written
        self.stray.update(path for path in written if not path.startswith(f"{workdir.name}/"))
        return refused


def _need(record: Path, trips: _Trips) -> int:
    """The free bytes the product's round trip demands for `record`, read from its refusal
    where no byte is free."""
    with _free(0):
        refused = trips(record.with_name(f"{record.stem}-need"), record)
    marker = " needs "
    if refused is None or marker not in refused:
        raise Unreadable(f"the round trip of {record.name} with no byte free named no need: {refused}")
    return int(refused.split(marker)[1].split(" bytes free")[0])


def _paths(root: Path) -> set:
    return {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}


def _bytes(record: Path) -> int:
    return sum(part.stat().st_size for part in (record, record.with_name(record.name + "-wal"))
               if part.exists())


# --- readings -------------------------------------------------------------------------------

FROM_RECORD = {"node:EXECUTING": 50_000, "node:VERIFYING": 50_000}
FROM_STATE = {"node:PLANNING": 100_000}
# The head of the instructions the world's session ran under, as its private ledger of the
# policy scan holds it and as no other source of the world does.
POLICY_HEAD = "c" * 40


def _all_tables(stand) -> "tuple[list, dict]":
    """A record holding one row in every merged table exports whole, by the header's own count
    and line by line against the record's table; its export makes a record of another origin
    hold the same rows, by key and as a default transfer carries them, which exports the same
    lines; the product's own round trip of the record is in order; and the reading alone names
    the one value a copy of the record changes."""
    root = stand.world.base / "all-tables"
    record, rows = _open_record(root / "record.sqlite")
    origin, stored = rows["tasks"][0]["origin"], _held(record)
    export = _export(record, "export")
    found = stand.findings(_against(export, stored, origin, False))
    header, held, _ = _read(export)
    counted = {table: len(lines) for table, lines in held.items()}
    if header["counts"] != counted or set(counted) != set(MERGED):
        found.append(f"the export's header counts {header['counts']} where its lines are {counted}")
    if header.get("origin") != origin:
        found.append("the export's header names another record than the one it was taken from")
    with contextlib.closing(_Receiver(root / "second.sqlite")) as second:
        second.take(export)
        received = second.held()
        found += _differ(_as_carried(stored), received, "the record", "the record of another origin")
        found += _against(_export(second.path, "second-export"), received, origin, False)
    outcome = transfer.check_roundtrip(root / "round-trip", record)
    if outcome["ok"] is not True:
        found.append(f"the product's own round trip of the record is not in order: {outcome}")
    changed = root / "changed.sqlite"
    store.backup_record(record, changed)

    def mark_passed(conn) -> None:
        conn.execute("UPDATE stages SET status = 'passed'")
        conn.commit()

    _with(changed, mark_passed)
    key = next(iter(stored["stages"]))
    named = _differ(stored, _held(changed), "the record", "its copy")
    if named != [f"stages row {key}: status is 'open' in the record and 'passed' in its copy"]:
        found.append(f"the reading names not the one value a copy of the record changes: {named}")
    return found, {"exported": counted, "changed_value": named}


def _private(stand) -> "tuple[list, dict]":
    """A default export is created private and carries no text, no opening and no artifact; text
    leaves the record by the explicit opt-in alone. A text that is not the stored note is refused
    under the export's own identifiers and changes nothing. The round trip asks for space that
    grows with the record, refuses one byte short of its need and runs with it; the copies it
    makes stay under the directory it is given. A record is merged by one merge alone."""
    root = stand.world.base / "private"
    record, rows, plain, text = _source(root, "record")
    origin, stored = rows["tasks"][0]["origin"], _held(record)
    found = stand.findings(_against(plain, stored, origin, False), _against(text, stored, origin, True))
    default, opened = gzip.open(plain, "rb").read(), gzip.open(text, "rb").read()
    modes = {"default": stat.S_IMODE(plain.stat().st_mode), "with text": stat.S_IMODE(text.stat().st_mode)}
    found += [f"the export {name} is created with mode {mode:#o}, not {PRIVATE_MODE:#o}"
              for name, mode in modes.items() if mode != PRIVATE_MODE]
    for name, needle in (("the withheld note", NOTE), ("the text of the artifact", ARTIFACT_TEXT)):
        if needle.encode("utf-8") in default:
            found.append(f"a default export carries {name}")
        if needle.encode("utf-8") not in opened:
            found.append(f"an export with the opt-in carries not {name}")
    other = _other_note(text, "other-note")
    with contextlib.closing(_Receiver(root / "withheld.sqlite")) as withheld:
        withheld.take(plain)
        before = withheld.held()
        refused = withheld.merge(other).get("refused")
        if refused is None or "does not prove the stored binding" not in refused:
            found.append(f"a text that is not the stored note, carried under the identifiers of the "
                         f"real one, was not refused as unproven: {refused}")
        if withheld.held() != before:
            found.append("a text that is not the stored note changed the record")
        filled = withheld.take(text)["notes_filled"]
        if filled != 1 or _cause(withheld.path)[0] != NOTE:
            found.append(f"the stored note itself filled {filled} omission(s) of the record and its "
                         f"note reads {_cause(withheld.path)[0]!r}")
    trips = _Trips(root)
    need, factor = _need(record, trips), transfer.ROUNDTRIP_DISK_FACTOR
    more = _rows(origin)["events"]
    events = [{**event, "event_id": f"{event['event_id']}-{index}"} for index in range(100) for event in more]
    bigger = _open_record(root / "larger.sqlite", {"events": [*more, *events]})[0]
    asks = (need, _need(bigger, trips))
    if asks != (factor * _bytes(record), factor * _bytes(bigger)) or asks[1] <= asks[0]:
        found.append(f"the round trip asks {asks[0]} bytes for a record of {_bytes(record)} bytes and "
                     f"{asks[1]} for a larger one")
    for free in (0, need - 1, need):
        with _free(free):
            refused = trips(root / "space", record)
        if free < need and f"needs {need} bytes free" not in (refused or ""):
            found.append(f"the round trip with {free} bytes free was not refused for its need of {need}")
        if free == need and refused is not None:
            found.append(f"the round trip was refused with the {need} bytes it needs: {refused}")
    copies = root / "copies"
    trips(copies, record)
    unmade = sorted({"copy.sqlite", "export.jsonl.gz", "second.sqlite"}
                    - {Path(path).name for path in trips.made if path.startswith(f"{copies.name}/")})
    if trips.stray or unmade:
        found.append(f"a round trip wrote {sorted(trips.stray)} outside the directory it was "
                     f"given and left {unmade} of its three copies unmade")
    with contextlib.closing(_Receiver(root / "alone.sqlite")) as alone:
        quiet = alone.held()
        lock = alone.path.with_name(alone.path.name + transfer.MERGE_LOCK_SUFFIX)
        with locks.lease(lock) as held:
            if held is None:
                raise Unreadable("the stand could not hold the lease of the record it made")
            refused = alone.merge(plain).get("refused")
        if "another merge of the record" not in (refused or ""):
            found.append(f"a merge of a record that another merge holds was not refused as such: {refused}")
        if alone.held() != quiet:
            found.append("a refused merge of a record that another merge holds changed the record")
        alone.take(plain)
        found += _differ(_as_carried(stored), alone.held(), "the record", "the record merged once the "
                     "other merge ended")
    return found, {"modes": {name: oct(mode) for name, mode in modes.items()}, "need": asks}


def _repeat(stand) -> "tuple[list, dict]":
    """A second merge of one export adds no row and changes none. An export with text fills a
    stored omission once — the first merge that offers the note under its opening — whichever
    of the two exports is merged first, and the record that received all three exports is a
    copy of the source whole: note, opening and binding, the artifacts with their text and
    every other column of every table."""
    root = stand.world.base / "repeat"
    record, rows, plain, text = _source(root, "record")
    origin, stored = rows["tasks"][0]["origin"], _held(record)
    found = stand.findings(_against(plain, stored, origin, False), _against(text, stored, origin, True))
    with contextlib.closing(_Receiver(root / "twice.sqlite")) as twice:
        twice.take(plain)
        once = twice.held()
        again = twice.take(plain)
        if again.get("added") or twice.held() != once:
            found.append("a second merge of one export changed the record")
    found += _differ(_as_carried(stored), once, "the record", "the record that received its default export")
    filled = {}
    for first, exports in (("default", (plain, text, text)), ("text", (text, plain, text))):
        with contextlib.closing(_Receiver(root / f"received-{first}.sqlite")) as second:
            filled[first] = [second.take(export)["notes_filled"] for export in exports]
            received = f"the record that received the {first} export first"
            found += _differ(_content(stored), _content(second.held()), "the record", received)
        if filled[first] != ([0, 1, 0] if first == "default" else [0, 0, 0]):
            found.append(f"with the {first} export merged first the stored omission was filled at each merge "
                         f"{filled[first]}")
    return found, {"notes_filled": filled, "second_merge_added": again.get("added")}


def _prepare(world: World) -> None:
    """The world the time profile reads: its ledgers, the transcript of the session the engine
    state names, and a state history with two timed points of one node inside that session's
    window, so that the state alone gives the node the whole window. The ledger of the policy
    scan is the world's own, in the row the working ledger is written in (scripts/
    policy-scorecard.py: the session and the head of the instructions it ran under)."""
    world.write()
    world.write_session("R", (3300, 3200))
    state = json.loads(world.state.read_text(encoding="utf-8"))
    state["history"] += [{"ts": world._at(before), "node": "PLANNING", "event": "entry"} for before in (3300, 3200)]
    world.state.write_text(json.dumps(state), encoding="utf-8")
    world.ledgers["policy"] = world.base / "ledgers" / "policy.jsonl"
    world.ledgers["policy"].write_bytes(
        json.dumps({"ts": world._at(0), "session_id": "R", "project": "p",
                    "instructions_head": POLICY_HEAD}).encode("utf-8") + b"\n")


def _profile(world: World, source: str, record: Path) -> dict:
    """What the product's time profile answers of the private world, which resolves `record`, a
    path that need not exist: the source it reports, the node overlays of the session the engine
    state names with their timed points, and the head of the instructions it read for that
    session. The world's own state, ledgers and transcripts are the profile's alone."""
    cache = world.base / "cache"
    cache.mkdir(exist_ok=True)
    env = {"AGENTCTL_TELEMETRY_DB": str(record), "AGENTCTL_TELEMETRY_SPOOL": str(record.with_name("spool"))}
    with mock.patch.dict(os.environ, env):
        run = time_profile.profile_all(
            cache, world.projects, agentctl_state_dir=world.state_dir, spawn_ledger=world.ledgers["spawn"],
            judge_ledger_path=world.ledgers["judge"], policy_ledger=world.ledgers["policy"],
            commit_index=[], source=source)
    profiles = [one for one in run.profiles if one.session_id == "R"]
    if len(profiles) != 1 or run.skipped:
        raise Unreadable(f"the time profile of the private world read {len(run.profiles)} session(s) and "
                         f"skipped {len(run.skipped)}")
    profile = profiles[0]
    overlays = {name: ms for name, ms in profile.overlays.items() if name.startswith("node:")}
    return {"source": run.source, "overlays": {**overlays, "timed": profile.coverage.get("node_timed_events", 0)},
            "core_sha": profile.core_sha}


def _fallback(stand) -> "tuple[list, dict]":
    """The time profile reads a session's node dwell from the record where the record holds the
    session's command events, from the engine state where no record exists — and creates none
    — and from the state alone where the fallback is forced. The record and the state hold
    different dwells, so the source is read from what the profile answers."""
    world = stand.world
    at, root = world._at, world.base / "profile"
    # Three command events of the session, the second of them in another node: the record gives
    # each node the 50 seconds between two of them.
    commands = [{"event_id": f"fixture:command-{index}", "session_id": "R", "kind": "command",
                 "provenance": "live", "time": at(before), "fields": json.dumps({"node_after": node})}
                for index, (before, node) in enumerate(
                    ((3300, "EXECUTING"), (3250, "VERIFYING"), (3200, "EXECUTING")), 1)]
    record, _ = _open_record(root / "record.sqlite", lambda origin: {
        "sessions": [*_rows(origin)["sessions"], {"session_id": "R", "origin": origin, "task_origin": origin,
                                                 "task_id": "fixture:task", "task_epoch": "fixture:opening",
                                                 "started_at": T0}],
        "events": commands})
    absent = root / "absent.sqlite"
    read = {name: _profile(world, "auto" if name != "forced" else "transcripts", path)
            for name, path in (("record", record), ("absent", absent), ("forced", record))}
    wanted = {"record": ("record", {**FROM_RECORD, "timed": 3}),
              "absent": ("transcripts", {**FROM_STATE, "timed": 4}),
              "forced": ("transcripts", {**FROM_STATE, "timed": 4})}
    found = stand.findings()
    for name, want in wanted.items():
        answer = (read[name]["source"], read[name]["overlays"])
        if answer != want:
            found.append(f"the time profile with the {name} of the record reads the node dwell from "
                         f"{answer[0]} and answers {answer[1]} where it holds {want}")
    found += [f"the time profile with the {name} of the record read the head of the session's "
              f"instructions as {read[name]['core_sha']!r} where the private ledger of the policy "
              f"scan holds {POLICY_HEAD!r}" for name in read if read[name]["core_sha"] != POLICY_HEAD]
    if absent.exists():
        found.append("the time profile created a record where none existed")
    return found, {"sources": {name: read[name]["source"] for name in read},
                   "overlays": {name: read[name]["overlays"] for name in read}}


_READ = {"all_tables": _all_tables, "private": _private, "require_fallback": _fallback, "repeat": _repeat}


class _Stand:
    """The private world while its readings are taken: what they found and what the stand could
    not give."""

    def __init__(self, world: World, readings: dict) -> None:
        self.world, self.readings = world, readings
        self.found: "list[str]" = []
        self.unreadable: "list[str]" = []
        self._reading: "list[str]" = []

    def findings(self, *found) -> list:
        """The list the reading in course collects its findings in: the stand's own as soon as
        each is appended to it, whether or not the reading ends by returning them."""
        self._reading = [item for one in found for item in one]
        return self._reading

    def read(self) -> None:
        for name in READINGS:
            read_one(self, name, self._kept(name, _READ[name]))
            if self.readings[name]["found"]:
                # A reading that found the product at fault is rejected, whatever of its rest
                # could not be read; `why` keeps what could not.
                self.readings[name]["status"] = "rejected"

    def _kept(self, name: str, read):
        """The reading `read` of this stand, keeping what it found where a later step of it cannot
        be read: a fault read against the record's own table is no less a fault because the rest
        of its reading was unreadable."""
        def reading(inner):
            try:
                return read(inner)
            except Exception:
                if self._reading:
                    self.found += self._reading
                    self.readings[name]["found"] = self._reading
                raise
        return reading


def _asked(asked: dict) -> dict:
    """The readings of one run by name: each is asked by its own option, and no reading asks
    for another."""
    return {name: {"asked": bool(asked[name]), "status": "not asked", "found": []} for name in LINE}


def _untaken(report: dict) -> dict:
    """The report of a run that was not started: each reading its line asked for is one no reading
    took, and not one that was not asked."""
    readings = {name: {**entry, "status": "not taken"} if entry["asked"] else entry
                for name, entry in report["readings"].items()}
    return {**report, "readings": readings}


def portability(args) -> "tuple[int, dict]":
    """The mode's exit code and report. Every asked reading runs through the product's own path on
    the private world: one that finds the product at fault exits 1 naming it, and one the stand
    cannot give exits 2. A run that asks for less than the order's line exits 2 naming the
    options it lacks, whatever its readings proved. The working profile is not read: the mode
    owes no live evidence. A run that was not admitted to the machine exits 2 naming what it
    lacked, and none of its readings is taken. A work that started and then failed is its own
    failure: it exits 2 naming the failure and is no run that was not started."""
    asked = {name: bool(getattr(args, name, False)) for name in OPTIONS}
    report = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked,
              "live_evidence": [], "readings": _asked(asked)}
    found, unreadable = [], []
    if any(asked.values()):
        started = False
        try:
            # One entry for every reading, the contract families with the readings of the stand:
            # no export and no merge is made where the machine could not take the operation.
            with acceptance_suite.heavy_operation() as admitted:
                busy = acceptance_suite.resources_busy(Path(tempfile.gettempdir()), WORK)
                if busy:
                    return acceptance_suite.not_started(_untaken(report), busy)
                started = True
                report = {**report, "slots": acceptance_suite.slot_record(admitted)}
                for option, family in FAMILY_FLAGS.items():
                    if asked[option]:
                        found_one, unreadable_one = read_family(report["readings"][option], FAMILIES[family], option)
                        found += found_one
                        unreadable += unreadable_one
                if any(asked[name] for name in READINGS):
                    with acceptance.OfflineGuard(), tempfile.TemporaryDirectory(prefix="telemetry-portability-") as base:
                        world = World(Path(base))
                        if asked["require_fallback"]:
                            _prepare(world)
                        stand = _Stand(world, report["readings"])
                        stand.read()
                        found += stand.found
                        unreadable += stand.unreadable
        except (*acceptance_suite.UNAVAILABLE, OSError) as error:
            return acceptance_suite.unfinished(_untaken(report) if not started else report, started, error)
    if found:
        return REJECTED, {**report, "ok": False, "refused": found, "unreadable": unreadable,
                          "diagnostic": found[0]}
    if unreadable:
        return MISSING, {**report, "ok": False, "unreadable": unreadable, "diagnostic": unreadable[0]}
    lacking = [f"--{name.replace('_', '-')}" for name in LINE if not asked[name]]
    if lacking:
        return MISSING, {**report, "ok": False, "missing_inputs": lacking,
                         "diagnostic": f"missing input: the order's line asks {', '.join(lacking)}"}
    return PROVED, {**report, "ok": True}
