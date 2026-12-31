"""History, metering, scope, identity, authorization and suite-accounting contract
families for the r49h acceptance run.

`epoch-conservation` — a merge of two sources never reopens a task's epoch and
never hides its history: one epoch per task key, the first store's end boundary
kept as its own, every event still counted and every event each source held still
the row it held (an event is not replaced by another at the same count), and a
session bound to a task that is not in the record is named, not silently
attributed.
`metering` — the meter over a stream the product's own writers append to after
initialization: one pass makes every complete record visible exactly once for a
session bound to no task and an explicit task alike, its clock running from the
append to the committed reading within the meter deadline (a late reading, a
reading with no progress of the collector and a flat counter are refused), and
the meter's own report shows the same work. The same family holds the order's
two clocks of the automatic delivery on private records, each read through the
product's own reader of the marks: a session's ending is shown within the
deadline of its becoming eligible to end, the queue before its first trigger
included, and each recorded task termination (a resolution or an explicit
abandonment, never an inactivity) within the deadline of its act, whatever its
session does afterwards; no task ending raises the number of session endings.
The product's own latency rule counts a session's ending from its first trigger
and holds no clock for a task termination, so the limit is applied here.
`difficulty-scope` — the recomputed scope a difficulty review requires is the
root's own end minute (root ends minute 1, child spans 2→9: require 1), never
the child's opening. `fixture-identity` — the acceptance corpus is pinned by its
identity (235 unaligned rows, 22 explicit overrides, 118 candidate replans, 115
placed scoring 230 at fallback 2, exactly 102/40/28 by kind at the cutoff of 28,
120 unplaced in counts only): a corpus that drifts is refused.
`authorization-chain` — the recorded delivery pairs resolve to full commits, the
chain is the exact set `git rev-list BASE..HEAD` names, first-parent order is the
chronology, and every delivery outside the three verified K1 cases carries a
non-empty Task trailer — a merged side branch without one is refused.
`suite-accounting` — a run counts only as it executed, its measured cost is
counted once, a later caller is served from a stored result only when that
result admits, and a failed or cancelled command is never counted as a passing
run nor as a timed command pair. The order asks more of this family than it
reads here: simultaneous waiters sharing one run, a wait recorded per caller,
an obsolete queued revision and an adjusted worker count are not checked.

Each family's verdict goes through the product's own readers (`Family.entries`); what a family
derives here is only the expected result, from the fixture's own sources.

Every fixture is private (under the run's disposable root) and source-independent:
the expected results are derived here, not read from the code under test. No
approval receipt is ever created. Stdlib and the product's own readers
(`lib.telemetry.{acceptance,portability,store,importer,report,substrate}`, `lib.suite_gate`,
`lib.landing_gate`, and the command file `telemetry-bench`) only, each on a private record.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tomllib

from lib.telemetry.acceptance import ContractError, Family, load_script

MOMENT = "2026-12-01T00:00:00.000000+00:00"
LATER = "2026-12-02T00:00:00.000000+00:00"

# The three K1 deliveries verified once by hand, exempt from the trailer rule.
VERIFIED_K1 = ("07b8ade729c03ed2d80145e8b3920700324af602",
               "4febe7ad20c4551bef2e12492c761a18f14e7454",
               "b85a466511cc0459e07e894a695b4ab62fd5ae57")


def _task(conn, origin: str, task_id: str, epoch: str, opened_at: str = MOMENT,
          status: str = "resolved") -> None:
    from lib.telemetry import store

    store.merge_rows(conn, "tasks", [{"origin": origin, "task_id": task_id, "epoch": epoch,
                                      "opened_at": opened_at, "status": status, "synthetic": 0}],
                     ("origin", "task_id", "epoch"), "ignore")


def _event(conn, session: str, fields: dict, moment: str = MOMENT, provenance: str = "live",
           kind: str = "command") -> str:
    """One event of a session's stream in a private record; returns its id, which is the epoch of
    the task it opens."""
    event_id = str(uuid.uuid4())
    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (event_id, session, kind, "fixture:step", provenance, moment, json.dumps(fields)))
    return event_id


def _bind_session(conn, session: str, key: "tuple[str, str, str]") -> None:
    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, 'h', ?)",
                 (session, MOMENT))
    conn.execute("UPDATE sessions SET task_origin = ?, task_id = ?, task_epoch = ? WHERE session_id = ?",
                 (*key, session))


# --- family: epoch conservation -------------------------------------------------------------

A_SESSION, B_SESSION = "s-a1", "s-b1"
CLASSIFIED = "CLASSIFIED"
EPOCH_ORDERS = (("a_first", False), ("b_first", True))
EPOCH_FAULTS = ("hidden-event", "replaced-event")
EPOCH_KEY = ("fixture:origin", "fixture:task", "fixture:epoch")


def _command_row(verb: str, outcome: str, before, after, duration_s: float, recorder_s: float,
                 **extra) -> dict:
    """A command row in the shape the recorder writes it (lib/telemetry/recorder.py,
    _command_fields): the verb, its outcome, the nodes it went between and its two durations.
    The row of the classify verb also carries the weight class of the task it classified."""
    return {"command": verb, "outcome": outcome, "node_before": before, "node_after": after,
            "duration_s": duration_s, "recorder_s": recorder_s, **extra}


def _events_held(conn) -> dict:
    """The events a private record holds, each by its id: the columns a transfer carries of the
    event besides the id (its session, kind, source, provenance and time) and its payload read
    as JSON and written with its names in order, so a text written with other spaces is the
    payload it holds."""
    return {row[0]: (*row[1:6], json.dumps(json.loads(row[6]), sort_keys=True)) for row in conn.execute(
        "SELECT event_id, session_id, kind, source_key, provenance, time, fields FROM events")}


def _named(event_id: str, event: tuple) -> str:
    """An event named by its id, the session it was recorded for and its time; its payload is
    never written into a refusal."""
    return f"event {event_id} of {event[0]} at {event[4]}"


def _conservation_rejections(record: Path, key: "tuple[str, str, str]", expected_opened: str,
                             sources: dict) -> list:
    """Why the merged record does not conserve the epoch and the history of its sources, each
    reason a line of its own: more than one epoch for the task key, an end boundary not the
    first-merged store's own, an event a source held that the record does not hold as it was
    held, an event no source held, and a count of events the sources did not hold. `sources`
    names each store and the events it held (`_events_held` of it). The count is asked apart
    from the identity of each event: an event replaced by another leaves the count as it was."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        epochs = [row[0] for row in conn.execute(
            "SELECT DISTINCT epoch FROM tasks WHERE origin = ? AND task_id = ?", key[:2]).fetchall()]
        opened = conn.execute("SELECT opened_at FROM tasks WHERE origin = ? AND task_id = ? AND epoch = ?",
                              (key[0], key[1], epochs[0] if epochs else "")).fetchone()
        held = _events_held(conn)
    finally:
        conn.close()
    source_of = {event_id: source for source, events in sources.items() for event_id in events}
    rejections = []
    if len(epochs) != 1 or epochs != [key[2]]:
        rejections.append(f"the task key carries {len(epochs)} epochs: {epochs}")
    if opened and opened[0] != expected_opened:
        rejections.append(f"the merged task's boundary is not the first-merged store's own: {opened[0]}")
    for source, events in sources.items():
        for event_id, event in events.items():
            if event_id not in held:
                rejections.append(f"the merged record holds no event source {source} held: {_named(event_id, event)}")
            elif held[event_id] != event:
                rejections.append(
                    f"the merged record holds an event of source {source} otherwise: {_named(event_id, event)}")
    for event_id, event in held.items():
        if event_id not in source_of:
            rejections.append(f"the merged record holds an event no source held: {_named(event_id, event)}")
    if len(held) != len(source_of):
        rejections.append(f"the merged record holds {len(held)} events where the sources held {len(source_of)}")
    return rejections


def _unlinked_sessions(record: Path) -> list:
    """The sessions bound to a task key the record does not hold: named, never silently
    attributed."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        return [row[0] for row in conn.execute(
            "SELECT s.session_id FROM sessions s LEFT JOIN tasks t "
            "ON t.origin = s.task_origin AND t.task_id = s.task_id AND t.epoch = s.task_epoch "
            "WHERE s.task_origin IS NOT NULL AND t.task_id IS NULL").fetchall()]
    finally:
        conn.close()


def _merged_epoch_record(root: Path, second_order: bool) -> "tuple[Path, dict]":
    """Two private stores of one task, merged in the order `second_order` names: A holds three
    command rows of one session — the classify row, which carries the weight class of the task,
    and two rows carrying none —, B holds the same key and epoch with a later boundary and one
    classify row of a session of its own at a later time. A third session is bound in the merged
    record to a task key no store holds. Returns (the merged record, the events each source
    held, by source)."""
    from lib.telemetry import portability, store

    key = EPOCH_KEY
    root.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(root / "a.sqlite")
    try:
        _task(conn, *key)
        _event(conn, A_SESSION, _command_row("classify", "ok", None, CLASSIFIED, 0.5, 0.25,
                                             weight_class="substantive"))
        _event(conn, A_SESSION, _command_row("status", "ok", CLASSIFIED, CLASSIFIED, 1.25, 0.5))
        _event(conn, A_SESSION, _command_row("replan", "refused", CLASSIFIED, CLASSIFIED, 2.5, 0.75))
        _bind_session(conn, A_SESSION, key)
        conn.commit()
        held_a = _events_held(conn)
    finally:
        conn.close()
    export_a = root / "a.jsonl.gz"
    portability.export(root / "a.sqlite", export_a)
    conn = store.open_scratch(root / "b.sqlite")
    try:
        _task(conn, *key, opened_at=LATER)
        _event(conn, B_SESSION, _command_row("classify", "ok", None, CLASSIFIED, 3.5, 1.0,
                                             weight_class="substantive"), LATER)
        _bind_session(conn, B_SESSION, key)
        conn.commit()
        held_b = _events_held(conn)
    finally:
        conn.close()
    export_b = root / "b.jsonl.gz"
    portability.export(root / "b.sqlite", export_b)
    merged = root / ("merged-ba.sqlite" if second_order else "merged-ab.sqlite")
    conn = store.open_scratch(merged)
    try:
        portability.merge(conn, export_b if second_order else export_a)
        portability.merge(conn, export_a if second_order else export_b)
        _bind_session(conn, "s-unlinked", ("fixture:ghost", "ghost", "ghost-epoch"))
        conn.commit()
    finally:
        conn.close()
    return merged, {"a": held_a, "b": held_b}


def _first_opened(second_order: bool) -> str:
    """The boundary of the store merged first: the one the merged task must keep as its own."""
    return LATER if second_order else MOMENT


def _kept(record: Path, sources: dict) -> dict:
    """How many events each source held that the merged record still holds as they were held."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        held = _events_held(conn)
    finally:
        conn.close()
    return {source: sum(held.get(event_id) == event for event_id, event in events.items())
            for source, events in sources.items()}


def epoch_conservation_positive(spec) -> dict:
    """One epoch per task key through both merge orders, the first-merged store's boundary kept
    as its own, every event each source held still held as it was held, and the unlinked session
    named — both boundaries standing independently, neither reopening the epoch."""
    root = Path(spec.root) / "epoch-conservation"
    modes, violations = {}, []
    for label, second_order in EPOCH_ORDERS:
        record, sources = _merged_epoch_record(root / label, second_order)
        opened = _first_opened(second_order)
        rejections = _conservation_rejections(record, EPOCH_KEY, opened, sources)
        unlinked = _unlinked_sessions(record)
        modes[label] = {"events": sum(len(events) for events in sources.values()), "first_opened": opened,
                       "kept": _kept(record, sources), "unlinked": unlinked}
        if rejections:
            violations.append(f"{label}: {rejections[0]}")
        if unlinked != ["s-unlinked"]:
            violations.append(f"{label}: the missing task link is not named: {unlinked}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def epoch_conservation_negative(spec, fault: str) -> dict:
    """The same conservation validator over a merged record altered for the fault, in each merge
    order. `hidden-event`: the status row of A, one of the two rows of A that carry no weight
    class, is deleted. `replaced-event`: that row gives way to another command row of the same
    session at the same time, so the record holds as many events as the sources held while one of
    them is no event a source held. The altered history must be refused."""
    if fault not in EPOCH_FAULTS:
        raise ContractError(f"the epoch-conservation family knows no fault {fault!r}")

    root = Path(spec.root) / f"epoch-conservation-{fault}"
    key = EPOCH_KEY
    rejected = []
    from lib.telemetry import store

    for label, second_order in EPOCH_ORDERS:
        record, sources = _merged_epoch_record(root / label, second_order)
        conn = store.open_for_merge(record)
        try:
            row = conn.execute(
                "SELECT rowid FROM events WHERE session_id = ? AND json_extract(fields, '$.command') = 'status' "
                "AND json_extract(fields, '$.weight_class') IS NULL", (A_SESSION,)).fetchone()
            if row is None:
                raise ContractError("the private store A holds no status row carrying no weight class")
            conn.execute("DELETE FROM events WHERE rowid = ?", (row[0],))
            if fault == "replaced-event":
                conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (str(uuid.uuid4()), A_SESSION, "command", "fixture:step", "live", MOMENT,
                              json.dumps(_command_row("approve", "refused", CLASSIFIED, CLASSIFIED, 4.0, 1.5))))
            conn.commit()
        finally:
            conn.close()
        rejected += [f"{fault}: {label}: {reason}" for reason in
                     _conservation_rejections(record, key, _first_opened(second_order), sources)]
    return {"rejected": rejected, "fault": fault}


# --- family: metering ------------------------------------------------------------------------

# The job rows of the stream: (the engine session, its explicit task or None when the session is
# bound to no task, what the command did, the node it reached, its outcome).
METER_COMMANDS = (
    ("engine-task", "task-one", "status", "EXECUTING", "ok"),
    ("engine-task", "task-one", "replan", "DIAGNOSING", "failed"),
    ("engine-task", "task-one", "approve", "APPROVED", "ok"),
    ("engine-plain", None, "status", "EXECUTING", "ok"),
    ("engine-plain", None, "verify-final", "EXECUTING", "ok"),
)
METER_PROFILE_ENV = ("CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR", "HOME")
METER_LEDGER_ENV = ("AGENTCTL_JUDGE_LEDGER", "AGENTCTL_GATE_LOG", "AGENTCTL_DECISION_LOG")
METER_TOKENS = (("input", "input_tokens"), ("output", "output_tokens"),
                ("cache_read", "cache_read_input_tokens"), ("cache_write", "cache_creation_input_tokens"))
METER_CLASSES = ("an explicit task's", "a session bound to no task's")
METER_COUNTS = (100, 7, 2000, 300)  # a message's input, output, cache-read and cache-write tokens
METER_PRECISION = 1e-6  # seconds; the writers round what they record, so sums agree to this bound
METER_COPY = "activity-20000101.jsonl"  # a second ledger holding the first one's records again
METER_FIELDS = ("duration_s", "cpu_s", "wait_s")


@contextlib.contextmanager
def _meter_profile(root: Path):
    """A profile of the fixture's own for the meter, so that the store it keeps, the journals it
    reads and the transcripts it discovers are under `root` and the working profile is neither
    read nor written. The opt-in switch of the meter is never created: while the fixture runs,
    its writer takes this profile for an opted-in one, as the meter's own tests do, and the
    suite records of the delivery tree stay out of its stream."""
    from lib.telemetry.meter import activity, sources

    home = root / "home"
    (home / "working" / "projects" / "project").mkdir(parents=True)
    held = {name: os.environ.get(name) for name in (*METER_PROFILE_ENV, *METER_LEDGER_ENV)}
    switched = (activity.enabled, sources.suite_root)
    try:
        for name in METER_PROFILE_ENV[:2]:
            os.environ[name] = str(home / "working")
        os.environ["HOME"] = str(home)
        for name in METER_LEDGER_ENV:
            os.environ.pop(name, None)
        activity.enabled = lambda: True
        sources.suite_root = lambda: None
        yield home / "working"
    finally:
        activity.enabled, sources.suite_root = switched
        for name, value in held.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _meter_jobs(profile: Path, commands=METER_COMMANDS, wait_s=None) -> None:
    """Job rows through the meter's own writers into the activity ledger of the profile."""
    from types import SimpleNamespace

    from lib import suite_gate
    from lib.telemetry.meter import activity

    for engine, task, name, node, outcome in commands:
        activity.command(activity.start(), SimpleNamespace(command=name, session=engine), "meter-window",
                         SimpleNamespace(task_id=task, session_id=engine),
                         SimpleNamespace(ok=outcome == "ok", node=node, action="run"))
    if wait_s is not None:
        activity.suite(suite_gate.SuiteRun(0, (), "a" * 40, timeout_started_at="2026-12-01T00:00:00Z",
                                          reuse_active=True, cpu_s=11, duration_s=4, ran_tests=("x",),
                                          reused={"y": "abc"}, reused_test_s=33.5, slots_held=3,
                                          slot_wait_s=wait_s))


def _meter_messages(transcript: Path, first: int, count: int) -> None:
    """Usage records as the harness writes them to a transcript: `count` messages numbered from `first`."""
    names = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    with transcript.open("ab") as out:
        for number in range(first, first + count):
            usage = dict(zip(names, METER_COUNTS))
            usage["input_tokens"] += number
            out.write((json.dumps({"type": "assistant", "timestamp": datetime.now(timezone.utc).isoformat(),
                                    "sessionId": "alpha", "message": {
                                        "id": f"msg_{number}", "model": "glm-5", "content": "private text",
                                        "usage": usage}}) + "\n").encode())


