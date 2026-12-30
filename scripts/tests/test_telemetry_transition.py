"""The importer's hand-over to the live record: task epochs and contours of imported history, head
derivation, rebuild, prune, the phase definition shared by events and transcripts, the time-profile
reading the record, and `check-profile-unchanged` against stage 1's frozen inputs."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from lib import config_root, time_profile
from lib.telemetry import emit, importer, live, phases, profile_check, store, sync
from telemetry_import_support import (
    BASE, DAY, Frozen, _gz_tar, at, bash_call, bash_result, line, pin_prune_config, prompt, reply,
    session_lines, world)  # noqa: F401
from telemetry_live_support import query

NOW = BASE + timedelta(days=200)


def start_entry(seconds, event="start", **extra) -> dict:
    return {"ts": at(seconds), "event": event, **extra}


# --- epochs and contours of imported history ----------------------------------------------------

def _tasks() -> list:
    return [tuple(r) for r in query("SELECT task_id, status, weight_class FROM tasks ORDER BY opened_at")]


def test_imported_reset_continues_open_epoch_until_resolved(world):
    world.state("s1", [start_entry(0), start_entry(10, "classify", weight_class="small_change")], task="T1")
    world.state("s2", [start_entry(100, "reset")], task="T1")
    world.run()
    assert _tasks() == [("T1", "open", "small_change")]
    epochs = {r[0]: r[1] for r in query("SELECT session_id, task_epoch FROM sessions WHERE session_id IN ('s1','s2')")}
    assert epochs["s1"] == epochs["s2"] and epochs["s1"]


def test_imported_reset_after_resolved_opens_new_epoch(world):
    world.state("s1", [start_entry(0), start_entry(10, "classify", weight_class="small_change"),
                       start_entry(20, "resolve", node="RESOLVED")], task="T1")
    world.state("s2", [start_entry(100, "reset")], task="T1")
    world.run()
    assert _tasks() == [("T1", "resolved", "small_change"), ("T1", "open", None)]
    epochs = {r[0]: r[1] for r in query("SELECT session_id, task_epoch FROM sessions WHERE session_id IN ('s1','s2')")}
    assert epochs["s1"] != epochs["s2"]


def test_imported_contours_carry_role_and_tasks_weight_class(world):
    world.state("R", [start_entry(0), start_entry(10, "classify", weight_class="small_change")], task="T")
    world.state("C", [start_entry(20)], task="T", parent="R", depth=1)
    world.add(world.spawn, {"ts": at(30), "event": "spawn", "child_session_id": "K", "spawner_session": "R",
                            "kind": "developer", "depth": 1, "cost_usd": 0.5})
    world.add(world.judge, {"ts": at(40), "kind": "call", "source": "R", "judge": "jd", "duration": 2.0})
    world.run()
    rows = query("SELECT role, weight_class, task_id FROM contours ORDER BY role")
    assert [tuple(r) for r in rows] == [("judge", "small_change", "T"), ("linked-child", "small_change", "T"),
                                         ("root", "small_change", "T"), ("spawned-child", "small_change", "T")]


def test_imported_session_head_from_quality_stamp_else_derived_from_commit_log(world):
    world.commits = [(int((BASE + timedelta(seconds=120)).timestamp()), "bbb")]
    world.state("A", [start_entry(50)])
    world.state("B", [start_entry(150)])
    world.add(world.quality, {"session": "A", "instructions_head": "aaa"})
    world.run()
    heads = {r[0]: (r[1], r[2]) for r in query(
        "SELECT s.session_id, s.core_head, m.derived FROM sessions s JOIN session_head_marks m USING (session_id)")}
    assert heads == {"A": ("aaa", 0), "B": ("bbb", 1)}
    world.add(world.quality, {"session": "B", "instructions_head": "ccc"})
    world.run()
    assert world.one("SELECT core_head FROM sessions WHERE session_id = 'B'") == "ccc"
    assert world.one("SELECT derived FROM session_head_marks WHERE session_id = 'B'") == 0


# --- landing -----------------------------------------------------------------------------------

def test_landing_interval_per_pr_from_first_attempt_to_landed():
    def event(source_key, seconds, branch="b1"):
        return {"source_key": source_key, "time": at(seconds), "task": "T", "branch": branch}
    events = [event("land:start", 0), event("land:start", 5), event("land:landed", 10),
              event("land:start", 20), event("land:landed", 30), event("land:start", 2, "b2")]
    spans = sorted((i["branch"], i["start"], i["end"]) for i in phases.landing_intervals(events))
    ms = lambda s: phases._ms(at(s))
    assert spans == [("b1", ms(0), ms(10)), ("b1", ms(20), ms(30))]
    calls = phases.call_landing_intervals([(at(0), 1), (at(5), 0), (at(20), 0)])
    assert [(c["start"], c["end"]) for c in calls] == [(ms(0), ms(5)), (ms(20), ms(20))]


# --- phases ------------------------------------------------------------------------------------

def test_phase_boundaries_shared_by_events_and_transcripts():
    nodes = [("classify", "ROUTED"), ("plan", "PLANNING"), ("submit-plan", "PLAN_READY"), ("approve", "APPROVED")]
    history = [{"ts": at(i * 10), "event": verb, "node": node} for i, (verb, node) in enumerate(nodes)]
    events = [(at(i * 10), {"node_after": node}) for i, (_, node) in enumerate(nodes)]
    bash = [(at(i * 10), {"program": "agentctl-cli.py", "verb": verb}) for i, (verb, _) in enumerate(nodes)]
    expected = phases.phase_intervals(phases.history_points(history))
    assert [p for _, _, p in expected] == ["order", "planning", "plan_review", "execution"]
    assert phases.phase_intervals(phases.event_points(events)) == expected
    assert phases.phase_intervals(phases.bash_points(bash)) == expected


def test_phase_at_uses_events_when_live_else_transcript_reconstruction(world):
    world.live_event("L", "command", "cli:plan", {"node_before": "ROUTED", "node_after": "PLANNING"})
    world.replay("L")
    world.state("H", [start_entry(0, node="CLASSIFIED"), start_entry(10, "plan", node="PLANNING"),
                      start_entry(20, "submit-plan", node="PLAN_READY")])
    world.transcript("B", [prompt(0), bash_call(1, "c1", "python3 scripts/agentctl-cli.py plan"), bash_result(2, "c1"),
                           bash_call(30, "c2", "python3 scripts/agentctl-cli.py approve"), bash_result(31, "c2")])
    world.run(include_transcripts=True)
    conn = store.open_readonly()
    try:
        assert phases.phase_at("L", "2100-01-01T00:00:00Z", conn=conn) == "planning"
        assert phases.phase_at("H", at(15), conn=conn) == "planning"
        assert phases.phase_at("H", at(25), conn=conn) == "plan_review"
        assert phases.phase_at("H", at(-5), conn=conn) == "other"
        assert phases.phase_at("B", at(10), conn=conn) == "planning"
        assert phases.phase_at("B", at(40), conn=conn) == "execution"
    finally:
        conn.close()


def test_phase_at_ignores_imported_command_rows_of_a_session_that_later_has_live_events(world):
    world.state("M", [start_entry(0, node="CLASSIFIED"), start_entry(10, "plan", node="PLANNING"),
                      start_entry(20, "submit-plan", node="PLAN_READY")])
    world.run()
    conn = store.open_readonly()
    try:
        assert phases.phase_at("M", at(15), conn=conn) == "planning"
    finally:
        conn.close()
    world.live_event("M", "command", "cli:approve", {"node_before": "PLAN_READY", "node_after": "EXECUTING"})
    world.replay("M")
    conn = store.open_readonly()
    try:
        assert phases.phase_at("M", at(15), conn=conn) == "other"
    finally:
        conn.close()


# --- time profile reading the record ------------------------------------------------------------

def _profile(world, **kw):
    return time_profile.profile_all(
        world.tmp / "cache", world.projects, agentctl_state_dir=world.state_dir, spawn_ledger=world.spawn,
        judge_ledger_path=world.judge, policy_ledger=world.tmp / "policy.jsonl", commit_index=[], **kw)


def _profiled_world(world):
    history = [start_entry(0, node="CLASSIFIED"), start_entry(60, "plan", node="PLANNING"),
               start_entry(120, "submit-plan", node="PLAN_READY")]
    world.state("sess", history)
    world.transcript("sess", [prompt(0), reply(30), prompt(60), reply(90), prompt(120), reply(150)])
    return history


def test_time_profile_reports_record_as_source(world):
    _profiled_world(world)
    world.run()
    world.state_dir.joinpath("sess.json").unlink()
    run = _profile(world, source="auto")
    assert run.source == "record"
    assert run.profiles and run.profiles[0].session_id == "sess"


def _planning_ms(run) -> int:
    return run.profiles[0].overlays["node:PLANNING"]


def _state_file_with_earlier_plan(world) -> None:
    world.state("sess", [start_entry(0, node="CLASSIFIED"), start_entry(30, "plan", node="PLANNING"),
                         start_entry(120, "submit-plan", node="PLAN_READY")])


def test_time_profile_prefers_record_events_of_a_session_without_a_recorded_loss(world):
    _profiled_world(world)
    world.run()
    _state_file_with_earlier_plan(world)
    run = _profile(world, source="auto")
    assert run.source == "record" and _planning_ms(run) == 60_000


def test_time_profile_reads_the_state_file_of_a_session_with_a_recorded_loss(world):
    _profiled_world(world)
    world.run()
    store.transact(lambda conn: store.add_loss(conn, "sess", "torn_event", 1))
    _state_file_with_earlier_plan(world)
    assert _planning_ms(_profile(world, source="auto")) == 90_000


def test_time_profile_falls_back_to_transcripts_without_record(world):
    _profiled_world(world)
    assert not config_root.telemetry_db().exists()
    assert _profile(world, source="auto").source == "transcripts"
    world.run(include_transcripts=False)
    world.state_dir.joinpath("sess.json").unlink()
    assert _profile(world, source="auto").source == "record"
    world.state("sess", [start_entry(0)])
    store_db = config_root.telemetry_db()
    store_db.rename(store_db.with_name("moved.sqlite"))
    assert _profile(world, source="auto").source == "transcripts"


def test_forced_transcript_flag_ignores_record(world):
    _profiled_world(world)
    world.run()
    assert _profile(world, source="auto").source == "record"
    assert _profile(world, source="transcripts").source == "transcripts"


# --- rebuild -----------------------------------------------------------------------------------

def _live_only_row(session: str) -> dict:
    return {"event_id": emit.uuid7(), "session_id": session, "kind": "note", "source_key": "test:note",
            "provenance": "live", "time": emit.now_iso(), "fields": {"source_key": "test:note"}}


def _shape() -> dict:
    return {
        "tasks": query("SELECT COUNT(*) FROM tasks")[0][0],
        "sessions": query("SELECT COUNT(*) FROM sessions")[0][0],
        "contours": query("SELECT COUNT(*) FROM contours")[0][0],
        "imported": query("SELECT COUNT(*) FROM events WHERE provenance = 'imported'")[0][0],
        "spooled": query("SELECT COUNT(*) FROM events WHERE provenance = 'live' AND session_id = 'LIVE'")[0][0]}


def _populate(world):
    world.state("R", [start_entry(0), start_entry(10, "classify", weight_class="small_change")], task="T")
    world.add(world.gate, world.gate_line("R"), world.gate_line("R", "exec", False, 20))
    world.add(world.decision, {"ts": at(5), "mechanism": "m", "session": "R", "event": "e", "decision": "allow"})
    world.live_event("LIVE", "command", "cli:status", {"node_before": "ROUTED", "node_after": "ROUTED"})
    world.live_event("LIVE", "command", "cli:status", {"node_before": "ROUTED", "node_after": "ROUTED"})
    world.run()
    world.replay("LIVE")


def test_rebuild_lists_sessions_whose_live_only_events_were_lost(world):
    _populate(world)
    store.insert_rows("events", [_live_only_row("LOST")])
    report = importer.rebuild()
    assert report["rebuilt_sessions"] == ["LOST"]
    assert report["live_only_lost"] == {"LOST": 1}
    assert world.one("SELECT count FROM losses WHERE session_id = 'LOST' AND loss_mode = 'record_corrupt_rebuilt'") == 1
    assert world.count("events", "session_id = 'LOST'") == 0


def test_corrupt_record_rebuilt_with_same_structured_counts_and_live_only_loss_reported(world):
    _populate(world)
    before = _shape()
    assert before["spooled"] == 2 and before["imported"] > 0
    store.insert_rows("events", [_live_only_row("LOST")])
    report = importer.rebuild()
    assert report["complete"] and report["live_only_lost"] == {"LOST": 1}
    assert _shape() == before
    record = config_root.telemetry_db()
    record.write_bytes(b"this is not a database" * 100)
    for suffix in ("-wal", "-shm"):
        record.with_name(record.name + suffix).unlink(missing_ok=True)
    report = importer.rebuild()
    assert report["complete"] and report["live_only_lost"] is None
    assert _shape() == before
    assert list(record.parent.glob(record.name + ".corrupt-*"))


def test_rebuild_keeps_origin(world):
    _populate(world)
    origin = store.origin_id()
    imported = world.one("SELECT event_id FROM events WHERE provenance = 'imported' ORDER BY event_id LIMIT 1")
    importer.rebuild()
    assert store.origin_id() == origin
    assert world.one("SELECT event_id FROM events WHERE provenance = 'imported' ORDER BY event_id LIMIT 1") == imported


# --- prune -------------------------------------------------------------------------------------

def _sync_row(event_kind: str, when, **fields) -> dict:
    stamp = when.isoformat(timespec="microseconds")
    return {"event_id": emit.uuid7(), "session_id": sync.SYNC_SESSION, "kind": event_kind, "source_key": sync.SOURCE_KEY,
            "provenance": "live", "time": stamp, "fields": {**fields, "source_key": sync.SOURCE_KEY, "time": stamp}}


def _ids(rows: dict) -> set:
    return {row["event_id"] for row in rows.values()}


def _remaining_sync() -> set:
    return {r[0] for r in query("SELECT event_id FROM events WHERE session_id = ?", sync.SYNC_SESSION)}


def _latency_rows():
    old = BASE + timedelta(days=10)
    sec = lambda n: old + timedelta(seconds=n)
    store.insert_rows("events", [{**_live_only_row("S2"), "time": sec(0).isoformat()}])
    rows = {
        "trigger_before": _sync_row(sync.TRIGGER_START, sec(-100), kind="sweep"),
        "commit_before": _sync_row(sync.SYNC_COMMIT, sec(-90), session="S1"),
        "end": _sync_row(sync.TRIGGER_START, sec(0), kind="session_end", session="S1"),
        "commit_first": _sync_row(sync.SYNC_COMMIT, sec(1), session="S1"),
        "commit_second": _sync_row(sync.SYNC_COMMIT, sec(2), session="S1"),
        "sweep_after_ttl": _sync_row(sync.TRIGGER_START, sec(sync.LIVE_TTL_S + 5), kind="sweep"),
        "s2_commit_early": _sync_row(sync.SYNC_COMMIT, sec(10), session="S2"),
        "s2_commit_first": _sync_row(sync.SYNC_COMMIT, sec(sync.LIVE_TTL_S + 6), session="S2"),
        "s2_commit_next": _sync_row(sync.SYNC_COMMIT, sec(sync.LIVE_TTL_S + 7), session="S2")}
    store.insert_rows("events", list(rows.values()))
    return rows


def _marks():
    conn = store.open_readonly()
    try:
        return {s: sync.latency_marks(conn, s) for s in ("S1", "S2")}
    finally:
        conn.close()


def test_prune_removes_old_trigger_and_commit_rows(world):
    rows = _latency_rows()
    result = importer.prune(70, NOW)
    gone = {"trigger_before", "commit_before", "commit_second", "s2_commit_early", "s2_commit_next"}
    # The S2 live-only note row is an unlisted kind past the default window and goes too.
    assert result["events_removed"] == len(gone) + 1
    assert _remaining_sync() == _ids({k: v for k, v in rows.items() if k not in gone})


def test_prune_settles_leaving_the_kept_latency_marks_stable(world):
    _latency_rows()
    marks = _marks()
    assert marks["S1"][2] is not None and marks["S2"][2] is not None
    importer.prune(70, NOW)
    # S2's end anchor was its own live row, an unlisted kind past the default window, so the next
    # run no longer sees a reason to keep s2_commit_first; S1's marks are carried by the
    # protected sync rows and survive every run.
    assert _marks()["S1"] == marks["S1"]
    assert importer.prune(70, NOW)["events_removed"] == 1
    stable = _remaining_sync()
    assert importer.prune(70, NOW)["events_removed"] == 0
    assert _remaining_sync() == stable and _marks()["S1"] == marks["S1"]


def test_prune_removes_old_decision_rows_keeps_task_aggregates(world, monkeypatch, tmp_path):
    pin_prune_config(monkeypatch, tmp_path, "gate=14, decision=14")
    world.state("R", [start_entry(0), start_entry(10, "classify", weight_class="small_change")], task="T")
    world.add(world.decision, {"ts": at(5), "mechanism": "m", "session": "R", "event": "e", "decision": "allow"})
    world.add(world.gate, world.gate_line("R"))
    world.run()
    aggregates = {t: world.count(t) for t in ("tasks", "sessions", "contours")}
    assert world.count("events", "kind = 'decision'") == 1 and all(aggregates.values())
    result = importer.prune(70, NOW)
    assert result["removed_by_kind"]["decision"] == 1 and result["removed_by_kind"]["gate"] == 1
    assert world.count("events", "kind = 'decision'") == 0
    assert world.count("events", "kind = 'gate'") == 0
    assert {t: world.count(t) for t in aggregates} == aggregates


def test_prune_keeps_sync_deferred_row_while_its_spool_holds_unreplayed_bytes(world):
    world.live_event("D", "command", "cli:status", {"node_before": "ROUTED", "node_after": "ROUTED"})
    row = _sync_row(sync.SYNC_DEFERRED, BASE + timedelta(days=10), session="D")
    store.insert_rows("events", [row])
    assert importer.prune(70, NOW)["events_removed"] == 0
    assert row["event_id"] in _remaining_sync()
    world.replay("D")
    assert importer.prune(70, NOW)["events_removed"] == 1
    assert row["event_id"] not in _remaining_sync()


STATUS = {"node_before": "ROUTED", "node_after": "ROUTED"}
# A spool line made long by the longest identifiers a command event may carry: the suite's guard
# holds every stored event to lib/telemetry/allowlist.py, so no member stands in for padding.
PADDED = {"node_before": "P" * 128, "node_after": "P" * 128}


def _ended_replayed_spool(world, session: str, events: int = 1) -> None:
    for _ in range(events):
        world.live_event(session, "command", "cli:status", PADDED)
    world.replay(session)
    live.end_marker_path(session).write_text("")


def _spool_files(session: str) -> list:
    return [p for p in (emit.spool_path(session), live.end_marker_path(session), live.epoch_path(session))
            if p.exists()]


def test_prune_then_resume_with_a_smaller_spool_then_prune_keeps_the_new_spool(world):
    _ended_replayed_spool(world, "R", events=4)
    assert importer.prune(70, NOW)["spools_removed"] == 1
    assert not _spool_files("R")
    world.live_event("R", "command", "cli:status", STATUS)
    live.end_marker_path("R").write_text("")
    assert emit.spool_path("R").stat().st_size < 4 * 200
    assert importer.prune(70, NOW)["spools_removed"] == 0
    assert emit.spool_path("R").exists()
    world.replay("R")
    assert world.count("events", "session_id = 'R'") == 5


def test_a_stored_offset_of_another_generation_does_not_make_a_new_spool_replayed(world):
    _ended_replayed_spool(world, "G", events=4)
    old_generation = query("SELECT generation FROM spool_offsets WHERE spool = 'G'")[0][0]
    assert importer.prune(70, NOW)["spools_removed"] == 1
    world.live_event("G", "command", "cli:status", STATUS)
    live.end_marker_path("G").write_text("")
    store.transact(lambda conn: conn.execute(
        "INSERT INTO spool_offsets (spool, generation, byte_offset) VALUES ('G', ?, 1)", (old_generation,)))
    assert emit.spool_path("G").stat().st_size > 1
    conn = store.open_readonly()
    try:
        assert sync.unreplayed_bytes(conn, "G") == emit.spool_path("G").stat().st_size
    finally:
        conn.close()
    assert importer.prune(70, NOW)["spools_removed"] == 0
    assert emit.spool_path("G").exists()


def test_prune_removes_the_offset_row_and_both_sidecars_with_the_spool(world):
    _ended_replayed_spool(world, "P")
    live.write_epoch("P", "task-p", "epoch-p")
    assert world.count("spool_offsets", "spool = 'P'") == 1 and live.epoch_path("P").exists()
    assert importer.prune(70, NOW)["spools_removed"] == 1
    assert not _spool_files("P") and world.count("spool_offsets", "spool = 'P'") == 0


def test_prune_never_removes_a_lock_file(world):
    _ended_replayed_spool(world, "L")
    lock = config_root.telemetry_spool_dir() / "L.lock"
    assert lock.exists()
    assert importer.prune(70, NOW)["spools_removed"] == 1
    assert lock.exists()


def test_prune_leaves_a_spool_whose_lock_another_process_holds(world):
    _ended_replayed_spool(world, "H")
    with store.spool_lock("H") as held:
        assert held
        assert sync.prune_spool("H", 0.05) is False
    assert emit.spool_path("H").exists()
    assert sync.prune_spool("H") is True


def test_a_stale_end_marker_does_not_make_a_resumed_session_eligible(world):
    _ended_replayed_spool(world, "S")
    old = emit.spool_path("S").stat().st_mtime - 3600
    os.utime(live.end_marker_path("S"), (old, old))
    world.live_event("S", "command", "cli:status", STATUS)
    world.replay("S")
    assert sync.is_eligible("S") is False
    assert importer.prune(70, NOW)["spools_removed"] == 0
    assert emit.spool_path("S").exists()


def test_the_hooks_own_decision_event_after_the_end_marker_keeps_the_session_ended(world):
    _ended_replayed_spool(world, "D")
    marked = live.end_marker_path("D").stat().st_mtime
    world.live_event("D", "decision", "hook:hook-telemetry-session-end", {})
    assert emit.spool_path("D").stat().st_mtime - marked < sync.END_GRACE_S
    assert sync.is_eligible("D") is True


def test_an_idle_spool_past_the_ttl_is_eligible_without_a_marker(world):
    world.live_event("T", "command", "cli:status", STATUS)
    old = emit.spool_path("T").stat().st_mtime - sync.LIVE_TTL_S - 10
    os.utime(emit.spool_path("T"), (old, old))
    assert sync.is_eligible("T") is True


def test_write_epoch_creates_the_sidecar_owner_only_and_leaves_no_temp_file(world):
    live.write_epoch("W", "task-w", "epoch-w")
    path = live.epoch_path("W")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert live.read_epoch("W")["epoch"] == "epoch-w"
    assert [p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")] == []


# --- sync, import, sync ---------------------------------------------------------------------------

def test_real_sync_import_sync_attaches_running_session_to_imported_row(world):
    world.state("RUN", [start_entry(0), start_entry(10, "classify", weight_class="small_change")], task="TASK")
    world.live_event("RUN", "command", "cli:status", {"node_before": "ROUTED", "node_after": "ROUTED"})
    sync.run()
    assert world.count("sessions", "session_id = 'RUN'") == 1
    assert world.one("SELECT task_id FROM sessions WHERE session_id = 'RUN'") is None
    report = world.run()
    assert report["complete"]
    sync.run()
    assert _tasks() == [("TASK", "open", "small_change")]
    row = query("SELECT task_id, task_epoch FROM sessions WHERE session_id = 'RUN'")[0]
    assert row["task_id"] == "TASK" and row["task_epoch"] == world.one("SELECT epoch FROM tasks")
    assert world.one("SELECT task_id FROM contours WHERE contour_id = 'RUN'") == "TASK"


# --- check-profile-unchanged ------------------------------------------------------------------

@pytest.fixture
def frozen(tmp_path):
    return Frozen(tmp_path / "frozen").freeze()


def _bump(tree) -> bool:
    for key, value in (tree.items() if isinstance(tree, dict) else enumerate(tree) if isinstance(tree, list) else ()):
        if isinstance(tree, dict) and key == "run":
            continue
        if isinstance(value, float) and value:
            tree[key] = value * 1.5
            return True
        if _bump(value):
            return True
    return False


def test_check_profile_unchanged_refuses_a_snapshot_with_another_sha256(frozen):
    assert frozen.check()[0] == 0
    frozen.members.append(("proj/extra.jsonl", line(prompt(1))))
    frozen.write_snapshot()
    code, report = frozen.check()
    assert code == 2 and report["verdict"] == "premise-failed" and "sha256" in report["reason"]


def test_check_profile_unchanged_reads_the_snapshot_not_live_transcripts(frozen, tmp_path, monkeypatch):
    live_projects = tmp_path / "live-projects"
    (live_projects / "proj").mkdir(parents=True)
    (live_projects / "proj" / "decoy.jsonl").write_bytes(b"".join(line(o) for o in session_lines(10 * DAY)))
    monkeypatch.setattr(config_root, "projects_roots", lambda: [live_projects])
    monkeypatch.setattr(config_root, "iter_transcripts", lambda pattern="*/*.jsonl": sorted(live_projects.glob(pattern)))
    code, report = frozen.check()
    assert (code, report["verdict"]) == (0, "unchanged")


def test_check_profile_unchanged_detects_a_changed_aggregate_figure(frozen):
    assert _bump(frozen.reference)
    frozen.save_reference()
    code, report = frozen.check()
    assert code == 1 and report["verdict"] == "figure-differs" and report["differences"]


def test_check_profile_unchanged_reads_transcripts_only_up_to_reference_time(frozen):
    code, report = frozen.check()
    assert (code, report["verdict"]) == (0, "unchanged")
    assert frozen.reference["run"]["profiled"] == 3


def test_check_profile_unchanged_uses_reference_half_life(frozen):
    assert frozen.reference["half_life_days"] == frozen.half_life == 30.0
    assert frozen.check()[0] == 0


def test_a_snapshot_member_named_outside_the_projects_root_is_refused_before_anything_is_written(tmp_path):
    snapshot = tmp_path / "snapshot.tar.gz"
    _gz_tar(snapshot, [("/__escape/outside.jsonl", line({"timestamp": at(0)}))])
    with pytest.raises(profile_check.PremiseError):
        profile_check.extract_transcripts(snapshot, tmp_path / "projects", 10**15)
    assert not Path("/__escape").exists() and not any((tmp_path / "projects").rglob("*.jsonl"))


def test_check_profile_unchanged_exits_2_when_session_set_differs(frozen):
    frozen.reference["run"]["profiled"] += 1
    frozen.save_reference()
    code, report = frozen.check()
    assert code == 2 and report["verdict"] == "session-set-differs"
    assert any("profiled sessions" in d for d in report["differences"])


def test_check_profile_unchanged_names_transcripts_with_lines_past_the_cut(frozen):
    code, report = frozen.check()
    assert code == 0 and report["past_cut"] == ["s2"]


def test_check_profile_unchanged_reads_the_root_prefix_member_whole(frozen):
    code, report = frozen.check()
    assert code == 0
    assert "root" not in report["past_cut"]
    root = json.loads(json.dumps(frozen.reference))
    assert root["run"]["profiled"] == 3


def test_check_profile_unchanged_reads_frozen_ledgers_not_live(frozen, tmp_path, monkeypatch):
    live_judge = tmp_path / "live-judge.jsonl"
    live_judge.write_bytes(line({"ts": at(1), "kind": "call", "source": "s1", "judge": "j", "duration": 50.0}))
    monkeypatch.setenv("AGENTCTL_JUDGE_LEDGER", str(live_judge))
    code, report = frozen.check()
    assert (code, report["verdict"]) == (0, "unchanged")
