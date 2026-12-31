"""Token accounting (lib/telemetry/tokens.py): the collector over synthetic transcripts and judge
ledgers, its offsets and read outcomes, the standing surface and `telemetry.py check-tokens`."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

import telemetry as telemetry_cli
from lib import config_root
from lib.telemetry import importer, store, sync, tables, tokens
from telemetry_import_support import at, line, slow_first_record_bootstrap, world  # noqa: F401  (world is a fixture)
from telemetry_live_support import query as _query


def query(sql, *args) -> list:
    return [tuple(row) for row in _query(sql, *args)]


def usage(seconds, message_id, session, inp=10, out=5, write=0, read=0, model="claude-test"):
    return {"type": "assistant", "timestamp": at(seconds), "sessionId": session,
            "message": {"id": message_id, "model": model, "content": [{"type": "text", "text": "ok"}],
                        "usage": {"input_tokens": inp, "output_tokens": out,
                                  "cache_creation_input_tokens": write, "cache_read_input_tokens": read}}}


def user(seconds, session):
    return {"type": "user", "timestamp": at(seconds), "sessionId": session,
            "message": {"role": "user", "content": "go"}}


def boundary(seconds, session):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": at(seconds), "sessionId": session}


def put(table, *rows):
    """Looser than telemetry_import_support.put: a deferred (busy) insert is accepted here."""
    assert store.insert_rows(table, rows)["failed"] == 0


def event(session, kind, seconds, fields=None, **columns) -> str:
    event_id = str(uuid.uuid4())
    put("events", {"event_id": event_id, "session_id": session, "kind": kind, "source_key": columns.pop("source_key", kind),
                   "provenance": "live", "time": columns.pop("time", at(seconds)),
                   "fields": json.dumps(fields or {}), **columns})
    return event_id


def open_task(session, task_id, seconds) -> tuple:
    epoch = event(session, "task", seconds, {"action": "open", "task_id": task_id}, source_key="cli:start")
    origin = store.origin_id()
    put("tasks", {"origin": origin, "task_id": task_id, "epoch": epoch, "opened_at": at(seconds)})
    return origin, task_id, epoch


def node(session, seconds, node_after):
    event(session, "command", seconds, {"node_after": node_after}, source_key="cli:status")


def spawn(parent, child, seconds=0):
    event(parent, "spawn", seconds, child_session_id=child)


def ledger_call(world, session, seconds, judge, usage_counts=None) -> str:
    obj = {"kind": "call", "judge": judge, "source": session, "ts": at(seconds), "timed_out": False}
    if usage_counts:
        obj["usage"] = usage_counts
    [(offset, sha, _)] = world.add(world.judge, obj)
    return world.id_of(world.judge, offset, sha)


def judge_event(session, seconds, judge, ledger_row_id) -> str:
    return event(session, "judge", seconds, source_key=f"judge:{judge}", backref_id=ledger_row_id)


def subagent(world, session, name, lines) -> Path:
    path = world.projects / "p" / session / "subagents" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(line(obj) for obj in lines))
    return path


def check(capsys, *argv):
    rc = telemetry_cli.main(["check-tokens", *argv])
    out = capsys.readouterr().out
    return rc, (json.loads(out) if out.strip() else None)


def write_record(sql, *args):
    conn = sqlite3.connect(config_root.telemetry_db())
    try:
        conn.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


def tokens_offset(path) -> list:
    return query("SELECT byte_offset, read_outcome FROM import_offsets WHERE source = ? AND consumer = 'tokens'",
                 str(path))


def counts_of(*tables_) -> dict:
    return {t: query(f"SELECT COUNT(*) FROM {t}")[0][0] for t in tables_}


def defer_call(monkeypatch, number):
    """store.insert_rows_with_offset returns its `number`-th call (1-based, None: every call) deferred."""
    real, calls = store.insert_rows_with_offset, []

    def flaky(rows, offset, deadline_s=None, updates=()):
        calls.append(1)
        if number is None or len(calls) == number:
            rows = list(rows)
            return {"inserted": 0, "deferred": len(rows), "failed": 0, "committed": False}
        return real(rows, offset, deadline_s, updates)
    monkeypatch.setattr(store, "insert_rows_with_offset", flaky)


def test_collect_on_a_fresh_record_survives_a_bootstrap_past_the_command_path_deadline(world, monkeypatch):
    """The sync collects off the command path: a loaded machine taking more than the command path's
    250 ms to create the record must not turn the collection into a failure."""
    slow_first_record_bootstrap(monkeypatch)
    world.transcript("S", [user(0, "S"), usage(1, "m1", "S")])
    counts = tokens.collect()
    assert counts["failed"] == 0 and counts["deferred"] == 0 and counts["rows"] >= 1


# --- context births and compactions ---------------------------------------------------------

def test_one_context_birth_event_per_spawn_compaction_and_resume(world):
    spawn("parent", "child")
    world.transcript("child", [user(1, "child"), usage(2, "c1", "child")])
    subagent(world, "parent", "agent-a", [user(3, "parent"), usage(4, "s1", "parent")])
    world.transcript("parent", [user(0, "parent"), usage(1, "p1", "parent", inp=100), boundary(5, "parent"),
                                usage(6, "p2", "parent")])
    world.transcript("resumed", [usage(1, "p1", "parent", inp=100), user(7, "resumed"), usage(8, "r1", "resumed")])
    tokens.collect()
    tokens.collect()
    assert dict(query("SELECT kind, COUNT(*) FROM context_births GROUP BY kind")) == {
        "spawn": 2, "compaction": 1, "resume": 1}
    assert {r[0] for r in query("SELECT session_id FROM context_births WHERE kind = 'spawn'")} == {"child", "parent"}
    assert query("SELECT session_id FROM context_births WHERE kind = 'resume'") == [("resumed",)]


def test_compaction_event_carries_pre_and_post_sizes(world, monkeypatch):
    monkeypatch.setattr(tokens, "BATCH_LINES", 1)
    world.transcript("s", [usage(1, "a", "s", inp=100, write=20, read=30), boundary(2, "s"), user(3, "s"),
                           usage(4, "b", "s", inp=40, read=5)])
    tokens.collect()
    assert query("SELECT pre_tokens, post_tokens FROM compactions") == [(150, 45)]


# --- conservation, attribution, deduplication ---------------------------------------------

def test_tokens_conserved_across_role_phase_cells_with_message_id_dedup(world, capsys):
    open_task("s", "task-c", 0)
    node("s", 1, "PLANNING")
    node("s", 10, "EXECUTING")
    world.transcript("s", [user(0.5, "s"), usage(5, "m1", "s", inp=10, out=3), usage(15, "m2", "s", inp=20, out=4),
                           usage(15, "m2", "s", inp=20, out=4)])
    tokens.collect()
    assert world.count("token_usage") == 2
    rc, out = check(capsys, "--task", "task-c")
    assert rc == 0 and out["conserved"]
    assert (out["actual"]["input_tokens"], out["actual"]["output_tokens"]) == (30, 7)
    assert set(out["cells"]) == {"root/planning", "root/execution"}


def test_each_message_lands_in_its_expected_role_phase_cell(world):
    open_task("s", "task-r", 0)
    node("s", 1, "PLANNING")
    node("s", 10, "EXECUTING")
    spawn("s", "kid", 11)
    world.transcript("s", [usage(5, "m1", "s"), usage(15, "m2", "s")])
    world.transcript("kid", [usage(16, "k1", "kid")])
    subagent(world, "s", "agent-b", [usage(17, "a1", "s")])
    tokens.collect()
    cells = {r[0]: (r[1], r[2]) for r in query("SELECT message_id, role, phase FROM token_usage")}
    assert cells == {"m1": ("root", "planning"), "m2": ("root", "execution"), "k1": ("spawned-child", "other"),
                     "a1": ("agent-tool", "execution")}


def test_resumed_copy_of_a_message_counted_once_per_task(world, capsys):
    key = open_task("a", "task-x", 0)
    put("sessions", {"session_id": "b", "task_origin": key[0], "task_id": key[1], "task_epoch": key[2]})
    world.transcript("a", [usage(5, "m1", "a", inp=10)])
    world.transcript("b", [usage(5, "m1", "a", inp=10), user(20, "b"), usage(21, "m2", "b", inp=7)])
    tokens.collect()
    assert world.count("token_usage") == 2
    assert world.one("SELECT session_id FROM token_usage WHERE message_id = 'm1'") == "a"
    rc, out = check(capsys, "--task", "task-x")
    assert rc == 0 and out["expected"]["input_tokens"] == out["actual"]["input_tokens"] == 17


def test_message_id_unique_across_the_record(world):
    open_task("a", "task-1", 0)
    open_task("b", "task-2", 0)
    world.transcript("a", [usage(5, "m", "a")])
    world.transcript("b", [usage(5, "m", "a"), user(6, "b"), usage(7, "n", "b")])
    tokens.collect()
    assert world.count("token_usage", "message_id = 'm'") == 1
    assert world.count("token_usage") == 2


def test_token_rows_carry_the_message_model(world):
    world.transcript("s", [usage(1, "m", "s", model="claude-opus-test")])
    tokens.collect()
    assert query("SELECT model FROM token_usage") == [("claude-opus-test",)]


def test_token_rows_store_role_and_phase_table_versions_validated(world):
    world.transcript("s", [usage(1, "m", "s")])
    tokens.collect()
    assert query("SELECT role_table_version, phase_table_version FROM token_usage") == [
        (tables.load("roles").version, tables.load("phases").version)]
    offset = {"source": "/nowhere/x.jsonl", "generation": "g", "consumer": tokens.CONSUMER, "byte_offset": 9,
              "last_start": 0, "last_sha256": "0" * 64, "read_size": 9, "carry": None}
    bad = store.insert_rows_with_offset([("token_usage", {"message_id": "x", "role": "nobody", "phase": "other"})],
                                        offset)
    assert bad["failed"] == 1 and not bad["committed"]
    assert tokens_offset("/nowhere/x.jsonl") == []


def test_winning_line_is_earliest_timestamp_then_path_whatever_the_read_order(world):
    for n, (first, second) in enumerate(((["late", "z-orig"], ["early", "a-copy"]),
                                         (["early", "a-copy"], ["late", "z-orig"]))):
        world.transcript(f"late{n}", [usage(10, f"t{n}", f"late{n}")])
        world.transcript(f"early{n}", [usage(5, f"t{n}", f"late{n}"), user(6, f"early{n}")])
        world.transcript(f"z-orig{n}", [usage(5, f"o{n}", f"z-orig{n}")])
        world.transcript(f"a-copy{n}", [usage(5, f"o{n}", f"z-orig{n}"), user(6, f"a-copy{n}")])
        tokens.collect([f"{s}{n}" for s in first])
        tokens.collect([f"{s}{n}" for s in second])
        assert world.one("SELECT session_id FROM token_usage WHERE message_id = ?", f"t{n}") == f"early{n}"
        assert world.one("SELECT session_id FROM token_usage WHERE message_id = ?", f"o{n}") == f"z-orig{n}"
        assert world.one("SELECT copy_rank FROM token_usage WHERE message_id = ?", f"o{n}") == 0


def test_copy_owned_by_another_task_listed_as_gap_not_mismatch(world, capsys):
    open_task("a", "task-1", 0)
    open_task("b", "task-0", 0)
    open_task("b", "task-2", 10)
    world.transcript("a", [usage(5, "m", "a", inp=10)])
    world.transcript("b", [usage(5, "m", "a", inp=10), user(6, "b"), usage(7, "early", "b", inp=3),
                           usage(12, "mine", "b", inp=4)])
    tokens.collect()
    rc, out = check(capsys, "--task", "task-2")
    assert rc == 0, out
    assert [g["message_id"] for g in out["gaps"]["owned_by_another_task"]] == ["m"]
    assert out["actual"]["input_tokens"] == out["expected"]["input_tokens"] == 4


def test_winning_line_without_open_epoch_listed_as_gap(world, capsys):
    open_task("s", "task-g", 10)
    world.transcript("s", [usage(5, "m0", "s", inp=2), usage(15, "m1", "s", inp=3)])
    tokens.collect()
    assert query("SELECT task_id FROM token_usage WHERE message_id = 'm0'") == [(None,)]
    rc, out = check(capsys, "--task", "task-g")
    assert rc == 0
    assert [g["message_id"] for g in out["gaps"]["no_open_epoch"]] == ["m0"]
    assert out["actual"]["input_tokens"] == 3


def test_second_root_messages_follow_the_binding_that_held_at_their_time(world, capsys):
    """A second root attaches to an epoch another root opened by a continuation recorded while the
    epoch was open, never by one recorded before its opening. Its message before its valid
    continuation and its message after the epoch's end belong to no task under a binding that
    held nothing at their time, listed apart from a message that never had an open epoch; its
    message between the continuation and the end belongs to the epoch's task. A child it
    launched before the end keeps the task for a message delivered after the end. The tokens of a
    synthetic epoch stay apart from the task's sums."""
    origin, task_id, epoch = open_task("opener", "task-second", 10)
    continued = {"action": "continue", "task_id": task_id, "epoch": epoch}
    event("guest", "task", 5, continued, source_key="cli:start")
    event("guest", "task", 15, continued, source_key="cli:start")
    write_record("UPDATE tasks SET status = 'resolved', ended_at = ? WHERE epoch = ?", at(30), epoch)
    spawn("guest", "child", 20)
    put("sessions", {"session_id": "child", "task_origin": origin, "task_id": task_id, "task_epoch": epoch})
    made_up = event("synthetic", "task", 10, {"action": "open", "task_id": "task-made-up"}, source_key="cli:start")
    put("tasks", {"origin": origin, "task_id": "task-made-up", "epoch": made_up, "opened_at": at(10), "synthetic": 1})
    world.transcript("guest", [usage(7, "too-early", "guest", inp=1), usage(20, "bound", "guest", inp=2),
                               usage(35, "expired", "guest", inp=4)])
    world.transcript("child", [usage(36, "late", "child", inp=8)])
    world.transcript("synthetic", [usage(12, "made-up", "synthetic", inp=16)])
    tokens.collect()

    assert dict(query("SELECT message_id, task_id FROM token_usage")) == {
        "too-early": None, "bound": task_id, "expired": None, "late": task_id, "made-up": "task-made-up"}
    rc, out = check(capsys, "--task", task_id)
    assert rc == 0, out
    assert [g["message_id"] for g in out["gaps"]["no_open_epoch"]] == []
    assert sorted(g["message_id"] for g in out["gaps"]["stale_binding"]) == ["expired", "too-early"]
    assert out["expected"]["input_tokens"] == out["actual"]["input_tokens"] == 10
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0, out
    assert out["gaps"]["no_open_epoch"] == 2 and out["gaps"]["stale_binding"] == 2


