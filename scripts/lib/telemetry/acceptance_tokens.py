"""The `tokens` mode of the acceptance command behind the product's own `check-tokens`.

Difficulty removed: the order's conservation of one task's tokens and its coverage of the imported
history could be read as passed from the product's own verdict alone, and from a ledger the record
agrees with, though the record's judge rows are made from the ledger's own lines.

One path reads every input, private or live. It names its sources first: the record, the
transcripts, the judge ledger, the inventory of the judge's dispatch attempts, the landing record
of the delivery and the invocations the order pins. One that is absent is missing evidence (2) and
nothing is read. The judge's attempts are then reconciled by attempt between the inventory, the
ledger, the record and the transcripts (acceptance_attempts), and the product's own routes are
read with the clauses asked. A difference is a rejection (1), whatever else is missing; a reading
that cannot be taken is missing evidence (2); nothing found is 0.

Two routes of the product are read. The task route: the tokens of one task by role and phase are
the messages of its epochs, each counted once by message id across copies, with the tokens of its
judge calls added; a transcript deleted after its committed read is counted from the record alone,
and the births of a context the order requires are present. Where `--task-epoch-totals` is given the
same reading is held against the R6 grouped output. The landing route: the imported corpus is
covered, and the judge ledger's lines without usage are excused as the landing record of the
delivery binds them.

A pass of the product is not the end of a reading. On a private world the product's readings are
also reconciled with tables written in this file, never from the code judged: the tokens of each
epoch against the version view and the record's rows, the judge tokens only the ledger reports, and
the ledger against the rule the product documents for itself. The latter is an observation of the
product, kept apart from the path's rules: the product files a line it cannot place in time as
written before the fix, where the path refuses the line.

The same path is first exercised on a matrix of private worlds. The fixture is one task that
crosses two Core versions: its first epoch is opened by the root session on the first head, its
second by the session that resumed the work on the second. Its transcripts hold a specialist's
messages, a spawned child's, the copies a resumed session carries of the root session's messages,
and a transcript deleted after its committed read. The valid worlds answer 0; a world altered in
one place answers 1 naming its rule; a source taken away answers 2. A world that answers otherwise
is a defect of this fixture, and the mode answers 2.

Live evidence is not taken in this version: the working record is not read under the guard the mode
runs in, and the product resolves no inventory of the judge's dispatch attempts, no landing record
and no pinned invocations. The mode names each obligation unavailable and answers 2.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance, acceptance_attempts
from lib.telemetry.acceptance import ContractError, load_script

PROVED, REJECTED, MISSING = 0, 1, acceptance.MISSING_EVIDENCE
ZERO = datetime(2026, 12, 1, tzinfo=timezone.utc)
TASK, ROOT, RESUMED, CHILD, GONE = "fixture-tokens", "fixture-root", "fixture-resumed", "fixture-copy", "fixture-gone"
HEADS = ("1" * 40, "2" * 40)
ORIGIN = "fixture:origin"
EPOCHS, CLASSES = ("epoch:first", "epoch:second"), ("small", "large")
COLUMNS = ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
VIEW_KEYS = ("input", "output", "cache_write", "cache_read")
COMPACTION_S, LANDING_S, LANDING_LAG_S, INVENTORY_S = 300.0, 700.0, 5.0, 760.0
BEFORE_FIX = acceptance_attempts.BEFORE_FIX
PRE_FIX_WRITER = acceptance_attempts.PRE_FIX_WRITER
PINNED = "pinned_not_requested"
# (message id, session, seconds, (input, output, cache write, cache read), index of its epoch)
MESSAGES = (
    ("m1", ROOT, 50.0, (10, 5, 0, 0), 0), ("m2", ROOT, 150.0, (20, 7, 3, 100), 0),
    ("m3", ROOT, 250.0, (5, 5, 0, 200), 0), ("m4", ROOT, 350.0, (30, 2, 10, 50), 0),
    ("m5", "agent", 160.0, (8, 4, 0, 0), 0), ("m6", "agent", 170.0, (2, 2, 0, 0), 0),
    ("m7", CHILD, 190.0, (1, 1, 0, 0), 0), ("m8", CHILD, 260.0, (4, 4, 0, 0), 0),
    ("m9", GONE, 210.0, (6, 3, 0, 0), 0), ("m10", GONE, 270.0, (2, 1, 0, 0), 0),
    ("m11", RESUMED, 450.0, (7, 3, 1, 20), 1), ("m12", RESUMED, 460.0, (9, 6, 2, 30), 1))
# (name, judge, seconds, counts): a judge call the ledger carries with its usage.
CALLS = (("j1", "fixture-thinker", 120.0, (3, 2, 0, 0)), ("j2", "fixture-reviewer", 220.0, (1, 1, 0, 0)))
# (session, seconds, node): the commands that move a session between the nodes, by session.
STEPS = {ROOT: ((100.0, "PLANNING"), (200.0, "EXECUTING")), RESUMED: ((410.0, "EXECUTING"),)}
# (name, seconds): a judge line that never asked for its usage.
LOSSES = (("x1", 690.0), ("x2", 720.0), ("x3", 730.0))
KNOWN = ("inv-x1", "inv-x3")
ATTEMPTS = tuple(name for name, *_ in CALLS) + tuple(name for name, _ in LOSSES)
# The message of one usage line more in a transcript: the root transcript's after its read, or one
# in a transcript the collector never saw.
LATE = ("m12", ROOT, 460.0, (1, 1, 0, 0))
# (name, reason, seconds, a time without an offset): the lines a world adds to its ledger.
ADDED = {"untimed": ("x4", "not_requested", None, False), "naive": ("x5", "not_requested", 695.0, True),
         "host": ("h1", "usage_unavailable:cursor", 735.0, False),
         "ghost": ("g1", "usage_unavailable:fixture-host", 750.0, False), "unreasoned": ("n1", None, 740.0, False),
         "retry": ("x2b", "not_requested", 725.0, False)}
OPTIONS = ("task", "require_spawn", "require_compaction", "imported_coverage", "bound_pr", "task_epoch_totals")
# The ask the matrix reads: the task and the corpus under the landing of delivery 7.
FULL = {"task": TASK, "require_spawn": True, "require_compaction": True, "imported_coverage": True,
        "bound_pr": 7, "task_epoch_totals": True}
# What an offline run does not take, by the source that would hold it.
LIVE = {"record": "the tokens of the task in the working record, read after their import",
        "transcripts": "a specialist's real spawn and a real compaction of the task's own context, in its "
                      "real transcripts",
        "judge ledger": "the judge's real calls, in the working judge ledger",
        "inventory of the judge's dispatch attempts": "a separate inventory of the judge's real dispatch "
                                                     "attempts",
        "landing record": "the landing record of the delivery, read against the record's land:landed event",
        "pinned invocations": "the invocation ids the order pins, each carried by an excused line"}
# (source, the attribute of a world or of the profile holding its path, its roots or no path).
SOURCES = (("record", "record"), ("transcripts", "projects"), ("judge ledger", "ledger"),
           ("inventory of the judge's dispatch attempts", "inventory"), ("landing record", "landing"),
           ("pinned invocations", "known"))
# The gaps the fixture holds on every world it writes, which a refusal of the product does not name:
# the transcript deleted after its committed read, and the judge rows of the lines that never asked
# for their usage.
HELD_GAPS = ("source_deleted_after_read", "judge_rows_without_usage")
KEEP = ("ok", "conserved", "cells", "births", "missing_births", "gaps", "judge_calls", "judge_rows_in_both_sources",
        "unexpected_judge_count", "deleted_sources", "covered", "uncovered", "excused", "failures", "judge")


def _at(seconds: float) -> str:
    return (ZERO + timedelta(seconds=seconds)).isoformat()


def _sums(groups) -> dict:
    """The sum of token counts given as tuples in the order of `COLUMNS`."""
    total = dict.fromkeys(COLUMNS, 0)
    for counts in groups:
        for column, value in zip(COLUMNS, counts):
            total[column] += value
    return total


def _differs(what: str, given, expected) -> "str | None":
    return None if given == expected else f"{what}: the product gives {given!r}, the fixture's rule {expected!r}"


def _name(line: str) -> str:
    """The rule a difference is named by: what precedes its first colon."""
    return line.split(":")[0]


def _lines(*refusals) -> list:
    """The refusals that hold, in the order given."""
    return [refusal for refusal in refusals if refusal]


def _put(conn, table: str, row: dict) -> None:
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 tuple(row.values()))


def _usage_line(message, session=None) -> dict:
    """One assistant message of a transcript carrying its usage, as the recorder writes it."""
    return {"type": "assistant", "timestamp": _at(message[2]), "sessionId": session or message[1],
            "message": {"id": message[0], "model": "claude-test", "content": [{"type": "text", "text": "ok"}],
                        "usage": dict(zip(USAGE_KEYS, message[3]))}}


def _raw(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


def _role(session: str) -> str:
    """The role of a session's messages: a specialist's transcript is an agent tool's, a spawned
    child's is a child's, and a root session's and a resumed one's are the root's."""
    if session == "agent":
        return "agent-tool"
    return "spawned-child" if session in (CHILD, GONE) else "root"


