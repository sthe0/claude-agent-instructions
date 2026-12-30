"""Export, merge and round-trip check between machines' telemetry records (lib/telemetry/portability.py).

Every record is built under tmp_path: the conftest points the live record at a per-test path,
and the other machines' records are scratch records beside it."""
from __future__ import annotations

import ast
import contextlib
import gzip
import hashlib
import itertools
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import tracemalloc
import uuid
from pathlib import Path

import pytest

import telemetry
from lib import config_root, opencode_cost
from lib.telemetry import allowlist, cause, emit, importer, live, portability, store, sync, tables
from telemetry_import_support import world  # noqa: F401  (fixture)

T1, T2, T3 = "2026-03-01T10:00:00.000000+00:00", "2026-03-02T10:00:00.000000+00:00", "2026-03-03T10:00:00.000000+00:00"


class Rec:
    """A record of one machine: its path, a writable connection and its origin."""

    def __init__(self, path: Path, conn=None):
        self.path = path
        self.conn = conn or store.open_scratch(path)
        self.origin = store.record_origin(self.conn)

    def put(self, table: str, *rows, mode: str = "ignore") -> None:
        store.merge_rows(self.conn, table, rows, portability.MERGE_KEYS[table], mode)

    def set(self, table: str, *rows) -> None:
        self.put(table, *rows, mode="upsert")

    def rows(self, sql: str, *args) -> list:
        return [tuple(r) for r in self.conn.execute(sql, args)]

    def counts(self) -> dict:
        return store.table_counts(self.conn, [t for t in portability.MERGE_KEYS if t in store.table_names(self.conn)])

    def export(self, name: str, taken_at: "str | None" = None, with_text: bool = False) -> Path:
        out = self.path.parent / f"{name}.jsonl.gz"
        portability.export(self.path, out, with_text=with_text, taken_at=taken_at)
        return out

    def merge(self, export: Path) -> dict:
        return portability.merge(self.conn, export)


@pytest.fixture
def records(tmp_path):
    made = []

    def make(name: str) -> Rec:
        rec = Rec(tmp_path / f"{name}.sqlite")
        made.append(rec)
        return rec
    yield make
    for rec in made:
        rec.conn.close()


@pytest.fixture
def live_record():
    """The record at the conftest's per-test live path, built by the store's own creation path."""
    conn = store.open_for_merge()
    rec = Rec(config_root.telemetry_db(), conn)
    yield rec
    conn.close()


def task(origin, task_id="t", epoch=None, **extra) -> dict:
    """An open task row. The epoch is the id of the opening event, so each task opens by its own
    unless the test names one."""
    return {"origin": origin, "task_id": task_id, "epoch": epoch or f"{task_id}-open",
            "status": "open", **extra}


def key(origin, task_id="t", epoch=None) -> dict:
    return {"task_origin": origin, "task_id": task_id, "task_epoch": epoch or f"{task_id}-open"}


def session(session_id, origin, task_key=None, **extra) -> dict:
    return {"session_id": session_id, "origin": origin, **(task_key or {}), **extra}


def event(event_id, session_id, kind="gate", provenance="live", **extra) -> dict:
    return {"event_id": event_id, "session_id": session_id, "kind": kind, "provenance": provenance,
            "time": "2026-03-01T10:00:00Z", **extra}


def loss(session_id, mode="torn_event", count=1) -> dict:
    return {"session_id": session_id, "loss_mode": mode, "loss_mode_table_version": tables.load("loss_modes").version,
            "count": count}


def populate(rec: Rec, tag: str = "a") -> None:
    """One row in most structured tables, and one text artifact, all of `rec`'s origin."""
    o = rec.origin
    rec.put("tasks", task(o, f"{tag}-task"))
    rec.put("sessions", session(f"{tag}-s", o, key(o, f"{tag}-task"), core_head="h1"))
    rec.put("contours", {"contour_id": f"{tag}-c", "parent_session": f"{tag}-s", **key(o, f"{tag}-task")})
    rec.put("events", event(f"{tag}-e1", f"{tag}-s"), event(f"{tag}-e2", f"{tag}-s", provenance="imported"))
    rec.put("stages", {**key(o, f"{tag}-task"), "stage_index": 1, "status": "open"})
    rec.put("token_usage", {"message_id": f"{tag}-m", "session_id": f"{tag}-s", **key(o, f"{tag}-task"),
                            "input_tokens": 3})
    rec.put("losses", loss(f"{tag}-s"))
    rec.put("artifacts", {"sha256": hashlib.sha256(tag.encode()).hexdigest(), "kind": "plan",
                          **key(o, f"{tag}-task"), "text": f"secret text {tag}"})


def export_lines(path: Path) -> "tuple[dict, list]":
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        lines = [json.loads(line) for line in handle]
    return lines[0], lines[1:]


def rewrite_export(path: Path, header_change=None, row_change=None, out: "Path | None" = None) -> None:
    """Change an export in place, or write the changed copy to `out` and keep the source."""
    header, lines = export_lines(path)
    if header_change:
        header_change(header)
    if row_change:
        for line in lines:
            row_change(line)
    (out or path).unlink(missing_ok=True)
    with gzip.open(out or path, "wt", encoding="utf-8") as handle:
        for obj in [header, *lines]:
            handle.write(json.dumps(obj) + "\n")


def repeat_export_row(path: Path, table: str, **change) -> None:
    """Write the export's last `table` row a second time, the copy's row changed by `change`,
    where the table's lines stand."""
    header, lines = export_lines(path)
    index = max(i for i, line in enumerate(lines) if line["table"] == table)
    copy = json.loads(json.dumps(lines[index]))
    copy["row"].update(change)
    lines.insert(index + 1, copy)
    header["counts"][table] += 1
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for obj in [header, *lines]:
            handle.write(json.dumps(obj) + "\n")


def file_state(root: Path, skip: "Path | None" = None) -> dict:
    state = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and (skip is None or skip not in path.parents):
            state[str(path)] = (path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())
    return state


def digest(path: Path) -> "tuple[int, str]":
    return path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest()


# --- export ------------------------------------------------------------------------

def test_export_without_text_flag_has_no_text_rows(records, live_record, tmp_path):
    a = records("a")
    populate(a)
    header, lines = export_lines(a.export("plain"))
    assert "artifacts" not in header["counts"] and not header["with_text"]
    assert not [line for line in lines if line["table"] == "artifacts"]
    assert not [line for line in lines if "secret text" in json.dumps(line)]
    header, lines = export_lines(a.export("text", with_text=True))
    texts = [line["row"] for line in lines if line["table"] == "artifacts"]
    assert header["counts"]["artifacts"] == 1 and texts and "artifact_id" not in texts[0]
    populate(live_record)
    live_record.conn.close()
    result = portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())
    assert result["ok"] and result["text_rows"] == 0


def test_export_file_mode_0600(records):
    a = records("a")
    populate(a)
    previous = os.umask(0o022)
    try:
        out = a.export("mode")
    finally:
        os.umask(previous)
    assert out.stat().st_mode & 0o777 == 0o600


def test_origin_is_random_not_hostname(records):
    a, b = records("a"), records("b")
    host = socket.gethostname()
    for origin in (a.origin, b.origin):
        assert uuid.UUID(origin).version == 4
        assert host not in origin
        assert origin not in {str(uuid.uuid5(ns, host)) for ns in (uuid.NAMESPACE_DNS, uuid.NAMESPACE_URL)}
    assert a.origin != b.origin
    header, _ = export_lines(a.export("origin"))
    assert header["origin"] == a.origin


def test_export_leaves_live_record_unchanged(live_record, tmp_path):
    populate(live_record)
    live_record.conn.close()
    record = config_root.telemetry_db()
    before = file_state(record.parent)
    portability.export(record, tmp_path / "out.jsonl.gz")
    assert file_state(record.parent) == before


# --- merge keys --------------------------------------------------------------------

def test_merge_keys_equal_the_identity_table():
    assert portability.MERGE_KEYS == {
        "tasks": ("origin", "task_id", "epoch"),
        "sessions": ("session_id",), "contours": ("contour_id",), "events": ("event_id",),
        "stages": ("task_origin", "task_id", "task_epoch", "stage_index"),
        "difficulties": ("difficulty_id",), "reviews": ("review_id",), "spawns": ("spawn_id",),
        "token_usage": ("message_id",), "compactions": ("compaction_id",), "context_births": ("birth_id",),
        "judge_usage": ("usage_id",), "causes": ("cause_id",), "losses": ("session_id", "loss_mode"),
        "standing_surface": ("origin", "core_head"), "artifacts": ("sha256",)}
    upsert = {"tasks", "sessions", "contours", "stages", "reviews", "spawns", "difficulties", "token_usage",
              "losses", "standing_surface"}
    assert portability.MERGE_MODE == {t: "upsert" if t in upsert else "ignore" for t in portability.MERGE_KEYS}


def test_every_table_has_a_merge_key_or_is_local_only(records):
    a = records("a")
    names = set(store.table_names(a.conn))
    assert store.applied_migrations(a.conn) == [m[0] for m in store._migration_files()]
    keyed, local = set(portability.MERGE_KEYS), set(portability.LOCAL_ONLY)
    assert not keyed & local
    assert names <= keyed | local, sorted(names - keyed - local)
    assert keyed <= names and set(portability.MERGE_MODE) == keyed and set(portability.ROW_ORIGIN) == keyed
    assert set(portability.MERGE_MODE.values()) <= {"ignore", "upsert"}
    version_columns = {c for t in names for c in store.table_columns(a.conn, t) if c.endswith("_table_version")}
    assert version_columns == set(portability.VERSION_COLUMNS)
    a.conn.execute("CREATE TABLE added_later (x TEXT)")
    with pytest.raises(portability.Refused, match="added_later"):
        a.export("undeclared")


# --- merge -------------------------------------------------------------------------

def test_import_into_second_record_same_structured_counts(live_record, tmp_path):
    populate(live_record, "a")
    populate(live_record, "b")
    expected = {t: n for t, n in live_record.counts().items() if t not in portability.TEXT_TABLES}
    live_record.conn.close()
    result = portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())
    assert result["ok"] and not result["mismatches"]
    assert {t: n for t, n in result["first_merge_added"].items()} == {t: n for t, n in expected.items() if n}
    second = sqlite3.connect(tmp_path / "D" / "second.sqlite")
    try:
        assert store.table_counts(second, expected) == expected
    finally:
        second.close()


def test_reimport_adds_no_row(records):
    a, b = records("a"), records("b")
    populate(a)
    export = a.export("e", T1, with_text=True)
    first = b.merge(export)
    counts = b.counts()
    assert first["added"] and b.merge(export)["added"] == {} and b.counts() == counts
    assert a.merge(export)["added"] == {}


def test_merge_keeps_unrelated_same_slug_tasks_of_two_origins_apart(records):
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "slug", "a-open-1"), task(a.origin, "slug", "a-open-2"))
    b.put("tasks", task(b.origin, "slug", "b-open-1"))
    b.merge(a.export("a", T1))
    assert sorted(b.rows("SELECT origin, epoch FROM tasks WHERE task_id = 'slug'")) == sorted(
        [(a.origin, "a-open-1"), (a.origin, "a-open-2"), (b.origin, "b-open-1")])
    a.merge(b.export("b", T1))
    assert len(a.rows("SELECT 1 FROM tasks WHERE task_id = 'slug'")) == 3


def test_import_refuses_unknown_table_version(records):
    a, b = records("a"), records("b")
    populate(a)
    header_bad = a.export("header", T1)
    rewrite_export(header_bad, header_change=lambda h: h["table_versions"].update(loss_modes=999))
    row_bad = a.export("row", T2)
    rewrite_export(row_bad, row_change=lambda line: line["row"].update(role_table_version=998)
                   if line["table"] == "sessions" else None)
    before = b.counts()
    with pytest.raises(portability.Refused, match="999.*loss_modes"):
        b.merge(header_bad)
    with pytest.raises(portability.Refused, match="998.*roles"):
        b.merge(row_bad)
    assert b.counts() == before
    assert telemetry.main(["merge", str(header_bad)]) == 2


def test_import_accepts_an_older_version_in_the_snapshot_history(records):
    current = tables.load("loss_modes").version
    older = min(int(v) for v in tables.snapshot()["loss_modes"])
    assert older < current
    a, b = records("a"), records("b")
    a.put("sessions", session("s", a.origin))
    a.put("losses", {**loss("s"), "loss_mode_table_version": older})
    export = a.export("old", T1)
    rewrite_export(export, header_change=lambda h: h["table_versions"].update(loss_modes=older))
    b.merge(export)
    assert b.rows("SELECT loss_mode_table_version FROM losses") == [(older,)]


def test_merge_drops_an_imported_row_a_live_row_back_references(records):
    for live_first in (True, False):
        for kind in ("gate", "spawn"):
            holder, liver, target = records(f"h-{kind}-{live_first}"), records(f"l-{kind}-{live_first}"), \
                records(f"t-{kind}-{live_first}")
            imported_id = str(uuid.uuid4())
            holder.put("sessions", session("old", holder.origin))
            liver.put("sessions", session("new", liver.origin))
            if kind == "gate":
                holder.put("events", event(imported_id, "old", provenance="imported"))
                liver.put("events", event("live-1", "new", backref_id=imported_id))
            else:
                holder.put("events", event(imported_id, "old", kind="spawn_cost", provenance="imported",
                                           child_session_id="child"))
                liver.put("events", event("live-1", "new", kind="spawn", child_session_id="child"))
            exports = [liver.export(f"live-{kind}-{live_first}", T1),
                       holder.export(f"imported-{kind}-{live_first}", T1)]
            for export in exports if live_first else exports[::-1]:
                target.merge(export)
            assert target.rows("SELECT event_id FROM events ORDER BY event_id") == [("live-1",)], (kind, live_first)


def test_merge_two_exports_of_one_machine_taken_at_different_times(records):
    a = records("a")
    o = a.origin
    a.put("tasks", task(o, "t1"), task(o, "t2"))
    a.put("sessions", session("s", o, key(o, "t1"), core_head="h1"))
    a.put("contours", {"contour_id": "c", "parent_session": "s", **key(o, "t1")})
    a.put("token_usage", {"message_id": "m", "session_id": "s", **key(o, "t1"), "input_tokens": 1})
    a.put("losses", loss("s", count=1), loss("s", "partial_session_before_first_live_event", 1))
    earlier = a.export("earlier", T1)
    a.set("sessions", session("s", o, key(o, "t2"), core_head="h2"))
    a.set("contours", {"contour_id": "c", "parent_session": "s", **key(o, "t2")})
    a.set("token_usage", {"message_id": "m", "session_id": "s", **key(o, "t2"), "input_tokens": 1})
    a.set("losses", loss("s", count=4), loss("s", "partial_session_before_first_live_event", 0))
    later = a.export("later", T2)
    for name, order in (("later-first", (later, earlier)), ("earlier-first", (earlier, later))):
        b = records(name)
        for export in order:
            b.merge(export)
        assert b.rows("SELECT core_head, task_id FROM sessions") == [("h2", "t2")], name
        assert b.rows("SELECT task_id FROM contours") == [("t2",)], name
        assert b.rows("SELECT task_id FROM token_usage") == [("t2",)], name
        assert sorted(b.rows("SELECT loss_mode, count FROM losses")) == [
            ("partial_session_before_first_live_event", 0), ("torn_event", 4)], name
        assert store.merge_watermark(b.conn, o) == T2


def test_merge_three_origins_keeps_the_newest_copy_of_each_origins_rows(records):
    x_seed, y, z = records("x-seed"), records("y"), records("z")
    z.put("sessions", session("zs", z.origin))
    z.put("losses", loss("zs", count=1))
    z1 = z.export("z1", T1)
    y.merge(z1)
    z.set("losses", loss("zs", count=5))
    z2 = z.export("z2", T2)
    y.put("sessions", session("ys", y.origin))
    y.put("losses", loss("ys", count=7))
    y1 = y.export("y1", T3)
    x_seed.conn.close()
    for index, order in enumerate(itertools.permutations((z1, z2, y1))):
        x = records(f"x{index}")
        for export in order:
            x.merge(export)
        assert sorted(x.rows("SELECT session_id, count FROM losses")) == [("ys", 7), ("zs", 5)], order


def test_merge_of_own_older_export_never_replaces_own_rows(records):
    a = records("a")
    a.put("sessions", session("s", a.origin, core_head="h1"))
    a.put("losses", loss("s", count=1))
    older = a.export("older", T1)
    a.set("sessions", session("s", a.origin, core_head="h2"))
    a.set("losses", loss("s", count=4))
    result = a.merge(older)
    assert not result["fresh"] and result["added"] == {}
    assert a.rows("SELECT core_head FROM sessions") == [("h2",)]
    assert a.rows("SELECT count FROM losses") == [(4,)]


def test_merge_of_own_older_export_restores_no_row_its_replay_deleted(world, tmp_path):
    conn = store.open_for_merge()
    rec = Rec(config_root.telemetry_db(), conn)
    source = tmp_path / "ledger.jsonl"
    sha = hashlib.sha256(b"line").hexdigest()
    imported_id = store.imported_row_id(str(source), 0, sha, rec.origin)
    rec.put("sessions", session("s", rec.origin))
    rec.put("events", event(imported_id, "s", provenance="imported"))
    older = rec.export("older", T1)
    world.live_event("s", "gate", "gate:plan", backref={"path": str(source), "offset": 0, "sha256": sha})
    assert world.replay("s")["superseded"] == 1
    assert not rec.rows("SELECT 1 FROM events WHERE event_id = ?", imported_id)
    rec.merge(older)
    assert not rec.rows("SELECT 1 FROM events WHERE event_id = ?", imported_id)
    conn.close()


def test_merge_refuses_an_epoch_two_tasks_of_the_export_share(records):
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "first", "E"), task(a.origin, "second", "E"))
    before = b.counts()
    with pytest.raises(portability.Refused, match="epoch 'E' names task .*first.* and .*second.* in this export"):
        b.merge(a.export("shared", T1))
    assert b.counts() == before


def test_merge_refuses_an_epoch_the_record_holds_under_another_task(records):
    """The refusal comes before any write: the export's other row, which the record lacks and
    which stands first, is not written either."""
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "new", "A-open"), task(a.origin, "other", "E"))
    b.put("tasks", task(b.origin, "held", "E"))
    before = b.counts()
    with pytest.raises(portability.Refused, match="epoch 'E' is the opening of task .*'held'.* in this "
                                                 "record and of .*'other'.* in the export"):
        b.merge(a.export("clash", T1))
    assert b.counts() == before


def test_merge_refuses_a_task_row_twice_in_one_export(records):
    """An export altered to carry one task and epoch twice, open and then abandoned, is not left to
    the storage to decide which of the two it keeps."""
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "t"))
    export = a.export("twice", T1)
    repeat_export_row(export, "tasks", status="abandoned", ended_at=T1)
    before = b.counts()
    with pytest.raises(portability.Refused, match=r"names task \('.*', 't'\) epoch 't-open' more than once"):
        b.merge(export)
    assert b.counts() == before


def test_merge_refuses_a_second_ending_of_an_ended_epoch(records):
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "t"))
    b.merge(a.export("open", T1))
    a.set("tasks", task(a.origin, "t", status="abandoned", ended_at=T1))
    b.merge(a.export("abandoned", T2))
    assert b.rows("SELECT status, ended_at FROM tasks") == [("abandoned", T1)]
    a.set("tasks", task(a.origin, "t", status="resolved", ended_at=T2))
    with pytest.raises(portability.Refused, match="is abandoned in this record and resolved in the export"):
        b.merge(a.export("resolved", T3))
    assert b.rows("SELECT status, ended_at FROM tasks") == [("abandoned", T1)]


def test_merge_keeps_the_ending_of_an_epoch_whatever_the_order_and_time_of_the_imports(records):
    """A record rebuilt from older events can be exported later than the record that saw the
    epoch end, and still show it open. The ending this record holds stays, and the ending an
    export carries arrives whether or not that export is the newer one."""
    a = records("a")
    a.put("tasks", task(a.origin, "t"))
    late_open = a.export("late-open", T3)
    a.set("tasks", task(a.origin, "t", status="abandoned", ended_at=T2))
    ended = a.export("ended", T2)
    for name, order in (("ending-first", (ended, late_open)), ("open-first", (late_open, ended))):
        b = records(name)
        for export in order:
            b.merge(export)
        assert b.rows("SELECT status, ended_at FROM tasks") == [("abandoned", T2)], name