def test_a_message_is_placed_against_the_very_microsecond_of_an_act(world, capsys):
    """A message is known to its millisecond and an act to its microsecond, and the act is read by
    the microsecond. A message stamped with the millisecond an opening or a continuation fell one
    microsecond inside came before that act and is no work of the task; the one a millisecond after
    it is the task's work. A message stamped with the millisecond an epoch's end fell one
    microsecond before came after the end and is no work of the task; the one a millisecond before
    the end is its work."""
    def moment(seconds, microseconds):
        return (datetime(2026, 1, 1, tzinfo=timezone.utc)
                + timedelta(seconds=seconds, microseconds=microseconds)).isoformat(timespec="microseconds").replace(
                    "+00:00", "Z")

    origin = store.origin_id()

    def opened(session, task_id, when):
        epoch = event(session, "task", 0, {"action": "open", "task_id": task_id}, source_key="cli:start", time=when)
        put("tasks", {"origin": origin, "task_id": task_id, "epoch": epoch, "opened_at": when})
        return epoch

    opened("own", "task-own", moment(10, 1))
    ended = opened("closed", "task-closed", at(0))
    write_record("UPDATE tasks SET status = 'resolved', ended_at = ? WHERE epoch = ?", moment(19, 999999), ended)
    held = opened("holder", "task-held", at(0))
    event("guest", "task", 0, {"action": "continue", "task_id": "task-held", "epoch": held}, source_key="cli:start",
          time=moment(30, 1))
    world.transcript("own", [usage(10, "inside-opening", "own", inp=1), usage(10.001, "after-opening", "own", inp=2)])
    world.transcript("closed", [usage(19.999, "inside-end", "closed", inp=4), usage(20, "after-end", "closed", inp=8)])
    world.transcript("guest", [usage(30, "inside-continuation", "guest", inp=16),
                               usage(30.001, "after-continuation", "guest", inp=32)])
    tokens.collect()

    assert dict(query("SELECT message_id, task_id FROM token_usage")) == {
        "inside-opening": None, "after-opening": "task-own",
        "inside-end": "task-closed", "after-end": None,
        "inside-continuation": None, "after-continuation": "task-held"}
    for task_id, reason, lost in (("task-own", "no_open_epoch", "inside-opening"),
                                  ("task-closed", "stale_binding", "after-end"),
                                  ("task-held", "no_open_epoch", "inside-continuation")):
        rc, out = check(capsys, "--task", task_id)
        assert rc == 0, out
        assert [gap["message_id"] for gap in out["gaps"][reason]] == [lost]
        assert sum(len(gaps) for gaps in out["gaps"].values() if isinstance(gaps, list)) == 1


