"""The sync's write lock stays bounded as the record grows.

Difficulty removed: at live size (5.3M events) a session-end `telemetry.py sync` held the store's
write transaction for minutes, so the importer, which waits at most a few seconds per batch,
deferred until its 300 s budget ran out and exited incomplete. Two things scaled with the record:
materialize() filed every waiting session (the parent of any task-less contour, 905 of 969 live
sessions) inside one store.transact, and inside it _task_key_for re-read a session's task-open
events once per spawn and judge event, quadratic in a session's event count. The session-end
reads also scanned all events (no index on kind or on the fields the latency rule reads);
migration 010 adds those indexes.

The record built here (SESSIONS waiting sessions holding SESSIONS * JUDGES_PER_SESSION task-less
judge contours, plus one session with BIG_EVENTS spawn and judge events) is small enough for the
suite; the tests assert the shape (one session per transaction, at most the cap per call, one
task-open read per session, index searches), not the time. The same record at 240 sessions x 125
contours plus 5000 big-session events, one materialize([BIG]) call on the dev VM on 2026-11-08
(recorded, never asserted, because wall-clock depends on the machine): the unfixed code held one
write transaction for 361 s; the fixed code ran 103 transactions, the longest 4.1 s.

Since PR 9 no session is read inside a write transaction: the tests observe it with a probe in the
patched read, a second connection whose BEGIN IMMEDIATE under the store's real deadline must
succeed while the read runs. A waiting session is passed over while its mark is unchanged; every
sync ends with a sync.end row carrying the longest write transaction. Deferred spools remain
available to the next manual invocation.

Since PR 11 the hold's own semantics are under test: a sync whose BEGIN IMMEDIATE waited on
a second writer reports a max_lock_hold_ms that excludes that wait (store._begin reads the
clock after BEGIN returns), and every writable connection bounds the checkpoint pass a COMMIT
runs inside the transaction (store.WAL_AUTOCHECKPOINT_PAGES, not SQLite's default 1000 pages —
on the live record that pass was the dominant in-transaction cost of a sync). The wait is
simulated on the fake clock, so still none asserts a wall-clock duration.

Since PR 12 the checkpoint pass is out of the transaction entirely: WAL_AUTOCHECKPOINT_PAGES
is 0 (no COMMIT runs the pass; the pr11 bound remains as the pragma every writable connection
carries), and the store's checkpoint runner does wal_checkpoint(PASSIVE) on its own connection
outside every transaction instead. The load-shape tests build the live record's failure shape
— a WAL accumulated to thousands of pages under a reader whose read transaction blocks every
checkpoint — and pin both properties of the fix: a sync's hold stays inside the 5000 ms
acceptance bound where the control configuration (wal_autocheckpoint=200, the in-COMMIT pass)
breaks it, and checkpointing still runs (the runner's pass count on sync.end, and the pages
really copied into the record). The pass cost is simulated on the fake clock inside the COMMIT
statement, where SQLite runs it, so still none asserts a wall-clock duration.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from lib import config_root
from lib.telemetry import live, store, sync
from telemetry_live_support import events

REAL_DEADLINE_S = store.DEADLINE_S
SESSIONS = 120
JUDGES_PER_SESSION = 4
BIG = "big-session"
BIG_EVENTS = 1000
BASE = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _patient_store(monkeypatch):
    """A cold bootstrap on a loaded machine can outlast the production 250 ms."""
    monkeypatch.setattr(store, "DEADLINE_S", 30.0)


def _at(seconds: float) -> str:
    return sync._iso(BASE + timedelta(seconds=seconds))


def _event(event_id: str, session: str, kind: str, seconds: float, fields: str = "{}", child=None) -> dict:
    return {"event_id": event_id, "session_id": session, "kind": kind, "source_key": "test", "provenance": "live",
            "time": _at(seconds), "child_session_id": child, "fields": fields}


def _waiting_session(index: int) -> str:
    return f"w{index:05d}"


def _add_waiting(indices) -> None:
    """Sessions whose events name no task, each the parent of JUDGES_PER_SESSION task-less judge contours."""
    events, contours = [], []
    for index in indices:
        session = _waiting_session(index)
        events.append(_event(f"{session}-s", session, "session", index, '{"depth":0}'))
        events.append(_event(f"{session}-j", session, "judge", index + 0.5))
        contours.extend({"contour_id": f"{session}-c{n}", "parent_session": session, "role": "judge"}
                        for n in range(JUDGES_PER_SESSION))
    assert store.insert_rows("events", events)["inserted"] == len(events)
    assert store.insert_rows("contours", contours)["inserted"] == len(contours)


def _add_big() -> None:
    """One session with BIG_EVENTS spawn and judge events after the event that opens its task."""
    events = [_event("big-open", BIG, "task", 0, '{"action":"open","task_id":"task-big"}')]
    for n in range(BIG_EVENTS):
        kind = "spawn" if n % 2 else "judge"
        events.append(_event(f"big-{n:05d}", BIG, kind, 1 + n, child=f"big-kid-{n}" if kind == "spawn" else None))
    assert store.insert_rows("events", events)["inserted"] == len(events)
    assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": "task-big", "epoch": "big-open",
                                        "status": "open", "synthetic": 0, "opened_at": _at(0)}])["inserted"] == 1


def _replayed(session: str) -> None:
    """A session the sync replayed: live events and a spool offset, no sessions row yet."""
    assert store.insert_rows("events", [_event(f"{session}-s", session, "session", 1, '{"depth":0}')])["inserted"] == 1

    def offset(conn):
        conn.execute("INSERT INTO spool_offsets (spool, generation, byte_offset) VALUES (?, 'g', 1)", (session,))
    assert store.transact(offset)["committed"] is True


def _has_session_row(session: str) -> bool:
    conn = store.open_record()
    try:
        return conn.execute("SELECT 1 FROM sessions WHERE session_id = ?", (session,)).fetchone() is not None
    finally:
        conn.close()


@pytest.fixture
def record():
    _add_waiting(range(SESSIONS))
    _add_big()


class Transactions:
    """Wraps store.transact and the two per-session filing functions: the sessions each write
    transaction filed."""

    def __init__(self, monkeypatch):
        self.filed: "list[set[str]]" = []
        self._current: "set[str]" = set()
        real_transact = store.transact
        real_rows, real_session = sync._file_task_rows, sync._materialize_session

        def transact(work, deadline_s=None):
            self._current = set()
            self.filed.append(self._current)
            return real_transact(work, deadline_s)

        def file_rows(conn, origin, session, *rest):
            self._current.add(session)
            return real_rows(conn, origin, session, *rest)

        def materialize_session(conn, origin, session, *rest):
            self._current.add(session)
            return real_session(conn, origin, session, *rest)

        monkeypatch.setattr(store, "transact", transact)
        monkeypatch.setattr(sync, "_file_task_rows", file_rows)
        monkeypatch.setattr(sync, "_materialize_session", materialize_session)

    def sessions(self) -> "set[str]":
        return set().union(*self.filed) if self.filed else set()

    def waiting(self) -> "set[str]":
        return {s for s in self.sessions() if s.startswith("w")}


def test_each_write_transaction_files_at_most_one_session_and_a_call_takes_at_most_the_cap(record, monkeypatch):
    _replayed("replayed-a")
    transactions = Transactions(monkeypatch)

    outcome = sync.materialize([BIG, "replayed-a"])

    assert outcome["committed"] is True
    assert all(len(filed) <= 1 for filed in transactions.filed)
    assert {BIG, "replayed-a"} <= transactions.sessions()
    assert 0 < len(transactions.waiting()) <= sync.WAITING_PER_SYNC


def test_task_opens_of_a_session_are_read_once_per_materialize_session_call(record, monkeypatch):
    """The opens are read with the session's events, outside the write transaction (see
    test_materialize_reads_sessions_outside_write_transaction), so they are counted as calls."""
    reads = []
    real = sync._task_opens

    def counted(conn, session):
        if session == BIG:
            reads.append(session)
        return real(conn, session)

    monkeypatch.setattr(sync, "_task_opens", counted)
    assert sync.materialize([BIG])["committed"] is True

    assert len(reads) == 1
    conn = store.open_record()
    try:
        assert conn.execute("SELECT COUNT(*) FROM contours WHERE parent_session = ? AND task_id = 'task-big'",
                            (BIG,)).fetchone()[0] == BIG_EVENTS
    finally:
        conn.close()


def test_latency_and_task_epoch_reads_search_an_index_not_scan_events(record):
    statements = []
    conn = store.open_record()
    try:
        conn.set_trace_callback(statements.append)
        sync.latency_marks(conn, BIG)
        sync.latency_marks(conn, _waiting_session(0))
        sync.events_of_task(conn, store.origin_id(), "task-big", "big-open")
        conn.set_trace_callback(None)
        reads = [s for s in statements if s.lstrip().upper().startswith("SELECT") and "FROM events" in s
                 and ("kind = " in s or "json_extract(fields, '$.session')" in s or "'$.task_epoch'" in s)]
        assert len(reads) >= 4
        for sql in reads:
            plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            on_events = [step for step in plan if re.search(r"\bevents\b", step)]
            assert on_events and all(step.startswith("SEARCH") for step in on_events), (sql, plan)
    finally:
        conn.close()


def _attach(sessions) -> None:
    """Move sessions out of the waiting set: their contours get a task."""
    def work(conn):
        for session in sessions:
            conn.execute("UPDATE contours SET task_id = 'attached' WHERE parent_session = ?", (session,))
    assert store.transact(work)["committed"] is True


def test_rotation_visits_every_waiting_session_within_ceil_n_over_cap_calls(record, monkeypatch):
    left = {_waiting_session(i) for i in range(5, 40, 7)}
    joined = range(SESSIONS, SESSIONS + 30)
    assert SESSIONS > 2 * sync.WAITING_PER_SYNC
    calls = math.ceil((SESSIONS + len(joined)) / sync.WAITING_PER_SYNC)
    visited = set()
    for call in range(calls):
        with monkeypatch.context() as scoped:
            transactions = Transactions(scoped)
            assert sync.materialize([])["committed"] is True
            assert len(transactions.waiting()) <= sync.WAITING_PER_SYNC
            visited |= transactions.waiting()
        if call == 0:
            _attach(left)
            _add_waiting(joined)

    waiting_throughout = {_waiting_session(i) for i in range(SESSIONS)} - left
    assert waiting_throughout <= visited


def test_rotation_advances_when_a_task_row_arrives_before_every_call(record, monkeypatch):
    """A new task row before each call makes every waiting session due again, so the waiting
    marks pass none over: only the cursor carries the rotation on."""
    calls = math.ceil(SESSIONS / sync.WAITING_PER_SYNC)
    visited = set()
    for call in range(calls):
        assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": f"task-{call}",
                                            "epoch": f"open-{call}", "status": "open", "synthetic": 0,
                                            "opened_at": _at(call)}])["inserted"] == 1
        with monkeypatch.context() as scoped:
            transactions = Transactions(scoped)
            assert sync.materialize([])["committed"] is True
            visited |= transactions.waiting()
    assert {_waiting_session(i) for i in range(SESSIONS)} <= visited


def test_a_replayed_session_left_unfiled_by_a_failed_call_is_filed_by_the_next(record, monkeypatch):
    _replayed("replayed-a")
    _replayed("replayed-b")
    real = sync._materialize_session

    def fails_on_b(conn, origin, session, *rest):
        if session == "replayed-b":
            raise RuntimeError("lock lost mid-call")
        return real(conn, origin, session, *rest)

    with monkeypatch.context() as scoped:
        scoped.setattr(sync, "_materialize_session", fails_on_b)
        first = sync.materialize(["replayed-a", "replayed-b"])
    assert first["committed"] is False and first["failed_session"] == "replayed-b"
    assert _has_session_row("replayed-a") and not _has_session_row("replayed-b")

    assert sync.materialize([])["committed"] is True
    assert _has_session_row("replayed-b")


# --- PR 9: reads outside the write transaction, waiting marks, sync.end, the deferred retry ------

def _write_lock_free() -> bool:
    """Whether another writer gets the write lock now, under the store's real deadline."""
    probe = sqlite3.connect(str(store.record_path()), timeout=REAL_DEADLINE_S)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        probe.close()