def _phase(session: str, seconds: float) -> str:
    """The phase of the session at `seconds`: the node of its latest command by then (a specialist's
    transcript belongs to the session that ran it); `other` before its first command."""
    names = {"PLANNING": "planning", "EXECUTING": "execution"}
    steps = STEPS.get(ROOT if session == "agent" else session, ())
    reached = [names[node] for moment, node in steps if moment <= seconds]
    return reached[-1] if reached else "other"


def _cells(messages) -> dict:
    """The tokens of the messages by role and phase."""
    cells = {}
    for message in messages:
        cell = cells.setdefault(f"{_role(message[1])}/{_phase(message[1], message[2])}", dict.fromkeys(COLUMNS, 0))
        for column, value in zip(COLUMNS, message[3]):
            cell[column] += value
    return cells


def _view_sums(groups) -> dict:
    """The sum of token counts in the names of the version view."""
    total = dict.fromkeys(VIEW_KEYS, 0)
    for counts in groups:
        for name, value in zip(VIEW_KEYS, counts):
            total[name] += value
    return total


class _World:
    """A private profile under `base`, written from the tables above: one task that crosses two
    Core versions (its first epoch is opened by the root session on the first head, its second by
    the session that resumed the work on the second). `alter` names what is written otherwise:
    `marked` (lines carrying the fixed writer's mark), `untimed` (a line without a time), `naive` (a
    line whose time has no offset), `host` (a line whose host the writer names), `ghost` (a line
    whose host nobody names), `unreasoned` (a line with neither usage nor a reason), `shared` (two
    lines of one invocation), `substituted` (the ledger line of one attempt carrying the invocation of
    another, which its event does not), `unlisted` (attempts with no event in the record), `doubled`
    (a second event naming the first attempt's ledger row), `derived` (judge events the import
    derives from the ledger), `landing_lag_s` (the landing record's distance from the record's landing
    event), `inventory` (what the inventory holds otherwise), `child` (`zeros`: the child's transcript
    rows carry explicit zeros), `both` (`conflict`: a judge attempt that its ledger line and a child
    session's transcript report with different usage; `zeros`: where the transcript's rows are
    explicit zeros; `agrees`: with the same usage; `shared`: two attempts whose events name one
    child session), `pinned_without_line` (the order pins an invocation no line carries) and
    `delivery` (the delivery whose landing record the world holds)."""

    def __init__(self, base: Path, alter: "dict | None" = None) -> None:
        self.base, self.alter = base, alter or {}
        self.projects = base / "projects"
        self.ledger, self.inventory = base / "ledger.jsonl", base / "inventory.jsonl"
        self.landing, self.known = base / "landing.json", base / "known.jsonl"
        self.record = base / "telemetry.sqlite"
        self.sources = {name: self.projects / "p" / path for name, path in (
            (ROOT, f"{ROOT}.jsonl"), ("agent", f"{ROOT}/subagents/agent.jsonl"),
            (CHILD, f"{CHILD}.jsonl"), (RESUMED, f"{RESUMED}.jsonl"), (GONE, f"{GONE}.jsonl"))}
        # The delivery whose landing record the world holds.
        self.delivery = self.alter.get("delivery", 7)
        self.added = {spec[0]: spec[1:] for key, spec in ADDED.items() if self.alter.get(key)}
        # The invocation each attempt's ledger line carries, and the one its event and its inventory entry carry.
        self.lines = {name: f"inv-{name}" for name in ATTEMPTS + tuple(self.added)}
        self.ids = dict(self.lines)
        if "x2b" in self.added:
            self.lines["x2b"] = self.ids["x2b"] = "inv-x2"
        if self.alter.get("shared") or self.alter.get("substituted"):
            self.lines["x3"] = "inv-x1"
        if self.alter.get("shared"):
            self.ids["x3"] = "inv-x1"
        # The invocations the order pins: `shared` has both lines of one known invocation and
        # `pinned_without_line` pins an invocation no line carries.
        self.known_names = (("inv-x1",) if self.alter.get("shared") else KNOWN
                            + (("inv-none",) if self.alter.get("pinned_without_line") else ()))
        # The attempts whose events name the child session whose transcript reports their usage.
        self.transcribed = {"j2"} if self.alter.get("both") else set()
        if self.alter.get("both") == "shared":
            self.transcribed.add("j1")
        zeros = (0, 0, 0, 0) if self.alter.get("child") == "zeros" else None
        self.messages = tuple((m[0], m[1], m[2], zeros if m[1] == CHILD and zeros else m[3], m[4])
                              for m in MESSAGES)
        self.child_usage = _sums(m[3] for m in self.messages if m[1] == CHILD)
        # `events` names an attempt once per judge event of the record that names it.
        self.ledger_lines, self.offsets, self.events = {}, {}, []
        # The transcripts the collector's committed read no longer reaches, as the product's reading
        # of the task lists them; a change after the read fills it in.
        self.grown = []

    def write(self) -> None:
        root = [m for m in self.messages if m[1] == ROOT]
        boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": _at(COMPACTION_S), "sessionId": ROOT}
        carried = [_usage_line(m, ROOT) for m in (self.messages[2], self.messages[3])]
        files = {
            self.sources[ROOT]: [{"type": "user", "timestamp": _at(10.0), "sessionId": ROOT,
                                  "message": {"role": "user"}}]
                                + [_usage_line(m) for m in root if m[2] < COMPACTION_S] + [boundary]
                                + [_usage_line(m) for m in root if m[2] > COMPACTION_S],
            self.sources["agent"]: [_usage_line(m, ROOT) for m in self.messages if m[1] == "agent"],
            self.sources[CHILD]: [_usage_line(m) for m in self.messages if m[1] == CHILD],
            self.sources[RESUMED]: carried + [_usage_line(m) for m in self.messages if m[1] == RESUMED],
            self.sources[GONE]: [_usage_line(m) for m in self.messages if m[1] == GONE]}
        for path, lines in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"".join(_raw(line) for line in lines))
        ledger = self._ledger()
        self.ledger.write_bytes(b"".join(_raw(row) for _, row in ledger))
        position = 0
        for name, row in ledger:
            self.ledger_lines[name] = row
            self.offsets[name] = (position, hashlib.sha256(_raw(row)).hexdigest(), row.get("ts"))
            position += len(_raw(row))
        self.inventory.write_bytes(b"".join(_raw(row) for row in self._inventory()))
        lag = self.alter.get("landing_lag_s", LANDING_LAG_S)
        self.landing.write_text(json.dumps({"head": HEADS[1], "landed_at": _at(LANDING_S + lag)}), encoding="utf-8")
        self.known.write_text("".join(json.dumps({"invocation_id": name}) + "\n" for name in self.known_names),
                             encoding="utf-8")
        self._record()

    def _moment(self, name: str) -> str:
        """The moment the fixture gives an attempt's call, whatever time its ledger line carries: a
        line written without an offset is damaged in the ledger and in the inventory alone, and its
        event keeps the call's own moment."""
        seconds = {call[0]: call[2] for call in CALLS}
        seconds.update(dict(LOSSES))
        second = self.added[name][1] if name in self.added else seconds[name]
        return _at(second) if second is not None else _at(LANDING_S)

    def _names(self, key: str, default: tuple) -> tuple:
        """The attempts an alteration names: those it lists, or the ones it stands for where it is
        only switched on."""
        named = self.alter.get(key, ())
        return named if isinstance(named, (tuple, list)) else default if named else ()

    def marked(self, name: str) -> bool:
        """Whether the world marks the attempt's line with the fixed writer's mark."""
        return name in self._names("marked", tuple(name for name, *_ in LOSSES))

    def unlisted(self, name: str) -> bool:
        """Whether the world leaves the attempt without a judge event in the record."""
        return name in self._names("unlisted", ("j2",))

    def placed(self, name: str) -> bool:
        """Whether the line carries a time: the collector gives the attempt's judge row a task
        epoch by the time it reads, with or without an offset."""
        return self.added.get(name, (None, self.offsets[name][2]))[1] is not None

    def usage_of(self, name: str) -> "tuple | None":
        """The usage the ledger's line of a judge call gives, in the order of `COLUMNS`: the
        transcript's where the attempt's two sources agree."""
        if name in self.added:
            return None
        calls = {call[0]: call[3] for call in CALLS}
        if name not in calls:
            return None
        if self.alter.get("both") == "agrees" and name in self.transcribed:
            return tuple(self.child_usage[column] for column in COLUMNS)
        return calls[name]

    def _ledger(self) -> list:
        """(attempt, line): the judge ledger's call lines in the order of their times; a line
        without a time is last."""
        rows = [(name, {"kind": "call", "judge": judge, "source": ROOT, "ts": _at(second),
                        "invocation_id": self.lines[name],
                        "usage": None if self.usage_of(name) is None else dict(zip(USAGE_KEYS, self.usage_of(name))),
                        "usage_schema": 1})
                for name, judge, second, counts in CALLS]
        for added, (reason, second, naive) in self.added.items():
            rows.append((added, {"kind": "call", "judge": "fixture-thinker", "source": ROOT,
                                 "invocation_id": self.lines[added], "usage": None, "usage_schema": 1,
                                 **({"ts": _at(second).replace("+00:00", "") if naive else _at(second)}
                                    if second is not None else {}),
                                 **({"usage_reason": reason} if reason is not None else {})}))
        for name, second in LOSSES:
            rows.append((name, {"kind": "call", "judge": "fixture-reviewer", "source": ROOT,
                                "invocation_id": self.lines[name], "usage": None, "usage_schema": 1,
                                "usage_reason": "not_requested", "ts": _at(second)}))
        for name, row in rows:
            if row.get("usage_reason") == "not_requested" and self.marked(name):
                row["writer_marker"] = 1
        return sorted(rows, key=lambda pair: pair[1].get("ts", "9999"))

    def _inventory(self) -> list:
        """The side that dispatched the judge's attempts: the scope it covers and one line per
        attempt, each by its time and its invocation."""
        what = self.alter.get("inventory", ())
        scope = _at(INVENTORY_S) if what[:1] != ("scope",) else _at(what[1])
        rows = [{"kind": "scope", "from": _at(0.0), "to": scope}]
        attempts = [{"kind": "attempt", "attempt": name, "invocation_id": self.ids[name],
                     "judge": self.ledger_lines[name]["judge"], "ts": self.offsets[name][2]}
                    for name in self.ledger_lines if (what != ("lost", name))]
        if what[:1] == ("twice",):
            attempts += [dict(row) for row in attempts if row["attempt"] == what[1]]
        if what[:1] == ("extra",):
            attempts.append({"kind": "attempt", "attempt": "x9", "invocation_id": "inv-x9",
                             "judge": "fixture-thinker", "ts": _at(755.0)})
        if what == ("scopeless",):
            rows = []
        return rows + attempts

    def _judge_event(self, conn, name: str, moment: str, again: bool = False) -> None:
        """One judge event of the record: an id of its own, the invocation its attempt gives, the
        ledger row of its line and, where a transcript reports the attempt, the child session. The
        session that records it is the one whose binding to the epoch it is stamped with held at
        its time: the root session for the first epoch, the resumed session that opened the second."""
        _put(conn, "events", {"event_id": f"judge:{name}" + (":again" if again else ""),
                              "session_id": ROOT if moment < _at(400.0) else RESUMED,
                              "kind": "judge", "source_key": f"judge:{name}", "time": moment,
                              "provenance": "imported" if self.alter.get("derived") else "live",
                              "backref_id": self.ledger_rows[name],
                              **({"child_session_id": CHILD} if name in self.transcribed else {}),
                              "fields": json.dumps({"task_epoch": EPOCHS[0] if moment < _at(400.0) else EPOCHS[1],
                                                    "invocation_id": self.ids[name]})})

    def _record(self) -> None:
        """The record the product resolves: the fixture's task epochs, each opened in its own session
        on its own head; its spawn events; its landing event; and one judge event per listed
        attempt, each naming the ledger row of its line."""
        from lib.telemetry import store

        conn = store.open_scratch(self.record)
        try:
            _open(conn, ROOT, HEADS[0], EPOCHS[0], 0.0, CLASSES[0])
            _open(conn, RESUMED, HEADS[1], EPOCHS[1], 400.0, CLASSES[1])
            for child, second in ((CHILD, 140.0), (GONE, 200.0)):
                conn.execute("INSERT INTO sessions (session_id, parent_session, started_at, core_head, task_origin, "
                             "task_id, task_epoch) VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (child, ROOT, _at(second), HEADS[0], ORIGIN, TASK, EPOCHS[0]))
                _put(conn, "events", {"event_id": f"spawn:{child}", "session_id": ROOT, "kind": "spawn",
                                      "source_key": "test:spawn", "provenance": "live", "time": _at(second),
                                      "child_session_id": child, "fields": json.dumps({"task_epoch": EPOCHS[0]})})
            _put(conn, "events", {"event_id": "landing:seven", "session_id": RESUMED, "kind": "landing",
                                  "source_key": "land:landed", "provenance": "live", "time": _at(LANDING_S),
                                  "fields": json.dumps({"tip": HEADS[1], "task_epoch": EPOCHS[1],
                                                        "branch": "fixture-branch"})})
            origin = conn.execute("SELECT value FROM meta WHERE key = 'origin'").fetchone()[0]
            self.ledger_rows = {}
            for name, (offset, sha, _) in self.offsets.items():
                if self.unlisted(name):
                    continue
                moment = self._moment(name)
                self.ledger_rows[name] = store.imported_row_id(str(self.ledger), offset, sha, origin)
                self.events.append(name)
                self._judge_event(conn, name, moment)
                if self.alter.get("doubled") and name == "j1":
                    self.events.append(name)
                    self._judge_event(conn, name, moment, again=True)
            conn.commit()
        finally:
            conn.close()


def _open(conn, session: str, head: str, epoch: str, start: float, weight: str) -> None:
    """One epoch of the fixture task, opened in `session`, which runs `head`, at `start`; each of the
    session's commands is an event carrying the epoch and the node the session entered."""
    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, ?, ?)",
                 (session, head, _at(start)))
    _put(conn, "events", {"event_id": epoch, "session_id": session, "kind": "task", "source_key": "test:task",
                          "provenance": "live", "time": _at(start),
                          "fields": json.dumps({"action": "open", "task_id": TASK, "task_epoch": epoch})})
    _put(conn, "tasks", {"origin": ORIGIN, "task_id": TASK, "epoch": epoch, "opened_at": _at(start),
                         "weight_class": weight, "synthetic": 0, "status": "resolved", "ended_at": _at(1000.0)})
    for index, (second, node) in enumerate(STEPS[session]):
        _put(conn, "events", {"event_id": f"{epoch}:step:{index}", "session_id": session, "kind": "command",
                              "source_key": "test:command", "provenance": "live", "time": _at(second),
                              "fields": json.dumps({"node_after": node, "task_epoch": epoch})})