def test_merge_writes_no_ending_a_row_of_another_origin_carries(records):
    """A record that imported another origin's task exports that row too. The export of that
    record is not the export of the row's own origin, and its row changes nothing here, the
    ending included: the epoch ends with an export of the origin that opened it."""
    a, relay, c = records("a"), records("relay"), records("c")
    a.put("tasks", task(a.origin, "t"))
    c.merge(a.export("open", T1))
    a.set("tasks", task(a.origin, "t", status="abandoned", ended_at=T2))
    relay.merge(a.export("ended", T2))
    assert relay.rows("SELECT status FROM tasks") == [("abandoned",)]
    c.merge(relay.export("relayed", T3))
    assert c.rows("SELECT status, ended_at FROM tasks") == [("open", None)]
    c.merge(a.export("ended-again", T2))
    assert c.rows("SELECT status, ended_at FROM tasks") == [("abandoned", T2)]


def test_merged_session_attaches_to_its_own_task_across_origins(records):
    a, b = records("a"), records("b")
    b.put("tasks", task(b.origin, "b-task"))
    a.put("tasks", task(a.origin, "a-task"))
    mine = key(a.origin, "a-task")
    rows = {
        "sessions": session("s", a.origin, mine),
        "contours": {"contour_id": "c", "parent_session": "s", **mine},
        "stages": {**mine, "stage_index": 1},
        "difficulties": {"difficulty_id": "d", "session_id": "s", **mine},
        "reviews": {"review_id": "r", "session_id": "s", **mine},
        "token_usage": {"message_id": "m", "session_id": "s", **mine},
        "context_births": {"birth_id": "cb", "session_id": "s", "kind": "spawn", **mine},
        "judge_usage": {"usage_id": "j", "session_id": "s", "has_usage": 0, **mine},
        "artifacts": {"sha256": "0" * 64, "text": "x", **mine},
    }
    with_task_key = {t for t in store.table_names(a.conn) if "task_origin" in store.table_columns(a.conn, t)}
    assert set(rows) == with_task_key
    for table, row in rows.items():
        a.put(table, row)
    b.merge(a.export("a", T1, with_text=True))
    for table in rows:
        assert b.rows(f"SELECT task_origin, task_id, task_epoch FROM {table}") == [
            (a.origin, "a-task", "a-task-open")], table


def test_merge_insert_runs_past_the_command_path_deadline(records, monkeypatch):
    monkeypatch.setattr(store, "DEADLINE_S", 0.25)
    a, b = records("a"), records("b")
    populate(a)
    export = a.export("e", T1)
    held, done = threading.Event(), threading.Event()

    def hold():
        other = sqlite3.connect(b.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        held.set()
        time.sleep(0.5)
        other.execute("COMMIT")
        other.close()
        done.set()
    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    started = time.monotonic()
    try:
        b.merge(export)
    finally:
        thread.join()
    assert time.monotonic() - started >= 0.4 and done.is_set()
    assert {t: n for t, n in b.counts().items() if n} == {t: n for t, n in a.counts().items()
                                                          if n and t not in portability.TEXT_TABLES}


# --- fixture causes ----------------------------------------------------------------

def _import_fixture_into(world, monkeypatch, path: Path) -> None:
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", str(path))
    world.run()


def _fixture_rows(rec: Rec) -> "list[dict]":
    """The rows of the fixture a record holds, column by column, in one fixed order."""
    cursor = rec.conn.execute("SELECT * FROM causes WHERE fixture_sha256 IS NOT NULL ORDER BY cause_id")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _two_records_with_the_fixture(world, monkeypatch, tmp_path) -> "tuple[Rec, Path, str]":
    """The fixture imported into two records, so that both hold its 235 rows under two origins,
    and an export of the first record. Returns the second record opened for a merge, the export
    and the origin the export is taken under."""
    first, second = tmp_path / "one" / "telemetry.sqlite", tmp_path / "two" / "telemetry.sqlite"
    _import_fixture_into(world, monkeypatch, first)
    _import_fixture_into(world, monkeypatch, second)
    export = tmp_path / "one.jsonl.gz"
    portability.export(first, export, taken_at=T1)
    return Rec(second, store.open_for_merge(second)), export, export_lines(export)[0]["origin"]


def test_merge_of_two_origins_keeps_235_fixture_causes(world, monkeypatch, tmp_path):
    """Each record that imported the fixture files its rows under the origin of its own import,
    so two records hold the same 235 rows under two origins. A merge of the one record's export
    into the other keeps the stored copy of every row, the origin of the receiving record
    included, and the one fixture revision the record holds; a merge of the export again
    changes nothing. A row of the fixture offered with other content under its identifiers is
    refused before any write."""
    rec, export, origin = _two_records_with_the_fixture(world, monkeypatch, tmp_path)
    try:
        assert store.record_origin(rec.conn) != origin
        assert store.fixture_revisions(rec.conn) == set(export_lines(export)[0]["fixture_sha256"])
        before = _fixture_rows(rec)
        assert len(before) == 235 and {row["origin"] for row in before} == {rec.origin}
        offered = [line["row"] for line in export_lines(export)[1] if line["table"] == "causes"]
        assert len(offered) == 235 and {row["origin"] for row in offered} == {origin}
        for _ in range(2):
            portability.merge(rec.conn, export)
            assert len(_fixture_rows(rec)) == 235 and _fixture_rows(rec) == before
        other = export.with_name("other-content.jsonl.gz")

        def other_content(line) -> None:
            if line["table"] == "causes" and line["row"]["fixture_row"] == 0:
                line["row"]["interval_minutes"] = 987654321
        rewrite_export(export, out=other, row_change=other_content)
        with pytest.raises(portability.Refused, match="immutable content conflicts"):
            portability.merge(rec.conn, other)
        assert _fixture_rows(rec) == before
    finally:
        rec.conn.close()


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("disk I/O error"), KeyboardInterrupt()],
                         ids=["write-error", "interrupt"])
def test_a_merge_that_fails_over_the_235_shared_fixture_rows_leaves_them_as_they_were(
        world, monkeypatch, tmp_path, failure):
    """The 235 rows two records share are written by a merge as rows it does not replace, two
    rows at a time; a row a merge leaves as it is is not held for undo, so of them none is held:
    only the row of the export the record lacks and the watermark are. A merge that fails before
    its writes are kept takes what it wrote back and leaves the rows as they were, in their
    places, under the origin of the receiving record; one that fails from the mark on leaves
    the export whole: the row the record lacked, its watermark, no row held for undo and no
    mark, and the 235 rows as they were. The source record and the export are left as they
    were, and the merge without a failure then stores the export whole."""
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 2)
    rec, export, origin = _two_records_with_the_fixture(world, monkeypatch, tmp_path)
    try:
        with _reopened(tmp_path / "one" / "telemetry.sqlite") as first:
            source = _all_rows(first)
        assert len(source["causes"]) == 235
        before, service, file = _all_rows(rec), _bookkeeping(rec), digest(export)
        assert len(before["causes"]) == 235 and service == ([], [], [])
        twin = tmp_path / "twin.sqlite"
        store.backup(rec.conn, twin)
        real = store._merge_transaction
        seen = []

        def recording(conn, work):
            value = real(conn, work)
            seen.append(conn.execute("SELECT 1 FROM merge_done").fetchone() is not None and
                         conn.execute("SELECT table_name, COUNT(*) FROM merge_undo "
                                      "GROUP BY table_name").fetchall())
            return value
        monkeypatch.setattr(store, "_merge_transaction", recording)
        with _reopened(twin) as other:
            result = other.merge(export)
            delivered, kept = _sorted_rows(other), _bookkeeping(other)
        monkeypatch.setattr(store, "_merge_transaction", real)
        writes = len(seen)
        boundary = next(n for n, held in enumerate(seen, 1) if held)
        added = {table: len(rows) - len(before[table]) for table, rows in delivered.items()
                 if len(rows) != len(before[table])}
        # Two rows of the causes at a time, each of the 235 already stored: none of them is held.
        assert boundary == 120 and result["added"] == added == {"events": 1}
        assert dict(seen[boundary - 1]) == {"events": 1, "merge_state": 1}
        points = sorted({1, 2, 3, boundary // 2, boundary - 1, boundary, boundary + 1,
                         (boundary + writes) // 2, writes - 1, writes})
        copies = 0
        for fail_at in points:
            copies += 1
            copy = tmp_path / f"failed-{copies}.sqlite"
            store.backup(rec.conn, copy)
            calls = 0

            def failing(conn, work):
                nonlocal calls
                calls += 1
                if calls == fail_at:
                    raise failure
                return real(conn, work)
            monkeypatch.setattr(store, "_merge_transaction", failing)
            with _reopened(copy) as merged:
                with pytest.raises(type(failure)):
                    merged.merge(export)
                assert len(_fixture_rows(merged)) == 235, fail_at
                assert _fixture_rows(merged) == _fixture_rows(rec), fail_at
                if fail_at > boundary:
                    assert _sorted_rows(merged) == delivered, fail_at
                else:
                    # What was not written is not taken back either: the shared rows keep their
                    # places in the record.
                    assert _all_rows(merged) == before, fail_at
                assert _bookkeeping(merged) == (kept if fail_at > boundary else service), fail_at
                with _reopened(copy) as reopened:
                    assert _sorted_rows(reopened) == _sorted_rows(merged), fail_at
                    assert _bookkeeping(reopened) == _bookkeeping(merged), fail_at
            assert digest(export) == file, fail_at
        monkeypatch.setattr(store, "_merge_transaction", real)
        with _reopened(tmp_path / "one" / "telemetry.sqlite") as first:
            assert _all_rows(first) == source
        result = rec.merge(export)
        assert result["added"] == {"events": 1} and _sorted_rows(rec) == delivered
        assert _bookkeeping(rec) == kept == ([(origin, T1)], [], [])
        assert len(store.fixture_revisions(rec.conn)) == 1
    finally:
        rec.conn.close()


def test_merge_refuses_an_export_with_another_fixture_revision(world, monkeypatch, tmp_path, records):
    first = tmp_path / "one" / "telemetry.sqlite"
    _import_fixture_into(world, monkeypatch, first)
    export = tmp_path / "one.jsonl.gz"
    portability.export(first, export, taken_at=T1)
    b = records("b")
    b.put("causes", {"cause_id": "other", "session": "s", "cause_category": "x", "cause_category_table_version": 1,
                     "machinery_induced": 0, "mechanism": "x", "mechanism_table_version": 1,
                     "functional_place": "x", "functional_place_table_version": 1, "origin": b.origin,
                     "imported": 1, "fixture_sha256": "f" * 64, "fixture_row": 0})
    with pytest.raises(portability.Refused, match="fixture revision"):
        b.merge(export)
    assert b.rows("SELECT COUNT(*) FROM causes") == [(1,)]


# --- cause note binding (R9) -------------------------------------------------------

def cause_row(origin, cause_id="c", note=None, **extra):
    """A cause row as a live critique stores it: members of the real tables at the versions
    this Core holds, since a transfer reads every field against them."""
    return {"cause_id": cause_id, "session": "s", "cause_category": "implementation_defect",
            "cause_category_table_version": tables.load("categories").version,
            "machinery_induced": 0, "mechanism": "none",
            "mechanism_table_version": tables.load("registry").version,
            "functional_place": "verification",
            "functional_place_table_version": tables.load("places").version,
            "cause_note": note, "origin": origin, **extra}


def _newest_registry_entry() -> "tuple[str, str, int]":
    """(mechanism, place, table version it appeared at) of the live registry entry added last."""
    registry = tables.load("registry")
    name = max((n for n, m in registry.members.items() if m.live_at(registry.version) and m.attrs.get("place")),
               key=lambda n: registry.members[n].since)
    return name, registry.members[name].attrs["place"], registry.members[name].since


def _note_row(line: dict) -> dict:
    return line["row"] if line.get("table") == "causes" else {}


def _on_causes(row_change):
    return lambda line: row_change(line["row"]) if line.get("table") == "causes" else None


def _cause_line_changed(change: dict, cause_id: str = "c"):
    """Change the causes line of the row `cause_id` by `change`. A causes line names the
    origin of the row it carries, so the line follows a changed row origin."""
    def change_line(line) -> None:
        if line.get("table") == "causes" and line["row"]["cause_id"] == cause_id:
            line["row"].update(change)
            if "origin" in change:
                line["origin"] = change["origin"]
    return change_line


def test_capture_binds_a_real_note_never_a_marker_or_an_absent_note(records):
    a = records("a")
    a.put("causes", cause_row(a.origin, note="the prose"))
    a.put("causes", cause_row(a.origin, "marker", note=cause.OMITTED_NOTE))
    a.put("causes", cause_row(a.origin, "absent"))
    salt, binding = a.rows("SELECT note_binding_salt, note_binding FROM causes WHERE cause_id = 'c'")[0]
    assert salt and binding
    assert len(bytes.fromhex(salt)) == cause.NOTE_BINDING_SALT_BYTES
    assert cause.verify_note_binding("the prose", salt, binding, a.origin, "c") is None
    assert cause.verify_note_binding("other prose", salt, binding, a.origin, "c") == "the bound value differs"
    assert cause.verify_note_binding("the prose", "00" * 32, binding, a.origin, "c") == "the bound value differs"
    # The binding holds the note to one field of one row under one origin: the same opening
    # proves the same text for no other row and under no other origin.
    for origin, cause_id in (("another-origin", "c"), (a.origin, "another-row")):
        assert cause.verify_note_binding("the prose", salt, binding, origin, cause_id) == "the bound value differs"
    assert a.rows("SELECT note_binding, note_binding_salt FROM causes WHERE cause_id != 'c'"
                  ) == [(None, None), (None, None)]


def test_default_export_carries_the_binding_not_the_text_or_the_opening(records):
    a = records("a")
    a.put("causes", cause_row(a.origin, note="the prose"))
    _, lines = export_lines(a.export("plain"))
    row = _note_row(lines[0])
    assert row["cause_note"] == cause.OMITTED_NOTE
    assert row["note_binding_salt"] is None
    assert row["note_binding"] and "the prose" not in json.dumps(lines)


def test_enriched_merge_fills_the_stored_omission_once_and_leaks_nothing_after(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    salt, binding = a.rows("SELECT note_binding_salt, note_binding FROM causes")[0]
    assert b.merge(a.export("plain"))["added"] == {"causes": 1}
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [(cause.OMITTED_NOTE, None, binding)]
    text = a.export("text", with_text=True)
    result = b.merge(text)
    assert result["notes_filled"] == 1
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [("the prose", salt, binding)]
    again = b.merge(text)
    assert again["notes_filled"] == 0 and again["added"] == {}
    _, relay = export_lines(b.export("relay"))
    row = _note_row(relay[0])
    assert row["cause_note"] == cause.OMITTED_NOTE and row["note_binding_salt"] is None
    assert "the prose" not in json.dumps(relay) and salt not in json.dumps(relay)


def test_merge_refuses_a_wrong_value_under_correct_identifiers(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    text = a.export("text", with_text=True)
    rewrite_export(text, row_change=_on_causes(lambda row: row.update(cause_note="other prose")))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        b.merge(text)
    assert b.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,)]


def test_merge_refuses_an_altered_opening(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    text = a.export("text", with_text=True)
    rewrite_export(text, row_change=_on_causes(lambda row: row.update(note_binding_salt="00" * 32)))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        b.merge(text)
    assert b.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,)]


def test_merge_refuses_a_replaced_stored_binding(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    b.conn.execute("UPDATE causes SET note_binding = ?", ("ee" * 32,))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        b.merge(a.export("text", with_text=True))
    assert b.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,)]


def test_merge_refuses_a_replay_of_a_cause_under_another_origin(records):
    a, c = records("a"), records("c")
    a.put("causes", cause_row(a.origin, note="the prose"))
    c.put("causes", cause_row(c.origin, note="c prose"))
    with pytest.raises(portability.Refused, match="stored under origin"):
        c.merge(a.export("text", with_text=True))
    assert c.rows("SELECT cause_note FROM causes") == [("c prose",)]


def test_first_delivery_with_text_binds_the_row_as_delivered(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    salt, binding = a.rows("SELECT note_binding_salt, note_binding FROM causes")[0]
    assert b.merge(a.export("text", with_text=True))["added"] == {"causes": 1}
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [("the prose", salt, binding)]


def test_first_delivery_refuses_text_that_no_opening_proves(records):
    """A first full transfer is held to the same proof (R9): text alone, text under a
    foreign opening, or text under an opening that proves nothing writes no row."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "other", note="c prose"))
    text = a.export("text", with_text=True)
    other_salt, other_binding = a.rows("SELECT note_binding_salt, note_binding FROM causes WHERE cause_id = 'other'")[0]
    for number, opening in enumerate(({"note_binding_salt": None}, {"note_binding": None},
                                      {"note_binding_salt": "00" * 32}, {"note_binding_salt": other_salt},
                                      {"note_binding_salt": other_salt, "note_binding": other_binding})):
        changed = text.with_name(f"changed-{number}.jsonl.gz")
        rewrite_export(text, out=changed, row_change=_on_causes(
            lambda row: row.update(opening) if row["cause_id"] == "c" else None))
        with pytest.raises(portability.Refused, match="offers text that no opening proves"):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(0,)]


def test_a_first_delivery_is_refused_where_the_opening_belongs_to_another_row_or_origin(records):
    """A first full delivery is held to the row and to the origin as well (R9): the opening of
    a note proves that note for the field of one row under the origin that recorded it. Offered
    as the note of another row, or under another origin, the same opening proves nothing and no
    row is written. Two rows that hold one text each have an opening of their own."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "twin", note="the prose"))
    text = a.export("text", with_text=True)
    (salt, binding), (twin_salt, twin_binding) = a.rows(
        "SELECT note_binding_salt, note_binding FROM causes ORDER BY cause_id")
    assert len({salt, twin_salt}) == 2 and binding != twin_binding
    for number, change in enumerate(({"cause_id": "free"}, {"origin": "another-origin"},
                                    {"note_binding_salt": twin_salt, "note_binding": twin_binding})):
        changed = text.with_name(f"moved-{number}.jsonl.gz")
        rewrite_export(text, out=changed, row_change=_cause_line_changed(change))
        with pytest.raises(portability.Refused, match="offers text that no opening proves: the bound value differs"):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(0,)]


def test_the_opening_of_one_of_two_equal_notes_proves_nothing_for_the_other(records):
    """Two causes hold one text, each bound under an opening of its own. The opening of the first
    offered to the second proves nothing for the second, though the text is the one it withholds:
    the merge is refused and both notes stay withheld."""
    a, c = records("a"), records("c")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "twin", note="the prose"))
    assert c.merge(a.export("plain"))["added"] == {"causes": 2}
    (salt, binding), _ = a.rows("SELECT note_binding_salt, note_binding FROM causes ORDER BY cause_id")
    swapped = a.path.with_name("swapped.jsonl.gz")
    rewrite_export(a.export("text", with_text=True), out=swapped, row_change=_on_causes(
        lambda row: row.update(note_binding_salt=salt, note_binding=binding) if row["cause_id"] == "twin"
        else None))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        c.merge(swapped)
    assert c.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,), (cause.OMITTED_NOTE,)]


def test_text_under_its_own_opening_proves_nothing_for_a_relocated_omission(records):
    """A stored omission filed under another origin than the one that bound its note: the
    opening made for the original origin proves nothing for it, though the line names the
    origin the row stands under now, and the note stays withheld."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    assert b.merge(a.export("plain"))["added"] == {"causes": 1}
    b.conn.execute("UPDATE causes SET origin = ?", ("elsewhere",))
    b.conn.commit()
    moved = a.path.with_name("relocated.jsonl.gz")
    rewrite_export(a.export("text", with_text=True), out=moved, row_change=_cause_line_changed({"origin": "elsewhere"}))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        b.merge(moved)
    assert b.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,)]


@pytest.mark.parametrize("change, reason", [
    ({"cause_category": "x"}, "cause_category: 'x' is not a member of categories at version"),
    ({"functional_place": "x"}, "functional_place: 'x' is not a member of places at version"),
    ({"machinery_induced": 1, "mechanism": "unknown"}, "'unknown' belongs to the historical fixture alone"),
    ({"machinery_induced": 1, "mechanism": "none"}, "a registry id is required when machinery_induced is true"),
    ({"machinery_induced": 1, "mechanism": "cli:no-such-entry"}, "a registry id is required when machinery_induced is true"),
    ({"cause_category": "other", "cause_note": None}, "cause_note: required when cause_category is 'other'"),
])
def test_merge_refuses_a_cause_whose_structured_fields_break_a_rule(records, change, reason):
    """R9 on a transfer: every structured R3 field is validated before any write."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin))
    export = a.export("plain")
    rewrite_export(export, row_change=_on_causes(lambda row: row.update(change)))
    with pytest.raises(portability.Refused, match=reason):
        b.merge(export)
    assert b.rows("SELECT COUNT(*) FROM causes") == [(0,)]


