"""The installer, the launch command and its environment: what they write, what they leave alone, what they carry.

Every test runs against `opencode_launch_world.LaunchWorld`: a scratch home, a stand-in OpenCode binary that
records how it was started, and an environment built from scratch (no model is reached, no credential of the
caller's is read). The probe-case tests at the end pin the adapter cases A3, A3b and A3d to the code they run.
"""
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import opencode_launch_world as ow
from lib import opencode_env
from model_cli_path import path_with_arc_stub
from opencode_probe import adapter
from opencode_probe.adapter import c_a3b

TESTS = Path(__file__).resolve().parent


@pytest.fixture
def world(tmp_path):
    return ow.LaunchWorld(tmp_path)


def installed(world):
    done = world.install()
    assert done.returncode == 0, done.stderr
    return world


def test_install_only_writes_integration_dir(world):
    before = ow.digest_tree(world.root, skip=(world.integration, world.records))
    done = world.install()
    assert done.returncode == 0, done.stderr
    assert ow.digest_tree(world.root, skip=(world.integration, world.records)) == before
    assert (world.integration / ".agent-opencode-integration").is_file()
    assert (world.integration / "agent-gates" / "agent-gates.ts").is_file()
    assert (world.integration / "config-dir" / "AGENTS.md").is_file()
    assert world.user_config.read_text(encoding="utf-8") == ow.USER_CONFIG


def test_remove_only_deletes_integration_dir(world):
    installed(world)
    bystander = world.root / "bystander.txt"
    bystander.write_text("mine\n", encoding="utf-8")
    before = ow.digest_tree(world.root, skip=(world.integration, world.records))
    done = world.remove()
    assert done.returncode == 0, done.stderr
    assert not world.integration.exists()
    assert ow.digest_tree(world.root, skip=(world.integration, world.records)) == before


def test_remove_refuses_a_directory_the_installer_did_not_make(world):
    stranger = world.root / "stranger"
    stranger.mkdir()
    (stranger / "keep.txt").write_text("keep\n", encoding="utf-8")
    done = world.remove("--integration-dir", str(stranger))
    assert done.returncode == 1
    assert (stranger / "keep.txt").is_file()


def test_launch_leaves_user_config(world):
    installed(world)
    before = ow.digest_tree(world.home)
    done = world.launcher("launch", "run", "hello")
    assert done.returncode == 0, done.stderr
    assert ow.digest_tree(world.home) == before
    assert world.record() is not None


def test_install_leaves_vcs_trees_clean(world):
    repo = world.root / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    env = {"HOME": str(world.home), "PATH": path_with_arc_stub()}
    for argv in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run([*git, *argv], env=env, check=True, capture_output=True)
    installed(world)
    status = subprocess.run([*git, "status", "--porcelain"], env=env, capture_output=True, text=True, check=True)
    assert status.stdout == ""


def test_view_files_not_tracked():
    listed = subprocess.run(["git", "-C", str(ow.REPO), "ls-files"], capture_output=True, text=True)
    if listed.returncode != 0:
        pytest.skip("not a git work tree")
    generated = [name for name in listed.stdout.splitlines()
                 if "config-dir" in name.split("/") or name.endswith(".agent-opencode-integration")]
    assert generated == []


def test_launch_sets_runtime_host_marker(world):
    installed(world)
    world.launcher("launch", "run", "hello")
    env = world.record()["env"]
    assert env["AGENTCTL_RUNTIME_HOST"] == "opencode"
    assert env["AGENT_OPENCODE_HOME"] == str(world.integration)
    assert env["OPENCODE_CONFIG_DIR"] == str(world.integration / "config-dir")
    assert env["XDG_CONFIG_HOME"].startswith(str(world.integration))


def test_launch_drops_claude_session_id(world):
    installed(world)
    world.launcher("launch", "run", **ow.inherited())
    env = world.record()["env"]
    assert "CLAUDE_CODE_SESSION_ID" not in env
    assert "AGENTCTL_HARNESS_SESSION_ID" not in env


def test_launch_env_single_calls_use_agent_single_call(world):
    installed(world)
    world.launcher("launch", "run")
    content = json.loads(world.record()["env"]["OPENCODE_CONFIG_CONTENT"])
    assert list(content["agents"]) == [opencode_env.AGENT_NAME] == ["agent-single-call"]
    assert content["agents"]["agent-single-call"]


def test_launch_config_is_private_and_names_the_integration_plugin(world):
    installed(world)
    world.launcher("launch", "run")
    seen = world.record()
    assert seen["config_mode"] == 0o600
    assert seen["config"]["plugins"] == [f"file://{world.integration}/agent-gates"]


def test_template_references_plugin_by_integration_path():
    template = json.loads((ow.REPO / "integrations" / "opencode" / "config.template.json").read_text("utf-8"))
    assert template["plugins"] == ["file://{integration}/agent-gates"]
    assert "provider" not in template


def test_env_export_matches_launch_env(world):
    installed(world)
    done = world.launcher("export")
    assert done.returncode == 0, done.stderr
    unset, assigned = ow.exported(done.stdout)
    world.launcher("launch", "run")
    env = world.record()["env"]
    assert unset == ["CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID"]
    assert assigned and all(env[name] == value for name, value in assigned.items())


def test_launch_refuses_without_install(world):
    done = world.launcher("launch", "run")
    assert done.returncode == 2
    assert "not installed" in done.stderr
    assert world.record() is None


def test_launch_refuses_a_binary_of_another_version(tmp_path):
    other = ow.LaunchWorld(tmp_path, version="0.0.1")
    installed(other)
    done = other.launcher("launch", "run")
    assert done.returncode == 2
    assert "pin" in done.stderr
    assert other.record() is None