# --- judge usage ----------------------------------------------------------------------------

def test_judge_ledger_rows_counted_and_missing_judge_call_listed_as_gap(world, capsys):
    open_task("s", "task-j", 0)
    judge_event("s", 5, "plan-review", ledger_call(world, "s", 5, "plan-review", {"input_tokens": 7, "output_tokens": 2}))
    world.transcript("s", [usage(6, "m1", "s", inp=1)])
    tokens.collect()
    rc, out = check(capsys, "--task", "task-j")
    assert rc == 0 and out["gaps"]["missing_judge_call"] == []
    assert out["judge_usage"]["input_tokens"] == 7 and out["actual"]["input_tokens"] == 8
    missing = judge_event("s", 8, "plan-review", "no-such-ledger-row")
    rc, out = check(capsys, "--task", "task-j")
    assert rc == 1
    assert [g["event_id"] for g in out["gaps"]["missing_judge_call"]] == [missing]


def test_expected_judge_calls_are_the_judge_events(world, capsys):
    open_task("s", "task-k", 0)
    judge_event("s", 2, "j-a", ledger_call(world, "s", 2, "j-a", {"input_tokens": 3}))
    judge_event("s", 3, "j-b", ledger_call(world, "s", 3, "j-b"))
    stray = ledger_call(world, "s", 4, "j-c", {"input_tokens": 1})
    tokens.collect()
    rc, out = check(capsys, "--task", "task-k")
    assert rc == 0
    assert out["judge_calls"] == 2
    assert out["gaps"]["unexpected_judge_rows"] == [stray]
    assert out["gaps"]["judge_rows_without_usage"] == 1