@contextlib.contextmanager
def _resolved(world: _World):
    """The product's own lookups resolve to the world: its record, its judge ledger and its projects
    tree. No snapshot is frozen and the canon head is none, so the surface of the instructions is
    not read."""
    from lib import config_root
    from lib.telemetry import snapshot, tokens

    with mock.patch.dict(os.environ, {"AGENTCTL_TELEMETRY_DB": str(world.record),
                                      "AGENTCTL_JUDGE_LEDGER": str(world.ledger)}), \
            mock.patch.object(config_root, "projects_roots", lambda: [world.projects]), \
            mock.patch.object(snapshot, "_active", None), mock.patch.object(tokens, "canon_head", lambda: None):
        yield


def _collect(world: _World) -> None:
    """The product's own collector reads the world into its record."""
    from lib.telemetry import tokens

    with _resolved(world):
        counts = tokens.collect()
    if counts["failed"] or counts["deferred"]:
        raise ContractError(f"the collector left a source unread: {counts}")


def _read(world, route: str, asked: dict) -> "tuple[int, object, str]":
    """The product's own answer to one route on the world, its reading and its stderr. The task
    route asks the births of a context the reading asks for."""
    births = (("require_spawn", "--require-spawn"), ("require_compaction", "--require-compaction"))
    routes = {"task": ["--task", asked.get("task")] + [flag for name, flag in births if asked.get(name)],
              "landing": ["--imported-coverage", "--not-requested-until-landing", str(world.landing),
                          "--not-requested-known", str(world.known)]}
    out, err = io.StringIO(), io.StringIO()
    telemetry = load_script("telemetry")
    with _resolved(world), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = telemetry.main(["check-tokens", *routes[route]])
        except Exception as error:
            return MISSING, None, f"{type(error).__name__}: {error}"
    text = out.getvalue().strip()
    try:
        return code, json.loads(text) if text else None, err.getvalue()
    except ValueError:
        return code, None, f"{err.getvalue()}\n{text}"


