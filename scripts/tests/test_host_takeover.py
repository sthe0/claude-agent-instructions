"""A task taken over by a new root session on the other host: the state is kept, the takeover is recorded, the
report reads the task as mixed, and a running session's host cannot change.

Real binds on a real file-backed state (`FileStateStore`), real host rows (`host_stamp.stamp`, with the `hosts`
list the quality-row writer derives from `host_binds`) and the real report (`agent-report.py host-comparison`).
"""
import json
import os
import subprocess
import sys
from argparse import Namespace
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
    for name in ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_RUNTIME_HOST", "AGENTCTL_HARNESS_SESSION_ID",
                 "AGENT_RECURSION_DEPTH", "AGENTCTL_OWN_SESSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(host_stamp.HARNESS_VERSION_ENV, "1.0.0")


def bound_on_claude(root="root-A") -> SessionState:
    """A task begun by a Claude Code root: it stamps CLAUDE_CODE_SESSION_ID, so claude is the ambient host."""
    state = SessionState(session_id=SESSION, task_id=TASK)
    os.environ["CLAUDE_CODE_SESSION_ID"] = "claude-a"
    try:
        runtime_host.bind_runtime_host(state, HOST_CLAUDE, require=True, root_session_id=root)
    finally:
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
    return state


def bound_explicitly_on_cursor(root="root-A") -> SessionState:
    """A Claude Code root that chose `--host cursor` against its own harness."""
    state = SessionState(session_id=SESSION, task_id=TASK)
    os.environ["CLAUDE_CODE_SESSION_ID"] = "claude-a"
    try:
        runtime_host.bind_runtime_host(state, "cursor", require=True, root_session_id=root)
    finally:
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
    return state


def take_over(state, root="root-B", explicit=None, **env):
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


def ns(**kw):
    return Namespace(**kw)


def test_takeover_through_engine_and_real_quality_row_writer_marks_mixed(tmp_path, monkeypatch, venued_fixtures_dir):
    """Two root sessions drive one engine session with the verbs a real root runs (each through the
    binding store `agentctl` itself uses); the quality row is the one `resolve` writes, and the report
    reads it."""
    from agentctl import cli, cli_final, cost, store as store_module
    from agentctl.cli_common import _BindingStore
    from conftest import STAGE_OBSERVATIONS

    monkeypatch.setattr(store_module, "DEFAULT_ROOT", tmp_path / "states")
    monkeypatch.setattr(cost, "COST_LOG", tmp_path / "no-spawn-costs.jsonl")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    quality = tmp_path / "quality.jsonl"
    monkeypatch.setattr(cli_final, "TASK_QUALITY_LOG", quality)

    monkeypatch.setenv("AGENTCTL_HARNESS_SESSION_ID", "root-A")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "root-A")
    store_a = _BindingStore("root-A", SESSION)
    cli.cmd_start(ns(session=SESSION, task=TASK, goal="g", done_criterion="dc", criterion_type="measurable",
                     recursion_depth=0, host=HOST_CLAUDE), store=store_a)
    assert cli.cmd_classify(ns(
        session=SESSION, chat=False, changed_lines=200, files=5, wall_clock_min=60, tracker_key=None,
        architectural=True, external_effect=False, new_dependency=False, public_api_change=False,
        host=HOST_CLAUDE, deliverable_kind=""), store=store_a).ok
    cli.cmd_plan(ns(session=SESSION), store=store_a)
    cli.cmd_submit_plan(ns(session=SESSION, plan=str(venued_fixtures_dir / "plan_two_stage.toml")), store=store_a)
    cli.cmd_approve(ns(session=SESSION, by="user"), store=store_a)
    assert FileStateStore(tmp_path / "states").load(SESSION).runtime_host == HOST_CLAUDE

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", HOST_OPENCODE)
    monkeypatch.setenv("AGENTCTL_HARNESS_SESSION_ID", "root-B")
    store_b = _BindingStore("root-B", SESSION)
    cli.cmd_partition(ns(session=SESSION, m1=False, m2=False, m3=False, m4=False,
                         m3_severe=False, m4_severe=False), store=store_b)
    kept = FileStateStore(tmp_path / "states").load(SESSION)
    assert kept.runtime_host == HOST_OPENCODE
    assert (kept.session_id, kept.task_id) == (SESSION, TASK)
    assert any(h.get("event") == "classify" for h in kept.history)
    assert [(b["root_session_id"], b["host"]) for b in kept.host_binds] == [
        ("root-A", HOST_CLAUDE), ("root-B", HOST_OPENCODE)]
    assert all(b.get("harness_version") == "1.0.0" and b.get("bound_at") for b in kept.host_binds)

    for observation in STAGE_OBSERVATIONS[:2]:
        cli.cmd_next_stage(ns(session=SESSION), store=store_b)
        cli.cmd_record_result(ns(session=SESSION, status="passed", actual="ok", control="reviewed: ok",
                                 observation=observation, cost_log=None), store=store_b)
    cli.cmd_verify_final(ns(session=SESSION), store=store_b)
    cli.cmd_plugin_record(ns(session=SESSION, plugin="experience", phase="searched", note=""), store=store_b)
    cli.cmd_plugin_record(ns(session=SESSION, plugin="experience", phase="skipped", note="test fixture"),
                          store=store_b)
    done = cli.cmd_resolve(ns(session=SESSION, by="user", quality=5, quality_by="user-confirmed",
                              quality_note=None, cost_log=None), store=store_b)
    assert done.ok, done.message

    row = json.loads(quality.read_text(encoding="utf-8").splitlines()[-1])
    assert row["hosts"] == [HOST_CLAUDE, HOST_OPENCODE]
    report = run_report(tmp_path, quality)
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