def _probe_reads(monkeypatch, during) -> list:
    """Patch the per-session event read so `during(session)` runs inside it; returns what it saw."""
    seen = []
    real = sync._session_events

    def read(conn, session):
        seen.append((session, during(session)))
        return real(conn, session)
    monkeypatch.setattr(sync, "_session_events", read)
    return seen


def test_materialize_reads_sessions_outside_write_transaction(record, monkeypatch):
    _replayed("replayed-a")
    seen = _probe_reads(monkeypatch, lambda session: _write_lock_free())

    assert sync.materialize([BIG, "replayed-a"])["committed"] is True

    assert {BIG, "replayed-a"} <= {session for session, _ in seen}
    assert seen and all(free for _, free in seen), seen


def test_writer_with_short_deadline_commits_while_materialize_files_large_session(record, monkeypatch):
    writes = iter(range(10_000))

    def write(session):
        if session != BIG:
            return None
        n = next(writes)
        return store.insert_rows("events", [_event(f"writer-{n}", "writer", "note", 5 + n)],
                                 deadline_s=REAL_DEADLINE_S)
    seen = _probe_reads(monkeypatch, write)

    assert sync.materialize([BIG])["committed"] is True

    outcomes = [outcome for session, outcome in seen if session == BIG]
    assert outcomes and all(o["inserted"] == 1 and not o["deferred"] for o in outcomes), outcomes


