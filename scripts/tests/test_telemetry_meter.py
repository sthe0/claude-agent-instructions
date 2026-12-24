"""The local meter has a separate forward-only boundary, independent of the event archive."""
from __future__ import annotations

import json
import os

import pytest

from lib.telemetry.meter import collect, db, ingest, sources


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / "working"
    for key in ("CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(key, str(root))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTCTL_TELEMETRY", "off")
    for key in ("AGENTCTL_GATE_LOG", "AGENTCTL_JUDGE_LEDGER", "AGENTCTL_DECISION_LOG"):
        monkeypatch.delenv(key, raising=False)
    project = root / "projects" / "project"
    project.mkdir(parents=True)
    return project


def line(mid, n=5, owner="s", ts="2026-02-04T11:00:00Z", model="glm-5"):
    return (json.dumps({"type": "assistant", "timestamp": ts, "sessionId": owner,
                        "message": {"id": mid, "model": model, "content": "private text",
                                    "usage": {"input_tokens": n, "output_tokens": 1,
                                              "cache_read_input_tokens": 2}}}) + "\n").encode()


def append(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as out:
        out.write(data)


def rows(sql="SELECT mid,input FROM usage ORDER BY mid"):
    with db.connect() as conn:
        return [tuple(row) for row in conn.execute(sql)]


def test_init_has_a_per_file_cut_even_if_written_during_discovery(profile, monkeypatch):
    src = profile / "s.jsonl"
    src.write_bytes(line("before"))
    ledger = next(s.path for s in sources.ledgers() if s.kind == "decision")
    append(ledger, b'{"decision":"silent"}\n' * 1000)
    original = sources.candidates

    def append_while_scanning(known, now, shard, budget):
        append(ledger, b'{"decision":"silent"}\n')
        # A concurrent write can set mtime later than the process start.
        os.utime(ledger, (now + 5, now + 5))
        yield from original(known, now, shard, budget)

    with monkeypatch.context() as mp:
        mp.setattr(sources, "candidates", append_while_scanning)
        init = collect.collect(initialize=True)
        assert init["bytes"] == init["queue"]["bytes"] == 0
    append(src, line("after") * 2)
    append(ledger, b'{"decision":"silent"}\n')
    result = collect.collect(initialize=True)
    assert result["counts"]["decision"] == result["counts"]["winners"] == 1
    assert rows() == [("after", 5)]
    assert collect.collect()["bytes"] == 0
    assert db.file().stat().st_mode & 0o777 == 0o600
    assert db.root().stat().st_mode & 0o777 == 0o700
    assert b"private text" not in db.file().read_bytes()
    assert not (db.root().parent / "telemetry.sqlite").exists()


def test_partial_line_at_activation_partial_at_eof_and_invalid_lines(profile):
    src = profile / "s.jsonl"
    partial = line("A")
    src.write_bytes(line("old") + partial[:30])
    collect.collect(initialize=True)
    append(src, partial[30:] + b"{bad}\n" + line("B")[:-1])
    result = collect.collect()
    assert rows() == [("A", 5)]
    assert result["counts"]["invalid"] == 1
    assert collect.collect()["bytes"] == 0
    append(src, b"\n")
    collect.collect()
    assert rows() == [("A", 5), ("B", 5)]


def test_global_message_identity_and_late_original(profile):
    collect.collect(initialize=True)
    copy = profile / "copy.jsonl"
    copy.write_bytes(line("X", 12))
    collect.collect()
    original = profile / "s.jsonl"
    original.write_bytes(line("X", 4) + line("X", 8))
    collect.collect()
    assert rows("SELECT session,input,output,cache_read FROM usage") == [("s", 4, 1, 2)]


def test_rewrite_rotation_and_truncation(profile):
    collect.collect(initialize=True)
    path = profile / "s.jsonl"
    path.write_bytes(line("A") + line("B"))
    collect.collect()
    path.write_bytes(line("C") + line("D") + line("E"))
    assert collect.collect()["counts"]["rewritten"] == 1
    path.write_bytes(line("F"))
    assert collect.collect()["counts"]["rotated"] == 1
    path.rename(path.with_suffix(".old"))
    path.write_bytes(line("G"))
    assert collect.collect()["counts"]["rotated"] == 1
    assert [r[0] for r in rows()] == list("ABCDEFG")


def test_budget_interrupt_and_reopen_exactly_once(profile):
    collect.collect(initialize=True)
    src = profile / "s.jsonl"
    src.write_bytes(b"".join(line(str(i)) for i in range(25)))
    a = collect.collect(budget=collect.Budget(max_bytes=2500))
    assert a["limit"] == "bytes" and a["bytes"] <= 2500
    assert a["queue"]["bytes"] > 0 and 0 < len(rows()) < 25
    assert collect.collect()["queue"]["bytes"] == 0
    assert len(rows()) == 25
    assert collect.collect()["bytes"] == 0


@pytest.mark.parametrize("reason", ["cpu", "wall"])
def test_time_limit_does_not_consume_data(profile, reason):
    collect.collect(initialize=True)
    (profile / "s.jsonl").write_bytes(line("A"))
    assert collect.collect(budget=collect.Budget(**{reason + "_s": 0}))["limit"] == reason
    assert not rows()
    collect.collect()
    assert rows() == [("A", 5)]


def test_interrupted_transaction_does_not_advance_cursor(profile, monkeypatch):
    collect.collect(initialize=True)
    (profile / "s.jsonl").write_bytes(line("A"))
    original = ingest.consume

    def interrupt(*args):
        original(*args)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as mp:
        mp.setattr(ingest, "consume", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            collect.collect()
    assert not rows()
    assert db.status()["queue"]["bytes"] > 0
    collect.collect()
    assert rows() == [("A", 5)]


def test_skip_overlapping_collector(profile):
    collect.collect(initialize=True)
    with db.lock(db.root() / "collect.lock") as held:
        assert held and collect.collect() == {"busy": True}


def test_child_files_and_cold_session_rediscovery(profile, tmp_path):
    cold = profile / "s.jsonl"
    cold.write_bytes(line("old"))
    os.utime(cold, (10, 10))
    collect.collect(initialize=True)
    hidden = tmp_path / "other.jsonl"
    hidden.write_bytes(line("other"))
    (profile / "alias.jsonl").symlink_to(hidden)
    append(cold, line("new"))
    append(profile / "s/subagents/agent-x.jsonl", line("child"))
    for _ in range(sources.SHARDS):
        collect.collect()
    assert rows("SELECT mid,role FROM usage ORDER BY mid") == [("child", "agent-tool"), ("new", "root")]


def test_new_hook_decision_pulls_a_resumed_session_out_of_cold_rotation(profile, monkeypatch):
    src = profile / "resumed.jsonl"
    src.write_bytes(line("old"))
    os.utime(src, (10, 10))
    collect.collect(initialize=True)
    append(src, line("after-resume"))
    monkeypatch.setattr(sources, "_selected", lambda *args: False)
    decision = next(s.path for s in sources.ledgers() if s.kind == "decision")
    append(decision, b'{"session":"resumed","decision":"silent"}\n')
    collect.collect()
    assert rows() == [("after-resume", 5)]


def test_ledgers_own_deltas_and_judge_usage(profile):
    collect.collect(initialize=True)
    logs = {s.kind: s.path for s in sources.ledgers()}
    append(logs["spawn"], b'{"event":"spawn","cost_usd":0.2,"session_total_usd":9,"task_id":"a"}\n')
    append(logs["judge"], b'{"kind":"call","source":"s","usage":{"input_tokens":12}}\n')
    append(logs["decision"], b'{"test":true}\n{"decision":"silent"}\n')
    append(logs["gate"], b'{"gate":"handoff"}\n')
    stats = collect.collect()["counts"]
    assert stats["test_lines"] == stats["decision"] == stats["silent"] == stats["gate"] == 1
    assert rows("SELECT task,cost FROM spawns") == [("a", 0.2)]
    assert rows("SELECT role, input FROM usage") == [("judge", 12)]


def test_slow_discovery_does_not_hold_back_small_changes(profile, monkeypatch):
    collect.collect(initialize=True)
    src = profile / "s.jsonl"
    src.write_bytes(line("A"))

    def blocked(*_):
        yield sources.Source(src, "transcript", "s")
        raise collect.Limit("wall")

    with monkeypatch.context() as mp:
        mp.setattr(sources, "candidates", blocked)
        assert collect.collect()["limit"] == "wall"
    assert rows() == [("A", 5)]
    assert collect.collect()["bytes"] == 0


def _report():
    from lib.telemetry.meter.report import report
    return report(hours=6, now=ingest.stamp("2026-02-04T12:00:00Z") / 1000)


def test_by_task_reconciles_late_points_and_a_task_reset(profile):
    collect.collect(initialize=True)
    src = profile / "s.jsonl"
    src.write_bytes(line("first", model="claude-sonnet-4") + line("second", ts="2026-02-04T11:20:00Z"))
    collect.collect()
    assert _report()["totals"]["unbound"] == 2
    path = db.root() / "activity-20260204.jsonl"
    for mid, when, task, node in (("T1", "10:40", "old", "PLANNING"), ("T2", "11:10", "new", "EXECUTING")):
        row = dict(id=mid, epoch=mid, kind="command", session="s", engine="engine", task=task, node=node,
                   ts_ms=ingest.stamp(f"2026-02-04T{when}:00Z"))
        append(path, json.dumps(row).encode() + b"\n")
    collect.collect()
    r = _report()
    assert {v["key"]: v["messages"] for v in r["by"]["task"]} == {"old": 1, "new": 1}
    assert {v["key"] for v in r["by"]["phase"]} == {"planning", "execution"}
    assert r["totals"]["estimated_usd"] == pytest.approx((5 * 3 + 15 + 2 * 0.30) / 1e6)
    assert r["totals"]["unpriced"] == 1
    assert r["totals"]["cache_read_share"] == pytest.approx(2/7, abs=1e-5)


def test_dispatch_amount_supersedes_transcript_and_preserves_input_counts(profile):
    collect.collect(initialize=True)
    (profile / "s.jsonl").write_bytes(line("first", model="claude-sonnet-4"))
    collect.collect()
    assert _report()["totals"]["estimated_usd"] > 0
    logs = {s.kind: s.path for s in sources.ledgers()}
    dispatch = dict(ts="2026-02-04T11:00:01Z", session_id="parent", child_session_id="s",
                    models=["claude-sonnet-4"], host="claude",
                    duration_ms=1100, cost_usd=1.5, session_total_usd=70, task_id="child-task")
    append(logs["spawn"], json.dumps(dispatch).encode() + b"\n")
    collect.collect()
    report = _report()
    assert report["totals"]["covered_by_dispatch"] == 1
    assert report["totals"]["estimated_usd"] is None
    assert report["totals"]["reported_usd"] == 1.5
    assert report["totals"]["input"] == 5
    assert [(row["key"], row["reported_usd"]) for row in report["by"]["model"]] == [("claude-sonnet-4", 1.5)]
    assert {row["key"] for row in report["by"]["route"]} == {"claude-transcript", "claude-dispatch"}
    assert {row["key"] for row in report["by"]["task"]} == {"child-task"}


def test_do_not_assign_a_multi_model_bill_to_one_model(profile):
    collect.collect(initialize=True)
    path = next(s.path for s in sources.ledgers() if s.kind == "spawn")
    append(path, b'{"ts":"2026-02-04T11:00:01Z","models":["a","b"],"cost_usd":2}\n')
    collect.collect()
    assert [(row["key"], row["reported_usd"]) for row in _report()["by"]["model"]] == [("unknown", 2)]


def test_opencode_root_has_separate_tokens_no_repeat_of_spawn_total(profile):
    collect.collect(initialize=True)
    logs = {s.kind: s.path for s in sources.ledgers()}
    quality = dict(ts="2026-02-04T11:00:01Z", host="opencode", session="op", total_cost_usd=10,
                   task_id="host", root_cost_usd=0.25, models=["test"], tokens={"input": 100, "reasoning": 20})
    append(logs["quality"], json.dumps(quality).encode() + b"\n")
    collect.collect()
    report = _report()
    assert report["totals"]["reported_usd"] == 0.25
    assert report["totals"]["input"] == 100
    assert report["totals"]["reasoning"] == 20
    assert report["by"]["route"][0]["key"] == "opencode"


def test_project_estimate_across_files_includes_only_unique_priced_contributions(profile):
    from lib.agent_report import cost

    a, b = profile / "a.jsonl", profile / "b.jsonl"
    a.write_bytes(line("msg", model="claude-sonnet-4") * 2)
    b.write_bytes(line("msg", model="claude-sonnet-4") + line("x", model="gpt-6.3-astra") + line("z"))
    result = cost.parse_transcripts([a, b])
    assert result["by_model_tokens"]["claude-sonnet-4"]["input_tokens"] == 5
    assert result["interactive_usd"] == pytest.approx((5 * 3 + 15 + 2 * .3) / 1e6)
    assert result["unpriced_messages"] == {"gpt-6.3-astra": 1, "glm-5": 1}
    assert "Unpriced" in cost.budget_report(result, 0.1, "test")


def test_unknown_is_not_free_and_explicit_tariffs_can_be_supplied(profile):
    from lib import transcript_cost

    collect.collect(initialize=True)
    (profile / "s.jsonl").write_bytes(line("A"))
    collect.collect()
    r = _report()
    assert r["totals"]["estimated_usd"] is None
    assert r["totals"]["unpriced"] == 1
    prices = db.root().parent.parent / "opencode-prices.toml"
    prices.write_text('[models."glm-5"]\ninput_per_mtok=1\noutput_per_mtok=2\n'
                      'cache_read_per_mtok=0\ncache_write_per_mtok=1\n')
    updated = _report()
    assert updated["totals"]["estimated_usd"] == pytest.approx(7e-6)
    assert updated["local_price_version"] != r["local_price_version"]
    assert transcript_cost.estimate({}, "unknown") is None


def test_resource_signal_excludes_payload_and_does_not_open_archive(profile, monkeypatch):
    from types import SimpleNamespace
    from lib.telemetry.meter import activity

    collect.collect(initialize=True)
    monkeypatch.setattr(activity, "enabled", lambda: True)
    args = SimpleNamespace(command="reset", session="engine", secret="DO_NOT_COPY")
    state = SimpleNamespace(task_id="task1", session_id="engine", history=["DO_NOT_COPY"])
    directive = SimpleNamespace(ok=True, node="APPROVED", action="run", detail="DO_NOT_COPY")
    activity.command(activity.start(), args, "s", state, directive)
    activity.verification(state, SimpleNamespace(check_id="check1", decision="hit", duration_s=2,
                           pytest_stats={"reused": 4, "ran": 9, "predicted": 20, "discrepancies": 1,
                                         "mode": "isolated", "reuse_group": "a" * 24,
                                         "reuse_misses": {"mandatory": 3, "no_candidate": 6, "DO_NOT_COPY": 1}}))
    [file] = db.root().glob("activity-*.jsonl")
    assert b"DO_NOT_COPY" not in file.read_bytes()
    check = json.loads(file.read_text().strip().splitlines()[-1])
    assert check["reuse_status"] == "isolated" and check["reuse_group"] == "a" * 24
    assert check["reuse_misses"] == {"mandatory": 3, "no_candidate": 6}
    assert activity._reuse_fields("DO_NOT_COPY", {"mandatory": "DO_NOT_COPY"}, fallback="DO_NOT_COPY") == {
        "reuse_status": "other"}
    assert activity._reuse_fields("", None, fallback="dirty") == {"reuse_status": "dirty"}
    assert file.stat().st_mode & 0o777 == 0o600
    collect.collect()
    assert rows("SELECT session,engine,task,node FROM jobs WHERE kind='command'") == [("s", "engine", "task1", "APPROVED")]
    assert rows("SELECT outcome,ran,reused,predicted,discrepancies FROM jobs WHERE kind='check'") == [("hit", 9, 4, 20, 1)]
    assert rows("SELECT count(*) FROM jobs WHERE epoch IS NOT NULL AND cpu_s>=0 AND rss_mib>0") == [(1,)]
    assert not (db.root().parent / "telemetry.sqlite").exists()


def test_suite_records_revision_and_reason_but_no_free_form_input(monkeypatch):
    from lib.telemetry.meter import activity
    from lib import suite_gate

    events = []
    monkeypatch.setattr(activity, "enabled", lambda: True)
    monkeypatch.setattr(activity, "emit", lambda kind, **k: events.append(k))
    activity.suite(suite_gate.SuiteRun(0, (), "c" * 40), purpose="midtask", reuse_requested=True)
    assert events[0]["revision"] == "c" * 40 and events[0]["purpose"] == "midtask"
    assert events[0]["reuse_requested"]
    activity.suite(suite_gate.SuiteRun(0, (), "untrusted"), purpose="untrusted", reuse_requested=False)
    assert events[1]["revision"] is None and events[1]["purpose"] == "external"
    assert not events[1]["reuse_requested"] and "untrusted" not in repr(events)


def test_job_and_git_record_deduplicate_the_same_suite(profile, monkeypatch, tmp_path):
    from lib.telemetry.meter import activity
    from lib import suite_gate, test_slots

    collect.collect(initialize=True)
    monkeypatch.setattr(activity, "enabled", lambda: True)
    started = "2026-02-04T11:00:00Z"
    run = suite_gate.SuiteRun(0, (), "sha", timeout_started_at=started, reuse_active=True,
                              cpu_s=11, duration_s=4, ran_tests=("x",), reused={"y": "abc"},
                              reused_test_s=33.5, slots_held=3, slot_wait_s=44,
                              reuse_group="b" * 24, reuse_misses={"unmatched_key": 1})
    monkeypatch.setenv("CORE_TEST_OWNER", "raw-group-name")
    activity.suite(run)
    [file] = db.root().glob("activity-*.jsonl")
    event = json.loads(file.read_text())
    assert event["slot_owner"] == test_slots.owner_id() and "raw-group-name" not in file.read_text()
    assert event["reuse_group"] == "b" * 24 and event["reuse_misses"] == {"unmatched_key": 1}
    record = tmp_path / "suite.json"
    record.write_text(json.dumps({"sandbox_core_sha": "sha", "pytest_exit": 0, "duration_s": 4,
                                  **suite_gate.cost_fields(run), **suite_gate.reuse_fields(run)}))
    normal = sources.candidates

    def files(*a):
        yield from normal(*a)
        yield sources.Source(record, "suite")

    monkeypatch.setattr(sources, "candidates", files)
    collect.collect()
    assert rows("SELECT cpu_s, wait_s, ran, reused, saved_test_s, slots FROM jobs") == [(11, 44, 1, 1, 33.5, 3)]
    assert collect.collect()["bytes"] == 0
    record.write_text(json.dumps({"sandbox_core_sha": "new", "pytest_exit": 1, "timeout_started_at": started}))
    collect.collect()
    assert rows("SELECT count(*) FROM jobs") == [(2,)]


def test_direct_pytest_records_executed_calls_after_skips_and_early_stop(monkeypatch):
    # Restore the live controller before pytest reports this test's own call.
    with monkeypatch.context() as scoped:
        _check_direct_counts(scoped)


def _check_direct_counts(monkeypatch):
    from types import SimpleNamespace
    import conftest

    reports = []
    monkeypatch.setattr(conftest, "_meter_start", object())
    monkeypatch.setattr(conftest, "_meter_ran", 0)
    monkeypatch.setattr(conftest, "_own_launch_log", None)
    monkeypatch.setattr(conftest, "_launch_log_lines", lambda: [])
    monkeypatch.setattr(conftest._activity, "finish", lambda *a, **kw: reports.append(kw))
    for phase, outcome in (("setup", "passed"), ("call", "passed"), ("teardown", "passed"),
                           ("setup", "skipped"), ("call", "skipped"), ("call", "failed")):
        conftest.pytest_runtest_logreport(SimpleNamespace(when=phase, skipped=outcome == "skipped"))
    session = SimpleNamespace(config=SimpleNamespace(_meter_slots=(2, 1.5)), exitstatus=1, testscollected=100)
    conftest.pytest_sessionfinish(session, 1)
    assert len(reports) == 1
    assert reports[0]["ran"] == 2 and reports[0]["outcome"] == "1"
    assert (reports[0]["slots"], reports[0]["wait_s"]) == (2, 1.5)


def test_wait_samples_merge_overlaps_and_ignore_malformed_intervals():
    from lib.telemetry.meter import activity
    from unittest.mock import Mock

    sock = Mock()
    sock.recv.side_effect = [b"[7, 9]", b"[3, 5]", b"[4, 8]", b"[6, 6]", b"bad", b"[1, 200]",
                             b"null", b"[9, 8]", BlockingIOError()]
    timing = {}
    activity._read_waits(sock, 2, 10, timing)
    assert timing == {"slot_samples": 4, "slot_wait_s": 6.0}


def test_check_without_meter_or_socket_does_not_override_environment(monkeypatch):
    import socket
    from lib import test_slots
    from lib.telemetry.meter import activity

    def broken(*args):
        raise OSError("no sockets in this environment")

    monkeypatch.setattr(socket, "socket", broken)
    for on in (True, False):
        monkeypatch.setattr(activity, "enabled", lambda: on)
        timing = {}
        with activity.watch_check(timing) as env:
            assert env is None
        assert set(timing) == {"shell_s"}
    monkeypatch.setenv(test_slots.WAIT_PROBE_ENV, "a" * 32)
    test_slots.report_slot_wait(1)


@pytest.fixture
def local_wait_socket():
    """Some Linux sandboxes forbid even a local datagram. Exercise fallback there."""
    import errno
    import socket
    import sys
    import uuid

    if sys.platform != "linux":
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
            probe.bind("\0core-check-" + uuid.uuid4().hex)
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.EAFNOSUPPORT):
            raise
        return False
    return True


def test_nested_shell_reports_slot_wait_without_writing_to_stdout_or_parent_env(monkeypatch, local_wait_socket):
    import sys
    import shlex
    from pathlib import Path
    from agentctl import cli_common
    from lib import test_slots
    from lib.telemetry.meter import activity

    monkeypatch.setattr(activity, "enabled", lambda: True)
    monkeypatch.delenv(test_slots.WAIT_PROBE_ENV, raising=False)
    scripts = str(Path(__file__).resolve().parents[1])
    code = "from lib import test_slots; test_slots.report_slot_wait(0.01); print('ok')"
    child = shlex.join([sys.executable, "-c", code])
    command = "PYTHONPATH=" + shlex.quote(scripts) + " bash -c " + shlex.quote(child)
    timing = {}
    ok, result = cli_common._run_check(command, 0, None, timings=timing)
    assert ok and result.stdout == "ok\n"
    assert test_slots.WAIT_PROBE_ENV not in os.environ
    if not local_wait_socket:
        assert set(timing) == {"shell_s"}
        return
    assert timing["slot_samples"] == 1 and timing["slot_wait_s"] == pytest.approx(0.01)
    assert timing["shell_s"] >= timing["slot_wait_s"]


def test_outer_launcher_reports_once_when_the_child_inherits_its_slots(tmp_path, monkeypatch, local_wait_socket):
    import shlex
    import sys
    from pathlib import Path
    from agentctl import cli_common
    from lib import test_slots
    from lib.telemetry.meter import activity

    scripts = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(activity, "enabled", lambda: True)
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "slots"))
    monkeypatch.setenv("PYTHONPATH", str(scripts))
    child = ("from lib import test_slots as s; h = s.acquire(1); "
             "print(h.source, h.count); h.release()")
    command = shlex.join([sys.executable, str(scripts / "lib/test_slots.py"), "run", "--slots", "1",
                          "--", sys.executable, "-c", child])
    timing = {}
    ok, result = cli_common._run_check(command, 0, None, timings=timing)
    assert ok and result.stdout == "inherited 1\n"
    if not local_wait_socket:
        assert set(timing) == {"shell_s"}
        return
    assert timing.get("slot_samples") == 1
    assert 0 <= timing["slot_wait_s"] <= timing["shell_s"]


def test_activity_fails_open_and_obeys_kill_switch(profile, monkeypatch):
    from lib.telemetry.meter import activity

    collect.collect(initialize=True)
    (db.root() / "enabled").write_text("1")
    assert not activity.enabled()  # test environment
    monkeypatch.setenv("AGENTCTL_METER", "off")
    assert activity.start() is None
    with monkeypatch.context() as mp:
        mp.setattr(activity, "enabled", lambda: True)
        mp.setattr(os, "write", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
        activity.emit("end", session="s")