def test_transfer_reads_a_mechanism_and_its_place_by_the_registry(records, tmp_path):
    """A transferred mechanism follows its flag and the place of its registry entry."""
    a, b = records("a"), records("b")
    mechanism, place, _ = _newest_registry_entry()
    registry = tables.load("registry")
    other_place = next(m.attrs["place"] for n, m in sorted(registry.members.items())
                       if m.live_at(registry.version) and m.attrs.get("place") not in (None, place))
    a.put("causes", cause_row(a.origin, "valid", machinery_induced=1, mechanism=mechanism, functional_place=place))
    base = a.export("base")
    for number, (change, expected) in enumerate((
            ({"machinery_induced": 0, "mechanism": mechanism},
             f"mechanism: must be 'none' when machinery_induced is false, got {mechanism!r}"),
            ({"machinery_induced": 1, "mechanism": mechanism, "functional_place": other_place},
             f"functional_place: must be {place!r}, the place of registry entry"))):
        changed = tmp_path / f"changed-{number}.jsonl.gz"
        rewrite_export(base, out=changed, row_change=_on_causes(lambda row: row.update(change)))
        with pytest.raises(portability.Refused, match=re.escape(expected)):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(0,)]
    assert b.merge(a.export("valid"))["added"] == {"causes": 1}
    assert b.rows("SELECT cause_id FROM causes") == [("valid",)]


def test_transfer_reads_each_field_at_the_version_the_row_states(records, tmp_path):
    """A value the stated table version does not hold, or a field without its version,
    is refused; the same value is valid under the version that holds it."""
    a, b = records("a"), records("b")
    mechanism, place, since = _newest_registry_entry()
    assert since > 1
    a.put("causes", cause_row(a.origin, machinery_induced=1, mechanism=mechanism, functional_place=place))
    base = a.export("base")
    for number, (change, reason) in enumerate((
            ({"mechanism_table_version": since - 1}, "is not a member of registry"),
            # A field without its version is a NULL in a column the record declares NOT
            # NULL, so the line is refused as a row the record could not store, and named.
            ({"cause_category_table_version": None}, r"NULL in \['cause_category_table_version'\]"),
            # A table version this Core does not hold is refused by the first pass, before the
            # value is read at it.
            ({"cause_category_table_version": 99}, r"unknown version 99 of table 'categories'"))):
        changed = tmp_path / f"stated-{number}.jsonl.gz"
        rewrite_export(base, out=changed, row_change=_on_causes(lambda row: row.update(change)))
        with pytest.raises(portability.Refused, match=reason):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(0,)]
    assert b.merge(a.export("valid"))["added"] == {"causes": 1}
    assert b.rows("SELECT mechanism, mechanism_table_version FROM causes"
                  ) == [(mechanism, tables.load("registry").version)]


def test_transfer_grants_the_fixture_privilege_to_a_fixture_row_and_to_no_claim(world, monkeypatch, tmp_path,
                                                                              records):
    """The fixture's `unknown` mechanism survives a transfer on the fixture's own rows only.
    A row that claims the fixture without being one of its rows — with the labels of a row
    and another id, or with no labels at all — or carries other fields than its fixture row,
    is refused and writes nothing."""
    first = tmp_path / "one" / "telemetry.sqlite"
    _import_fixture_into(world, monkeypatch, first)
    export = tmp_path / "fixture.jsonl.gz"
    portability.export(first, export, taken_at=T1)
    b = records("b")
    assert b.merge(export)["added"]["causes"] == 235
    assert b.rows("SELECT COUNT(*) FROM causes WHERE mechanism = 'unknown'") == [(115,)]
    fixture_rows = [line["row"] for line in export_lines(export)[1] if line.get("table") == "causes"]
    induced = next(row for row in fixture_rows if row["machinery_induced"] == 1)
    plain = next(row for row in fixture_rows if row["machinery_induced"] == 0)
    mechanism, _, _ = _newest_registry_entry()
    for number, (row, change, reason) in enumerate((
            (induced, {"cause_id": "a-claim"}, "is no row of the fixture this Core holds"),
            (plain, {"cause_id": "a-claim"}, "is no row of the fixture this Core holds"),
            (induced, {"machinery_induced": 1, "mechanism": mechanism}, "fields the fixture does not hold"),
            (plain, {"machinery_induced": 1, "mechanism": "unknown"}, "fields the fixture does not hold"),
            (induced, {"fixture_sha256": None, "fixture_row": None}, "is no row of the fixture this Core "
             "holds"))):
        changed = tmp_path / f"changed-{number}.jsonl.gz"
        rewrite_export(export, out=changed, row_change=_on_causes(
            lambda cause: cause.update(change) if cause["cause_id"] == row["cause_id"] else None))
        with pytest.raises(portability.Refused, match=reason):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(235,)]


def _a_fixture_row(export: Path) -> dict:
    """A row of the fixture as an export of a record that imported it carries it."""
    return next(line["row"] for line in export_lines(export)[1] if line.get("table") == "causes")


@pytest.mark.parametrize("labels", [
    {"fixture_sha256": "D", "fixture_row": 0}, {"fixture_sha256": "D", "fixture_row": None},
    {"fixture_sha256": "f" * 64, "fixture_row": None}, {"fixture_sha256": None, "fixture_row": 0}],
    ids=["a-fixture-rows-labels", "the-digest-alone", "another-digest", "an-index-alone"])
@pytest.mark.parametrize("holds_fixture", [False, True], ids=["fresh-record", "record-holding-the-fixture"])
def test_an_ordinary_row_that_carries_the_labels_of_a_fixture_row_is_refused_before_any_write(
        world, monkeypatch, tmp_path, records, labels, holds_fixture):
    """The labels of a fixture row belong to the rows of the fixture alone (R5). An ordinary row
    that carries them is refused before any write, whether the receiving record holds the
    fixture or not. Stored, such a row would take the one exception from the origin of a
    stored row, which is the fixture row's, and a row with a digest of its own would enter the
    fixture revisions the record holds, which every export of the record names and every later
    merge into it is held to."""
    digest = importer._fixture_causes()[0]
    labels = {column: digest if value == "D" else value for column, value in labels.items()}
    a = records("a")
    a.put("causes", cause_row(a.origin, "ordinary"))
    labeled = a.export("labels")
    rewrite_export(labeled, row_change=_on_causes(lambda row: row.update(labels)))
    rec = records("b") if not holds_fixture else _two_records_with_the_fixture(
        world, monkeypatch, tmp_path)[0]
    try:
        before, service = _all_rows(rec), _bookkeeping(rec)
        revisions = store.fixture_revisions(rec.conn)
        with pytest.raises(portability.Refused, match="labels of a row of the fixture"):
            rec.merge(labeled)
        assert _all_rows(rec) == before and _bookkeeping(rec) == service
        assert store.fixture_revisions(rec.conn) == revisions
    finally:
        rec.conn.close()


def test_the_origin_of_a_stored_row_is_excused_for_a_row_of_the_fixture_alone(world, monkeypatch,
                                                                              tmp_path):
    """A line that reaches a stored row names the origin the row is stored under, with one
    exception: the row is a row of the fixture this Core holds, by its digest, its index and
    the id that is a function of the two. Labels alone, whichever of the two a row carries,
    do not make a row one of them."""
    rec, export, _ = _two_records_with_the_fixture(world, monkeypatch, tmp_path)
    try:
        genuine = _a_fixture_row(export)
        assert portability._same_fixture_row(genuine, genuine)
        digest = genuine["fixture_sha256"]
        for carried in ({"fixture_row": genuine["fixture_row"]}, {"fixture_row": None}):
            row = cause_row(rec.origin, "ordinary", imported=0, fixture_sha256=digest, **carried)
            assert not portability._same_fixture_row(row, row)
            rec.put("causes", row)
            under_another = {**row, "origin": "another-origin"}
            with pytest.raises(portability.Refused, match="is stored under origin"):
                portability._validate_note_line(rec.conn, "labeled.jsonl.gz",
                                                {"table": "causes", "origin": "another-origin",
                                                 "row": under_another},
                                                store.table_columns(rec.conn, "causes"))
    finally:
        rec.conn.close()


def test_a_row_of_the_fixture_receives_no_note(world, monkeypatch, tmp_path, records):
    """A row of the fixture holds no note in a record that imported it: the note is an absent
    optional value there. A line that offers such a row a text, under an opening that proves it
    for that row under the origin the line names, is refused before any write where the record
    holds the row and where it holds none yet: in neither may one of the 235 rows a record
    shares with another come to hold a note of its own. The same export without a note on the
    row merges into both records."""
    rec, _, _ = _two_records_with_the_fixture(world, monkeypatch, tmp_path)
    fresh = records("fresh")
    try:
        first = tmp_path / "one" / "telemetry.sqlite"
        kept = _fixture_rows(rec)
        assert {row["cause_note"] for row in kept} == {None}
        text = first.with_name("one-text.jsonl.gz")
        portability.export(first, text, with_text=True, taken_at=T1)
        offered = text.with_name("offered.jsonl.gz")

        def a_foreign_text(row: dict) -> None:
            if row["fixture_row"] == 0:
                salt, binding = cause.make_note_binding("a foreign text", _a_fixture_row(text)["origin"],
                                                        row["cause_id"])
                row.update(cause_note="a foreign text", note_binding_salt=salt, note_binding=binding)

        rewrite_export(text, out=offered, row_change=_on_causes(a_foreign_text))
        for target, before in ((rec, kept), (fresh, [])):
            with pytest.raises(portability.Refused, match="a row of the fixture holds no note"):
                target.merge(offered)
            assert _fixture_rows(target) == before
            assert target.rows("SELECT COUNT(*) FROM causes") == [(len(before),)]
        assert rec.merge(text)["notes_filled"] == 0 and _fixture_rows(rec) == kept
        assert fresh.merge(text)["added"]["causes"] == 235
        assert len(_fixture_rows(fresh)) == 235 and {row["cause_note"] for row in _fixture_rows(fresh)} == {None}
    finally:
        rec.conn.close()


def test_a_merge_in_either_direction_keeps_the_235_shared_rows(world, monkeypatch, tmp_path):
    """Two records that imported the fixture hold the same 235 rows, each under the origin of
    its own import. The export of either record merges into the other and leaves every one of
    the 235 rows as it was, under the origin of the record that holds it."""
    first, second = tmp_path / "one" / "telemetry.sqlite", tmp_path / "two" / "telemetry.sqlite"
    _import_fixture_into(world, monkeypatch, first)
    _import_fixture_into(world, monkeypatch, second)
    for source, target, taken in ((first, second, T1), (second, first, T2)):
        export = source.with_name(f"{source.parent.name}-to-{target.parent.name}.jsonl.gz")
        portability.export(source, export, taken_at=taken)
        with _reopened(target) as rec:
            before = _fixture_rows(rec)
            assert len(before) == 235 and {row["origin"] for row in before} == {rec.origin}
            rec.merge(export)
            assert _fixture_rows(rec) == before
            assert rec.rows("SELECT COUNT(*) FROM causes") == [(235,)]
            assert store.fixture_revisions(rec.conn) == set(export_lines(export)[0]["fixture_sha256"])


def test_a_redacted_relay_still_fills_from_a_later_enriched_export(records):
    a, b, c = records("a"), records("b"), records("c")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    assert c.merge(b.export("relay"))["added"] == {"causes": 1}
    assert c.rows("SELECT cause_note FROM causes") == [(cause.OMITTED_NOTE,)]
    assert c.merge(a.export("text", with_text=True))["notes_filled"] == 1
    assert c.rows("SELECT cause_note FROM causes") == [("the prose",)]