def _meter_sources(files: dict) -> dict:
    """What the stream's sources hold, totalled here without the meter: a job record once by its
    id and a message once by its id, each with the class it belongs to; the jobs by class, kind,
    name and outcome (count, elapsed seconds, CPU seconds, seconds of wait) and the messages by
    the four token counters."""
    jobs, messages = {}, {}
    for path, kind in files.items():
        for raw in path.read_bytes().splitlines(keepends=True):
            # The meter's writer puts a blank line before each record, so that a torn append
            # never joins two of them; a line without its end is not input yet.
            if not raw.endswith(b"\n") or not raw.strip():
                continue
            row = json.loads(raw)
            if kind == "activity":
                jobs[row["id"]] = row
            elif isinstance(row.get("message"), dict) and isinstance(row["message"].get("usage"), dict):
                usage = row["message"]["usage"]
                messages[row["message"]["id"]] = [usage.get(column) or 0 for _, column in METER_TOKENS]
    totals = {}
    for row in jobs.values():
        key = (not row.get("task"), row["kind"], row["name"], row["outcome"])
        cells = totals.setdefault(key, [0, 0.0, 0.0, 0.0])
        cells[0] += 1
        for index, column in enumerate(METER_FIELDS, start=1):
            cells[index] += row.get(column) or 0.0
    return {"jobs": totals, "job_ids": set(jobs), "messages": messages}


def _meter_store() -> dict:
    """What the meter's store holds: each source's position, the jobs by class, kind, name and
    outcome as the sources are totalled, and one row a message by the four counters."""
    from lib.telemetry.meter import db

    with db.connect() as conn:
        positions = {(row["kind"], row["source"]): (row["size"], row["pos"], row["pending"])
                     for row in conn.execute("SELECT kind,source,size,pos,pending FROM inputs")}
        jobs = {(bool(row[0]), *row[1:4]): list(row[4:]) for row in conn.execute(
            "SELECT task IS NULL,kind,name,outcome,count(*),coalesce(sum(duration_s),0),coalesce(sum(cpu_s),0),"
            "coalesce(sum(wait_s),0) FROM jobs GROUP BY 1,kind,name,outcome")}
        messages = {row[0]: list(row[1:]) for row in conn.execute(
            "SELECT mid,input,output,cache_read,cache_write FROM usage")}
        ids = {row[0] for row in conn.execute("SELECT id FROM jobs")}
    return {"positions": positions, "jobs": jobs, "messages": messages, "job_ids": ids}


def _meter_end(path: Path) -> int:
    """Where the last complete line of a source ends."""
    return path.read_bytes().rfind(b"\n") + 1


def _meter_files(transcript: Path) -> dict:
    """The stream's sources: every ledger the meter's own writers append to, a copy of one
    included, and the transcript."""
    from lib.telemetry.meter import db

    return {path: "activity" for path in db.root().glob("activity-*.jsonl")} | {transcript: "transcript"}


def _meter_judged(passed: dict | None, files: dict, deadline_s: int, available: float, seen: float) -> list:
    """The order's rules on what the meter's store holds after a pass, with the stream totalled
    from its own sources: every source read to the end of its last complete line, every job
    counted once with its outcome, elapsed time, CPU and wait, every message once with its four
    counters, a session bound to no task served like an explicit task, and all of it visible in
    a committed reading no later than the meter deadline after the stream began to arrive.
    `available` and `seen` are readings of an independent clock, the first taken before the
    stream's first record was appended and the second after the reading."""
    return _meter_rejections(_meter_reading(passed, files, available, seen), _meter_sources(files), deadline_s)


def _meter_reading(passed: dict | None, files: dict, available: float, seen: float) -> dict:
    """A committed reading of the meter's store after a pass (`None` when no pass ran), beside
    where each source's last complete line ends and how long the independent clock says lay
    between the stream's first append and the reading."""
    from lib.telemetry.meter import sources

    return {**_meter_store(),
            "ends": {(kind, sources.Source(path, kind).key): _meter_end(path) for path, kind in files.items()},
            "limit": passed.get("limit") if passed else None,
            "waiting": passed["queue"]["sources"] if passed else 0,
            "waited": seen - available}


def _meter_rejections(reading: dict, held: dict, deadline_s: int) -> list:
    """One line for each way the reading departs from the sources, and one for the clock once the
    deadline has passed, whether or not the stream is visible by then. A pass that stopped at
    its limit with sources waiting is judged no further: what it read says nothing about them."""
    if reading["limit"] is not None and reading["waiting"]:
        return [f"the pass stopped at its {reading['limit']} limit with {reading['waiting']} source(s) "
                "waiting: what it read is no evidence about them"]
    rejections = []
    visible = True
    for (kind, key), end in sorted(reading["ends"].items()):
        position = reading["positions"].get((kind, key))
        if position is None:
            visible = False
            rejections.append(f"a source of the stream is in no position record: {kind} {key[:8]}")
        elif position[1] != end:
            visible = False
            rejections.append(f"the position of source {kind} {key[:8]} is {position[1]} where its last "
                              f"complete line ends at {end}")
    for key in sorted(set(reading["jobs"]) | set(held["jobs"]), key=repr):
        given, rows = reading["jobs"].get(key), held["jobs"].get(key)
        if (given is None or rows is None or given[0] != rows[0]
                or any(abs(got - want) > METER_PRECISION for got, want in zip(given[1:], rows[1:]))):
            rejections.append(f"the jobs {key[1]} {key[2]} {key[3]!r} of {METER_CLASSES[key[0]]} work are "
                              f"counted {given} where its complete records hold {rows}")
    for mid in sorted(set(reading["messages"]) | set(held["messages"])):
        if reading["messages"].get(mid) != held["messages"].get(mid):
            rejections.append(f"message {mid} is counted {reading['messages'].get(mid)} where its "
                              f"line holds {held['messages'].get(mid)}")
    if reading["waited"] > deadline_s:
        state = "is not visible" if not visible else "became visible"
        rejections.append(f"the stream {state} {reading['waited']} s after it began to arrive where the meter "
                          f"deadline is {deadline_s} s")
    return rejections


def _meter_delta_refusals(passed: dict, store: dict, after: dict) -> list:
    """The counters a pass reports against what it was given: a record or a message the store
    did not hold is counted once, and one it already held adds nothing."""
    given = (passed["counts"].get("jobs", 0), passed["counts"].get("winners", 0))
    owed = (len(after["job_ids"] - store["job_ids"]), len(set(after["messages"]) - set(store["messages"])))
    return [] if given == owed else [f"the pass counts {given[0]} jobs and {given[1]} messages where it "
                                     f"was given {owed[0]} records and {owed[1]} messages it did not hold"]


def _meter_scope_refusals(scope: str) -> list:
    """The meter deadline's scope as given: one pass serves a session bound to no task and an
    explicit task alike, so a scope must name both."""
    named = set(scope.split("-and-"))
    if named == {"sessions", "explicit-tasks"}:
        return []
    return [f"the meter deadline's scope {scope!r} does not name sessions and explicit tasks alike"]


def _meter_report_refusals(shown: dict, held: dict) -> list:
    """The meter's own report against the sources: its totals carry the four token counters and
    the messages once each, and each group of jobs its runs, elapsed seconds, CPU seconds and
    seconds of wait, at the report's precision of five decimals."""
    lines = []
    totals = shown["totals"]
    counted = [sum(row[index] for row in held["messages"].values()) for index in range(len(METER_TOKENS))]
    if [totals.get(name) for name, _ in METER_TOKENS] != counted or totals.get("messages") != len(held["messages"]):
        lines.append(f"the report's totals {totals} are not the {counted} tokens and {len(held['messages'])} "
                     "messages the sources hold")
    expected = {}
    for (_, kind, name, outcome), cells in held["jobs"].items():
        group = expected.setdefault((kind, name, outcome), [0, 0.0, 0.0, 0.0])
        for index, value in enumerate(cells):
            group[index] += value
    for key in sorted(expected):
        if key not in {(row["kind"], row["name"], row["outcome"]) for row in shown["resources"]}:
            lines.append(f"the report leaves out the jobs {key}")
    for row in shown["resources"]:
        key = (row["kind"], row["name"], row["outcome"])
        if key not in expected:
            lines.append(f"the report shows jobs the sources do not hold: {key}")
    for row in shown["resources"]:
        key = (row["kind"], row["name"], row["outcome"])
        if key in expected and (row.get("runs") != expected[key][0] or any(
                row.get(field, 0.0) != round(want, 5)
                for field, want in zip(METER_FIELDS, expected[key][1:]))):
            lines.append(f"the report shows {key} as {row} where the sources hold {expected[key]}")
    return lines


def metering_positive(spec) -> dict:
    """The meter over a stream the product's own writers append to after initialization. One
    pass makes each complete record visible: its source is read to the end of its last complete
    line and the counters move by exactly what the pass was given, for a session bound to no task
    and for an explicit task alike, within the meter deadline. A pass over nothing new, over
    records the sources already hold and over a line completed after a torn one moves nothing or
    moves once. The clock of a record runs from its append to the committed reading that shows
    it, not from the pass alone: a reading exactly at the deadline is in time, one later is
    refused, and a reading that shows no progress of the collector refuses the stream. A pass
    stopped at its limit is refused as incomplete evidence, the same reading distorted one
    element at a time is refused, and the meter's own report shows the same work."""
    from lib.telemetry.meter import collect, db, report

    root = Path(spec.root) / "metering"
    root.mkdir()
    deadline = spec.meter_deadline_s
    if not isinstance(spec.deadline_scope, str) or not spec.deadline_scope:
        # the scope is an input of the family, and a run without it has nothing to judge
        raise ContractError("missing input: --deadline-scope names the waiters the meter deadline covers")
    violations = _meter_scope_refusals(spec.deadline_scope)
    modes = {"deadline_s": deadline, "scope": spec.deadline_scope, "passes": [], "waits": []}
    tail = []  # what the cut record still lacks

    def ledgers() -> list:
        return [path for path in sorted(db.root().glob("activity-*.jsonl")) if path.name != METER_COPY]

    def torn(profile: Path) -> None:
        """A record cut before its end, as an append torn by a crash would leave it."""
        _meter_jobs(profile, commands=(("engine-task", "task-one", "next-stage", "EXECUTING", "ok"),))
        data = ledgers()[0].read_bytes()
        cut = data.rfind(b"\n") + 41
        tail[:] = [data[cut:]]
        ledgers()[0].write_bytes(data[:cut])

    def completed() -> None:
        with ledgers()[0].open("ab") as out:
            out.write(tail[0])

    def copied() -> None:
        (db.root() / METER_COPY).write_bytes(ledgers()[0].read_bytes())

    with _meter_profile(root) as profile:
        transcript = profile / "projects" / "project" / "alpha.jsonl"

        def files() -> dict:
            return _meter_files(transcript)

        def step(note: str, owed: int, *append, budget=None) -> None:
            """Append to the stream, pass the meter once and refuse anything but `owed`
            rejections of the store. A pass that stopped at its limit is owed one; a complete
            pass is held to the counters it reports as well."""
            store = _meter_store()
            available = time.monotonic()
            for add in append:
                add()
            run = collect.collect(budget=budget) if budget else collect.collect()
            refused = _meter_judged(run, files(), deadline, available, time.monotonic())
            modes["passes"].append(note)
            if owed:
                if len(refused) != 1 or not refused[0].startswith("the pass stopped at its bytes limit"):
                    violations.append(f"{note}: refused as {refused} where one incomplete pass is owed")
                return
            modes["waits"].append({"after": note, "waited_s": round(time.monotonic() - available, 6)})
            violations.extend(f"{note}: {line}" for line in refused)
            violations.extend(f"{note}: {line}" for line in _meter_delta_refusals(run, store, _meter_store()))

        if db.file().exists():
            raise ContractError("the fixture's own profile already holds a meter store")
        collect.collect(initialize=True)
        step("the first stream", 0, lambda: _meter_jobs(profile, wait_s=44.0),
             lambda: _meter_messages(transcript, 0, 6))
        step("nothing appended", 0)
        step("records the sources already hold", 0, copied, lambda: _meter_messages(transcript, 0, 1))
        step("a record cut before its end", 0, lambda: torn(profile))
        step("the cut record completed", 0, completed)
        step("a pass under a budget", 1, lambda: _meter_jobs(profile, commands=METER_COMMANDS * 8),
             budget=collect.Budget(max_bytes=2048))
        step("the records that pass left waiting", 0)

        stream, held = files(), _meter_sources(files())
        sound = _meter_reading(None, stream, 1000.0, 1000.0)
        passed = next(key for key in sound["jobs"] if key[1:] == ("command", "status", "ok"))
        suite = next(key for key in sound["jobs"] if key[1] == "suite")
        source = next(key for key in sound["ends"] if key[0] == "transcript")
        message = sorted(sound["messages"])[0]

        def short(reading):
            size, position, _ = reading["positions"][source]
            reading["positions"][source] = (size, position - 1, None)

        def relabelled(reading):
            reading["jobs"][passed][0] -= 1
            reading["jobs"][(False, "command", "replan", "failed")][0] += 1

        def miscounted(reading):
            reading["messages"][message][0] += 1

        def invented(reading):
            reading["messages"]["msg_none"] = [1, 1, 1, 1]

        def left_waiting(reading):
            reading.update(limit="bytes", waiting=1)

        def moved(group: str, index: int, by: float):
            """A reading with one figure of a job group off by `by`."""

            def change(reading):
                reading["jobs"][group][index] += by
            return change

        def late(reading):
            reading["waited"] = deadline + 1

        for note, owed, change in (
                ("a source read short of its end", 1, short),
                ("a job counted twice", 1, moved(passed, 0, 1)),
                ("a job moved to another outcome", 2, relabelled),
                ("elapsed time changed", 1, moved(passed, 1, 0.5)),
                ("CPU time changed", 1, moved(passed, 2, 0.5)),
                ("a wait shortened", 1, moved(suite, 3, -1)),
                ("a message's counter changed", 1, miscounted),
                ("a message the sources do not hold", 1, invented),
                ("a pass left sources waiting", 1, left_waiting),
                ("a stream visible after the deadline", 1, late)):
            reading = copy.deepcopy(sound)
            change(reading)
            refused = _meter_rejections(reading, held, deadline)
            if len(refused) != owed:
                violations.append(f"a reading with {note} is refused as {refused}")
        # The clock runs from the stream's arrival to the committed reading, not from the pass:
        # the pass may be short and still late.
        def timed(available: float, seen: float) -> list:
            return _meter_rejections({**sound, "waited": seen - available}, held, deadline)

        for seen, owed in ((1000.0 + deadline, 0), (1000.0 + deadline + 1e-6, 1), (1000.0 + deadline + 1, 1)):
            refused = timed(1000.0, seen)
            if len(refused) != owed or any("meter deadline" not in line for line in refused):
                violations.append(f"a stream visible {seen - 1000.0} s after it began to arrive is refused as {refused}")
        run = collect.collect()  # short: nothing is new
        late_by = _meter_judged(run, files(), deadline, 1000.0, 1000.0 + deadline + 1)
        if run["wall_s"] >= 1 or len(late_by) != 1 or "meter deadline" not in late_by[0]:
            violations.append(f"a short pass reading the stream {deadline + 1} s after it began to arrive is refused as {late_by}")
        _meter_jobs(profile, commands=(("engine-plain", None, "status", "EXECUTING", "ok"),))
        for seen in (1000.5, 1000.0 + deadline + 1):
            unseen = _meter_judged(None, files(), deadline, 1000.0, seen)
            if (not any(line.startswith("the position of source") for line in unseen)
                    or any("not visible" not in line for line in unseen if "meter deadline" in line)):
                violations.append(f"a reading taken before any pass, {seen - 1000.0} s after the stream began to "
                                   f"arrive, is refused as {unseen}")
        # The stream's own clock: a wait longer than a deadline of one second, then a short pass.
        available = time.monotonic()
        _meter_jobs(profile, commands=(("engine-plain", None, "status", "EXECUTING", "ok"),))
        time.sleep(1.5)
        run = collect.collect()
        seen = time.monotonic()
        late_by = _meter_judged(run, files(), 1, available, seen)
        if run["wall_s"] >= 1 or len(late_by) != 1 or "meter deadline is 1 s" not in late_by[0]:
            violations.append(f"a short pass after a wait of over a second is refused under a deadline of 1 s as {late_by}")
        in_time = _meter_judged(run, files(), deadline, available, seen)
        if in_time:
            violations.append(f"a wait of {seen - available:.3f} s is refused under the meter deadline of "
                               f"{deadline} s: {in_time}")
        if len(_meter_scope_refusals("sessions")) != 1:
            violations.append("a scope that names sessions only is not refused")
        held = _meter_sources(files())
        violations.extend(f"the meter's report: {line}" for line in _meter_report_refusals(report.report(1, 100), held))
        for made, what in ((db.root() / "enabled", "an opt-in switch"), (db.root().parent / "telemetry.sqlite", "an archive")):
            if made.exists():
                raise ContractError(f"the fixture left {what} behind in its own profile")
    owed, readings = _clock_cases(Path(spec.root) / "clocks", deadline)
    violations.extend(f"the two clocks, case {line}" for line in owed)
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes,
            "clocks": {"deadline_s": deadline, "cases": readings}}


def metering_negative(spec, fault: str) -> dict:
    """`counters-flat`: the same stream through the meter with the link that counts a consumed
    line taken out for the pass that should make the stream visible. The positions move to the
    ends of the sources and no counter does; that reading must be refused.
    `termination-waits-for-the-ending`: a sound record with the one change of a delivery that
    waits for a session's ending to show a task's termination. The session's own clock stays in
    time and the task's must refuse the record."""
    if fault == "termination-waits-for-the-ending":
        return _clock_waited_fault(Path(spec.root) / "metering-clocks-fault", spec.meter_deadline_s)
    if fault != "counters-flat":
        raise ContractError(f"the metering family knows no fault {fault!r}")
    from lib.telemetry.meter import collect, db, ingest

    root = Path(spec.root) / "metering-fault"
    root.mkdir()
    with _meter_profile(root) as profile:
        transcript = profile / "projects" / "project" / "alpha.jsonl"
        collect.collect(initialize=True)
        available = time.monotonic()
        _meter_jobs(profile, wait_s=44.0)
        _meter_messages(transcript, 0, 6)
        counting = ingest.consume
        ingest.consume = lambda *args, **kwargs: None
        try:
            run = collect.collect()
        finally:
            ingest.consume = counting
        refused = _meter_judged(run, _meter_files(transcript), spec.meter_deadline_s, available, time.monotonic())
        if not run["bytes"] or any(line.startswith("the position of source") or "in no position record" in line
                                   or "not visible" in line for line in refused):
            raise ContractError(f"the control took the reading out, not only the counting: {refused}")
        escaped = None if refused else "a pass whose counters stayed flat while its positions moved"
    return {"rejected": [f"counters-flat: {line}" for line in refused], "fault": fault, "escaped": escaped}