def _visited(monkeypatch) -> "set[str]":
    with monkeypatch.context() as scoped:
        transactions = Transactions(scoped)
        assert sync.materialize([])["committed"] is True
        return transactions.waiting()


WAITING_THREE = {_waiting_session(i) for i in range(3)}


def test_materialize_skips_waiting_session_unchanged_since_last_try(monkeypatch):
    _add_waiting(range(3))
    assert _visited(monkeypatch) == WAITING_THREE
    assert _visited(monkeypatch) == set()


def test_materialize_rereads_waiting_session_that_gained_events(monkeypatch):
    _add_waiting(range(3))
    assert _visited(monkeypatch) == WAITING_THREE
    session = _waiting_session(1)
    assert store.insert_rows("events", [_event(f"{session}-late", session, "judge", 9)])["inserted"] == 1
    assert _visited(monkeypatch) == {session}


def test_materialize_rereads_waiting_session_after_task_row_arrives(monkeypatch):
    _add_waiting(range(3))
    assert _visited(monkeypatch) == WAITING_THREE
    assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": "task-new", "epoch": "new-open",
                                        "status": "open", "synthetic": 0, "opened_at": _at(9)}])["inserted"] == 1
    assert _visited(monkeypatch) == WAITING_THREE


def test_materialize_rereads_waiting_session_after_session_key_set_by_update(monkeypatch):
    """An UPDATE adds no rowid anywhere; only the count of keyed sessions rows sees it."""
    _add_waiting(range(3))
    assert _visited(monkeypatch) == WAITING_THREE

    def key(conn):
        conn.execute("UPDATE sessions SET task_id = 'keyed' WHERE session_id = ?", (_waiting_session(0),))
    assert store.transact(key)["committed"] is True
    assert _visited(monkeypatch) >= WAITING_THREE - {_waiting_session(0)}


def test_materialize_rereads_waiting_session_after_parent_spawn_event_arrives(monkeypatch):
    """The spawn naming a waiting session lands in its parent's session: none of the waiting
    session's own events grow, no task row and no keyed session appear."""
    _add_waiting(range(3))
    assert _visited(monkeypatch) == WAITING_THREE
    child = _waiting_session(1)
    assert store.insert_rows("events", [_event("parent-spawn", "parent-late", "spawn", 9, child=child)])["inserted"] == 1
    assert _visited(monkeypatch) == {child}


@pytest.fixture
def live_env(monkeypatch):
    """A sync's verdict must not depend on the caller's session, the real canon checkout, the
    real transcripts."""
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv(live.SYNTHETIC_ENV, raising=False)
    monkeypatch.delenv(live.SWITCH_ENV, raising=False)
    monkeypatch.delenv(sync.HARNESS_VERSION_ENV, raising=False)
    monkeypatch.setattr(sync, "_canon_state", lambda: ("canon-head", 0))
    monkeypatch.setattr(config_root, "projects_roots", lambda: [])
    assert store.transact(lambda conn: None)["committed"] is True


def _emit(session: str) -> None:
    assert live.emit_event(session, "note", "telemetry:test", {}) is not None


