"""Export, merge and round-trip check between machines' telemetry records (lib/telemetry/portability.py).

Every record is built under tmp_path: the conftest points the live record at a per-test path,
and the other machines' records are scratch records beside it."""
from __future__ import annotations

import ast
import gzip
import hashlib
import itertools
import json
import os
import re
import shutil
import socket
import sqlite3
import threading
import time
import tracemalloc
import uuid
from pathlib import Path

import pytest

import telemetry
from lib import config_root
from lib.telemetry import cause, emit, portability, store, sync, tables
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


def test_merge_of_two_origins_keeps_235_fixture_causes(world, monkeypatch, tmp_path):
    first, second = tmp_path / "one" / "telemetry.sqlite", tmp_path / "two" / "telemetry.sqlite"
    _import_fixture_into(world, monkeypatch, first)
    _import_fixture_into(world, monkeypatch, second)
    export = tmp_path / "one.jsonl.gz"
    portability.export(first, export, taken_at=T1)
    conn = store.open_for_merge(second)
    try:
        assert store.record_origin(conn) != export_lines(export)[0]["origin"]
        portability.merge(conn, export)
        assert conn.execute("SELECT COUNT(*) FROM causes WHERE fixture_sha256 IS NOT NULL").fetchone()[0] == 235
    finally:
        conn.close()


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