def _change(sql: str, *params):
    """The private record changed after the collector's committed read."""
    def applied(world: _World) -> None:
        from lib.telemetry import store

        conn = store.open_writable(world.record)
        try:
            with conn:
                conn.execute(sql, params)
        finally:
            conn.close()
    return applied


def _removed(source: str):
    """One named source of the reading taken away after the collector's read."""
    def applied(world: _World) -> None:
        target = getattr(world, dict(SOURCES)[source])
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    return applied


def _appended(unread: bool):
    """One usage line more in a transcript of the world: in a transcript the collector never saw
    (`unread`), or in the root transcript, whose read is then left deferred at the new end."""
    def applied(world: _World) -> None:
        path = world.projects / "p" / "fixture-late.jsonl" if unread else world.sources[ROOT]
        with open(path, "ab") as handle:
            handle.write(_raw(_usage_line(LATE, ROOT)))
            size = handle.tell()
        if not unread:
            from lib.telemetry import store

            conn = store.open_writable(world.record)
            try:
                with conn:
                    read = conn.execute("SELECT read_size FROM import_offsets WHERE source = ? AND consumer = "
                                        "'tokens'", (str(path),)).fetchone()[0]
                    world.grown = [{"bytes": size - read, "transcript": str(path)}]
                    conn.execute("UPDATE import_offsets SET read_size = ?, read_outcome = 'deferred' "
                                 "WHERE source = ? AND consumer = 'tokens'", (size, str(path)))
            finally:
                conn.close()
    return applied