def _judge_in_both_sources(world, ledger_counts: dict, counts=((4, 2), (6, 3))) -> None:
    """A task whose one judge call its ledger line and a child session's transcript both report:
    the judge event names the ledger row and the child session, whose messages are the task's and
    carry `counts`."""
    key = open_task("s", "task-both", 0)
    put("sessions", {"session_id": "judge-child", "task_origin": key[0], "task_id": key[1], "task_epoch": key[2]})
    spawn("s", "judge-child", 1)
    row = ledger_call(world, "s", 5, "plan-review", ledger_counts)
    event("s", "judge", 5, source_key="judge:plan-review", backref_id=row, child_session_id="judge-child")
    world.transcript("judge-child", [usage(5 + index, f"c{index}", "judge-child", inp=inp, out=out)
                                     for index, (inp, out) in enumerate(counts, 1)])
    tokens.collect()


def test_a_transcript_of_explicit_zeros_against_the_ledger_usage_of_one_judge_call_fails(world, capsys):
    _judge_in_both_sources(world, {"input_tokens": 10, "output_tokens": 5}, counts=((0, 0), (0, 0)))
    rc, out = check(capsys, "--task", "task-both")
    zeros = dict.fromkeys(tokens.TOKEN_COLUMNS, 0)
    assert rc == 1 and out["conserved"] is True
    # Rows count, not their sum: the transcript's rows are present, and they disagree.
    [found] = out["gaps"]["judge_usage_conflict"]
    assert out["judge_rows_in_both_sources"] == [found]
    assert (found["ledger"]["input_tokens"], found["transcript"]) == (10, zeros)
    assert out["judge_usage"] == zeros


def test_two_judge_attempts_naming_one_child_session_prove_the_usage_of_neither(world, capsys):
    key = open_task("s", "task-shared", 0)
    put("sessions", {"session_id": "judge-child", "task_origin": key[0], "task_id": key[1], "task_epoch": key[2]})
    spawn("s", "judge-child", 1)
    for second, judge in ((4, "j-a"), (5, "j-b")):
        row = ledger_call(world, "s", second, judge, {"input_tokens": 4, "output_tokens": 1})
        event("s", "judge", second, source_key=f"judge:{judge}", backref_id=row, child_session_id="judge-child")
    world.transcript("judge-child", [usage(6, "c1", "judge-child", inp=4, out=1),
                                      usage(7, "c2", "judge-child", inp=2, out=1)])
    tokens.collect()
    rc, out = check(capsys, "--task", "task-shared")
    assert rc == 1 and out["conserved"] is True
    assert out["judge_rows_in_both_sources"] == [] and out["gaps"]["judge_usage_conflict"] == []
    shared = [(found["event_id"], found["child_session_id"]) for found in out["gaps"]["judge_session_shared"]]
    assert shared == [(ANY, "judge-child"), (ANY, "judge-child")]
    assert out["judge_usage"] == {"input_tokens": 8, "output_tokens": 2, "cache_write_tokens": 0,
                                  "cache_read_tokens": 0}


def test_a_judge_call_its_ledger_and_a_transcript_both_report_is_counted_once(world, capsys):
    _judge_in_both_sources(world, {"input_tokens": 10, "output_tokens": 5})
    rc, out = check(capsys, "--task", "task-both")
    same = {"input_tokens": 10, "output_tokens": 5, "cache_write_tokens": 0, "cache_read_tokens": 0}
    assert rc == 0 and out["gaps"]["judge_usage_conflict"] == []
    assert out["judge_usage"] == dict.fromkeys(tokens.TOKEN_COLUMNS, 0)
    assert out["judge_rows_in_both_sources"] == [{"event_id": ANY, "ledger_row_id": ANY,
                                                  "child_session_id": "judge-child", "ledger": same,
                                                  "transcript": same}]
    assert out["actual"] == same


def test_usage_the_ledger_and_the_transcript_of_one_judge_call_report_differently_fails(world, capsys):
    """The same attempt's usage reported differently by its two sources is listed and fails, where the
    two sums of the record alone still agree with each other."""
    _judge_in_both_sources(world, {"input_tokens": 9, "output_tokens": 5})
    rc, out = check(capsys, "--task", "task-both")
    assert rc == 1 and out["conserved"] is True
    assert out["judge_usage"] == dict.fromkeys(tokens.TOKEN_COLUMNS, 0)
    [found] = out["gaps"]["judge_usage_conflict"]
    assert (found["child_session_id"], found["ledger"]["input_tokens"], found["transcript"]["input_tokens"]) == (
        "judge-child", 9, 10)
    assert found["event_id"] == out["judge_rows_in_both_sources"][0]["event_id"]


# --- the standing surface -------------------------------------------------------------------

