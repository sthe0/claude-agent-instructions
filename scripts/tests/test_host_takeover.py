"""A task taken over by a new root session on the other host: the state is kept, the takeover is recorded, the
report reads the task as mixed, and a running session's host cannot change.

Real binds on a real file-backed state (`FileStateStore`), real host rows (`host_stamp.stamp`, with the `hosts`
list the quality-row writer derives from `host_binds`) and the real report (`agent-report.py host-comparison`).
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentctl import runtime_host
from agentctl.state import SessionState
from agentctl.store import FileStateStore
from lib import host_stamp
from lib.runtime_models import HOST_CLAUDE, HOST_OPENCODE

SCRIPTS = Path(__file__).resolve().parents[1]
SESSION = "takeover-session"
TASK = "task-takeover"
NOW = "2026-11-20T00:00:00Z"


@pytest.fixture(autouse=True)
def ambient(monkeypatch):
    for name in ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_RUNTIME_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(host_stamp.HARNESS_VERSION_ENV, "1.0.0")


def bound_on_claude(root="root-A") -> SessionState:
    state = SessionState(session_id=SESSION, task_id=TASK)
    runtime_host.bind_runtime_host(state, HOST_CLAUDE, require=True, root_session_id=root)
    return state


def take_over(state, root="root-B", explicit=None, **env):
    import os

    saved = {name: os.environ.get(name) for name in env}
    os.environ.update(env)
    try:
        return runtime_host.bind_runtime_host(state, explicit, require=True, root_session_id=root)
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_host_change_of_running_session_refused():
    state = bound_on_claude()
    with pytest.raises(runtime_host.HostConflictError):
        runtime_host.bind_runtime_host(state, HOST_OPENCODE, require=True, root_session_id="root-A")
    assert state.runtime_host == HOST_CLAUDE
    assert [b["root_session_id"] for b in state.host_binds] == ["root-A"]


def test_running_session_ambient_signal_does_not_rebind():
    state = bound_on_claude()
    take_over(state, root="root-A", AGENTCTL_RUNTIME_HOST="opencode")
    assert state.runtime_host == HOST_CLAUDE


def test_takeover_keeps_state_and_marks_mixed(tmp_path):
    store = FileStateStore(tmp_path / "states")
    state = bound_on_claude()
    state.history.append({"event": "classify"})
    store.save(state)

    resumed = store.load(SESSION)
    assert take_over(resumed, AGENTCTL_RUNTIME_HOST="opencode") == HOST_OPENCODE
    store.save(resumed)

    kept = store.load(SESSION)
    assert (kept.session_id, kept.task_id) == (SESSION, TASK)
    assert kept.history[0]["event"] == "classify"
    assert kept.runtime_host == HOST_OPENCODE
    binds = kept.host_binds
    assert [(b["root_session_id"], b["host"]) for b in binds] == [("root-A", HOST_CLAUDE), ("root-B", HOST_OPENCODE)]
    assert all(b.get("harness_version") == "1.0.0" and b.get("bound_at") for b in binds)

    rows = tmp_path / "quality.jsonl"
    stamps = []
    for root, host in (("root-A", HOST_CLAUDE), ("root-B", HOST_OPENCODE)):
        stamps.append({"ts": "2026-11-10T10:00:00+00:00", "session": SESSION, "task_id": TASK,
                       "weight_class": "SUBSTANTIVE", "quality": 4, "total_cost_usd": 1.0,
                       **host_stamp.stamp(host, "1.0.0", ["m"], root),
                       "hosts": [b["host"] for b in binds]})
    rows.write_text("".join(json.dumps(r) + "\n" for r in stamps), encoding="utf-8")
    report = run_report(tmp_path, rows)
    assert list(report["groups"]) == ["mixed"]
    assert report["groups"]["mixed"]["tasks"] == 1


def run_report(tmp_path, quality, spawns=None):
    config = tmp_path / "config.md"
    config.write_text("| `telemetry-abandon-window-days` | `7` | window |\n", encoding="utf-8")
    spawn_log = spawns or tmp_path / "spawns.jsonl"
    spawn_log.write_text("", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "agent-report.py"), "host-comparison", "--json", "--quality-log", str(quality),
         "--spawn-log", str(spawn_log), "--state-dir", str(tmp_path / "states"), "--config", str(config), "--now", NOW],
        capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_takeover_by_explicit_host_without_ambient_signal():
    state = bound_on_claude()
    assert take_over(state, explicit=HOST_OPENCODE) == HOST_OPENCODE
    assert [b["host"] for b in state.host_binds] == [HOST_CLAUDE, HOST_OPENCODE]


def test_new_root_on_the_same_host_only_appends():
    state = bound_on_claude()
    take_over(state, CLAUDE_CODE_SESSION_ID="claude-b")
    assert state.runtime_host == HOST_CLAUDE
    assert [b["host"] for b in state.host_binds] == [HOST_CLAUDE, HOST_CLAUDE]


def test_new_root_without_a_signal_keeps_the_bound_host():
    state = bound_on_claude()
    take_over(state)
    assert state.runtime_host == HOST_CLAUDE


def test_same_state_dir_and_ledgers(tmp_path):
    from lib import config_root

    assert config_root.agentctl_state_dir() == config_root.agentctl_state_dir()
    store = FileStateStore(tmp_path / "states")
    state = bound_on_claude()
    store.save(state)
    take_over(state, AGENTCTL_RUNTIME_HOST="opencode")
    store.save(state)
    assert sorted(p.name for p in (tmp_path / "states").glob("*.json")) == [f"{SESSION}.json"]


def test_host_from_launch_setting_not_model():
    state = bound_on_claude()
    take_over(state, AGENTCTL_RUNTIME_HOST="opencode", AGENT_OPENCODE_MODEL_LOW="claude-looking-model")
    assert state.runtime_host == HOST_OPENCODE
    state = bound_on_claude()
    take_over(state, ANTHROPIC_MODEL="claude-x")
    assert state.runtime_host == HOST_CLAUDE