def _grown(world: _World) -> None:
    """One call line more in the judge ledger after the collector's committed read: a pending read."""
    with open(world.ledger, "ab") as handle:
        handle.write(_raw({"kind": "call", "judge": "fixture-thinker", "source": ROOT, "ts": _at(770.0),
                           "invocation_id": "inv-late", "usage": dict(zip(USAGE_KEYS, (5, 5, 0, 0))),
                           "usage_schema": 1}))


def _exit(code: int, want: int) -> "str | None":
    return _differs("the exit", code, want)


def _why(reading: dict) -> str:
    """What a refused reading of the product names, apart from the gaps the fixture holds on
    every world."""
    named = [key for key in ("uncovered", "failures") if reading.get(key)]
    named += [f"gaps {key}" for key, value in reading.get("gaps", {}).items()
              if value and key not in HELD_GAPS]
    named += ["conserved"] * (reading.get("conserved") is False)
    named += [f"missing births {kind}" for kind in reading.get("missing_births", [])]
    return ", ".join(named) or "without naming why"


def _only_ledger(world) -> list:
    """The judge calls the ledger alone reports: those no transcript reports too."""
    return [call for call in CALLS if call[0] not in world.transcribed]


def _epochs_reconciled(world, reading) -> list:
    """Two reconciliations of the task's epochs, kept apart. The transcript's tokens are the tokens
    the version view groups under the head that opened each epoch and its weight class, against
    the fixture's messages and the record's token rows of that class. The judge tokens only the
    ledger reports are the fixture's ledger lines of each class against the record's judge rows
    of that class; the view holds none of them. The reading's actual side is the two together. No
    cutoff is given, so every epoch is in view."""
    from lib.telemetry import report, store

    conn = store.open_record_readonly(world.record)
    try:
        view = report.core_version(conn)
        stored = [{"tokens": _sums(conn.execute(
                     f"SELECT {', '.join(COLUMNS)} FROM token_usage WHERE task_origin = ? AND task_id = ? "
                     "AND task_epoch = ?", (ORIGIN, TASK, epoch)).fetchall()),
                     "judge": _sums(conn.execute(
                     f"SELECT {', '.join(COLUMNS)} FROM judge_usage WHERE task_origin = ? AND task_id = ? "
                     "AND task_epoch = ? AND has_usage = 1", (ORIGIN, TASK, epoch)).fetchall())}
                 for epoch in EPOCHS]
    finally:
        conn.close()
    given = {(head["head"], weight): row["tokens"] for head in view["heads"]
             for weight, row in head["rows"].items()}
    messages = [[m for m in world.messages if m[4] == index] for index in (0, 1)]
    ledger_calls = [[world.usage_of(call[0]) for call in CALLS if (call[2] < 400.0) == (index == 0)]
                    for index in (0, 1)]
    seen, ledger_only = dict.fromkeys(COLUMNS, 0), _sums(call[3] for call in _only_ledger(world))
    for index, weight in enumerate(CLASSES):
        for column, name in zip(COLUMNS, VIEW_KEYS):
            seen[column] += given.get((HEADS[index], weight), {}).get(name, 0)
    held = {column: seen[column] + ledger_only[column] for column in COLUMNS}
    return _lines(
        *(_differs(f"the tokens of the {CLASSES[i]} class in the version view", given.get((HEADS[i], CLASSES[i])),
                   _view_sums(m[3] for m in messages[i])) for i in (0, 1)),
        *(_differs(f"the tokens of the {CLASSES[i]} class in the record", stored[i]["tokens"],
                   _sums(m[3] for m in messages[i])) for i in (0, 1)),
        *(_differs(f"the judge tokens of the {CLASSES[i]} class in the record", stored[i]["judge"],
                   _sums(ledger_calls[i])) for i in (0, 1)),
        _differs("the judge tokens only the ledger reports", reading["judge_usage"], ledger_only),
        _differs("the tokens the epochs hold against the reading", held, reading["actual"]),
    )


def _reported(world, name: str) -> dict:
    """What the reading lists for a judge attempt that its ledger line and a transcript report:
    the event, the ledger row, the child session and the usage of each source."""
    return {"event_id": f"judge:{name}", "ledger_row_id": world.ledger_rows[name], "child_session_id": CHILD,
            "ledger": _sums([world.usage_of(name)]), "transcript": world.child_usage}


def _task_as_written(world, code, reading, stderr):
    """The task route on a world the fixture's rule conserves: what the product reads, reconciled
    against the tables, the version view and the record alone."""
    gone = [m for m in world.messages if m[1] == GONE]
    only_ledger = _only_ledger(world)
    # The lines that never asked for their usage: those carrying a time have a judge row of the task.
    unplaced = [name for name in world.ledger_lines
                if world.usage_of(name) is None and not world.placed(name)]
    if not isinstance(reading, dict):
        return _lines(_exit(code, 0), f"no reading: {stderr.strip()[:200]}")
    if code != 0:
        return _lines(_exit(code, 0))
    total = _sums([m[3] for m in world.messages] + [call[3] for call in only_ledger])
    losses, gaps = reading["deleted_sources"], reading["gaps"]
    return _lines(
        _differs("the epochs", reading["epochs"], sorted(EPOCHS)),
        _differs("the cells by role and phase", reading["cells"], _cells(world.messages)),
        _differs("the judge's tokens", reading["judge_usage"], _sums(call[3] for call in only_ledger)),
        _differs("the expected side", reading["expected"], total),
        _differs("the actual side", reading["actual"], total),
        _differs("the judge calls", reading["judge_calls"], len(world.events)),
        _differs("the judge rows no event names", reading["unexpected_judge_count"],
                 sum(1 for name in world.ledger_lines if world.unlisted(name))),
        _differs("the births of a context", reading["births"], {"compaction": 1, "resume": 1, "spawn": 3}),
        _differs("the sources lost after their read", [(loss["session"], loss["rows"]) for loss in losses],
                 [(GONE, 2)]),
        _differs("the tokens only the record holds",
                 _sums(tuple(loss[column] for column in COLUMNS) for loss in losses), _sums(m[3] for m in gone)),
        _differs("the sources lost after their read, as the gaps name them", gaps["source_deleted_after_read"],
                 [GONE]),
        _differs("the vanished sources", reading["vanished"], []),
        _differs("the missing births", reading["missing_births"], []),
        _differs("the judge calls no row names", gaps["missing_judge_call"], []),
        _differs("the judge rows without usage", gaps["judge_rows_without_usage"],
                sum(1 for name in world.ledger_lines if world.usage_of(name) is None) - len(unplaced)),
        _differs("the judge calls in both sources", reading.get("judge_rows_in_both_sources"),
                 [_reported(world, name) for name in sorted(world.transcribed)]),
        _differs("the judge usage the two sources report differently", gaps.get("judge_usage_conflict"), []),
        _differs("the attempts one session names", gaps.get("judge_session_shared"), []),
        _differs("the messages with no open epoch", gaps["no_open_epoch"], []),
        _differs("the messages whose binding had expired", gaps["stale_binding"], []),
        _differs("the messages owned by another task", gaps["owned_by_another_task"], []),
        _differs("the transcripts grown since a read", gaps["grown_since_read"], world.grown),
    ) + _epochs_reconciled(world, reading)