def test_an_unavailable_opening_keeps_the_omission_withheld(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    text = a.export("text", with_text=True)
    rewrite_export(text, row_change=_on_causes(lambda row: row.update(note_binding_salt=None)))
    assert b.merge(text)["notes_filled"] == 0
    assert b.rows("SELECT cause_note, note_binding_salt FROM causes"
                  ) == [(cause.OMITTED_NOTE, None)]


def test_an_absent_note_is_never_filled_by_identifiers_alone(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    b.conn.execute("UPDATE causes SET cause_note = NULL")
    with pytest.raises(portability.Refused, match="absent optional note"):
        b.merge(a.export("text", with_text=True))
    assert b.rows("SELECT cause_note FROM causes") == [(None,)]


def test_a_stored_real_note_is_never_replaced(records):
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    b.conn.execute("UPDATE causes SET cause_note = 'b prose'")
    with pytest.raises(portability.Refused, match="never replaced"):
        b.merge(a.export("text", with_text=True))
    assert b.rows("SELECT cause_note FROM causes") == [("b prose",)]


@pytest.mark.parametrize("stored", [False, True], ids=["first-delivery", "stored-row"])
def test_a_transfer_with_text_still_refuses_an_opening_beside_a_withheld_note(records, stored):
    """The opt-in of a transfer lets text through, not an opening on its own. A line that holds
    the omission marker, or no note at all, beside an opening is refused before any write, in a
    first delivery and in a line that reaches a row the record stores."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "absent"))
    ((salt, binding),) = a.rows("SELECT note_binding_salt, note_binding FROM causes WHERE cause_id = 'c'")
    text = a.export("text", with_text=True)
    if stored:
        assert b.merge(a.export("plain"))["added"] == {"causes": 2}
    before, service = _all_rows(b), _bookkeeping(b)
    withheld = (lambda row: row.update(cause_note=cause.OMITTED_NOTE) if row["cause_id"] == "c" else None,
                lambda row: row.update(note_binding_salt=salt) if row["cause_id"] == "absent" else None,
                lambda row: row.update(note_binding_salt=salt, note_binding=binding)
                if row["cause_id"] == "absent" else None)
    for number, change in enumerate(withheld):
        changed = text.with_name(f"opening-without-text-{number}.jsonl.gz")
        rewrite_export(text, out=changed, row_change=_on_causes(change))
        with pytest.raises(portability.Refused, match="carries the opening of a binding without text"):
            b.merge(changed)
    assert _all_rows(b) == before and _bookkeeping(b) == service


def test_a_first_delivery_refuses_a_binding_that_comes_without_a_note(records):
    """The binding of a note belongs to a note: a withheld note carries its binding through a
    relay of default transfers, and a line that holds a binding and no note at all is refused
    before any write."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "absent"))
    ((binding,),) = a.rows("SELECT note_binding FROM causes WHERE cause_id = 'c'")
    plain = a.export("plain")
    changed = plain.with_name("binding-without-note.jsonl.gz")
    rewrite_export(plain, out=changed, row_change=_on_causes(
        lambda row: row.update(note_binding=binding) if row["cause_id"] == "absent" else None))
    with pytest.raises(portability.Refused, match="carries a binding without a note"):
        b.merge(changed)
    assert not any(b.counts().values()) and _bookkeeping(b) == ([], [], [])
    assert b.merge(plain)["added"] == {"causes": 2}
    assert b.rows("SELECT cause_note, note_binding FROM causes ORDER BY cause_id"
                  ) == [(None, None), (cause.OMITTED_NOTE, binding)]


def test_text_offered_to_a_stored_omission_whose_binding_was_lost_is_refused(records):
    """A stored omission that lost its binding cannot be filled: text offered to it is refused
    before any write, and the omission stays withheld."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    assert b.merge(a.export("plain"))["added"] == {"causes": 1}
    b.conn.execute("UPDATE causes SET note_binding = NULL")
    with pytest.raises(portability.Refused, match="carries no binding to prove the offered text"):
        b.merge(a.export("text", with_text=True))
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [(cause.OMITTED_NOTE, None, None)]


def test_text_under_a_foreign_opening_is_not_the_delivery_of_a_stored_real_note(records):
    """A stored real note keeps the opening of its own binding. Text offered to it under another
    opening proves nothing for that binding and is refused before any write."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    assert b.merge(a.export("text", with_text=True))["added"] == {"causes": 1}
    stored = b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes")
    assert stored[0][1] is not None and stored[0][2] is not None
    text = a.export("again", with_text=True)
    rewrite_export(text, row_change=_on_causes(lambda row: row.update(note_binding_salt="00" * 32)))
    with pytest.raises(portability.Refused, match="does not prove the stored binding"):
        b.merge(text)
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes") == stored


def test_the_binding_of_a_stored_note_is_never_replaced(records):
    """A relay carries the binding of a withheld note, so that a later full transfer is matched
    against it. A line that brings the same cause under another binding is refused before any
    write, a marker and a text alike."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    assert b.merge(a.export("plain"))["added"] == {"causes": 1}
    ((binding,),) = a.rows("SELECT note_binding FROM causes")
    for number, export in enumerate((a.export("again"), a.export("again-text", with_text=True))):
        changed = export.with_name(f"other-binding-{number}.jsonl.gz")
        rewrite_export(export, out=changed,
                       row_change=_on_causes(lambda row: row.update(note_binding="ee" * 32)))
        with pytest.raises(portability.Refused, match="the binding of a note is never replaced"):
            b.merge(changed)
    assert b.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [(cause.OMITTED_NOTE, None, binding)]


@pytest.mark.parametrize("first", ["text", "relay"])
def test_a_full_transfer_and_a_redacted_relay_of_one_cause_end_in_one_row_with_its_text(records, first):
    """A third record may receive the full transfer of causes and the relay of their redacted
    copies in either order. It holds one row per cause with the text and the binding of the
    first capture, and its own default export withholds the text and the opening again."""
    a, b, c = records("a"), records("b"), records("c")
    a.put("causes", cause_row(a.origin, note="the prose"), cause_row(a.origin, "later", note="later prose"))
    text = a.export("text", with_text=True)
    assert b.merge(text)["added"] == {"causes": 2}
    relay = b.export("relay")
    assert "prose" not in json.dumps(export_lines(relay)[1])
    if first == "text":
        assert c.merge(text)["added"] == {"causes": 2}
        relayed = c.merge(relay)
        assert relayed["added"] == {} and relayed["notes_filled"] == 0
    else:
        assert c.merge(relay)["added"] == {"causes": 2}
        assert c.merge(relay)["added"] == {}
        assert c.merge(text)["notes_filled"] == 2
    columns = "SELECT cause_id, cause_note, note_binding_salt, note_binding FROM causes ORDER BY cause_id"
    assert c.rows(columns) == a.rows(columns) == b.rows(columns)
    assert c.rows("SELECT COUNT(*) FROM causes") == [(2,)]
    _, lines = export_lines(c.export("own"))
    assert [(row["cause_id"], row["cause_note"], row["note_binding_salt"]) for row in map(_note_row, lines)
            if row] == [("c", cause.OMITTED_NOTE, None), ("later", cause.OMITTED_NOTE, None)]
    assert "prose" not in json.dumps(lines)


def test_an_interrupted_binding_migration_writes_nothing(records, monkeypatch):
    a = records("a")
    a.put("causes", cause_row(a.origin, note="the prose"))
    a.put("causes", cause_row(a.origin, "marker", note=cause.OMITTED_NOTE))
    a.conn.execute("UPDATE causes SET note_binding = NULL, note_binding_salt = NULL")
    monkeypatch.setenv("AGENTCTL_TELEMETRY_FAULT", "binding_interrupt")
    with pytest.raises(OSError, match="binding migration interruption"):
        store.migrate_note_bindings(a.conn)
    monkeypatch.delenv("AGENTCTL_TELEMETRY_FAULT")
    assert a.rows("SELECT note_binding, note_binding_salt FROM causes") == [(None, None), (None, None)]
    assert store.migrate_note_bindings(a.conn) == 1
    salt, binding = a.rows("SELECT note_binding_salt, note_binding FROM causes WHERE cause_id = 'c'")[0]
    # The migration binds the note to the row's own id under the origin the row is stored in.
    assert cause.verify_note_binding("the prose", salt, binding, a.origin, "c") is None
    assert cause.verify_note_binding("the prose", salt, binding, "another-origin", "c") == "the bound value differs"
    assert a.rows("SELECT note_binding FROM causes WHERE cause_id = 'marker'") == [(None,)]


# --- the cause a critique event carries (R9, R11) ----------------------------------

NOTE_SENTINEL = "SENTINEL private prose of a critique's note 5d1e"
FREE_SENTINEL = "SENTINEL private prose of an unclassified member 8c42"


def live_cause_pair(rec: Rec, event_id="critique-1", note=NOTE_SENTINEL, **members) -> dict:
    """A critique event and the causes row its sync writes from it, through the product's own
    writers and shaped as the live critique writer shapes them (a bool machinery flag, the
    source key, the writer marker); `members` are added to the event's payload. Returns the
    payload."""
    versions = [tables.load(table).version for table, _ in cause.VERSION_FIELDS.values()]
    fields = {"difficulty_index": 0, "difficulty_uid": "d-1", "cause_category": "other",
              "cause_category_table_version": versions[0], "machinery_induced": False,
              "mechanism": cause.NO_MECHANISM, "mechanism_table_version": versions[1],
              "functional_place": "none", "functional_place_table_version": versions[2],
              "cause_note": note, "source_key": "cli:critique", emit.WRITER_MARKER: 1, **members}
    store._insert_live_event(rec.conn, {"event_id": event_id, "session_id": "s", "kind": "critique",
                                        "provenance": "live", "time": T1, "fields": fields}, "s", rec.origin)
    sync._file_causes(rec.conn, rec.origin, "s", [(event_id, "critique", T1, fields)])
    return fields


def critique_payload(lines: list, event_id="critique-1") -> dict:
    """The decoded payload of the critique event an export carries."""
    return next(json.loads(line["row"]["fields"]) for line in lines
                if line["table"] == "events" and line["row"]["kind"] == "critique"
                and line["row"]["event_id"] == event_id)


def every_text(path: Path) -> "list[str]":
    """Every string of a decompressed export: the header's, each row's, and those of the JSON
    value a row's `fields` column holds, its member names included."""
    header, lines = export_lines(path)
    found = []

    def walk(value) -> None:
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, dict):
            for name, item in value.items():
                walk(name)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(header)
    for line in lines:
        walk(line)
        walk(json.loads(line["row"]["fields"]) if isinstance(line["row"].get("fields"), str) else None)
    return found


def _payload_changed(path: Path, out: Path, change) -> Path:
    """A copy of the export whose critique event's payload `change` altered."""

    def alter(line) -> None:
        if line["table"] == "events" and line["row"]["kind"] == "critique":
            fields = json.loads(line["row"]["fields"])
            change(fields)
            line["row"]["fields"] = json.dumps(fields, sort_keys=True, separators=(",", ":"))

    rewrite_export(path, out=out, row_change=alter)
    return out


def _events_payload_set(path: Path, out: Path, text: str) -> Path:
    """A copy of the export whose event rows carry `text` as the value of their `fields`
    column."""

    def alter(line) -> None:
        if line["table"] == "events":
            line["row"]["fields"] = text

    rewrite_export(path, out=out, row_change=alter)
    return out


def _drop(fields: dict, name: str) -> None:
    fields.pop(name, None)


def test_the_sync_binds_the_note_of_a_live_critique_at_capture(records):
    a = records("a")
    live_cause_pair(a)
    note, salt, binding, origin, cause_id = a.rows(
        "SELECT cause_note, note_binding_salt, note_binding, origin, cause_id FROM causes")[0]
    assert note == NOTE_SENTINEL and salt and binding
    assert cause.verify_note_binding(NOTE_SENTINEL, salt, binding, origin, cause_id) is None


def test_a_default_export_withholds_the_note_a_critique_event_carries(records):
    a = records("a")
    payload = live_cause_pair(a)
    path = a.export("plain")
    header, lines = export_lines(path)
    assert NOTE_SENTINEL not in every_text(path)
    carried = critique_payload(lines)
    assert carried.pop("cause_note") == cause.OMITTED_NOTE
    assert carried == {name: value for name, value in payload.items() if name != "cause_note"}
    assert header["payload_version"] == allowlist.PAYLOAD_VERSION
    cause_line = next(line for line in lines if line["table"] == "causes")
    assert cause_line["row"]["cause_note"] == cause.OMITTED_NOTE
    assert cause_line["row"]["note_binding_salt"] is None and cause_line["row"]["note_binding"]
    assert {t: n for t, n in header["counts"].items() if n} == {t: n for t, n in a.counts().items() if n}


def test_a_default_export_keeps_the_absent_note_of_a_critique_event_absent(records):
    """A critique without a note carries no note after a default export: the marker stands
    for a withheld text, never for an optional value that was never there."""
    a = records("a")
    live_cause_pair(a, note=None, cause_category="implementation_defect")
    carried = critique_payload(export_lines(a.export("plain"))[1])
    assert carried["cause_note"] is None
    assert a.rows("SELECT cause_note, note_binding FROM causes") == [(None, None)]


def _stored_payload(rec: Rec, change) -> dict:
    """Change the payload of the critique event stored in `rec` by `change`, written past every
    product writer: a stored row no writer of this Core would store."""
    ((event_id, fields),) = rec.rows("SELECT event_id, fields FROM events WHERE kind = 'critique'")
    payload = json.loads(fields)
    change(payload)
    rec.conn.execute("UPDATE events SET fields = ? WHERE event_id = ?",
                     (json.dumps(payload, sort_keys=True, separators=(",", ":")), event_id))
    return payload


def test_an_export_refuses_a_member_the_allowlist_does_not_classify(records):
    """A stored payload is checked as stored, before anything is projected: a member nobody
    classified refuses the whole export by the member's name, never by its value, and leaves
    no file, whether or not the export opted in to text."""
    a = records("a")
    live_cause_pair(a)
    _stored_payload(a, lambda fields: fields.update(free_form=FREE_SENTINEL))
    for name, with_text in (("plain", False), ("text", True)):
        with pytest.raises(portability.Refused, match=r"carries field\(s\) \['free_form'\]") as refused:
            a.export(name, with_text=with_text)
        assert FREE_SENTINEL not in str(refused.value) and NOTE_SENTINEL not in str(refused.value)
        assert not (a.path.parent / f"{name}.jsonl.gz").exists()
    assert a.rows("SELECT count(*) FROM events") == [(1,)]


def test_an_opt_in_export_carries_the_note_in_both_of_its_places(records):
    a = records("a")
    live_cause_pair(a)
    header, lines = export_lines(a.export("text", with_text=True))
    assert header["with_text"] is True
    assert critique_payload(lines)["cause_note"] == NOTE_SENTINEL
    assert next(line for line in lines if line["table"] == "causes")["row"]["cause_note"] == NOTE_SENTINEL


def test_a_merged_critique_event_leaks_no_note_before_or_after_an_enriched_import(records):
    a, b = records("a"), records("b")
    live_cause_pair(a)
    assert b.merge(a.export("plain"))["notes_filled"] == 0
    relay = b.export("relay")
    carried = critique_payload(export_lines(relay)[1])
    assert carried.pop("cause_note") == cause.OMITTED_NOTE
    assert NOTE_SENTINEL not in every_text(relay)
    assert b.merge(a.export("text", with_text=True))["notes_filled"] == 1
    assert b.rows("SELECT cause_note FROM causes") == [(NOTE_SENTINEL,)]
    after = every_text(b.export("after"))
    assert NOTE_SENTINEL not in after
    ((salt,),) = b.rows("SELECT note_binding_salt FROM causes")
    assert salt and salt not in after
    assert {t: n for t, n in b.counts().items() if n} == {"events": 1, "causes": 1}


def test_merge_refuses_a_critique_event_that_breaks_the_text_boundary(records, tmp_path):
    """A transfer that did not opt in to text carries the classified members of a critique
    event's payload alone: the note's text, a member the allowlist does not classify or a
    value outside its class refuses the whole export before any write, by name and never by
    value."""
    a, b = records("a"), records("b")
    live_cause_pair(a)
    base = a.export("base")
    changes = (
        (lambda f: f.update(cause_note=NOTE_SENTINEL), "carries its text in 'cause_note'"),
        (lambda f: f.update(free_form=FREE_SENTINEL), r"carries field\(s\) \['free_form'\]"),
        (lambda f: f.update(difficulty_index="0"), r"carries 'difficulty_index', which is no number"),
        (lambda f: f.update(machinery_induced=2), r"carries 'machinery_induced', which is no flag"),
    )
    for number, (change, reason) in enumerate(changes):
        changed = _payload_changed(base, tmp_path / f"boundary-{number}.jsonl.gz", change)
        with pytest.raises(portability.Refused, match=reason) as refused:
            b.merge(changed)
        assert NOTE_SENTINEL not in str(refused.value) and FREE_SENTINEL not in str(refused.value)
        assert not any(b.counts().values())


def test_merge_reads_the_cause_a_critique_event_carries_as_a_cause_row(records, tmp_path):
    """The structured cause inside a critique event is held to the rules a causes row is held
    to, in a transfer that opted in to text as much as in one that did not."""
    a, b = records("a"), records("b")
    mechanism = _newest_registry_entry()[0]
    live_cause_pair(a)
    changes = (
        (lambda f: f.update(mechanism_table_version=999), "is no version of registry"),
        (lambda f: _drop(f, "functional_place_table_version"), "is no version of places"),
        (lambda f: f.update(cause_category="no_such_category"), "is not a member of categories"),
        (lambda f: f.update(mechanism=mechanism), "mechanism: must be 'none' when machinery_induced is false"),
        (lambda f: f.update(machinery_induced=True, mechanism=cause.UNKNOWN_MECHANISM),
         "belongs to the historical fixture alone"),
    )
    for with_text in (False, True):
        base = a.export(f"base-{with_text}", with_text=with_text)
        for number, (change, reason) in enumerate(changes):
            changed = _payload_changed(base, tmp_path / f"cause-{with_text}-{number}.jsonl.gz", change)
            with pytest.raises(portability.Refused, match=reason):
                b.merge(changed)
            assert not any(b.counts().values())
    assert b.merge(a.export("valid"))["added"] == {"events": 1, "causes": 1}


def test_merge_refuses_a_critique_event_whose_payload_is_no_json_object(records, tmp_path):
    a, b = records("a"), records("b")
    live_cause_pair(a)
    base = a.export("base")
    for number, payload in enumerate(("[1, 2]", "null", "not json")):
        changed = _events_payload_set(base, tmp_path / f"fields-{number}.jsonl.gz", payload)
        with pytest.raises(portability.Refused, match="no JSON object"):
            b.merge(changed)
        assert not any(b.counts().values())


def test_export_refuses_a_critique_event_whose_payload_is_no_object(records):
    a = records("a")
    live_cause_pair(a)
    a.conn.execute("UPDATE events SET fields = ? WHERE kind = 'critique'", ("[1, 2]",))
    with pytest.raises(portability.Refused, match="no JSON object"):
        a.export("plain")
    assert not (a.path.parent / "plain.jsonl.gz").exists()


def test_a_note_inside_a_critique_event_counts_as_a_leak():
    """A reader of a default export counts as a leak a note's text in the note column of a row
    or in the payload of a critique event, the text of any other kind, a member, a kind, a
    column or a value the allowlist does not admit, and a payload that is no object, the JSON
    text `null` among them. A marker, an absent optional value, an event without a payload and
    a classified payload, an empty object among them, leak nothing."""
    critique = {"kind": "critique", "fields": json.dumps({"cause_note": "the prose"})}
    for table, row in (
            ("causes", {"cause_note": "the prose"}),
            ("events", critique),
            ("events", {"kind": "check", "fields": json.dumps({"check": "suite_gate", "reason": "prose"})}),
            ("events", {"kind": "gate", "fields": json.dumps({"verb": "classify", "free_form": "x"})}),
            ("events", {"kind": "tool", "fields": None}),
            ("events", {"kind": "gate", "fields": "null"}),
            ("events", {"kind": "gate", "fields": json.dumps({"verb": ["classify"]})}),
            ("events", {"kind": ["gate"], "fields": None}),
            ("causes", {"cause_note": None, "unheard_of": "x"}),
            ("causes", {"cause_note": None, "difficulty_index": "0"})):
        assert portability._note_leaked(table, row) is True, (table, row)
    for table, row in (
            ("causes", {"cause_note": cause.OMITTED_NOTE, "note_binding_salt": None}),
            ("causes", {"cause_note": None}),
            ("events", {"kind": "critique", "fields": json.dumps({"cause_note": cause.OMITTED_NOTE})}),
            ("events", {"kind": "critique", "fields": json.dumps({"cause_note": None})}),
            ("events", {"kind": "gate", "fields": None}),
            ("events", {"kind": "gate", "fields": json.dumps({"verb": "classify"})}),
            ("events", {"kind": "gate", "fields": "{}"})):
        assert portability._note_leaked(table, row) is False, (table, row)


def test_check_roundtrip_is_clean_for_a_live_critique_pair(live_record, tmp_path):
    live_cause_pair(live_record)
    live_record.conn.close()
    result = portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())
    assert result["ok"] and result["note_leaks"] == 0 and not result["mismatches"]
    assert result["first_merge_added"] == {"events": 1, "causes": 1} and result["second_merge_added"] == {}


# --- check-roundtrip ---------------------------------------------------------------

def test_check_roundtrip_fails_on_count_mismatch(live_record, tmp_path, monkeypatch):
    populate(live_record)
    live_record.conn.close()
    real = store.merge_rows

    def lossy(conn, table, rows, key_columns, mode, **kw):
        return real(conn, table, [] if table == "sessions" and mode != "delete" else rows, key_columns, mode, **kw)
    monkeypatch.setattr(store, "merge_rows", lossy)
    result = portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())
    assert not result["ok"] and result["mismatches"] == {"sessions": {"exported": 1, "merged": 0}}
    assert telemetry.main(["check-roundtrip", "--workdir", str(tmp_path / "D2")]) == 1


def test_check_roundtrip_writes_only_into_workdir(live_record, tmp_path):
    populate(live_record)
    live_record.conn.close()
    workdir = tmp_path / "D"
    before = file_state(tmp_path)
    assert telemetry.main(["check-roundtrip", "--workdir", str(workdir)]) == 0
    assert file_state(tmp_path, skip=workdir) == before
    assert {p.name for p in workdir.iterdir()} >= {"copy.sqlite", "export.jsonl.gz", "second.sqlite"}


def test_check_roundtrip_opens_the_live_record_read_only(live_record, tmp_path, monkeypatch):
    populate(live_record)
    live_record.conn.close()
    record = config_root.telemetry_db()
    before = digest(record)
    refused = []
    real = store.backup

    def probing(src_conn, dest_path):
        try:
            src_conn.execute("INSERT INTO meta (key, value) VALUES ('probe', 'x')")
        except sqlite3.OperationalError as err:
            refused.append("readonly" in str(err))
        return real(src_conn, dest_path)
    monkeypatch.setattr(store, "backup", probing)
    assert portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())["ok"]
    assert refused == [True]
    assert digest(record) == before


def test_check_roundtrip_refuses_without_free_disk(live_record, tmp_path, monkeypatch):
    populate(live_record)
    live_record.conn.close()
    real = shutil.disk_usage
    monkeypatch.setattr(portability.shutil, "disk_usage", lambda path: real(path)._replace(free=1))
    with pytest.raises(portability.Refused, match="bytes free"):
        portability.check_roundtrip(tmp_path / "D", config_root.telemetry_db())
    assert not (tmp_path / "D" / "copy.sqlite").exists()
    assert telemetry.main(["check-roundtrip", "--workdir", str(tmp_path / "D2")]) == 2


# --- the text boundary of every position, not of a critique's note alone ----------------
#
# A short phrase is no identifier, and a position that is not text admits none: a value the
# allowlist does not admit refuses the whole transfer by the name of its position, before any
# write, whichever side reads it (lib/telemetry/allowlist.py names the classes).

PHRASE = "a usual short phrase"
REASON = "SENTINEL reason of a check 71bd"
USAGE_SQL = ("UPDATE sessions SET tokens = COALESCE(?, tokens), models = COALESCE(?, models) "
             "WHERE session_id = ?")


def _exported_row(path: Path, table: str, pick=lambda row: True) -> dict:
    return next(line["row"] for line in export_lines(path)[1]
                if line["table"] == table and pick(line["row"]))


def _column_set(path: Path, out: Path, table: str, column: str, value) -> Path:
    """A copy of the export whose rows of `table` carry `value` in `column`."""

    def alter(line) -> None:
        if line["table"] == table:
            line["row"][column] = value

    rewrite_export(path, out=out, row_change=alter)
    return out


def _stored_column(rec: Rec, table: str, column: str, value) -> None:
    """Store `value` in one column past every product writer: a stored row no writer of this
    Core would store."""
    rec.conn.execute(f"UPDATE {table} SET {column} = ?", (value,))


def _stored_event(rec: Rec, kind: str, fields: dict, event_id: str = "free") -> dict:
    """Store an event of `kind` whose payload is `fields` past every product writer; the payload
    is written as the writers write it. Returns `fields`."""
    rec.conn.execute("DELETE FROM events WHERE event_id = ?", (event_id,))
    rec.conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                     "VALUES (?, 's', ?, 'k', 'imported', ?, ?)",
                     (event_id, kind, T1, json.dumps(fields, sort_keys=True, separators=(",", ":"))))
    return fields


def _payload_of(lines: list, kind: str) -> dict:
    return json.loads(next(line["row"]["fields"] for line in lines
                           if line["table"] == "events" and line["row"]["kind"] == kind))