def test_launch_refuses_without_a_provider(tmp_path):
    bare = ow.LaunchWorld(tmp_path, with_provider_env=False)
    bare.user_config.write_text("{}\n", encoding="utf-8")
    installed(bare)
    done = bare.launcher("launch", "run")
    assert done.returncode == 2
    assert "provider" in done.stderr


def test_serve_start_carries_port_and_password(world):
    installed(world)
    running = world.serve()
    try:
        connection = running.wait_for_connection()
        assert connection is not None
        record_ = None
        for _ in range(100):
            record_ = world.record("serve.json")
            if record_:
                break
            import time
            time.sleep(0.05)
        assert record_["argv"][:5] == ["serve", "--hostname", "127.0.0.1", "--port", str(connection["port"])]
        assert record_["password_in_env"] is True
    finally:
        running.release()
        running.kill()


def test_serve_writes_connection_file_0600(world):
    installed(world)
    running = world.serve()
    try:
        connection = running.wait_for_connection()
        assert set(connection) == {"host", "port", "password"}
        assert connection["host"] == "127.0.0.1" and isinstance(connection["port"], int) and connection["password"]
        assert (running.connection.stat().st_mode & 0o777) == 0o600
        code, out, err = running.release()
    finally:
        running.kill()
    assert code == 0, err
    assert not running.connection.exists()


def test_serve_connection_file_path_is_a_setting(world):
    installed(world)
    target = world.root / "elsewhere" / "conn.json"
    running = world.serve("--connection-file", str(target))
    try:
        assert running.wait_for_connection() is not None
        assert target.is_file()
    finally:
        running.release()
        running.kill()
    assert not target.exists()


def test_serve_password_absent_from_logs_and_records(world):
    installed(world)
    running = world.serve()
    try:
        password = running.wait_for_connection()["password"]
        _, out, err = running.release()
    finally:
        running.kill()
    assert password not in out and password not in err
    assert "<redacted>" in out
    leaked = [name for name, digest in ow.digest_tree(world.root, skip=(world.records,)).items()
              if password.encode() in (world.root / name).read_bytes()]
    assert leaked == []
    served = world.record("serve.json")
    assert password not in json.dumps(served)


def test_serve_password_the_server_prints_is_the_one_in_the_file(world):
    installed(world)
    printed = "printed-by-server-77"
    running = world.serve(FAKE_PRINTED_PASSWORD=printed)
    try:
        connection = running.wait_for_connection()
        _, out, _ = running.release()
    finally:
        running.kill()
    assert connection["password"] == printed
    assert printed not in out


def test_serve_without_a_printed_password_falls_back_to_the_launchers(world, monkeypatch):
    from lib import opencode_launch

    path = world.root / "conn.json"
    writer = opencode_launch.ConnectionWriter(path, 4242, "launcher-pw")
    monkeypatch.setattr(opencode_launch, "PASSWORD_WAIT_S", 0.05)
    sink = []

    class Sink:
        def write(self, text):
            sink.append(text)

        def flush(self):
            pass

    opencode_launch.filter_output(iter(["server listening on x\n", "tail launcher-pw\n"]), Sink(), writer, "launcher-pw")
    import time
    deadline = time.time() + 5
    while not path.exists() and time.time() < deadline:
        time.sleep(0.02)
    assert json.loads(path.read_text(encoding="utf-8")) == {"host": "127.0.0.1", "port": 4242, "password": "launcher-pw"}
    assert "launcher-pw" not in "".join(sink)


def test_credential_sentinel_absent_from_written_state(world):
    installed(world)
    world.launcher("launch", "run")
    leaked = [name for name in ow.digest_tree(world.root, skip=(world.records,))
              if ow.CREDENTIAL_SENTINEL.encode() in (world.root / name).read_bytes()]
    assert leaked == []


def test_a3b_unobserved_when_install_outside_stand_in(tmp_path):
    root = tmp_path / "run"
    (root / "home").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "opencode"
    inside = root / "home" / ".claude-agent" / "opencode"
    assert c_a3b.unobserved_reason(root, outside)
    assert not c_a3b.unobserved_reason(root, inside)


def test_adapter_subject_files_include_launch_path():
    named = set(adapter.SUBJECT_FILES)
    for path in ("scripts/opencode-launchers.sh", "scripts/install-opencode-host.sh", "scripts/opencode-view.py",
                 "scripts/lib/opencode_launch.py", "scripts/lib/opencode_host_config.py",
                 "scripts/lib/opencode_env.py", "integrations/opencode/config.template.json"):
        assert path in named
        assert (ow.REPO / path).is_file()


def test_launch_cases_rest_on_the_deny_only_where_the_row_denies():
    from opencode_probe.adapter import c_a3, c_a3d

    assert getattr(c_a3d, "REST_ON_PLUGIN_DENY", False) is True
    assert getattr(c_a3, "REST_ON_PLUGIN_DENY", False) is False
    assert getattr(c_a3b, "REST_ON_PLUGIN_DENY", False) is False


def test_expected_nodes_exist():
    names = {
        "test_opencode_credentials.py": {"test_precedence_env_file_repo_ignored"},
        "test_host_takeover.py": {"test_host_change_of_running_session_refused"},
        "test_opencode_install.py": {"test_install_only_writes_integration_dir"},
    }
    for file, wanted in names.items():
        tree = ast.parse((TESTS / file).read_text(encoding="utf-8"))
        found = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        assert wanted <= found, (file, wanted - found)
    assert re.fullmatch(r"\d+\.\d+\.\d+", ow.pinned_version())
    assert sys.version_info >= (3, 11)