# --- the two clocks of the automatic delivery ---------------------------------------------

CLOCK_DAY = datetime(2026, 12, 1, tzinfo=timezone.utc)
CLOCK_ACTS = {"resolved": "resolution", "abandoned": "abandonment"}
CLOCK_STREAM = (
    ("root", "task", {"action": "open", "task_id": "one"}, 10),
    ("root", "command", {"command": "next-stage", "task_epoch": "@"}, 20),
    ("side", "task", {"action": "open", "task_id": "two"}, 15),
    ("side", "task", {"action": "abandon", "task_id": "two", "epoch": "@", "task_epoch": "@"}, 50),
    ("root", "command", {"command": "resolve", "task_epoch": "@", "node_after": "RESOLVED"}, 60),
    ("root", "command", {"command": "status", "node_after": "EXECUTING"}, 200))
CLOCK_END = ("trigger.start", {"kind": "session_end", "session": "root"}, 400.0)


def _clock_moment(second: float) -> str:
    return (CLOCK_DAY + timedelta(seconds=second)).isoformat(timespec="microseconds")


def _clock_record(path: Path, acts: list, rows: list = (), filed: tuple = ()) -> None:
    """A private record of what a delivery left of `acts`. Each act (the session, the kind of
    event, its fields, the second from the record's first day) is one event of the session's
    stream, where `@` stands for the epoch of the task the same session opened. Each row of `rows`
    (the kind of the delivery's own row, its fields, the second) is a `trigger.start` or
    `sync.commit` the delivery wrote. Each entry of `filed` (the session whose task it is, the
    status, the second) is a task row filed as ended with no act in the stream. The other task
    rows are the product's own writer's, read from the stream, and a session is bound to the task
    it opened."""
    from lib.telemetry import store, sync

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(path)
    try:
        epochs, opened = {}, []
        for session, kind, fields, second in acts:
            fields = {name: epochs[session] if value == "@" else value for name, value in fields.items()}
            event_id = _event(conn, session, fields, _clock_moment(second), kind=kind)
            if kind == "task" and fields.get("action") == "open":
                epochs[session] = event_id
                opened.append((session, fields["task_id"]))
        origin = conn.execute("SELECT value FROM meta WHERE key = 'origin'").fetchone()[0]
        for session, task_id in opened:
            _bind_session(conn, session, (origin, task_id, epochs[session]))
        for session in sorted({session for session, *_ in acts}):
            sync._file_task_rows(conn, origin, session)
        for session, status, second in filed:
            conn.execute("UPDATE tasks SET status = ?, ended_at = ? WHERE origin = ? AND task_id = ? AND epoch = ?",
                         (status, _clock_moment(second), origin, next(
                             task for held, task in opened if held == session), epochs[session]))
        for kind, fields, second in rows:
            row = sync._own_event(kind, fields, CLOCK_DAY + timedelta(seconds=second))
            conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (row["event_id"], row["session_id"], row["kind"], row["source_key"], row["provenance"],
                          row["time"], json.dumps(row["fields"])))
        conn.commit()
    finally:
        conn.close()


def _end_acts(conn, origin, task_id, epoch, status: str, ended_at: str) -> set:
    """The sessions of the acts that give the task (origin, task_id, epoch) the end that `status`
    names at `ended_at`: of the outcome the status states, by a root bound to the epoch when it
    acted. An act of another outcome, of another task or by a session not bound to the epoch then
    proves no filed end, nor does one outcome of two the record holds at one time."""
    from lib.telemetry import sync

    kind, field, outcome = (("command", "node_after", "RESOLVED") if status == "resolved"
                            else ("task", "action", "abandon"))
    first, row = sync._first_end(conn, epoch), sync._task_row(conn, epoch)
    if ((row or (None, None))[:2] != (origin, task_id) or first is None
            or first[1] != status or sync.parse_time(first[0]) != sync.parse_time(ended_at)):
        return set()
    holders, memo = set(), {}
    for (session,) in conn.execute(
            f"SELECT session_id FROM events WHERE time = ? AND kind = ? AND json_extract(fields, '$.{field}') = ? "
            "AND json_extract(fields, '$.task_epoch') = ?", (ended_at, kind, outcome, epoch)):
        bound, since, lasting = sync._binding(conn, session, epoch, task_id, memo, row)
        if bound and not lasting and since is not None and since <= sync.parse_time(ended_at):
            holders.add(session)
    return holders


def clock_refusals(conn, now: datetime, deadline_s: float, known: tuple = ()) -> dict:
    """The order's two clocks over a record read at `now`, the marks of each session taken by the
    product's own reader. A session's ending is shown by the first commit of its spool at or
    after the session became eligible to end, and its clock runs from that eligibility, the queue
    before the first trigger included. A recorded task termination, a resolution or an explicit
    abandonment and never an inactivity, is shown by the commits that make it and every event of
    the task's sessions through that boundary visible, and its clock runs from the act, whatever
    its session does afterwards. `known` are terminations (the task's id, the act's time) that
    the stream holds; one the record does not file by its deadline is late. A termination is filed
    only by a row of the task's full key whose stated outcome the record holds an act of. An end
    at one time by a resolution and by an abandonment proves no outcome: it is counted as no
    termination, files no known termination, and is only counted, as `undetermined`. Returns the
    refusals, the terminations filed with no act to judge them by, the number of session endings,
    which no task ending raises, and the number of recorded terminations."""
    from lib.telemetry import sync

    def shown(session: str, since: str):
        row = conn.execute("SELECT MIN(time) FROM events WHERE kind = ? AND json_extract(fields, '$.session') = ? "
                           "AND time >= ?", (sync.SYNC_COMMIT, session, since)).fetchone()
        return sync.parse_time(row[0])

    refusals, owed = [], []
    ended = conn.execute(
        "SELECT json_extract(fields, '$.session') FROM events WHERE kind = ? AND "
        "json_extract(fields, '$.kind') = 'session_end' AND json_extract(fields, '$.session') IS NOT NULL "
        "GROUP BY 1", (sync.TRIGGER_START,)).fetchall()
    for (session,) in ended:
        eligible, _, commit = sync.latency_marks(conn, session)
        waited = None if commit is None else (commit - eligible).total_seconds()
        if waited is not None and waited > deadline_s:
            refusals.append(f"the ending of session {session} is shown {waited} s after it became eligible, the "
                            f"queue before its first trigger included, where the limit is {deadline_s} s")
        elif waited is None and (now - eligible).total_seconds() > deadline_s:
            refusals.append(f"the ending of session {session} is in no commit {(now - eligible).total_seconds()} s "
                            f"after it became eligible where the limit is {deadline_s} s")
    filed = conn.execute("SELECT origin, task_id, epoch, status, ended_at FROM tasks "
                         "WHERE ended_at IS NOT NULL AND status IN ('resolved', 'abandoned')").fetchall()
    for origin, task_id, epoch, status, ended_at in filed:
        act_at = sync.parse_time(ended_at)
        acts = _end_acts(conn, origin, task_id, epoch, status, ended_at)
        if act_at is None or not acts:
            owed.append(f"the {status} task {task_id} is filed as ended at {ended_at} with no act in the record")
            continue
        holders = acts | {row[0] for row in conn.execute(
            "SELECT session_id FROM sessions WHERE task_origin = ? AND task_id = ? AND task_epoch = ?",
            (origin, task_id, epoch))}
        for holder in sorted(holders):
            last = conn.execute("SELECT MAX(time) FROM events WHERE session_id = ? AND time <= ?",
                                (holder, ended_at)).fetchone()[0]
            commit = None if last is None else shown(holder, last)
            waited = None if commit is None else (commit - act_at).total_seconds()
            if waited is not None and waited > deadline_s:
                refusals.append(f"the {CLOCK_ACTS[status]} of task {task_id} and its work in session {holder} through "
                                f"it are shown {waited} s after the act where the limit is {deadline_s} s")
            elif waited is None and (now - act_at).total_seconds() > deadline_s:
                refusals.append(f"the work of task {task_id} in session {holder} through its {CLOCK_ACTS[status]} at "
                                f"{ended_at} is in no commit {(now - act_at).total_seconds()} s after the act where "
                                f"the limit is {deadline_s} s")
    undetermined = sorted(conn.execute("SELECT task_id, epoch, ended_at FROM tasks "
                                       "WHERE ended_at IS NOT NULL AND status = 'ambiguous'").fetchall())
    for task_id, ended_at in known:
        act_at = sync.parse_time(ended_at)
        rows = conn.execute("SELECT origin, epoch, status FROM tasks WHERE task_id = ? AND ended_at = ? "
                            "AND status IN ('resolved', 'abandoned')", (task_id, ended_at)).fetchall()
        filed_act = any(_end_acts(conn, origin, task_id, epoch, status, ended_at)
                        for origin, epoch, status in rows)
        if not filed_act and (now - act_at).total_seconds() > deadline_s:
            refusals.append(f"the termination of task {task_id} at {ended_at} that the stream holds is in no row "
                            f"{(now - act_at).total_seconds()} s after the act where the limit is {deadline_s} s")
    return {"refusals": refusals, "owed": owed, "floor": len(ended), "terminations": len(filed),
            "undetermined": len(undetermined)}


def _clock_reading(root: Path, name: str, acts: list, rows: list = (), filed: tuple = (), now: float = 1000.0,
                   known: tuple = (), deadline: float = 600.0) -> "tuple[dict, Path]":
    """The validator's reading of one private record built for a case."""
    from lib.telemetry import store

    path = root / f"{name}.sqlite"
    _clock_record(path, acts, rows, filed)
    conn = store.open_record_readonly(path)
    try:
        return clock_refusals(conn, CLOCK_DAY + timedelta(seconds=now), deadline, known), path
    finally:
        conn.close()


def _clock_cases(root: Path, deadline: int) -> "tuple[list, list]":
    """Each case of the order's two clocks on its own private record, with the reading the order
    requires of it. Returns (the violations, the readings)."""
    root.mkdir()
    commits = [("sync.commit", {"session": "root"}, 100.0), ("sync.commit", {"session": "side"}, 80.0)]
    violations, readings = [], []

    def case(name: str, owed: int, acts=CLOCK_STREAM, rows=(CLOCK_END,), filed=(), now=1000.0, known=(),
             needle: str = "", floor: "int | None" = None, terminations: "int | None" = None,
             unproved: int = 0, undetermined: int = 0) -> dict:
        """Build and read one case; it is refused exactly `owed` times (once by a line holding
        `needle`), with `unproved` terminations filed with no act and `undetermined` ends of no
        outcome, unless the reading says else."""
        reading, _ = _clock_reading(root, name, list(acts), list(rows), filed, now, known, deadline)
        readings.append({"case": name, **reading})
        if (len(reading["refusals"]) != owed or bool(needle) and not any(needle in line for line in reading["refusals"])
                or len(reading["owed"]) != unproved
                or floor is not None and reading["floor"] != floor
                or terminations is not None and reading["terminations"] != terminations
                or reading["undetermined"] != undetermined):
            violations.append(f"{name} is read as {reading}")
        return reading

    # In time on both clocks: the task's ending is shown while its session goes on, and two
    # task endings leave the count of session endings at one.
    case("both clocks in time", 0, rows=commits + [CLOCK_END, ("sync.commit", {"session": "root"}, 420.0)],
         floor=1, terminations=2)
    # A task ended at 60 and shown only with its session's ending: late by the task's clock alone.
    case("a task ending shown only with its session's ending", 1,
         rows=[commits[1], CLOCK_END, ("sync.commit", {"session": "root"}, 700.0)], needle="640.0 s after the act")
    case("a task ending in no commit", 1, rows=[commits[1], CLOCK_END], needle="940.0 s after the act")
    case("neither clock's commit by its limit", 2, rows=[commits[1], CLOCK_END], now=1001.0,
         needle="after it became eligible")
    # A session bound to no task, queued before its first trigger: the clock runs from the end.
    solo = [("solo", "command", {"command": "status"}, 10)]
    queued = [("trigger.start", {"kind": "session_end", "session": "solo"}, 400.0),
              ("trigger.start", {"kind": "sweep"}, 900.0)]
    case("a session queued before its first trigger", 1, acts=solo, rows=queued + [("sync.commit", {"session": "solo"}, 1100.0)],
         needle="700.0 s after it became eligible", floor=1, terminations=0)
    case("a session shown exactly at its limit", 0, acts=solo,
         rows=queued + [("sync.commit", {"session": "solo"}, 1000.0)])
    case("a session shown just past its limit", 1, acts=solo,
         rows=queued + [("sync.commit", {"session": "solo"}, 1000.001)], needle="600.001 s")
    # A task silent for nine days: an inactivity ends nothing and starts no clock.
    quiet = [("quiet", "task", {"action": "open", "task_id": "three"}, 10),
             ("quiet", "command", {"command": "status", "task_epoch": "@"}, 20)]
    case("inactivity alone", 0, acts=quiet, rows=(), now=9 * 24 * 3600.0, floor=0, terminations=0)
    # The termination the stream holds and the record does not file.
    unfiled = [act for act in CLOCK_STREAM if act[2].get("node_after") != "RESOLVED"]
    for now, owed in ((300.0, 0), (700.0, 1)):
        case(f"a termination the record does not file, read at {now:.0f} s", owed, acts=unfiled,
             rows=commits + [CLOCK_END], now=now, known=(("one", _clock_moment(60.0)),),
             needle="is in no row" if owed else "")
    # A termination filed with no act in the record is evidence the validator cannot judge.
    case("a filed termination with no act", 0, acts=unfiled, rows=commits, filed=(("root", "resolved", 60.0),),
         unproved=1, terminations=2)
    # An end at one time by a resolution and by an abandonment: no outcome, so no termination, and
    # no proof of the outcome a row or the stream states.
    disputed = CLOCK_STREAM + (("root", "task", {"action": "abandon", "task_id": "one", "epoch": "@", "task_epoch": "@"}, 60),)
    shown_in_time = commits + [CLOCK_END, ("sync.commit", {"session": "root"}, 420.0)]
    case("a disputed end is no termination", 0, acts=disputed, rows=shown_in_time, terminations=1, undetermined=1)
    case("a disputed end filed as resolved", 0, acts=disputed, rows=shown_in_time,
         filed=(("root", "resolved", 60.0),), unproved=1, terminations=2)
    case("a known termination the record disputes", 1, acts=disputed, rows=shown_in_time,
         known=(("one", _clock_moment(60.0)),), needle="is in no row", terminations=1, undetermined=1)
    return violations, readings


def _clock_waited_fault(root: Path, deadline_s: int) -> dict:
    """The record of a delivery that waits for a session's ending to show a task's termination,
    judged by the same validator: refused by the task's clock and by nothing else."""
    root.mkdir()
    reading, _ = _clock_reading(root, "waited", list(CLOCK_STREAM),
                                [("sync.commit", {"session": "side"}, 80.0), CLOCK_END,
                                 ("sync.commit", {"session": "root"}, 700.0)], deadline=deadline_s)
    owed = [line for line in reading["refusals"] if "after the act" in line]
    escaped = None if len(reading["refusals"]) == 1 and owed else f"a task ending shown only with its session's ending: {reading}"
    return {"rejected": [f"termination-waits-for-the-ending: {line}" for line in owed], "fault": "termination-waits-for-the-ending",
            "escaped": escaped}


# --- family: difficulty scope ----------------------------------------------------------------

SCOPE_DAY = datetime(2026, 12, 1, tzinfo=timezone.utc)
SCOPE_KEY = ("fixture:origin", "fixture:task", "fixture:epoch")
SCOPE_ABANDON_DAYS = 7.0
WEEK_MINUTES = 7 * 24 * 60
ENTER = {"command": "verify", "node_before": "EXECUTING", "node_after": "DIAGNOSING"}
LEAVE = {"command": "replan", "node_before": "DIAGNOSING", "node_after": "EXECUTING"}
END = {"command": "resolve", "node_before": "RESOLUTION", "node_after": "RESOLVED"}
ACT = {"command": "status"}