def test_the_usage_of_a_session_crosses_both_sides_as_the_sync_writes_it(records, tmp_path):
    """`sessions.tokens` holds the token counts of a session as JSON text with a space after
    each comma, a count or null under the name of each of the five token fields;
    `sessions.models` holds the names of its models as a JSON list of identifiers
    (lib/telemetry/sync.py). Both leave a record as they are stored and reach the receiver's
    row byte for byte. The column is read as JSON before it is judged (lib/telemetry/allowlist.py,
    json_value): a name outside the token fields, a name that occurs twice at any depth whatever
    its values, a nested value, a phrase, a bare value, a number that is no finite count and a
    text that is no JSON refuse the whole transfer by the column's name, on either side and
    before any write; the value is never named in a refusal. The same row is stored again
    before each case, so every case is refused for its own value alone."""
    a, b = records("a"), records("b")
    tokens = dict(zip(opencode_cost.TOKEN_FIELDS, (12, 3, None, 0, 7)))
    a.put("sessions", session("s", a.origin))
    # The statement the sync runs, on the shapes its readers return.
    a.conn.execute(USAGE_SQL, (json.dumps(tokens, sort_keys=True), json.dumps(["m-1", "m-2"]), "s"))
    stored = ('{"cache_read": 0, "cache_write": 7, "input": 12, "output": 3, "reasoning": null}',
              '["m-1", "m-2"]')
    assert a.rows("SELECT tokens, models FROM sessions") == [stored]
    base = a.export("base")
    exported = _exported_row(base, "sessions")
    assert (exported["tokens"], exported["models"]) == stored
    assert portability._note_leaked("sessions", exported) is False
    assert b.merge(base)["added"] == {"sessions": 1}
    assert b.rows("SELECT tokens, models FROM sessions") == [stored]
    assert json.loads(stored[0]) == tokens
    # A count every row leaves NULL stays unknown (None), not 0, and a compact text is read
    # as the same JSON: the shape of the text does not decide what crosses.
    a.conn.execute(USAGE_SQL, ('{"cache_read":0,"cache_write":null,"input":12.5,"output":0,"reasoning":null}',
                              '["m-3"]', "s"))
    compact = a.rows("SELECT tokens, models FROM sessions")[0]
    assert json.loads(compact[0]) == {"cache_read": 0, "cache_write": None, "input": 12.5, "output": 0,
                                      "reasoning": None}
    assert b.merge(a.export("compact"))["added"] == {}
    assert b.rows("SELECT tokens, models FROM sessions") == [compact]
    a.conn.execute(USAGE_SQL, (stored[0], stored[1], "s"))
    # A session whose usage the sync does not know leaves both columns absent.
    a.put("sessions", session("t", a.origin))
    absent = _exported_row(a.export("absent"), "sessions", lambda row: row["session_id"] == "t")
    assert (absent["tokens"], absent["models"]) == (None, None)
    assert portability._note_leaked("sessions", absent) is False
    assert b.merge(a.path.parent / "absent.jsonl.gz")["added"] == {"sessions": 1}
    assert b.rows("SELECT tokens, models FROM sessions ORDER BY session_id") == [stored, (None, None)]

    sentinel = "SENTINEL usage " + "x" * 20
    refused = (("tokens", json.dumps({"two words": 1})), ("tokens", '{"input": "two words"}'),
               ("tokens", '{"input": {"nested": 1}}'), ("tokens", '{"input": [1]}'),
               ("tokens", '{"input": -1}'), ("tokens", '{"input": true}'), ("tokens", "12"),
               ("tokens", PHRASE), ("tokens", '{"input": 1'), ("tokens", sentinel),
               # A name twice: a reader that keeps the last name would read a valid count,
               # and never the text the first one holds.
               ("tokens", '{"input": 1, "input": 2}'), ("tokens", '{"input": "%s", "input": 2}' % sentinel),
               ("tokens", '{"input": 1, "input": "%s"}' % sentinel),
               ("tokens", '{"input": 2, "cache_read": 1, "input": 3}'),
               ("tokens", '{"input": {"x": 1, "x": 2}}'),
               ("tokens", '{"input": NaN}'), ("tokens", '{"input": Infinity}'),
               ("tokens", '{"input": 1e999}'),
               ("models", '["two words"]'), ("models", '{"model": "m-1"}'), ("models", "m-1"),
               ("models", '["m-1", ["m-2"]]'), ("models", '["m-1", "SENTINEL usage", "m-1"]'),
               ("models", sentinel))
    c = records("c")
    for number, (column, text) in enumerate(refused):
        _stored_column(a, "sessions", column, text)
        try:
            with pytest.raises(portability.Refused, match=rf"sessions\.{column}") as refusal:
                a.export(f"stored-{number}")
            assert text not in str(refusal.value)
            assert not (a.path.parent / f"stored-{number}.jsonl.gz").exists()
        finally:
            _stored_column(a, "sessions", column, exported[column])
        assert a.rows(f"SELECT {column} FROM sessions WHERE session_id = 's'") == [(exported[column],)]
        assert portability._note_leaked("sessions", exported | {column: text}) is True
        changed = _column_set(base, tmp_path / f"usage-{number}.jsonl.gz", "sessions", column, text)
        with pytest.raises(portability.Refused, match=rf"sessions\.{column}") as refusal:
            c.merge(changed)
        assert text not in str(refusal.value) and not any(c.counts().values())
    # The stored row is the row the sync wrote again, and it crosses.
    assert _exported_row(a.export("restored"), "sessions")["tokens"] == stored[0]


def test_a_phrase_is_refused_where_core_fixes_a_name(records, tmp_path, _hold_event_writers_to_the_allowlist):
    """The weight class of a task, of a contour and of a command, and the purpose of a note are
    names Core fixes in code: a name outside them refuses the transfer by its position, on
    either side and before any write; a fixed name crosses as it is. No writer of this Core
    stores a payload that carries such a name."""
    a, b = records("a"), records("b")
    a.put("tasks", task(a.origin, "t", weight_class="substantive"))
    a.put("contours", {"contour_id": "c", "parent_session": "s", **key(a.origin, "t"),
                       "weight_class": "small_change"})
    a.put("sessions", session("s", a.origin, **key(a.origin, "t")))
    a.put("events", event("command", "s", kind="command", fields=json.dumps(
        {"command": "classify", "outcome": "ok", "weight_class": "chat"})))
    a.put("events", event("note", "s", kind="note", fields=json.dumps({"purpose": "lock wait"})))
    base = a.export("base")
    assert _exported_row(base, "tasks")["weight_class"] == "substantive"
    assert _exported_row(base, "contours")["weight_class"] == "small_change"
    assert _payload_of(export_lines(base)[1], "command")["weight_class"] == "chat"
    assert _payload_of(export_lines(base)[1], "note")["purpose"] == "lock wait"
    assert b.merge(base)["added"] == {"tasks": 1, "contours": 1, "sessions": 1, "events": 2}

    stored = (("tasks", "weight_class", "substantive"), ("contours", "weight_class", "small_change"))
    for number, (table, column, name) in enumerate(stored):
        _stored_column(a, table, column, PHRASE)
        try:
            with pytest.raises(portability.Refused, match=rf"{table}\.{column} holds a value that is no"):
                a.export(f"stored-{number}")
        finally:
            _stored_column(a, table, column, name)
        assert portability._note_leaked(table, _exported_row(base, table) | {column: PHRASE}) is True
    payload = (("command", {"command": "classify", "weight_class": PHRASE}, "'weight_class'"),
               ("command", {"command": PHRASE, "weight_class": "chat"}, "'command'"),
               ("note", {"purpose": PHRASE}, "'purpose'"))
    # One stored event stands for every case in turn, so each case is refused for its own value.
    for number, (kind, fields, position) in enumerate(payload):
        _stored_event(a, kind, fields)
        with pytest.raises(portability.Refused, match=f"carries {position}, which is no") as refusal:
            a.export(f"stored-payload-{number}")
        assert PHRASE not in str(refusal.value)
        def to_phrase(line) -> None:
            # The event of the kind under test alone carries the phrase; every other line stays
            # as exported, so the refusal is the one of this value.
            if line["table"] == "events" and line["row"]["kind"] == kind:
                line["row"]["fields"] = json.dumps(fields)
        changed = tmp_path / f"phrase-{number}.jsonl.gz"
        rewrite_export(base, row_change=to_phrase, out=changed)
        with pytest.raises(portability.Refused, match=f"carries {position}, which is no") as refusal:
            b.merge(changed)
        assert PHRASE not in str(refusal.value)
        assert portability._note_leaked("events", {**event("e", "s", kind=kind), "fields": json.dumps(fields)}
                                       ) is True
        conn = store.open_scratch(tmp_path / f"side-{number}.sqlite")
        try:
            for write in (lambda: store._insert_live_event(
                              conn, {"event_id": "e", "session_id": "s", "kind": kind, "provenance": "live",
                                     "time": T1, "fields": fields}, "s", "o"),
                          lambda: importer._put_event(conn, "e", "s", kind, "k", T1, fields)):
                with pytest.raises(AssertionError, match="does not classify"):
                    write()
            assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
        finally:
            conn.close()
    # The guard keeps every refusal for the end of the test; this test refused two per case on
    # purpose, one by each of the two writers.
    assert len(_hold_event_writers_to_the_allowlist) == 2 * len(payload)
    _hold_event_writers_to_the_allowlist.clear()


def test_the_stamp_of_the_live_writer_is_the_integer_one(records, tmp_path):
    """The writer marker a live emitter stamps on its payload is the integer 1. A boolean and a
    float are other values in JSON and refuse the payload, on either side."""
    a, b = records("a"), records("b")
    a.put("sessions", session("s", a.origin))
    a.put("events", event("stamped", "s", kind="gate", fields=json.dumps(
        {**{name: None for name in allowlist.ANY_MEMBERS}, "verb": "classify", emit.WRITER_MARKER: 1})))
    base = a.export("base")
    assert _payload_of(export_lines(base)[1], "gate")[emit.WRITER_MARKER] == 1
    assert b.merge(base)["added"] == {"sessions": 1, "events": 1}
    for number, marker in enumerate((True, 1.0, 2, "1")):
        _stored_event(a, "gate", {"verb": "classify", emit.WRITER_MARKER: marker}, event_id=f"stamp-{number}")
        with pytest.raises(portability.Refused, match=rf"carries '{emit.WRITER_MARKER}', which is no"):
            a.export(f"stored-{number}")
        changed = _column_set(base, tmp_path / f"stamp-{number}.jsonl.gz", "events", "fields",
                              json.dumps({"verb": "classify", emit.WRITER_MARKER: marker}))
        with pytest.raises(portability.Refused, match=rf"carries '{emit.WRITER_MARKER}', which is no"):
            b.merge(changed)
    assert b.counts()["events"] == 1


def test_an_opening_crosses_only_in_a_transfer_that_opted_in_to_text(records, tmp_path):
    """The salt of a note's binding (the opening) is withheld by default. A default transfer
    that carries it is refused before any write, and an independent reader of the transfer's
    lines marks it as a leak. Through a relay of default transfers no opening reaches the last
    record; a receiver of a transfer with text stores the opening, and neither of its default
    exports carries it."""
    a, b, c = records("a"), records("b"), records("c")
    a.put("causes", cause_row(a.origin, note="the prose"))
    ((salt, binding),) = a.rows("SELECT note_binding_salt, note_binding FROM causes")
    plain = a.export("plain")
    clean = _exported_row(plain, "causes")
    assert clean["note_binding_salt"] is None and portability._note_leaked("causes", clean) is False
    carrying = clean | {"note_binding_salt": salt}
    assert portability._note_leaked("causes", carrying) is True
    # A default transfer that carries the opening is refused before any write, whatever else
    # its line holds.
    for number, (note, opening) in enumerate(((cause.OMITTED_NOTE, salt), (None, salt),
                                             (cause.OMITTED_NOTE, "ab" * 16))):
        changed = tmp_path / f"opening-{number}.jsonl.gz"
        rewrite_export(plain, out=changed, row_change=_on_causes(
            lambda row, note=note, opening=opening: row.update(cause_note=note, note_binding_salt=opening)))
        with pytest.raises(portability.Refused,
                           match=r"causes\.note_binding_salt carries the opening") as refusal:
            b.merge(changed)
        assert salt not in str(refusal.value) and not any(b.counts().values())
    assert b.merge(plain)["added"] == {"causes": 1}
    assert b.rows("SELECT cause_note, note_binding_salt FROM causes") == [(cause.OMITTED_NOTE, None)]
    relay = b.export("relay")
    assert c.merge(relay)["added"] == {"causes": 1}
    assert c.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes"
                  ) == [(cause.OMITTED_NOTE, None, binding)]
    assert salt not in every_text(relay)
    with_text = a.export("text", with_text=True)
    assert _exported_row(with_text, "causes")["note_binding_salt"] == salt
    assert b.merge(with_text)["notes_filled"] == 1
    assert b.rows("SELECT cause_note, note_binding_salt FROM causes") == [("the prose", salt)]
    after_plain, after_text = b.export("after-plain"), b.export("after-text", with_text=True)
    assert _exported_row(after_plain, "causes")["note_binding_salt"] is None
    assert _exported_row(after_text, "causes")["note_binding_salt"] == salt
    assert salt not in every_text(after_plain)
    assert c.merge(after_plain)["notes_filled"] == 0
    assert c.rows("SELECT cause_note, note_binding_salt FROM causes") == [(cause.OMITTED_NOTE, None)]


def test_the_text_of_any_kind_is_withheld_by_default_and_carried_with_text(records):
    """A member classified as text (the reason of a check) is withheld by a default transfer and
    carried by one that opted in to text. A transfer that did not opt in to text and carries
    it is refused before any write. An event without a payload crosses as it is."""
    a, b, c = records("a"), records("b"), records("c")
    a.put("sessions", session("s", a.origin))
    a.put("events", event("check", "s", kind="check", fields=json.dumps(
        {"check": "suite_gate", "reason": REASON, "exit": 1})))
    a.put("events", event("bare", "s", kind="report", fields=None))
    plain = a.export("plain")
    lines = export_lines(plain)[1]
    assert _payload_of(lines, "check") == {"check": "suite_gate", "reason": cause.OMITTED_NOTE, "exit": 1}
    assert REASON not in every_text(plain)
    assert _exported_row(plain, "events", lambda row: row["event_id"] == "bare")["fields"] is None
    assert all(portability._note_leaked(line["table"], line["row"]) is False for line in lines)
    assert b.merge(plain)["added"] == {"sessions": 1, "events": 2}
    assert json.loads(b.rows("SELECT fields FROM events WHERE event_id = 'check'")[0][0]
                      )["reason"] == cause.OMITTED_NOTE
    text = a.export("text", with_text=True)
    assert _payload_of(export_lines(text)[1], "check")["reason"] == REASON
    assert c.merge(text)["added"] == {"sessions": 1, "events": 2}
    assert json.loads(c.rows("SELECT fields FROM events WHERE event_id = 'check'")[0][0]
                      )["reason"] == REASON
    assert REASON not in every_text(c.export("after"))


def test_a_value_outside_its_class_refuses_the_transfer_before_any_write(records, tmp_path):
    """A column that holds a value outside its class refuses the transfer by the column's
    name on either side, before any write."""
    a, b = records("a"), records("b")
    populate(a)
    base = a.export("base")
    outside = (("sessions", "depth", "many"), ("tasks", "synthetic", 2), ("tasks", "status", PHRASE),
               ("token_usage", "transcript", " a"), ("events", "time", PHRASE),
               ("events", "source_key", PHRASE))
    for number, (table, column, value) in enumerate(outside):
        changed = _column_set(base, tmp_path / f"class-{number}.jsonl.gz", table, column, value)
        with pytest.raises(portability.Refused,
                           match=rf"{table}\.{column} holds a value that is no") as refusal:
            b.merge(changed)
        assert PHRASE not in str(refusal.value) and not any(b.counts().values())
        if (table, column) == ("tasks", "synthetic"):
            # The record itself refuses to hold a flag that is no flag, so no export of a
            # stored row can ever carry this value.
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                _stored_column(a, table, column, value)
            continue
        try:
            _stored_column(a, table, column, value)
            with pytest.raises(portability.Refused, match=rf"{table}\.{column} holds a value that is no"):
                a.export(f"stored-{number}")
        finally:
            # The row is put back as it was, so the next case is refused for its own value.
            _stored_column(a, table, column, _exported_row(base, table)[column])
        assert portability._note_leaked(table, _exported_row(base, table) | {column: value}) is True


def test_merge_refuses_a_payload_version_this_core_does_not_hold(records, tmp_path):
    """The header names the version of the allowlist its lines are read by. A version this
    Core does not hold, or one that is not a whole number, refuses the whole export before
    any write. An export taken before the payload was versioned names none and is read as
    version 1."""
    a, b = records("a"), records("b")
    populate(a)
    base = a.export("base")
    assert export_lines(base)[0]["payload_version"] == allowlist.PAYLOAD_VERSION
    for number, version in enumerate((2, 0, "1", True, None, 1.5)):
        def change(header, version=version) -> None:
            header["payload_version"] = version
        changed = tmp_path / f"version-{number}.jsonl.gz"
        rewrite_export(base, out=changed, header_change=change)
        with pytest.raises(portability.Refused, match="payload version"):
            b.merge(changed)
        assert not any(b.counts().values())
    legacy = tmp_path / "legacy.jsonl.gz"
    rewrite_export(base, out=legacy, header_change=lambda header: header.pop("payload_version"))
    assert b.merge(legacy)["added"]


def test_check_roundtrip_reads_again_every_line_of_a_default_transfer(records, tmp_path):
    """The round-trip check reads the export it made a second time, as a reader of the
    transfer would: usage, a payload with text, a bound note and an event without a payload
    hold nothing a default transfer withholds, and a transfer a later export of that copy
    made is refused when a line of it carries what a default transfer withholds."""
    a = records("a")
    populate(a)
    live_cause_pair(a)
    a.put("sessions", session("used", a.origin, tokens='{"input": 1, "output": null}', models='["m-1"]'))
    a.put("events", event("check", "a-s", kind="check", fields=json.dumps({"check": "c", "reason": "why"})),
          event("bare", "a-s", kind="report", fields=None))
    result = portability.check_roundtrip(tmp_path / "roundtrip", a.path)
    assert result["ok"] and result["note_leaks"] == 0 and result["text_rows"] == 0, result


def _world_with_withheld_text(records, name="a") -> Rec:
    """A private record holding one row of most tables, a text artifact, a bound critique note,
    an event whose payload holds text and an event without a payload."""
    a = records(name)
    populate(a)
    live_cause_pair(a)
    a.put("sessions", session("used", a.origin, tokens='{"input": 1, "output": null}', models='["m-1"]'))
    a.put("events", event("check", "a-s", kind="check", fields=json.dumps({"check": "c", "reason": "why"})),
          event("bare", "a-s", kind="report", fields=None))
    return a


# Each one line of a default export changed in one way a reader of the transfer must refuse.
# `pick` tells the changed line, `change` alters it in place.
_CHANGED_LINES = [
    ("real prose in the place of a withheld note",
     lambda line: line["table"] == "causes",
     lambda line: line["row"].__setitem__("cause_note", NOTE_SENTINEL)),
    ("a payload that keeps its text",
     lambda line: line["row"].get("event_id") == "check",
     lambda line: line["row"].__setitem__("fields", json.dumps({"check": "c", "reason": "why"}))),
    ("a member of the line this format does not declare",
     lambda line: line["table"] == "stages",
     lambda line: line.__setitem__("extra", 1)),
    ("an origin that is no identifier",
     lambda line: line["table"] == "contours",
     lambda line: line.__setitem__("origin", "an origin with spaces")),
    ("a note under another origin than its row's",
     lambda line: line["table"] == "causes",
     lambda line: line.__setitem__("origin", "fixture:other")),
    ("a structured column holding a value of the wrong kind",
     lambda line: line["table"] == "token_usage",
     lambda line: line["row"].__setitem__("input_tokens", "three")),
]


def _roundtrip_with(records, tmp_path, monkeypatch, changes, name="a") -> dict:
    """The product's round-trip check on a private record, where the export the check made
    was changed in place by `changes` — each on the lines it picks — after its two merges,
    before the check reads it a last time."""
    a = _world_with_withheld_text(records, name)
    real = portability.merge
    merges = []

    def merge(conn, path):
        outcome = real(conn, path)
        merges.append(outcome)
        if len(merges) == 2 and changes:
            def alter(line) -> None:
                for pick, change in changes:
                    if pick(line):
                        change(line)
            rewrite_export(path, row_change=alter)
        return outcome
    monkeypatch.setattr(portability, "merge", merge)
    return portability.check_roundtrip(tmp_path / f"roundtrip-{name}", a.path)


@pytest.mark.parametrize("name, pick, change", _CHANGED_LINES, ids=[case[0] for case in _CHANGED_LINES])
def test_check_roundtrip_counts_one_changed_line_of_a_default_export(records, tmp_path, monkeypatch, name, pick,
                                                                   change):
    """A line of the export a round trip made that carries what a default transfer withholds,
    in each way the reader of a transfer refuses, is counted once by the reading after the
    merges, and the round trip is not ok."""
    result = _roundtrip_with(records, tmp_path, monkeypatch, [(pick, change)])
    # (lines counted, the verdict) as the check returned them.
    assert (result["note_leaks"], result["ok"]) == (1, False), (name, result["note_leaks"], result["ok"])


def test_check_roundtrip_counts_every_changed_line_and_nothing_else(records, tmp_path, monkeypatch):
    """Five lines changed, and the lines left alone, count none: a line changed in two ways —
    the causes line here — still counts once."""
    none = _roundtrip_with(records, tmp_path, monkeypatch, [], "none")
    assert (none["note_leaks"], none["ok"]) == (0, True), none
    every = _roundtrip_with(records, tmp_path, monkeypatch, [(pick, change) for _, pick, change in _CHANGED_LINES],
                            "every")
    # The six changes fall on five lines: the note's prose and its origin change one line.
    assert (every["note_leaks"], every["ok"]) == (5, False), (every["note_leaks"], every["ok"])


def test_check_roundtrip_counts_a_text_row_of_an_export_made_with_text(records, tmp_path, monkeypatch):
    """An export made with the opt-in carries the artifact table; the check counts its row."""
    real = portability.export
    monkeypatch.setattr(portability, "export", lambda record, out, with_text=False, taken_at=None: real(
        record, out, with_text=True, taken_at=taken_at))
    a = _world_with_withheld_text(records)
    result = portability.check_roundtrip(tmp_path / "roundtrip", a.path)
    assert (result["text_rows"], result["ok"]) == (1, False), (result["text_rows"], result["ok"])


# --- streaming and validation before any write ---------------------------------------