def _ledger(world, reading) -> list:
    """The product's reading of the judge ledger against the rule the product reads by, read here
    from its reading on the world's lines: an observation of the product, apart from the path's own
    rules. The product files a line it cannot place in time as written before the fix and counts a
    reason by its name; whether the line is an evidenced exception the path judges apart."""
    judge = reading.get("judge") if isinstance(reading, dict) else None
    if not isinstance(judge, dict):
        return ["the reading names no judge ledger"]
    landed = datetime.fromisoformat(json.loads(world.landing.read_text())["landed_at"])
    excused, failed, reasons, pinned = {BEFORE_FIX: [], PRE_FIX_WRITER: []}, [], {}, 0
    for name, line in world.ledger_lines.items():
        if line.get("usage") is not None:
            continue
        reason = line.get("usage_reason")
        if reason is None:
            failed.append("judge_line_without_usage")
            continue
        reasons[reason] = reasons.get(reason, 0) + 1
        if reason != "not_requested":
            continue
        if world.marked(name):
            failed.append("judge_line_usage_not_requested")
            continue
        when = acceptance_attempts.moment(line.get("ts"))
        kind = BEFORE_FIX if when is not None and when < landed else PRE_FIX_WRITER
        excused[kind].append((line["invocation_id"], world.offsets[name][0]))
        pinned += line["invocation_id"] in world.known_names
    wanted = dict(reasons)
    return _lines(
        _differs("the judge lines read", judge.get("lines"), len(world.ledger_lines)),
        _differs("the judge lines with usage", judge.get("with_usage"), len(CALLS)),
        _differs("the judge lines without usage before the schema", judge.get("without_usage_before_schema"), 0),
        _differs("the reasons of the lines without usage", judge.get("without_usage_by_reason"), wanted),
        _differs("the judge lines excused, each by its invocation and its place",
                 {name: sorted((where["invocation_id"], where["offset"]) for where in judge["excused"][name])
                  for name in excused},
                 {name: sorted(found) for name, found in excused.items()}),
        _differs("the ledger's failures", sorted(failure["class"] for failure in judge.get("failures", [])),
                sorted(failed)),
        _differs("the excused lines of a known invocation", judge["excused"].get(PINNED), pinned),
    )


def _corpus(covered: int, uncovered=None, failures=()):
    """The landing route on a world: the transcripts covered or uncovered by their files and
    reasons, the ledger's failures, and the ledger read against the product's own rule."""
    def holds(world, code, reading, stderr):
        if not isinstance(reading, dict):
            return _lines(_exit(code, 0 if uncovered is None else 1), f"no reading: {stderr.strip()[:200]}")
        lost = sorted(f"{entry['transcript'].rsplit('/', 1)[-1]}: {entry['reason']}" for entry in reading["uncovered"])
        return _lines(
            _exit(code, 0 if uncovered is None and not failures else 1),
            _differs("the transcripts covered", reading["covered"], covered),
            _differs("the transcripts uncovered", lost,
                    sorted(f"{name}: {reason}" for name, reason in uncovered or ())),
            _differs("the bytes appended since a read", reading["gaps"]["grown_since_read"], []),
            _differs("the rows with no open epoch", reading["gaps"]["no_open_epoch"], 0),
            _differs("the rows whose binding had expired", reading["gaps"]["stale_binding"], 0),
            _differs("the vanished transcripts", reading["vanished"], []),
            _differs("the ledger's failures", sorted(failure["class"] for failure in reading.get("failures", [])),
                     sorted(failures)),
        ) + _ledger(world, reading)
    return holds


def _missing(world) -> list:
    """The sources a reading names before it reads, and does not hold: a path that is absent, no
    path at all, or roots of which none exists. Nothing is read while one is absent."""
    absent = []
    for source, attribute in SOURCES:
        held = getattr(world, attribute)
        paths = [held] if isinstance(held, Path) else held
        if not paths or not any(Path(path).exists() for path in paths):
            absent.append(f"missing source: {source}")
    return absent


def _bound(conn, landing: dict) -> "tuple[object, str | None]":
    """(the time the landing record of the delivery gives, why it is refused). The record holds the
    delivery's landing as an event of its own whose head is the record's head, and the time of the
    landing record lies within the lag the product allows after that event."""
    from lib.telemetry import report

    try:
        head, landed = landing["head"], datetime.fromisoformat(landing["landed_at"])
    except (KeyError, TypeError, ValueError):
        return None, "the landing record names no head and no time with an offset"
    if landed.tzinfo is None:
        return None, "the landing record names no head and no time with an offset"
    events = []
    for moment, raw in conn.execute("SELECT time, fields FROM events WHERE kind = 'landing' AND "
                                    "source_key = 'land:landed' ORDER BY time"):
        fields = json.loads(raw)
        if head in (fields.get("tip"), fields.get("pushed_head")):
            events.append(datetime.fromisoformat(moment))
    if not events:
        return None, f"the landing record binds to no landing event of the record: the head {head}"
    first = events[0]
    if not first <= landed <= first + timedelta(seconds=report.LANDED_AT_MAX_LAG_S):
        return None, (f"the landing record's time is outside the lag the product allows after the record's landing "
                      f"event: {landed.isoformat()} follows {first.isoformat()} by more than "
                      f"{report.LANDED_AT_MAX_LAG_S:.0f} s")
    return landed, None


def _epochs_agree(conn, task: str, reading: dict) -> "str | None":
    """The tokens of the task's epochs against the R6 grouped output at the same coverage boundary:
    what the version view gives each epoch of the task, by the function the view runs, with the
    judge tokens only the ledger reports added, against the actual side of the task's reading."""
    from lib.telemetry import report

    view = dict.fromkeys(VIEW_KEYS, 0)
    for row, events in report.tasks_with_events(conn):
        if row["task"][1] == task:
            for name, value in report._task_measures(conn, row, events)["tokens"].items():
                view[name] += value
    held = {column: view[name] + reading["judge_usage"][column] for column, name in zip(COLUMNS, VIEW_KEYS)}
    return _differs("the tokens of the task's epochs in the R6 grouped output, with the judge tokens only the "
                     "ledger reports", held, reading["actual"])


