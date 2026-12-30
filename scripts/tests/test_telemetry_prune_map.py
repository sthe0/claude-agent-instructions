"""The per-kind retention map of `prune`: cutoffs per kind read from config.md, batched SQL deletes
whose cutoff predicate the events_kind_time index serves, the protected-sync keep-set, and the
result JSON's negative-control surface (unmapped kinds). Every behavior here is red on the trunk
prune it replaces: the full-table Python scan that deletes only sync and decision rows."""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import timedelta

import pytest

from lib import config_root
from lib.telemetry import emit, importer, store, sync
from telemetry_import_support import BASE, at, pin_prune_config, world  # noqa: F401
from telemetry_live_support import query

NOW = BASE + timedelta(days=200)


def set_config(monkeypatch, tmp_path, kind_days: "str | None"):
    pin_prune_config(monkeypatch, tmp_path, kind_days)


def _row(kind: str, session_id: str, when, fields: "dict | None" = None) -> dict:
    stamp = when.isoformat(timespec="microseconds")
    return {"event_id": emit.uuid7(), "session_id": session_id, "kind": kind, "source_key": "test:prune-map",
            "provenance": "live", "time": stamp,
            "fields": {"source_key": "test:prune-map", **(fields or {})}}


def _event(kind: str, days_old: float, session: str = "s", fields: "dict | None" = None) -> dict:
    return _row(kind, session, NOW - timedelta(days=days_old), fields)


def _remaining() -> set:
    return {(r[0], r[1]) for r in query("SELECT kind, event_id FROM events")}


# --- the map itself ------------------------------------------------------------------------------

def test_kind_map_parses_whitespace_tolerant_and_a_missing_row_means_no_map(monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, " gate = 14 , decision = 14 ")
    assert importer.kind_days_map() == {"gate": 14, "decision": 14}
    set_config(monkeypatch, tmp_path, None)
    assert importer.kind_days_map() == {}


def test_kind_map_refuses_a_malformed_entry_with_a_named_error(monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14, gat 14")
    with pytest.raises(ValueError, match="telemetry-prune-kind-days"):
        importer.kind_days_map()
    set_config(monkeypatch, tmp_path, "gate=fourteen")
    with pytest.raises(ValueError, match="telemetry-prune-kind-days"):
        importer.kind_days_map()


# --- per-kind cutoffs ---------------------------------------------------------------------------

def test_gate_and_decision_removed_at_their_map_cutoffs_command_at_the_default(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14, decision=14")
    keep = [_event("gate", 5), _event("decision", 5), _event("command", 50)]
    doomed = [_event("gate", 20), _event("decision", 20), _event("command", 80)]
    store.insert_rows("events", keep + doomed)
    result = importer.prune(70, NOW)
    assert result["removed_by_kind"] == {"gate": 1, "decision": 1, "command": 1}
    assert result["events_removed"] == 3
    assert result["duration_s"] >= 0.0
    assert _remaining() == {(row["kind"], row["event_id"]) for row in keep}


def test_second_prune_run_on_the_same_store_removes_nothing(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14, decision=14")
    store.insert_rows("events", [_event("gate", 20), _event("decision", 20), _event("command", 80)])
    importer.prune(70, NOW)
    result = importer.prune(70, NOW)
    assert result["events_removed"] == 0 and result["removed_by_kind"] == {}


def test_unmapped_kind_gets_the_default_and_is_surfaced_in_the_result(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14, decision=14")
    # `check` is a kind the product writes and the map above does not name.
    store.insert_rows("events", [_event("check", 80), _event("check", 50), _event("gate", 20)])
    result = importer.prune(70, NOW)
    assert "check" in result["unmapped_kinds"] and "gate" not in result["unmapped_kinds"]
    assert result["removed_by_kind"]["check"] == 1
    assert result["events_removed"] == 2


def test_per_task_aggregate_tables_are_untouched(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14")
    world.state("R", [{"ts": at(0), "event": "start"}, {"ts": at(10), "event": "classify", "weight_class": "small_change"}],
               task="T")
    world.add(world.gate, world.gate_line("R"))
    world.run()
    aggregates = {t: world.count(t) for t in ("tasks", "sessions", "contours")}
    assert all(aggregates.values()) and world.count("events", "kind = 'gate'") == 1
    importer.prune(70, NOW)
    assert {t: world.count(t) for t in aggregates} == aggregates


# --- the delete machinery -----------------------------------------------------------------------

def test_delete_predicate_is_served_by_the_events_kind_time_index(world):
    store.insert_rows("events", [_event("gate", 20)])
    plan = [tuple(r) for r in query("EXPLAIN QUERY PLAN " + importer._prune_batch_sql(protected=True),
                                    "gate", "2000-01-01T00:00:00.000000+00:00", "[]")]
    assert any("events_kind_time" in " ".join(str(part) for part in row) for row in plan), plan


def test_a_brief_concurrent_writer_does_not_break_the_batch_loop(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14")
    store.insert_rows("events", [_event("gate", 20, session=f"g{i}") for i in range(10)])
    record = config_root.telemetry_db()
    started = threading.Event()

    def hold_the_write_lock():
        conn = sqlite3.connect(str(record), timeout=10, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        started.set()
        time.sleep(1.0)
        conn.execute("ROLLBACK")
        conn.close()

    holder = threading.Thread(target=hold_the_write_lock)
    holder.start()
    assert started.wait(5)
    monkeypatch.setattr(importer, "BATCH_DEADLINE_S", 30.0)
    result = importer.prune(70, NOW)
    holder.join()
    assert result["events_removed"] == 10
    assert world.count("events", "kind = 'gate'") == 0


def test_protected_sync_rows_survive_their_cutoff(world, monkeypatch, tmp_path):
    set_config(monkeypatch, tmp_path, "gate=14")
    world.live_event("D", "command", "cli:status", {"node_before": "ROUTED", "node_after": "ROUTED"})
    row = _row(sync.SYNC_DEFERRED, sync.SYNC_SESSION, NOW - timedelta(days=80), {"session": "D"})
    store.insert_rows("events", [row])
    assert importer.prune(70, NOW)["events_removed"] == 0
    world.replay("D")
    assert importer.prune(70, NOW)["events_removed"] == 1
    assert row["event_id"] not in {event_id for _, event_id in _remaining()}