# What the order asks the readers to weigh, each on its own private record at the cutoff named
# in it: (the case, the task's status, the acts (session, what the command did, the minute from
# the record's first day), the cutoff in minutes, what each difficulty weighs). The values are
# the order's own rules, written here before the readers are consulted: a closed difficulty
# weighs 1 below 10 minutes, 2 from 10 to below 60 and 3 from 60; one left open when its task
# ends weighs 3; one still open in a running task weighs nothing yet; silence strictly over
# seven days ends a task for this weighing alone, and a later act takes that ending back.
SCOPE_CASES = (
    ("the root ends at minute 1 and a child enters at 2 and exits at 9", "resolved",
     (("root", END, 1), ("child", ENTER, 2), ("child", LEAVE, 9)), 10, {"child#0": ["closed", 1]}),
    ("a child already in diagnosis when the root ends", "resolved",
     (("child", ENTER, 0.5), ("root", END, 1), ("child", LEAVE, 9)), 10, {"child#0": ["closed", 1]}),
    ("the root's own act in flight when it ends", "resolved",
     (("root", ENTER, 0.5), ("root", END, 1), ("root", LEAVE, 3)), 4, {"root#0": ["closed", 1]}),
    ("an ongoing child", "open", (("child", ENTER, 2), ("child", ACT, 35)), 40, {"child#0": ["open_running", None]}),
    ("the task ends with the difficulty still open", "resolved",
     (("root", ENTER, 0.5), ("root", END, 1)), 2, {"root#0": ["never_closed", 3]}),
    ("seven days of silence exactly", "open", (("child", ENTER, 2),), 2 + WEEK_MINUTES,
     {"child#0": ["open_running", None]}),
    ("silence strictly over seven days", "open", (("child", ENTER, 2),), 2 + WEEK_MINUTES + 1 / 60,
     {"child#0": ["never_closed", 3]}),
    ("a session that acts again after the silence", "open",
     (("child", ENTER, 2), ("child", ACT, 2 + WEEK_MINUTES + 1440)), 2 + WEEK_MINUTES + 2880,
     {"child#0": ["open_running", None]}),
    ("equal ordinals on unrelated sessions", "open",
     (("a", ENTER, 1), ("b", ENTER, 2), ("a", LEAVE, 3), ("b", LEAVE, 4)), 5,
     {"a#0": ["closed", 1], "b#0": ["closed", 1]}),
    ("several critiques of one session", "open",
     (("a", ENTER, 1), ("a", LEAVE, 3), ("a", ENTER, 5), ("a", LEAVE, 70)), 71,
     {"a#0": ["closed", 1], "a#1": ["closed", 3]}),
)
# Causes filed on the first case's record: (the place, how the cause entered the record). A
# "live" cause is filed by the product's own writer from a critique of the child's difficulty,
# an "aligned" one is an imported proxy aligned to that same difficulty and an "unaligned" one
# an imported proxy aligned to none. Expected: what each difficulty weighs, the places ranked
# with their masses and the number of tasks read. The place `none` is counted and never ranked,
# a proxy aligned to a proved critique is not counted beside it, and one aligned to none weighs
# the historical fallback of 2 and invents no task.
SCOPE_CAUSE_CASES = (
    ("a cause at place none is counted and never ranked", (("none", "live"),),
     {"child#0": ("closed", 1)}, {}, 1),
    ("a cause at a ranked place is credited to it once", (("execution", "live"),),
     {"child#0": ("closed", 1)}, {"execution": 1}, 1),
    ("an imported proxy aligned to the proved critique is not counted beside it",
     (("execution", "live"), ("execution", "aligned")), {"child#0": ("closed", 1)}, {"execution": 1}, 1),
    ("an imported proxy aligned to no difficulty weighs the fallback and invents no task",
     (("execution", "unaligned"),),
     {"child#0": ("closed", 1), "fixture:unaligned": ("interval_unknown", 2)}, {"execution": 2}, 1),
)
# What the order asks of the R5 rules, each on its own private record. The readings are the
# order's own words, written here before the readers are consulted: a child's difficulty is
# judged at the proved end of its own execution and never at its task's, so its work is deferred
# until that end and weighs 3 there without an exit; a live difficulty whose exit is not covered
# is of unknown interval and weighs nothing, and the number 2 is the imported history's alone; a
# session bound to no task is read under no task, by the same rule as any other, and is never
# given a task of its own. The readers hold no rule for these yet: a run names what they give
# instead as owed, and the stage that gives them the rule moves each case whose reading then
# agrees into SCOPE_CASES. `owed` is the line of SCOPE_OWED the case belongs to.
SCOPE_RULE_CASES = (
    {"name": "a child whose execution continues past its task's end", "owed": 0, "status": "resolved",
     "acts": (("child", ENTER, 2), ("root", END, 5)), "ends": (("child", 9),),
     "required": {4: {"child#0": ("open_running", None)}, 6: {"child#0": ("open_running", None)},
                  10: {"child#0": ("never_closed", 3)}}},
    {"name": "a child in diagnosis when its own execution ends without an exit", "owed": 0, "status": "open",
     "acts": (("child", ENTER, 2),), "ends": (("child", 9),),
     "required": {10: {"child#0": ("never_closed", 3)}}},
    {"name": "a live difficulty whose exit is not covered", "owed": 1, "status": "open",
     "acts": (("child", ENTER, 2),), "losses": (("child", "torn_event", 1),),
     "required": {10: {"child#0": ("interval_unknown", None)}}},
    {"name": "a session bound to no task", "owed": 2, "status": "open",
     "acts": (("lost", ENTER, 2), ("lost", LEAVE, 9)), "unbound": ("lost",),
     "required": {10: {"lost#0": ("closed", 1)}}},
)
# Readings the order forbids for a rule case: (the case, the cutoff in minutes, the reading). A
# child's work weighed at its task's end or left weighing nothing at its own, a gap read as
# open, never closed or closed work, a live unknown carrying the imported history's fallback,
# and a session without a task dropped from the reading as though its work were missing.
SCOPE_MASKED = (
    (0, 6, {"child#0": ("never_closed", 3)}),
    (0, 10, {"child#0": ("open_running", None)}),
    (1, 10, {"child#0": ("open_running", None)}),
    (2, 10, {"child#0": ("open_running", None)}),
    (2, 10, {"child#0": ("never_closed", 3)}),
    (2, 10, {"child#0": ("closed", 1)}),
    (2, 10, {"child#0": ("interval_unknown", 2)}),
    (3, 10, {}),
)
# What the readers hold no rule for yet. A run names each as owed until the readers give the
# reading the order requires, and never counts it as coverage: it is live evidence of the
# product's own reading of a real execution, which this run cannot give.
SCOPE_OWED = ("the proved end of a child's own execution: its difficulty is judged by its task's end alone",
              "a live difficulty whose exit is not covered: no rule reads the coverage from the entry to "
              "the first exit",
              "a session bound to no task: its difficulty is in no count")


def _scope_moment(minute: float) -> str:
    return (SCOPE_DAY + timedelta(minutes=minute)).isoformat(timespec="microseconds")


def _scope_record(path: Path, status: str, acts: list, causes: list = (), unbound: "tuple[str, ...]" = (),
                  ends: "tuple[tuple[str, float], ...]" = (), losses: "tuple[tuple[str, str, int], ...]" = ()) -> None:
    """A private record of one task and of the sessions that acted in it. Each act is (the
    session, what its command did, the minute from the record's first day); a session named in
    `unbound` acts with no task binding. Each cause enters the record as SCOPE_CAUSE_CASES
    describes, through the writer the product uses for a cause of that kind. A session of `ends`
    has its execution proved ended at its minute: the record holds the row the product's own
    writer builds for a session's end. A loss of `losses` enters the record through the product's
    writer for it."""
    from lib.telemetry import cause, importer, store, sync, tables

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(path)
    try:
        _task(conn, *SCOPE_KEY, status=status)
        for session, fields, minute in acts:
            if session not in unbound:
                _bind_session(conn, session, SCOPE_KEY)
            _event(conn, session, fields, moment=_scope_moment(minute))
        for session, minute in ends:
            # The row the product's own writer builds for a session's end, in the record the
            # product's own reader of it searches.
            row = sync._own_event(sync.TRIGGER_START, {"kind": "session_end", "session": session},
                                  SCOPE_DAY + timedelta(minutes=minute))
            conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (row["event_id"], row["session_id"], row["kind"], row["source_key"], row["provenance"],
                          row["time"], json.dumps(row["fields"])))
        for index, (place, kind) in enumerate(causes):
            versions = [tables.load(table).version for table, _ in cause.VERSION_FIELDS.values()]
            if kind == "live":
                fields = {"difficulty_index": 0, "cause_category": "implementation_defect",
                          "cause_category_table_version": versions[0], "machinery_induced": False,
                          "mechanism": cause.NO_MECHANISM, "mechanism_table_version": versions[1],
                          "functional_place": place, "functional_place_table_version": versions[2],
                          "cause_note": None}
                moment = _scope_moment(3)
                event_id = str(uuid.uuid4())
                conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                             "VALUES (?, 'child', 'critique', 'fixture:critique', 'live', ?, ?)",
                             (event_id, moment, json.dumps(fields)))
                sync._file_causes(conn, "fixture:scope", "child", [(event_id, "critique", moment, fields)])
                continue
            cause_id = f"fixture:{kind}"
            aligned = kind == "aligned"
            conn.execute(importer._FIXTURE_INSERT, (
                cause_id, cause_id, None, "implementation_defect", versions[0], 0, cause.NO_MECHANISM,
                versions[1], place, versions[2], None, "fixture:scope", "fixture:scope", "0" * 64, index, None, None,
                "child" if aligned else None, 0 if aligned else None, None, 1))
        for session, mode, count in losses:
            store.add_loss(conn, session, mode, count)
        conn.commit()
    finally:
        conn.close()


def _scope_read(path: Path, cutoff: float) -> dict:
    """What the product's own readers make of a private record at a cutoff, in minutes from the
    record's first day: what each difficulty weighs, the status read for the task, the places
    ranked with their masses and the number of tasks read."""
    from lib.telemetry import report, store, substrate

    now = SCOPE_DAY + timedelta(minutes=cutoff)
    severity = substrate.load_severity()
    conn = store.open_record_readonly(path)
    try:
        task_events = report.tasks_with_events(conn)
        difficulties = report.difficulties(conn, task_events=task_events)
        result = substrate.compute([task for task, _ in task_events], difficulties, now, SCOPE_ABANDON_DAYS,
                                   severity=severity)
    finally:
        conn.close()
    return {"weighed": {d["difficulty"]: substrate.severity_of(d, result["by_task"].get(d["task"]), now,
                                                             SCOPE_ABANDON_DAYS, severity)
                        for d in difficulties},
            "status": {task["task"]: task["status"] for task, _ in task_events},
            "places": {place: data["mass"] for place, data in result["places"].items()},
            "tasks": len(task_events)}


def _scope_mismatches(name: str, observed: dict, required: dict) -> list:
    """Why a record's readers disagree with the order on one case."""
    if observed == required:
        return []
    return [f"{name}: the readers give {observed}, not {required}"]


def _scope_inputs(path: Path, ends: "tuple[tuple[str, float], ...]", losses: "tuple[tuple[str, str, int], ...]") -> list:
    """Why a private rule case's record does not hold what the product's writers filed, read
    back through the product's own reader of a session's end: a proved end it does not find at
    its minute, and a loss the record does not hold for its session."""
    from lib.telemetry import store, sync

    violations = []
    conn = store.open_record_readonly(path)
    try:
        for session, minute in ends:
            ended = sync.latency_marks(conn, session)[0]
            if ended != SCOPE_DAY + timedelta(minutes=minute):
                violations.append(f"the product finds the end of the execution of {session} at {ended}, "
                                  f"not at minute {minute}")
        for session, mode, count in losses:
            held = conn.execute("SELECT count FROM losses WHERE session_id = ? AND loss_mode = ?",
                                (session, mode)).fetchone()
            if not held or held[0] != count:
                violations.append(f"the record holds {held[0] if held else None} of {mode} for {session}, "
                                  f"not {count}")
    finally:
        conn.close()
    return violations


def reading_gaps(observed: dict, required: dict) -> set:
    """Where a reading of what each difficulty weighs differs from what the order requires, one
    difference named on its own: (difficulty, `dropped`) for one the reading does not hold,
    (difficulty, `extra`) for one the record does not hold, and (difficulty, `case`) or
    (difficulty, `mass`) where the reading differs in that part alone."""
    gaps = set()
    for name in set(observed) | set(required):
        if name not in observed:
            gaps.add((name, "dropped"))
        elif name not in required:
            gaps.add((name, "extra"))
        else:
            observed_case, observed_mass = observed[name]
            wanted_case, wanted_mass = required[name]
            gaps.update({(name, part) for part, same in (("case", observed_case == wanted_case),
                                                         ("mass", observed_mass == wanted_mass)) if not same})
    return gaps


def _gap_lines(observed: dict, required: dict) -> list:
    return sorted(f"{name} is read {observed.get(name)} where the order requires {required.get(name)} ({part})"
                  for name, part in reading_gaps(observed, required))


def scope_validator_refusals(name: str, required: dict, masked: "list[dict]") -> list:
    """Why the validator of what difficulties weigh would not tell the reading the order
    requires from one that differs. It is judged on both decisions on one rule case's required
    reading: that reading is admitted, and then one part of it is altered alone — a difficulty
    dropped from the reading, one the record does not hold, another case, another mass — and each
    reading the order forbids for the case is put in its place; every one must be refused for
    what it alters. The validator reads readings, never records: that it agrees with itself is
    no evidence about the product, whose own readers of these cases are owed."""
    if reading_gaps(required, required):
        return [f"{name}: the validator refuses the reading the order requires"]
    admitted = []
    for difficulty, (case, mass) in sorted(required.items()):
        other_case = "never_closed" if case != "never_closed" else "closed"
        for label, altered, gap in (
                ("a difficulty dropped from the reading", {k: v for k, v in required.items() if k != difficulty},
                 (difficulty, "dropped")),
                ("a difficulty the record does not hold", {**required, "fixture:extra": (case, mass)},
                 ("fixture:extra", "extra")),
                ("another case", {**required, difficulty: (other_case, mass)}, (difficulty, "case")),
                ("another mass", {**required, difficulty: (case, None if mass is not None else 3)},
                 (difficulty, "mass"))):
            if reading_gaps(altered, required) != {gap}:
                admitted.append(f"{name}: {label} of {difficulty} reads as {reading_gaps(altered, required)}, "
                                f"not {gap}")
    for reading in masked:
        if not reading_gaps(reading, required):
            admitted.append(f"{name}: the reading the order forbids, {reading}, is admitted")
    return admitted


def _scope_rules(root: Path) -> "tuple[dict, list, list]":
    """The rule cases of SCOPE_RULE_CASES on their private records: the inputs the product's
    writers filed and its own reader finds, the validator's two decisions on each required
    reading, and what the product's readers give where the order requires otherwise. Returns
    (what the readers gave per case and cutoff, the rejections, the owed readings)."""
    given, rejections = {}, []
    owed_readings = [set() for _ in SCOPE_OWED]
    for index, case in enumerate(SCOPE_RULE_CASES):
        name = case["name"]
        path = root / f"rule-{index}.sqlite"
        _scope_record(path, case["status"], case["acts"], unbound=case.get("unbound", ()), ends=case.get("ends", ()),
                      losses=case.get("losses", ()))
        rejections += [f"{name}: {reason}" for reason in _scope_inputs(path, case.get("ends", ()), case.get("losses", ()))]
        for cutoff, required in sorted(case["required"].items()):
            masked = [reading for case_index, at, reading in SCOPE_MASKED if at == cutoff and case_index == index]
            rejections += scope_validator_refusals(f"{name}, minute {cutoff}", required, masked)
            observed = _scope_read(path, cutoff)["weighed"]
            given[f"{name}, minute {cutoff}"] = observed
            if reading_gaps(observed, required):
                owed_readings[case["owed"]].add(repr(sorted(observed.items())))
    owed = [f"{line}: the readers give {sorted(readings)}" for line, readings in zip(SCOPE_OWED, owed_readings) if readings]
    return given, rejections, owed


def difficulty_scope_positive(spec) -> dict:
    """Each case of the order, read by the product's own readers on its own private record and
    weighed as the order says; the first is its own sentence: the root ends at minute 1 and a
    child enters at 2 and exits at 9, which weighs 1 and never 3. The readers must also leave
    the task as its record holds it: an inactivity that ends a task for this weighing does not
    end the task. The rules the readers hold no rule for yet are checked as the validator alone
    over private inputs: what the readers give there instead is named as owed, never weighed."""
    root = Path(spec.root) / "difficulty-scope"
    violations = []
    for index, (name, status, acts, cutoff, required) in enumerate(SCOPE_CASES):
        path = root / f"case-{index}.sqlite"
        _scope_record(path, status, acts)
        observed = _scope_read(path, cutoff)
        violations += _scope_mismatches(name, observed["weighed"], {k: tuple(v) for k, v in required.items()})
        wanted_status = "RESOLVED" if status == "resolved" else "open"
        if observed["status"].get(SCOPE_KEY) != wanted_status:
            violations.append(f"{name}: the task reads {observed['status'].get(SCOPE_KEY)}, not {wanted_status}")
    first = SCOPE_CASES[0]
    for index, (name, causes, weighed, places, tasks) in enumerate(SCOPE_CAUSE_CASES):
        path = root / f"cause-{index}.sqlite"
        _scope_record(path, first[1], first[2], causes=causes)
        observed = _scope_read(path, first[3])
        violations += _scope_mismatches(f"{name} (weighed)", observed["weighed"], weighed)
        violations += _scope_mismatches(f"{name} (places)", observed["places"], places)
        if observed["tasks"] != tasks:
            violations.append(f"{name}: the readers hold {observed['tasks']} tasks, not {tasks}")
    given, refused, owed = _scope_rules(root)
    violations += refused
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, "owed": owed,
            "cases": len(SCOPE_CASES) + len(SCOPE_CAUSE_CASES), "rules": given}


def difficulty_scope_negative(spec, fault: str) -> dict:
    """`scope-inflated`: the same readers and the same comparison as in the positive mode, over
    the record of the order's own sentence with one act moved. The child's exit is filed at
    minute 70 instead of 9: its difficulty now spans 68 minutes and the readers weigh 3 where
    the order requires 1. The comparison must refuse that weight; a comparison that accepts 3
    lets the fault escape. The record with the act where it was is the control and is weighed 1."""
    if fault != "scope-inflated":
        raise ContractError(f"the difficulty-scope family knows no fault {fault!r}")

    root = Path(spec.root) / "difficulty-scope-fault"
    name, status, acts, cutoff, required = SCOPE_CASES[0]
    control = root / "control.sqlite"
    _scope_record(control, status, acts)
    if _scope_mismatches(name, _scope_read(control, cutoff)["weighed"], {k: tuple(v) for k, v in required.items()}):
        raise ContractError("the control is not weighed as the order requires")
    moved = tuple((session, fields, 70 if fields is LEAVE else minute) for session, fields, minute in acts)
    altered = root / "altered.sqlite"
    _scope_record(altered, status, moved)
    observed = _scope_read(altered, cutoff)
    inflated = {"child#0": ("closed", 3)}
    if observed["weighed"] != inflated:
        return {"rejected": [], "fault": fault,
                "escaped": f"the exit moved to minute 70 is weighed {observed['weighed']}, not {inflated}"}
    return {"rejected": [f"scope-inflated: the child's exit filed at minute 70 weighs {observed['weighed']['child#0']}, "
                         "not the 1 the order requires for minutes 2 to 9"], "fault": fault}


# --- family: fixture identity ----------------------------------------------------------------