def _decide(world, asked: "dict | None" = None, holds: "dict | None" = None) -> dict:
    """The one path, on a private world or on the sources the profile resolves. The sources are
    named first; one that is absent is missing evidence and nothing is read. The judge's attempts are
    reconciled between the inventory, the ledger, the record and the transcripts, and the product's
    own routes are read with the clauses asked. A difference is a rejection (1), whatever else is
    missing; a reading that cannot be taken is missing evidence (2); nothing found is 0. `holds`
    reconciles the product's readings with the tables of a private world."""
    from lib.telemetry import store

    asked = dict(FULL if asked is None else asked)
    missing = _missing(world)
    found, unreadable, product, attempts = [], list(missing), {}, None
    wanted = {"task": bool(asked.get("task")), "landing": bool(asked.get("imported_coverage"))}
    if not any(wanted.values()):
        unreadable.append("no reading is asked: neither a task nor the imported coverage")
    if wanted["landing"] and asked.get("bound_pr") is None:
        unreadable.append("--bound-pr is not given: the delivery whose landing bounds the fix is not named")
    if not unreadable and asked.get("bound_pr") is not None and asked["bound_pr"] != world.delivery:
        found.append(f"the landing record is not the one of delivery {asked['bound_pr']}")
    if not unreadable and not found:
        conn = None
        try:
            landing = json.loads(world.landing.read_text(encoding="utf-8"))
            conn = store.open_record_readonly(world.record)
            bound, refused = _bound(conn, landing)
            if refused:
                found.append(refused)
            known = [json.loads(line).get("invocation_id") for line in
                     world.known.read_text(encoding="utf-8").splitlines() if line.strip()]
            origin = conn.execute("SELECT value FROM meta WHERE key = 'origin'").fetchone()[0]
            attempts = acceptance_attempts.reconcile(conn, world.ledger, origin, world.inventory, bound, known)
            found += attempts["refused"]
        except Exception as error:
            unreadable.append(f"the judge's attempts cannot be reconciled: {type(error).__name__}: {error}")
        try:
            for route, on in wanted.items():
                if not on:
                    continue
                code, reading, stderr = _read(world, route, asked)
                product[route] = {"exit": code, "reading": {key: reading.get(key) for key in KEEP} if isinstance(
                    reading, dict) else None}
                if code == REJECTED:
                    found.append(f"the product's {route} route refuses: "
                                 f"{_why(reading) if isinstance(reading, dict) else stderr.strip()[:200]}")
                elif code != PROVED:
                    unreadable.append(f"the product's {route} route reads no verdict: exit {code}: "
                                      f"{stderr.strip()[:200]}")
                else:
                    if holds and route in holds:
                        found += _lines(*holds[route](world, code, reading, stderr))
                    if route == "task" and asked.get("task_epoch_totals") and conn is not None:
                        found += _lines(_epochs_agree(conn, asked["task"], reading))
        finally:
            if conn is not None:
                conn.close()
    exit = REJECTED if found else MISSING if unreadable else PROVED
    return {"sources": missing, "product": product, "attempts": attempts, "found": _lines(*found),
            "unreadable": unreadable, "exit": exit}


class _Profile:
    """The sources as the working profile resolves them inside the offline guard. The record
    resolves to the run's private path, so the working record is not read. The product resolves no
    inventory of the judge's dispatch attempts, no landing record and no pinned invocations."""

    def __init__(self) -> None:
        from lib import config_root, judge_ledger
        from lib.telemetry import store

        self.record, self.projects, self.ledger = (store.record_path(), config_root.projects_roots(),
                                                   judge_ledger.ledger_path())
        self.inventory = self.landing = self.known = self.delivery = None