def test_standing_surface_utf8_bytes_with_hook_outputs_for_current_head(world, monkeypatch, tmp_path):
    assert tokens.static_surface_bytes() > 0
    monkeypatch.setattr(sync, "_canon_state", lambda: ("head-1", 0))
    static = tmp_path / "surface.md"
    static.write_text("é" * 3, encoding="utf-8")
    monkeypatch.setattr(tokens, "_lint", lambda: SimpleNamespace(
        _surface_files=lambda: [("CLAUDE.md", static)], _iter_skill_descriptions=lambda: [(static, "ж")]))
    put("sessions", {"session_id": "s", "core_head": "head-1", "started_at": at(0)},
        {"session_id": "old", "core_head": "head-0", "started_at": at(0)})
    hook = {"type": "attachment", "timestamp": at(0), "sessionId": "s", "attachment": {
        "type": "hook_success", "hookName": "SessionStart:startup", "hookEvent": "SessionStart", "content": "привет"}}
    world.transcript("s", [hook, usage(1, "m", "s")])
    world.transcript("old", [usage(1, "o", "old")])
    tokens.collect()
    assert query("SELECT origin, core_head, bytes, static_bytes, hook_bytes, session_id FROM standing_surface") == [
        (store.origin_id(), "head-1", 20, 8, 12, "s")]


def test_standing_surface_rows_of_two_origins_at_one_head_coexist(world):
    def row(origin):
        return {"origin": origin, "core_head": "h", "bytes": 1, "static_bytes": 1, "hook_bytes": 0}
    put("standing_surface", row(store.origin_id()), row(str(uuid.uuid4())))
    assert world.count("standing_surface", "core_head = 'h'") == 2


# --- the collector's reads ------------------------------------------------------------------

def test_imported_transcripts_with_usage_get_token_rows(world, capsys):
    world.transcript("s", [usage(1, "m1", "s"), usage(2, "m2", "s")])
    subagent(world, "s", "agent-c", [usage(3, "a1", "s")])
    report = world.run(include_transcripts=True)
    assert report["per_source"]["tokens"]["rows"] >= 3
    assert {r[0] for r in query("SELECT message_id FROM token_usage")} == {"m1", "m2", "a1"}
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0 and out["covered"] == 2


def test_collector_is_incremental_and_idempotent(world):
    path = world.transcript("s", [usage(1, "m1", "s"), usage(2, "m2", "s")])
    assert tokens.collect()["rows"] == 2
    assert tokens.collect()["rows"] == 0
    world.add(path, usage(3, "m3", "s"))
    assert tokens.collect()["rows"] == 1
    assert world.count("token_usage") == 3
    assert tokens_offset(path) == [(path.stat().st_size, "committed")]


def test_token_offsets_per_file_and_consumer_start_at_zero(world):
    a = world.transcript("a", [usage(1, "m1", "a")])
    b = world.transcript("b", [usage(1, "m2", "b"), usage(2, "m3", "b")])
    world.run(include_transcripts=True)
    for path in (a, b):
        consumers = dict(world.offsets(path))
        assert consumers["tokens"] == path.stat().st_size
        assert "transcript_events" in consumers
    assert world.count("token_usage") == 3
    c = world.transcript("c", [usage(1, "m4", "c")])
    tokens.collect()
    assert tokens_offset(c) == [(c.stat().st_size, "committed")]
    assert world.count("token_usage", "message_id = 'm4'") == 1


def test_partial_session_read_to_last_complete_line(world):
    path = world.transcript("s", [usage(1, "m1", "s")])
    first_end = path.stat().st_size
    tail = line(usage(2, "m2", "s"))
    world.add(path, tail[:-5])
    tokens.collect()
    assert world.count("token_usage") == 1
    assert tokens_offset(path) == [(first_end, "committed")]
    world.add(path, tail[-5:])
    tokens.collect()
    assert world.count("token_usage") == 2


def test_reread_from_zero_under_changed_generation_and_after_rebuild_keeps_birth_compaction_and_judge_usage_counts(world):
    path = world.transcript("s", [user(0, "s"), usage(1, "m1", "s", inp=50), boundary(2, "s"), usage(3, "m2", "s")])
    subagent(world, "s", "agent-d", [usage(4, "a1", "s")])
    ledger_call(world, "s", 1, "plan-review", {"input_tokens": 2})
    tokens.collect()
    kept = ("context_births", "compactions", "judge_usage", "token_usage")
    before = counts_of(*kept)
    assert before == {"context_births": 2, "compactions": 1, "judge_usage": 1, "token_usage": 3}
    path.write_bytes(line({"type": "summary", "summary": "x"}) + path.read_bytes())
    world.judge.write_bytes(line({"kind": "hook_start", "hook": "h"}) + world.judge.read_bytes())
    tokens.collect()
    assert counts_of(*kept) == before
    importer.rebuild(include_transcripts=True)
    assert counts_of(*kept) == before


def test_context_births_written_for_sessions_with_live_events(world):
    node("kid", 1, "EXECUTING")
    spawn("p", "kid")
    world.transcript("kid", [usage(2, "k", "kid")])
    tokens.collect()
    assert world.count("context_births", "kind = 'spawn' AND session_id = 'kid'") == 1


# --- offsets and read outcomes --------------------------------------------------------------

def _token_row(message_id):
    return {"message_id": message_id, "session_id": "s", "role": "root", "phase": "other", "ts_ms": 1,
            "copy_rank": 0, "session_start_ms": 1, "transcript": "/nowhere/s.jsonl", "byte_offset": 0}


def _oversized_first_line(session) -> dict:
    return {"type": "summary", "sessionId": session, "summary": "x" * (importer.FIRST_LINE_MAX + 10)}