@contextmanager
def _held(filename: str):
    """Hold an flock in the spool dir, as a competing process would."""
    fd = os.open(live.spool_dir() / filename, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        yield fd
    finally:
        os.close(fd)


def _own(kind: str) -> list:
    return events(kind=kind)


def test_sync_end_records_max_lock_hold_including_materialize(live_env, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(store, "_hold_clock", lambda: clock[0])
    monkeypatch.setattr(store, "_hold", {"began": None, "max_ms": 0.0})
    real = sync._materialize_session

    def slow(conn, origin, session, *rest):
        clock[0] += 7.0
        return real(conn, origin, session, *rest)
    monkeypatch.setattr(sync, "_materialize_session", slow)
    _emit("s-held")

    sync.run("s-held")

    [end] = _own(sync.SYNC_END)
    assert end["fields"]["max_lock_hold_ms"] == 7000.0


def test_sync_end_hold_is_this_syncs_not_an_earlier_syncs_in_the_same_process(live_env, monkeypatch):
    """telemetry-synthetic-task.py runs several syncs in one process."""
    clock = [0.0]
    monkeypatch.setattr(store, "_hold_clock", lambda: clock[0])
    monkeypatch.setattr(store, "_hold", {"began": None, "max_ms": 0.0})
    real = sync._materialize_session
    step = [7.0]

    def slow(conn, origin, session, *rest):
        clock[0] += step[0]
        return real(conn, origin, session, *rest)
    monkeypatch.setattr(sync, "_materialize_session", slow)
    _emit("s-first")
    sync.run("s-first")
    step[0] = 0.0
    _emit("s-second")
    sync.run("s-second")

    first, second = (e["fields"]["max_lock_hold_ms"] for e in _own(sync.SYNC_END))
    assert first == 7000.0 and second < first, (first, second)


def test_sync_end_max_lock_hold_excludes_the_wait_on_the_writer_lock(live_env, monkeypatch):
    """A queued BEGIN spends its busy wait inside sqlite3, before BEGIN IMMEDIATE returns;
    store._begin reads the clock only after that return, so a sync that waited on a second
    writer reports the wait outside its max_lock_hold_ms. The wait is simulated on the fake
    clock inside the BEGIN statement itself, where SQLite's busy handler lives: a sync whose
    every transaction waited reports no in-transaction work at all."""
    clock = [0.0]

    class SecondWriterAhead:
        """Every connection whose BEGIN IMMEDIATE waits 4 s on the fake clock, as it would
        while a second writer holds the write lock."""

        def __init__(self, conn):
            object.__setattr__(self, "_conn", conn)

        def __getattr__(self, name):
            return getattr(object.__getattribute__(self, "_conn"), name)

        def __setattr__(self, name, value):
            setattr(object.__getattribute__(self, "_conn"), name, value)

        def execute(self, sql, *args):
            if sql.strip().upper().startswith("BEGIN"):
                clock[0] += 4.0
            return object.__getattribute__(self, "_conn").execute(sql, *args)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_hold_clock", lambda: clock[0])
        patch.setattr(store, "_hold", {"began": None, "max_ms": 0.0})
        real_connect = sqlite3.connect
        patch.setattr(sqlite3, "connect",
                      lambda *a, **k: SecondWriterAhead(real_connect(*a, **k)))
        _emit("s-waited")
        sync.run("s-waited")

    [end] = _own(sync.SYNC_END)
    assert end["fields"]["max_lock_hold_ms"] == 0.0


class _EveryBeginWaits:
    """A connection whose every BEGIN IMMEDIATE advances the fake clock by 4 s before it runs,
    as it would while a second writer holds the write lock; `waited` counts those BEGINs."""

    def __init__(self, conn, clock, waited):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_clock", clock)
        object.__setattr__(self, "_waited", waited)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_conn"), name, value)

    def execute(self, sql, *args):
        if sql.strip().upper().startswith("BEGIN"):
            clock = object.__getattribute__(self, "_clock")
            clock[0] += 4.0
            object.__getattribute__(self, "_waited")[0] += 1
        return object.__getattribute__(self, "_conn").execute(sql, *args)


def test_sync_end_reports_the_queue_wait_beside_the_hold(live_env, monkeypatch):
    """The wait that stays outside max_lock_hold_ms is not lost: the same simulated 4 s wait
    on a second writer, summed over the sync's transactions, is the sync's queue_wait_ms on
    the same row. A sync that ran long behind a queue is read as a long wait beside a short
    hold."""
    clock = [0.0]
    waited = [0]
    seen = {}
    real_queue_wait = store.queue_wait_ms

    def counted():
        seen["begins"] = waited[0]
        return real_queue_wait()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_hold_clock", lambda: clock[0])
        patch.setattr(store, "_hold", {"began": None, "max_ms": 0.0})
        patch.setattr(store, "_wait", {"ms": 0.0})
        patch.setattr(store, "queue_wait_ms", counted)
        _emit("s-queue-wait")
        real_connect = sqlite3.connect
        patch.setattr(sqlite3, "connect",
                      lambda *a, **k: _EveryBeginWaits(real_connect(*a, **k), clock, waited))
        sync.run("s-queue-wait")

    [end] = _own(sync.SYNC_END)
    fields = end["fields"]
    assert seen["begins"] > 0 and fields["queue_wait_ms"] == 4000.0 * seen["begins"], (fields, seen)
    assert fields["max_lock_hold_ms"] == 0.0, fields


def test_writable_connections_bound_the_checkpoint_pass():
    """Every writable connection (the command path, the merge, a scratch record) opens through
    store._connect_writable, which carries WAL_AUTOCHECKPOINT_PAGES in PRAGMA wal_autocheckpoint
    instead of leaving SQLite's default 1000 pages on the connection. Since PR 12 the constant
    is 0 — no COMMIT runs the checkpoint pass, and the checkpoint runner bounds the WAL outside
    every transaction (the PR 12 tests below pin both) — so what the pragma now guarantees is
    that the pass being off is the connection's own configuration, never an accident of
    SQLite's default: dropping it (the pr11 mutant) returns every connection to 1000 pages and
    the in-COMMIT pass with it."""
    assert 0 <= store.WAL_AUTOCHECKPOINT_PAGES < 1000, "the constant must stay below SQLite's default"
    conn = store.open_record()
    assert conn is not None
    try:
        assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == store.WAL_AUTOCHECKPOINT_PAGES
    finally:
        conn.close()


def test_sync_end_written_when_nothing_committed(live_env):
    result = sync.run()

    assert result["committed"] == [] and result["deferred"] == []
    [start] = _own(sync.TRIGGER_START)
    [end] = _own(sync.SYNC_END)
    assert end["fields"]["trigger_start"] == start["time"]
    assert {k: end["fields"][k] for k in ("kind", "committed", "deferred", "retries")} == {
        "kind": "sweep", "committed": 0, "deferred": 0, "retries": 0}


@pytest.mark.parametrize("recording_off", [False, True])
def test_manual_sync_leaves_deferred_spool_for_next_run(live_env, monkeypatch, recording_off):
    monkeypatch.setenv("AGENTCTL_TELEMETRY_AUTO_SYNC", "on")
    _emit("s-held")
    if recording_off:
        monkeypatch.setenv(live.SWITCH_ENV, "off")
    monkeypatch.setattr(store, "DEADLINE_S", 0.2)
    with _held("s-held.lock"):
        parent = sync.run("s-held", budget_s=0)
    assert parent["deferred"] == ["s-held"]
    assert parent["retried"] == []
    assert _own(sync.SYNC_END)[-1]["fields"]["retries"] == 0
    assert sync.run("s-held", budget_s=0)["committed"] == ["s-held"]


def _materialize_fails(monkeypatch) -> None:
    """A filing write that does not commit, stopping at s-file."""
    _emit("s-file")
    monkeypatch.setattr(sync, "materialize",
                        lambda sessions: {"committed": False, "unattached": None, "failed_session": "s-file"})


def _materialize_deferrals() -> list:
    return [{k: e["fields"][k] for k in ("session", "phase")} for e in _own(sync.SYNC_DEFERRED)
            if e["fields"].get("phase") == "materialize"]


def test_materialize_failure_in_sync_recorded_as_deferred(live_env, monkeypatch):
    _materialize_fails(monkeypatch)
    sync.run("s-file")
    assert _materialize_deferrals() == [{"session": "s-file", "phase": "materialize"}]


# --- PR 10: no tasks-table lookups inside the write transaction ------------------------------
#
# Difficulty removed: after PR 9 the sync still held the write lock 8-57 s on the live record,
# because file_session looked a task row up by epoch alone once per spawn and judge event of the
# session's whole history (_task_key_for, put_contour), and with no index led by epoch each lookup
# scanned the whole tasks table (21k rows). Migration 012 adds the index; _read_session reads the
# session's task rows before the transaction. These tests count statements and read query plans;
# none asserts a duration.

_TASKS = re.compile(r"\btasks\b")


def _tasks_plan_steps(conn, sql: str) -> "list[str]":
    return [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql) if _TASKS.search(row[3])]


def _uses_epoch_index(steps: "list[str]") -> bool:
    return bool(steps) and all("tasks_epoch" in step and not step.startswith("SCAN") for step in steps)


class FiledStatements:
    """The statements each write transaction ran, flagged when it filed a session's contours
    (file_session); traced on the transaction's own connection between BEGIN IMMEDIATE and COMMIT."""

    def __init__(self, monkeypatch):
        self.transactions: "list[dict]" = []
        real_transact, real_session = store.transact, sync._materialize_session

        def transact(work, deadline_s=None):
            current = {"materialized": False, "statements": []}
            self.transactions.append(current)

            def traced(conn):
                conn.set_trace_callback(current["statements"].append)
                try:
                    return work(conn)
                finally:
                    conn.set_trace_callback(None)
            return real_transact(traced, deadline_s)

        def materialize_session(*args, **kwargs):
            self.transactions[-1]["materialized"] = True
            return real_session(*args, **kwargs)

        monkeypatch.setattr(store, "transact", transact)
        monkeypatch.setattr(sync, "_materialize_session", materialize_session)

    def tasks_statements_in_file_session(self) -> "list[str]":
        filed = [t for t in self.transactions if t["materialized"]]
        assert filed, "no write transaction filed a session"
        return [s for t in filed for s in t["statements"] if _TASKS.search(s)]


def _contour_keys(parent: str) -> "list[tuple]":
    conn = store.open_record()
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT contour_id, task_id, task_epoch, weight_class FROM contours WHERE parent_session = ? "
            "ORDER BY contour_id", (parent,))]
    finally:
        conn.close()


