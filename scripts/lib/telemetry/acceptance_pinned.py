"""The pinned judge rows of the report (R8): rows another task's runner wrote are a counted named
loss only while they are the rows the user's decision pinned.

The product's classifier holds the bounds of that loss and not its membership. It excuses any
number of rows of the pinned key while each lies in the window and none is added above the pinned
count, so a row the record lost, a row replaced by another of the same key and a pinned row that
carries a writer marker all pass it. This family reads the composition of the set.

On a private record it lays out the rows a foreign runner wrote, among rows of other keys as the
spool holds them, builds the record from their spool lines through the product's own replay and
reconciles five accounts of the same rows, none of them read through another:

- the pinned list: the identifier, time and content of each row the runner wrote, with the line
  of the judge ledger it wrote for the call before the event;
- the ledger: the line each pinned row names by its back-reference, read from the ledger's bytes
  by path, byte offset and digest;
- the source: each line of the pinned key as it lies in the spool, with its file, byte offset,
  length and digest, read from the file's bytes;
- the record: every row of the pinned key the record holds, whatever its provenance;
- the product's classifier, asked as its check asks it.

The rows are the pinned rows while each pinned row is held by lines and one record row equal to
it, names a ledger line that holds its call, no other line or row of the key exists, and the
classifier excuses exactly those rows under the name of the loss. The product's replay keeps the
first line an event id names and ignores the later ones, so every line that holds a pinned row
is read against the row, not the first alone: a later line that differs from the row is an
altered line the record cannot show. A line written twice alike is one row written twice and is
counted, not refused. A row is read by its session and provenance as the replay files them, and
by the type of each field: `false` and `0` are different answers of a call.

The ledger line is the account that is none of the record's: the runner appends it before the
event and the event names it by path, byte offset and the digest of its bytes, so a list of the
rows read from the ledger's call lines is independent of the record. A call's time is its own:
the event is written after it and is not read as written at the same instant.

Each control alters the private input in one way and is refused for that cause alone. Each is
read through the product: a pinned row the record lost, a row added above the count, one pinned
row replaced by another of the key at the same count and inside the same edges, a pinned row
that carries a layer or a writer marker, a pinned row written a second time with a layer while
the record keeps the first line, the same event id written a second time under another key,
a pinned row under another session, provenance or type of field, a row that names no ledger
line, a ledger that holds another line where the row's lies, a ledger that ends before a row's
call lies in it, a pinned row whose time the record moved off its line, and a second copy of a
pinned row under another event id. Every world keeps both edges of the window.

This version holds no independent list of the rows the working record keeps and reads no ledger
or spool of the working profile, so it reads no working record. The family owes that evidence:
a reconciliation of private fixtures is no reading of the record.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance

# What the order pins, as the order gives it. The product's own names are read beside it: a
# product that pinned another key, window or count would excuse rows the order does not.
ORDER = {"key": "judge:method_statement", "loss": "foreign_judge_residual:judge:method_statement",
         "window": ("2026-12-08T07:58:10.864006+00:00", "2026-12-14T20:02:39.119172+00:00"),
         "rows": 333}
# The spool of the events no session numbers, where the runner's lines lie.
SESSION = "unknown"
# The pinned row a control changes. It is neither edge of the window, so that a control keeps
# both edges and changes the count, or nothing but the row.
CHANGED = 166
SUBSTITUTED, ADDED, DOUBLED = "pinned-judge-substituted", "pinned-judge-added", "pinned-judge-again"
OTHER_JUDGE, OTHER_TOOL = "another-judge", "another-tool"
REPEATED, OTHERWISE = "judge-row-written-twice", "judge-row-written-otherwise"
ANOTHER_SESSION, ANOTHER_KEY = "another-session", "judge:another"
# The row two controls lay on a judge row: the layer the product's judge rows never carry. It is
# the one event of these worlds the export allowlist does not classify (a member no judge row
# holds), and the family declares it to the suite's guard where its replay writes it.
LAYERED_ROW = ("judge", "layer", "arc")
# What the ledger's call line and the event's fields both hold of one call.
CALLED = ("judge", "timed_out", "duration", "returncode", "prompt_chars")
# What each control is refused for: every class of finding its one change can raise, the classes
# the change itself must raise, and how the classifier then answers: it still excuses the rows,
# or fails the key with the classes named. The classifier is the product's: that it still
# excuses the rows of most of these worlds is what this family holds against it.
CONTROLS = {
    "judge-row-missing": {"classes": {"pinned-row-not-held", "classifier-admits"},
                          "cause": {"pinned-row-not-held"}, "classifier": "excuses"},
    "judge-row-added": {"classes": {"source-row-foreign", "record-row-foreign"},
                        "cause": {"source-row-foreign", "record-row-foreign"},
                        "classifier": ["above_pinned_count"]},
    "judge-row-substituted": {"classes": {"pinned-row-unsourced", "pinned-row-not-held",
                                           "source-row-foreign", "record-row-foreign", "classifier-admits"},
                              "cause": {"pinned-row-unsourced", "source-row-foreign",
                                        "record-row-foreign"}, "classifier": "excuses"},
    "judge-row-wrong-layer": {"classes": {"pinned-row-altered", "record-row-altered"},
                              "cause": {"pinned-row-altered", "record-row-altered"},
                              "classifier": ["unresolved"]},
    "judge-row-wrong-marker": {"classes": {"pinned-row-altered", "record-row-altered", "classifier-admits"},
                               "cause": {"pinned-row-altered", "record-row-altered"},
                               "classifier": "excuses"},
    "judge-row-written-otherwise": {"classes": {"pinned-row-altered", "classifier-admits"},
                                    "cause": {"pinned-row-altered"}, "classifier": "excuses"},
    "judge-row-under-another-key": {"classes": {"pinned-row-altered", "classifier-admits"},
                                    "cause": {"pinned-row-altered"}, "classifier": "excuses"},
    "judge-row-first-written-under-another-key": {"classes": {"pinned-row-altered", "record-row-altered",
                                                               "classifier-admits"},
                                                  "cause": {"pinned-row-altered", "record-row-altered"},
                                                  "classifier": "excuses"},
    "judge-row-of-another-session": {"classes": {"pinned-row-altered", "record-row-altered",
                                                 "classifier-admits"},
                                     "cause": {"pinned-row-altered", "record-row-altered"},
                                     "classifier": "excuses"},
    "judge-row-of-another-provenance": {"classes": {"record-row-altered", "classifier-admits"},
                                        "cause": {"record-row-altered"}, "classifier": "excuses"},
    "judge-row-field-of-another-type": {"classes": {"pinned-row-altered", "record-row-altered",
                                                     "classifier-admits"},
                                        "cause": {"pinned-row-altered"}, "classifier": "excuses"},
    "judge-row-changed-in-record": {"classes": {"record-row-altered", "classifier-admits"},
                                   "cause": {"record-row-altered"}, "classifier": "excuses"},
    "judge-row-unlinked": {"classes": {"pinned-row-altered", "record-row-altered", "classifier-admits"},
                           "cause": {"pinned-row-altered", "record-row-altered"}, "classifier": "excuses"},
    "judge-row-ledger-otherwise": {"classes": {"ledger-line-unread", "ledger-row-altered",
                                               "classifier-admits"},
                                   "cause": {"ledger-line-unread", "ledger-row-altered"},
                                   "classifier": "excuses"},
    "judge-row-doubled": {"classes": {"record-row-foreign"}, "cause": {"record-row-foreign"},
                          "classifier": ["above_pinned_count"]},
    "judge-row-ledger-unread": {"classes": {"ledger-line-unread", "classifier-admits"},
                                "cause": {"ledger-line-unread"}, "classifier": "excuses"},
}
FAULTS = tuple(CONTROLS)
# The rows of the working record this version cannot read: no independent list of them is held.
LIVE = ("the 333 rows of the pinned judge key in the whole history of the working record, each "
        "matched by identifier, session, time and content to every line of it in the spool and "
        "to the call line of the judge ledger it names by path, byte offset and digest. Neither "
        "the spool nor the ledger is read here: this delivery reads no working record, and whether "
        "each row of it names a ledger line is not established. The classifier's rule, which "
        "excuses any rows of the key inside the window up to 333, holds the bounds of the loss and "
        "not which rows it is made of")

_ABSENT = object()


def _moment(text) -> "datetime | None":
    """The instant an ISO time names, read by the standard library alone and not by the product's
    reader, or None where it names none."""
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _after(moment: str, seconds: float) -> str:
    return (_moment(moment) + timedelta(seconds=seconds)).isoformat()


def _pinned() -> "dict[str, dict]":
    """The rows the foreign runner wrote, by event id and in the order of their times: the order's
    count between the edges of the order's window, both edges held. A row names the session it
    belongs to and its provenance beside its time, kind and fields: the replay files a line
    under the session and provenance the line itself names, and the classifier reads neither.
    Each carries the call line the runner wrote to the judge ledger before the event, as its
    writer wrote it; the back-reference to that line is laid down with the ledger itself. Each
    row names a line of its own, while an invocation is one run of the hook's and is shared by
    the calls of that run: a row is told from another by the line it names and not by the
    invocation."""
    first, last = (_moment(moment) for moment in ORDER["window"])
    # Each share of the span is taken of the whole span, so that the last row lands on the last
    # edge itself and not a rounded step past it.
    span, shares = last - first, ORDER["rows"] - 1
    rows = {}
    for index in range(ORDER["rows"]):
        time = (first + span * index / shares).isoformat()
        # One run of the hook numbers each of its calls alike: two rows share an invocation.
        fields = {"source_key": ORDER["key"], "judge": "method_statement", "timed_out": False,
                 "duration": 1.5, "returncode": 0, "prompt_chars": 120,
                 "invocation_id": f"invocation-{index // 2}"}
        # The call's own time lies a moment before the event's, which is not the call's.
        rows[f"pinned-judge-{index}"] = {
            "time": time, "kind": "judge", "session_id": SESSION, "provenance": "live", "backref": None,
            "fields": fields,
            "ledger": {"ts": (_moment(time) - timedelta(milliseconds=250)).timestamp(), "kind": "call",
                       "invocation_id": fields["invocation_id"], "hook": "Stop", "source": SESSION,
                       **{name: fields[name] for name in CALLED}, "raised": None, "usage": None,
                       "usage_reason": "unparsed", "usage_schema": 1}}
    return rows


def _ledger_line(record: dict) -> bytes:
    """One judge ledger line in the form its writer appends it: the record with its keys sorted
    and a newline."""
    return (json.dumps(record, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8")


def _event(event_id: str, row: dict) -> dict:
    return {"event_id": event_id, "session_id": row["session_id"], "kind": row["kind"],
            "time": row["time"], "provenance": row["provenance"], "backref": row["backref"],
            "fields": row["fields"]}


def _line(event: dict) -> bytes:
    """One spool line in the form the product's emitter writes a line."""
    return b"\n" + json.dumps(event, separators=(",", ":")).encode("utf-8") + b"\n"