def _events_record(records, name: str, n: int) -> Rec:
    rec = records(name)
    rec.put("sessions", session("s", rec.origin))
    store.merge_rows(rec.conn, "events", (event(f"{name}-{i:07d}", "s", source_key="k") for i in range(n)),
                     portability.MERGE_KEYS["events"], "ignore")
    return rec


def _merge_peak_bytes(target: Rec, export: Path) -> int:
    tracemalloc.start()
    try:
        target.merge(export)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_merge_memory_stays_bounded_as_the_export_grows(records, monkeypatch):
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 100)
    small, large = _events_record(records, "small", 1_000), _events_record(records, "large", 8_000)
    small_peak = _merge_peak_bytes(records("small-target"), small.export("small", T1))
    large_target = records("large-target")
    large_peak = _merge_peak_bytes(large_target, large.export("large", T1))
    assert large_target.counts()["events"] == 8_000
    assert large_peak < small_peak * 1.5 + 256 * 1024, (small_peak, large_peak)
    assert large_peak < 4 * 1024 * 1024, large_peak


def test_merge_commits_in_chunks(records, monkeypatch):
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 2)
    a = records("a")
    transactions = []
    real = store._merge_transaction

    def counting(conn, work):
        transactions.append(1)
        return real(conn, work)
    monkeypatch.setattr(store, "_merge_transaction", counting)
    assert store.merge_rows(a.conn, "tasks", (task(a.origin, f"t{i}") for i in range(5)),
                            portability.MERGE_KEYS["tasks"], "ignore") == 5
    assert len(transactions) == 3


def test_merge_refuses_a_truncated_export(records):
    a, b = records("a"), records("b")
    populate(a)
    short = a.export("short", T1)
    header, lines = export_lines(short)
    short.unlink()
    with gzip.open(short, "wt", encoding="utf-8") as handle:
        for obj in [header, *lines[:-1]]:
            handle.write(json.dumps(obj) + "\n")
    cut = a.export("cut", T2)
    cut.write_bytes(cut.read_bytes()[:-20])
    before = b.counts()
    with pytest.raises(portability.Refused, match="truncated or altered"):
        b.merge(short)
    with pytest.raises(portability.Refused, match="truncated or corrupt"):
        b.merge(cut)
    assert b.counts() == before


def test_merge_refuses_an_unknown_column_before_writing(records):
    a, b = records("a"), records("b")
    populate(a)
    newer = a.export("newer", T1)
    rewrite_export(newer, row_change=lambda line: line["row"].update(future_col=1)
                   if line["table"] == "sessions" else None)
    before = b.counts()
    with pytest.raises(portability.Refused, match="future_col"):
        b.merge(newer)
    assert b.counts() == before


def test_merge_refuses_a_column_the_record_itself_cannot_store_before_writing(records):
    """A column this Core classifies, in a record whose table lacks it, is refused by the merge
    before any write and by its name: the check is not left to the storage, whose error would
    come after rows before it were written. No record of this Core lacks such a column (its
    migrations add every one), so the record is made by hand, on the private copy of a test."""
    a, b = records("a"), records("b")
    populate(a)
    newer = a.export("newer", T1)
    b.conn.execute("ALTER TABLE sessions DROP COLUMN core_head")
    assert "core_head" not in store.table_columns(b.conn, "sessions")
    assert allowlist.column_class("sessions", "core_head") is not None
    before = b.counts()
    with pytest.raises(portability.Refused, match=r"sessions has no column\(s\) \['core_head'\] here"):
        b.merge(newer)
    assert b.counts() == before


def test_merge_refuses_a_line_without_origin_or_merge_key_before_writing(records):
    a, b = records("a"), records("b")
    populate(a)

    def drop_origin(line):
        if line["table"] == "losses":
            line.pop("origin")

    def drop_key(line):
        if line["table"] == "losses":
            line["row"].pop("session_id")
    cases = [(drop_origin, None, "no origin"), (drop_key, None, "merge-key column"),
             (None, lambda h: h.update(origin=""), "origin ''"), (None, lambda h: h.update(origin=7), "origin 7")]
    for n, (row_change, header_change, message) in enumerate(cases):
        bad = a.export(f"bad-{n}", T1)
        rewrite_export(bad, header_change=header_change, row_change=row_change)
        with pytest.raises(portability.Refused, match=message):
            b.merge(bad)
        assert b.counts() == {t: 0 for t in b.counts()}, message


def test_superseded_select_runs_outside_the_write_transaction(records):
    holder, liver, target = records("holder"), records("liver"), records("target")
    holder.put("sessions", session("old", holder.origin))
    holder.put("events", event("imported-1", "old", provenance="imported"))
    liver.put("sessions", session("new", liver.origin))
    liver.put("events", event("live-1", "new", backref_id="imported-1"))
    target.merge(holder.export("imported", T1))
    selects = []
    target.conn.set_trace_callback(
        lambda sql: selects.append(target.conn.in_transaction) if "SELECT backref_id FROM events" in sql else None)
    try:
        assert target.merge(liver.export("live", T1))["superseded"] == 1
    finally:
        target.conn.set_trace_callback(None)
    assert selects and not any(selects), selects
    assert target.rows("SELECT event_id FROM events") == [("live-1",)]


def test_merge_refuses_a_malformed_header(records):
    a, b = records("a"), records("b")
    populate(a)
    for field in ("table_versions", "fixture_sha256", "origin", "counts"):
        bad = a.export(f"no-{field}", T1)
        rewrite_export(bad, header_change=lambda h, f=field: h.pop(f))
        with pytest.raises(portability.Refused, match=field):
            b.merge(bad)
    bad = a.export("bad-time", T1)
    rewrite_export(bad, header_change=lambda h: h.update(taken_at="never"))
    with pytest.raises(portability.Refused, match="no time"):
        b.merge(bad)
    assert b.counts() == {t: 0 for t in b.counts()}


# --- row origins --------------------------------------------------------------------

def test_unresolved_row_round_trip_leaves_its_owner_row_unchanged(records):
    a, b = records("a"), records("b")
    a.put("token_usage", {"message_id": "m", "session_id": "no-session-row", "input_tokens": 3})
    first = a.export("a1", T1)
    assert [line["origin"] for line in export_lines(first)[1] if line["table"] == "token_usage"] == [None]
    b.merge(first)
    a.set("token_usage", {"message_id": "m", "session_id": "no-session-row", "input_tokens": 9})
    a.merge(b.export("b1", T2))
    assert a.rows("SELECT input_tokens FROM token_usage") == [(9,)]


def test_unresolved_row_merges_insert_or_ignore_where_the_receiver_resolves_it(records):
    x, y = records("x"), records("y")
    y.put("token_usage", {"message_id": "m", "session_id": "ys", "input_tokens": 9})
    x.put("sessions", session("ys", y.origin))
    x.put("token_usage", {"message_id": "m", "session_id": "ys", "input_tokens": 3})
    assert x.merge(y.export("y1", T1))["fresh"]
    assert x.rows("SELECT input_tokens FROM token_usage") == [(3,)]


def test_upsert_never_overwrites_a_stored_row_of_another_origin(records):
    a, b = records("a"), records("b")
    b.put("sessions", session("s", b.origin, core_head="hb"))
    a.put("sessions", session("s", a.origin, core_head="ha"))
    assert b.merge(a.export("a", T1))["fresh"]
    assert b.rows("SELECT origin, core_head FROM sessions") == [(b.origin, "hb")]


# --- quiet read of the record ----------------------------------------------------------

def _probe_reads(monkeypatch) -> list:
    modes = []
    real = store._read_with

    def probing(record, read, immutable):
        modes.append(immutable)
        return real(record, read, immutable)
    monkeypatch.setattr(store, "_read_with", probing)
    return modes


def test_read_quietly_reads_plainly_while_a_wal_exists(records, monkeypatch):
    a = records("a")
    populate(a)
    assert a.path.with_name(a.path.name + "-wal").exists()
    modes, discards = _probe_reads(monkeypatch), []
    count = store.read_record_quietly(a.path, lambda conn: store.table_counts(conn, ["tasks"]),
                                      lambda: discards.append(1))
    assert count == {"tasks": 1} and modes == [False] and not discards


def test_read_quietly_discards_a_read_when_the_record_changes(records, monkeypatch):
    a = records("a")
    populate(a)
    a.conn.close()
    assert not a.path.with_name(a.path.name + "-wal").exists()
    modes, discards, reads = _probe_reads(monkeypatch), [], []

    def read(conn):
        reads.append(1)
        if len(reads) == 1:
            writer = store.open_for_merge(a.path)
            store.merge_rows(writer, "tasks", [task(a.origin, "added")], portability.MERGE_KEYS["tasks"], "ignore")
            writer.close()
        return store.table_counts(conn, ["tasks"])
    assert store.read_record_quietly(a.path, read, lambda: discards.append(1)) == {"tasks": 2}
    assert modes == [True, False] and discards == [1]


def test_read_quietly_retries_after_an_immutable_read_error(records, monkeypatch):
    a = records("a")
    populate(a)
    a.conn.close()
    modes, discards = _probe_reads(monkeypatch), []

    def read(conn):
        if len(modes) == 1:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return store.table_counts(conn, ["tasks"])
    assert store.read_record_quietly(a.path, read, lambda: discards.append(1)) == {"tasks": 1}
    assert modes == [True, False] and discards == [1]


def test_export_removes_a_partial_file_on_error(records, monkeypatch):
    a = records("a")
    populate(a)
    real = store.export_rows

    def failing(conn, table, origin_sql):
        yield from real(conn, table, origin_sql)
        raise RuntimeError("disk gone")
    monkeypatch.setattr(store, "export_rows", failing)
    out = a.path.parent / "partial.jsonl.gz"
    with pytest.raises(RuntimeError, match="disk gone"):
        portability.export(a.path, out)
    assert not out.exists()
    out.write_bytes(b"kept")
    with pytest.raises(FileExistsError):
        portability.export(a.path, out)
    assert out.read_bytes() == b"kept"


# --- merge: the second pass stores what the first pass checked, and nothing else ----------

def _all_rows(rec: Rec) -> dict:
    """Every row of every merged table of the record, as it is stored, in storage order."""
    return {t: rec.rows(f'SELECT * FROM "{t}" ORDER BY rowid') for t in portability.MERGE_KEYS
            if t in store.table_names(rec.conn)}


def _sorted_rows(rec: Rec) -> dict:
    """Every row of every merged table of the record, each table's rows in one fixed order: what
    the record holds, whatever order the rows are stored in (a row that a merge deleted and
    the taking back of its writes stores again gets a new row number, and so its place)."""
    return {t: sorted(rows, key=repr) for t, rows in _all_rows(rec).items()}


def _nothing_stored(rec: Rec) -> bool:
    """Whether the record holds no row in any merged table."""
    return not any(_all_rows(rec).values())


def _watermarks(rec: Rec) -> list:
    """The exports of which the record holds that they were merged, as (origin, taken_at)."""
    return rec.rows("SELECT origin, taken_at FROM merge_state ORDER BY origin")


def _held_for_undo(rec: Rec) -> list:
    """What a merge holds in the record for undo, as (step, table, key, stored row before the write)."""
    return rec.rows("SELECT step, table_name, key, old_row FROM merge_undo ORDER BY step, table_name, key")


def _bookkeeping(rec: Rec) -> tuple:
    """What the record holds beside the rows of its tables, in the order (exports merged, rows held
    for undo, the end mark of a merge that kept its writes)."""
    return (_watermarks(rec), _held_for_undo(rec), rec.rows("SELECT id FROM merge_done"))


@contextlib.contextmanager
def _reopened(path: Path):
    """The record at `path`, opened anew for as long as the block runs: what the next process
    finds there."""
    conn = store.open_for_merge(path)
    try:
        yield Rec(path, conn)
    finally:
        conn.close()


def _column_changed(path: Path, table: str, column: str, missing: bool) -> Path:
    """A copy of the export whose rows of `table` leave `column` out (`missing`), or carry NULL
    in its place."""
    def change(line) -> None:
        if line["table"] == table:
            if missing:
                line["row"].pop(column, None)
            else:
                line["row"][column] = None
    out = path.with_name(f"{path.stem}-{column}-{'absent' if missing else 'null'}.jsonl.gz")
    rewrite_export(path, out=out, row_change=change)
    return out


def _rows_a_row_cannot_leave_out(rec: Rec) -> None:
    """One row in every table that holds a column its rows can neither leave out nor carry as
    NULL."""
    populate(rec)
    rec.put("causes", cause_row(rec.origin, note="a note"))
    rec.put("context_births", {"birth_id": "b", "session_id": "a-s", "kind": "spawn", "born_at": T1})
    rec.put("judge_usage", {"usage_id": "u", "session_id": "a-s", "judge": "advisor", "ts": T1,
                            "has_usage": 1})
    rec.put("standing_surface", {"origin": rec.origin, "core_head": "h1", "bytes": 1,
                                "static_bytes": 1, "hook_bytes": 0})


@pytest.mark.parametrize("with_text", [False, True])
def test_merge_refuses_a_row_the_record_could_not_store_before_any_write(records, with_text):
    """A line that leaves out a column the table holds as NOT NULL without a default, or carries
    NULL in one it holds as NOT NULL, is refused by the first pass. Left to the insert, the
    same line failed behind the rows of the lines before it. Every such column of the record
    that the export carries is tried both ways. A column the table declares with a default is
    the one exception: a line of an earlier export leaves it out, because the table did not
    hold it yet, and the record reads the line with that default; NULL in the same column is
    refused like NULL in any other."""
    a, kept = records("a"), records("kept")
    _rows_a_row_cannot_leave_out(a)
    export = a.export("full", T1, with_text=with_text)
    added = kept.merge(export)["added"]
    assert "standing_surface" in added
    assert ("artifacts" in added) is with_text
    present = {(line["table"], column) for line in export_lines(export)[1] for column in line["row"]}
    b = records("b")
    checked, defaulted = set(), set()
    for table in portability.MERGE_KEYS:
        needed, never_null = store.required_columns(a.conn, table)
        for column in sorted(set(needed) | never_null | set(portability.MERGE_KEYS[table])):
            if (table, column) not in present:
                continue
            if column in portability.MERGE_KEYS[table]:
                expected = {True: r"has no merge-key column", False: r"NULL in its merge-key column"}
            elif column in needed:
                expected = {True: r"carries no value for required column",
                            False: r"carries no value for required column\(s\) \[\] and NULL in \["}
                if table == "causes" and column == "origin":
                    # A causes line names the origin of its row; a row that leaves the origin out
                    # or holds NULL in it stands under none, and that rule refuses it first.
                    expected = {missing: r"carries its row under another origin than the row names"
                                for missing in (True, False)}
            else:
                # NOT NULL with a default: left out it is read with the default; NULL is refused.
                expected = {False: r"carries no value for required column\(s\) \[\] and NULL in \["}
                defaulted.add(f"{table}.{column}")
                earlier = records(f"earlier-{table}-{column}")
                assert earlier.merge(_column_changed(export, table, column, True))["added"] == added
                names = [d[1] for d in kept.conn.execute(f"PRAGMA table_info({table})")]
                (full,), (read,) = (rec.rows(f"SELECT * FROM {table}") for rec in (kept, earlier))
                # Each of the four is declared DEFAULT 0: the line is stored as the full one was,
                # with that one value replaced by the default.
                at = names.index(column)
                assert read == full[:at] + (0,) + full[at + 1:]
            for missing in expected:
                with pytest.raises(portability.Refused, match=expected[missing]) as refused:
                    b.merge(_column_changed(export, table, column, missing))
                assert column in str(refused.value)
                assert _nothing_stored(b), (table, column, missing)
            checked.add(f"{table}.{column}")
    assert {"events.session_id", "events.time", "events.event_id", "causes.origin",
            "context_births.kind", "judge_usage.has_usage", "standing_surface.bytes",
            "tasks.synthetic", "losses.count"} <= checked
    assert {"causes.imported", "causes.interval_unknown", "tasks.synthetic", "losses.count"} <= defaulted
    assert ("artifacts.text" in checked) is with_text


def test_a_refusal_behind_the_first_chunk_stores_nothing_and_fills_nothing(records, monkeypatch):
    """A line the export holds behind its first chunk of rows, at the real store.MERGE_CHUNK_ROWS,
    is refused before any write: no chunk of the lines before it is stored, the omission the
    valid export of the same source would fill stays withheld, and the source is not marked
    anew. The merge of the valid export then shows where the refused line stands: its events are
    stored in more than one chunk, and the omission is filled before the table of that line is
    reached."""
    a, b = records("a"), records("b")
    populate(a)
    a.put("causes", cause_row(a.origin, note="the prose"))
    store.merge_rows(a.conn, "events",
                     (event(f"e-{i:07d}", "a-s", source_key="k")
                      for i in range(store.MERGE_CHUNK_ROWS + 1)),
                     portability.MERGE_KEYS["events"], "ignore")
    assert store.MERGE_CHUNK_ROWS >= 50_000
    plain = a.export("plain", T1)
    assert b.merge(plain)["added"]["causes"] == 1
    withheld = b.rows("SELECT cause_note, note_binding_salt FROM causes")
    assert withheld == [(cause.OMITTED_NOTE, None)]
    enriched = a.export("enriched", T2, with_text=True)
    log = []
    real_rows, real_fill = store.merge_rows, store.fill_omitted_note

    def rows(conn, table, *args, **kwargs):
        log.append(("rows", table))
        return real_rows(conn, table, *args, **kwargs)

    def fill(conn, cause_id, *args, **kwargs):
        log.append(("fill", cause_id))
        return real_fill(conn, cause_id, *args, **kwargs)
    monkeypatch.setattr(store, "merge_rows", rows)
    monkeypatch.setattr(store, "fill_omitted_note", fill)
    late = _column_changed(enriched, "losses", "loss_mode_table_version", missing=True)
    before, mark, file = _all_rows(b), store.merge_watermark(b.conn, a.origin), digest(late)
    assert mark is not None
    with pytest.raises(portability.Refused, match="a losses row loss_mode is not a member of loss_modes "
                                                 "at the loss_mode_table_version the row states"):
        b.merge(late)
    assert log == []
    assert _all_rows(b) == before
    assert b.rows("SELECT cause_note, note_binding_salt FROM causes") == withheld
    assert store.merge_watermark(b.conn, a.origin) == mark
    assert digest(late) == file
    with _reopened(b.path) as reopened:
        assert _bookkeeping(reopened) == ([(a.origin, T1)], [], [])
    assert b.merge(enriched)["notes_filled"] == 1
    chunk_stores = [n for n, entry in enumerate(log) if entry == ("rows", "events")]
    assert len(chunk_stores) >= 2
    assert chunk_stores[-1] < log.index(("fill", "c")) < log.index(("rows", "losses"))


def test_merge_stores_nothing_of_a_file_replaced_after_it_was_checked(records, monkeypatch):
    a, b = records("a"), records("b")
    populate(a)
    export = a.export("e", T1)
    real = portability._validate
    identities = []

    def checked_then_replaced(conn, path):
        checked = real(conn, path)
        identities.append(portability._file_identity(path))
        rewrite_export(export, out=export.with_name("replaced.jsonl.gz"),
                       row_change=lambda line: line["row"].update(core_head="h2")
                       if line["table"] == "sessions" else None)
        export.with_name("replaced.jsonl.gz").replace(export)
        return checked
    monkeypatch.setattr(portability, "_validate", checked_then_replaced)
    # The file that stands there after the check is another file, of another size.
    with pytest.raises(portability.Refused, match="changed after it was checked: nothing of it was stored"):
        b.merge(export)
    assert portability._file_identity(export)[2] != identities[0][2]
    assert _nothing_stored(b)