# The identity the order pins for the versioned cause fixture: 235 unaligned rows of unknown
# time, 22 explicit overrides of their category's machinery baseline, 118 candidate replans that
# pair with none of the rows. 115 placed rows score 230 at the fallback of 2; at the threshold
# of 28 exactly plan_review, effort_control and verification qualify; the 120 rows without a
# place stay in the counts only. The current report is never forced into this distribution.
FIXTURE_SHA256 = "713d5e49d05a155bbc988c9ac568b71e9a72c0f116e5e2d053388a9af8e8dd6b"
IDENTITY = {"unaligned_rows": 235, "explicit_overrides": 22, "candidate_replans": 118,
           "placed": 115, "placed_score": 230, "fallback": 2, "unplaced_counted_only": 120,
           "mass_at_28": {"plan_review": 102, "effort_control": 40, "verification": 28},
           "mass_below_28": {"mandate_cycle": 24, "dispatch": 20, "order_agreement": 10, "landing": 6}}
THRESHOLD = 28
_PROFILE_ENV = ("AGENTCTL_TELEMETRY_DB", "AGENTCTL_TELEMETRY_SPOOL")


@contextlib.contextmanager
def _private_profile(root: "Path | None"):
    """The product's record and spool inside one private directory for the duration of the
    block, whoever calls the family: a product path that resolves them writes there."""
    if root is None:
        raise ContractError("the family needs the run's private root")
    record = root / "profile" / "telemetry.sqlite"
    record.parent.mkdir(parents=True, exist_ok=True)
    saved = {name: os.environ.get(name) for name in _PROFILE_ENV}
    os.environ["AGENTCTL_TELEMETRY_DB"] = str(record)
    os.environ["AGENTCTL_TELEMETRY_SPOOL"] = str(record.parent / "spool")
    try:
        yield record
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _expected_identity() -> "tuple[dict, list]":
    """(identity, drift): what the fixture files say, read against the versioned category
    baselines and the archived hand counts, and where the fixture itself leaves its identity."""
    here = Path(__file__).resolve().parent
    fixture = here / "fixtures" / "replan_causes_2026_11_03.jsonl"
    raw = fixture.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    with open(here / "tables" / "category_defaults.toml", "rb") as handle:
        baselines = {row["name"]: (row["machinery_induced"], row["place"])
                     for row in tomllib.load(handle)["categories"]}
    hand = json.loads((here / "fixtures" / "replan_causes_2026_11_03.counts.json")
                     .read_text(encoding="utf-8"))
    drift, overrides, mass = [], 0, {}
    counted = {}
    for row in rows:
        machinery, place = baselines[row["category"]]
        agrees = row["machinery_induced"] == machinery
        overrides += bool(row["machinery_override"])
        name = f"{row['category']}:{int(row['machinery_induced'])}"
        counted[name] = counted.get(name, 0) + 1
        if bool(row["machinery_override"]) == agrees:
            drift.append(f"row {row['i']} is marked an override where it "
                         f"{'agrees with' if agrees else 'differs from'} its category baseline")
        wanted = place if row["machinery_induced"] else "none"
        if row["functional_place"] != wanted:
            drift.append(f"row {row['i']} is placed at {row['functional_place']} where its "
                         f"baseline places it at {wanted}")
        if not row["interval_unknown"] or row["interval_minutes"] is not None:
            drift.append(f"row {row['i']} carries a duration")
        if row["alignment"] is not None or row["aligned_category"] is not None:
            drift.append(f"row {row['i']} is paired with a replan")
        if row["replans_found"] != IDENTITY["candidate_replans"]:
            drift.append(f"row {row['i']} names {row['replans_found']} candidate replans")
        if row["machinery_induced"]:
            mass[place] = mass.get(place, 0) + IDENTITY["fallback"]
    for category, counts in hand["categories"].items():
        for flag, count in counts.items():
            name = f"{category}:{int(flag == 'true')}"
            if counted.get(name, 0) != count:
                drift.append(f"the hand count of {name} is {count}, the fixture holds {counted.get(name, 0)}")
    if overrides != IDENTITY["explicit_overrides"]:
        drift.append(f"the fixture marks {overrides} overrides, not {IDENTITY['explicit_overrides']}")
    if hand["total"] != len(rows) or sum(mass.values()) != IDENTITY["placed_score"]:
        drift.append(f"the archived hand counts total {hand['total']} rows scoring {sum(mass.values())}")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != FIXTURE_SHA256:
        drift.append(f"the fixture content is {digest}, not the pinned {FIXTURE_SHA256}")
    identity = {"rows": len(rows), "unknown_time": len(rows), "aligned": 0, "hand_rows": hand["total"],
                "without_place": len(rows) - sum(mass.values()) // IDENTITY["fallback"],
                "placed_score": sum(mass.values()), "mass": mass, "by_category": dict(sorted(counted.items())),
                "ranked_at_28": sorted(place for place, value in mass.items() if value >= THRESHOLD),
                "content": "pinned-by-content"}
    return identity, drift


def _filed(shorten: int = 0) -> dict:
    """The fixture as the product files and reads it back: the importer's own path files the
    rows in the private record, its own check validates them, the report lists each as a
    difficulty of unknown time and the substrate ranks them. `shorten` rows are then lost from
    the private record, as a census silently shortened between filing and reading."""
    from lib.telemetry import importer, report, store, substrate

    importer._import_fixture_causes(importer._Run("fixture:identity", None))
    if shorten:
        conn = store.open_for_merge()
        try:
            for index in range(shorten):
                conn.execute("DELETE FROM causes WHERE fixture_row = ?", (index,))
            conn.commit()
        finally:
            conn.close()
    check = importer.check_fixture_causes(IDENTITY["unaligned_rows"])
    conn = store.open_readonly()
    if conn is None:
        raise ContractError("the private record holds nothing after filing")
    try:
        rows = report.difficulties(conn)
        result = substrate.compute([], rows, datetime.now(timezone.utc), 7.0)
    finally:
        conn.close()
    causes = [row["cause"] for row in rows]
    mass = {place: data["mass"] for place, data in result["places"].items()}
    return {"rows": len(rows), "aligned": sum(1 for row in rows if row["entry_at"] is not None),
            "unknown_time": sum(1 for cause in causes if cause["interval_unknown"]),
            "without_place": result["counts"]["unplaced"],
            "hand_rows": check["count"] if check["ok"] else -1,
            "placed_score": sum(mass.values()), "mass": mass,
            "ranked_at_28": sorted(finding["place"] for finding in substrate.findings(result, THRESHOLD)),
            "content": _content_id(rows),
            "by_category": dict(sorted(_by_category(causes).items()))}


def _by_category(causes: list) -> dict:
    """{category and machinery flag: rows}: the count the archived hand counts are compared with."""
    counted = {}
    for cause in causes:
        name = f"{cause['category']}:{int(bool(cause['machinery_induced']))}"
        counted[name] = counted.get(name, 0) + 1
    return counted


def _content_id(rows: list) -> str:
    """The content the row ids are derived from: each row's id is a function of the fixture's
    digest and the row's index, whichever origin filed the row and whatever order the report
    lists the rows in (a later filing adds its rows after the earlier ones). Every row held is
    the fixture's own row, once, or the record is not read as the fixture's; how many rows the
    record holds is read by the identity's `rows`, not here."""
    names = [row["difficulty"] for row in rows]
    own = {str(uuid.uuid5(uuid.NAMESPACE_URL, f"{FIXTURE_SHA256}:{index}"))
           for index in range(IDENTITY["unaligned_rows"])}
    if names and len(set(names)) == len(names) and set(names) <= own:
        return "pinned-by-content"
    return "not the fixture's own row ids"


def _identity_rejections(observed: dict, expected: dict) -> list:
    """Why the record's census of the fixture is not the fixture's identity."""
    return [f"{name} is {observed.get(name)}, not {value}"
            for name, value in expected.items() if observed.get(name) != value]


def fixture_identity_positive(spec) -> dict:
    """The record's census of the fixture is the fixture's identity: every row filed and
    validated, none paired with a replan, 115 placed rows scoring 230, exactly three places
    ranked at 28, and the 120 rows without a place counted and ranked nowhere."""
    expected, drift = _expected_identity()
    with _private_profile(Path(spec.root) / "fixture-identity"):
        observed = _filed()
    rejections = drift + _identity_rejections(observed, expected)
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None,
            "expected": expected, "observed": observed}


def fixture_identity_negative(spec, fault: str) -> dict:
    """`fixture-drift`: the same read of a private record with one row silently lost after
    filing — the shortened census must be refused."""
    if fault != "fixture-drift":
        raise ContractError(f"the fixture-identity family knows no fault {fault!r}")

    expected, _ = _expected_identity()
    with _private_profile(Path(spec.root) / "fixture-identity-fault"):
        observed = _filed(shorten=1)
    rejected = [f"fixture-drift: {reason}" for reason in _identity_rejections(observed, expected)]
    return {"rejected": rejected, "fault": fault, "observed": observed}


# --- family: authorization chain -------------------------------------------------------------

# The longest a command of Git may take in the private repositories of the fixtures, in seconds.
GIT_LIMIT_S = 60


def _git_env(objects: "Path | None" = None) -> dict:
    """Git's environment in a private repository: nothing of the run's environment that Git reads
    is kept, neither this user's configuration (hooks, signing, templates, trailer rules) and
    keys, nor the repository, index, configuration, namespace and object directories a process
    that started this one may name for its own: each command acts on the private repository
    alone. No replacement ref stands in for a commit and no graft file is read, so the history
    is read as it is. With `objects`, a private object directory, Git writes the objects it
    computes there and reads the repository's own through an alternate: nothing is added to
    the repository under reading."""
    env = {name: value for name, value in os.environ.items()
           if not name.startswith("GIT_") and name != "SSH_AUTH_SOCK"}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_GRAFT_FILE": os.devnull,
                "GIT_AUTHOR_NAME": "fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"})
    if objects is not None:
        objects.mkdir(parents=True, exist_ok=True)
        env["GIT_OBJECT_DIRECTORY"] = str(objects)
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects.parent / "repo" / ".git" / "objects")
    return env


def _run(words: list, env: dict, text: bool = False, input: "str | None" = None) -> subprocess.CompletedProcess:
    """One command of Git run to its end under the environment `env`, reading `input` if there
    is one: a command that cannot be run or does not end within `GIT_LIMIT_S` seconds is a defect
    of the input, never waited for."""
    try:
        return subprocess.run(["git", *words], capture_output=True, env=env, timeout=GIT_LIMIT_S, text=text,
                               input=input)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ContractError(f"git {' '.join(words)} could not finish: {type(error).__name__}") from error


def _git(repo: Path, *args: str, dates: "tuple[str, str] | None" = None,
         objects: "Path | None" = None) -> str:
    """Git's output in a private repository, as text without its surrounding whitespace.
    A command that fails, cannot be run or does not end in time is a defect of the input: the
    first names Git's own reason."""
    env = _git_env(objects)
    if dates:
        env["GIT_AUTHOR_DATE"], env["GIT_COMMITTER_DATE"] = dates
    done = _run(["-C", str(repo), *args], env, text=True)
    if done.returncode != 0:
        raise ContractError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def _ancestor(repo: Path, earlier: str, later: str, objects: "Path | None" = None) -> bool:
    """Whether `earlier` is `later` or one of its ancestors, in a complete walk."""
    words = ["merge-base", "--is-ancestor", earlier, later]
    done = _run(["-C", str(repo), *words], _git_env(objects))
    if done.returncode not in (0, 1):
        raise ContractError(f"git merge-base --is-ancestor {earlier} {later} failed: "
                            f"{done.stderr.decode().strip()}")
    return done.returncode == 0


def _git_bytes(repo: Path, *args: str) -> bytes:
    """Git's output in a private repository, byte for byte (a walk of the messages)."""
    done = _run(["-C", str(repo), *args], _git_env())
    if done.returncode != 0:
        raise ContractError(f"git {' '.join(args)} failed: {done.stderr.decode().strip()}")
    return done.stdout


# A path no repository can be at: under the null device. Named to Git as its repository, it
# keeps a command that needs none from finding the repository of the directory the process
# started in and reading its configuration.
NO_REPOSITORY = os.path.join(os.devnull, "repository")


def parsed_trailers(message: str) -> "list[tuple[str, str]]":
    """`[(key, value)]`: the trailers of one commit message as Git itself tells the trailer
    block from the rest of the message. A line that looks like a trailer but stands before a
    paragraph that follows is no trailer. The parse runs outside any repository and without
    this user's Git configuration, which could add or rewrite keys: neither the repository of
    the directory the process started in nor any other tells it what a trailer is."""
    command = ("interpret-trailers", "--parse")
    done = _run(list(command), _git_env() | {"GIT_DIR": NO_REPOSITORY}, text=True, input=message)
    if done.returncode != 0:
        raise ContractError(f"git {' '.join(command)} failed: {done.stderr.strip()}")
    return [(key, value.strip()) for key, sep, value in (line.partition(": ") for line in done.stdout.splitlines())
            if sep]


def task_trailer(message: str) -> "str | None":
    """The value of the Task trailer of one commit message, or None when the message carries
    no Task trailer, an empty one or more than one."""
    values = [value for key, value in parsed_trailers(message) if key == "Task"]
    return values[0] if len(values) == 1 and values[0] else None


def walked_trailers(repo: Path, base: str, head: str = "HEAD") -> "dict[str, str | None]":
    """{full commit: the value of its Task trailer, or None} for every commit of `base..head`,
    in a complete walk: every parent is traversed, with no replacement and no path filter, so
    a commit that only a merge's second parent reaches is listed beside the merge. This is
    the read the acceptance CLI's deliveries check makes of a branch and of each recorded
    delivery, whose head `head` names. A repository that is shallow, a base it does not
    hold and a base that is no object name are defects of the input: each is refused and
    none is read as a clean history."""
    if not re.fullmatch(r"[0-9a-f]{4,40}", base):
        raise ContractError(f"the base {base!r} is no object name")
    if _git(repo, "rev-parse", "--is-shallow-repository") != "false":
        raise ContractError("the repository is shallow: the history between the commits is not complete")
    held = _run(["-C", str(repo), "cat-file", "-e", f"{base}^{{commit}}"], _git_env())
    if held.returncode != 0:
        raise ContractError(f"the repository does not hold the base {base}")
    walked = {}
    # Each record is the commit's full id, its message and a zero byte no message can hold.
    for record in _git_bytes(repo, "log", "--format=%H%x01%B%x00", f"{base}..{head}").split(b"\x00"):
        record = record.lstrip(b"\n")
        if record:
            commit, message = record.split(b"\x01", 1)
            walked[commit.decode()] = task_trailer(message.decode())
    return walked


def chain_refusals(walked: dict, recorded: "dict | None" = None, agreed: tuple = ()) -> list:
    """Why the commits a delivery would land are not authorized. Every commit of the walk
    outside `agreed` — the cases the customer agreed to by full id, and no other — must carry
    one non-empty Task trailer. `recorded`, the per-commit results a delivery recorded, must
    name the walked commits exactly: a commit without a result and a result without a commit
    are each refused on their own."""
    refusals = []
    if recorded is not None:
        missing = sorted(set(walked) - set(recorded))
        extra = sorted(set(recorded) - set(walked))
        if missing:
            refusals.append(f"{len(missing)} walked commit(s) have no recorded result: "
                            f"{[commit[:12] for commit in missing]}")
        if extra:
            refusals.append(f"{len(extra)} recorded result(s) name no walked commit: "
                            f"{[commit[:12] for commit in extra]}")
    refusals.extend(f"{commit[:12]} carries no Task trailer"
                    for commit in sorted(walked) if commit not in agreed and not walked[commit])
    return refusals


# How the side delivery and the merge of the fixture carry their Task trailer.
SIDE_MESSAGES = {
    "trailered": "Side\n\nTask: fixture\n",
    "missing": "Side\n",
    "empty": "Side\n\nTask:   \n",
    "outside": "Side\n\nTask: fixture\n\nA paragraph follows the Task line, which is no trailer then.\n"}
MERGE_MESSAGES = {"trailered": "Merge\n\nTask: fixture\n", "missing": "Merge\n"}
CHAIN_DAY = "2026-12-0{}T00:00:00 +0000"


def _chain_fixture(root: Path, side: str = "trailered", merge: str = "trailered") -> "tuple[Path, str, str]":
    """A private repository: BASE, a delivery on the first parent that carries its Task
    trailer, a side delivery that only the merge's second parent reaches, and the merge. The
    two deliveries and the merge say what their messages say (`SIDE_MESSAGES`, `MERGE_MESSAGES`).
    Returns (the repository, BASE, the side delivery's full id)."""
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "BASE", dates=(CHAIN_DAY.format(1),) * 2)
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "delivery.txt").write_text("delivery\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "Delivery\n\nTask: fixture\n", dates=(CHAIN_DAY.format(2),) * 2)
    trunk = _git(repo, "branch", "--show-current")
    _git(repo, "checkout", "-q", "-b", "side", base)
    (repo / "side.txt").write_text("side\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", SIDE_MESSAGES[side], dates=(CHAIN_DAY.format(3),) * 2)
    side_delivery = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", trunk)
    _git(repo, "merge", "--no-ff", "-m", MERGE_MESSAGES[merge], "side")
    return repo, base, side_delivery


def authorization_chain_positive(spec) -> dict:
    """A delivery chain the walk admits: the first-parent delivery, a side delivery that only
    the merge's second parent reaches, and the merge itself, each carrying its own Task
    trailer; the walk is the exact set `git rev-list BASE..HEAD` names; and per-commit results
    naming exactly the walked commits are admitted, while no Task trailer is excused. `excused`
    counts the commits the agreement excuses in this walk and `agreed` the historical
    deliveries it covers: the first is 0 here, the second is not."""
    repo, base, side = _chain_fixture(Path(spec.root) / "authorization-chain")
    walked = walked_trailers(repo, base)
    listed = _git(repo, "rev-list", f"{base}..HEAD").split()
    first_parent = _git(repo, "rev-list", "--first-parent", f"{base}..HEAD").split()
    rejections = chain_refusals(walked) + chain_refusals(walked, recorded=walked)
    if sorted(walked) != sorted(listed):
        rejections.append(f"the walk holds {len(walked)} commit(s) and rev-list names {len(listed)}")
    if side not in walked or side in first_parent:
        rejections.append("the fixture's side delivery is not reached by the second parent alone")
    # The agreement covers three historical deliveries by full id; what it excuses in this
    # walk is only a commit the walk holds, and a private fixture holds none of them.
    excused = sorted(set(VERIFIED_K1) & set(walked))
    if excused:
        rejections.append("a private fixture holds one of the verified historical deliveries")
    modes = {"commits": len(walked), "trailed": sum(1 for trailer in walked.values() if trailer),
             "second_parent_only": 1, "excused": len(excused), "agreed": len(VERIFIED_K1)}
    # The three pinned merges, each read as its pin says in a private repository and each part
    # of the reading, of the pin and of the agreement varied alone; and the proofs that open
    # ongoing operation, the valid chain first and each variation after it.
    rejections += merge_pin_refusals(Path(spec.root) / "authorization-chain-pins")
    rejections += operation_chain_refusals()
    modes.update(pins=len(HISTORICAL_MERGES), operation=len(PROOF_ORDER))
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, **modes}