def test_oversized_first_line_transcript_is_collected(world, capsys):
    path = world.transcript("s", [_oversized_first_line("s"), usage(1, "m1", "s"), usage(2, "m2", "s")])
    tokens.collect()
    assert {r[0] for r in query("SELECT message_id FROM token_usage")} == {"m1", "m2"}
    assert tokens_offset(path) == [(path.stat().st_size, "committed")]
    with open(path, "rb") as handle:
        prefix = handle.read(importer.FIRST_LINE_MAX)
    [(generation,)] = query("SELECT generation FROM import_offsets WHERE source = ? AND consumer = 'tokens'", str(path))
    assert generation == importer.hashlib.sha256(prefix).hexdigest()
    world.add(path, usage(3, "m3", "s"))
    assert tokens.collect()["rows"] == 1
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0 and out["covered"] == 1


def test_short_first_line_generation_unchanged(world):
    path = world.transcript("s", [usage(1, "m1", "s"), usage(2, "m2", "s")])
    tokens.collect()
    with open(path, "rb") as handle:
        first = handle.readline()
    [(generation,)] = query("SELECT generation FROM import_offsets WHERE source = ? AND consumer = 'tokens'", str(path))
    assert generation == importer.hashlib.sha256(first).hexdigest()
    assert tokens.collect()["rows"] == 0
    unterminated = world.transcript("u", [])
    unterminated.write_bytes(line(usage(1, "m9", "u"))[:-1])
    tokens.collect()
    assert tokens_offset(unterminated) == [] and world.count("token_usage", "message_id = 'm9'") == 0


def test_tokens_offset_advances_in_the_same_transaction_as_its_rows(world):
    offset = {"source": "/nowhere/s.jsonl", "generation": "g", "consumer": tokens.CONSUMER, "byte_offset": 100,
              "last_start": 50, "last_sha256": "0" * 64, "read_size": 100, "carry": None}
    bad = store.insert_rows_with_offset([("token_usage", _token_row("m1")),
                                         ("context_births", {"birth_id": "b", "kind": "bogus"})], offset)
    assert bad["failed"] == 2 and not bad["committed"]
    assert tokens_offset("/nowhere/s.jsonl") == [] and world.count("token_usage") == 0
    good = store.insert_rows_with_offset([("token_usage", _token_row("m1"))], offset)
    assert good["committed"]
    assert tokens_offset("/nowhere/s.jsonl") == [(100, "committed")] and world.count("token_usage") == 1


def test_tokens_offset_unchanged_after_deferred_batch(world, monkeypatch):
    monkeypatch.setattr(tokens, "BATCH_LINES", 1)
    path = world.transcript("s", [usage(1, "a", "s"), usage(2, "b", "s"), usage(3, "c", "s")])
    defer_call(monkeypatch, 2)
    assert tokens.collect()["deferred"] == 1
    assert tokens_offset(path) == [(len(line(usage(1, "a", "s"))), "deferred")]
    assert {r[0] for r in query("SELECT message_id FROM token_usage")} == {"a"}


def test_imported_coverage_fails_when_tokens_offset_short_of_last_line(world, capsys):
    path = world.transcript("s", [usage(1, "a", "s"), usage(2, "b", "s")])
    tokens.collect()
    assert check(capsys, "--imported-coverage")[0] == 0
    write_record("UPDATE import_offsets SET byte_offset = ? WHERE source = ? AND consumer = 'tokens'",
                 len(line(usage(1, "a", "s"))), str(path))
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 1 and out["uncovered"] == [{"transcript": str(path), "reason": "offset_short_of_last_line"}]


def test_transcript_appended_after_import_still_covered(world, capsys):
    path = world.transcript("s", [usage(1, "a", "s")])
    tokens.collect()
    world.add(path, usage(2, "b", "s"))
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0
    assert out["gaps"]["grown_since_read"] == [{"transcript": str(path), "bytes": len(line(usage(2, "b", "s")))}]


def test_grown_transcript_whose_tail_batch_deferred_fails_coverage(world, monkeypatch, capsys):
    monkeypatch.setattr(tokens, "BATCH_LINES", 1)
    path = world.transcript("s", [usage(1, "a", "s"), usage(2, "b", "s")])
    defer_call(monkeypatch, 2)
    tokens.collect()
    world.add(path, usage(3, "c", "s"))
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 1 and out["uncovered"] == [{"transcript": str(path), "reason": "last_read_deferred"}]


def test_outcome_write_deferred_after_deferred_batch_fails_coverage(world, monkeypatch, capsys):
    path = world.transcript("s", [usage(1, "a", "s")])
    tokens.collect()
    world.add(path, usage(2, "b", "s"))
    defer_call(monkeypatch, None)
    real_attempt = store.record_read_attempt
    monkeypatch.setattr(store, "record_read_attempt", lambda source, generation, consumer, size, outcome, deadline_s=None:
                        outcome == "pending" and real_attempt(source, generation, consumer, size, outcome, deadline_s))
    assert tokens.collect()["deferred"] == 1
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 1 and out["uncovered"] == [{"transcript": str(path), "reason": "last_read_pending"}]


@pytest.mark.parametrize("outcome", ["pending", "deferred"])
def test_overlapping_read_left_open_inside_committed_range_stays_covered(world, capsys, outcome):
    path = world.transcript("s", [usage(1, "a", "s"), usage(2, "b", "s")])
    tokens.collect()
    conn = sqlite3.connect(config_root.telemetry_db())
    generation, size = conn.execute("SELECT generation, read_size FROM import_offsets "
                                    "WHERE source = ? AND consumer = 'tokens'", (str(path),)).fetchone()
    conn.close()
    assert store.record_read_attempt(str(path), generation, "tokens", size, outcome)
    tokens.collect()
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0 and out["uncovered"] == []


def test_imported_coverage_green_with_epochless_transcript(world, capsys):
    world.transcript("s", [usage(1, "m", "s")])
    world.run(include_transcripts=True)
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0 and out["gaps"]["no_open_epoch"] == 1


def test_task_conserved_when_its_transcript_grows_after_last_read(world, capsys):
    open_task("s", "task-grow", 0)
    path = world.transcript("s", [usage(1, "a", "s", inp=2)])
    tokens.collect()
    world.add(path, usage(2, "b", "s", inp=9))
    rc, out = check(capsys, "--task", "task-grow")
    assert rc == 0, out
    assert [g["transcript"] for g in out["gaps"]["grown_since_read"]] == [str(path)]
    assert out["actual"]["input_tokens"] == 2