def _source(spool: Path, pinned: dict) -> "dict[str, list]":
    """The spool lines the reading of the pinned rows needs, by event id and in the order they
    lie: every line of the pinned key, and every line that holds the event id of a pinned row
    under another key or under none. Each names its file, the byte offset and length of the
    line, the digest of its bytes, the key it declares and the event it carries. A line is not
    dropped for another's sake: the replay files the first line an event id names and ignores
    the rest, whatever their keys, so a later line is where a change hides from the record. Read
    from the bytes of the files alone; a line no newline ends is not read."""
    lines: dict = {}
    for path in sorted(spool.glob("*.jsonl")):
        raw, position = path.read_bytes(), 0
        for part in raw.split(b"\n")[:-1]:
            offset, position = position, position + len(part) + 1
            try:
                event = json.loads(part) if part else None
            except ValueError:  # a torn line carries no event
                event = None
            if not isinstance(event, dict):
                continue
            event_id, fields = event.get("event_id"), event.get("fields")
            of_key = isinstance(fields, dict) and fields.get("source_key") == ORDER["key"]
            if not isinstance(event_id, str) or not event_id or not (of_key or event_id in pinned):
                continue
            lines.setdefault(event_id, []).append({
                "file": path.name, "offset": offset, "length": len(part) + 1,
                "sha256": hashlib.sha256(part).hexdigest(),
                "key": fields.get("source_key") if isinstance(fields, dict) else None, "event": event})
    return lines