def test_tasks_epoch_lookups_use_the_epoch_index(record):
    statements = []
    conn = store.open_record()
    try:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'tasks_epoch'").fetchone()
        opens = sync._task_opens(conn, BIG)
        conn.set_trace_callback(statements.append)
        assert sync._task_key_for(conn, BIG, _at(5), "big-open")[2] == "big-open"
        assert sync._task_key_for(conn, BIG, _at(5), None, opens)[2] == "big-open"
        assert sync._task_row(conn, "big-open")[1] == "task-big"
        conn.set_trace_callback(None)
        lookups = [s for s in statements if s.lstrip().upper().startswith("SELECT") and _TASKS.search(s)]
        assert len(lookups) >= 3
        for sql in lookups:
            steps = _tasks_plan_steps(conn, sql)
            assert _uses_epoch_index(steps), (sql, steps)
    finally:
        conn.close()


def test_file_task_rows_updates_use_the_epoch_index(record):
    session = "rows-session"
    events = [("rows-open", "task", _at(0), {"action": "open", "task_id": "task-rows"}),
              ("rows-w", "command", _at(1), {"task_epoch": "rows-open", "weight_class": "SUBSTANTIVE"}),
              ("rows-r", "command", _at(2), {"task_epoch": "rows-open", "node_after": "RESOLVED"}),
              ("rows-c", "task", _at(2), {"action": "continue", "task_id": "task-big", "epoch": "big-open"}),
              ("rows-a", "task", _at(3), {"action": "abandon", "task_id": "task-big", "epoch": "big-open",
                                        "task_epoch": "big-open"})]
    # A filing transaction reads the record after the replay wrote the session's events to it,
    # so the first terminal act is read from the table: the same rows are in the record here.
    assert store.insert_rows("events", [
        {**_event(event_id, session, kind, 0, ""), "time": moment, "fields": json.dumps(fields)}
        for event_id, kind, moment, fields in events])["inserted"] == len(events)
    statements = []
    conn = store.open_record()
    try:
        conn.set_trace_callback(statements.append)
        sync._file_task_rows(conn, store.origin_id(), session, events)
        conn.set_trace_callback(None)
        updates = [s for s in statements if s.lstrip().upper().startswith("UPDATE TASKS")]
        assert len(updates) == 3
        for sql in updates:
            steps = _tasks_plan_steps(conn, sql)
            assert _uses_epoch_index(steps), (sql, steps)
        assert conn.execute("SELECT status, weight_class FROM tasks WHERE epoch = 'rows-open'").fetchone() == (
            "resolved", "SUBSTANTIVE")
    finally:
        conn.rollback()
        conn.close()


def test_file_session_runs_no_tasks_query_inside_write_transaction(record, monkeypatch):
    filed = FiledStatements(monkeypatch)

    assert sync.materialize([BIG])["committed"] is True

    assert filed.tasks_statements_in_file_session() == []
    keys = _contour_keys(BIG)
    assert len(keys) == BIG_EVENTS and {k[1] for k in keys} == {"task-big"}


def test_file_session_falls_back_inside_transaction_on_outside_miss(record, monkeypatch):
    """A task row filed after the outside read is still found, by the indexed lookup inside."""
    late = "late-session"
    assert store.insert_rows("events", [
        _event("late-open", late, "task", 0, '{"action":"open","task_id":"task-late"}'),
        _event("late-cont", late, "task", 1, '{"action":"continue","task_id":"task-later","epoch":"late-later"}'),
        _event("late-spawn", late, "spawn", 1, '{"task_epoch":"late-later"}', child="late-kid")])["inserted"] == 3
    assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": "task-late", "epoch": "late-open",
                                        "status": "open", "synthetic": 0, "opened_at": _at(0)}])["inserted"] == 1
    real_read = sync._read_outside
    reads = []

    def read_then_file_row(task_rows, session):
        read = real_read(task_rows, session)
        if not task_rows and session == late:
            reads.append(read)
            assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": "task-later",
                                                "epoch": "late-later", "status": "open", "synthetic": 0,
                                                "weight_class": "SUBSTANTIVE", "opened_at": _at(1)}])["inserted"] == 1
        return read
    monkeypatch.setattr(sync, "_read_outside", read_then_file_row)

    assert sync.materialize([late])["committed"] is True

    assert reads and "late-later" not in reads[0]["task_keys"] and "late-open" in reads[0]["task_keys"]
    assert ("late-spawn", "task-later", "late-later", "SUBSTANTIVE") in _contour_keys(late)