# --- callers and the command line -----------------------------------------------------------

def test_sync_and_importer_call_the_collector(world, monkeypatch):
    monkeypatch.setattr(sync, "_canon_state", lambda: ("head", 0))
    world.live_event("s", "command", "cli:status", {"node_after": "EXECUTING"})
    world.transcript("s", [usage(1, "m1", "s")])
    sync.run("s")
    assert world.one("SELECT session_id FROM token_usage WHERE message_id = 'm1'") == "s"
    world.transcript("t", [usage(1, "m2", "t")])
    world.run(include_transcripts=True)
    assert world.count("token_usage", "message_id = 'm2'") == 1


def test_collector_runs_on_a_zero_row_sync_commit_after_an_early_drain(world, monkeypatch):
    monkeypatch.setattr(sync, "_canon_state", lambda: ("head", 0))
    world.live_event("s", "command", "cli:status", {"node_after": "EXECUTING"})
    world.replay("s")
    world.transcript("s", [usage(1, "m", "s")])
    result = sync.run("s")
    assert result["committed"] == ["s"]
    assert world.count("token_usage", "session_id = 's'") == 1


def test_import_all_collects_tokens_for_sessions_with_live_events(world):
    world.live_event("live-s", "command", "cli:status", {"node_after": "EXECUTING"})
    world.transcript("live-s", [usage(1, "m", "live-s")])
    world.run(replay_all_spools=True)
    assert world.count("token_usage", "session_id = 'live-s'") == 1


def test_check_tokens_exit_codes(world, capsys):
    open_task("s", "task-e", 0)
    world.transcript("s", [usage(1, "m1", "s", inp=5)])
    tokens.collect()
    assert check(capsys, "--task", "task-e")[0] == 0
    assert check(capsys, "--task", "no-such-task")[0] == 2
    assert check(capsys)[0] == 2
    assert check(capsys, "--task", "task-e", "--require-compaction")[0] == 1
    assert check(capsys, "--task", "task-e", "--require-spawn")[0] == 1
    judge_event("s", 2, "plan-review", "no-such-ledger-row")
    assert check(capsys, "--task", "task-e")[0] == 1
    write_record("DELETE FROM events WHERE kind = 'judge'")
    write_record("UPDATE token_usage SET input_tokens = 99")
    rc, out = check(capsys, "--task", "task-e")
    assert rc == 1 and not out["conserved"]


# --- a transcript deleted between listing and reading ------------------------------------------

def vanish_after_listing(monkeypatch, path: Path) -> None:
    """transcripts() lists `path`, which is deleted right after the listing, as a session of
    another project ending mid-scan deletes its transcript."""
    real = tokens.transcripts

    def listed(sessions=None):
        found = real(sessions)
        assert any(p == path for p, _, _ in found)
        path.unlink()
        return found
    monkeypatch.setattr(tokens, "transcripts", listed)


def _two_transcripts(world) -> "tuple[Path, Path]":
    open_task("s", "task-v", 0)
    world.transcript("s", [usage(1, "m1", "s", inp=7)])
    gone = subagent(world, "s", "agent-v", [usage(2, "a1", "s", inp=11)])
    tokens.collect()
    return world.projects / "p" / "s.jsonl", gone


def test_check_imported_coverage_counts_transcript_vanished_after_listing(world, monkeypatch):
    kept, gone = _two_transcripts(world)
    vanish_after_listing(monkeypatch, gone)
    conn = store.open_readonly()
    try:
        result = tokens.check_imported_coverage(conn)
    finally:
        conn.close()
    assert result["vanished"] == [str(gone)]
    assert result["covered"] == 1 and result["uncovered"] == []
    assert result["ok"]


def test_check_tokens_counts_transcript_vanished_after_listing(world, monkeypatch):
    kept, gone = _two_transcripts(world)
    vanish_after_listing(monkeypatch, gone)
    conn = store.open_readonly()
    try:
        result = tokens.check_task(conn, "task-v")
    finally:
        conn.close()
    assert result["vanished"] == [str(gone)]
    assert result["expected"]["input_tokens"] == 7
    assert all(g["transcript"] != str(gone) for g in result["gaps"]["grown_since_read"])


def test_check_tokens_cli_reports_vanished(world, monkeypatch, capsys):
    kept, gone = _two_transcripts(world)
    vanish_after_listing(monkeypatch, gone)
    rc, out = check(capsys, "--imported-coverage")
    assert rc == 0 and out["vanished"] == [str(gone)] and out["covered"] == 1
    gone.write_bytes(line(usage(2, "a1", "s", inp=11)))
    rc, out = check(capsys, "--task", "task-v")
    assert out["vanished"] == [str(gone)]
    assert out["expected"]["input_tokens"] == 7


def test_snapshot_skips_transcript_vanished_after_listing(world, monkeypatch, tmp_path):
    from lib.telemetry import snapshot
    kept, gone = _two_transcripts(world)
    at_copy = world.transcript("t", [usage(3, "m3", "t")])
    vanish_after_listing(monkeypatch, gone)
    real_copy = snapshot._copy_prefix

    def copy(source, target, size):
        if source == at_copy:
            at_copy.unlink()
        return real_copy(source, target, size)
    monkeypatch.setattr(snapshot, "_copy_prefix", copy)
    result = snapshot.take(tmp_path / "snap")
    assert sorted(result["vanished"]) == sorted([str(gone), str(at_copy)])
    assert all(s["live"] not in (str(gone), str(at_copy)) for s in result["skipped"])
    manifest = json.loads((tmp_path / "snap" / snapshot.MANIFEST).read_text(encoding="utf-8"))
    live = {f["live"] for f in manifest["files"]}
    assert str(kept) in live and str(gone) not in live and str(at_copy) not in live
    assert sorted(manifest["vanished"]) == sorted(result["vanished"])


# --- a transcript source deleted after its last committed read ---------------------------------