# The most a reading takes of the judge ledger for one line it names. A call's line is a few
# hundred bytes; the working ledger is larger than a reading should hold at once.
LEDGER_LINE_MAX = 1 << 20


def _ledger_bytes(handle, offset: int) -> "bytes | None":
    """The bytes of the ledger line that starts at `offset`, with the newline that ends it, read
    from that offset alone and never from the start of the file: None where no line ends within
    `LEDGER_LINE_MAX` bytes of the offset."""
    size = 4096
    while True:
        # Each piece starts at the line's own offset: a longer piece takes the line again, and
        # the pieces of one line are never read on from where the last ended.
        handle.seek(offset)
        taken = handle.read(size)
        end = taken.find(b"\n")
        if end >= 0:
            return taken[:end + 1]
        if len(taken) < size or size >= LEDGER_LINE_MAX:
            return None
        size = min(size * 2, LEDGER_LINE_MAX)


def _ledger(pinned: dict) -> "dict[str, dict | None]":
    """The ledger line each pinned row's back-reference names, read from the ledger's bytes by
    path and byte offset, up to the line's newline: its file, offset, length, digest and record.
    None where no line ends at that offset. A line whose digest is not the one the row names is
    returned with the digest it has, so that the reading names what the ledger holds there. Each
    line is read from its own offset and the ledger is never read whole. The path is one the
    pinned list names: a path a record's row names is not opened here, and a reading of a working
    profile is to admit the paths of its ledger before it opens any."""
    lines, ledgers = {}, {}
    try:
        for event_id, row in pinned.items():
            backref = row["backref"]
            if backref is None:
                continue
            path, offset = backref["path"], backref["offset"]
            if path not in ledgers:
                try:
                    ledgers[path] = open(path, "rb")
                except OSError:
                    ledgers[path] = None
            handle = ledgers[path]
            encoded = None
            if handle is not None and isinstance(offset, int) and offset >= 0:
                encoded = _ledger_bytes(handle, offset)
            if encoded is None:
                lines[event_id] = None
                continue
            try:
                record = json.loads(encoded)
            except ValueError:
                record = None
            lines[event_id] = {"file": Path(path).name, "offset": offset, "length": len(encoded),
                               "sha256": hashlib.sha256(encoded).hexdigest(),
                               "record": record if isinstance(record, dict) else None}
    finally:
        for handle in ledgers.values():
            if handle is not None:
                handle.close()
    return lines


