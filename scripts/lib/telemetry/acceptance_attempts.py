"""The judge's dispatch attempts reconciled by attempt, for the acceptance of `check-tokens`.

Difficulty removed: the judge's tokens could be read as complete because the ledger and the record
agree, though the record's judge rows are made from the ledger's lines and the import derives its
judge events from the same lines. And a ledger line that carries no usage could be excused by the
reason it names alone.

Sources. The judge ledger: one line per call. The record: one judge event and one judge row per
attempt. The transcripts: the usage of the child session an attempt's event names. The inventory:
one line per dispatch, written by the side that dispatched and independent of the other three. An
inventory attempt joins a ledger line by its time, and the two must then name the same invocation.
A ledger line joins its judge event by the row the event names.

Rules. Every attempt of the inventory has a ledger line, every ledger line an attempt, and every
ledger line exactly one judge event naming its row. Two attempts of one invocation are two attempts.
The usage of an attempt is reported alike by its ledger line, its judge row and, where it has
one, its transcript. An attempt is covered only within the inventory's scope: past its end
attempts are unknown and are never read as none. A ledger line past the collector's committed read is
a pending read.

An exception (a ledger line without usage) is evidenced by its reason, its time, its host and its
marker. `not_requested` needs a correct time, no fixed writer's mark and a landing record that places
it before or after the fix. A call that ended without a response, an unparsed reply and a reply
without usage are evidenced by their names. `usage_unavailable:<host>` is evidenced for a host the
writer names. A line older than the usage schema is history: nothing in it can be verified here.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from lib.telemetry import store

COLUMNS = ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")
USAGE = (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
         ("cache_creation_input_tokens", "cache_write_tokens"), ("cache_read_input_tokens", "cache_read_tokens"))
NOT_REQUESTED = "not_requested"
ANSWERED_BADLY = ("timed_out", "raised", "unparsed", "no_usage")
HOSTS = ("claude", "cursor", "opencode")
HOST_PREFIX = "usage_unavailable:"
BEFORE_FIX = "usage_not_requested_before_fix"
PRE_FIX_WRITER = "pre_fix_writer:not_requested"
OLDER_THAN_SCHEMA = "without_usage_before_schema"


def moment(ts) -> "datetime | None":
    """The time a ledger line or an inventory attempt carries: epoch seconds or an ISO time with its
    offset. None for a time that is missing, without an offset or malformed."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return datetime.fromtimestamp(ts, timezone.utc)
    if isinstance(ts, str):
        try:
            found = datetime.fromisoformat(ts)
        except ValueError:
            return None
        return found if found.tzinfo else None
    return None


def excuse(line: dict, bound: "datetime | None") -> "tuple[str | None, str | None]":
    """(the class of the exception, why the line without usage is not an evidenced exception)."""
    if not line["schema"]:
        return OLDER_THAN_SCHEMA, None
    reason = line["reason"]
    if reason is None:
        return None, "a judge line without usage names no reason"
    if reason != NOT_REQUESTED:
        if reason in ANSWERED_BADLY or (reason.startswith(HOST_PREFIX) and reason[len(HOST_PREFIX):] in HOSTS):
            return reason, None
        return None, f"a judge line without usage names no documented exception: {reason}"
    if line["marked"]:
        return None, "a not_requested line marked by the fixed writer"
    if line["when"] is None:
        return None, "a not_requested line without a correct time"
    if bound is None:
        return None, "a not_requested line no landing record places"
    return (BEFORE_FIX if line["when"] < bound else PRE_FIX_WRITER), None


def read_inventory(path: Path) -> dict:
    """The inventory's scope and attempts. ValueError when the file cannot be read as one."""
    scope, attempts = None, []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError(f"{path}: a line that is no object")
            if obj.get("kind") == "scope":
                scope = (moment(obj.get("from")), moment(obj.get("to")))
            elif obj.get("kind") == "attempt":
                attempts.append({"attempt": obj.get("attempt"), "invocation_id": obj.get("invocation_id"),
                                 "judge": obj.get("judge"), "when": moment(obj.get("ts"))})
            else:
                raise ValueError(f"{path}: a line of no known kind")
    return {"scope": scope, "attempts": attempts}