def test_state_dir_and_ledgers_are_the_same_under_launch_env_and_claude_env(tmp_path):
    """The launch env moves the XDG roots into the integration directory; the state dir and the ledgers the
    engine writes to must not follow them."""
    from lib import opencode_launch

    script = ("import sys; sys.path.insert(0, %r); from lib import config_root; "
              "from agentctl import cli_final; "
              "print(config_root.agentctl_state_dir()); print(cli_final.TASK_QUALITY_LOG)") % str(SCRIPTS)
    home = tmp_path / "home"
    (home / ".claude-agent").mkdir(parents=True)

    def probe(env):
        done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines()

    base = {"HOME": str(home), "PATH": os.environ["PATH"]}
    claude = probe({**base, "CLAUDE_CODE_SESSION_ID": "c"})
    integration = tmp_path / "integration"
    delta = opencode_launch.xdg_roots(integration)
    launched = probe({**base, **delta, "AGENTCTL_RUNTIME_HOST": "opencode"})
    assert launched == claude
    assert str(integration) not in "".join(launched)


def test_legacy_state_keeps_the_sticky_refusal():
    state = SessionState(session_id=SESSION, task_id=TASK)
    state.runtime_host = HOST_CLAUDE
    assert [b.get("root_session_id") for b in state.host_binds] in ([], [None])
    with pytest.raises(runtime_host.HostConflictError):
        runtime_host.bind_runtime_host(state, HOST_OPENCODE, require=True, root_session_id="the-running-root")
    take_over(state, root="the-running-root", AGENTCTL_RUNTIME_HOST="opencode")
    assert state.runtime_host == HOST_CLAUDE


def test_state_first_bound_without_a_root_id_keeps_the_sticky_refusal():
    state = SessionState(session_id=SESSION, task_id=TASK)
    runtime_host.bind_runtime_host(state, HOST_CLAUDE, require=True, root_session_id=None)
    with pytest.raises(runtime_host.HostConflictError):
        runtime_host.bind_runtime_host(state, HOST_OPENCODE, require=True, root_session_id="r1")
    take_over(state, root="r1", AGENTCTL_RUNTIME_HOST="opencode")
    assert state.runtime_host == HOST_CLAUDE