def _where(line: "dict | None") -> "str | None":
    return None if line is None else f"{line['file']} at byte {line['offset']}"


def _alike(first, second) -> bool:
    """Whether two values read from JSON are one value. Python reads `False` and `0`, and `True`
    and `1`, as equal; their JSON text keeps them apart, and keeps `1` from `1.0`."""
    return json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def _apart(first, second) -> bool:
    """Whether two field values differ, or one of them is not held at all."""
    return first is _ABSENT or second is _ABSENT or not _alike(first, second)


def _line_apart(line: dict, row: dict) -> list:
    """Where a spool line differs from the pinned row of its event id: the session it belongs to
    and its provenance, as the replay files them (a line that names neither belongs to the spool
    file that holds it and is live), its time, kind and backref, or a field one of them carries
    and the other does not or holds otherwise."""
    event = line["event"]
    apart = [name for name, same in (
        ("session_id", event.get("session_id", line["file"][:-len(".jsonl")]) == row["session_id"]),
        ("provenance", event.get("provenance", "live") == row["provenance"]),
        ("time", _moment(event.get("time")) == _moment(row["time"])),
        ("kind", event.get("kind") == row["kind"]),
        ("backref", _alike(event.get("backref"), row["backref"]))) if not same]
    fields = event.get("fields")
    fields = fields if isinstance(fields, dict) else {}
    apart += [f"fields.{name}" for name in sorted(set(fields) | set(row["fields"]))
              if _apart(fields.get(name, _ABSENT), row["fields"].get(name, _ABSENT))]
    return apart


def _ledger_id(backref, origin) -> "str | None":
    """The record's id of the ledger line a back-reference names, by the product's own naming of
    an imported row; None where the row names no line."""
    from lib.telemetry import store

    return None if backref is None else store.imported_row_id(backref["path"], backref["offset"],
                                                               backref["sha256"], origin=origin)


def _ledger_apart(record: "dict | None", row: dict) -> list:
    """Where the ledger line a pinned row names differs from the row: it is no readable line, or
    no call, or holds another invocation, source or call, or a call's field one of them carries
    and the other does not, or is written after the event."""
    if record is None:
        return ["line"]
    fields, called, moment = row["fields"], record.get("ts"), _moment(row["time"])
    return [name for name, same in (
        ("kind", _alike(record.get("kind"), "call")),
        ("invocation_id", _alike(record.get("invocation_id"), fields.get("invocation_id"))),
        ("source", _alike(record.get("source"), row["session_id"])),
        *((f"fields.{name}", not _apart(record.get(name, _ABSENT), fields.get(name, _ABSENT)))
          for name in CALLED),
        ("time", isinstance(called, (int, float)) and not isinstance(called, bool)
         and moment is not None and moment.timestamp() >= called)) if not same]