def test_child_session_and_subagents_filed_without_tasks_query_inside_write_transaction(monkeypatch):
    """A child session with no task open of its own takes its key from its parent, and each
    session's subagent contours take the session's key: neither looks a task row up inside the
    transaction once the outside read holds them."""
    parent, child = "kin-parent", "kin-child"
    _put_task("task-spawned", "kin-spawned", "SMALL")
    assert store.insert_rows("events", [
        _event("kin-open", parent, "task", 0, '{"action":"open","task_id":"task-kin"}'),
        _event("kin-weigh", parent, "command", 1, '{"task_epoch":"kin-open","weight_class":"SUBSTANTIVE"}'),
        _event("kin-cont", parent, "task", 2, '{"action":"continue","task_id":"task-spawned","epoch":"kin-spawned"}'),
        _event("kin-spawn", parent, "spawn", 2, '{"task_epoch":"kin-spawned"}', child=child),
        _event("kin-child-s", child, "session", 3, '{"parent_session":"%s","depth":1}' % parent),
        _event("kin-child-cmd", child, "command", 4, "{}")])["inserted"] == 6
    filed = _file_with_subagents(monkeypatch, child)

    assert filed.tasks_statements_in_file_session() == []
    assert ("kin-parent/agent-1", "task-kin", "kin-open", "SUBSTANTIVE") in _contour_keys(parent)
    assert ("kin-child/agent-1", "task-spawned", "kin-spawned", "SMALL") in _contour_keys(child)
    assert _session_epoch(child) == "kin-spawned"


def _put_task(task_id: str, epoch: str, weight: str) -> None:
    assert store.insert_rows("tasks", [{"origin": store.origin_id(), "task_id": task_id, "epoch": epoch,
                                        "status": "open", "synthetic": 0, "weight_class": weight,
                                        "opened_at": _at(0)}])["inserted"] == 1


def _file_with_subagents(monkeypatch, session: str) -> FiledStatements:
    """Materialize `session` (and its parent) with one subagent contour per session, tracing the
    statements of every write transaction."""
    monkeypatch.setattr(sync, "subagent_contours", lambda s: [f"{s}/agent-1"])
    filed = FiledStatements(monkeypatch)
    assert sync.materialize([session])["committed"] is True
    return filed