def test_the_second_pass_refuses_where_it_reads_other_bytes_than_it_checked(records, monkeypatch):
    """The file is read a second time for the writes, and a chunk is stored only where the
    bytes that pass reads are the bytes the first pass checked. Where its lines from a table on
    are other bytes (an export rewritten in place, of the same size and time, stands there as
    the same file), the merge refuses there. The rows of the tables before that one were stored
    by then, each chunk in a transaction of its own: the merge takes them back, and the record,
    opened anew, holds nothing of the file and no service mark."""
    a, b, c, d = records("a"), records("b"), records("c"), records("d")
    populate(a)
    export = a.export("e", T1)
    stored = []
    real = store.merge_rows

    def rows(conn, table, *args, **kwargs):
        stored.append(table)
        return real(conn, table, *args, **kwargs)
    monkeypatch.setattr(store, "merge_rows", rows)
    real_lines = portability._read_lines

    def lines_whose_second_pass_reads_other_bytes_from(table):
        """A reader of the export for the two passes of one merge: the second pass reads other
        bytes from the lines of `table` on, so that the file no longer holds what was checked."""
        passes = []

        def lines(path):
            passes.append(path)
            second = len(passes) == 2
            other = False
            for raw, line in real_lines(path):
                other = other or (second and line.get("table") == table)
                yield (raw + b" " if other else raw), line
        return lines

    monkeypatch.setattr(portability, "_read_lines", lines_whose_second_pass_reads_other_bytes_from("losses"))
    with pytest.raises(portability.Refused, match="its rows from losses on are not the rows that were checked"):
        b.merge(export)
    # The refusal came in the second pass, behind the tables the export holds before losses.
    assert stored and "losses" not in stored and stored[-1] == "token_usage", stored
    with _reopened(b.path) as reopened:
        assert _nothing_stored(reopened)
        assert _bookkeeping(reopened) == ([], [], [])
    stored.clear()
    monkeypatch.setattr(portability, "_read_lines", lines_whose_second_pass_reads_other_bytes_from("tasks"))
    with pytest.raises(portability.Refused, match="its rows from tasks on are not the rows that were checked"):
        c.merge(export)
    assert stored == []
    with _reopened(c.path) as reopened:
        assert _nothing_stored(reopened)
        assert _bookkeeping(reopened) == ([], [], [])
    # The export whose bytes both passes read alike is stored table by table, as many rows of
    # each table as its header declares.
    stored.clear()
    added = d.merge(export)["added"]
    assert stored == [t for t in portability.MERGE_KEYS if t in added]
    assert added == {t: n for t, n in export_lines(export)[0]["counts"].items() if n}


@pytest.mark.parametrize("count", [2 ** 63, -2 ** 63 - 1])
def test_merge_refuses_an_integer_the_record_cannot_store_before_any_write(records, count):
    """A count that the allowlist's number class admits and the record cannot store (outside the
    range of a SQLite integer) failed at the insert, behind the rows of the lines before it. The
    first pass refuses it, naming the column."""
    a, b = records("a"), records("b")
    populate(a)
    export = a.export("e", T1)
    wide = export.with_name("wide.jsonl.gz")
    rewrite_export(export, out=wide, row_change=lambda line: line["row"].update(count=count)
                   if line["table"] == "losses" else None)
    assert allowlist.column_violation("losses", "count", count) is None
    with pytest.raises(portability.Refused,
                       match=r"an integer outside the range the record stores in column\(s\) \['count'\]"):
        b.merge(wide)
    with _reopened(b.path) as reopened:
        assert _nothing_stored(reopened)
        assert _bookkeeping(reopened) == ([], [], [])
    assert b.merge(export)["added"]["losses"] == 1


def _filling_merge(records, with_text: bool) -> tuple:
    """A source record, the export of it that a receiving record already merged without text,
    and a receiving record that merged it: it holds the withheld cause, an imported event a live
    row of its own supersedes only after that live row arrives, and the watermark of the source.
    The enriched export, merged into it, replaces stored rows, stores new ones, fills the omission
    and deletes the superseded event."""
    a, b = records("a"), records("b")
    populate(a)
    a.put("causes", cause_row(a.origin, note="the prose"))
    plain = a.export("plain", T1)
    b.merge(plain)
    b.put("sessions", session("b-s", b.origin))
    b.put("events", event("live-1", "b-s", backref_id="a-e2"))
    return a, b, plain, a.export("enriched", T2, with_text=with_text)


def _delivered(rec: Rec) -> tuple:
    """What shows that the export of _filling_merge is stored in the record, in a form equal
    for the receiving record and for its twin, whose rows of its own carry its own origin."""
    return ({t: len(rows) for t, rows in _all_rows(rec).items()},
            rec.rows("SELECT event_id FROM events ORDER BY event_id"),
            rec.rows("SELECT cause_id, cause_note, note_binding IS NOT NULL, note_binding_salt IS NOT NULL "
                     "FROM causes"))


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("disk I/O error"), KeyboardInterrupt()],
                         ids=["write-error", "interrupt"])
def test_a_merge_that_fails_stores_all_of_its_export_or_none(records, tmp_path, monkeypatch, failure):
    """Every write transaction of one merge is failed in turn, from the first table's to the
    last one behind the watermark and the mark that keeps the writes: a write error, and an
    interrupt of the process. The rows a merge holds for undo are dropped two at a time, so
    that dropping takes several writes. A failure before the mark leaves the record, on the
    connection that merged and opened anew alike, with the rows it held before, its watermarks
    and no row held for undo. A failure from the mark on, behind a chunk of the held rows
    dropped and in the next write among them, leaves the export whole in the record: its rows,
    its watermark, the omitted note filled, no row held for undo and no mark. The source
    record and the export are left as they were. The merge without a failure then stores the
    export whole."""
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 2)
    a, b, plain, enriched = _filling_merge(records, with_text=True)
    before, service, source, file = _sorted_rows(b), _bookkeeping(b), _all_rows(a), digest(enriched)
    real = store._merge_transaction
    twin = records("twin")
    twin.merge(plain)
    twin.put("sessions", session("b-s", twin.origin))
    twin.put("events", event("live-1", "b-s", backref_id="a-e2"))

    def recording(conn, work):
        value = real(conn, work)
        recording.after.append((conn.execute("SELECT COUNT(*) FROM merge_undo").fetchone()[0],
                                conn.execute("SELECT 1 FROM merge_done").fetchone() is not None))
        return value
    recording.after = []
    monkeypatch.setattr(store, "_merge_transaction", recording)
    expected = twin.merge(enriched)
    monkeypatch.setattr(store, "_merge_transaction", real)
    writes = len(recording.after)
    # The merge writes more than its tables' rows: the watermark with the mark, and dropping
    # what it held, are among them. The mark is the one boundary: the writes before it go back
    # when a later one fails, those from it on stay.
    boundary = next(n for n, (_, marked) in enumerate(recording.after, 1) if marked)
    held = recording.after[boundary - 1][0]
    assert recording.after[-1] == (0, False)
    # A chunk of two rows after the other, then the empty chunk, then the removal of the mark.
    assert [rows for rows, _ in recording.after[boundary:]] == [*range(held - 2, -1, -2), 0, 0]
    assert len(recording.after) - boundary >= 5
    copies = 0
    for fail_at in range(1, writes + 1):
        copies += 1
        copy = tmp_path / f"failed-{copies}.sqlite"
        store.backup(b.conn, copy)
        seen = []

        def failing(conn, work):
            seen.append(tuple(conn.execute("SELECT COUNT(*), COUNT(DISTINCT step) FROM merge_undo").fetchone()))
            if len(seen) == fail_at:
                raise failure
            return real(conn, work)
        monkeypatch.setattr(store, "_merge_transaction", failing)
        with _reopened(copy) as merged:
            with pytest.raises(type(failure)):
                merged.merge(enriched)
            if fail_at <= boundary:
                # The failing merge takes what it held back itself, one write for each of the
                # writes it held, the last one first.
                steps = seen[fail_at - 1][1]
                assert [held_steps for _, held_steps in seen[fail_at:]] == list(range(steps, 0, -1)), seen
                assert _sorted_rows(merged) == before and _bookkeeping(merged) == service, fail_at
            else:
                assert seen[fail_at - 1][0] == max(held - 2 * (fail_at - boundary - 1), 0), fail_at
                # From the mark on the failing merge only drops what was held for undo, then the mark.
                left = [held_rows for held_rows, _ in seen[fail_at:]]
                assert left and left == sorted(left, reverse=True) and left[-1] == 0, fail_at
                assert _delivered(merged) == _delivered(twin), fail_at
                assert _bookkeeping(merged) == ([(a.origin, T2)], [], []), fail_at
            with _reopened(copy) as reopened:
                assert _all_rows(reopened) == _all_rows(merged), fail_at
                assert _bookkeeping(reopened) == _bookkeeping(merged), fail_at
        assert digest(enriched) == file and _all_rows(a) == source
    monkeypatch.setattr(store, "_merge_transaction", real)
    result = b.merge(enriched)
    assert result["added"] == expected["added"] and result["notes_filled"] == 1
    assert result["superseded"] == expected["superseded"] == 1 and result["undone"] == 0
    with _reopened(b.path) as reopened:
        assert _delivered(reopened) == _delivered(twin)
        assert reopened.rows("SELECT event_id FROM events WHERE event_id = 'a-e2'") == []
        assert reopened.rows("SELECT cause_note, note_binding_salt IS NOT NULL FROM causes") \
            == [("the prose", 1)]
        assert _bookkeeping(reopened) == ([(a.origin, T2)], [], [])
    assert digest(enriched) == file and _all_rows(a) == source


# A merge in a process of its own, which dies where its arguments name: before its Nth write
# transaction (where = transaction), after the Nth row it wrote inside one (where = row), or
# before its Nth write transaction behind the mark that keeps its writes (where = cleanup). Its
# other arguments are the record, the export, the directory of the package and, where a test
# needs the merge to write in small chunks, how many rows it holds and drops at once.
_DYING_MERGE = """import os
import sys

sys.path.insert(0, sys.argv[3])
from lib.telemetry import portability, store  # noqa: E402

where, at = sys.argv[4], int(sys.argv[5])
if len(sys.argv) > 6:
    # What the merge holds at once and drops at once, as small as the test that runs it set it.
    store.MERGE_CHUNK_ROWS = int(sys.argv[6])
if where == "transaction":
    real = store._merge_transaction

    def dying(conn, work):
        dying.seen += 1
        if dying.seen == at:
            os._exit(137)
        return real(conn, work)

    dying.seen = 0
    store._merge_transaction = dying
elif where == "cleanup":
    real = store._merge_transaction

    def dying(conn, work):
        # The mark is stored: the writes that drop what the merge held for undo follow.
        if conn.execute("SELECT 1 FROM merge_done").fetchone() is not None:
            dying.dropped += 1
            if dying.dropped == at:
                os._exit(137)
        return real(conn, work)

    dying.dropped = 0
    store._merge_transaction = dying
else:
    real = store._merge_row

    def dying(*args, **kwargs):
        dying.written += 1
        if dying.written == at:
            os._exit(137)
        return real(*args, **kwargs)

    dying.written = 0
    store._merge_row = dying
conn = store.open_for_merge(sys.argv[1])
portability.merge(conn, sys.argv[2])
"""


def _killed_merge(tmp_path, rec: Rec, export: Path, where: str, at: int, chunk: "int | None" = None) -> list:
    """Merge `export` into the record of `rec` in a process of its own that dies where `where`
    and `at` name, holding and dropping at most `chunk` rows at once where that is given, and
    return what the record then holds for undo, read through a connection opened anew."""
    script = tmp_path / "dying-merge.py"
    script.write_text(_DYING_MERGE, encoding="utf-8")
    child = subprocess.run(
        [sys.executable, str(script), str(rec.path), str(export), str(Path(store.__file__).parents[2]),
         where, str(at), *([str(chunk)] if chunk is not None else [])],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=60, check=False)
    assert child.returncode == 137, child.stderr
    with _reopened(rec.path) as reopened:
        return _held_for_undo(reopened)


@pytest.mark.parametrize("received, where, at, written", [
    ("no row", "transaction", 2, ["tasks"]),
    ("its rows", "row", 5, ["tasks", "sessions", "contours"]),
], ids=["row-stored-where-none-was", "stored-rows-replaced"])
def test_what_a_merge_whose_process_died_left_is_taken_back_whole(
        records, tmp_path, received, where, at, written):
    """A merge in a process of its own dies, so the taking back a failing merge runs itself
    does not: before its second write transaction, or after a row it wrote inside one. The
    receiving record held no row of the export before, or the rows of an earlier export of the
    same source, which the later export changes. Opened anew, the record then holds what the
    dead merge committed (a row it wrote inside the transaction that was open is not there),
    what its writes changed held for undo under one number for each write, and neither an end
    mark nor a watermark of the export. Taking the held rows back, the last write first, gives
    the record its rows and its service marks back. After the same death once more, a merge
    through the record's own entry point takes them back before it stores anything (the hold
    that kept the record for one merge alone died with the process) and ends as the merge that
    did not die. The export and the source record are not changed."""
    a, b, twin = records("a"), records("b"), records("twin")
    populate(a)
    plain = a.export("plain", T1)
    a.set("sessions", session("a-s", a.origin, key(a.origin, "a-task"), core_head="h2"))
    export = plain if received == "no row" else a.export("later", T2)
    if received == "its rows":
        b.merge(plain)
        twin.merge(plain)
    before, marks, source, file = _all_rows(b), _bookkeeping(b), _all_rows(a), digest(export)
    expected = twin.merge(export)

    def seen(rec: Rec) -> list:
        """What shows in the rows of the record that the merge wrote into it."""
        return rec.rows("SELECT task_id FROM tasks") if received == "no row" \
            else rec.rows("SELECT core_head FROM sessions")

    was = [] if received == "no row" else [("h1",)]
    now = [("a-task",)] if received == "no row" else [("h2",)]
    assert seen(b) == was
    for taking_back in range(2):
        held = _killed_merge(tmp_path, b, export, where, at)
        with _reopened(b.path) as reopened:
            assert seen(reopened) == now
            # One number for each write of the dead merge, in the order of its tables. A row
            # that the merge stored where the record held none is held by its key alone.
            assert [(step, table, old is None) for step, table, _, old in held] \
                == [(n, table, received == "no row") for n, table in enumerate(written, 1)]
            assert reopened.rows("SELECT id FROM merge_done") == []
            assert _watermarks(reopened) == marks[0]
        if taking_back == 0:
            with _reopened(b.path) as reopened:
                assert store.MergeUndo(reopened.conn).restore() == len(written)
                assert _all_rows(reopened) == before and seen(reopened) == was
                assert _bookkeeping(reopened) == marks
    result = b.merge(export)
    assert result["undone"] == len(written) and result["added"] == expected["added"]
    with _reopened(b.path) as reopened:
        assert _all_rows(reopened) == _all_rows(twin)
        assert _bookkeeping(reopened) == _bookkeeping(twin)
    assert digest(export) == file and _all_rows(a) == source


def test_what_a_merge_whose_process_died_after_its_writes_were_kept_left_is_dropped_whole(
        records, tmp_path, monkeypatch):
    """A merge in a process of its own dies while it drops what it held for undo, behind one
    chunk of two rows and before the next: its rows and its watermark are stored, and its
    writes are marked kept. The record holds then the export whole, the mark and the rest of
    what the merge held, on the connection that was open while it died and on one opened
    anew. The next merge through the record's own entry point takes no row back: it drops the
    rest and the mark before it stores anything, and the record then holds what the merge that
    did not die leaves, rows and service marks alike. The export and the source record are not
    changed."""
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 2)
    a, b, plain, enriched = _filling_merge(records, with_text=True)
    source, file = _all_rows(a), digest(enriched)
    twin = records("twin")
    twin.merge(plain)
    twin.put("sessions", session("b-s", twin.origin))
    twin.put("events", event("live-1", "b-s", backref_id="a-e2"))
    real = store._merge_transaction

    def recording(conn, work):
        value = real(conn, work)
        recording.after.append(conn.execute("SELECT COUNT(*) FROM merge_undo").fetchone()[0])
        return value
    recording.after = []
    monkeypatch.setattr(store, "_merge_transaction", recording)
    twin.merge(enriched)
    monkeypatch.setattr(store, "_merge_transaction", real)
    # The most the merge held is what it held when it marked its writes kept.
    held = max(recording.after)
    assert held >= 6 and recording.after[-1] == 0
    # What a second merge of the same export ends with where no merge died.
    again = twin.merge(enriched)
    left = _killed_merge(tmp_path, b, enriched, "cleanup", 2, chunk=2)
    assert len(left) == held - 2
    with _reopened(b.path) as reopened:
        assert _delivered(reopened) == _delivered(twin)
        assert _bookkeeping(reopened) == ([(a.origin, T2)], left, [(1,)])
    assert _bookkeeping(b) == ([(a.origin, T2)], left, [(1,)])
    result = b.merge(enriched)
    assert result["undone"] == 0
    for count in ("added", "superseded", "notes_filled"):
        assert result[count] == again[count], count
    with _reopened(b.path) as reopened:
        assert _delivered(reopened) == _delivered(twin)
        assert _bookkeeping(reopened) == ([(a.origin, T2)], [], [])
    assert digest(enriched) == file and _all_rows(a) == source


def _row_written_in_two_writes(records, case: str) -> tuple:
    """The source record, a receiving record, an export whose merge into it writes one row in two
    of its writes, the table of that row and its merge key. `case` names the two ways a merge does
    that: an imported event a live row of the receiving record supersedes is stored by the merge
    and then deleted by it, where the record held no row of the export before; the ending of a
    task the export carries is written into the stored row, which the export's own row then
    replaces, where the record held the task open."""
    a, b = records("a"), records("b")
    populate(a)
    plain = a.export("plain", T1)
    if case == "superseded-event":
        b.put("sessions", session("b-s", b.origin))
        b.put("events", event("live-1", "b-s", backref_id="a-e2"))
        return a, b, plain, "events", {"event_id": "a-e2"}
    b.merge(plain)
    a.set("tasks", task(a.origin, "a-task", status="abandoned", ended_at=T2))
    return a, b, a.export("ended", T2), "tasks", {"origin": a.origin, "task_id": "a-task", "epoch": "a-task-open"}


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("disk I/O error"), KeyboardInterrupt()],
                         ids=["write-error", "interrupt"])
@pytest.mark.parametrize("case", ["superseded-event", "ended-task"])
def test_a_merge_that_wrote_one_row_in_two_of_its_writes_takes_the_later_write_back_first(
        records, tmp_path, monkeypatch, case, failure):
    """One merge can write one row in two of its writes: the later write then holds the row as the
    earlier one left it, and the earlier one holds the row the record stored before, or the key
    alone where none was stored. Taking the writes back from the last one to the first leaves the
    record as it was; taking them the other way round stores what the earlier write wrote and
    leaves it there. A merge that fails after the second of the two writes and before the mark
    that keeps its writes (a write error, and an interrupt of the process), and a merge in a
    process that dies there, are both taken back that way, on the connection that merged and
    opened anew. The source record and the export are not changed, and the merge without a
    failure then ends as the merge into a like record that did not fail."""
    a, b, export, table, row_key = _row_written_in_two_writes(records, case)
    held = json.dumps({name: row_key[name] for name in portability.MERGE_KEYS[table]}, separators=(",", ":"))
    before, service, source, file = _sorted_rows(b), _bookkeeping(b), _all_rows(a), digest(export)
    twin = tmp_path / "twin.sqlite"
    store.backup(b.conn, twin)
    real = store._merge_transaction

    def recording(conn, work):
        value = real(conn, work)
        recording.after.append((conn.execute("SELECT 1 FROM merge_done").fetchone() is not None,
                                [step for (step,) in conn.execute(
                                    "SELECT step FROM merge_undo WHERE table_name = ? AND key = ? ORDER BY step",
                                    (table, held))]))
        return value

    recording.after = []
    monkeypatch.setattr(store, "_merge_transaction", recording)
    with _reopened(twin) as delivered:
        delivered.merge(export)
    monkeypatch.setattr(store, "_merge_transaction", real)
    boundary = next(n for n, (marked, _) in enumerate(recording.after, 1) if marked)
    second, steps = next((n, steps) for n, (_, steps) in enumerate(recording.after, 1) if len(steps) == 2)
    assert second < boundary and len(set(steps)) == 2
    early, late = steps
    restored = []
    real_step = store._restore_step

    def recording_step(conn, step):
        restored.append(step)
        return real_step(conn, step)

    monkeypatch.setattr(store, "_restore_step", recording_step)
    for fail_at in range(second + 1, boundary + 1):
        copy = tmp_path / f"failed-{fail_at}.sqlite"
        store.backup(b.conn, copy)
        calls = 0

        def failing(conn, work):
            nonlocal calls
            calls += 1
            if calls == fail_at:
                raise failure
            return real(conn, work)

        monkeypatch.setattr(store, "_merge_transaction", failing)
        restored.clear()
        with _reopened(copy) as merged:
            with pytest.raises(type(failure)):
                merged.merge(export)
            assert restored == sorted(set(restored), reverse=True), (fail_at, restored)
            assert restored.index(late) < restored.index(early), (fail_at, restored)
            assert _sorted_rows(merged) == before and _bookkeeping(merged) == service, fail_at
            with _reopened(copy) as reopened:
                assert _sorted_rows(reopened) == before and _bookkeeping(reopened) == service, fail_at
        assert digest(export) == file and _all_rows(a) == source, fail_at
    monkeypatch.setattr(store, "_merge_transaction", real)
    left = _killed_merge(tmp_path, b, export, "transaction", second + 1)
    restored.clear()
    with _reopened(b.path) as reopened:
        assert reopened.rows("SELECT step FROM merge_undo WHERE table_name = ? AND key = ? ORDER BY step",
                             table, held) == [(early,), (late,)]
        assert store.MergeUndo(reopened.conn).restore() == len(left)
        assert restored == sorted(set(restored), reverse=True), restored
        assert restored.index(late) < restored.index(early), restored
        assert _sorted_rows(reopened) == before and _bookkeeping(reopened) == service
    result = b.merge(export)
    assert result["superseded"] == (1 if case == "superseded-event" else 0) and result["undone"] == 0
    with _reopened(b.path) as reopened, _reopened(twin) as delivered:
        assert _sorted_rows(reopened) == _sorted_rows(delivered)
        assert _bookkeeping(reopened) == _bookkeeping(delivered)
    assert digest(export) == file and _all_rows(a) == source


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("disk I/O error"), KeyboardInterrupt()],
                         ids=["write-error", "interrupt"])