def _row_apart(row: tuple, pinned_row: dict, origin) -> list:
    """Where the record's row differs from the pinned row of its event id: the key it is filed
    under, its session, kind, provenance, time, the ledger line it names and its fields. The row
    is as `read` selects it: event id, session, kind, source key, provenance, time, ledger line
    id and fields."""
    try:
        fields = json.loads(row[7]) if isinstance(row[7], str) else None
    except ValueError:
        fields = None
    return [name for name, same in (
        ("source_key", row[3] == pinned_row["fields"]["source_key"]),
        ("session_id", row[1] == pinned_row["session_id"]),
        ("kind", row[2] == pinned_row["kind"]),
        ("provenance", row[4] == pinned_row["provenance"]),
        ("time", _moment(row[5]) == _moment(pinned_row["time"])),
        ("backref_id", row[6] == _ledger_id(pinned_row["backref"], origin)),
        ("fields", _alike(fields, pinned_row["fields"]))) if not same]


def _finding(cls: str, finding: str, event_id=None, where=None) -> dict:
    return {"class": cls, "event_id": event_id, "source": where, "finding": finding}


def reconcile(pinned: dict, source: dict, rows: list, answer: dict, ledger: dict, origin) \
        -> "tuple[list, dict]":
    """Why the rows of the pinned key are not the rows `pinned` lists, and what was observed.
    Each finding is of one class and names the row and, where a line holds it, the line's file
    and offset. `source` is `_source`'s reading, `rows` the record's rows of the key and of the
    pinned rows' event ids, `answer` the product's classifier's answer on the same record,
    `ledger` is `_ledger`'s reading and `origin` the record's origin, by which the record names
    a ledger line. Every line that holds a pinned row's event id is read against the row under
    whatever key it lies, and the record's row against the row and not against the line: a line
    and a row can agree with each other and both leave the row. The ledger line is read against
    the row likewise. A classifier that excuses the rows while they are not the pinned rows is a
    finding beside the rows' own: its count is no reading of the membership."""
    held = {row[0]: row for row in rows}
    found, linked = [], 0
    for event_id, row in sorted(pinned.items()):
        lines = source.get(event_id, [])
        own = [line for line in lines if line["key"] == ORDER["key"]]
        if not own:
            held_by = ", while the record holds a row of it" if event_id in held \
                else ", nor by any row of the record"
            found.append(_finding("pinned-row-unsourced", f"pinned row {event_id} at {row['time']} is "
                                 f"held by no line of the pinned key{held_by}", event_id))
        for line in lines:
            apart = _line_apart(line, row)
            if apart:
                found.append(_finding("pinned-row-altered", f"the line {_where(line)} of pinned row "
                                     f"{event_id} differs from the pinned row in {apart}", event_id,
                                     _where(line)))
        record = held.get(event_id)
        if record is None:
            found.append(_finding("pinned-row-not-held", "the record holds no row of pinned row "
                                 f"{event_id}, which " + ("the line "
                                     f"{_where(own[0])} holds" if own else "no line of the pinned key holds"),
                                 event_id, _where(own[0]) if own else None))
        else:
            apart = _row_apart(record, row, origin)
            if apart:
                found.append(_finding("record-row-altered", f"the record's row of pinned row {event_id} "
                                     f"differs from the pinned row in {apart}", event_id))
        backref, line = row["backref"], ledger.get(event_id)
        if backref is not None and line is None:
            found.append(_finding("ledger-line-unread", f"no line lies in {backref['path']} at byte "
                                 f"{backref['offset']} where pinned row {event_id} names its call",
                                 event_id))
        elif line is not None:
            where = f"{line['file']} at byte {line['offset']}"
            if line["sha256"] != backref["sha256"]:
                found.append(_finding("ledger-line-unread", f"the ledger line {where} that pinned row "
                                     f"{event_id} names is held under the digest {line['sha256']}, "
                                     f"not {backref['sha256']}", event_id, where))
            apart = _ledger_apart(line["record"], row)
            if apart:
                found.append(_finding("ledger-row-altered", f"the ledger line {where} of pinned row "
                                     f"{event_id} differs from the row in {apart}", event_id, where))
            elif line["sha256"] == backref["sha256"]:
                linked += 1
    for event_id, lines in sorted(source.items()):
        if event_id not in pinned:
            found.append(_finding("source-row-foreign", f"a line {_where(lines[0])} holds event {event_id} of "
                                 f"the pinned key at {lines[0]['event'].get('time')}, which is not one of "
                                 f"the pinned rows", event_id, _where(lines[0])))
    for event_id, row in sorted(held.items()):
        if event_id not in pinned:
            unsourced = ", and no line of the spool holds it" if event_id not in source else ""
            found.append(_finding("record-row-foreign", f"the record holds row {event_id} of the pinned key at "
                                 f"{row[5]}, which is not one of the pinned rows{unsourced}", event_id,
                                 _where(source[event_id][0]) if event_id in source else None))
    excused = (answer.get("excused") or {}).get(ORDER["loss"])
    failures = [failure for failure in answer.get("failures") or []
                if failure.get("source_key") == ORDER["key"]]
    of_key = [[line for line in lines if line["key"] == ORDER["key"]]
              for lines in source.values()]
    moments = sorted(moment for moment in (_moment(line["event"].get("time"))
                                           for lines in of_key for line in lines)
                     if moment is not None)
    observed = {"pinned": len(pinned), "source": sum(bool(lines) for lines in of_key),
                "record": sum(row[3] == ORDER["key"] for row in rows), "excused": excused,
                "ledger": linked,
                "refused": [failure.get("class") for failure in failures],
                "repeated": sum(len(lines) - 1 for lines in source.values()),
                "edges": [moment.isoformat() for moment in (moments[0], moments[-1])] if moments else None}
    if found and not failures:
        found.append(_finding("classifier-admits", f"the classifier fails no row of the pinned key and "
                             f"excuses {excused} of them as the pinned loss where {found[0]['finding']}"))
    elif not found and excused != len(pinned):
        found.append(_finding("classifier-count", f"the classifier excuses {excused} rows of the pinned key "
                             f"as the pinned loss where the pinned rows are {len(pinned)}"))
    elif not found and failures:
        found.append(_finding("classifier-refuses", f"the classifier fails the pinned key where the record's "
                             f"rows are the pinned rows: {failures}"))
    return found, observed


