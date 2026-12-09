"""The rows a Claude-host session writes, through the real writers, hold the keys and values they held
before the OpenCode cost reader existed: the key set of each row kind is pinned literally, with the figures
the `claude` payload reports. This file imports nothing the reader added, so it also runs against the tree
the stage started from (the comparison the stage observation cites)."""
from __future__ import annotations

import stat

from agentctl import cli_final
from test_host_launch import SITE_KEY, Rig, drive_one
from test_resolve_solved_marker import _drive_to_resolved, _read_quality_rows
from test_spawn_opencode import World, load_spawner, spawner_argv

CLAUDE_CHILD = (
    '#!/bin/sh\necho "$@" >> "$FAKE_RECORD/claude-ran"\n'
    'echo \'{"result": "COMPLETED: done", "total_cost_usd": 0.5, "session_id": "claude-child-1"}\'\n')

SINGLE_CALL_KEYS = {"cost_usd", "denying", "harness_version", "host", "models", "outcome", "root_session_id",
                    "session", "site", "ts"}
SPAWN_KEYS = {"budget_tier", "budget_usd_cap", "child_session_id", "cost_usd", "depth", "duration_ms", "effort",
              "event", "exit_code", "extraction_reason", "extractor_degraded", "extractor_invoked",
              "extractor_model", "harness_version", "host", "kind", "malformed", "models", "outcome_class",
              "plan_path", "plan_sha256", "return_marker", "return_marker_source", "review_pair",
              "root_session_id", "session_id", "session_total_usd", "spawner_session", "stage_index", "ticket",
              "transcript_path", "ts"}
QUALITY_KEYS = {"attributed_stages", "budget_tiers", "deliverable_kind", "effort_actual", "effort_estimate",
                "effort_fires", "effort_interactions", "effort_lines", "effort_migrated", "effort_ratio_max",
                "effort_total", "harness_version", "host", "hosts", "instructions_head", "landing_gate_override",
                "landing_waiver", "landing_waiver_source", "materialization_defects", "models",
                "n_difficulty_records", "n_failed_stage_results", "n_normalizations",
                "n_normalizations_outside_diagnosis", "n_renormalize_replans", "n_replans", "n_review_rounds",
                "n_stages", "planning_misses_asked", "planning_misses_unasked", "quality", "quality_by",
                "quality_note", "resolution_ask_gate_override", "resolution_ask_unverifiable", "resolved_by",
                "root_session_id", "route", "session", "spawn_count", "task_id", "total_cost_usd", "tracker_key",
                "ts", "unpriced_spawns", "weight_class"}


def test_claude_single_call_row_keeps_its_keys_and_the_reported_cost(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.bind("claude", via="harness")
    drive_one(SITE_KEY, "claude", rig)
    [row] = rig.ledger()
    assert set(row) == SINGLE_CALL_KEYS
    assert row["outcome"] == "ok" and row["host"] == "claude"
    assert row["cost_usd"] == 0.0, "the `claude` payload's own figure, not an unknown"
    assert row["models"] == ["haiku"]


def test_claude_spawn_row_keeps_its_keys_and_the_childs_reported_cost(tmp_path, monkeypatch):
    world = World(tmp_path / "world")
    claude = world.bin / "claude"
    claude.write_text(CLAUDE_CHILD, encoding="utf-8")
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    for name in ("AGENTCTL_RUNTIME_HOST", "CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID", "CLAUDE_CONFIG_DIR",
                 "AGENTCTL_ROOT_HOST", "AGENTCTL_ROOT_SESSION_ID", "AGENTCTL_OWN_SESSION", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    spawner = load_spawner()
    monkeypatch.setattr(spawner, "COST_LOG", world.home / ".local" / "log" / "claude-spawn-costs.jsonl")
    monkeypatch.setattr(spawner, "config_root_refusal", lambda: None)
    argv = spawner_argv(world, "--session", "spawner-1")
    argv[argv.index("opencode")] = "claude"
    assert spawner.main(argv) == 0
    [row] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert set(row) == SPAWN_KEYS
    assert row["cost_usd"] == 0.5 and row["models"] == []


def test_claude_quality_row_keeps_its_keys(store, monkeypatch, venued_fixtures_dir):
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "claude")
    for name in ("AGENTCTL_HARNESS_SESSION_ID", "AGENTCTL_OWN_SESSION"):
        monkeypatch.delenv(name, raising=False)
    done = _drive_to_resolved(store, "res-claude", str(venued_fixtures_dir / "plan_two_stage.toml"))
    assert done.ok is True
    [row] = [r for r in _read_quality_rows(cli_final.TASK_QUALITY_LOG) if r["session"] == "res-claude"]
    assert set(row) == QUALITY_KEYS, "no `root_cost_usd`, no `tokens`: those belong to an OpenCode root's row"
    assert row["host"] == "claude" and row["total_cost_usd"] is None and row["models"] == []
    assert row["spawn_count"] == 0 and row["unpriced_spawns"] == 0