def test_check_tokens_counts_source_deleted_after_read(world, capsys):
    open_task("s", "task-del", 0)
    path = world.transcript("s", [usage(1, "m1", "s", inp=7, out=3)])
    tokens.collect()
    path.unlink()
    rc, out = check(capsys, "--task", "task-del")
    assert rc == 0 and out["conserved"], out
    assert out["deleted_sources"] == [{"session": "s", "sources": [str(path)], "rows": 1, "input_tokens": 7,
                                       "cache_write_tokens": 0, "cache_read_tokens": 0, "output_tokens": 3}]
    assert out["gaps"][tokens.DELETED_SOURCE_LOSS] == ["s"]


def test_check_tokens_lists_deleted_source_sums(world, capsys):
    open_task("s", "task-sums", 0)
    path = world.transcript("s", [usage(1, "m1", "s", inp=7, out=3, write=5, read=9)])
    tokens.collect()
    path.unlink()
    rc, out = check(capsys, "--task", "task-sums")
    assert rc == 0
    loss = out["deleted_sources"][0]
    assert loss["session"] == "s" and loss["rows"] == 1
    assert (loss["input_tokens"], loss["cache_write_tokens"], loss["cache_read_tokens"],
            loss["output_tokens"]) == (7, 5, 9, 3)


def test_check_tokens_stays_strict_for_present_sources(world, capsys):
    key = open_task("s", "task-strict", 0)
    put("sessions", {"session_id": "t", "task_origin": key[0], "task_id": key[1], "task_epoch": key[2]})
    present = world.transcript("s", [usage(1, "m1", "s", inp=4)])
    gone = world.transcript("t", [usage(1, "m2", "t", inp=6)])
    tokens.collect()
    gone.unlink()
    world.add(present, usage(2, "m3", "s", inp=8))
    rc, out = check(capsys, "--task", "task-strict")
    assert rc == 0 and out["conserved"], out
    assert out["deleted_sources"][0]["session"] == "t" and out["deleted_sources"][0]["input_tokens"] == 6
    assert [g["transcript"] for g in out["gaps"]["grown_since_read"]] == [str(present)]
    write_record("UPDATE import_offsets SET byte_offset = 0 WHERE source = ? AND consumer = 'tokens'", str(present))
    rc, out = check(capsys, "--task", "task-strict")
    assert rc == 1 and not out["conserved"], out
    assert [loss["session"] for loss in out["deleted_sources"]] == ["t"]


def test_check_tokens_deleted_loss_requires_committed_offset(world, capsys):
    open_task("s", "task-off", 0)
    path = world.transcript("s", [usage(1, "m1", "s", inp=7)])
    tokens.collect()
    write_record("UPDATE import_offsets SET read_outcome = 'deferred' WHERE source = ? AND consumer = 'tokens'",
                 str(path))
    path.unlink()
    rc, out = check(capsys, "--task", "task-off")
    assert rc == 1 and not out["conserved"], out
    assert out["deleted_sources"] == []


def test_check_tokens_deleted_loss_skips_re_read_copies(world, capsys):
    key = open_task("a", "task-cp", 0)
    put("sessions", {"session_id": "b", "task_origin": key[0], "task_id": key[1], "task_epoch": key[2]})
    gone = world.transcript("a", [usage(5, "m1", "a", inp=10)])
    kept = world.transcript("b", [usage(5, "m1", "a", inp=10), user(6, "b"), usage(7, "m2", "b", inp=7)])
    tokens.collect()
    gone.unlink()
    rc, out = check(capsys, "--task", "task-cp")
    assert rc == 0 and out["conserved"], out
    assert out["expected"]["input_tokens"] == out["actual"]["input_tokens"] == 17
    assert out["deleted_sources"] == [{"session": "a", "sources": [str(gone)], "rows": 0, "input_tokens": 0,
                                       "cache_write_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}]


def _present_sibling_regressed(world) -> tuple:
    """A session whose subagent transcript's committed byte_offset regressed to zero: its rows
    fall outside the winners, so the comparison stays strict for them."""
    open_task("s", "task-sib", 0)
    own = world.transcript("s", [usage(1, "m1", "s", inp=7, out=3)])
    sub = subagent(world, "s", "part", [usage(2, "m2", "s", inp=6, out=2)])
    tokens.collect()
    write_record("UPDATE import_offsets SET byte_offset = 0 WHERE source = ? AND consumer = 'tokens'", str(sub))
    return own, sub


def test_check_tokens_deleted_loss_stays_strict_for_a_present_sibling(world, capsys):
    own, _ = _present_sibling_regressed(world)
    own.unlink()
    rc, out = check(capsys, "--task", "task-sib")
    assert rc == 1 and not out["conserved"], out
    assert [loss["session"] for loss in out["deleted_sources"]] == ["s"]
    assert out["deleted_sources"][0]["sources"] == [str(own)]
    assert out["deleted_sources"][0]["rows"] == 1 and out["deleted_sources"][0]["input_tokens"] == 7
    assert (out["expected"]["input_tokens"], out["actual"]["input_tokens"]) == (7, 13)


def test_check_tokens_present_sibling_regression_stays_strict_without_deletion(world, capsys):
    _present_sibling_regressed(world)
    rc, out = check(capsys, "--task", "task-sib")
    assert rc == 1 and not out["conserved"], out
    assert out["deleted_sources"] == []


def test_check_tokens_deleted_sources_listed_with_paths_sorted(world, capsys):
    open_task("s", "task-sorted", 0)
    zeta = subagent(world, "s", "zeta", [usage(1, "m2", "s", inp=4)])
    alpha = subagent(world, "s", "alpha", [usage(1, "m1", "s", inp=3)])
    tokens.collect()
    zeta.unlink()
    alpha.unlink()
    rc, out = check(capsys, "--task", "task-sorted")
    assert rc == 0 and out["conserved"], out
    loss = out["deleted_sources"][0]
    assert loss["session"] == "s" and loss["sources"] == [str(alpha), str(zeta)]
    assert (loss["rows"], loss["input_tokens"]) == (2, 7)
