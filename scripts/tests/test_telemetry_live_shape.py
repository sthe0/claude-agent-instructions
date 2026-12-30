"""The record against the shapes live sources really have: times in every spelling a ledger writes
(and none at all), the two spellings of an act key, the session a report run is charged to, the
judge ledger's token usage, and an import that reads a frozen snapshot of the sources instead of
the growing live files. Every record and source here is the isolated one of the test."""
from __future__ import annotations

import builtins
import io
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agentctl import advisor
from lib import config_root, host_llm, judge_ledger
from lib.telemetry import importer, live, recorder, report, snapshot, store, sync, tokens
from telemetry_import_support import at, line, pin_prune_config, world  # noqa: F401  (world is a fixture)
from telemetry_live_support import events, query, spool_events, start
from test_core_version_report import S, appeared, event as cv_event, put, task, trigger, view
from test_core_version_report import event as record_event
from test_telemetry_tokens import check as check_tokens, judge_event, ledger_call, open_task, usage, write_record

EPOCH_2026 = 1767225600
CLI_WAIT_S = 300


def open_test_record():
    """The record with a deadline a loaded machine meets; open_record's 0.25 s default fails open to None."""
    conn = store.open_record(30)
    assert conn is not None, "the test record did not open within 30 s"
    return conn


@pytest.fixture(autouse=True)
def no_fixture_causes(monkeypatch, tmp_path):
    from lib.telemetry import align
    monkeypatch.setattr(align, "FIXTURES", tmp_path / "no-fixtures")


@pytest.fixture(autouse=True)
def recording_on_in_the_isolated_record(monkeypatch):
    """The report rows and the command rows of an interrupted verb exist only while recording
    is on: the profile's switch (kept off) must not reach a test of the isolated record, nor
    the CLI a test spawns, which inherits this environment."""
    monkeypatch.delenv(live.SWITCH_ENV, raising=False)


def untimed(session, kind="command", source_key="cli:plan", provenance="imported") -> None:
    put("events", {"event_id": f"{session}-{kind}-{source_key}-untimed", "session_id": session, "kind": kind,
                   "source_key": source_key, "provenance": provenance, "time": "", "fields": "{}"})


def gate_times() -> list:
    return [r[0] for r in query("SELECT time FROM events WHERE kind = 'gate' ORDER BY time")]


# --- times: every live spelling, and none --------------------------------------------------------

def test_importer_reads_live_ts_shapes(world):
    assert importer.moment_ms(EPOCH_2026 * 1000 + 123) == EPOCH_2026 * 1000 + 123
    assert importer.moment_ms(str(EPOCH_2026 * 1000 + 5)) == EPOCH_2026 * 1000 + 5
    assert importer.moment_ms(EPOCH_2026 + 1.5) == EPOCH_2026 * 1000 + 1500
    assert importer.moment_ms(at(2)) == EPOCH_2026 * 1000 + 2000
    assert importer.moment_ms("") is None and importer.moment_ms(None) is None
    world.add(world.gate, {"ts": EPOCH_2026 * 1000 + 123, "session": "R", "gate": "plan", "passed": True},
              {"at": str(EPOCH_2026 + 1), "session": "R", "gate": "plan", "passed": True},
              {"timestamp": at(2), "session": "R", "gate": "plan", "passed": True})
    world.run()
    assert gate_times() == ["2026-01-01T00:00:00.123+00:00", "2026-01-01T00:00:01.000+00:00",
                            "2026-01-01T00:00:02.000+00:00"]


def test_import_fills_empty_time_of_stored_row_once_ts_is_readable(world, monkeypatch):
    world.add(world.gate, {"ts": EPOCH_2026 * 1000 + 7, "session": "R", "gate": "plan", "passed": True})
    with monkeypatch.context() as old_reader:
        old_reader.setattr(importer, "moment_ms", lambda value: None)
        assert world.run()["rows_added"] == 1
    assert gate_times() == [""]
    write_record("DELETE FROM import_offsets WHERE source = ?", str(world.gate))
    assert world.run()["rows_added"] == 0
    assert gate_times() == ["2026-01-01T00:00:00.007+00:00"]
    stored = json.loads(query("SELECT fields FROM events WHERE kind = 'gate'")[0][0])
    assert stored.get("time", "2026-01-01T00:00:00.007+00:00") == "2026-01-01T00:00:00.007+00:00"


def test_sync_run_tolerates_imported_rows_with_empty_time(world, monkeypatch):
    world.live_event("S", "command", "cli:plan")
    world.replay("S")
    untimed("S")
    monkeypatch.setattr(sync, "is_eligible", lambda stem, begun: True)
    result = sync.run()
    assert result[sync.NO_TIME_ROWS] >= 1


def test_latency_marks_skip_rows_with_empty_time(world):
    record_event("S", "command", 10, source_key="cli:plan")
    record_event("S", "command", 20, source_key="cli:plan")
    untimed("S")
    skipped = {}
    conn = open_test_record()
    try:
        end, first, commit = sync.latency_marks(conn, "S", skipped)
    finally:
        conn.close()
    assert end == datetime.fromisoformat(at(20).replace("Z", "+00:00")) + timedelta(seconds=sync.LIVE_TTL_S)
    assert first is None and commit is None
    assert skipped[sync.NO_TIME_ROWS] == 1


def test_check_latency_counts_empty_time_rows(world):
    record_event("S", "command", 10, source_key="cli:plan")
    untimed("S")
    untimed("S", source_key="cli:approve")
    conn = open_test_record()
    try:
        result = report.check_latency(conn, 600, at(0), datetime(2026, 1, 2, tzinfo=timezone.utc))
    finally:
        conn.close()
    assert result[sync.NO_TIME_ROWS] == 2


def test_report_shows_no_ts_rows_beside_shares():
    task("t1")
    untimed("s-t1")
    untimed("s-t1", source_key="cli:approve")
    payload = view()[1]
    assert payload[sync.NO_TIME_ROWS] == 2 and "heads" in payload


# --- the session a report run is charged to ------------------------------------------------------

def report_rows(session) -> list:
    return [r for r in spool_events(session) if r["kind"] == "report"]