def drift() -> list:
    """Where the product pins other rows than the order does: another key, loss, window or count."""
    from lib.telemetry import report

    return [_finding("pinned-constants", f"the product pins {name} as {got!r} where the order gives {want!r}")
            for name, want, got in (("the key", ORDER["key"], report.FOREIGN_JUDGE_KEY),
                                    ("the loss", ORDER["loss"], report.FOREIGN_JUDGE_LOSS),
                                    ("the window", ORDER["window"], tuple(report.FOREIGN_JUDGE_WINDOW)),
                                    ("the count", ORDER["rows"], report.FOREIGN_JUDGE_ROWS))
            if got != want]


@contextlib.contextmanager
def _resolved(world: "_World"):
    """The product's own lookups resolve to the world: its record, its spool and its engine state."""
    from lib import config_root

    with mock.patch.dict(os.environ, {"AGENTCTL_TELEMETRY_DB": str(world.record),
                                      "AGENTCTL_TELEMETRY_SPOOL": str(world.spool)}), \
            mock.patch.object(config_root, "agentctl_state_dir", lambda: world.state):
        yield


class _World:
    """One private world of the pinned judge rows, built as the product builds a record. `alter`
    names the one change of a control: in the spool before the replay reads it, or in the record
    after the replay wrote it."""

    def __init__(self, base: Path, alter: "str | None" = None) -> None:
        self.base, self.alter = base, alter
        self.record, self.spool, self.state = base / "record.sqlite", base / "spool", base / "state"
        self.ledger = base / "judge-ledger.jsonl"
        self.pinned = _pinned()
        self._lay_ledger()

    def _lay_ledger(self) -> None:
        """The judge ledger the runner wrote, a call line per pinned row where each line's
        back-reference says, and each row's back-reference to it: the offset the line lies at and
        the digest of the line the runner wrote. Where a control has the ledger hold another
        line for the call, the row still names the line the runner wrote; where a control has
        the ledger end before a row's call, the row still names that line at the offset it lies
        at in the whole ledger."""
        self.base.mkdir(parents=True, exist_ok=True)
        raw, position = b"", 0
        for index, row in enumerate(self.pinned.values()):
            written = {**row["ledger"], "returncode": 1} \
                if self.alter == "judge-row-ledger-otherwise" and index == CHANGED else row["ledger"]
            encoded = _ledger_line(written)
            row["backref"] = {"path": str(self.ledger), "offset": position,
                              "sha256": hashlib.sha256(_ledger_line(row["ledger"])).hexdigest()}
            # The ledger ends before the changed row's call: the lines before it lie where each
            # row names its own, and no line lies where each later row names its call.
            ended = self.alter == "judge-row-ledger-unread" and index >= CHANGED
            if not ended:
                raw, position = raw + encoded, position + len(encoded)
            else:
                position += len(encoded)
        self.ledger.write_bytes(raw)

    def _written(self, event_id: str, row: dict) -> list:
        """The lines the changed row is written as before the replay reads them: the row's own,
        unless the control changes it, writes it again, or writes its event id under another
        key before or after its own line."""
        from lib.telemetry import emit

        alter, fields = self.alter, row["fields"]
        layered = {**row, "fields": {**fields, LAYERED_ROW[1]: LAYERED_ROW[2]}}
        other_key = {**row, "fields": {**fields, "source_key": ANOTHER_KEY}}
        if alter == "judge-row-unlinked":
            return [_event(event_id, {**row, "backref": None})]
        if alter == "judge-row-substituted":
            return [_event(SUBSTITUTED, {**row, "time": _after(row["time"], 7.0),
                                         "fields": {**fields, "invocation_id": "invocation-again"}})]
        if alter == "judge-row-of-another-session":
            return [_event(event_id, {**row, "session_id": ANOTHER_SESSION})]
        if alter == "judge-row-wrong-layer":
            return [_event(event_id, layered)]
        if alter == "judge-row-wrong-marker":
            return [_event(event_id, {**row, "fields": {**fields, emit.WRITER_MARKER: 1}})]
        if alter == "judge-row-field-of-another-type":
            return [_event(event_id, {**row, "fields": {**fields, "timed_out": 0}})]
        if alter in (REPEATED, OTHERWISE):
            # The row's line a second time, alike or with a layer the first line lacks.
            return [_event(event_id, row), _event(event_id, layered if alter == OTHERWISE else row)]
        if alter == "judge-row-under-another-key":
            return [_event(event_id, row), _event(event_id, other_key)]
        if alter == "judge-row-first-written-under-another-key":
            return [_event(event_id, other_key), _event(event_id, row)]
        return [_event(event_id, row)]

    def _events(self) -> list:
        """The events the spool holds, in the order written: the pinned rows, with the lines the
        control writes for the row it changes and the row it adds, and two rows of other keys
        among them."""
        events = []
        for index, (event_id, row) in enumerate(self.pinned.items()):
            events += self._written(event_id, row) if index == CHANGED else [_event(event_id, row)]
        if self.alter == "judge-row-added":
            _, row = next(iter(self.pinned.items()))
            events.insert(1, _event(ADDED, {**row, "time": _after(row["time"], 0.5),
                                            "fields": {**row["fields"], "invocation_id": "invocation-added"}}))
        # Rows of other keys lie among the pinned rows, as they lie in the spool: another judge's
        # row, of the same shape, and a shell command read from a transcript, in the shape the
        # importer writes it.
        events[1:1] = [_event(OTHER_JUDGE, {"time": _after(self.pinned["pinned-judge-0"]["time"], 1.0),
                                           "kind": "judge", "session_id": SESSION, "provenance": "live",
                                           "backref": None,
                                           "fields": {"source_key": ANOTHER_KEY, "judge": "another",
                                                      "timed_out": False, "duration": 1.5, "returncode": 0,
                                                      "prompt_chars": 120, "invocation_id": "invocation-another"}})]
        events.insert(102, _event(OTHER_TOOL, {"time": _after(self.pinned["pinned-judge-100"]["time"], 1.0),
                                              "kind": "bash", "session_id": SESSION, "provenance": "live",
                                              "backref": None,
                                              "fields": {"source_key": "transcript:Bash", "program": "git",
                                                         "verb": "status", "exit": 0}}))
        return events

    def write(self) -> None:
        """The world as the product leaves it: the lines written as its emitter writes them, the
        record built from them by its own replay, and the change a control makes in the record."""
        from lib.telemetry import emit, store

        self.spool.mkdir(parents=True)
        self.state.mkdir()
        events = self._events()
        with _resolved(self):
            store.open_scratch(self.record).close()
            with open(emit.spool_path(SESSION), "wb") as handle:
                handle.write(b"".join(_line(event) for event in events))
            # Two controls lay a layer on a judge row, which a judge row of the product never
            # carries: the export allowlist classifies no layer on a row of that kind, so the
            # suite's guard is told of that one row here, for this replay alone.
            layered = self.alter in ("judge-row-wrong-layer", OTHERWISE)
            with acceptance.fed_events(LAYERED_ROW) if layered else contextlib.nullcontext():
                taken = store.replay(SESSION)
            # A line written a second time is ignored by the replay and is no row of its own.
            rows = len({event["event_id"] for event in events})
            if taken["failed"] or taken["deferred"] or taken["torn"] or taken["inserted"] != rows:
                raise acceptance.ContractError(f"the product's replay left the spool unread: {taken}")
        self._change()

    def _change(self) -> None:
        """What a control changes in the record after the replay wrote it, as a record written by
        another path could hold it: a pinned row gone, its time moved off its line, its
        provenance turned to imported, or a second copy of it under another event id."""
        from lib.telemetry import store

        changed = f"pinned-judge-{CHANGED}"
        conn = store.open_writable(self.record)
        try:
            with conn:
                if self.alter == "judge-row-missing":
                    conn.execute("DELETE FROM events WHERE event_id = ?", (changed,))
                elif self.alter == "judge-row-of-another-provenance":
                    conn.execute("UPDATE events SET provenance = 'imported' WHERE event_id = ?", (changed,))
                elif self.alter == "judge-row-changed-in-record":
                    conn.execute("UPDATE events SET time = ? WHERE event_id = ?",
                                 (_after(self.pinned[changed]["time"], 1.0), changed))
                elif self.alter == "judge-row-doubled":
                    conn.execute(
                        "INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, "
                        "backref_id, child_session_id, fields) SELECT ?, session_id, kind, source_key, "
                        "provenance, time, backref_id, child_session_id, fields FROM events "
                        "WHERE event_id = ?", (DOUBLED, changed))
        finally:
            conn.close()

    def read(self) -> tuple:
        """The record's rows of the pinned key and of the pinned rows' event ids under any key, the
        classifier's answer on the world and the record's origin, as the product gives them: the
        rows as its replay wrote them or another path holds them, the answer as its check takes
        it."""
        from lib.telemetry import report, store

        with _resolved(self):
            conn = store.open_record_readonly(self.record)
            try:
                ids = list(self.pinned)
                rows = conn.execute(
                    "SELECT event_id, session_id, kind, source_key, provenance, time, backref_id, fields "
                    f"FROM events WHERE source_key = ? OR event_id IN ({', '.join('?' * len(ids))}) "
                    "ORDER BY time", (ORDER["key"], *ids)).fetchall()
                live, _ = report.unresolved_source_keys(conn)
                answer = report.classify_unresolved(conn, live, None)
            finally:
                conn.close()
            origin = store.origin_id()
        return rows, answer, origin