def _lines(conn, ledger: Path, origin: str) -> "tuple[list, int]":
    """(the ledger's call lines before the committed read of its current generation, how many complete
    call lines follow that read). A line is read by this module, never by the collector's reader."""
    with open(ledger, "rb") as handle:
        first = handle.readline()
    row = conn.execute("SELECT byte_offset FROM import_offsets WHERE source = ? AND generation = ? "
                       "AND consumer = 'tokens'", (str(ledger), hashlib.sha256(first).hexdigest())).fetchone()
    committed = row[0] if row else 0
    lines, pending, position = [], 0, 0
    with open(ledger, "rb") as handle:
        for raw in handle:
            start, position = position, position + len(raw)
            obj = json.loads(raw)
            if not isinstance(obj, dict) or obj.get("kind") != "call":
                continue
            if start >= committed:
                pending += 1
                continue
            usage = obj.get("usage")
            lines.append({"row": store.imported_row_id(str(ledger), start, hashlib.sha256(raw).hexdigest(), origin),
                          "offset": start, "invocation": obj.get("invocation_id"), "judge": obj.get("judge"),
                          "when": moment(obj.get("ts")), "reason": obj.get("usage_reason"),
                          "schema": "usage_schema" in obj, "marked": bool(obj.get("writer_marker")),
                          "usage": None if not isinstance(usage, dict) else {
                              column: int(usage.get(key) or 0) for key, column in USAGE}})
    return lines, pending


def reconcile(conn, ledger: Path, origin: str, inventory: Path, bound: "datetime | None", known=()) -> dict:
    """The attempts of one reading joined between the inventory, the judge ledger, the record and the
    transcripts. `refused` names each difference; the counts stand beside them whatever the verdict."""
    counted = read_inventory(inventory)
    lines, pending = _lines(conn, ledger, origin)
    refused = []
    if pending:
        refused.append(f"a pending read of the judge ledger: {pending} call lines past the committed read")
    refused += [f"a judge line without a correct time: the line at byte {line['offset']}"
                for line in lines if line["when"] is None]
    refused += _against_rows(conn, lines)
    events, derived = _against_events(conn, lines, refused)
    refused += _against_inventory(counted, lines)
    excused, pinned = _excused(lines, bound, known, refused)
    if pinned["known_without_line"]:
        refused.append(f"a known invocation no excused line carries: {', '.join(pinned['known_without_line'])}")
    of_invocation = {}
    for attempt in counted["attempts"]:
        of_invocation.setdefault(attempt["invocation_id"], set()).add(attempt["attempt"])
    scope = counted["scope"] or (None, None)
    return {"attempts": {"inventory": len(counted["attempts"]), "ledger": len(lines), "judge_events": len(events),
                         "pending_ledger_lines": pending,
                         "invocations_with_several_attempts": sum(len(names) > 1 for names in of_invocation.values())},
            "scope": [when.isoformat() if when else None for when in scope],
            "historical": f"{derived} judge events derive from the ledger and witness no attempt",
            "excused": excused, "pinned": pinned, "refused": refused}


def _against_rows(conn, lines) -> list:
    """Every line with usage has a judge row with the same usage, and every judge row a line."""
    rows = {r[0]: (r[1], dict(zip(COLUMNS, r[2:]))) for r in conn.execute(
        f"SELECT ledger_row_id, has_usage, {', '.join(f'COALESCE({c}, 0)' for c in COLUMNS)} FROM judge_usage")}
    found = []
    for line in lines:
        if line["row"] not in rows:
            if line["usage"] is not None:
                found.append(f"a ledger line with usage the record holds no row for: the line at byte {line['offset']}")
        elif bool(rows[line["row"]][0]) != (line["usage"] is not None) or (
                rows[line["row"]][0] and rows[line["row"]][1] != line["usage"]):
            found.append(f"a ledger line the record's judge row reports differently: the line at byte {line['offset']}")
    return found + [f"a judge row of the record no ledger line names: {row}" for row in sorted(
        set(rows) - {line["row"] for line in lines})]