def test_capture_binds_a_real_note_never_a_marker_or_an_absent_note(records):
    a = records("a")
    a.put("causes", cause_row(a.origin, note="the prose"))
    a.put("causes", cause_row(a.origin, "marker", note=cause.OMITTED_NOTE))
    a.put("causes", cause_row(a.origin, "absent"))
    salt, binding = a.rows("SELECT note_binding_salt, note_binding FROM causes WHERE cause_id = 'c'")[0]
    assert salt and binding
    assert len(bytes.fromhex(salt)) == cause.NOTE_BINDING_SALT_BYTES
    assert cause.verify_note_binding("the prose", salt, binding) is None
    assert cause.verify_note_binding("other prose", salt, binding) == "the bound value differs"
    assert cause.verify_note_binding("the prose", "00" * 32, binding) == "the bound value differs"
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
            ({"cause_category_table_version": None}, "is no version of categories"))):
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
    A row that claims the fixture without being one of its rows, or carries other fields than
    its fixture row, is refused and writes nothing."""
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
            (plain, {"machinery_induced": 1, "mechanism": "unknown"}, "fields the fixture does not hold"))):
        changed = tmp_path / f"changed-{number}.jsonl.gz"
        rewrite_export(export, out=changed, row_change=_on_causes(
            lambda cause: cause.update(change) if cause["cause_id"] == row["cause_id"] else None))
        with pytest.raises(portability.Refused, match=reason):
            b.merge(changed)
        assert b.rows("SELECT COUNT(*) FROM causes") == [(235,)]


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
    assert cause.verify_note_binding("the prose", salt, binding) is None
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
    note, salt, binding = a.rows("SELECT cause_note, note_binding_salt, note_binding FROM causes")[0]
    assert note == NOTE_SENTINEL and salt and binding
    assert cause.verify_note_binding(NOTE_SENTINEL, salt, binding) is None


def test_a_default_export_withholds_the_note_a_critique_event_carries(records):
    a = records("a")
    payload = live_cause_pair(a)
    path = a.export("plain")
    header, lines = export_lines(path)
    assert NOTE_SENTINEL not in every_text(path)
    carried = critique_payload(lines)
    assert carried.pop("cause_note") == cause.OMITTED_NOTE
    assert carried == {name: value for name, value in payload.items() if name != "cause_note"}
    assert portability.OMITTED_FIELDS not in carried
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
    assert carried["cause_note"] is None and portability.OMITTED_FIELDS not in carried
    assert a.rows("SELECT cause_note, note_binding FROM causes") == [(None, None)]


def test_a_default_export_withholds_an_unclassified_member_and_counts_it(records):
    a = records("a")
    payload = live_cause_pair(a, free_form=FREE_SENTINEL)
    path = a.export("plain")
    assert NOTE_SENTINEL not in every_text(path) and FREE_SENTINEL not in every_text(path)
    carried = critique_payload(export_lines(path)[1])
    assert carried.pop("omitted_fields") == 1
    assert carried.pop("cause_note") == cause.OMITTED_NOTE
    assert carried == {name: value for name, value in payload.items()
                       if name not in ("cause_note", "free_form")}
    assert critique_payload(export_lines(a.export("text", with_text=True))[1]) == payload


def test_an_opt_in_export_carries_the_note_in_both_of_its_places(records):
    a = records("a")
    live_cause_pair(a)
    header, lines = export_lines(a.export("text", with_text=True))
    assert header["with_text"] is True
    assert critique_payload(lines)["cause_note"] == NOTE_SENTINEL
    assert next(line for line in lines if line["table"] == "causes")["row"]["cause_note"] == NOTE_SENTINEL


def test_a_merged_critique_event_leaks_no_note_before_or_after_an_enriched_import(records):
    a, b = records("a"), records("b")
    live_cause_pair(a, free_form=FREE_SENTINEL)
    assert b.merge(a.export("plain"))["notes_filled"] == 0
    relay = b.export("relay")
    carried = critique_payload(export_lines(relay)[1])
    assert carried.pop("cause_note") == cause.OMITTED_NOTE and carried.pop("omitted_fields") == 1
    assert NOTE_SENTINEL not in every_text(relay) and FREE_SENTINEL not in every_text(relay)
    assert b.merge(a.export("text", with_text=True))["notes_filled"] == 1
    assert b.rows("SELECT cause_note FROM causes") == [(NOTE_SENTINEL,)]
    after = every_text(b.export("after"))
    assert NOTE_SENTINEL not in after and FREE_SENTINEL not in after
    ((salt,),) = b.rows("SELECT note_binding_salt FROM causes")
    assert salt and salt not in after
    assert {t: n for t, n in b.counts().items() if n} == {"events": 1, "causes": 1}


def test_merge_refuses_a_critique_event_that_breaks_the_text_boundary(records, tmp_path):
    """A transfer that did not opt in to text carries the classified members of a critique
    event's payload alone: the note's text, a member this record does not classify or a count
    of withheld members that is no count refuses the whole export before any write."""
    a, b = records("a"), records("b")
    live_cause_pair(a)
    base = a.export("base")
    changes = (
        (lambda f: f.update(cause_note=NOTE_SENTINEL),
         "carries its note's text in a transfer that did not opt in to text"),
        (lambda f: f.update(free_form="x"), "'free_form'.*this record does not classify"),
        (lambda f: f.update(omitted_fields=0), "which is no count of one or more"),
        (lambda f: f.update(omitted_fields="1"), "which is no count of one or more"),
        (lambda f: f.update(omitted_fields=True), "which is no count of one or more"),
    )
    for number, (change, reason) in enumerate(changes):
        changed = _payload_changed(base, tmp_path / f"boundary-{number}.jsonl.gz", change)
        with pytest.raises(portability.Refused, match=reason):
            b.merge(changed)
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
    """A cause's note text leaks from the note column of a row or from the payload of a
    critique event. A marker, an absent note, a payload that is no object and an event of
    another kind leak nothing."""
    critique = {"kind": "critique", "fields": json.dumps({"cause_note": "the prose"})}
    for table, row in (("causes", {"cause_note": "the prose"}), ("events", critique)):
        assert portability._note_leaked(table, row) is True
    for table, row in (
            ("causes", {"cause_note": cause.OMITTED_NOTE}), ("causes", {"cause_note": None}),
            ("events", {"kind": "critique", "fields": json.dumps({"cause_note": cause.OMITTED_NOTE})}),
            ("events", {"kind": "critique", "fields": json.dumps({"cause_note": None})}),
            ("events", {"kind": "critique", "fields": "null"}),
            ("events", {"kind": "gate", "fields": critique["fields"]})):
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


# --- streaming and validation before any write ---------------------------------------

def _events_record(records, name: str, n: int) -> Rec:
    rec = records(name)
    rec.put("sessions", session("s", rec.origin))
    store.merge_rows(rec.conn, "events", (event(f"{name}-{i:07d}", "s", source_key="k" * 200) for i in range(n)),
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


def test_portability_opens_the_record_only_through_store():
    source = Path(portability.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert "sqlite3" not in imported
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "sqlite3"]
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "connect"]