def _findings(world: "_World") -> "tuple[list, dict]":
    """What the reconciliation finds in the world and what it observed."""
    rows, answer, origin = world.read()
    return reconcile(world.pinned, _source(world.spool, world.pinned), rows, answer,
                     _ledger(world.pinned), origin)


def positive(spec) -> dict:
    """The pinned rows as the product's replay writes them from their lines: each held by lines
    and one record row equal to it, naming a ledger line that holds its call, no other line or
    row of the key, and the classifier excusing exactly those rows under the name of the loss."""
    root = Path(spec.root) / "pinned-judge"
    root.mkdir()
    world = _World(root)
    world.write()
    found, observed = _findings(world)
    found = drift() + found
    return {"ok": not found, "diagnostic": found[0]["finding"] if found else None,
            "findings": [entry["finding"] for entry in found], **observed}


def negative(spec, fault: str) -> dict:
    """The same reading on the world `fault` alters, after the unaltered world has proved. The
    fault is refused when the classes its change must raise are found, every finding is of a
    class the change can raise, and the classifier answers as the change makes it."""
    if fault not in CONTROLS:
        raise acceptance.ContractError(f"the pinned judge family knows no fault {fault!r}")
    control = CONTROLS[fault]
    root = Path(spec.root) / f"pinned-judge-{fault}"
    root.mkdir()
    whole = _World(root / "whole")
    whole.write()
    baseline = _findings(whole)[0]
    if baseline:
        raise acceptance.ContractError(f"{fault}: the control's own whole world is not read as the pinned "
                                       f"rows: {baseline[0]['finding']}")
    world = _World(root / "altered", fault)
    world.write()
    found, observed = _findings(world)
    classes = {entry["class"] for entry in found}
    other = [entry["finding"] for entry in found if entry["class"] not in control["classes"]]
    if other:
        raise acceptance.ContractError(f"{fault}: refused for another cause: {other}")
    if observed["refused"] != ([] if control["classifier"] == "excuses" else control["classifier"]):
        raise acceptance.ContractError(f"{fault}: the classifier fails the pinned key with "
                                       f"{observed['refused']} where the change makes it "
                                       f"{control['classifier']}")
    return {"rejected": [f"{fault}: {entry['finding']}" for entry in found]
            if control["cause"] <= classes else [],
            "fault": fault, "classes": sorted(classes), "answered": observed}


PINNED_FAMILY = acceptance.Family(
    "report-pinned-judge", ("report",), positive, negative, FAULTS, live=(LIVE,),
    entries=("lib.telemetry.report.unresolved_source_keys", "lib.telemetry.report.classify_unresolved",
             "lib.telemetry.store.replay"))