def authorization_chain_negative(spec, fault: str) -> dict:
    """`missing-task-trailer`: the same walk over private chains that each lack one Task
    trailer in one place, and over per-commit results that do not name the whole walk. A side
    delivery without a trailer under a merge with a valid one, a merge without one, an empty
    one and a Task line outside the trailer block must each be refused for its own commit; a
    partial result set, a result naming an unknown commit and an agreement that excuses no
    fourth commit must be refused as well. A chain or a result set that is admitted lets the
    fault escape.
    `altered-merge`: a merge edited by hand after the merge, though its pin names the tree it
    has, is refused because that tree is not the automatic merge of its parents; the same
    reading of the automatic merge is the control and must be admitted.
    `scope-replay`: the pilot's approval used again as the operating authorization, and one
    replayed from another scope, are each refused; the valid chain is the control."""
    rejected, escaped = [], None
    if fault == "altered-merge":
        root = Path(spec.root) / "authorization-chain-altered"
        wanted = "a private merge: its tree is not the automatic merge of its parents"
        readings = []
        for edited in (False, True):
            case = root / ("edited" if edited else "automatic")
            model = _merge_model(case, hand_edited=edited)
            delivery = (model["base"], model["head"])
            reading = merge_reading(case, model["merge"])
            pin = ("a private merge", model["merge"], (model["first"], model["second"]), reading["tree"],
                   delivery, reading["receipt"])
            readings.append(merge_refusals(reading, pin, (model["merge"],)))
        if readings[0]:
            escaped = f"the control, the automatic merge, is refused: {readings[0][0]}"
        elif readings[1] == [wanted]:
            rejected.append(f"altered-merge: {wanted}")
        else:
            escaped = f"a merge edited by hand gives {readings[1]}, not [{wanted!r}]"
        return {"rejected": rejected, "fault": fault, "escaped": escaped}
    if fault == "scope-replay":
        # Each faulty chain is the valid chain with its authorization changed in one respect, so
        # that the refusal read is the rule the fault names; a chain that holds the changed
        # proof alone is refused for the proofs it lacks before the authorization is read.
        def with_authority(change: dict) -> list:
            return [{**proof, **change} if proof["kind"] == "operation_authorization" else proof
                    for proof in OPERATING_PROOFS]

        reused = with_authority({"id": OPERATING_PROOFS[0]["id"]})
        replayed = with_authority({"scope": "fixture:another-profile"})
        wanted = ("operation_authorization: it is the pilot's approval used again",
                  f"operation_authorization: it authorizes fixture:another-profile at {OPERATING_VERSION}, "
                  f"not the operating {OPERATION['scope']} at {OPERATING_VERSION}")
        if operation_refusals(OPERATING_PROOFS):
            escaped = f"the control, the valid chain, is refused: {operation_refusals(OPERATING_PROOFS)[0]}"
        else:
            for name, proofs, line in (("the pilot's approval used again", reused, wanted[0]),
                                      ("an authorization replayed from another scope", replayed, wanted[1])):
                if line in operation_refusals(proofs):
                    rejected.append(f"scope-replay: {name}: {line}")
            if len(rejected) != 2:
                escaped = "an authorization used again or replayed from another scope is admitted"
        return {"rejected": rejected, "fault": fault, "escaped": escaped}
    if fault != "missing-task-trailer":
        raise ContractError(f"the authorization-chain family knows no fault {fault!r}")

    root = Path(spec.root) / "authorization-chain-fault"
    cases = (("a side delivery without a Task trailer under a merge with a valid one", "missing", "trailered", "side"),
             ("a merge without a Task trailer", "trailered", "missing", "merge"),
             ("an empty Task trailer", "empty", "trailered", "side"),
             ("a Task line outside the trailer block", "outside", "trailered", "side"))
    for index, (name, side_kind, merge_kind, unlabelled) in enumerate(cases):
        repo, base, side = _chain_fixture(root / f"case-{index}", side_kind, merge_kind)
        walked = walked_trailers(repo, base)
        merge = _git(repo, "rev-parse", "HEAD")
        # The commit that lacks its trailer, and the other one an agreement could excuse instead.
        bare, other = (side, merge) if unlabelled == "side" else (merge, side)
        refusal = f"{bare[:12]} carries no Task trailer"
        strangers = {**walked, "0" * 40: None}
        without = {commit: trailer for commit, trailer in walked.items() if commit != bare}
        reads = (("its walk", chain_refusals(walked), [refusal]),
                 ("the three verified exceptions", chain_refusals(walked, agreed=VERIFIED_K1), [refusal]),
                 ("a one-case agreement", chain_refusals(walked, agreed=(other,)), [refusal]),
                 ("per-commit results without the untrailed commit's",
                  chain_refusals(walked, recorded=without)[:1],
                  [f"1 walked commit(s) have no recorded result: ['{bare[:12]}']"]),
                 ("per-commit results naming no walked commit",
                  chain_refusals(walked, recorded=strangers)[:1],
                  ["1 recorded result(s) name no walked commit: ['000000000000']"]))
        admitted = [f"{label} gave {refusals}, not {wanted}" for label, refusals, wanted in reads
                    if refusals != wanted]
        if admitted:
            escaped = escaped or f"{name}: {admitted[0]}"
        else:
            rejected.append(f"missing-task-trailer: {name}: {refusal}")
    return {"rejected": rejected, "fault": fault, "escaped": escaped}


# --- the pinned merges and the chain that opens ongoing operation ----------------------------

# The three automatic merges the order pins by full id: (the delivery, the merge commit, its
# parents in order, its tree, the range of the delivery it belongs to, the SHA256 of the task
# receipt). They are also the agreement's three historical Task-trailer exceptions; the
# agreement before this one covered the first alone.
HISTORICAL_MERGES = (
    ("PR 11 correction, stage 28", "07b8ade729c03ed2d80145e8b3920700324af602",
     ("4a91536f9c18dee2b29900ec2d808b62910b6bce", "74758b25eaec4747161ec5f79417733d7c9de689"),
     "a7d5f05a26e337f4972227fb93cd31f4fc52c447",
     ("74758b25eaec4747161ec5f79417733d7c9de689", "07b8ade729c03ed2d80145e8b3920700324af602"),
     "3cd81ec0200ee64a97a11f3b43ed632dd3e49bea375415db9a7da0282a8bb7c6"),
    ("PR 14, the first side merge, stage 39", "4febe7ad20c4551bef2e12492c761a18f14e7454",
     ("b85a466511cc0459e07e894a695b4ab62fd5ae57", "55245b0301e2fb83667abce9153433e63e636463"),
     "de5255eeebb586d91d6f0b1104224369564d0d62",
     ("55245b0301e2fb83667abce9153433e63e636463", "32ad9bd40b484600f9bfd1c6ced05ad66079ff4a"),
     "2d11ce4cfad85ca03e42fd1386a3769f9606f0a5e5c3fc1ad6cf51f87effbb04"),
    ("PR 14, the second side merge, stage 39", "b85a466511cc0459e07e894a695b4ab62fd5ae57",
     ("fec91759a8cdd9bc0ebe0864c3a9c383c81fb017", "34ae4d9b0b846db532d08959ca301550278e9b8e"),
     "50d3732179c435b8b55678373d562d4652edd4f6",
     ("55245b0301e2fb83667abce9153433e63e636463", "32ad9bd40b484600f9bfd1c6ced05ad66079ff4a"),
     "2d11ce4cfad85ca03e42fd1386a3769f9606f0a5e5c3fc1ad6cf51f87effbb04"),
)

# The distinct proofs ongoing automatic operation rests on, checked in this order against
# their own source records: the customer's explicit approval of the pilot; a successful load
# check of the same build on the same evidence; a later explicit authorization of the exact
# ongoing scope and version; and, for a scope broader than the pilot's, a safety proof of its
# own. An agreement to the order or to its plan is no operating authority.
PROOF_ORDER = ("pilot_approval", "load_check", "operation_authorization", "safety_proof")
OPERATING_VERSION = "fixture:version-1"


def _merge_model(root: Path, joined: bool = False, hand_edited: bool = False, mark: str = "") -> dict:
    """A private repository shaped like one pinned merge, with the private files a reading of
    it needs. ROOT is the commit the trunk line and the delivery line part from. BASE, on the
    trunk line, is the base of the delivery. FIRST on the delivery line, the merge and — when
    `joined` — the side delivery SECOND and the later merge of the delivery line each carry
    their Task trailer. As in none of the three pinned merges, the base of the delivery is no
    ancestor of the merge's first parent. Without `joined` the merge takes the base in as its
    own second parent, as the first two pinned merges do; with it the merge takes the side
    delivery as its second parent and a later merge takes the base in above it, as the third
    does. ALONE, on a
    line nothing merges, lies outside the delivery. The merge is the automatic merge of its
    parents unless `hand_edited`: then it also carries a change neither parent holds. `mark`
    is written into BASE, so models built for different merges hold different commits. The task
    receipt names the delivery's range and the hook's record names the merge it checked.
    Returns the full ids and the receipt's SHA256."""
    root.mkdir(parents=True, exist_ok=True)
    repo = root / "repo"
    repo.mkdir()

    def commit(message: str, day: int) -> str:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", message, dates=(CHAIN_DAY.format(day),) * 2)
        return _git(repo, "rev-parse", "HEAD")

    _git(repo, "init", "-q")
    (repo / "root.txt").write_text("root\n")
    root_commit = commit("ROOT", 1)
    (repo / "base.txt").write_text(f"base {mark}\n")
    base = commit("BASE", 2)
    _git(repo, "checkout", "-q", "-b", "delivery", root_commit)
    (repo / "first.txt").write_text("first\n")
    first = commit("First\n\nTask: fixture\n", 3)
    second = base
    if joined:
        _git(repo, "checkout", "-q", "-b", "side", root_commit)
        (repo / "second.txt").write_text("second\n")
        second = commit("Second\n\nTask: fixture\n", 4)
        _git(repo, "checkout", "-q", "delivery")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge\n\nTask: fixture\n", second)
    if hand_edited:
        (repo / "hand.txt").write_text("neither parent holds this line\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--amend", "--no-edit", dates=(CHAIN_DAY.format(5),) * 2)
    merge = _git(repo, "rev-parse", "HEAD")
    head = merge
    if joined:
        _git(repo, "merge", "-q", "--no-ff", "-m", "Join\n\nTask: fixture\n", base)
        head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "core")
    _git(repo, "checkout", "-q", "-b", "alone", root_commit)
    (repo / "alone.txt").write_text("alone\n")
    alone = commit("Alone\n\nTask: fixture\n", 6)
    receipt = json.dumps({"base": base, "head": head, "landed_at": "2026-12-04T00:00:00Z"},
                        sort_keys=True)
    (root / "receipt.json").write_text(receipt)
    (root / "hook-checks").write_text(f"{merge}\n")
    return {"base": base, "root": root_commit, "first": first, "second": second, "merge": merge,
            "head": head, "alone": alone, "receipt": hashlib.sha256(receipt.encode()).hexdigest()}


_HEX = re.compile(r"[0-9a-f]{40}")


def _held_commit(repo: Path, value: str, objects: "Path | None") -> bool:
    """Whether the repository holds `value` as a commit of its own: an annotated tag that
    points at one is another object, as far as a full id names it."""
    try:
        return _git(repo, "cat-file", "-t", value, objects=objects) == "commit"
    except ContractError:
        return False


def _receipt_delivery(root: Path) -> "tuple[str, str] | None":
    """The base and the head of the delivery as the task receipt under `root` names them, or
    None when it names no pair of full commit ids the repository holds."""
    try:
        receipt = json.loads((root / "receipt.json").read_text())
        base, head = receipt["base"], receipt["head"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(value, str) and _HEX.fullmatch(value) for value in (base, head)):
        return None
    repo, objects = root / "repo", root / "objects"
    held = all(_held_commit(repo, value, objects) for value in (base, head))
    return (base, head) if held else None


def merge_reading(root: Path, commit: str) -> dict:
    """What the private repository under `root` says of one merge `commit`: the full id, the
    parents in order, the tree and the tree Git computes for the automatic merge of those
    parents; the base and the head of the delivery as the task receipt under `root` names
    them (None when it names no pair of commits the repository holds), whether that pair is a
    range at all and whether the commit lies in it, as `git rev-list BASE..HEAD` holds it:
    reachable from the head and from the base not. Whether the base is an ancestor of the
    commit is no part of it — a merge may take the base in as its own second parent. Whether
    the commit lies on the `core` branch, the SHA256 of the task receipt and whether the hook's
    record names it. The tree Git computes is written apart from the repository's objects."""
    repo, objects = root / "repo", root / "objects"
    full = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}", objects=objects)
    parents = _git(repo, "show", "-s", "--format=%P", full, objects=objects).split()
    if len(parents) != 2:
        raise ContractError(f"{full[:12]} is no merge: it has {len(parents)} parent(s)")
    tree = _git(repo, "show", "-s", "--format=%T", full, objects=objects)
    automatic = _git(repo, "merge-tree", "--write-tree", *parents, objects=objects).split("\n")[0]
    receipt = root / "receipt.json"
    delivery = _receipt_delivery(root)
    is_range = delivery is not None and _ancestor(repo, delivery[0], delivery[1], objects)
    in_range = (is_range and _ancestor(repo, full, delivery[1], objects)
                and not _ancestor(repo, full, delivery[0], objects))
    return {"commit": full, "parents": parents, "tree": tree, "automatic": automatic,
            "delivery": delivery, "is_range": is_range, "in_range": in_range,
            "in_core": _ancestor(repo, full, "core", objects),
            "receipt": hashlib.sha256(receipt.read_bytes()).hexdigest() if receipt.exists() else None,
            "hook_check": full in (root / "hook-checks").read_text().split()}


def merge_refusals(reading: dict, pin: tuple, agreed: tuple) -> list:
    """Why a merge read from a repository is not one of the deliveries the agreement admits.
    The reading must be the pinned merge in every part the order names — its identity, each
    parent in order, its tree, which is the automatic merge of its parents, the delivery of
    its pin, which the task receipt read with it names, its task receipt, the Core record
    holding it and the hook's check of it — and the agreement must name it by full id. A part
    that differs is refused for that part alone."""
    name, commit, parents, tree, delivery, receipt = pin
    refusals = []
    if reading["commit"] != commit:
        refusals.append(f"{name}: the repository names {reading['commit'][:12]}, not the pinned {commit[:12]}")
    if reading["parents"] != list(parents):
        order = " in the other order" if sorted(reading["parents"]) == sorted(parents) else ""
        refusals.append(f"{name}: its parents are {[p[:12] for p in reading['parents']]}{order}, "
                        f"not {[p[:12] for p in parents]}")
    if reading["tree"] != tree:
        refusals.append(f"{name}: its tree is {reading['tree'][:12]}, not the pinned {tree[:12]}")
    if reading["automatic"] != reading["tree"]:
        refusals.append(f"{name}: its tree is not the automatic merge of its parents")
    if reading["delivery"] is None:
        refusals.append(f"{name}: the task receipt names no delivery of two commits the repository holds")
    elif reading["delivery"] != delivery:
        named = reading["delivery"]
        refusals.append(f"{name}: the task receipt names the delivery {named[0][:12]}..{named[1][:12]}, "
                        f"not the pinned {delivery[0][:12]}..{delivery[1][:12]}")
    # Whether the pair is a range and the commit lies in it is judged of the pair the receipt
    # names, and the refusal names that pair; a receipt that names none is not judged.
    named = reading["delivery"]
    if named is not None:
        if not reading["is_range"]:
            refusals.append(f"{name}: the delivery {named[0][:12]}..{named[1][:12]} is no range: "
                            "its base is no ancestor of its head")
        elif not reading["in_range"]:
            refusals.append(f"{name}: the commit lies outside the delivery {named[0][:12]}..{named[1][:12]}")
    if reading["receipt"] != receipt:
        refusals.append(f"{name}: the task receipt hashes to {reading['receipt']}, not the pinned {receipt}")
    if not reading["in_core"]:
        refusals.append(f"{name}: the Core record does not hold the commit")
    if not reading["hook_check"]:
        refusals.append(f"{name}: the hook's check of the merge is missing")
    if commit not in agreed:
        refusals.append(f"{name}: the commit is outside the agreed exceptions")
    return refusals


def _merge_pins(root: Path) -> "list[tuple[Path, dict, dict, tuple]]":
    """(the model's root, its ids, what its merge reads as, the pin describing it exactly), one
    private model per pinned merge."""
    pins = []
    for name, _, pinned_parents, _, pinned_delivery, _ in HISTORICAL_MERGES:
        # The model has the pinned merge's own shape: when the base of its delivery is one of
        # its parents the merge took the base in itself, otherwise a later merge did.
        joined = pinned_delivery[0] not in pinned_parents
        case = root / f"merge-{len(pins)}"
        model = _merge_model(case, joined=joined, mark=name)
        delivery = (model["base"], model["head"])
        reading = merge_reading(case, model["merge"])
        pin = (name, model["merge"], (model["first"], model["second"]), reading["tree"], delivery,
               reading["receipt"])
        pins.append((case, model, reading, pin))
    return pins