def _against_events(conn, lines, refused) -> "tuple[list, int]":
    """Every ledger line has one judge event that names its row and its invocation."""
    by_row = {line["row"]: line for line in lines}
    naming, children, derived = {}, {}, 0
    events = [tuple(r) for r in conn.execute(
        "SELECT event_id, backref_id, child_session_id, provenance, fields FROM events WHERE kind = 'judge' "
        "ORDER BY time, event_id")]
    for event_id, backref, child, provenance, raw in events:
        derived += provenance != "live"
        if backref is None and child is None:
            refused.append(f"a judge event naming neither a ledger line nor a transcript: {event_id}")
            continue
        if backref is not None:
            if backref not in by_row:
                refused.append(f"a judge event naming no ledger line of the committed read: {event_id}")
            else:
                naming.setdefault(backref, []).append(event_id)
                given = json.loads(raw).get("invocation_id")
                if given != by_row[backref]["invocation"]:
                    refused.append(f"the invocation of a judge event: {event_id} gives {given!r}, its ledger line "
                                   f"{by_row[backref]['invocation']!r}")
        if child is not None:
            children.setdefault(child, []).append((event_id, backref))
    for line in lines:
        count = len(naming.get(line["row"], ()))
        if count == 0:
            refused.append(f"a ledger line no judge event names: the line at byte {line['offset']}")
        elif count > 1:
            refused.append(f"judge events naming one ledger line: {count} events name the line at byte "
                           f"{line['offset']}")
    for child, named in sorted(children.items()):
        if len(named) > 1:
            refused.append(f"a child session two attempts name: {child}")
            continue
        held = conn.execute(f"SELECT COUNT(*), {', '.join(f'COALESCE(SUM({c}), 0)' for c in COLUMNS)} "
                            f"FROM token_usage WHERE session_id = ?", (child,)).fetchone()
        line = by_row.get(named[0][1])
        if held[0] and line is not None and line["usage"] is not None and dict(zip(COLUMNS, held[1:])) != line["usage"]:
            refused.append(f"a judge attempt its ledger line and a transcript report differently: {named[0][0]}")
    return events, derived


def _against_inventory(counted: dict, lines: list) -> list:
    """Every attempt of the inventory has a ledger line at its time naming the same invocation, every
    ledger line such an attempt, and every attempt inside the inventory's scope (a line is placed
    by the attempt at its time, so the attempts alone are held against the scope)."""
    attempts, scope, refused = counted["attempts"], counted["scope"], []
    if scope is None or None in scope:
        refused.append("the inventory states no scope: the coverage of attempts is unknown")
    elif any(item["when"] is not None and not scope[0] <= item["when"] <= scope[1] for item in attempts):
        refused.append("attempts outside the inventory's scope are unknown, never none")
    refused += [f"an attempt the inventory lists twice: {name}" for name in sorted({a["attempt"] for a in attempts})
                if sum(other["attempt"] == name for other in attempts) > 1]
    refused += [f"an inventory attempt without a correct time: {attempt['attempt']}"
                for attempt in attempts if attempt["when"] is None]
    at_time = {}
    for attempt in attempts:
        at_time.setdefault(attempt["when"], [[], []])[0].append(attempt)
    for line in lines:
        at_time.setdefault(line["when"], [[], []])[1].append(line)
    for when, (here, there) in at_time.items():
        spare, substituted = list(there), False
        for attempt in here:
            found = next((line for line in spare if (line["invocation"], line["judge"])
                          == (attempt["invocation_id"], attempt["judge"])), None)
            if found is not None:
                spare.remove(found)
            elif len(here) == len(there):
                refused.append("the invocation of an attempt: the inventory and the ledger name different "
                               f"attempts at {when.isoformat() if when else 'a time that is not correct'}")
                substituted = True
                break
            else:
                refused.append(f"an attempt of the inventory no ledger line names: {attempt['attempt']}")
        if not substituted:
            refused += [f"a ledger line no attempt of the inventory names: the line at byte {line['offset']}"
                        for line in spare]
    return refused


def _excused(lines, bound, known, refused) -> "tuple[dict, dict]":
    """The lines without usage by the class their evidence gives. The lines of a known invocation are
    counted by rows and listed by invocation: two lines of one invocation are two rows and one
    invocation."""
    excused, pinned = {}, {"rows": 0, "invocations": []}
    for line in lines:
        # A line without a correct time is already refused as such; its exception is not judged twice.
        if line["usage"] is not None or line["when"] is None:
            continue
        kind, why = excuse(line, bound)
        if why:
            refused.append(f"{why}: the line at byte {line['offset']}")
            continue
        excused[kind] = excused.get(kind, 0) + 1
        if kind in (BEFORE_FIX, PRE_FIX_WRITER) and line["invocation"] in known:
            pinned["rows"] += 1
            pinned["invocations"].append(line["invocation"])
    pinned["invocations"] = sorted(set(pinned["invocations"]))
    pinned["known_without_line"] = sorted(set(known) - set(pinned["invocations"]))
    return excused, pinned