"""Tests for the session activity helper (`reaper.session_activity.last_activity`).

Hermetic: the agent home (hence the engine state dir, the scopes dir and the
projects roots) is built under tmp_path and reached through CLAUDE_CONFIG_DIR.
Times are planted with ``os.utime`` (a file's time may be set to any instant);
``last_activity`` answers the newest of the session's records and the newest
file time under the ``tree_paths`` directories, None only when inactivity
cannot be proven (an unreadable record, or nothing of the session known).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import config_root  # noqa: E402
from reaper import session_activity  # noqa: E402
from session_scope import registry as scope_registry  # noqa: E402

DAY = 86400.0
NOW = time.time() - 30 * DAY


class World:
    def __init__(self, root: Path):
        self.root = root
        self.home = root / "home"
        self.state_dir = self.home / "agentctl" / "state"
        self.scopes_dir = self.home / "agentctl" / "scopes"
        self.projects = self.home / "projects" / "proj"
        for path in (self.state_dir, self.scopes_dir, self.projects):
            path.mkdir(parents=True)

    def state(self, sid: str, *, node: str = "EXECUTING", ended: "float | None" = None) -> Path:
        path = self.state_dir / f"{sid}.json"
        runs = []
        if ended is not None:
            runs.append({"child_session": f"{sid}-child", "stage_index": 1, "started": NOW - 60.0,
                         "ended": ended, "dispatcher_pid": os.getpid()})
        path.write_text(json.dumps({"node": node, "effort_child_runs": runs}), encoding="utf-8")
        return path

    def transcript(self, sid: str, at: float) -> Path:
        path = self.projects / f"{sid}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (at, at))
        return path

    def scope(self, sid: str, *, heartbeat: "float | None" = None, at: "float | None" = None) -> Path:
        record = scope_registry.ScopeRecord(session_id=sid)
        if heartbeat is not None:
            record.heartbeat_ts = heartbeat
        scope_registry.save(self.scopes_dir, record)
        path = scope_registry.scope_path(self.scopes_dir, sid)
        if at is not None:
            os.utime(path, (at, at))
        return path

    def tree(self, name: str, files: "dict[str, float]") -> Path:
        base = self.root / name
        base.mkdir(parents=True)
        for leaf, at in files.items():
            path = base / leaf
            path.parent.mkdir(parents=True)
            path.write_text("x", encoding="utf-8")
            os.utime(path, (at, at))
        return base


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    built = World(tmp_path.resolve())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(built.home))
    return built


def test_state_file_alone_gives_its_time(world):
    path = world.state("sid-state")
    os.utime(path, (NOW - 4 * DAY, NOW - 4 * DAY))
    assert session_activity.last_activity("sid-state") == NOW - 4 * DAY


def test_run_end_alone_wins_over_older_state(world):
    path = world.state("sid-run", ended=NOW - 1 * DAY)
    os.utime(path, (NOW - 4 * DAY, NOW - 4 * DAY))
    assert session_activity.last_activity("sid-run") == NOW - 1 * DAY


def test_transcript_alone_gives_its_time(world):
    at = NOW - 3 * DAY
    world.transcript("sid-transcript", at)
    assert session_activity.last_activity("sid-transcript") == at


def test_scope_record_alone_gives_its_newest_time(world):
    at = NOW - 2 * DAY
    world.scope("sid-scope", heartbeat=NOW - 5 * DAY, at=at)
    assert session_activity.last_activity("sid-scope") == at


def test_the_newest_of_all_records_wins(world):
    path = world.state("sid-newest", ended=NOW - 5 * DAY)
    os.utime(path, (NOW - 6 * DAY, NOW - 6 * DAY))
    world.transcript("sid-newest", NOW - 1 * DAY)
    world.scope("sid-newest", heartbeat=NOW - 2 * DAY, at=NOW - 2 * DAY)
    assert session_activity.last_activity("sid-newest") == NOW - 1 * DAY


def test_the_newest_file_of_a_tree_path_wins_over_older_records(world):
    path = world.state("sid-tree", ended=NOW - 9 * DAY)
    os.utime(path, (NOW - 9 * DAY, NOW - 9 * DAY))
    world.transcript("sid-tree", NOW - 8 * DAY)
    tree = world.tree("evidence-dir", {"inner/blob": NOW - 1 * DAY})
    assert session_activity.last_activity("sid-tree", (str(tree),)) == NOW - 1 * DAY


def test_a_session_without_an_engine_state_still_gives_a_time(world):
    world.transcript("sid-no-state", NOW - 2 * DAY)
    assert session_activity.last_activity("sid-no-state") == NOW - 2 * DAY


def test_a_resolved_session_gives_a_time(world):
    path = world.state("sid-resolved", node="RESOLVED")
    os.utime(path, (NOW - 2 * DAY, NOW - 2 * DAY))
    assert session_activity.last_activity("sid-resolved") == NOW - 2 * DAY


def test_an_unreadable_state_file_gives_no_time(world):
    path = world.state_dir / "sid-unreadable.json"
    path.write_text("{not json", encoding="utf-8")
    assert session_activity.last_activity("sid-unreadable") is None


def test_an_unparseable_scope_record_gives_no_time(world):
    world.transcript("sid-bad-scope", NOW - 2 * DAY)
    path = scope_registry.scope_path(world.scopes_dir, "sid-bad-scope")
    path.write_text("{not json", encoding="utf-8")
    assert session_activity.last_activity("sid-bad-scope") is None


def test_a_session_with_no_record_gives_no_time(world):
    tree = world.tree("empty-evidence", {})
    assert session_activity.last_activity("sid-unknown", (str(tree),)) is None


def test_an_empty_tree_directory_is_not_activity(world):
    tree = world.tree("quiet", {})
    assert session_activity.last_activity("sid-quiet-tree", (str(tree),)) is None
    assert session_activity.last_activity("sid-quiet-none", (str(world.root / "absent"),)) is None


def test_the_state_file_path_resolves_through_the_seam(world):
    path = world.state("sid-path", ended=None)
    os.utime(path, (NOW - 1 * DAY, NOW - 1 * DAY))
    assert config_root.resolve_agentctl_state_file("sid-path") == path