def test_report_usage_follows_session_env(monkeypatch):
    task("t1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "S-env")
    view()
    assert [r["fields"]["session"] for r in report_rows("S-env")] == ["S-env"]
    assert report_rows("s-t1") == [] and report_rows(report.REPORT_SOURCE) == []


def test_report_usage_reaches_task_session_without_session_env(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    task("t1")
    view("--task", "t1")
    assert [r["fields"]["view"] for r in report_rows("s-t1")] == ["core-version"]
    assert report_rows(report.REPORT_SOURCE) == []
    assert [e["kind"] for e in events("s-t1", "report")] == ["report"], "the run's own row is replayed"


def test_report_usage_without_session_or_task_stays_under_report_source_and_is_counted(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    task("t1")
    view()
    view()
    rows = report_rows(report.REPORT_SOURCE)
    assert len(rows) == 2 and {r["fields"]["session"] for r in rows} == {report.REPORT_SOURCE}
    assert report_rows("s-t1") == []


# --- one act-key spelling ------------------------------------------------------------------------

def test_act_key_normalization_is_one_function_used_by_recorder_importer_report(world, monkeypatch):
    assert live.act_key("record_result") == "cli:record-result" == live.act_key("record-result")
    assert live.normalized_source_key("cli:record_result") == "cli:record-result"
    assert live.normalized_source_key("gate:effort_fire") == "gate:effort_fire"
    real = live.act_key
    monkeypatch.setattr(live, "act_key", lambda verb: real(verb) + "#one-function")

    start(world.tmp / "engine-root", "S1", "task-a")
    assert store.replay("S1")["drained"]
    assert "cli:start#one-function" in {e["source_key"] for e in events("S1", "command")}, "recorder"

    world.state("H", [{"ts": at(1), "event": "start"}, {"ts": at(2), "event": "record_result"}])
    world.run()
    assert {e["source_key"] for e in events("H", "command")} == {"cli:start#one-function",
                                                                 "cli:record-result#one-function"}, "importer"

    assert "cli:record-result#one-function" in report.agentctl_command_keys(), "report"
    acts = report._engine_acts(["H"], frozenset({"cli:record-result#one-function"}))
    assert [a[1] for a in acts] == ["cli:record-result#one-function"], "report history"


def acts_task(world, history, live_keys) -> None:
    key = task("t1")
    world.state("s-t1", history, task="t1")
    for seconds, source_key in live_keys:
        record_event(f"s-{key[1]}", "command", seconds, {"duration_s": 1.0}, source_key)


def test_check_events_matches_hyphen_and_underscore_act_keys(world):
    acts_task(world, [{"event": "record_result", "ts": at(10)}, {"event": "record-result", "ts": at(20)}],
              [(10.5, "cli:record-result"), (20.5, "cli:record-result")])
    conn = open_test_record()
    try:
        result = report.check_events(conn, "t1", command_keys=frozenset({"cli:record-result"}))
    finally:
        conn.close()
    assert result["matched"] == 2 and result["missing"] == [] and result["ok"]


_ALONE_KEYS = frozenset({"cli:record-result", "cli:dispatch", "cli:verify-final"})


def test_check_events_reads_a_partial_start_a_refusal_and_a_run_as_acts_of_their_commands(world):
    """A recording attempt no result completes, a dispatch refused before its child ran and a run
    of the final verification are the only entry their command left: each is one act, and the entry
    a completed or a run command wrote before it is not a second one."""
    acts_task(world, [
        {"event": "record_result_attempt", "stage": 3, "attempt": 1, "status": "passed", "ts": at(10)},
        {"event": "record_result_attempt", "stage": 3, "attempt": 2, "status": "passed", "ts": at(20)},
        {"event": "record_result", "stage": 3, "status": "passed", "ts": at(20)},
        {"event": "dispatch", "stage": 4, "returncode": 3, "ts": at(30)},
        {"event": "dispatch_refused", "stage": 4, "reason": "recursion-cap", "ts": at(30)},
        {"event": "dispatch_refused", "stage": 5, "reason": "grant-widening", "ts": at(40)},
        {"event": "verify_final_run", "outcome": "failed", "ts": at(50)}],
        [(10.5, "cli:record-result"), (20.5, "cli:record-result"), (30.5, "cli:dispatch"), (40.5, "cli:dispatch"),
         (50.5, "cli:verify-final")])
    conn = open_test_record()
    try:
        result = report.check_events(conn, "t1", command_keys=_ALONE_KEYS)
    finally:
        conn.close()
    assert result["matched"] == 5 and result["missing"] == [] and result["ok"]


def test_check_events_fails_on_a_partial_start_whose_live_row_is_not_there(world):
    """The first attempt of one stage was blocked and left no result: no later result of that stage
    holds it, and with no live row of its own it is a loss the check names."""
    acts_task(world, [
        {"event": "record_result_attempt", "stage": 3, "attempt": 1, "status": "passed", "ts": at(10)},
        {"event": "record_result_attempt", "stage": 3, "attempt": 2, "status": "passed", "ts": at(20)},
        {"event": "record_result", "stage": 3, "status": "passed", "ts": at(20)}],
        [(20.5, "cli:record-result")])
    conn = open_test_record()
    try:
        result = report.check_events(conn, "t1", command_keys=_ALONE_KEYS)
    finally:
        conn.close()
    assert result["matched"] == 1 and [act["act"] for act in result["missing"]] == ["cli:record-result"]
    assert not result["ok"]


def test_stored_rows_of_either_spelling_read_without_rebuild(world):
    acts_task(world, [{"event": "record_result", "ts": at(10)}, {"event": "record-result", "ts": at(20)}],
              [(10.5, "cli:record_result"), (20.5, "cli:record-result")])
    before = {r[0] for r in query("SELECT source_key FROM events WHERE kind = 'command'")}
    conn = open_test_record()
    try:
        result = report.check_events(conn, "t1", command_keys=frozenset({"cli:record-result"}))
    finally:
        conn.close()
    assert result["matched"] == 2 and result["missing"] == []
    assert {r[0] for r in query("SELECT source_key FROM events WHERE kind = 'command'")} == before


# --- a live drive row covers the step acts of its window ------------------------------------------

def test_check_events_skips_acts_covered_by_a_drive_row(world):
    acts_task(world,
              [{"event": "partition", "ts": at(10)},
               {"event": "partition", "ts": at(11.5)}],
              [(12.0, "cli:drive")])
    conn = open_test_record()
    try:
        result = report.check_events(conn, "t1", command_keys=frozenset({"cli:partition"}))
    finally:
        conn.close()
    assert [a["time_ms"] for a in result["missing"]] == [(EPOCH_2026 + 10) * 1000], \
        "the act inside the drive row's window is that drive's step, not a separate act; the act outside every window remains one"
    assert [a["time_ms"] for a in result["covered"]] == [(EPOCH_2026 + 11.5) * 1000], \
        "the covered act is reported under covered, not silently dropped"


# --- a containing live command row covers the acts it absorbed -----------------------------------

def _containing_task(world, task_id, history, live_rows, gate_lines=()):
    """A task with the given engine history, live command rows (seconds, key, duration_s) and
    gate-log lines; returns check_events' report for it."""
    task(task_id)
    world.state(f"s-{task_id}", history, task=task_id)
    for seconds, source_key, duration in live_rows:
        record_event(f"s-{task_id}", "command", seconds, {"duration_s": duration}, source_key)
    for gate_obj in gate_lines:
        world.add(world.gate, gate_obj)
    conn = open_test_record()
    try:
        return report.check_events(conn, task_id)
    finally:
        conn.close()


def test_check_events_covers_an_act_inside_a_containing_command_row(world):
    result = _containing_task(world, "tc1", [{"event": "normalize", "ts": at(10.5)}],
                              [(12.0, "cli:replan", 3.0)])
    assert result["missing"] == [] and result["ok"], \
        "a history act a containing replan row already performed is not a loss"
    assert [(a["act"], a["time_ms"]) for a in result["covered"]] == \
        [("cli:normalize", (EPOCH_2026 + 10.5) * 1000)], "the absorbed act is reported under covered"

    result = _containing_task(world, "tc2", [{"event": "normalize", "ts": at(30)}],
                              [(12.0, "cli:replan", 3.0)])
    assert [(a["act"], a["time_ms"]) for a in result["missing"]] == \
        [("cli:normalize", (EPOCH_2026 + 30) * 1000)] and result["covered"] == [], \
        "an act outside every covering window still fails the check"

    result = _containing_task(world, "tc3", [{"event": "normalize", "ts": at(10.5)}],
                              [(12.0, "cli:replan", 3.0), (11.0, "cli:normalize", 0.5)])
    assert result["matched"] == 1 and result["covered"] == [] and result["missing"] == [], \
        "an act inside another command's window whose own row exists still matches that own row"

    result = _containing_task(world, "tc4", [], [(12.0, "cli:replan", 3.0)],
                              gate_lines=[{"ts": at(10.5), "session": "s-tc4",
                                           "gate": "plan_review", "passed": True}])
    assert [(a["act"], a["time_ms"]) for a in result["missing"]] == \
        [("gate:plan_review", (EPOCH_2026 + 10.5) * 1000)] and result["covered"] == [], \
        "a gate act unmatched inside a command window is never covered, so a lost gate row still fails"


# --- judge usage ---------------------------------------------------------------------------------

ENVELOPE = {"type": "result", "result": "VERDICT: pass", "total_cost_usd": 0.01,
            "usage": {"input_tokens": 11, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 5,
                      "output_tokens": 7, "service_tier": "standard"}}


def run_judge(monkeypatch, argv, stdout):
    monkeypatch.delenv("AGENTCTL_LIVE_JUDGES", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=stdout, stderr=""))
    return advisor.subprocess_runner(argv, timeout=5)


def last_call(world) -> dict:
    lines = [json.loads(raw) for raw in world.judge.read_text(encoding="utf-8").splitlines()]
    return [obj for obj in lines if obj.get("kind") == "call"][-1]


def structured_argv() -> list:
    return host_llm.build_launch_argv(host_llm.HOST_CLAUDE, "sonnet", structured_output=True)


def test_judge_ledger_call_records_usage_from_response(world, monkeypatch):
    run_judge(monkeypatch, structured_argv(), json.dumps(ENVELOPE))
    call = last_call(world)
    assert call["usage"] == {"input_tokens": 11, "cache_creation_input_tokens": 3, "cache_read_input_tokens": 5,
                             "output_tokens": 7}
    assert call["usage_schema"] == judge_ledger.USAGE_SCHEMA and not call.get("usage_reason")
    tokens.collect()
    assert query("SELECT input_tokens, output_tokens, has_usage FROM judge_usage")[0][:] == (11, 7, 1)


def test_judge_callers_receive_unchanged_response_text(world, monkeypatch):
    assert run_judge(monkeypatch, structured_argv(), json.dumps(ENVELOPE)).stdout == "VERDICT: pass"
    plain = run_judge(monkeypatch, ["claude", "-p", "--model", "sonnet"], "VERDICT: pass\n")
    assert plain.stdout == "VERDICT: pass\n"
    assert last_call(world)["usage_reason"] == host_llm.USAGE_NOT_REQUESTED and not last_call(world).get("usage")
    garbled = run_judge(monkeypatch, structured_argv(), "not json")
    assert garbled.stdout == "not json" and last_call(world)["usage_reason"] == "unparsed"


def judge_line(world, seconds, **extra) -> None:
    world.add(world.judge, {"kind": "call", "judge": "j", "source": "s", "ts": at(seconds), "timed_out": False, **extra})


def test_check_tokens_lists_judge_rows_without_usage_separately(world, capsys):
    open_task("s", "task-j", 0)
    judge_event("s", 2, "j", ledger_call(world, "s", 2, "j"))
    judge_line(world, 3, usage_schema=1, usage_reason="timed_out")
    world.transcript("s", [usage(4, "m1", "s")])
    tokens.collect()
    rc, out = check_tokens(capsys, "--imported-coverage")
    assert rc == 0, out
    assert out["judge"]["without_usage_before_schema"] == 1
    assert out["judge"]["without_usage_by_reason"] == {"timed_out": 1} and out["judge"]["failures"] == []
    rc, out = check_tokens(capsys, "--task", "task-j")
    assert rc == 0 and out["gaps"]["judge_rows_without_usage"] == 2


def test_check_tokens_fails_post_change_judge_line_without_usage(world, capsys):
    judge_line(world, 1, usage_schema=1, usage=None, usage_reason=None)
    tokens.collect()
    rc, out = check_tokens(capsys, "--imported-coverage")
    assert rc == 1 and [f["reason"] for f in out["judge"]["failures"]] == ["judge_line_without_usage"]


def test_check_tokens_fails_judge_call_without_ledger_line(world, capsys):
    open_task("s", "task-j", 0)
    missing = judge_event("s", 5, "j", "no-such-ledger-row")
    world.transcript("s", [usage(6, "m1", "s")])
    tokens.collect()
    rc, out = check_tokens(capsys, "--task", "task-j")
    assert rc == 1 and [g["event_id"] for g in out["gaps"]["missing_judge_call"]] == [missing]


def test_check_tokens_fails_judge_line_with_usage_but_no_row(world, capsys):
    judge_line(world, 1, usage_schema=1, usage={"input_tokens": 4, "output_tokens": 1})
    tokens.collect()
    assert check_tokens(capsys, "--imported-coverage")[0] == 0
    write_record("DELETE FROM judge_usage")
    rc, out = check_tokens(capsys, "--imported-coverage")
    assert rc == 1 and [f["reason"] for f in out["judge"]["failures"]] == ["judge_line_without_row"]


# --- import from a frozen snapshot ---------------------------------------------------------------

def sources(world) -> dict:
    gate = world.add(world.gate, world.gate_line("R", seconds=1), world.gate_line("R", "exec", seconds=2))
    world.add(world.judge, {"ts": at(3), "kind": "call", "source": "R", "judge": "j", "duration": 1.0})
    state = world.state("R", [{"ts": at(1), "event": "start"}, {"ts": at(4), "event": "plan"}])
    transcript = world.transcript("T", [usage(5, "m1", "T"), usage(6, "m2", "T")])
    return {"gate": gate, "state": state, "transcript": transcript}


def take(world) -> Path:
    out = world.tmp / "snap"
    snapshot.take(out)
    return out


def manifest(out: Path) -> list:
    return json.loads((out / snapshot.MANIFEST).read_text(encoding="utf-8"))["files"]


def test_snapshot_cuts_append_only_sources_at_their_size(world, monkeypatch):
    sources(world)
    before = world.gate.read_bytes()
    real = snapshot.shutil.disk_usage

    def grow_then_measure(path):
        world.add(world.gate, world.gate_line("R", "late", seconds=9))
        return real(path)
    monkeypatch.setattr(snapshot.shutil, "disk_usage", grow_then_measure)
    out = take(world)
    entry = next(f for f in manifest(out) if f["live"] == str(world.gate))
    assert entry["size"] == len(before) and (out / entry["copy"]).read_bytes() == before
    assert world.gate.read_bytes() != before


def test_snapshot_manifest_maps_each_file_to_its_live_path(world):
    made = sources(world)
    out = take(world)
    files = {f["live"]: f for f in manifest(out)}
    for kind, path in (("ledger", world.gate), ("ledger", world.judge), ("state", made["state"]),
                       ("transcript", made["transcript"])):
        assert files[str(path)]["kind"] == kind
        assert (out / files[str(path)]["copy"]).read_bytes() == Path(path).read_bytes()
    assert all(not Path(f["copy"]).is_absolute() for f in files.values())


def test_import_from_snapshot_reads_no_live_source(world, monkeypatch):
    sources(world)
    out = take(world)
    live_paths = {f["live"] for f in manifest(out)}
    opened = []
    real_open, real_io_open = builtins.open, io.open

    def guard(real):
        def wrapper(path, *args, **kwargs):
            opened.append(str(path))
            return real(path, *args, **kwargs)
        return wrapper
    monkeypatch.setattr(builtins, "open", guard(real_open))
    monkeypatch.setattr(io, "open", guard(real_io_open))
    report_ = world.run(include_transcripts=True, sources=out)
    monkeypatch.undo()
    assert report_["rows_added"] > 0
    assert sorted(set(opened) & live_paths) == []
    assert any(p.startswith(str(out)) for p in opened)


def test_second_import_of_one_snapshot_adds_no_row_after_sources_grow(world):
    made = sources(world)
    out = take(world)
    assert world.run(include_transcripts=True, sources=out)["rows_added"] > 0
    world.add(world.gate, world.gate_line("R", "late", seconds=9))
    world.add(made["transcript"], usage(10, "m3", "T"))
    assert world.run(include_transcripts=True, sources=out)["rows_added"] == 0


def test_import_run_event_not_in_second_run(world):
    sources(world)
    out = take(world)
    first = world.run(include_transcripts=True, sources=out)
    second = world.run(include_transcripts=True, sources=out)
    assert first["rows_added"] > 0 and second["rows_added"] == 0
    runs = [r[0] for r in query("SELECT json_extract(fields, '$.rows_added') FROM events WHERE kind = 'import.run' "
                                "ORDER BY time, event_id")]
    assert runs == [first["rows_added"], 0]


def test_snapshot_import_after_live_import_of_same_bytes_adds_no_row(world):
    sources(world)
    assert world.run(include_transcripts=True)["rows_added"] > 0
    out = take(world)
    assert world.run(include_transcripts=True, sources=out)["rows_added"] == 0


def test_snapshot_rows_carry_live_path_backreferences(world):
    sources(world)
    out = take(world)
    world.run(include_transcripts=True, sources=out)
    paths = {r[0] for r in query("SELECT json_extract(fields, '$.backref.path') FROM events "
                                 "WHERE provenance = 'imported' AND json_extract(fields, '$.backref.path') IS NOT NULL")}
    assert paths and paths <= {str(world.gate), str(world.judge), str(world.decision)}
    assert not [p for p in paths if p.startswith(str(out))]


def counter_values(obj, name: str) -> list:
    if isinstance(obj, dict):
        return [v for k, v in obj.items() if k == name] + [x for v in obj.values() for x in counter_values(v, name)]
    if isinstance(obj, list):
        return [x for v in obj for x in counter_values(v, name)]
    return []


def test_snapshot_cut_shorter_than_offset_is_not_truncation(world):
    sources(world)
    out = take(world)
    world.add(world.gate, world.gate_line("R", "late", seconds=9))
    assert world.run(include_transcripts=True)["rows_added"] > 0
    result = world.run(include_transcripts=True, sources=out)
    assert result["rows_added"] == 0
    assert sum(counter_values(result, "truncated_bytes")) == 0 and sum(counter_values(result, "rereads")) == 0


def test_import_sources_reads_no_live_spool(world, monkeypatch):
    sources(world)
    out = take(world)
    touched = []
    monkeypatch.setattr(importer, "_replay_ended_spools", lambda *a, **k: touched.append("replay"))
    monkeypatch.setattr(live, "spool_or_end_marker_exists", lambda session: touched.append(session) or False)
    world.run(include_transcripts=True, sources=out)
    assert touched == []
    world.run(include_transcripts=True)
    assert "replay" in touched


def test_snapshot_take_fails_on_oserror(world, monkeypatch, tmp_path):
    import telemetry as telemetry_cli
    sources(world)
    real = snapshot._copy_prefix

    def fail_gate(source, target, size):
        if Path(source) == world.gate:
            raise OSError("unreadable")
        return real(source, target, size)
    monkeypatch.setattr(snapshot, "_copy_prefix", fail_gate)
    result = snapshot.take(tmp_path / "snap-a")
    assert [s["live"] for s in result["skipped"]] == [str(world.gate)]
    assert telemetry_cli.main(["snapshot-sources", "--out", str(tmp_path / "snap-b")]) == 1


@pytest.mark.parametrize("which, where", [("gate", "at_a_line_end"), ("gate", "inside_a_line"),
                                          ("state", "inside_a_line")])
def test_snapshot_source_cut_between_measure_and_copy_is_skipped(world, monkeypatch, tmp_path, capsys, which,
                                                                  where):
    """A source cut between its measure and its copy ends the copy early — after a whole line or
    inside one — and it then holds less than was measured, so it is no copy of the measured
    source. It is skipped with the cause and never listed: the whole lines lost at a line end
    import cleanly and would otherwise pass for every row of the source. An engine state file is
    copied under the same rule as a ledger, although it is one line."""
    import telemetry as telemetry_cli
    made = sources(world)
    source = world.gate if which == "gate" else made["state"]
    whole = source.read_bytes()
    lines = whole.splitlines(keepends=True)
    cut = len(lines[0]) if where == "at_a_line_end" else (
        len(whole) // 2 if len(lines) == 1 else len(lines[0]) + len(lines[1]) // 2)
    real = snapshot.shutil.disk_usage

    def measure_then_cut(path):
        with open(source, "r+b") as handle:
            handle.truncate(cut)
        return real(path)
    monkeypatch.setattr(snapshot.shutil, "disk_usage", measure_then_cut)
    out = tmp_path / "snap"
    assert telemetry_cli.main(["snapshot-sources", "--out", str(out)]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert source.stat().st_size == cut
    assert str(source) not in {f["live"] for f in manifest(out)}
    assert [s["live"] for s in printed["skipped"]] == [str(source)]
    assert f"short copy: {cut} of {len(whole)} bytes" in printed["skipped"][0]["error"]
    assert all(path.read_bytes() != source.read_bytes() for path in (out / "files").iterdir())


def landing_at(world, moment: datetime) -> Path:
    path = world.tmp / "landed.json"
    path.write_text(json.dumps({"landed_at": moment.isoformat()}), encoding="utf-8")
    return path


def test_snapshot_since_landing_takes_only_sources_written_after(world):
    import telemetry as telemetry_cli
    made = sources(world)
    landed = datetime.now(timezone.utc) - timedelta(hours=1)
    old = (landed - timedelta(hours=1)).timestamp()
    for path in (world.judge, made["state"]):
        os.utime(path, (old, old))
    out = world.tmp / "since"
    args = ["snapshot-sources", "--out", str(out), "--since-landing", str(landing_at(world, landed))]
    assert telemetry_cli.main(args) == 0
    files = {f["live"]: f for f in manifest(out)}
    assert str(world.gate) in files and str(made["transcript"]) in files
    assert str(world.judge) not in files and str(made["state"]) not in files
    assert files[str(world.gate)]["size"] == world.gate.stat().st_size


def test_snapshot_check_space_refuses_before_copy(world, monkeypatch, capsys):
    import telemetry as telemetry_cli
    sources(world)
    open_test_record().close()
    cut = sum(path.stat().st_size for _, path in snapshot._sources() if path.exists())
    need = cut + 2 * config_root.telemetry_db().stat().st_size
    copies = []
    monkeypatch.setattr(snapshot, "_copy_prefix", lambda *a: copies.append(a))
    monkeypatch.setattr(snapshot.shutil, "copyfile", lambda *a: copies.append(a))
    monkeypatch.setattr(snapshot.shutil, "disk_usage", lambda path: snapshot.shutil._ntuple_diskusage(
        need * 4, need * 3 + 1, need - 1))
    out = world.tmp / "nospace"
    assert telemetry_cli.main(["snapshot-sources", "--out", str(out), "--check-space"]) == 4
    printed = json.loads(capsys.readouterr().out)
    assert printed == {"reason": "insufficient_space", "free": need - 1, "needed": need}
    assert copies == [] and not out.exists()


# --- check-reconcile: a scratch import of a snapshot against the live record ----------------------

def scratch_import(world, monkeypatch, out: Path) -> Path:
    live_db, live_spool = os.environ["AGENTCTL_TELEMETRY_DB"], os.environ["AGENTCTL_TELEMETRY_SPOOL"]
    scratch = world.tmp / "scratch" / "r.sqlite"
    scratch.parent.mkdir(exist_ok=True)
    monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", str(scratch))
    monkeypatch.setenv("AGENTCTL_TELEMETRY_SPOOL", str(scratch.parent / "spool"))
    try:
        assert world.run(replay_all_spools=True, sources=out)["rows_added"] > 0
    finally:
        monkeypatch.setenv("AGENTCTL_TELEMETRY_DB", live_db)
        monkeypatch.setenv("AGENTCTL_TELEMETRY_SPOOL", live_spool)
    return scratch


def mutate(db: Path, sql: str, *args) -> int:
    import sqlite3
    conn = sqlite3.connect(str(db))
    try:
        with conn:
            return conn.execute(sql, args).rowcount
    finally:
        conn.close()


WIDE_RETENTION_DAYS = 10000  # the horizon falls before every fixture time, so nothing is pruned


def reconcile_run(scratch: Path, out: Path, days=None) -> "tuple[int, dict]":
    from lib.telemetry import reconcile
    return reconcile.check(scratch, out, retention_days=days)


def imported_live(world, monkeypatch) -> "tuple[dict, Path, Path]":
    made = sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    out = take(world)
    return made, out, scratch_import(world, monkeypatch, out)


def test_check_reconcile_passes_on_matching_record(world, monkeypatch, capsys):
    import telemetry as telemetry_cli
    _, out, scratch = imported_live(world, monkeypatch)
    code, result = reconcile_run(scratch, out)
    assert code == 0 and result["reconciled"], result
    assert all(result["kinds"][kind]["checked"] > 0 for kind in ("ledger", "state", "transcript"))
    assert result["offset_free_kinds"] == []
    assert telemetry_cli.main(["check-reconcile", "--scratch", str(scratch), "--sources", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["offset_free_kinds"] == []


@pytest.mark.parametrize("where", ["kind = 'gate'", "kind = 'command' AND session_id = 'R'"],
                         ids=["ledger", "engine-state-of-session-with-other-rows"])
def test_check_reconcile_fails_on_missing_live_row(world, monkeypatch, tmp_path, where):
    pin_prune_config(monkeypatch, tmp_path, None)  # no per-kind entry: --retention-days moves every kind
    _, out, scratch = imported_live(world, monkeypatch)
    assert world.count("events", "session_id = 'R' AND kind <> 'command'") > 0
    deleted = mutate(config_root.telemetry_db(), f"DELETE FROM events WHERE event_id = "
                                                 f"(SELECT event_id FROM events WHERE {where} LIMIT 1)")
    assert deleted == 1
    code, result = reconcile_run(scratch, out, days=WIDE_RETENTION_DAYS)
    assert code == 1 and not result["reconciled"]
    assert sum(k["missing"] for k in result["kinds"].values()) == 1


def test_check_reconcile_fails_on_source_kind_with_zero_checked_rows(world, monkeypatch):
    sources(world)
    open_test_record().close()
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    code, result = reconcile_run(scratch, out)
    assert code == 1
    assert "ledger" in result["unchecked_kinds"] and result["kinds"]["ledger"]["checked"] == 0
    assert result["kinds"]["ledger"]["counted"]["beyond_live_offset"] > 0


def test_check_reconcile_counts_live_rows_missing_from_scratch(world, monkeypatch):
    _, out, scratch = imported_live(world, monkeypatch)
    assert mutate(scratch, "DELETE FROM events WHERE event_id = "
                           "(SELECT event_id FROM events WHERE kind = 'gate' LIMIT 1)") == 1
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["kinds"]["ledger"]["counted"]["live_not_in_scratch"] == 1


def test_check_reconcile_counts_retention_pruned_rows(world, monkeypatch, tmp_path):
    """A below-offset row the live record pruned is maintenance, not loss — judged by its own
    kind's horizon, not the default one: the deleted gate row is 30 days back, older than its
    kind's 14-day window yet younger than the default 70-day window, so the per-kind carve-out
    counts it retention_pruned and the run exits 0; a flat default-only carve-out leaves the same
    row missing (the check_reconcile_kind_lookup_dropped mutant pins exactly that flat behaviour)."""
    pin_prune_config(monkeypatch, tmp_path, "gate=14, decision=14")
    sources(world)
    thirty_days_ago = datetime.now(timezone.utc) - timedelta(days=30)
    world.add(world.gate, {"ts": int(thirty_days_ago.timestamp() * 1000), "session": "R",
                           "gate": "plan", "passed": True})
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    deleted = mutate(config_root.telemetry_db(), "DELETE FROM events WHERE event_id = "
                                                 "(SELECT event_id FROM events WHERE kind = 'gate' "
                                                 "ORDER BY time DESC LIMIT 1)")
    assert deleted == 1
    code, result = reconcile_run(scratch, out)
    assert code == 0 and result["reconciled"], result
    assert result["kinds"]["ledger"]["counted"]["retention_pruned"] == 1
    assert result["kinds"]["ledger"]["missing"] == 0
    assert result["retention_horizon"] and result["retention_kind_days"] == {"gate": 14, "decision": 14}


def test_check_reconcile_still_fails_missing_row_after_horizon(world, monkeypatch, tmp_path):
    pin_prune_config(monkeypatch, tmp_path, "gate=14, decision=14")
    sources(world)
    recent = datetime.now(timezone.utc) - timedelta(minutes=5)
    world.add(world.gate, {"ts": int(recent.timestamp() * 1000), "session": "R",
                           "gate": "plan", "passed": True})
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    deleted = mutate(config_root.telemetry_db(), "DELETE FROM events WHERE event_id = "
                                                 "(SELECT event_id FROM events WHERE kind = 'gate' "
                                                 "ORDER BY time DESC LIMIT 1)")
    assert deleted == 1
    code, result = reconcile_run(scratch, out)
    assert code == 1 and not result["reconciled"], result
    ledger = result["kinds"]["ledger"]
    assert ledger["missing"] == 1 and ledger["counted"].get("retention_pruned", 0) == 0


def test_check_reconcile_judges_retention_at_the_snapshot_not_at_the_check(world, monkeypatch, tmp_path):
    """The retention carve-out is judged when the sources were measured, not when the check runs.
    The deleted gate row is 14 days and half an hour old: past its kind's 14-day window now, so a
    check that judges by its own clock counts it retention_pruned and passes. The snapshot is timed
    an hour back, when the row was still inside its window, so its absence is a loss. `taken_at`
    serves a manifest written before `started_at` was recorded; a manifest with neither is refused."""
    from lib.telemetry import reconcile
    pin_prune_config(monkeypatch, tmp_path, "gate=14, decision=14")
    sources(world)
    written = datetime.now(timezone.utc) - timedelta(days=14, minutes=30)
    world.add(world.gate, {"ts": int(written.timestamp() * 1000), "session": "R", "gate": "plan", "passed": True})
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    out = take(world)
    path = out / snapshot.MANIFEST
    full = json.loads(path.read_text(encoding="utf-8"))
    an_hour_back = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    scratch = scratch_import(world, monkeypatch, out)
    assert mutate(config_root.telemetry_db(), "DELETE FROM events WHERE event_id = "
                                                 "(SELECT event_id FROM events WHERE kind = 'gate' "
                                                 "ORDER BY time DESC LIMIT 1)") == 1
    for kept in (("started_at", "taken_at"), ("taken_at",)):
        times = {key: an_hour_back for key in kept}
        path.write_text(json.dumps({**{k: v for k, v in full.items() if k not in ("started_at", "taken_at")},
                                    **times}), encoding="utf-8")
        code, result = reconcile_run(scratch, out)
        assert code == 1 and not result["reconciled"], (kept, result)
        assert result["kinds"]["ledger"]["missing"] == 1
        assert result["kinds"]["ledger"]["counted"].get("retention_pruned", 0) == 0
        assert result["retention_now"] == an_hour_back
    path.write_text(json.dumps({k: v for k, v in full.items() if k not in ("started_at", "taken_at")}),
                    encoding="utf-8")
    with pytest.raises(reconcile.ReconcileInputError, match="names no time the snapshot was taken"):
        reconcile_run(scratch, out)


def test_check_reconcile_reports_bytes_appended_after_the_snapshot(world, monkeypatch):
    """Bytes a live source gained after its copy lie past the snapshot: summed as later_bytes and
    read by no comparison of the check."""
    _, out, scratch = imported_live(world, monkeypatch)
    added = world.add(world.gate, world.gate_line("R", "late", seconds=9))
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["later_bytes"] == len(added[0][2])
    assert result["later_unknown"] == []


@pytest.mark.parametrize("how", ["gone", "shorter"])
def test_check_reconcile_names_a_source_gone_or_shorter_than_its_copy(world, monkeypatch, how):
    """A live source that is gone, or now shorter than its copy, has a later size no reading can
    take. It is named in later_unknown and summed as none: zero bytes later is a reading, and this
    is not one."""
    _, out, scratch = imported_live(world, monkeypatch)
    live = world.gate
    if how == "gone":
        live.unlink()
    else:
        live.write_bytes(live.read_bytes()[:10])
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["later_unknown"] == [str(live)], result
    assert result["later_bytes"] == sum(
        Path(path).stat().st_size - entry["size"]
        for path, entry in snapshot.Snapshot(out).files.items() if path != str(live))


def test_check_reconcile_never_prunes_an_empty_time_row(world, monkeypatch):
    sources(world)
    world.add(world.gate, {"session": "R", "gate": "plan", "passed": True})
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    deleted = mutate(config_root.telemetry_db(), "DELETE FROM events WHERE kind = 'gate' AND time = ''")
    assert deleted == 1
    code, result = reconcile_run(scratch, out)
    assert code == 1, result
    assert result["kinds"]["ledger"]["counted"].get("retention_pruned", 0) == 0


def test_check_reconcile_engine_state_superseded_rows_counted(world, monkeypatch):
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    world.state("R", [{"ts": at(1), "event": "start", "note": "rewritten"}, {"ts": at(4), "event": "plan"}])
    world.run(replay_all_spools=True)
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["kinds"]["state"]["counted"]["superseded_engine_state"] == 1


def test_check_reconcile_counts_generation_changed(world, monkeypatch):
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    world.gate.write_bytes(b"")
    world.add(world.gate, world.gate_line("R", "rotated", seconds=7))
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    code, result = reconcile_run(scratch, out)
    assert result["kinds"]["ledger"]["counted"]["generation_changed"] == 1
    assert code == 0, result


def test_check_reconcile_live_session_history_not_required(world, monkeypatch):
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    world.state("L", [{"ts": at(2), "event": "start"}, {"ts": at(3), "event": "plan"}])
    world.live_event("L", "command", "cli:plan")
    assert live.spool_or_end_marker_exists("L")
    assert world.count("events", "session_id = 'L'") == 0
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["kinds"]["state"]["counted"]["live_session_history"] == 2


def test_check_reconcile_state_history_after_last_live_import_counted(world, monkeypatch):
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    later = datetime.now(timezone.utc) + timedelta(minutes=5)
    world.state("N", [{"ts": later.isoformat(), "event": "start"},
                      {"ts": (later + timedelta(seconds=1)).isoformat(), "event": "plan"}])
    assert not live.spool_or_end_marker_exists("N")
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    code, result = reconcile_run(scratch, out)
    assert code == 0, result
    assert result["kinds"]["state"]["counted"]["after_last_live_import"] == 2


RUN_BASE = datetime(2026, 11, 1, tzinfo=timezone.utc)


def run_time(minutes: float) -> str:
    return (RUN_BASE + timedelta(minutes=minutes)).isoformat()


def set_import_runs(runs) -> None:
    """Replace the live record's `import.run` rows by `runs`, each (minutes after RUN_BASE, complete,
    duration_s, origin) where origin "own" is the live record's and None leaves the field out."""
    mutate(config_root.telemetry_db(), "DELETE FROM events WHERE kind = 'import.run'")
    own = store.origin_id()
    for index, (minutes, complete, duration, origin) in enumerate(runs):
        fields = {"complete": complete, "duration_s": duration, "rows_added": 0}
        if origin is not None:
            fields["origin"] = own if origin == "own" else origin
        assert store.insert_rows("events", [{
            "event_id": f"run-{index}", "session_id": importer.SELF_SESSION, "kind": "import.run",
            "source_key": importer.SELF_SOURCE_KEY, "provenance": "live", "time": run_time(minutes),
            "fields": fields}])["inserted"] == 1


def reconcile_state_history_against_runs(world, monkeypatch, runs, entry_minutes, merged=False):
    """Two state-history rows of a session the live record never saw, timed `entry_minutes`, and
    the live record's import runs set to `runs` after the scratch import."""
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    world.state("N", [{"ts": run_time(m), "event": event} for m, event in zip(entry_minutes, ("start", "plan"))])
    out = take(world)
    scratch = scratch_import(world, monkeypatch, out)
    set_import_runs(runs)
    if merged:
        mutate(config_root.telemetry_db(), "INSERT INTO merge_state (origin, taken_at) VALUES (?, ?)",
               "elsewhere", run_time(0))
    return reconcile_run(scratch, out, days=WIDE_RETENTION_DAYS)


@pytest.mark.parametrize("runs, merged, entries, missing, forgiven, bound", [
    ([(10, True, 1, "own"), (30, False, 1, "own")], False, (20, 21), 0, 2, 10),
    ([(10, True, 1, "own"), (30, True, 1, "own")], False, (20, 21), 2, 0, 30),
    ([(30, True, 1200, "own")], False, (20, 21), 2, 0, 30),
    ([(10, True, 1, "own"), (30, True, 1, "elsewhere")], False, (20, 21), 0, 2, 10),
    ([(10, True, 1, "own"), (30, True, 1, None)], True, (20, 21), 0, 2, 10),
    ([(30, True, 1, None)], False, (20, 40), 1, 1, 30),
], ids=["incomplete-later-run-leaves-bound", "earlier-complete-run-below-bound", "bound-is-run-end-not-start",
        "other-origin-run-ignored", "originless-run-ignored-after-merge", "originless-run-counts-without-merge"])
def test_check_reconcile_state_history_bound_is_last_complete_import_of_this_origin(
        world, monkeypatch, runs, merged, entries, missing, forgiven, bound):
    code, result = reconcile_state_history_against_runs(world, monkeypatch, runs, entries, merged)
    state = result["kinds"]["state"]
    assert (state["missing"], state["counted"].get("after_last_live_import", 0)) == (missing, forgiven), result
    assert code == (1 if missing else 0)
    assert result["last_complete_live_import"] == run_time(bound)


def test_import_run_event_carries_record_origin(world):
    sources(world)
    assert world.run(replay_all_spools=True)["rows_added"] > 0
    origins = [json.loads(r[0]).get("origin") for r in query("SELECT fields FROM events WHERE kind = 'import.run'")]
    assert origins == [store.origin_id()]


def test_check_reconcile_refuses_scratch_that_is_the_live_file(world, monkeypatch, capsys):
    import telemetry as telemetry_cli
    from lib.telemetry import reconcile
    _, out, _ = imported_live(world, monkeypatch)
    live_file = config_root.telemetry_db()
    with pytest.raises(reconcile.ReconcileInputError):
        reconcile.check(live_file, out)
    assert telemetry_cli.main(["check-reconcile", "--scratch", str(live_file), "--sources", str(out)]) == 2
    assert "live record" in capsys.readouterr().err


def test_check_reconcile_refuses_scratch_that_is_a_copy_of_the_live_record(world, monkeypatch, tmp_path):
    import sqlite3
    from lib.telemetry import reconcile
    _, out, _ = imported_live(world, monkeypatch)
    copy = tmp_path / "copy.sqlite"
    source, target = sqlite3.connect(str(config_root.telemetry_db())), sqlite3.connect(str(copy))
    try:
        source.backup(target)
    finally:
        source.close()
        target.close()
    with pytest.raises(reconcile.ReconcileInputError):
        reconcile.check(copy, out)


# --- judge losses named per host id ------------------------------------------------------------

def test_judge_losses_named_per_host_id(world, monkeypatch):
    run_judge(monkeypatch, ["agent", "-p", "--model", "m"], "VERDICT: pass")
    assert last_call(world)["usage_reason"] == f"usage_unavailable:{host_llm.HOST_CURSOR}"
    run_judge(monkeypatch, ["claude", "-p"], "VERDICT: pass")
    assert last_call(world)["usage_reason"] == host_llm.USAGE_NOT_REQUESTED
    lines = world.judge.read_text(encoding="utf-8")
    result = run_judge(monkeypatch, ["git", "-C", "/x", "rev-parse", "HEAD"], "abc\n")
    assert result.stdout == "abc\n" and world.judge.read_text(encoding="utf-8") == lines


def test_claude_no_usage_and_unparsed_lines_counted(world, capsys):
    for reason in ("no_usage", "unparsed", "no_usage", host_llm.USAGE_NOT_REQUESTED, "usage_unavailable:cursor"):
        judge_line(world, 1, usage_schema=1, usage_reason=reason)
    tokens.collect()
    rc, out = check_tokens(capsys, "--imported-coverage")
    assert out["judge"]["without_usage_by_reason"] == {"no_usage": 2, "unparsed": 1, host_llm.USAGE_NOT_REQUESTED: 1,
                                                       "usage_unavailable:cursor": 1}
    assert rc == 1 and [f["reason"] for f in out["judge"]["failures"]] == ["judge_line_usage_not_requested"]


def test_grounding_judge_usage_recorded_with_structured_output(world, monkeypatch):
    from agentctl import grounding_judge
    run_judge(monkeypatch, structured_argv(), json.dumps(ENVELOPE))
    assert grounding_judge._ask("grounding", "prompt", advisor.subprocess_runner, lambda text: text) == "VERDICT: pass"
    call = last_call(world)
    assert call["judge"] == "grounding" and call["usage"]["output_tokens"] == 7 and not call.get("usage_reason")


def test_real_judge_writes_ledger_line(world, monkeypatch):
    from mandate_cycle import driver
    monkeypatch.setattr(driver.subprocess, "run",
                        lambda a, **kw: subprocess.CompletedProcess(a, 0, stdout=json.dumps(ENVELOPE), stderr=""))
    assert driver.real_judge("prompt") == ("VERDICT: pass", 0.01)
    call = last_call(world)
    assert call["judge"] == driver.MANDATE_JUDGE and call["usage"]["input_tokens"] == 11


def test_judge_usage_report_reads_new_format_lines(world, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("judge_usage_report", Path(advisor.__file__).parents[1]
                                                  / "judge-usage-report.py")
    usage_report = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, usage_report)
    spec.loader.exec_module(usage_report)
    judge_ledger.begin_attributed_call("j")
    run_judge(monkeypatch, structured_argv(), json.dumps(ENVELOPE))
    judge_ledger.begin_attributed_call("j")
    run_judge(monkeypatch, ["claude", "-p"], "VERDICT: pass")
    read = judge_ledger.read_ledger()
    result = usage_report.tally(read, world.judge)
    assert read.dropped_lines == 0 and result.record_count == len(read.records) >= 4
    calls = [r for r in read.records if r.get("kind") == "call"]
    assert [c.get("usage_schema") for c in calls] == [judge_ledger.USAGE_SCHEMA] * 2
    assert result.complaints == [] and result.record_count == len(read.records)


# --- check-events: a session with no live event ------------------------------------------------

def test_check_events_fails_session_with_zero_live_events(world):
    acts_task(world, [{"event": "record_result", "ts": at(10)}], [])
    conn = open_test_record()
    try:
        conn.execute("UPDATE events SET provenance = 'imported' WHERE session_id = 's-t1'")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM events WHERE session_id = 's-t1'").fetchone()[0] > 0
        result = report.check_events(conn, "t1", command_keys=frozenset({"cli:record-result"}))
    finally:
        conn.close()
    assert not result["ok"] and [a["act"] for a in result["missing"]] == ["cli:record-result"]
    assert result["lost_before_first_live"] == 0


@pytest.mark.parametrize("window_from, named", [(20, True), (5, False)])
def test_check_events_names_zero_live_session_acts_before_the_emitter(world, window_from, named):
    acts_task(world, [{"event": "record_result", "ts": at(10)}, {"event": "record_result", "ts": at(40)}], [])
    conn = open_test_record()
    try:
        conn.execute("UPDATE events SET provenance = 'imported' WHERE session_id = 's-t1'")
        conn.commit()
        result = report.check_events(conn, "t1", {"from": at(window_from), "to": at(30)},
                                     command_keys=frozenset({"cli:record-result"}))
    finally:
        conn.close()
    assert [a["time_ms"] for a in result["missing"]] == [importer.moment_ms(at(40))]
    assert [a["time_ms"] for a in result["lost_before_emitter"]] == ([importer.moment_ms(at(10))] if named else [])
    assert [a["time_ms"] for a in result["excused"]] == ([] if named else [importer.moment_ms(at(10))])


# --- check-events: a named known loss -----------------------------------------------------------

LOST_AT = 40


def known_loss(seconds=LOST_AT, **override) -> dict:
    return {"session": "s-t1", "act": "cli:record-result", "ts": at(seconds), "cause": "killed after the save",
            **override}


def check_with_known_losses(world, tmp_path, capsys, entries, *bound, extra_acts=()):
    """check-events over a task whose act at LOST_AT (and each of `extra_acts`) has no live row,
    with `entries` as the known-loss file; returns the exit code and the printed result, or the
    text of the refusal when the command refuses."""
    import telemetry as telemetry_cli
    history = [{"event": "record_result", "ts": at(s)} for s in (10, LOST_AT, *extra_acts)]
    acts_task(world, history, [(10.5, "cli:record-result")])
    path = tmp_path / "known-losses.json"
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    capsys.readouterr()
    rc = telemetry_cli.main(["check-events", "--task", "t1", "--known-losses", str(path), *bound])
    captured = capsys.readouterr()
    return rc, json.loads(captured.out) if rc in (0, 1) else captured.err


@pytest.mark.parametrize("bound_kind", ["until", "landing"])
def test_check_events_accepts_named_known_loss(world, tmp_path, capsys, bound_kind):
    landing = tmp_path / "landing.json"
    landing.write_text(json.dumps({"landed_at": at(100)}), encoding="utf-8")
    bound = (["--known-losses-until", at(100)] if bound_kind == "until"
             else ["--known-losses-until-landing", str(landing)])
    rc, result = check_with_known_losses(world, tmp_path, capsys, [known_loss(LOST_AT + 1.5)], *bound)
    assert rc == 0, result
    assert result["missing"] == []
    assert [(a["time_ms"], a["loss"]) for a in result["known_losses"]] == [
        (importer.moment_ms(at(LOST_AT)), "known_loss:killed after the save")]


@pytest.mark.parametrize("entry, refused", [
    ({k: v for k, v in known_loss().items() if k != "cause"}, "known loss without a cause"),
    (known_loss(cause=""), "known loss without a cause"),
    (known_loss(cause="  "), "known loss without a cause"),
    (known_loss(session="s-other"), "known loss matches no history act of the task"),
    (known_loss(act="cli:replan"), "known loss matches no history act of the task"),
    (known_loss(LOST_AT + 5), "known loss matches no history act of the task")],
    ids=["no-cause", "empty-cause", "blank-cause", "other-session", "other-act", "ts-outside-slack"])
def test_known_loss_requires_cause_and_matching_history_act(world, tmp_path, capsys, entry, refused):
    rc, text = check_with_known_losses(world, tmp_path, capsys, [entry], "--known-losses-until", at(100))
    assert rc == 2 and refused in text


@pytest.mark.parametrize("bound", [LOST_AT, LOST_AT - 10])
def test_known_loss_refused_at_or_after_bound(world, tmp_path, capsys, bound):
    rc, _ = check_with_known_losses(world, tmp_path, capsys, [known_loss()], "--known-losses-until", at(bound))
    assert rc == 2


def test_known_loss_entry_excuses_one_act(world, tmp_path, capsys):
    rc, result = check_with_known_losses(world, tmp_path, capsys, [known_loss()], "--known-losses-until", at(100),
                                         extra_acts=(LOST_AT + 0.5,))
    assert rc == 1
    assert len(result["known_losses"]) == 1 and len(result["missing"]) == 1


def test_known_loss_entry_left_unused_is_refused(world, tmp_path, capsys):
    """A second entry naming one act and an entry naming an act whose live row is there excuse
    nothing: an exception the record does not need fails the check instead of passing silently."""
    rc, _ = check_with_known_losses(world, tmp_path, capsys, [known_loss(), known_loss()], "--known-losses-until", at(100))
    assert rc == 2, "a second entry naming one act excuses no act"

    # The task's act at 10 has its live row: an entry naming it excuses nothing.
    entry = {"session": "s-t1", "act": "cli:record-result", "ts": at(10), "cause": "killed after the save"}
    rc, _ = check_with_known_losses(world, tmp_path, capsys, [entry], "--known-losses-until", at(100))
    assert rc == 2, "an entry naming an act a live row holds excuses nothing"


def test_known_loss_excuses_the_act_nearest_to_its_ts(world, tmp_path, capsys):
    """Two acts without rows half a second apart: an entry whose ts is the later act's is that
    act's, and the earlier act stays a loss however near the entry's tolerance it lies."""
    rc, result = check_with_known_losses(world, tmp_path, capsys, [known_loss(LOST_AT + 0.5)],
                                         "--known-losses-until", at(100), extra_acts=(LOST_AT + 0.5,))
    assert rc == 1
    assert [(a["time_ms"], a["loss"]) for a in result["known_losses"]] == [
        (importer.moment_ms(at(LOST_AT + 0.5)), "known_loss:killed after the save")], \
        "the entry excuses the act at its own ts, not the act first in time"
    assert [a["time_ms"] for a in result["missing"]] == [importer.moment_ms(at(LOST_AT))]


def test_known_loss_two_acts_alike_near_one_entry_excuse_neither(world, tmp_path, capsys):
    """Two acts without rows equally near one entry: the entry names neither, so no act takes it."""
    rc, text = check_with_known_losses(world, tmp_path, capsys, [known_loss(LOST_AT + 0.5)], "--known-losses-until", at(100),
                                       extra_acts=(LOST_AT + 1,))
    assert rc == 2 and "equally near" in text


def test_known_loss_excuses_the_act_nearest_to_it_alone(world, tmp_path, capsys):
    """Two lost acts inside the window of one entry, at different distances: the nearer act takes
    the entry and the other stays a missing act. One entry excuses one act."""
    rc, result = check_with_known_losses(world, tmp_path, capsys, [known_loss(LOST_AT + 1.5)],
                                         "--known-losses-until", at(100), extra_acts=(LOST_AT + 1,))
    assert rc == 1
    assert [(a["time_ms"], a["loss"]) for a in result["known_losses"]] == [
        (importer.moment_ms(at(LOST_AT + 1)), "known_loss:killed after the save")]
    assert [a["time_ms"] for a in result["missing"]] == [importer.moment_ms(at(LOST_AT))]


@pytest.mark.parametrize("offset, excused", [(2.0, True), (2.001, False)])
def test_known_loss_slack_ends_at_two_seconds(world, tmp_path, capsys, offset, excused):
    rc, _ = check_with_known_losses(world, tmp_path, capsys, [known_loss(LOST_AT + offset)],
                                    "--known-losses-until", at(100))
    assert rc == (0 if excused else 2)


def test_known_losses_two_acts_two_seconds_apart_take_the_entry_of_each(world, tmp_path, capsys):
    """Two gate evaluations of one gate two seconds apart and no row for either, with their two
    entries in the file in the order opposite to the acts': each entry excuses the act at its own ts."""
    import telemetry as telemetry_cli
    task("t1")
    world.state("s-t1", [], task="t1")
    for seconds in (10, 12):
        world.add(world.gate, {"ts": at(seconds), "session": "s-t1", "gate": "plan_review", "passed": True})
    entries = [{"session": "s-t1", "act": "gate:plan_review", "ts": at(seconds), "cause": f"gate at {seconds}"}
               for seconds in (12, 10)]
    path = tmp_path / "known-losses.json"
    path.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    capsys.readouterr()
    rc = telemetry_cli.main(["check-events", "--task", "t1", "--known-losses", str(path),
                             "--known-losses-until", at(100)])
    result = json.loads(capsys.readouterr().out)
    assert rc == 0, result
    assert sorted((a["time_ms"], a["loss"]) for a in result["known_losses"]) == [
        (importer.moment_ms(at(10)), "known_loss:gate at 10"), (importer.moment_ms(at(12)), "known_loss:gate at 12")]


@pytest.mark.parametrize("missing", ["known-losses", "landing"])
def test_known_losses_missing_file_refused(world, tmp_path, missing):
    import telemetry as telemetry_cli
    acts_task(world, [{"event": "record_result", "ts": at(10)}], [(10.5, "cli:record-result")])
    known = tmp_path / "known-losses.json"
    landing = tmp_path / "landing.json"
    if missing == "landing":
        known.write_text(json.dumps({"entries": [known_loss(10)]}), encoding="utf-8")
    else:
        landing.write_text(json.dumps({"landed_at": at(100)}), encoding="utf-8")
    argv = ["check-events", "--task", "t1", "--known-losses", str(known), "--known-losses-until-landing", str(landing)]
    assert telemetry_cli.main(argv) == 2


@pytest.mark.parametrize("given", ["losses-only", "bound-only"])
def test_known_losses_without_bound_refused(world, tmp_path, given):
    import telemetry as telemetry_cli
    acts_task(world, [{"event": "record_result", "ts": at(10)}], [(10.5, "cli:record-result")])
    known = tmp_path / "known-losses.json"
    known.write_text(json.dumps({"entries": [known_loss(10)]}), encoding="utf-8")
    argv = (["--known-losses", str(known)] if given == "losses-only" else ["--known-losses-until", at(100)])
    assert telemetry_cli.main(["check-events", "--task", "t1", *argv]) == 2


# --- check-latency: named losses, each proven from the record -----------------------------------

def late_session(session, seconds, provenance="live", earliest=None) -> None:
    if earliest is not None:
        cv_event(session, "command", earliest, {"command": "plan"}, "cli:plan", provenance=provenance)
    cv_event(session, "command", seconds, {"command": "status"}, "cli:status", provenance=provenance)
    trigger(seconds + 10, "session_end", session)
    appeared(seconds + 10 + S + 100, session)


def on_time_session(session, seconds, provenance="live") -> None:
    cv_event(session, "command", seconds, {"command": "status"}, "cli:status", provenance=provenance)
    trigger(seconds + 10, "session_end", session)
    appeared(seconds + 20, session)


def moment(seconds):
    return sync.parse_time(at(seconds))


def lat(landed_s=-10_000, outage=None, entries=None, now_s=100_000) -> dict:
    conn = store.open_readonly()
    try:
        return report.check_latency(conn, S, at(landed_s), moment(now_s),
                                    (moment(outage[0]), moment(outage[1])) if outage else None, entries)
    finally:
        conn.close()


def refused(**kwargs) -> bool:
    try:
        lat(**kwargs)
    except report.LatencyInputError:
        return True
    return False


def statuses(result) -> dict:
    return {r["session"]: r["status"] for r in result["sessions"]}


def spool_of(session) -> None:
    from lib.telemetry import emit
    path = emit.spool_path(emit.session_file_stem(session))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


CAUSE = "pre_fix_cause_x"


def test_sync_outage_window_edges(world):
    for session, seconds in (("s-before", -500), ("s-from", 0), ("s-in", 1000), ("s-until", 2000)):
        late_session(session, seconds)
    result = lat(outage=(10, 2010))
    assert statuses(result) == {"s-before": "late", "s-from": report.SYNC_OUTAGE, "s-in": report.SYNC_OUTAGE,
                                "s-until": "late"}
    assert result["losses"] == {report.SYNC_OUTAGE: 2} and result["late"] == ["s-before", "s-until"]


def landing_event(seconds, head="abc") -> None:
    cv_event("telemetry:landing", "landing", seconds, {"tip": head, "pushed_head": head}, report.LANDED_SOURCE_KEY)


def test_sync_outage_missing_landing_refused(world, tmp_path):
    import telemetry as telemetry_cli
    on_time_session("s-ok", 0)
    landing = tmp_path / "landing.json"
    landing.write_text(json.dumps({"head": "abc", "landed_at": at(500)}), encoding="utf-8")
    argv = ["check-latency", "--max-seconds", str(S), "--since-landing", str(landing),
            "--sync-outage-from", at(100), "--sync-outage-until-landing", str(landing)]
    assert telemetry_cli.main(argv) == 2
    landing_event(450)
    assert telemetry_cli.main(argv) != 2


def test_sync_outage_landed_at_bound_to_landing_event(world):
    landing_event(1000)

    def end(landed_s, head="abc"):
        conn = store.open_readonly()
        try:
            return report.outage_end_from_landing(conn, {"head": head, "landed_at": at(landed_s)})
        finally:
            conn.close()
    for landed_s, head in ((990, "abc"), (1000 + report.LANDED_AT_MAX_LAG_S + 1, "abc"), (1100, "zzz")):
        with pytest.raises(report.LatencyInputError):
            end(landed_s, head)
    assert end(1300) == moment(1300)
    appeared(1300, "s-x")
    appeared(1200, "s-y")
    assert end(1300) == moment(1300)
    with pytest.raises(report.LatencyInputError):
        end(990)


def judge(lock=None, floor=None, now_s=100_000) -> dict:
    conn = store.open_readonly()
    try:
        return report.check_latency(
            conn, S, at(-10_000), moment(now_s),
            lock_contention=(moment(lock[0]), moment(lock[1])) if lock else None,
            judged_floor=(moment(floor[0]), floor[1]) if floor else None)
    finally:
        conn.close()


def deferred_session(session, seconds) -> None:
    """A session whose sync rows wait in the reserved spool: triggered, never committed."""
    from lib.telemetry import emit
    cv_event(session, "command", seconds, {"command": "status"}, "cli:status")
    trigger(seconds + 10, "session_end", session)
    path = emit.spool_path(sync.SYNC_SESSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"kind": sync.SYNC_DEFERRED, "fields": {"session": session}}) + "\n")


def test_lock_contention_window_names_late_session_in_window(world):
    for session, seconds in (("s-before", -500), ("s-in", 1000), ("s-until", 2000)):
        late_session(session, seconds)
    result = judge(lock=(10, 2010))
    assert statuses(result) == {"s-before": "late", "s-in": report.SYNC_LOCK_CONTENTION, "s-until": "late"}
    assert result["losses"] == {report.SYNC_LOCK_CONTENTION: 1}
    assert result["loss_notes"] == {report.SYNC_LOCK_CONTENTION: report.SYNC_LOCK_CONTENTION_NOTE}
    assert result["late"] == ["s-before", "s-until"] and not result["ok"]


def test_lock_contention_window_judges_session_after_until(world):
    late_session("s-after", 3000)
    result = judge(lock=(10, 2010))
    assert statuses(result) == {"s-after": "late"} and "loss_notes" not in result


def test_deferred_after_until_landing_judged_late_past_ceiling(world):
    """Past the retry's ceiling a deferred session after U is late; before it, or inside the
    window, it stays sync_deferred."""
    deferred_session("s-deferred", 3000)
    deferred_session("s-in-window", 1000)
    first = 3010
    within = judge(lock=(10, 2010), now_s=first + int(report.DEFERRED_JUDGED_AFTER_S) - 1)
    past = judge(lock=(10, 2010), now_s=first + int(report.DEFERRED_JUDGED_AFTER_S) + 1)
    assert statuses(within) == {"s-deferred": "sync_deferred", "s-in-window": "sync_deferred"}
    assert statuses(past) == {"s-deferred": "late", "s-in-window": "sync_deferred"}
    assert past["late"] == ["s-deferred"] and not past["ok"]


def judged_sessions() -> None:
    for session, seconds in (("s-early", 500), ("s-one", 1500), ("s-two", 2500)):
        on_time_session(session, seconds)


def latency_argv(tmp_path, *extra) -> list:
    landing = tmp_path / "since.json"
    landing.write_text(json.dumps({"head": "abc", "landed_at": at(-9_000)}), encoding="utf-8")
    return ["check-latency", "--max-seconds", str(S), "--since-landing", str(landing), *extra]


def exit_code(argv) -> int:
    import telemetry as telemetry_cli
    try:
        return telemetry_cli.main(argv)
    except SystemExit as stop:
        return stop.code


def test_min_judged_after_landing_fails_below_floor(world, tmp_path):
    judged_sessions()
    short = judge(floor=(1000, 3))
    assert short["judged_after_landing"] == {"since": moment(1000).isoformat(), "count": 2, "min": 3}
    assert not short["ok"]
    landing = tmp_path / "floor.json"
    landing.write_text(json.dumps({"head": "abc", "landed_at": at(1000)}), encoding="utf-8")
    landing_event(950)
    assert exit_code(latency_argv(tmp_path, "--min-judged-after-landing", str(landing), "--min-judged", "3")) == 1
    assert exit_code(latency_argv(tmp_path, "--min-judged-after-landing", str(landing), "--min-judged", "2")) == 0
    assert exit_code(latency_argv(tmp_path, "--min-judged-after-landing", str(landing))) == 2
    assert exit_code(latency_argv(tmp_path, "--min-judged", "1")) == 2


@pytest.mark.parametrize("floor", ["0", "-1"])
def test_min_judged_below_one_refused(world, tmp_path, floor):
    """The landing is valid and bound to its land event, so only the floor value can refuse."""
    judged_sessions()
    landing = tmp_path / "floor.json"
    landing.write_text(json.dumps({"head": "abc", "landed_at": at(1000)}), encoding="utf-8")
    landing_event(950)
    assert exit_code(latency_argv(tmp_path, "--min-judged-after-landing", str(landing), "--min-judged", "1")) == 0
    assert exit_code(latency_argv(tmp_path, "--min-judged-after-landing", str(landing), "--min-judged", floor)) == 2


def test_min_judged_after_landing_passes_at_floor(world):
    judged_sessions()
    met = judge(floor=(1000, 2))
    assert met["judged_after_landing"]["count"] == 2 and met["ok"]


@pytest.mark.parametrize("flag", ["--lock-contention-from-landing", "--lock-contention-until-landing"])
def test_lock_contention_window_requires_both_landings(world, tmp_path, flag):
    assert exit_code(latency_argv(tmp_path, flag, str(tmp_path / "since.json"))) == 2


def test_lock_contention_landing_bound_to_land_event(world, tmp_path):
    import telemetry as telemetry_cli
    on_time_session("s-ok", 0)
    landings = []
    for name, head, landed_s in (("from.json", "aaa", 500), ("until.json", "bbb", 1500)):
        path = tmp_path / name
        path.write_text(json.dumps({"head": head, "landed_at": at(landed_s)}), encoding="utf-8")
        landings.append(str(path))
    argv = latency_argv(tmp_path, "--lock-contention-from-landing", landings[0],
                        "--lock-contention-until-landing", landings[1])
    assert telemetry_cli.main(argv) == 2
    landing_event(450, "aaa")
    assert telemetry_cli.main(argv) == 2
    landing_event(1450, "bbb")
    assert telemetry_cli.main(argv) != 2


def test_pre_fix_late_refuses_entry_outside_pre_outage_span(world):
    late_session("s-real", 5000)
    late_session("s-imp", 5000, provenance="imported")
    for session in ("s-real", "s-imp"):
        assert refused(outage=(3000, 4000), entries=[{"session": session, "cause": CAUSE}]), session
    result = lat(outage=(6000, 7000), entries=[{"session": "s-real", "cause": CAUSE},
                                               {"session": "s-imp", "cause": CAUSE}])
    assert statuses(result) == {"s-real": f"{report.PRE_FIX_LATE}:{CAUSE}", "s-imp": f"{report.IMPORT_ONLY}:{CAUSE}"}


def test_pre_fix_late_refuses_session_not_late(world):
    on_time_session("s-real", 0)
    on_time_session("s-imp", 0, provenance="imported")
    for session in ("s-real", "s-imp"):
        assert refused(entries=[{"session": session, "cause": CAUSE}]), session


def test_pre_fix_late_refuses_bad_cause(world):
    late_session("s1", 0)
    for entry in ({"session": "s1", "cause": "deferred"}, {"session": "s1"}, {"cause": CAUSE}, "s1"):
        assert refused(entries=[entry]), entry
    result = lat(entries=[{"session": "s1", "cause": CAUSE}])
    assert result["ok"] and result["losses"] == {f"{report.PRE_FIX_LATE}:{CAUSE}": 1}


def test_pre_fix_late_refuses_non_real_session_with_live_row(world):
    late_session("import:x", 0, provenance="imported")
    cv_event("import:x", "command", 1, {"command": "plan"}, "cli:plan")
    late_session("s-spooled", 0, provenance="imported")
    spool_of("s-spooled")
    for session in ("import:x", "s-spooled"):
        assert refused(entries=[{"session": session, "cause": CAUSE}]), session


def test_latency_exclusion_not_by_name_prefix(world):
    for session in ("test-1", "canary-1", "fake-1"):
        late_session(session, 0)
    result = lat()
    assert result["late"] == ["canary-1", "fake-1", "test-1"]
    assert [e["session"] for e in result["excluded"]] == [sync.SYNC_SESSION]


def test_latency_exclusion_requires_proof_from_rows(world):
    task("fake", synthetic=1, seconds=0)
    cv_event("s-own", "import.run", 0, {}, importer.SELF_SOURCE_KEY)
    late_session("s-work", 0)
    result = lat()
    assert {e["session"]: e["proof"] for e in result["excluded"]} == {
        "s-fake": report.SYNTHETIC_TASK, "s-own": report.ONLY_RECORD_OWN_ROWS,
        sync.SYNC_SESSION: report.ONLY_RECORD_OWN_ROWS}
    assert result["late"] == ["s-work"] and result["excluded_count"] == 3


def test_import_only_loss_refuses_session_with_live_row(world):
    late_session("s1", 5000, provenance="imported", earliest=-500)
    cv_event("s1", "command", 5001, {"command": "plan"}, "cli:plan")
    assert lat(landed_s=0)["late"] == ["s1"]


def test_import_only_loss_refuses_session_with_spool(world):
    late_session("s1", 5000, provenance="imported", earliest=-500)
    spool_of("s1")
    assert lat(landed_s=0)["late"] == ["s1"]


def test_import_only_pre_emitter_bound_by_pr1_landing(world):
    late_session("s-pre", 5000, provenance="imported", earliest=-500)
    late_session("s-post", 5000, provenance="imported", earliest=100)
    late_session("s-blank", 5000, provenance="imported")
    untimed("s-blank")
    untimed("s-untimed")
    result = lat(landed_s=0)
    assert statuses(result) == {"s-pre": f"{report.IMPORT_ONLY}:{report.PRE_EMITTER}", "s-post": "late",
                                "s-blank": "late"}
    assert result["losses"] == {f"{report.IMPORT_ONLY}:{report.PRE_EMITTER}": 1}


def test_import_only_after_pr1_without_entry_judged_late(world):
    late_session("s1", 5000, provenance="imported", earliest=100)
    result = lat(landed_s=0)
    assert not result["ok"] and result["late"] == ["s1"] and result["losses"] == {}


def test_no_time_rows_counted_once_under_one_name(world):
    for session in ("s1", "s2"):
        cv_event(session, "command", 0, {"command": "status"}, "cli:status")
    trigger(sync.LIVE_TTL_S + 10)
    untimed("s1")
    untimed(sync.SYNC_SESSION, kind=sync.TRIGGER_START, source_key=sync.SOURCE_KEY)
    result = lat()
    assert {r["session"] for r in result["sessions"]} == {"s1", "s2"}
    assert result[sync.NO_TIME_ROWS] == 2 and "no_ts_rows" not in result


def test_source_with_every_line_without_time_is_counted(world):
    world.add(world.gate, {**world.gate_line("R"), "ts": ""}, {**world.gate_line("R", "exec"), "ts": None})
    world.run()
    assert query("SELECT COUNT(*) FROM events WHERE session_id = 'R' AND time = ''")[0][0] == 2
    late_session("s1", 0)
    assert lat()[sync.NO_TIME_ROWS] == 2


# --- class A: an isolation test's subprocess writes no live engine state ------------------------

def test_isolation_tests_write_no_live_engine_state(monkeypatch, tmp_path):
    import uuid
    from test_decision_log_isolation import CLI, isolated_home_env
    live_root = tmp_path / "live-root"
    live_root.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(live_root))
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(live_root))
    nonce = f"canary-{uuid.uuid4().hex}"
    done = subprocess.run([sys.executable, str(CLI), "start", "--session", nonce, "--task", "t", "--goal", "g",
                           "--done-criterion", "d", "--criterion-type", "measurable"],
                          env=isolated_home_env(tmp_path / "home"), capture_output=True, text=True, timeout=CLI_WAIT_S)
    assert done.returncode == 0, done.stderr
    leaked = [p for p in live_root.rglob("*") if p.is_file() and nonce in p.read_text(errors="replace") + p.name]
    assert leaked == []
    assert [p for p in (tmp_path / "home").rglob("*") if nonce in p.name]


# --- the command row of a verb interrupted after its state save ---------------------------------

INTERRUPTED_SESSION = "s-int"


def _open_writer_when_reader_waits(fifo: Path, proc) -> int:
    deadline = time.monotonic() + CLI_WAIT_S
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            return os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            time.sleep(0.02)
    raise AssertionError(f"the CLI never reached the sync point (rc={proc.poll()})")


def interrupt_start_at(tmp_path, sync_env: str):
    """Deliver SIGTERM at the named FIFO, then wake the CLI to process the pending signal."""
    from test_decision_log_isolation import CLI, isolated_home_env
    fifo = tmp_path / "sync.fifo"
    os.mkfifo(fifo)
    env = {**isolated_home_env(tmp_path / "home"), sync_env: str(fifo)}
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    proc = subprocess.Popen(
        [sys.executable, str(CLI), "--state-root", str(tmp_path / "state"), "start",
         "--session", INTERRUPTED_SESSION, "--task", "t", "--goal", "g", "--done-criterion", "d",
         "--criterion-type", "measurable"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        # Keep the CLI at this boundary until SIGTERM is queued. EOF lets its main
        # thread return from read() even if another thread received the signal.
        with os.fdopen(_open_writer_when_reader_waits(fifo, proc), "wb"):
            proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=CLI_WAIT_S)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return proc.returncode, out, err


def command_rows(session: str) -> list:
    open_test_record().close()
    spooled = [r["fields"] for r in spool_events(session) if r["kind"] == "command"]
    return spooled + [r["fields"] for r in events(session, kind="command")]


def test_command_row_written_when_interrupted_after_state_save(tmp_path):
    rc, _, err = interrupt_start_at(tmp_path, recorder.SYNC_AFTER_SAVE_ENV)
    rows = command_rows(INTERRUPTED_SESSION)
    assert rc == 143, err
    assert (tmp_path / "state" / f"{INTERRUPTED_SESSION}.json").exists()
    assert [(r["command"], r["outcome"], r["exit"]) for r in rows] == [("start", "interrupted", 143)], rows


def test_interrupt_inside_finish_after_row_writes_no_second_row(tmp_path):
    rc, _, err = interrupt_start_at(tmp_path, recorder.SYNC_AFTER_ROW_ENV)
    rows = command_rows(INTERRUPTED_SESSION)
    assert rc == 143, err
    assert [(r["command"], r["outcome"]) for r in rows] == [("start", "ok")], rows


def test_interrupt_between_row_append_and_its_flag_writes_no_second_row(tmp_path):
    rc, _, err = interrupt_start_at(tmp_path, recorder.SYNC_BEFORE_FLAG_ENV)
    rows = command_rows(INTERRUPTED_SESSION)
    assert rc == 143, err
    assert [(r["command"], r["outcome"]) for r in rows] == [("start", "ok")], rows


def test_verb_leaving_through_system_exit_zero_after_save_writes_no_error_row(tmp_path, monkeypatch):
    from agentctl import cli
    real = cli.COMMANDS["start"]

    def saves_then_exits(args, store):
        real(args, store=store)
        raise SystemExit(0)

    monkeypatch.setitem(cli.COMMANDS, "start", saves_then_exits)
    with pytest.raises(SystemExit) as stop:
        cli.main(["--state-root", str(tmp_path / "state"), "start", "--session", INTERRUPTED_SESSION,
                  "--task", "t", "--goal", "g", "--done-criterion", "d", "--criterion-type", "measurable"])
    assert stop.value.code == 0
    assert (tmp_path / "state" / f"{INTERRUPTED_SESSION}.json").exists()
    assert "error" not in [r["outcome"] for r in command_rows(INTERRUPTED_SESSION)]


def test_interrupt_not_swallowed_as_error_directive(tmp_path):
    rc, out, err = interrupt_start_at(tmp_path, recorder.SYNC_AFTER_SAVE_ENV)
    assert rc not in (0, 1), err
    assert '"error"' not in out
    assert [r["outcome"] for r in command_rows(INTERRUPTED_SESSION)] == ["interrupted"]


def test_interrupt_before_state_save_writes_no_row(tmp_path):
    rc, _, err = interrupt_start_at(tmp_path, recorder.SYNC_BEFORE_SAVE_ENV)
    assert rc == 143, err
    assert not (tmp_path / "state" / f"{INTERRUPTED_SESSION}.json").exists()
    assert command_rows(INTERRUPTED_SESSION) == []


# --- class C: a deferred sync keeps retrying within the bound -----------------------------------

def test_deferred_sync_retried_within_latency_bound(world, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(sync, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    # The retry deadline reads _monotonic; it must run on the same fake clock as _sleep,
    # or the budget never expires in the test and a shortened budget goes unseen.
    monkeypatch.setattr(sync, "_monotonic", lambda: clock[0])
    real_replay = store.replay

    def locked_for_300_s(*args, **kwargs):
        if clock[0] < 300:
            return {"inserted": 0, "deferred": 1, "drained": False, "failed": 0}
        return real_replay(*args, **kwargs)
    monkeypatch.setattr(store, "replay", locked_for_300_s)
    session = "s-locked"
    world.live_event(session, "command", "cli:status")
    result = sync.run(session)
    assert session in result["committed"], result