# What the product's two routes read on a world the fixture's rule conserves. A route that refuses
# or reads no verdict is not reconciled.
HOLDS = {"task": _task_as_written, "landing": _corpus(4)}
CORPUS = {"imported_coverage": True, "bound_pr": 7}
# (name, what the world holds otherwise, what changes after the collector's read, the exit the
# path answers, what the path then names, the ask where it is not FULL). A world answering 1 names
# the rule of each of its differences, a world answering 2 names what it could not read, and a
# world answering 0 names nothing.
CASES = (
    # The worlds the fixture's rule conserves.
    ("baseline", {}, None, PROVED, (), None),
    ("a retry under one invocation", {"retry": True}, None, PROVED, (), None),
    ("two lines of one pinned invocation", {"shared": True}, None, PROVED, (), None),
    ("a line whose host the writer names", {"host": True}, None, PROVED, (), None),
    ("judge events the import derives from the ledger", {"derived": True}, None, PROVED, (), None),
    ("a judge attempt its two sources report alike", {"both": "agrees"}, None, PROVED, (), None),
    ("the imported corpus alone", {}, None, PROVED, (), CORPUS),
    # One line of the judge ledger that is no evidenced exception.
    ("a line without a time", {"untimed": True}, None, REJECTED,
     ("a judge line without a correct time", "an inventory attempt without a correct time"), None),
    ("a line whose time has no offset", {"naive": True}, None, REJECTED,
     ("a judge line without a correct time", "an inventory attempt without a correct time"), None),
    ("a line whose host nobody names", {"ghost": True}, None, REJECTED,
     ("a judge line without usage names no documented exception",), None),
    ("a line with neither usage nor a reason", {"unreasoned": True}, None, REJECTED,
     ("a judge line without usage names no reason", "the product's landing route refuses"), None),
    ("a line marked by the fixed writer", {"marked": ("x2",)}, None, REJECTED,
     ("a not_requested line marked by the fixed writer", "the product's landing route refuses"), None),
    ("every line without usage marked by the fixed writer", {"marked": True}, None, REJECTED,
     ("a not_requested line marked by the fixed writer", "a known invocation no excused line carries",
      "the product's landing route refuses"), None),
    # The judge's attempts as the inventory, the ledger, the record and the transcripts name them.
    ("a line carrying the invocation of another attempt", {"substituted": True}, None, REJECTED,
     ("the invocation of a judge event", "the invocation of an attempt",
      "a known invocation no excused line carries"), None),
    ("a line no judge event names", {"unlisted": True}, None, REJECTED,
     ("a ledger line no judge event names",), None),
    ("two judge events naming one line", {"doubled": True}, None, REJECTED,
     ("judge events naming one ledger line",), None),
    ("a line appended after the committed read", {}, _grown, REJECTED,
     ("a pending read of the judge ledger",), None),
    ("a judge attempt its ledger line and a transcript report differently", {"both": "conflict"}, None,
     REJECTED, ("a judge attempt its ledger line and a transcript report differently",
                "the product's task route refuses"), None),
    ("explicit zeros in a transcript against a line with usage", {"child": "zeros", "both": "zeros"}, None,
     REJECTED, ("a judge attempt its ledger line and a transcript report differently",
                "the product's task route refuses"), None),
    ("two attempts whose events name one child session", {"both": "shared"}, None, REJECTED,
     ("a child session two attempts name", "the product's task route refuses"), None),
    # The inventory of the judge's dispatch attempts.
    ("an attempt the inventory does not list", {"inventory": ("lost", "x2")}, None, REJECTED,
     ("a ledger line no attempt of the inventory names",), None),
    ("an inventory whose scope ends before the last attempt", {"inventory": ("scope", 725.0)}, None,
     REJECTED, ("attempts outside the inventory's scope are unknown, never none",), None),
    ("an attempt the inventory lists twice", {"inventory": ("twice", "j1")}, None, REJECTED,
     ("an attempt the inventory lists twice", "an attempt of the inventory no ledger line names"), None),
    ("an attempt of the inventory no line names", {"inventory": ("extra",)}, None, REJECTED,
     ("an attempt of the inventory no ledger line names",), None),
    ("an inventory without a scope", {"inventory": ("scopeless",)}, None, REJECTED,
     ("the inventory states no scope",), None),
    # The invocations the order pins and the landing record of the delivery.
    ("a pinned invocation no excused line carries", {"pinned_without_line": True}, None, REJECTED,
     ("a known invocation no excused line carries",), None),
    ("a landing record later than the record's landing event allows", {"landing_lag_s": 601.0}, None,
     REJECTED, ("the landing record's time is outside the lag the product allows after the record's landing "
                "event", "a not_requested line no landing record places",
                "a known invocation no excused line carries"), None),
    ("the landing record of another delivery", {"delivery": 6}, None, REJECTED,
     ("the landing record is not the one of delivery 7",), None),
    ("another delivery asked", {}, None, REJECTED, ("the landing record is not the one of delivery 6",),
     dict(FULL, bound_pr=6)),
    # The transcripts and the record after the collector's read.
    ("a transcript the collector never read", {}, _appended(True), REJECTED,
     ("the product's landing route refuses",), None),
    ("a usage line appended to a transcript after its read", {}, _appended(False), REJECTED,
     ("the product's landing route refuses",), None),
    ("no compaction of the task's context in the record", {},
     _change("DELETE FROM context_births WHERE kind = 'compaction'"), REJECTED,
     ("the product's task route refuses",), None),
    ("no spawn of the task's context in the record", {},
     _change("DELETE FROM context_births WHERE kind = 'spawn'"), REJECTED,
     ("the product's task route refuses",), None),
    ("a token row of the record lost", {}, _change("DELETE FROM token_usage WHERE message_id = 'm5'"),
     REJECTED, ("the product's task route refuses", "the product's landing route refuses"), None),
    # A source taken away: nothing is read.
    *((f"the {source} taken away", {}, _removed(source), MISSING, (f"missing source: {source}",), None)
      for source, _ in SOURCES),
    # A clause not given.
    ("the delivery not named", {}, None, MISSING,
     ("--bound-pr is not given: the delivery whose landing bounds the fix is not named",),
     dict(FULL, bound_pr=None)),
    ("neither a task nor the imported coverage asked", {}, None, MISSING,
     ("no reading is asked: neither a task nor the imported coverage",), {"bound_pr": 7}),
)


def _read_case(case: tuple) -> dict:
    """One case read on a world of its own: written from the tables, read once by the product's
    collector, changed as the case names, and judged by the path with the product's readings
    reconciled to the world."""
    with tempfile.TemporaryDirectory(prefix="ctdb-tokens-") as base:
        world = _World(Path(base), case[1])
        world.write()
        _collect(world)
        world.sources[GONE].unlink()
        if case[2]:
            case[2](world)
        return _decide(world, case[5], HOLDS)


def _matrix() -> dict:
    """Every case read on a world of its own by the one path, and the cases that answer otherwise
    than their line says: a defect of this fixture, never a verdict."""
    read, defects = [], []
    for case in CASES:
        name, exit, named = case[0], case[3], set(case[4])
        try:
            result = _read_case(case)
        except Exception as error:  # a world the fixture could not read judges nothing
            defects.append(f"the fixture's case {name!r} could not be read: {type(error).__name__}: {error}")
            continue
        read.append({"case": name, "exit": result["exit"]})
        given = {_name(line) for line in result["found"]} if exit == REJECTED else set(result["unreadable"])
        if (result["exit"], given) != (exit, named):
            defects.append(f"the fixture's case {name!r} answers {result['exit']} where {exit} is expected: "
                           + "; ".join(result["found"] or result["unreadable"]))
    return {"cases": read, "defects": defects}


def _option_problems(asked: dict) -> list:
    """The values of the command line the order gives no meaning. A delivery not given is judged
    by the path, which reads nothing without it."""
    if asked["bound_pr"] is not None and asked["bound_pr"] <= 0:
        return [f"--bound-pr {asked['bound_pr']} is no delivery"]
    if asked["task"] is not None and not asked["task"].strip():
        return ["--task names no task"]
    return []


def tokens(args) -> "tuple[int, dict]":
    """(R4, R6) One task's tokens are conserved and the imported corpus is covered, judged by one
    path: first on private worlds, where a valid world answers 0, a world altered in one place
    answers 1 naming its rule and a source taken away answers 2, and then on the sources the
    working profile resolves. What the working profile holds for this task is live evidence this
    version does not take: the mode names each obligation and answers 2."""
    asked = {name: getattr(args, name) for name in OPTIONS}
    owed = [{"source": source, "obligation": obligation, "status": "unavailable"}
            for source, obligation in LIVE.items()]
    report = {"command": "tokens", "asked": asked, "live_evidence": owed}
    problems = _option_problems(asked)
    if problems:
        return MISSING, {**report, "ok": False, "refused": problems,
                         "diagnostic": f"unrecognized option value: {problems[0]}"}
    with acceptance.OfflineGuard():
        matrix, live = _matrix(), _decide(_Profile())
    absent = set(live["sources"])
    report.update(matrix=matrix, sources={source: "absent" if f"missing source: {source}" in absent
                                           else "not read" for source in LIVE})
    if matrix["defects"]:
        return MISSING, {**report, "ok": False, "diagnostic": matrix["defects"][0]}
    if live["found"]:
        return REJECTED, {**report, "ok": False, "refused": live["found"], "diagnostic": live["found"][0]}
    # Nothing was read on the profile while one of its sources is absent, so no obligation is met.
    return MISSING, {**report, "ok": False, "missing_inputs": owed,
                     "diagnostic": f"missing input: live evidence for tokens: {owed[0]['obligation']}"}