def _session_epoch(session: str) -> "str | None":
    conn = store.open_record()
    try:
        row = conn.execute("SELECT task_epoch FROM sessions WHERE session_id = ?", (session,)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def test_child_key_from_parent_opens_filed_without_tasks_query_inside_write_transaction(monkeypatch):
    """A spawn that names no epoch: the child takes the parent's task opened latest at or before
    the spawn, read before the transaction with the parent's other opens."""
    parent, child = "pop-parent", "pop-child"
    assert store.insert_rows("events", [
        _event("pop-early", parent, "task", 0, '{"action":"open","task_id":"task-early"}'),
        _event("pop-spawn", parent, "spawn", 5, "{}", child=child),
        _event("pop-late", parent, "task", 10, '{"action":"open","task_id":"task-late"}'),
        _event("pop-child-s", child, "session", 6, '{"parent_session":"%s","depth":1}' % parent)])["inserted"] == 4

    filed = _file_with_subagents(monkeypatch, child)

    assert filed.tasks_statements_in_file_session() == []
    assert _session_epoch(child) == "pop-early"
    assert ("pop-child/agent-1", "task-early", "pop-early", None) in _contour_keys(child)


def test_session_row_keys_filed_without_tasks_query_inside_write_transaction(monkeypatch):
    """A session with no task open of its own whose session row already holds a key (from an
    earlier sync or the importer), and its child that takes that key: both are read ahead."""
    parent, child = "row-parent", "row-child"
    _put_task("task-row", "row-epoch", "SUBSTANTIVE")
    assert store.insert_rows("sessions", [{"session_id": parent, "role": "root", "depth": 0,
                                           "task_origin": store.origin_id(), "task_id": "task-row",
                                           "task_epoch": "row-epoch"}])["inserted"] == 1
    assert store.insert_rows("events", [
        _event("row-parent-s", parent, "session", 0, '{"depth":0}'),
        _event("row-child-s", child, "session", 1, '{"parent_session":"%s","depth":1}' % parent)])["inserted"] == 2

    filed = _file_with_subagents(monkeypatch, child)

    assert filed.tasks_statements_in_file_session() == []
    assert _session_epoch(child) == "row-epoch"
    for session in (parent, child):
        assert (f"{session}/agent-1", "task-row", "row-epoch", "SUBSTANTIVE") in _contour_keys(session)


SCALE = "scale-session"
SCALE_SPAWNS = 1000
SCALE_TASKS = 20_000
SCALE_EPOCHS = 50


def test_file_session_at_scale_runs_no_tasks_query_inside_write_transaction(monkeypatch):
    """At production scale (the live record held 21k tasks rows and sessions with 1100-1300 spawn
    and judge events), the transaction that files the session's contours touches no tasks row."""
    origin = store.origin_id()
    tasks = [{"origin": origin, "task_id": f"task-{n:05d}", "epoch": f"epoch-{n:05d}",
              # The epochs the root continues by turns are open until its binding moves.
              "status": "open" if n % (SCALE_TASKS // SCALE_EPOCHS) == 0 else "resolved",
              "synthetic": 0, "weight_class": "SUBSTANTIVE" if n % 2 else "SMALL", "opened_at": _at(n)}
             for n in range(SCALE_TASKS)]
    assert store.insert_rows("tasks", tasks)["inserted"] == SCALE_TASKS
    named = [f"epoch-{n * (SCALE_TASKS // SCALE_EPOCHS):05d}" for n in range(SCALE_EPOCHS)]
    step = SCALE_TASKS // SCALE_EPOCHS
    group = SCALE_SPAWNS // SCALE_EPOCHS
    assert step * SCALE_EPOCHS == SCALE_TASKS and group * SCALE_EPOCHS == SCALE_SPAWNS

    def continued(g: int) -> str:
        return '{"action":"continue","task_id":"task-%05d","epoch":"%s"}' % (step * g, named[g])

    # Each named epoch opens at `step * g`; the root attaches itself to it by an explicit
    # continuation after that opening and before the group of spawns that name it. A stamp
    # alone is no evidence of a binding.
    events = [_event("scale-s", SCALE, "session", 0, '{"depth":0}')]
    for g, epoch in enumerate(named):
        events.append(_event(f"scale-cont-{g:02d}", SCALE, "task", step * g + 0.5, continued(g)))
        events += [_event(f"scale-{g * group + j:05d}", SCALE, "spawn", step * g + 1 + j,
                         '{"task_epoch":"%s"}' % epoch, child=f"scale-kid-{g * group + j}") for j in range(group)]
    moved = step * 6
    events += [
        # A continuation recorded before its epoch opened attaches the root to nothing until a
        # valid continuation: a launch stamped with the epoch before it is the work of no task.
        _event("scale-early-cont", SCALE, "task", step * 5 - 10, continued(5)),
        _event("scale-early-spawn", SCALE, "spawn", step * 5 - 5, '{"task_epoch":"%s"}' % named[5],
               child="scale-early-kid"),
        # a launch after the root abandoned the epoch is the work of no task
        _event("scale-late-abandon", SCALE, "task", moved + 100,
               '{"action":"abandon","task_id":"task-%05d","epoch":"%s","task_epoch":"%s"}' % (moved, named[6], named[6])),
        _event("scale-late-spawn", SCALE, "spawn", moved + 101, '{"task_epoch":"%s"}' % named[6],
               child="scale-late-kid")]
    assert store.insert_rows("events", events)["inserted"] == len(events)
    filed = FiledStatements(monkeypatch)

    assert sync.materialize([SCALE])["committed"] is True

    assert filed.tasks_statements_in_file_session() == []
    keys = _contour_keys(SCALE)
    assert len(keys) == SCALE_SPAWNS + 2
    assert {k[0]: k[1:] for k in keys if k[1] is None} == {
        "scale-early-spawn": (None, None, None), "scale-late-spawn": (None, None, None)}
    keyed = [k for k in keys if k[1] is not None]
    assert len(keyed) == SCALE_SPAWNS
    assert {k[2] for k in keyed} == set(named) and all(k[3] is not None for k in keyed)
    conn = store.open_record()
    try:
        # The abandon the root recorded when its binding moved ended that epoch alone, at its time.
        assert conn.execute(
            "SELECT status, ended_at FROM tasks WHERE origin = ? AND task_id = ? AND epoch = ?",
            (origin, "task-%05d" % moved, named[6])).fetchone() == ("abandoned", _at(moved + 100))
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'open'").fetchone()[0] == SCALE_EPOCHS - 1
    finally:
        conn.close()


# --- PR 12: the checkpoint pass out of the transaction, the runner bounding the WAL -----------
#
# The live failure shape, from stage 31's measurement on a live-shape copy: with the WAL
# accumulated to thousands of pages under a reader whose read transaction blocked every
# checkpoint reset, a COMMIT that ran the checkpoint pass inside the transaction held the
# write lock 6840.311 ms (the control), where the same shape with the pass outside every
# transaction held it max 155.902 ms. The tests below rebuild that shape on the tmp record
# and pin both properties of the fix. The pass cost rides the fake clock inside the COMMIT
# statement, where SQLite runs it, gated on the connection's own PRAGMA wal_autocheckpoint:
# the production configuration (0) pays nothing, the control configuration (200, the pr11
# bound PR 12 replaced) pays the measured seconds — so no test asserts a wall-clock.

_ACCUMULATE_ROWS = 300
_ACCUMULATE_PAD = 6 * 1024
_CONTROL_WAL_PAGES = 200
_CONTROL_PASS_COST_S = 6.840311  # stage 31 measured the control's in-COMMIT pass at 6840.311 ms


def _anchor_and_reader():
    """An open connection that keeps any connection close from folding the WAL back into the
    record, and a read transaction taken before the accumulation: the reader's snapshot blocks
    every checkpoint reset, so the accumulated frames stay in the WAL (the live shape)."""
    anchor = store.open_record()
    assert anchor is not None
    reader = sqlite3.connect(str(store.record_path()))
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM events").fetchone()
    return anchor, reader


def _accumulate_wal() -> None:
    """Grow the WAL to hundreds of pages through the real store code: WAL_AUTOCHECKPOINT_PAGES
    is 0, so no COMMIT runs a pass, no sync is running, so no runner exists, and the anchor
    connection held by the caller keeps the last close from folding the WAL back. Each row is a
    check event whose reason holds the pad: a member the export's allowlist classifies, of the
    size the row had, so the frames written to the WAL are the same."""
    pad = '{"reason":"%s"}' % ("x" * _ACCUMULATE_PAD)
    rows = [_event(f"walfill-{n:04d}", "walfill", "check", n, pad) for n in range(_ACCUMULATE_ROWS)]
    assert store.insert_rows("events", rows)["inserted"] == _ACCUMULATE_ROWS


class _InCommitPassCost:
    """The wrapper the fake clock pays the pass through: a connection whose own
    PRAGMA wal_autocheckpoint is not 0 runs the checkpoint pass inside its COMMIT, and on the
    accumulated WAL that pass held the write lock for seconds (stage 31's 6840.311 ms). The
    cost lands on the fake clock inside the COMMIT statement, where SQLite runs it; the
    production constant 0 keeps every COMMIT free of it."""

    def __init__(self, conn, clock):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_clock", clock)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_conn"), name, value)

    def execute(self, sql, *args):
        conn = object.__getattribute__(self, "_conn")
        if sql.strip().upper() == "COMMIT" and conn.execute(
                "PRAGMA wal_autocheckpoint").fetchone()[0] != 0:
            object.__getattribute__(self, "_clock")[0] += _CONTROL_PASS_COST_S
        return conn.execute(sql, *args)


def test_sync_hold_on_accumulated_wal_stays_inside_the_bound_where_control_breaks_it(live_env, monkeypatch):
    """Property one of PR 12: on the live shape — a WAL accumulated to hundreds of pages under
    a reader that blocks every reset — a sync's write transactions stay inside the 5000 ms
    acceptance bound, where the control configuration (wal_autocheckpoint=200, the in-COMMIT
    pass, its cost the 6840.311 ms stage 31 measured on the same shape) breaks it. The control
    sync also shows the runner's active gate: a control runner does nothing, zero passes."""
    clock = [0.0]
    monkeypatch.setattr(store, "_hold_clock", lambda: clock[0])
    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *a, **k: _InCommitPassCost(real_connect(*a, **k), clock))
    anchor, reader = _anchor_and_reader()
    try:
        _accumulate_wal()
        assert os.path.getsize(str(store.record_path()) + "-wal") >= 1024 * 1024

        with monkeypatch.context() as control:
            control.setattr(store, "WAL_AUTOCHECKPOINT_PAGES", _CONTROL_WAL_PAGES)
            _emit("s-control")
            sync.run("s-control")

        reader.rollback()
        reader.close()
        _emit("s-outside")
        sync.run("s-outside")
    finally:
        anchor.close()

    control_end, outside_end = (e["fields"] for e in _own(sync.SYNC_END))
    assert control_end["max_lock_hold_ms"] > 5000.0
    assert control_end["checkpoint_passes"] == 0
    assert outside_end["max_lock_hold_ms"] <= 5000.0


