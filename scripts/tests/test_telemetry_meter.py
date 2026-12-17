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
