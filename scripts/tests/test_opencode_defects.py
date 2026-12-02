"""The OpenCode host on difficulty records and the `agent-report.py opencode-defects` view.

Difficulty removed: the OpenCode host's gaps sat in three stores read by three tools (difficulty
records, parity exemptions per layer, refused single calls and spawns), so nobody could say what was
still open on the host. A difficulty record carries the host of the session that opened it, and one
report lists the three stores in full.

The refusal rows in `fixtures/opencode_defects/` are rows the real writers produced in a scratch home
(one denying site refused under the OpenCode host with the provider unset, one spawn whose preflight
failed), with the scratch paths normalised; a test runs the same flows again and compares what the
writers write now with what the fixtures hold.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentctl import cli, cli_common
from agentctl.state import Declaration
from lib.agent_report import opencode_defects
from opencode_probe import core
from test_difficulty_stack import _declare, _executing, _fail, ns

SCRIPTS = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "opencode_defects"
SINGLE_CALL_FIXTURE = FIXTURES / "single_call_refused.jsonl"
SPAWN_FIXTURE = FIXTURES / "spawn_refused.jsonl"
OPENCODE_VERSION = core.read_pin()["version"]


def _host(monkeypatch, host: str) -> None:
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", host)
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST_VERSION", OPENCODE_VERSION)
    for name in ("AGENTCTL_HARNESS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "AGENTCTL_OWN_SESSION"):
        monkeypatch.delenv(name, raising=False)


def test_difficulty_record_carries_host(store, venued_fixtures_dir, monkeypatch):
    _host(monkeypatch, "opencode")
    _executing(store, "h1", venued_fixtures_dir)
    assert store.load("h1").runtime_host == "opencode"
    _fail(store, "h1")
    assert store.load("h1").difficulty.host == "opencode", "the record opened by the failed stage names the host"

    assert _declare(store, "h1").ok
    assert store.load("h1").difficulty.host == "opencode"
    state = store.load("h1")
    state.runtime_host = "claude"
    store.save(state)
    assert cli.cmd_declare(ns(session="h1", expected="e2", actual="a2", mismatch="m2"), store=store).ok
    again = store.load("h1").difficulty
    assert again.declaration.mismatch == "m2"
    assert again.host == "opencode", "a re-declare keeps the stamp the record was opened with"


def test_difficulty_opened_by_stage_failure_carries_host(store, venued_fixtures_dir, monkeypatch):
    _host(monkeypatch, "opencode")
    _executing(store, "h2", venued_fixtures_dir)
    state = store.load("h2")
    opened = cli_common._fail_stage_into_diagnosing(
        state, store, state.active_stage(), note="the stage cannot run as stated", event="stage_fail",
        declaration=Declaration(expected="e", actual="a", mismatch="m"))
    assert opened is not None and opened.host == "opencode"
    assert store.load("h2").difficulty.host == "opencode"

    _host(monkeypatch, "claude")
    _executing(store, "h3", venued_fixtures_dir)
    state = store.load("h3")
    other = cli_common._fail_stage_into_diagnosing(
        state, store, state.active_stage(), note="n", event="stage_fail",
        declaration=Declaration(expected="e", actual="a", mismatch="m"))
    assert other.host == state.runtime_host and other.host not in (None, "opencode")


def _layer(root: Path, rows: "list[tuple[str, str, str, str | None]]") -> Path:
    """A hook-parity table: (script, event, reason, covers_gap) rows; a row with no reason is not exempt."""
    root.mkdir(parents=True, exist_ok=True)
    text = ""
    for script, event, reason, gap in rows:
        text += f'[[row]]\nscript = "{script}"\nevent = "{event}"\n'
        if reason:
            text += f'exempt = {{ reason = "{reason}", covers_gap = "{gap}" }}\n'
    (root / "hook-parity.toml").write_text(text, encoding="utf-8")
    return root


def run_report(*argv: str, state_dir: Path, single: Path, spawn: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "agent-report.py"), "opencode-defects", "--state-dir", str(state_dir),
         "--single-call-log", str(single), "--spawn-log", str(spawn), *argv],
        capture_output=True, text=True, timeout=60)


def test_lists_exactly_open_items(store, venued_fixtures_dir, monkeypatch, tmp_path):
    from test_difficulty_stack import _investigate, _critique, _normalize, _open

    _host(monkeypatch, "opencode")
    _executing(store, "oc-active", venued_fixtures_dir)
    _fail(store, "oc-active")
    _declare(store, "oc-active")
    _executing(store, "oc-nested", venued_fixtures_dir)
    _fail(store, "oc-nested")
    _declare(store, "oc-nested")
    _investigate(store, "oc-nested")
    _critique(store, "oc-nested")
    _normalize(store, "oc-nested")
    assert _open(store, "oc-nested", "replan").ok
    _executing(store, "oc-no-difficulty", venued_fixtures_dir)
    _host(monkeypatch, "claude")
    _executing(store, "claude-open", venued_fixtures_dir)
    _fail(store, "claude-open")

    nested = store.load("oc-nested")
    assert [r.host for r in nested.difficulty_stack] == ["opencode"] and nested.difficulty.host == "opencode"
    legacy = json.loads((tmp_path / "state" / "oc-active.json").read_text(encoding="utf-8"))
    legacy["session_id"] = "legacy"
    legacy["difficulty"].pop("host", None)
    (tmp_path / "state" / "legacy.json").write_text(json.dumps(legacy), encoding="utf-8")
    foreign = json.loads((tmp_path / "state" / "claude-open.json").read_text(encoding="utf-8"))
    foreign["session_id"] = "legacy-claude"
    foreign["difficulty"].pop("host", None)
    (tmp_path / "state" / "legacy-claude.json").write_text(json.dumps(foreign), encoding="utf-8")

    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    done = run_report("--json", state_dir=tmp_path / "state", single=empty, spawn=empty)
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    found = sorted((d["session"], d["suspended"]) for d in data["difficulties"])
    assert found == [("legacy", False), ("oc-active", False), ("oc-nested", False), ("oc-nested", True)], found
    assert data["refusals"] == []
    assert data["unreadable"] == {"state_files": 0, "ledger_lines": 0}
    assert data["exemptions"] == [], "Core's table exempts nothing, so the section is an empty list"

    text = run_report(state_dir=tmp_path / "state", single=empty, spawn=empty)
    assert text.returncode == 0 and "Open difficulty records on opencode: 4" in text.stdout
    assert "unreadable" not in text.stdout


def test_unreadable_entries_are_counted_and_printed(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "broken.json").write_text("{not json", encoding="utf-8")
    (state / "list.json").write_text("[1]", encoding="utf-8")
    single = tmp_path / "single.jsonl"
    single.write_text('{"outcome": "ok"}\nnot json\n[1]\n', encoding="utf-8")
    spawn = tmp_path / "spawn.jsonl"
    spawn.write_text('{"event": "refused", "kind": "developer", "reason": "r", "ts": "2026-12-02T19:07:21+00:00"}\n'
                     '{"event": \n', encoding="utf-8")

    data = json.loads(run_report("--json", state_dir=state, single=single, spawn=spawn).stdout)
    assert data["unreadable"] == {"state_files": 2, "ledger_lines": 3}
    assert [r["site"] for r in data["refusals"]] == ["spawn:developer"]
    text = run_report(state_dir=state, single=single, spawn=spawn).stdout
    assert "2 state files / 3 ledger lines unreadable" in text


def test_defects_lists_exemptions_per_layer(monkeypatch, tmp_path):
    from lib import hook_parity

    core = _layer(tmp_path / "core", [("hook-a.py", "PreToolUse", "core reason", "core gap"),
                                      ("hook-b.py", "PreToolUse", "", None)])
    monkeypatch.setattr(hook_parity, "CORE_TABLE", core / hook_parity.TABLE_NAME)
    layer = _layer(tmp_path / "layer", [("hook-c.py", "Stop", "layer reason", "layer gap"),
                                        ("hook-d.py", "Stop", "", None)])
    tableless = tmp_path / "tableless"
    tableless.mkdir()

    found = opencode_defects.exemptions([layer, tableless])
    listed = [(e["layer"], e["script"], e["event"], e["reason"], e["covers_gap"]) for e in found if e["script"]]
    assert listed == [("core", "hook-a.py", "PreToolUse", "core reason", "core gap"),
                      (str(layer), "hook-c.py", "Stop", "layer reason", "layer gap")]
    assert [e["layer"] for e in found if e["table"] is None] == [str(tableless)]


def test_refusals_listed(tmp_path):
    single = tmp_path / "single.jsonl"
    spawn = tmp_path / "spawn.jsonl"
    ok_single = {"site": "scripts/agentctl/advisor.py:judge_binary_ask", "outcome": "ok", "ts": 1796238000.0}
    ok_spawn = {"ts": "2026-12-02T18:00:00+00:00", "event": "spawn", "kind": "developer", "cost_usd": None}
    single.write_text(SINGLE_CALL_FIXTURE.read_text(encoding="utf-8") + json.dumps(ok_single) + "\n",
                      encoding="utf-8")
    spawn.write_text(json.dumps(ok_spawn) + "\n" + SPAWN_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    found, unreadable = opencode_defects.refusals(single, spawn)
    assert unreadable == 0
    assert found == [
        {"ledger": "single-call", "site": "scripts/agentctl/advisor.py:judge_deferring_disposition",
         "reason": "provider_unconfigured: no `opencode-provider` in opencode.local.toml and no provider in the "
                   "user's OpenCode config", "ts": "2026-12-02T19:07:21Z"},
        {"ledger": "spawn-cost", "site": "spawn:developer", "reason": "opencode-not-installed",
         "ts": "2026-12-02T19:07:21Z"},
    ]


def test_refusal_fixtures_match_what_the_writers_write(tmp_path, monkeypatch):
    """The fixtures are real-writer rows: the same flows, run now, write rows of the same shape."""
    from agentctl import advisor
    from lib import host_llm
    from test_host_launch import SAMPLE_TEXT, Rig
    from test_spawn_opencode import World

    (tmp_path / "rig").mkdir()
    rig = Rig(tmp_path / "rig", monkeypatch)
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    rig.bind(provider=False)
    advisor.judge_deferring_disposition(SAMPLE_TEXT, advisor.subprocess_runner, timeout=20)
    [fresh_call] = rig.ledger()
    [held_call] = [json.loads(line) for line in SINGLE_CALL_FIXTURE.read_text(encoding="utf-8").splitlines()]
    assert set(fresh_call) == set(held_call)
    assert fresh_call["outcome"] == held_call["outcome"] == opencode_defects.REFUSED
    assert fresh_call["reason"]["code"] == held_call["reason"]["code"]
    assert fresh_call["site"] == held_call["site"] and host_llm.site_denying(fresh_call["site"])

    world = World(tmp_path / "world", shim=False)
    world.spawn("developer", "--session", "spawner-1")
    [fresh_spawn] = [r for r in world.ledger() if r.get("event") == "refused"]
    [held_spawn] = [json.loads(line) for line in SPAWN_FIXTURE.read_text(encoding="utf-8").splitlines()]
    assert set(fresh_spawn) == set(held_spawn)
    assert (fresh_spawn["reason"], fresh_spawn["code"]) == (held_spawn["reason"], held_spawn["code"])

    ledgers = tmp_path / "ledgers"
    ledgers.mkdir()
    (ledgers / "single.jsonl").write_text(rig.ledger_text(), encoding="utf-8")
    shutil.copy(world.home / ".local" / "log" / "claude-spawn-costs.jsonl", ledgers / "spawn.jsonl")
    live, _ = opencode_defects.refusals(ledgers / "single.jsonl", ledgers / "spawn.jsonl")
    assert [(r["ledger"], r["site"]) for r in live] == [
        ("single-call", held_call["site"]), ("spawn-cost", "spawn:developer")]
    assert all(r["reason"] and r["ts"] for r in live)