def _other_reading(case: Path, commit: str, base: str, head: str) -> dict:
    """The merge `commit` of the model under `case`, read while its task receipt names the
    delivery `base`..`head` instead of the one the model was built with. The built receipt is
    back in its place when the reading is done."""
    path = case / "receipt.json"
    built = path.read_bytes()
    path.write_text(json.dumps({"base": base, "head": head, "landed_at": "2026-12-04T00:00:00Z"},
                               sort_keys=True))
    try:
        return merge_reading(case, commit)
    finally:
        path.write_bytes(built)


def merge_pin_refusals(root: Path) -> list:
    """Why the reading of a pinned merge, or the agreement on it, would not be refused when it
    differs in one part. Each model's merge has the shape of its pinned merge — the base of
    the delivery is the merge's second parent or joined above it — and is read exactly as its
    pin says and admitted. Then one part of the pin, of the reading or of the agreement is
    varied alone, and each
    variation must be refused for that part alone: a parent, the order of the parents, the
    pinned tree, the automatic tree, the delivery, the receipt, the commit's identity, the
    consent and the hook's check. The receipt the merge was read with is replaced by one that
    names a pair that is no range, one the head of which does not hold the merge and one the
    base of which already holds it. A merge edited by hand is refused though its pin names
    its tree, and a fourth merge that no agreement names is refused for the agreement alone.
    The agreement before this one, which covered its first merge alone, admits that model
    and refuses the other two."""
    pins = _merge_pins(root)
    agreed = tuple(pin[1] for _, _, _, pin in pins)
    admitted = []
    for _, _, reading, pin in pins:
        admitted += merge_refusals(reading, pin, agreed)
    name, commit, parents, tree, delivery, receipt = pins[0][3]
    _, model, reading, _ = pins[0]

    def varied(label: str, *, pin_change: dict = {}, reading_change: dict = {}, consent: tuple = agreed,
               reading_value: "dict | None" = None, saying: str = "") -> list:
        altered_pin = (name, pin_change.get("commit", commit), pin_change.get("parents", parents),
                       pin_change.get("tree", tree), pin_change.get("delivery", delivery),
                       pin_change.get("receipt", receipt))
        refusals = merge_refusals({**reading, **reading_change} if reading_value is None else reading_value,
                                  altered_pin, consent)
        return ([] if len(refusals) == 1 and saying in refusals[0]
                else [f"{label}: {len(refusals)} refusal(s) where one is needed: {refusals}"])

    for case, model, reading, pin in pins:
        name, commit, parents, tree, delivery, receipt = pin
        for label, arguments in (
                ("the delivery", {"pin_change": {"delivery": (model["first"], delivery[1])},
                                  "saying": "the task receipt names the delivery"}),
                ("the first parent", {"pin_change": {"parents": (delivery[0], parents[1])}}),
                ("the second parent", {"pin_change": {"parents": (parents[0], delivery[1])}}),
                ("the order of the parents", {"pin_change": {"parents": parents[::-1]}}),
                ("the pinned tree", {"pin_change": {"tree": "0" * 40}}),
                ("the automatic tree", {"reading_change": {"automatic": "0" * 40}}),
                ("the receipt", {"pin_change": {"receipt": "0" * 64}}),
                ("the commit's identity", {"pin_change": {"commit": model["first"]},
                                          "consent": agreed + (model["first"],)}),
                ("the consent", {"consent": ()}),
                ("the hook's check", {"reading_change": {"hook_check": False}})):
            admitted += varied(f"{name}: {label}", **arguments)
        # A pin that names another pair of the repository which holds the merge as well
        # differs from the receipt the merge was read with alone. A receipt that names another
        # pair is read as it is, and the pin is made to agree with it, so the pair of the
        # delivery is the only part that differs.
        for label, said, base, head in (
                ("a delivery that is no range", "is no range", model["alone"], model["head"]),
                ("a delivery whose head does not hold the merge", "lies outside the delivery",
                 model["root"], model["first"]),
                ("a delivery whose base already holds the merge", "lies outside the delivery",
                 model["merge"], model["head"])):
            other = _other_reading(case, commit, base, head)
            admitted += varied(f"{name}: {label}", reading_value=other,
                               pin_change={"delivery": (base, head), "receipt": other["receipt"]},
                               saying=said)
    for label, edited, mark in (("a merge edited by hand", True, "edited"), ("a fourth merge", False, "fourth")):
        case = root / ("merge-edited" if edited else "merge-fourth")
        extra = _merge_model(case, hand_edited=edited, mark=mark)
        extra_delivery = (extra["base"], extra["head"])
        extra_reading = merge_reading(case, extra["merge"])
        extra_pin = (name, extra["merge"], (extra["first"], extra["second"]), extra_reading["tree"],
                     extra_delivery, extra_reading["receipt"])
        wanted = ("its tree is not the automatic merge of its parents" if edited
                  else "the commit is outside the agreed exceptions")
        # The merge edited by hand is consented to, so its tree is the only part that differs;
        # the fourth merge is whole but was never agreed.
        refusals = merge_refusals(extra_reading, extra_pin, agreed + (extra["merge"],) if edited else agreed)
        if refusals != [f"{name}: {wanted}"]:
            admitted.append(f"{label} gives {refusals}, not [{name}: {wanted}]")
    for index, (_, _, later, pin) in enumerate(pins[1:], start=1):
        refusals = merge_refusals(later, pin, agreed[:1])
        if len(refusals) != 1 or "outside the agreed exceptions" not in refusals[0]:
            admitted.append(f"the one-merge agreement gives {refusals} for the merge {index + 1}")
    return admitted


# An ongoing operation and the three proofs that open it. Each proof carries its kind, its own
# id, who issued it and when it was issued; an approval or an authorization names the scope
# it opens; the load check names its outcome, the build and the evidence it checked.
OPERATION = {"scope": "fixture:profile", "version": OPERATING_VERSION, "build": "fixture:build-1",
             "evidence": "fixture:evidence-1", "pilot_scope": "fixture:pilot", "broader": False,
             "collection_started_at": "2026-12-10T00:00:00Z", "activation_at": "2026-12-20T00:00:00Z"}
OPERATING_PROOFS = (
    {"kind": "pilot_approval", "id": "fixture:approval-1", "scope": "fixture:pilot", "issuer": "customer",
     "at": "2026-12-09T00:00:00Z"},
    {"kind": "load_check", "id": "fixture:check-1", "outcome": "success", "build": "fixture:build-1",
     "evidence": "fixture:evidence-1", "at": "2026-12-12T00:00:00Z"},
    {"kind": "operation_authorization", "id": "fixture:authority-1", "scope": "fixture:profile",
     "version": OPERATING_VERSION, "issuer": "customer", "at": "2026-12-15T00:00:00Z"})


def operation_refusals(proofs: list, operation: dict = OPERATION) -> list:
    """Why the proofs a chain holds do not open the ongoing automatic operation that
    `operation` describes. Each proof of PROOF_ORDER is read once and in that order: the
    approval of the pilot before the pilot's collection began; a successful load check of the
    operating build on the operating evidence; an authorization of the operating scope and
    version issued later than both, by the customer, before activation and not by using the
    pilot's approval again; and a safety proof of its own when the scope is broader than the
    pilot's. An agreement to the order or to its plan is refused as operating authority."""
    refusals = []
    found = {kind: [proof for proof in proofs if proof["kind"] == kind] for kind in PROOF_ORDER}
    for kind in ("order_agreement", "plan_approval"):
        if any(proof["kind"] == kind for proof in proofs):
            refusals.append(f"{kind}: it is no operating authority")
    for kind in PROOF_ORDER:
        if len(found[kind]) != 1 and (kind != "safety_proof" or operation["broader"]):
            refusals.append(f"{kind}: {len(found[kind])} proof(s) where one is needed")
    if any(len(found[kind]) != 1 for kind in PROOF_ORDER[:3]):
        return refusals
    approval, check, authority = (found[kind][0] for kind in PROOF_ORDER[:3])
    if approval["scope"] != operation["pilot_scope"]:
        refusals.append(f"pilot_approval: it approves {approval['scope']}, not the pilot's "
                        f"{operation['pilot_scope']}")
    if approval["at"] >= operation["collection_started_at"]:
        refusals.append("pilot_approval: it is dated after the pilot's collection began")
    if check["outcome"] != "success":
        refusals.append(f"load_check: its outcome is {check['outcome']}, not success")
    if (check["build"], check["evidence"]) != (operation["build"], operation["evidence"]):
        refusals.append(f"load_check: it checks {check['build']} on {check['evidence']}, not the "
                        f"operating {operation['build']} on {operation['evidence']}")
    if (authority["scope"], authority["version"]) != (operation["scope"], operation["version"]):
        refusals.append(f"operation_authorization: it authorizes {authority['scope']} at "
                        f"{authority['version']}, not the operating {operation['scope']} at "
                        f"{operation['version']}")
    if authority["at"] <= approval["at"]:
        refusals.append("operation_authorization: it is dated no later than the pilot's approval")
    if authority["at"] <= check["at"]:
        refusals.append("operation_authorization: it is dated no later than the load check")
    if authority["at"] >= operation["activation_at"]:
        refusals.append("operation_authorization: it is dated after the activation")
    if authority["id"] == approval["id"]:
        refusals.append("operation_authorization: it is the pilot's approval used again")
    if authority["issuer"] != "customer":
        refusals.append(f"operation_authorization: it is issued by {authority['issuer']}, not by the customer")
    return refusals


def operation_chain_refusals() -> list:
    """Why the validator of an operating chain would not refuse a chain that lacks, replaces,
    replays outside its scope or misorders a proof. The valid private chain is admitted
    first. Then each proof is left out; the load check is replaced by a second approval of the
    pilot; each proof is replayed from another scope, another version, another build or another
    pilot; the proofs are misordered in each way the order forbids; the operating authority is
    an agreement to the order or to its plan; the pilot's approval is used again; the
    authorization is issued by the service itself; and a broader scope stands with and without
    its own safety proof. Each variation must be refused for that variation alone: the lines
    the order gives for it, and no other."""
    admitted = operation_refusals(OPERATING_PROOFS)

    def varied(proofs: list, *lines: str, operation: dict = OPERATION) -> list:
        """Why a varied chain is not refused for its variation alone: the refusals must be the
        lines named and no other."""
        given = operation_refusals(proofs, operation)
        return [] if given == list(lines) else [f"{lines} is not what is refused: {given}"]

    missing = lambda kind: f"{kind}: 0 proof(s) where one is needed"
    for proof in OPERATING_PROOFS:
        admitted += varied([p for p in OPERATING_PROOFS if p["kind"] != proof["kind"]], missing(proof["kind"]))
    # The load check's place is taken by a second approval of the pilot: the check is missing
    # and the approval is no longer one.
    second_approval = [p for p in OPERATING_PROOFS if p["kind"] != "load_check"]
    second_approval.append({**OPERATING_PROOFS[0], "id": "fixture:approval-2"})
    admitted += varied(second_approval, f"pilot_approval: 2 proof(s) where one is needed", missing("load_check"))
    version = f"{OPERATING_VERSION}, not the operating {OPERATION['scope']} at {OPERATING_VERSION}"
    for kind, change, *lines in (
            ("pilot_approval", {"scope": "fixture:another-pilot"},
             f"pilot_approval: it approves fixture:another-pilot, not the pilot's {OPERATION['pilot_scope']}"),
            ("pilot_approval", {"at": OPERATION["collection_started_at"]},
             "pilot_approval: it is dated after the pilot's collection began"),
            ("load_check", {"outcome": "failed"}, "load_check: its outcome is failed, not success"),
            ("load_check", {"build": "fixture:build-0"},
             f"load_check: it checks fixture:build-0 on {OPERATION['evidence']}, not the operating "
             f"{OPERATION['build']} on {OPERATION['evidence']}"),
            ("load_check", {"evidence": "fixture:evidence-0"},
             f"load_check: it checks {OPERATION['build']} on fixture:evidence-0, not the operating "
             f"{OPERATION['build']} on {OPERATION['evidence']}"),
            ("operation_authorization", {"scope": "fixture:another-profile"},
             f"operation_authorization: it authorizes fixture:another-profile at {version}"),
            ("operation_authorization", {"version": "fixture:version-0"},
             f"operation_authorization: it authorizes {OPERATION['scope']} at fixture:version-0, "
             f"not the operating {OPERATION['scope']} at {OPERATING_VERSION}"),
            # Dated before the approval, such an authorization is before the load check as well.
            ("operation_authorization", {"at": OPERATING_PROOFS[0]["at"]},
             "operation_authorization: it is dated no later than the pilot's approval",
             "operation_authorization: it is dated no later than the load check"),
            ("operation_authorization", {"at": OPERATING_PROOFS[1]["at"]},
             "operation_authorization: it is dated no later than the load check"),
            ("operation_authorization", {"at": OPERATION["activation_at"]},
             "operation_authorization: it is dated after the activation"),
            ("operation_authorization", {"id": OPERATING_PROOFS[0]["id"]},
             "operation_authorization: it is the pilot's approval used again"),
            ("operation_authorization", {"issuer": "service"},
             "operation_authorization: it is issued by service, not by the customer")):
        chain = [{**p, **change} if p["kind"] == kind else p for p in OPERATING_PROOFS]
        admitted += varied(chain, *lines)
    # An agreement to the order or to its plan stands where the authorization should: it is no
    # authority, and the authorization is missing.
    for authority in ("order_agreement", "plan_approval"):
        borrowed = [*OPERATING_PROOFS[:2], {**OPERATING_PROOFS[2], "kind": authority}]
        admitted += varied(borrowed, f"{authority}: it is no operating authority", missing("operation_authorization"))
    broader = {**OPERATION, "broader": True}
    # A broader scope needs a safety proof of its own; the pilot's own scope needs none.
    safety = {"kind": "safety_proof", "id": "fixture:safety-1", "issuer": "customer", "at": "2026-12-16T00:00:00Z"}
    admitted += varied(OPERATING_PROOFS, missing("safety_proof"), operation=broader)
    admitted += varied([*OPERATING_PROOFS, safety], operation=broader)
    return admitted



# --- family: suite accounting -----------------------------------------------------------------

SUITE_NOW = "2026-12-20T00:00:00Z"
WORKER_COST_S = 7.5
FAILED_TEST = "tests/test_one.py::test_it"
UNFINISHED_RUN = {"runs": 1, "runs_at_tip": 0, "selected_runs": 0, "status": "UNAVAILABLE",
                  "cpu_s": WORKER_COST_S, "new_failures": [], "admitted": False,
                  "later_runs": 2, "later_admitted": False}


@dataclass
class _Worker:
    """Stands where pytest stands and keeps its own journal of what it was asked and what its
    command did. What the suite gate made of the runs is read from the gate's own store and
    from its own decision, and is judged against this journal."""
    exit_code: "int | None" = 0  # what the command exited; None when the timeout cancelled it
    cancelled: bool = False
    unscheduled: str = ""  # why the runner got no worker slots, as the runner reports it
    cpu_s: float = WORKER_COST_S
    calls: list = field(default_factory=list)  # (the revision asked of it, the ids selected)

    def __call__(self, repo, sha, root, *, select, timeout_s):
        from lib.suite_gate import SuiteRun

        self.calls.append((sha, tuple(select)))
        failed = (FAILED_TEST,) if self.exit_code == 1 else ()
        # a command the timeout cancelled or that never got its workers has no exit of its own
        return SuiteRun(None if self.cancelled or self.unscheduled else self.exit_code, failed, sha,
                        cpu_s=self.cpu_s,
                        duration_s=30.0, log_tail="log line\n", timed_out=self.cancelled,
                        slots_unavailable=self.unscheduled, timeout_started_at=SUITE_NOW)


class _Delivery:
    """A base commit (the tip) and one commit delivered on it, in a repository of this run. The
    suite gate runs on the delivery through the private worker and writes its records under
    this repository's own git directory."""

    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.repo = root / "repo"
        self.repo.mkdir()
        (root / "sandbox").mkdir()  # the gate creates its sandbox roots only under an existing parent
        _git(self.repo, "init", "-q")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "BASE")
        self.tip = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "commit", "-q", "--allow-empty", "-m", "DELIVERY")
        self.candidate = _git(self.repo, "rev-parse", "HEAD")

    def gate(self, worker: "_Worker", **options):
        """One caller asking the suite gate about the delivery."""
        from lib import suite_gate

        return suite_gate.run_suite(self.repo, self.candidate, self.tip, runner=worker, timeout_s=60,
                                    clock=lambda: SUITE_NOW, sandbox_parent=self.root / "sandbox", **options)

    def record(self) -> "dict | None":
        """What the gate's store holds for the delivery."""
        from lib import landing_gate, suite_gate

        return suite_gate.candidate_record(landing_gate.git_common_dir(self.repo), self.candidate)


def _account(worker: "_Worker", delivery: "_Delivery", later_caller: bool = False) -> dict:
    """The gate's account of one delivery through one worker, read from the gate's own store and
    its own decisions. A first caller runs the gate; with `later_caller` a second one asks the
    gate to reuse the stored result."""
    outcome = delivery.gate(worker)
    record = delivery.record() or {}
    account = {"runs": len(worker.calls), "runs_at_tip": sum(1 for sha, _ in worker.calls if sha == delivery.tip),
               "selected_runs": sum(1 for _, select in worker.calls if select),
               **{name: record.get(name) for name in ("pytest_exit", "status", "cpu_s", "new_failures",
                                                     "unavailable_reason")},
               "admitted": outcome.decision.admitted}
    if later_caller:
        again = delivery.gate(worker, reuse=True)
        account.update(later_runs=len(worker.calls), later_admitted=again.decision.admitted)
    return account


def _mismatches(account: dict, expected: dict) -> list:
    """Where the gate's account differs from what the worker's journal and the order require."""
    return [f"{field} is {account.get(field)!r}, not {value!r}" for field, value in expected.items()
            if account.get(field) != value]


