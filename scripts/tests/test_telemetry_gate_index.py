"""Audit gates come from the independent log, never from the events being checked."""
import json
import os

import pytest

from lib.telemetry import gate_index, store
from lib.telemetry.locks import lock


def gate(session, n=1):
    return json.dumps(dict(session=session, gate="g" + str(n), ts="2026-02-04T11:00:00Z")).encode() + b"\n"


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setattr(gate_index, "BLOCK", 100)
    monkeypatch.setattr(gate_index, "MIN_SIZE", 1)
    path = tmp_path / "source.jsonl"
    path.write_bytes(gate("elsewhere") * 40 + gate("s") + b"bad\nnull\n" + gate("irrelevant") * 80)
    return path


def gates(path):
    return [row["gate"] for row in gate_index.rows(path, {"s"})]


def test_warm_lookup_reads_only_candidate_blocks(log, monkeypatch):
    assert gates(log) == ["g1"]
    calls = []
    real = gate_index._decode
    monkeypatch.setattr(gate_index, "_decode", lambda raw: calls.append(len(raw)) or real(raw))
    assert gates(log) == ["g1"] and sum(calls) < log.stat().st_size / 10
    assert not store.record_path().exists()
    assert (store.record_path().parent / "gate-offsets-v1").stat().st_mode & 0o777 == 0o600
    assert list(gate_index.rows(log, set())) == []


def test_append_and_partial_line(log):
    assert gates(log) == ["g1"]
    with log.open("ab") as out:
        out.write(gate("s", 2) + gate("s", 3)[:10])
    assert gates(log) == ["g1", "g2"]
    with log.open("ab") as out:
        out.write(gate("s", 3)[10:-1])
    assert gates(log) == ["g1", "g2", "g3"]
    with log.open("ab") as out:
        out.write(b"\n")
    assert gates(log) == ["g1", "g2", "g3"]


def test_escaped_keys_duplicate_fields_and_hash_collisions_are_exact(log, monkeypatch):
    log.write_bytes(b'{"\\u0073ession":"s","gate":"g1"}\n'
                    b'{"session":"\\u0073","gate":"g2"}\n'
                    b'{"session":"s","session":"other","gate":"g3"}\n'
                    b'{"session":"other","nested":{"session":"s"},"gate":"g4"}\n'
                    b'{"session" : "s","gate":"g5"}\n')
    assert gates(log) == ["g1", "g2", "g5"]
    monkeypatch.setattr(gate_index, "_tag", lambda name: b"same")
    (store.record_path().parent / "gate-offsets-v1").unlink()
    assert gates(log) == ["g1", "g2", "g5"]


def test_replacement_truncate_and_rewrite(log):
    assert gates(log) == ["g1"]
    replacement = log.with_name("new")
    replacement.write_bytes(gate("s", 2) * 2)
    os.replace(replacement, log)
    assert gates(log) == ["g2", "g2"]
    log.write_bytes(gate("s", 3))
    assert gates(log) == ["g3"]
    log.write_bytes(gate("z", 3))
    assert not gates(log)
    log.write_bytes(gate("s", 4) + gate("different"))
    assert gates(log) == ["g4"]


def test_busy_corrupt_and_unwritable_index_fall_back_to_source(log, monkeypatch):
    root = store.record_path().parent
    with lock(root / "gate-offsets.lock") as held:
        assert held and gates(log) == ["g1"]
    (root / "gate-offsets-v1").write_bytes(b"torn")
    assert gates(log) == ["g1"]

    def fail(*args):
        raise PermissionError("cache is optional")

    with log.open("ab") as out:
        out.write(gate("s", 2))
    monkeypatch.setattr(gate_index, "_save", fail)
    assert gates(log) == ["g1", "g2"]