def test_a_write_that_fails_inside_its_transaction_leaves_nothing_of_it(records, tmp_path, monkeypatch,
                                                                          failure):
    """A write fails inside the transaction that holds it, behind the rows of two earlier write
    transactions of the same merge: a write error, and an interrupt of the process. Nothing of
    the open transaction is stored, the writes of the transactions before it are taken back with
    the rest of what the merge held, the connection is left with no transaction open, and the
    error raised is the one that was given. The record, on the connection that merged and opened
    anew, holds what it held before, with its service marks and no row held for undo. The source
    record and the export are not changed, and the merge without a failure then delivers the
    export whole."""
    monkeypatch.setattr(store, "MERGE_CHUNK_ROWS", 2)
    a, b, plain, enriched = _filling_merge(records, with_text=True)
    before, service, source, file = _sorted_rows(b), _bookkeeping(b), _all_rows(a), digest(enriched)
    twin = records("twin")
    twin.merge(plain)
    twin.put("sessions", session("b-s", twin.origin))
    twin.put("events", event("live-1", "b-s", backref_id="a-e2"))
    twin.merge(enriched)
    copy = tmp_path / "failed-inside.sqlite"
    store.backup(b.conn, copy)
    real, real_row = store._merge_transaction, store._merge_row
    seen = {"transactions": 0, "rows": 0, "first": 0}

    def counting(conn, work):
        seen["transactions"] += 1
        seen["first"] = seen["rows"]
        return real(conn, work)

    def failing(conn, table, row, columns, keys, mode, owner):
        seen["rows"] += 1
        if seen["transactions"] == 3 and seen["rows"] == seen["first"] + 1:
            # The row before this one of the same chunk is written in the transaction that is open.
            assert conn.in_transaction and seen["first"] >= 2
            failing.reached = True
            raise failure
        return real_row(conn, table, row, columns, keys, mode, owner)

    failing.reached = False
    monkeypatch.setattr(store, "_merge_transaction", counting)
    monkeypatch.setattr(store, "_merge_row", failing)
    with _reopened(copy) as merged:
        with pytest.raises(type(failure)):
            merged.merge(enriched)
        assert failing.reached and not merged.conn.in_transaction
        assert _sorted_rows(merged) == before and _bookkeeping(merged) == service
        with _reopened(copy) as reopened:
            assert _sorted_rows(reopened) == before and _bookkeeping(reopened) == service
    assert digest(enriched) == file and _all_rows(a) == source
    monkeypatch.setattr(store, "_merge_transaction", real)
    monkeypatch.setattr(store, "_merge_row", real_row)
    result = b.merge(enriched)
    assert result["notes_filled"] == 1 and result["superseded"] == 1 and result["undone"] == 0
    with _reopened(b.path) as reopened, _reopened(twin.path) as delivered:
        assert _delivered(reopened) == _delivered(delivered)
        assert _bookkeeping(reopened) == _bookkeeping(delivered) == ([(a.origin, T2)], [], [])
    assert digest(enriched) == file and _all_rows(a) == source


@pytest.mark.parametrize("kept", [False, True], ids=["before-the-mark", "behind-the-mark"])
def test_an_export_refuses_a_record_whose_merge_did_not_end(records, tmp_path, kept):
    """A merge in a process of its own dies in a receiving record before the transaction that
    marks its writes kept, or behind it while it drops what it held for undo. Opened anew, the
    record then holds the rows the dead merge committed, and before the mark what it held for
    undo with no mark; behind the mark what it held and the mark. Before the mark those rows are
    part of an export, not a delivery: an export of that record, made to pass it on to a third
    record, is refused and leaves no file. The refused export only reads the record: its rows,
    what it holds for undo, the mark and the files beside the record are as they were. The next
    merge takes the rows back before it stores anything and ends as the same merge into a like
    record that lost no merge; the export taken from the record after it carries the rows the
    export of the like record carries, and a third record that merges it holds what the like
    record holds. Behind the mark the writes are one delivery already: an export taken at once
    carries those rows."""
    a, b, twin = records("a"), records("b"), records("twin")
    populate(a)
    export = a.export("plain", T1)
    source, file = _all_rows(a), digest(export)
    added = twin.merge(export)["added"]
    dying = ("cleanup", 1) if kept else ("transaction", 3)
    left = _killed_merge(tmp_path, b, export, *dying)
    with _reopened(b.path) as reopened:
        state, stored = _bookkeeping(reopened), _sorted_rows(reopened)
        assert state[1] and len(state[1]) == len(left) and state[2] == ([(1,)] if kept else [])
        # Before the mark the record holds the rows of the first writes of the dead merge alone;
        # behind it, every row of the export.
        assert stored and (stored == _sorted_rows(twin)) is kept
    # The files of the record alone, by name and size: an export takes the merge lease of the
    # record it reads, which makes the lock file beside a record that had no merge before.
    def files_of_the_record():
        return sorted((path.name, path.stat().st_size) for path in tmp_path.iterdir()
                      if path.name.startswith("b.sqlite"))

    own = files_of_the_record()
    at_once = tmp_path / "at-once.jsonl.gz"
    if kept:
        portability.export(b.path, at_once, taken_at=T2)
        assert export_lines(at_once)[1] == export_lines(twin.export("like-at-once", T2))[1]
    else:
        with pytest.raises(portability.Refused, match="the record holds the rows of a merge that did not end"):
            portability.export(b.path, at_once, taken_at=T2)
        assert not at_once.exists()
    assert files_of_the_record() == own
    with _reopened(b.path) as reopened:
        assert _bookkeeping(reopened) == state and _sorted_rows(reopened) == stored
    assert digest(export) == file and _all_rows(a) == source
    result = b.merge(export)
    assert result["undone"] == (0 if kept else len(left))
    assert result["added"] == ({} if kept else added)
    relay = b.export("relay", T2)
    assert export_lines(relay)[1] == export_lines(twin.export("like", T2))[1]
    third = records("third")
    third.merge(relay)
    assert _sorted_rows(third) == _sorted_rows(twin) == _sorted_rows(b)
    assert digest(export) == file and _all_rows(a) == source


def test_a_record_is_merged_by_one_merge_at_a_time(records, monkeypatch):
    """While a merge of a record runs, a second merge of that record through another
    connection is refused before it writes or takes back anything, and leaves the record as
    the first merge has it at that moment: the writes it committed, what they hold for undo,
    no watermark and no end mark. The first merge is not disturbed and ends as it would
    alone. After it ended, a merge of the record runs again."""
    a, b, twin = records("a"), records("b"), records("twin")
    populate(a)
    export = a.export("e", T1)
    real = store._merge_transaction
    paused, resume = threading.Event(), threading.Event()

    def pausing(conn, work):
        pausing.calls += 1
        if pausing.calls == 2:
            paused.set()
            if not resume.wait(30):
                raise RuntimeError("the merge was not let to go on")
        return real(conn, work)
    pausing.calls = 0
    monkeypatch.setattr(store, "_merge_transaction", pausing)
    outcome = {}

    def first() -> None:
        conn = store.open_for_merge(b.path)
        try:
            outcome["result"] = portability.merge(conn, export)
        except BaseException as error:
            outcome["error"] = error
        finally:
            conn.close()
    thread = threading.Thread(target=first)
    thread.start()
    other = store.open_for_merge(b.path)
    try:
        assert paused.wait(30) or "error" not in outcome, outcome
        during = Rec(b.path, other)
        # The first merge committed its first table's rows and holds what they changed.
        assert during.rows("SELECT task_id FROM tasks") == [("a-task",)]
        marks = _bookkeeping(during)
        assert [(step, table, old is None) for step, table, _, old in marks[1]] == [(1, "tasks", True)]
        assert marks[0] == [] and marks[2] == []
        with pytest.raises(portability.Refused, match="another merge of the record .* is running"):
            portability.merge(other, export)
        assert _bookkeeping(during) == marks
    finally:
        resume.set()
        thread.join(30)
        other.close()
    assert not thread.is_alive() and "error" not in outcome, outcome
    assert outcome["result"]["undone"] == 0
    twin.merge(export)
    with _reopened(b.path) as reopened:
        assert _all_rows(reopened) == _all_rows(twin)
        assert _bookkeeping(reopened) == ([(a.origin, T1)], [], [])
    other = store.open_for_merge(b.path)
    try:
        assert portability.merge(other, export)["added"] == {}
    finally:
        other.close()


@pytest.mark.parametrize("table, change", [("sessions", {}), ("sessions", {"core_head": "h2"}),
                                           ("events", {}), ("losses", {})])
def test_merge_refuses_a_row_the_export_names_twice_before_any_write(records, table, change):
    """A row of one merge key twice in one export, as the same bytes or with other content, is
    refused by the first pass, whatever the table's merge mode."""
    a, b = records("a"), records("b")
    populate(a)
    export = a.export("twice", T1)
    repeat_export_row(export, table, **change)
    with pytest.raises(portability.Refused, match="more than once"):
        b.merge(export)
    assert _nothing_stored(b)
    alone = a.export("alone", T1)
    assert b.merge(alone)["added"][table] == (2 if table == "events" else 1)


@pytest.mark.parametrize("blank", ["", " ", "\n\t "])
def test_merge_refuses_a_cause_whose_note_is_empty_or_blank_before_any_write(records, blank):
    """A note that is empty or blank is no note: an absent optional note is NULL, and a cause of
    category `other` needs the text of its note. Such a text is refused where it is offered, in
    a cause row and in the payload of a critique event, and where it is stored, at the export."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    live_cause_pair(a, event_id="critique-a")
    a.put("sessions", session("s", a.origin))
    text = a.export("text", with_text=True)

    def blank_out(line) -> None:
        if line["table"] == "causes":
            line["row"]["cause_note"] = blank
        if line["table"] == "events" and line["row"]["kind"] == "critique":
            fields = json.loads(line["row"]["fields"])
            fields["cause_note"] = blank
            line["row"]["fields"] = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    offered = text.with_name("blank.jsonl.gz")
    rewrite_export(text, out=offered, row_change=blank_out)
    with pytest.raises(portability.Refused, match="an empty or blank text is no note"):
        b.merge(offered)
    assert _nothing_stored(b)
    stored = records("stored")
    stored.put("causes", cause_row(stored.origin, note=blank))
    with pytest.raises(portability.Refused, match="an empty or blank text is no note"):
        stored.export("stored-causes")
    # No writer of this Core stores such a payload (the test suite's own guard refuses it): the
    # row is written past every writer, as a stored row of an older or other Core would stand.
    event = records("event")
    live_cause_pair(event)
    _stored_payload(event, lambda fields: fields.update(cause_note=blank))
    with pytest.raises(portability.Refused, match="an empty or blank text is no note"):
        event.export("stored-event")


@pytest.mark.parametrize("marker", ["<telemetry:text-omitted/2>", "<telemetry:text-omitted",
                                    "<telemetry:text-omitted/0> x", "<telemetry:text-omitted/1> "])
def test_an_omission_marker_of_a_version_this_core_does_not_hold_is_refused(records, marker):
    """A marker is read by its version: one this Core does not hold names no state of a note, so
    it is refused in a cause row and in the payload of a critique event, where a transfer offers
    it (with or without the opt-in to text) and where a stored row carries it, at the export.
    The two markers this Core holds (the versioned one and the one of the earlier format) are
    carried."""
    for held in (cause.OMITTED_NOTE, *cause.LEGACY_OMITTED_NOTES):
        assert allowlist.column_violation("causes", "cause_note", held, with_text=False) is None
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    live_cause_pair(a, event_id="critique-a")
    a.put("sessions", session("s", a.origin))
    for name, with_text in (("plain", False), ("text", True)):
        source = a.export(name, with_text=with_text)

        def future_marker(line) -> None:
            if line["table"] == "causes":
                line["row"]["cause_note"] = marker
            if line["table"] == "events" and line["row"]["kind"] == "critique":
                fields = json.loads(line["row"]["fields"])
                fields["cause_note"] = marker
                line["row"]["fields"] = json.dumps(fields, sort_keys=True, separators=(",", ":"))
        offered = source.with_name(f"future-{name}.jsonl.gz")
        rewrite_export(source, out=offered, row_change=future_marker)
        with pytest.raises(portability.Refused,
                           match="an omission marker of a version this Core does not hold"):
            b.merge(offered)
        assert _nothing_stored(b)
    stored = records("stored")
    stored.put("causes", cause_row(stored.origin, note=marker))
    with pytest.raises(portability.Refused,
                       match="an omission marker of a version this Core does not hold"):
        stored.export("stored-causes")
    # No writer of this Core stores such a payload (the test suite's own guard refuses it): the
    # row is written past every writer, as a stored row of an older or other Core would stand.
    event = records("event")
    live_cause_pair(event)
    _stored_payload(event, lambda fields: fields.update(cause_note=marker))
    with pytest.raises(portability.Refused,
                       match="an omission marker of a version this Core does not hold"):
        event.export("stored-event")
    assert b.merge(a.export("carried"))["notes_filled"] == 0
    carried = [row[0] for row in b.rows("SELECT cause_note FROM causes")]
    assert carried and set(carried) == {cause.OMITTED_NOTE}, carried


def test_a_fill_is_refused_where_the_stored_binding_changed_after_the_check(records, monkeypatch):
    """The opening is proven against the binding the record holds when the line is applied, not
    only against the one it held when the line was checked. Where the stored binding is another
    one by then, the omission stays withheld and the row is otherwise left as it is."""
    a, b = records("a"), records("b")
    a.put("causes", cause_row(a.origin, note="the prose"))
    b.merge(a.export("plain"))
    text = a.export("text", with_text=True)
    real = portability._validate

    def checked_then_altered(conn, path):
        checked = real(conn, path)
        conn.execute("UPDATE causes SET note_binding = ? WHERE cause_id = 'c'", ("0" * 64,))
        conn.commit()
        return checked
    monkeypatch.setattr(portability, "_validate", checked_then_altered)
    columns = [d[1] for d in b.conn.execute("PRAGMA table_info(causes)")]
    before = b.rows("SELECT * FROM causes ORDER BY rowid")[0]
    assert b.merge(text)["notes_filled"] == 0
    after = b.rows("SELECT * FROM causes ORDER BY rowid")[0]
    # The one column that differs is the one this test changed between the two passes.
    assert [c for c, (x, y) in zip(columns, zip(before, after)) if x != y] == ["note_binding"]


def test_a_landing_recovery_keeps_both_of_its_moments_across_a_transfer(live_record, records, monkeypatch):
    """A landing event a session re-emitted after the push it records carries the instant of that
    push (`pushed_at`) and says it is a recovery; the event's own time is the later instant of
    the emission. A default transfer carries both instants and the flag as they were stored, and
    a merge stores every column of the row as the export carried it. The live writer is on in
    this process alone, for the spool and the record the suite gives this test; the switch the
    machine holds is left as it is."""
    monkeypatch.delenv(live.SWITCH_ENV, raising=False)
    event_id = live.emit_landing("landed", "s1", {"branch": "core-telemetry-db", "tip": "e" * 40,
                                                  "pushed_head": "e" * 40, "fetched_base": "f" * 40,
                                                  "pushed_at": "2026-12-04T15:39:26Z", "recovery": True})
    assert event_id is not None
    taken = store.replay("s1")
    assert (taken["inserted"], taken["failed"]) == (1, False)
    columns = [d[1] for d in live_record.conn.execute("PRAGMA table_info(events)")]
    stored = dict(zip(columns, live_record.rows("SELECT * FROM events WHERE kind = 'landing'")[0]))
    emitted = json.loads(stored["fields"])
    assert (emitted["pushed_at"], emitted["recovery"]) == ("2026-12-04T15:39:26Z", True)
    assert stored["time"] > "2026-12-04T15:39:26Z"
    assert allowlist.member_class("landing", "pushed_at") is allowlist.IDENT
    assert allowlist.member_class("landing", "recovery") is allowlist.FLAG
    export = live_record.export("landing")
    exported = _exported_row(export, "events", pick=lambda row: row["kind"] == "landing")
    # Every column as stored; the payload is the same object in the one form a transfer writes
    # it in, its members sorted and without a space.
    assert exported == {**stored, "fields": json.dumps(emitted, sort_keys=True, separators=(",", ":"))}
    b = records("b")
    b.merge(export)
    merged = dict(zip(columns, b.rows("SELECT * FROM events WHERE kind = 'landing'")[0]))
    assert merged == exported


def _landing_fields() -> dict:
    return {"branch": "core-telemetry-db", "tip": "e" * 40, "pushed_head": "e" * 40,
            "fetched_base": "f" * 40, "pushed_at": "2026-12-04T15:39:26Z", "recovery": True}


def _landing_event(event_id: str, fields: dict) -> dict:
    return event(event_id, "s", kind="landing", source_key="land:landed",
                fields=json.dumps(fields, sort_keys=True, separators=(",", ":")))


@pytest.mark.parametrize("member, value", [("recovery", "true"), ("recovery", 1.0), ("recovery", 2),
                                           ("pushed_at", "2026-12-04T15:39:26 Z"),
                                           ("pushed_at", " 2026-12-04T15:39:26Z"),
                                           ("recovered_at", "2026-12-04T15:39:26Z")])
def test_a_landing_recovery_member_of_another_type_is_refused(records, member, value):
    """The two members are typed, an instant and a flag, and a member the lists do not name is
    refused as such. A value of another type is refused with the member named, both where a
    stored row is exported and where a line is merged."""
    a, b = records("a"), records("b")
    a.put("sessions", session("s", a.origin))
    a.put("events", _landing_event("land-1", _landing_fields()))
    export = a.export("landing")
    assert b.merge(export)["added"]["events"] == 1
    # The writers of this Core store no such row; a record that holds one is written past them.
    _stored_event(a, "landing", {**_landing_fields(), member: value}, event_id="land-2")
    with pytest.raises(portability.Refused) as refused:
        a.export("stored")
    assert f"'{member}'" in str(refused.value)

    def alter(line) -> None:
        if line["table"] == "events":
            carried = json.loads(line["row"]["fields"])
            carried[member] = value
            line["row"]["fields"] = json.dumps(carried, sort_keys=True, separators=(",", ":"))
    altered = export.with_name("altered.jsonl.gz")
    rewrite_export(export, out=altered, row_change=alter)
    before = _all_rows(b)
    with pytest.raises(portability.Refused) as refused:
        b.merge(altered)
    assert f"'{member}'" in str(refused.value)
    assert _all_rows(b) == before


def test_portability_opens_the_record_only_through_store():
    source = Path(portability.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert "sqlite3" not in imported
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "sqlite3"]
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "connect"]