@pytest.mark.parametrize("marker", [{"AGENT_RECURSION_DEPTH": "1"}, {"AGENTCTL_OWN_SESSION": "child-engine"}])
def test_spawned_child_cannot_take_over(marker):
    state = bound_on_claude()
    with pytest.raises(runtime_host.HostConflictError):
        take_over(state, root="child-root", explicit=HOST_OPENCODE, **marker)
    take_over(state, root="child-root", AGENTCTL_RUNTIME_HOST="opencode", **marker)
    assert state.runtime_host == HOST_CLAUDE
    assert [b["root_session_id"] for b in state.host_binds] == ["root-A", "child-root"]


def test_depth_zero_root_may_take_over():
    state = bound_on_claude()
    take_over(state, root="root-B", AGENTCTL_RUNTIME_HOST="opencode", AGENT_RECURSION_DEPTH="0")
    assert state.runtime_host == HOST_OPENCODE


def test_each_bind_records_the_host_its_own_process_named():
    claude = bound_on_claude()
    assert (claude.host_binds[0]["host"], claude.host_binds[0]["ambient_host"]) == (HOST_CLAUDE, HOST_CLAUDE)
    cursor = bound_explicitly_on_cursor()
    assert (cursor.host_binds[0]["host"], cursor.host_binds[0]["ambient_host"]) == ("cursor", HOST_CLAUDE)


def test_explicit_cross_host_binding_survives_a_new_claude_root():
    state = bound_explicitly_on_cursor()
    take_over(state, root="root-B", CLAUDE_CODE_SESSION_ID="claude-b")
    assert state.runtime_host == "cursor"
    assert [b["host"] for b in state.host_binds] == ["cursor", "cursor"]


def test_explicit_cross_host_binding_survives_a_new_claude_root_saving_through_the_binding_store(
        tmp_path, monkeypatch):
    from agentctl import store as store_module
    from agentctl.cli_common import _BindingStore

    monkeypatch.setattr(store_module, "DEFAULT_ROOT", tmp_path / "states")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    saved = bound_explicitly_on_cursor()
    FileStateStore(tmp_path / "states").save(saved)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-b")
    store = _BindingStore("root-B", SESSION)
    store.save(store.load(SESSION))
    kept = FileStateStore(tmp_path / "states").load(SESSION)
    assert kept.runtime_host == "cursor"
    assert [b["root_session_id"] for b in kept.host_binds] == ["root-A", "root-B"]


def test_explicit_cross_host_binding_is_not_moved_by_a_launched_opencode_root_either():
    state = bound_explicitly_on_cursor()
    take_over(state, root="root-B", AGENTCTL_RUNTIME_HOST="opencode")
    assert state.runtime_host == "cursor"


def test_explicit_cross_host_binding_changes_by_an_explicit_host_of_a_new_root():
    state = bound_explicitly_on_cursor()
    assert take_over(state, root="root-B", explicit=HOST_CLAUDE, CLAUDE_CODE_SESSION_ID="claude-b") == HOST_CLAUDE
    assert [b["host"] for b in state.host_binds] == ["cursor", HOST_CLAUDE]


def test_a_bind_without_a_recorded_ambient_host_is_not_flipped_by_a_signal():
    state = bound_on_claude()
    del state.host_binds[-1]["ambient_host"]
    take_over(state, root="root-B", AGENTCTL_RUNTIME_HOST="opencode")
    assert state.runtime_host == HOST_CLAUDE
    assert take_over(state, root="root-C", explicit=HOST_OPENCODE) == HOST_OPENCODE


def test_host_from_launch_setting_not_model():
    state = bound_on_claude()
    take_over(state, AGENTCTL_RUNTIME_HOST="opencode", AGENT_OPENCODE_MODEL_LOW="claude-looking-model")
    assert state.runtime_host == HOST_OPENCODE
    state = bound_on_claude()
    take_over(state, ANTHROPIC_MODEL="claude-x")
    assert state.runtime_host == HOST_CLAUDE