# What the gate must make of each delivery, drawn from the worker's journal and from the
# order's rules before the gate's account is read: a run counts only as it executed, its
# measured cost is recorded once, a later caller is served from a result that admits and from
# nothing else, and a command that did not finish as a test run is an unavailable result, never
# a test outcome and never a pass.
EXECUTED = {"runs": 1, "runs_at_tip": 0, "selected_runs": 0, "pytest_exit": 0, "status": "PASS",
            "cpu_s": WORKER_COST_S, "new_failures": [], "unavailable_reason": "", "admitted": True,
            "later_runs": 1, "later_admitted": True}
FAILING_ON_TIP_TOO = {"runs": 2, "runs_at_tip": 1, "selected_runs": 0, "pytest_exit": 1, "status": "PASS",
                      "cpu_s": WORKER_COST_S, "new_failures": [], "unavailable_reason": "",
                      "admitted": True, "later_runs": 2, "later_admitted": True}
# (how the command fell short, the worker's fields, what its exit is recorded as, the words the
# gate's reason must carry). Nothing failed as a test on these, so the tip is never run for them.
UNFINISHED = (("a failed command", {"exit_code": 2}, 2, "exited 2"),
              ("a cancelled command", {"cancelled": True}, None, "did not finish"),
              ("a run that got no worker slots", {"unscheduled": "the wait for worker slots expired"},
               None, "the wait for worker slots expired"))


# The faults that relabel, in the gate's own store, the record of a command that did not finish
# as a pass, each for one command: a failed one, a cancelled one, and a cancelled one whose
# exit is spelled as text instead of recorded. (the fault: how the command fell short, the
# worker's fields, the exit the record carries in place of its own) The gate's readers must
# refuse each one for its command.
PASS_FOR_UNFINISHED = {"failed-command-as-pass": ("a failed command", {"exit_code": 2}, {}),
                       "cancelled-command-as-pass": ("a cancelled command", {"cancelled": True}, {}),
                       "cancelled-exit-as-text": ("a cancelled command whose exit is written as text",
                                                  {"cancelled": True}, {"pytest_exit": "0"})}


# The bench's command pair as its own timing reads one run: (CPU ms, wall ms, exit code).
BENCH_PAIRS = 20  # the bench's own floor: below it the nearest-rank p95 is the maximum
BENCH_BOUNDS = (20.0, 250.0)  # the hook emission's and the command excess's bounds, in CPU ms
BENCH_VERB = "status"
ON_RUN, OFF_RUN = (300.0, 400.0, 0), (280.0, 390.0, 0)  # an excess of 20 ms on every pair
FAILED_RUN = (40.0, 90.0, 2)  # a command without a valid target returns at once
FAILED_PAIR = 7
MEASURED = ("ok", "refused_pairs", "failures", "command_excess_p95_ms")


def _bench_row(bench, command: str) -> dict:
    """The spool row a recording-on run of a bench command leaves when it did its work."""
    return {"kind": "command", "session_id": bench.BENCH_SESSION,
            "fields": {"command": command, "outcome": "ok", "node_after": bench.REACHED[command]}}


def _measured(bench, runs: list) -> dict:
    """The bench's verdict over the family's own timing. `runs` gives each pair's recording-on
    and recording-off runs in pair order, as (CPU ms, wall ms, exit code). The family stands in
    for what the bench observes of one timed run and nowhere else: which pairs are timed, what
    their excess is and whether the run passes stay the bench's own reading. A run is reported
    as one that reached the node its command reaches and, with recording on, appended its row;
    whether the bench reads that from a real run is what the bench's own tests show."""
    def timed_run(verb, env, registered, base):
        index = len(asked)  # a pair's recording-on run first, then its recording-off run
        asked.append(env)
        recorded = env.get(bench.OFF_ENV) != "off"
        return {"cost": runs[index // 2][index % 2], "node": bench.REACHED[verb[0]],
                "rows": [_bench_row(bench, verb[0])] if recorded else []}

    asked = []
    kept = bench.hook_run, bench.timed_run
    bench.hook_run = lambda env: (1.0, 1.0)
    bench.timed_run = timed_run
    # The bench refuses an environment with recording off (see `_off_refusal`). No command of
    # the sequence starts here: what the bench reads of each timed run is replaced above. The
    # one process it still starts is its own registration of its session, with recording off, in
    # a private state root under a temp directory it removes. For the measurement the switch of
    # this process reads as on, and it is put back whatever happens.
    try:
        measured = _with_switch(bench, "on", bench.bench, hook_runs=1, pairs=BENCH_PAIRS,
                                hook_bound_ms=BENCH_BOUNDS[0], command_bound_ms=BENCH_BOUNDS[1],
                                sequence=((BENCH_VERB,),))
    finally:
        bench.hook_run, bench.timed_run = kept
    if len(asked) != 2 * len(runs):
        raise ContractError(f"the bench timed {len(asked) // 2} pair(s), and this family laid out {len(runs)}")
    return measured


def _with_switch(bench, value: str, call, **arguments):
    """`call(**arguments)` while the recording switch of this process reads `value`; the switch
    is put back afterwards, also when the call raises."""
    ambient = os.environ.get(bench.OFF_ENV)
    os.environ[bench.OFF_ENV] = value
    try:
        return call(**arguments)
    finally:
        if ambient is None:
            os.environ.pop(bench.OFF_ENV, None)
        else:
            os.environ[bench.OFF_ENV] = ambient


def _off_refusal(bench) -> dict:
    """The bench's own account of an environment with recording off, where its recording-on
    side would run with recording off as well: it refuses before its first run and names the
    switch. Around the refusal the switch of this process reads as off, and both of the bench's
    sources are replaced, so nothing is timed and nothing records."""
    asked = []
    kept = bench.hook_run, bench.command_run
    bench.hook_run = lambda env: asked.append("hook") or (1.0, 1.0)
    bench.command_run = lambda verb, env, root: asked.append(verb) or ON_RUN
    try:
        try:
            _with_switch(bench, "off", bench.bench, hook_runs=1, pairs=BENCH_PAIRS,
                         hook_bound_ms=BENCH_BOUNDS[0], command_bound_ms=BENCH_BOUNDS[1],
                         sequence=((BENCH_VERB,),))
        except ValueError as error:
            account = {"refused": True, "diagnostic": str(error)}
        else:
            account = {"refused": False, "diagnostic": None}
    finally:
        bench.hook_run, bench.command_run = kept
    account["runs"] = len(asked)
    return account


def _measurement_mismatches(runs: list, measured: dict) -> list:
    """Where the bench's verdict differs from what the runs say, counted here: a pair whose two
    commands both exited 0 is timed at the excess of their costs, and a pair with a command that
    did not exit 0 is refused, with that command's exit and side named as not timed."""
    timed = [pair for pair in runs if all(run[2] == 0 for run in pair)]
    excesses = {on[0] - off[0] for on, off in timed}
    if len(excesses) > 1:
        raise ContractError("this family reads a percentile of equal excesses only")
    expected = []
    for on, off in runs:
        for side, run in (("recording-on", on), ("recording-off", off)):
            if run[2] != 0:
                expected.append((f"'{BENCH_VERB}' exited {run[2]} on the {side} side", "not timed"))
                break
    refused = len(runs) - len(timed)
    mismatches = []
    if measured["refused_pairs"] != {BENCH_VERB: refused}:
        mismatches.append(f"the bench refused {measured['refused_pairs']}, not {refused} of {len(runs)} pairs")
    if len(measured["failures"]) != len(expected):
        mismatches.append(f"the bench names {len(measured['failures'])} refusal(s), not {len(expected)}")
    else:
        for failure, (words, ending) in zip(measured["failures"], expected):
            if words not in failure or not failure.endswith(ending):
                mismatches.append(f"the bench's refusal {failure!r} does not name {words!r} as {ending}")
    p95 = {BENCH_VERB: excesses.pop()} if timed else {}
    if measured["command_excess_p95_ms"] != p95:
        mismatches.append(f"the bench's excess p95 is {measured['command_excess_p95_ms']}, not {p95}")
    if measured["ok"] is not (not expected):
        mismatches.append(f"the bench's verdict ok is {measured['ok']} over {len(expected)} refused pair(s)")
    return mismatches


def _judged(root: Path, name: str, worker: "_Worker", expected: dict, reason_words: str = "") -> "tuple[dict, list]":
    """The gate's account of one delivery beside what it must be: (the account, the rejections)."""
    account = _account(worker, _Delivery(root / name), later_caller=True)
    rejections = [f"{name}: {mismatch}" for mismatch in _mismatches(account, expected)]
    if reason_words and reason_words not in (account["unavailable_reason"] or ""):
        rejections.append(f"{name}: the gate's reason is {account['unavailable_reason']!r}, which does "
                          f"not name the cause ({reason_words!r})")
    return account, rejections


def suite_accounting_positive(spec) -> dict:
    """Five deliveries through the suite gate's own path, and the bench's command pair through
    its own. A run that executed is counted once at the cost the worker measured, and a later
    caller is served from the stored result without a second run. Tests failing on the tip as
    well are not new failures: the tip is run once as the baseline and nothing is rerun. A
    command that failed, was cancelled or never got its slots is an unavailable result: the tip
    is not run for it, it is not admitted, and a later caller is not served from it but gets a
    run of its own. A pair whose two commands ran is timed, and the run passes. A bench with
    recording off around it refuses before its first run."""
    root = Path(spec.root)
    accounts, rejections = {}, []
    for name, worker, expected in (("a run that executed", _Worker(), EXECUTED),
                                   ("tests failing on the tip as well", _Worker(exit_code=1), FAILING_ON_TIP_TOO)):
        accounts[name], refused = _judged(root, f"suite-accounting-{len(accounts)}", worker, expected)
        rejections.extend(refused)
    for index, (name, fields, exit_code, reason_words) in enumerate(UNFINISHED, start=2):
        accounts[name], refused = _judged(root, f"suite-accounting-{index}", _Worker(**fields),
                                          {**UNFINISHED_RUN, "pytest_exit": exit_code}, reason_words)
        rejections.extend(refused)
    runs = [(ON_RUN, OFF_RUN)] * BENCH_PAIRS
    bench = load_script("telemetry-bench")
    measured = _measured(bench, runs)
    name = "a command timed on every pair"
    accounts[name] = {field: measured[field] for field in MEASURED}
    rejections.extend(f"{name}: {mismatch}" for mismatch in _measurement_mismatches(runs, measured))
    name = "the bench with recording off around it"
    accounts[name] = off = _off_refusal(bench)
    if not off["refused"] or bench.OFF_ENV not in off["diagnostic"] or off["runs"]:
        rejections.append(f"{name}: the bench refused it as {off['refused']} with {off['runs']} run(s) "
                          f"before the refusal, and named the switch as {off['diagnostic']!r}")
    return {"ok": not rejections, "diagnostic": rejections[0] if rejections else None, "accounts": accounts}


def _control(spec, root: Path) -> dict:
    """The positive mode over deliveries of their own under `root`. A rejection read over a
    baseline that is not proved says nothing about the fault, so it is proved first."""
    control_spec = copy.copy(spec)
    control_spec.root = root / "control"
    control = suite_accounting_positive(control_spec)
    if not control["ok"]:
        raise ContractError(f"the valid control is not proved first: {control['diagnostic']}")
    return control


def _failed_command_counted(fault: str, control: dict) -> dict:
    """One of the bench's command pairs with a failed command on its recording-on side, as a
    command without a valid target would be. The bench must leave that pair out of its timing
    and fail the run naming the command, its exit and its side, with every other pair still
    timed: the failed command's small cost is no measurement of the recording's. The pair is
    the fault's one alteration, so the refusal is read from the timing alone. A pair that the
    bench counts lets the fault escape."""
    runs = [(ON_RUN, OFF_RUN)] * BENCH_PAIRS
    runs[FAILED_PAIR] = (FAILED_RUN, OFF_RUN)
    measured = _measured(load_script("telemetry-bench"), runs)
    untimed = _measurement_mismatches(runs, measured)
    refused = [] if untimed else [f"{fault}: a measured pair whose command failed: {measured['failures'][0]}"]
    return {"rejected": refused, "fault": fault,
            "escaped": f"a measured pair whose command failed: {untimed[0]}" if untimed else None,
            "measured": {field: measured[field] for field in MEASURED},
            "control": sorted(control["accounts"])}


def _unfinished_command_as_pass(root: Path, fault: str, control: dict) -> dict:
    """The record of one command that did not finish, replaced in the gate's own store by the
    same record claiming the passing status; every other field stays as the gate wrote it. The
    gate's readers (the record's admission and a later caller asking to reuse) must refuse it
    for its command, a later caller must run again, and the same record with the exit of a
    finished run must be admitted: the unfinished command is the one cause of the refusal. A
    record that is counted lets the fault escape."""
    from lib import landing_gate, suite_gate

    name, command, exit_as_written = PASS_FOR_UNFINISHED[fault]
    worker = _Worker(**command)
    delivery = _Delivery(root / "delivery")
    delivery.gate(worker)
    written = delivery.record()
    altered = {**written, "status": suite_gate.PASS, "unavailable_reason": "", **exit_as_written}
    relabelled = {"status", "unavailable_reason", *exit_as_written}
    if sorted(field for field in written if altered[field] != written[field]) != sorted(relabelled):
        raise ContractError(f"the record of {name} was not relabelled as intended")
    landing_gate.write_record(landing_gate.git_common_dir(delivery.repo), suite_gate.RECORD_DIR,
                              delivery.candidate, altered)
    admitted, reason = suite_gate.record_admits(delivery.record(), delivery.candidate, delivery.tip)
    later = delivery.gate(worker, reuse=True)
    if admitted or later.decision.admitted:
        return {"rejected": [], "fault": fault, "escaped": name, "control": sorted(control["accounts"])}
    if repr(altered["pytest_exit"]) not in reason or len(worker.calls) != 2:
        # a refusal for another reason would hide whether the unfinished command itself is
        # seen, and a later caller that did not run again reused something
        raise ContractError(f"the altered record of {name} was refused as {reason!r}, which does not "
                            f"name its command, or the later caller ran {len(worker.calls) - 1} more time(s)")
    if not suite_gate.record_admits({**altered, "pytest_exit": 0}, delivery.candidate, delivery.tip)[0]:
        raise ContractError(f"the record of {name} with the exit of a finished run is refused too "
                            f"({reason!r}): the refusal names another cause")
    return {"rejected": [f"{fault}: {name}: {reason}"], "fault": fault, "escaped": None,
            "control": sorted(control["accounts"])}


def suite_accounting_negative(spec, fault: str) -> dict:
    """The same gate, the same store, the same bench and the same readers as in the positive
    mode, with one private input altered for each fault. The positive mode is proved first
    over deliveries of its own, and each fault is one alteration: its refusal is read for
    that alteration alone."""
    if fault == "failed-command-counted":
        return _failed_command_counted(fault, _control(spec, Path(spec.root) / fault))
    if fault not in PASS_FOR_UNFINISHED:
        raise ContractError(f"the suite-accounting family knows no fault {fault!r}")
    root = Path(spec.root) / fault
    return _unfinished_command_as_pass(root, fault, _control(spec, root))


FAMILIES = (
    Family("epoch-conservation", ("task_epoch", "conserve_versions"), epoch_conservation_positive,
           epoch_conservation_negative, EPOCH_FAULTS,
           ("the conserved epoch of a task landed live",),
           entries=("lib.telemetry.portability.merge", "lib.telemetry.portability.export")),
    Family("metering", ("deadline_scope", "require_counter_deltas"), metering_positive, metering_negative,
           ("counters-flat", "termination-waits-for-the-ending"),
           ("the meter's own worker meeting the deadline under the admitted load",
            "the automatic delivery showing each session ending and each task termination within the deadline"),
           entries=("lib.telemetry.meter.collect.collect", "lib.telemetry.meter.report.report",
                    "lib.telemetry.sync.latency_marks")),
    Family("difficulty-scope", ("verify_difficulty_scope",), difficulty_scope_positive,
           difficulty_scope_negative, ("scope-inflated",), SCOPE_OWED,
           entries=("lib.telemetry.report.difficulties", "lib.telemetry.substrate.severity_of",
                    "lib.telemetry.sync.latency_marks")),
    Family("fixture-identity", ("verify_fixture_identity",), fixture_identity_positive,
           fixture_identity_negative, ("fixture-drift",),
           entries=("lib.telemetry.importer._import_fixture_causes", "lib.telemetry.report.difficulties",
                    "lib.telemetry.substrate.compute")),
    Family("authorization-chain", ("verify_authorization_chain",), authorization_chain_positive,
           authorization_chain_negative, ("missing-task-trailer", "altered-merge", "scope-replay"),
           ("the three verified K1 deliveries in the delivery tree",),
           entries=("lib.telemetry.acceptance_history.walked_trailers",
                    "lib.telemetry.acceptance_history.chain_refusals",
                    "lib.telemetry.acceptance_history.merge_refusals",
                    "lib.telemetry.acceptance_history.operation_refusals")),
    Family("suite-accounting", ("verify_suite_accounting",), suite_accounting_positive,
           suite_accounting_negative,
           ("failed-command-counted", "failed-command-as-pass", "cancelled-command-as-pass",
            "cancelled-exit-as-text"),
           ("the working suite gate store's own records",),
           entries=("lib.suite_gate.run_suite", "lib.suite_gate.record_admits",
                    "telemetry-bench.pair_excess")),
)


# --- shared with the other mode adapters ------------------------------------------------------
# The names the `substrate` mode reads this module's private record and fixture readers under:
# the same writers, readers and validators the families above use, so a second mode judges by
# the record's own rules and writes no copy of them. It stands after every name it binds.

bind_session = _bind_session
event_row = _event
filed_fixture = _filed
expected_identity = _expected_identity
identity_rejections = _identity_rejections
private_profile = _private_profile
scope_moment = _scope_moment
scope_read = _scope_read

# The readers of Git the `deliveries` mode uses beside the walk and the trailer rule above:
# one command in a private repository and the ancestry of two commits.
git_read = _git
is_ancestor = _ancestor