def test_checkpoint_runner_copies_the_accumulated_wal_into_the_record(live_env, monkeypatch):
    """Property two of PR 12: with the in-COMMIT pass off, the runner is the only mechanism
    that bounds the WAL. After a sync against an accumulated WAL (nothing else could copy it:
    the anchor connection stays open, so no close folds it), the sync.end carries the runner's
    pass count — at least one, stop() always runs a final pass, so the count is observable
    without waiting a wall-clock period — and the accumulated pages are in the record, not
    left in the WAL: the main file grew by the backlog."""
    anchor = store.open_record()
    assert anchor is not None
    try:
        _accumulate_wal()
        assert os.path.getsize(str(store.record_path()) + "-wal") >= 1024 * 1024
        before = os.path.getsize(str(store.record_path()))

        _emit("s-copy")
        sync.run("s-copy")

        after = os.path.getsize(str(store.record_path()))
    finally:
        anchor.close()

    [end] = (e["fields"] for e in _own(sync.SYNC_END))
    assert end["checkpoint_passes"] >= 1
    assert after - before >= 1024 * 1024


# --- PR 13: the runner's pacing bounds the disk-I/O coupling --------------------------------
#
# Stage 34's fresh-window judge confirmed the disk-I/O coupling on the live record (a pass's
# page I/O and a sync's COMMIT fsyncs serialize on the disk even though the pass never takes
# the write lock) and stage 35 measured the pacing candidates on a live-shape copy: at the
# chosen period (10 s) a sync's writes end between passes, where the 1 s control broke the
# 5000 ms acceptance bound (7396.959 ms). The invariant below is the deterministic half of
# that property: the runner's loop waits the chosen period between passes (observed on a
# fake clock), so a pass's I/O window starts inside a sync's write phase at most once per
# CHECKPOINT_PERIOD_S of that phase, and checkpointing still runs after the syncs end (the
# production sync's stop() yields the final pass; the driven loop keeps passing past the
# phase). The hold bound itself stays where the stage 35 measurement and the stage 38 live
# judge read it.

_COMMIT_COST_S = 0.5  # one COMMIT's fake-clock cost: a sync's write phase spans fake seconds


class _CommitCost:
    """Every COMMIT pays a cost on the fake clock, so a sync's write phase spans
    fake-clock seconds the runner's passes are counted against."""

    def __init__(self, conn, clock):
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_clock", clock)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_conn"), name, value)

    def execute(self, sql, *args):
        if sql.strip().upper() == "COMMIT":
            object.__getattribute__(self, "_clock")[0] += _COMMIT_COST_S
        return object.__getattribute__(self, "_conn").execute(sql, *args)


class _DrivenStopEvent:
    """A stop event for driving the runner's loop synchronously in the test thread: wait()
    records the timeout the loop passes (the pacing under test) and advances the fake clock
    by it, and the event sets itself after a fixed number of waits, so run() returns without
    a real sleep or a background thread."""

    def __init__(self, clock, waits, after_waits=4):
        self._clock = clock
        self._waits = waits
        self._after_waits = after_waits
        self._stopped = False

    def is_set(self):
        return self._stopped

    def set(self):
        self._stopped = True

    def wait(self, timeout=None):
        self._waits.append(timeout)
        self._clock[0] += timeout
        if len(self._waits) >= self._after_waits:
            self._stopped = True
        return self._stopped


def test_pacing_bounds_pass_overlap_with_a_syncs_write_phase(live_env, monkeypatch):
    """PR 13's invariant, the deterministic half: while the runner is active at the chosen
    pacing, a pass's I/O window starts inside a sync's write phase at most once per
    CHECKPOINT_PERIOD_S of that phase — the disk-I/O coupling the pacing bounds, the
    lock-level claim of PR 12 being true but not the whole story — and checkpointing still
    runs after the syncs end. The sync's write phase is driven on the fake clock (its COMMITs
    pay a fixed cost) and the runner's loop is driven synchronously against the same clock,
    so no assertion reads a wall-clock duration; the hold bound stays where the stage 35
    measurement and the stage 38 live judge read it."""
    clock = [0.0]
    monkeypatch.setattr(store, "_hold_clock", lambda: clock[0])
    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect",
                        lambda *a, **k: _CommitCost(real_connect(*a, **k), clock))
    anchor, reader = _anchor_and_reader()
    try:
        _accumulate_wal()
        assert os.path.getsize(str(store.record_path()) + "-wal") >= 1024 * 1024
        reader.rollback()
        reader.close()

        # the production flow: a real sync with its runner, whose stop() yields the final
        # pass — checkpointing still runs after the syncs end
        _emit("s-paced")
        write_began = clock[0]
        sync.run("s-paced")
        write_ended = clock[0]
    finally:
        anchor.close()

    [end] = (e["fields"] for e in _own(sync.SYNC_END))
    assert end["checkpoint_passes"] >= 1
    assert write_ended - write_began > 0  # the write phase spans fake-clock seconds

    # the driven loop: the same runner code, run synchronously from the write phase's start
    # on the fake clock, its waits recorded — the pacing itself
    clock[0] = write_began
    waits, pass_starts = [], []
    runner = store.CheckpointRunner()
    with monkeypatch.context() as driven:
        real_one_pass = store.CheckpointRunner._one_pass

        def recording_one_pass(runner_self):
            pass_starts.append(clock[0])
            return real_one_pass(runner_self)

        driven.setattr(store.CheckpointRunner, "_one_pass", recording_one_pass)
        runner._stop_event = _DrivenStopEvent(clock, waits)
        runner.run()

    assert waits, "the runner never waited"
    assert all(timeout == store.CHECKPOINT_PERIOD_S for timeout in waits), waits
    gaps = [later - earlier for earlier, later in zip(pass_starts, pass_starts[1:])]
    assert all(gap >= store.CHECKPOINT_PERIOD_S for gap in gaps), gaps
    # the pacing bound: at most one pass window per period of the sync's write phase
    inside = [t for t in pass_starts if write_began <= t <= write_ended]
    per_period = int((write_ended - write_began) // store.CHECKPOINT_PERIOD_S) + 1
    assert len(inside) <= per_period, (inside, per_period)
    # checkpointing still runs after the syncs end: the first pass past the phase lands
    # within one period of its end
    after = [t for t in pass_starts if t > write_ended]
    assert after and after[0] - write_ended <= store.CHECKPOINT_PERIOD_S, after
