"""The installer, the launch command and its environment: what they write, what they leave alone, what they carry.

Every test runs against `opencode_launch_world.LaunchWorld`: a scratch home, a stand-in OpenCode binary that
records how it was started, and an environment built from scratch (no model is reached, no credential of the
caller's is read). The probe-case tests at the end pin the adapter cases A3, A3b and A3d to the code they run.
"""
import ast
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import opencode_launch_world as ow
from lib import host_llm, opencode_env, opencode_launch, opencode_spawn
from lib import opencode_events as oe
from lib import opencode_host_config as hc
from lib.runtime_models import HOST_OPENCODE
from model_cli_path import path_with_arc_stub
from opencode_probe import adapter
from opencode_probe.adapter import c_a3b
from opencode_probe.adapter import launched as ln

TESTS = Path(__file__).resolve().parent
LITERAL_KEY = "sk-literal-sentinel-0a1b2c3d"


def git_env(world) -> dict[str, str]:
    """An environment for a `git` call that carries none of the caller's `GIT_*` variables."""
    return {"HOME": str(world.home), "PATH": path_with_arc_stub()}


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


def test_a_leading_option_without_a_verb_installs_and_a_bare_call_does_not(world):
    bare = world.run(["bash", str(ow.INSTALLER)])
    assert bare.returncode == 2 and "usage" in bare.stderr
    assert "a leading option" in bare.stderr and "means install" in bare.stderr
    assert not world.integration.exists()
    done = world.run(["bash", str(ow.INSTALLER), "--integration-dir", str(world.integration)])
    assert done.returncode == 0, done.stderr
    assert (world.integration / ".agent-opencode-integration").is_file()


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


def source_trees_digest() -> dict[str, str]:
    """The repository's `scripts/` and `integrations/` as they are, byte caches aside."""
    found = {}
    for top in ("scripts", "integrations"):
        found.update({f"{top}/{name}": digest for name, digest in ow.digest_tree(ow.REPO / top).items()
                      if "__pycache__" not in name.split("/")})
    return found


def test_install_leaves_vcs_trees_clean(world):
    repo = world.root / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    env = git_env(world)
    for argv in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run([*git, *argv], env=env, check=True, capture_output=True)
    world.work = repo
    before = source_trees_digest()
    installed(world)
    status = subprocess.run([*git, "status", "--porcelain"], env=env, capture_output=True, text=True, check=True)
    assert status.stdout == ""
    assert source_trees_digest() == before
    tracked = subprocess.run(["git", "-C", str(ow.REPO), "status", "--porcelain", "--", "scripts", "integrations"],
                             env=env, capture_output=True, text=True)
    if tracked.returncode == 0:
        assert not [line for line in tracked.stdout.splitlines() if "config-dir" in line]


def test_view_files_not_tracked(world):
    listed = subprocess.run(["git", "-C", str(ow.REPO), "ls-files"], env=git_env(world), capture_output=True,
                            text=True)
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


def installer_in(directory: Path) -> Path:
    """A copy of the installer alone in `directory/scripts`, so the repository root it computes is `directory`
    (the library it calls is found through PYTHONPATH)."""
    target = directory / "scripts" / ow.INSTALLER.name
    target.parent.mkdir(parents=True)
    shutil.copy(ow.INSTALLER, target)
    return target


def refused(done, before, world):
    assert done.returncode == 2, (done.returncode, done.stdout, done.stderr)
    assert ow.digest_tree(world.root, skip=(world.records,)) == before
    assert not world.integration.exists()


@pytest.mark.parametrize("command", ["install", "remove"])
@pytest.mark.parametrize("which", ["home", "agent-home", "above-home"])
def test_installer_refuses_a_destination_that_is_or_holds_the_home_or_the_agent_home(tmp_path, command, which):
    world = ow.LaunchWorld(tmp_path / "w")
    victim = {"home": world.home, "agent-home": world.agent_home, "above-home": world.root}[which]
    (victim / ".agent-opencode-integration").write_text("planted, so only the guard can refuse\n", encoding="utf-8")
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.run(["bash", str(ow.INSTALLER), command, "--integration-dir", str(victim)])
    refused(done, before, world)
    assert "refusing" in done.stderr


@pytest.mark.parametrize("command", ["install", "remove"])
@pytest.mark.parametrize("which", ["repo", "above-repo"])
def test_installer_refuses_a_destination_that_is_or_holds_its_repository(tmp_path, command, which):
    world = ow.LaunchWorld(tmp_path / "w")
    outer = tmp_path / "outer"
    repo = outer / "repo"
    script = installer_in(repo)
    victim = {"repo": repo, "above-repo": outer}[which]
    (victim / ".agent-opencode-integration").write_text("planted\n", encoding="utf-8")
    before = ow.digest_tree(outer)
    done = world.run(["bash", str(script), command, "--integration-dir", str(victim)])
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert ow.digest_tree(outer) == before
    assert "refusing" in done.stderr


def test_installer_refuses_the_agent_home_named_through_the_environment(world):
    (world.agent_home / ".agent-opencode-integration").write_text("planted, so only the guard can refuse\n",
                                                                  encoding="utf-8")
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.install(AGENT_OPENCODE_HOME=str(world.agent_home))
    refused(done, before, world)
    assert "is, or contains" in done.stderr


def test_installer_refuses_the_home_even_when_it_carries_the_marker(world):
    (world.home / ".agent-opencode-integration").write_text("planted, so only the guard can refuse\n",
                                                            encoding="utf-8")
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.run(["bash", str(ow.INSTALLER), "remove", "--integration-dir", str(world.home)])
    refused(done, before, world)
    assert "is, or contains" in done.stderr


def test_installer_refuses_the_filesystem_root(world):
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.run(["bash", str(ow.INSTALLER), "install", "--integration-dir", "/"])
    refused(done, before, world)
    assert "is, or contains" in done.stderr


def test_installer_refuses_a_non_empty_directory_it_did_not_make(world):
    stranger = world.root / "stranger"
    stranger.mkdir()
    (stranger / "mine.txt").write_text("mine\n", encoding="utf-8")
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.install("--integration-dir", str(stranger))
    refused(done, before, world)
    assert "not empty" in done.stderr


def test_installer_installs_into_an_empty_existing_directory(world):
    empty = world.root / "empty"
    empty.mkdir()
    done = world.install("--integration-dir", str(empty))
    assert done.returncode == 0, done.stderr
    assert (empty / ".agent-opencode-integration").is_file()


@pytest.mark.parametrize("spelling", ["", "/", "/."])
@pytest.mark.parametrize("command", ["install", "remove"])
def test_installer_refuses_a_symbolic_link_destination(world, command, spelling):
    target = world.root / "target"
    target.mkdir()
    (target / ".agent-opencode-integration").write_text("planted\n", encoding="utf-8")
    (target / "keep.txt").write_text("keep\n", encoding="utf-8")
    link = world.root / "link"
    link.symlink_to(target)
    before = ow.digest_tree(world.root, skip=(world.records,))
    done = world.run(["bash", str(ow.INSTALLER), command, "--integration-dir", f"{link}{spelling}"])
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "symbolic link" in done.stderr
    assert ow.digest_tree(world.root, skip=(world.records,)) == before
    assert link.is_symlink()


def _running_with_connection(world):
    running = world.serve()
    connection = running.wait_for_connection()
    assert connection is not None
    for _ in range(200):
        served = world.record("serve.json")
        if served:
            return running, served["pid"]
        time.sleep(0.05)
    running.kill()
    raise AssertionError("the stand-in server never recorded its start")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT])
def test_serve_connection_removed_and_server_stopped_on_signal(world, number):
    installed(world)
    running, server_pid = _running_with_connection(world)
    try:
        assert running.connection.is_file()
        running.proc.send_signal(number)
        running.proc.communicate(timeout=30)
    finally:
        running.kill()
    assert running.proc.returncode == 128 + int(number)
    assert not running.connection.exists()
    for _ in range(100):
        if not _alive(server_pid):
            break
        time.sleep(0.05)
    assert not _alive(server_pid)


def test_launch_refuses_a_literal_api_key_and_names_the_two_settings(tmp_path):
    world = ow.LaunchWorld(tmp_path, with_provider_env=False)
    world.user_config.write_text(json.dumps({"provider": {"theirs": {
        "options": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": LITERAL_KEY}}}}), encoding="utf-8")
    installed(world)
    for command in ("launch", "export"):
        done = world.launcher(command, "run") if command == "launch" else world.launcher(command)
        assert done.returncode == 2, (command, done.stderr)
        assert "opencode-credential-env" in done.stderr and "opencode-credential-file" in done.stderr
        assert LITERAL_KEY not in done.stdout and LITERAL_KEY not in done.stderr
    assert world.record() is None
    leaked = [name for name in ow.digest_tree(world.root, skip=(world.home, world.records))
              if LITERAL_KEY.encode() in (world.root / name).read_bytes()]
    assert leaked == []
    assert not (world.integration / "spawns" / "launch" / "config.json").exists()


def test_launch_accepts_a_provider_that_names_its_key_by_reference(tmp_path):
    world = ow.LaunchWorld(tmp_path, with_provider_env=False)
    world.user_config.write_text(json.dumps({"provider": {"theirs": {
        "options": {"baseURL": "http://127.0.0.1:9/v1", "apiKey": "{env:THEIR_KEY}"}}}}), encoding="utf-8")
    installed(world)
    done = world.launcher("launch", "run")
    assert done.returncode == 0, done.stderr
    assert world.record()["config"]["provider"]["theirs"]["options"]["apiKey"] == "{env:THEIR_KEY}"


def test_a_named_credential_setting_makes_the_literal_key_in_the_user_config_irrelevant(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    world.user_config.write_text(json.dumps({"provider": {"theirs": {"options": {"apiKey": LITERAL_KEY}}}}),
                                 encoding="utf-8")
    installed(world)
    done = world.launcher("launch", "run")
    assert done.returncode == 0, done.stderr
    assert LITERAL_KEY not in json.dumps(world.record()["config"])


@pytest.mark.parametrize("block, expected", [
    ({"a": {"options": {"apiKey": "sk-x"}}}, True),
    ({"a": {"options": {"api_key": "sk-x"}}}, True),
    ({"a": {"options": {"APIKEY": "sk-x"}}}, True),
    ({"a": [{"settings": {"apiKey": "sk-x"}}]}, True),
    ({"a": {"options": {"apiKey": "{env:NAME}"}}}, False),
    ({"a": {"options": {"apiKey": "{file:/p/k}"}}}, False),
    ({"a": {"options": {"apiKey": "prefix{env:NAME}"}}}, True),
    ({"a": {"options": {"baseURL": "http://x"}}}, False),
    ({"a": {"options": {"apiKey": None}}}, False),
    (None, False),
])
def test_has_literal_key(block, expected):
    assert opencode_env.has_literal_key(block) is expected


def test_launch_refuses_a_missing_credential_file_without_a_traceback(tmp_path):
    world = ow.LaunchWorld(tmp_path, with_provider_env=False)
    absent = world.root / "no-such-key"
    (world.agent_home / hc.SETTINGS_FILE).write_text(
        'opencode-provider = {id = "stub", base_url = "http://127.0.0.1:9/v1"}\n'
        'opencode-model-low = "m1"\n'
        f'opencode-credential-file = "{absent}"\n', encoding="utf-8")
    installed(world)
    done = world.launcher("launch", "run")
    assert done.returncode == 2
    assert re.search(r"credential file .* is not readable", done.stderr)
    assert "Traceback" not in done.stderr
    assert world.record() is None


def test_the_launch_and_a_spawned_child_build_their_environment_in_one_function(world, monkeypatch):
    calls = []
    real = opencode_env.session_env

    def recording(base, **kwargs):
        calls.append(kwargs)
        return real(base, **kwargs)

    monkeypatch.setattr(opencode_env, "session_env", recording)
    integration = world.integration
    delta = opencode_launch.env_delta(integration, "1.2.3", {})
    layout = opencode_spawn.spawn_layout("abc", integration)
    child = opencode_spawn.child_env({}, layout, "bridge-path")
    assert len(calls) == 2
    shared = (oe.RUNTIME_HOST_ENV, oe.INTEGRATION_ENV, oe.GATE_BRIDGE_ENV, oe.GATE_PYTHON_ENV,
              oe.LAUNCH_STATE_HOME_ENV, opencode_env.DISABLE_AUTOUPDATE, *oe.PROJECT_CONFIG_OFF)
    assert child[oe.RUNTIME_HOST_ENV] == delta[oe.RUNTIME_HOST_ENV] == HOST_OPENCODE
    for name in shared:
        assert name in child and name in delta, name
    assert {name: child[name] for name in shared if name != oe.GATE_BRIDGE_ENV} == \
        {name: delta[name] for name in shared if name != oe.GATE_BRIDGE_ENV}


def test_launching_state_home_takes_the_carried_value_then_xdg_then_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    carried, xdg = str(tmp_path / "carried"), str(tmp_path / "xdg")
    env = {oe.LAUNCH_STATE_HOME_ENV: carried, "XDG_STATE_HOME": xdg}
    assert opencode_env.launching_state_home(env) == carried
    assert opencode_env.launching_state_home({"XDG_STATE_HOME": xdg}) == xdg
    assert opencode_env.launching_state_home({oe.LAUNCH_STATE_HOME_ENV: "relative", "XDG_STATE_HOME": xdg}) == xdg
    assert opencode_env.launching_state_home({"XDG_STATE_HOME": "relative"}) == str(tmp_path / "home" / ".local" / "state")
    assert opencode_env.launching_state_home({}) == str(tmp_path / "home" / ".local" / "state")


def test_launching_state_home_passes_over_a_value_inside_an_integration_directory(tmp_path, monkeypatch):
    from lib import config_root

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    default = str(tmp_path / "home" / ".local" / "state")
    outside = str(tmp_path / "xdg")
    custom, child = tmp_path / "custom-integration", tmp_path / "child-integration"
    named = {oe.INTEGRATION_ENV: str(custom), oe.CHILD_INTEGRATION_ENV: str(child)}
    for inside in (custom / "xdg-state", child / "spawns" / "abc" / "state", config_root.agent_home() / "opencode" / "xdg-state"):
        assert opencode_env.launching_state_home({**named, "XDG_STATE_HOME": str(inside)}) == default
        assert opencode_env.launching_state_home({**named, oe.LAUNCH_STATE_HOME_ENV: str(inside),
                                                  "XDG_STATE_HOME": outside}) == outside
    assert opencode_env.launching_state_home({**named, "XDG_STATE_HOME": outside}) == outside


def test_launch_and_child_record_the_state_home_of_the_launching_process(world, tmp_path):
    launching = str(tmp_path / "launching-state")
    delta = opencode_launch.env_delta(world.integration, "1.2.3", {"XDG_STATE_HOME": launching})
    assert delta[oe.LAUNCH_STATE_HOME_ENV] == launching
    assert delta["XDG_STATE_HOME"] == str(world.integration / "xdg-state")
    inside = {"XDG_STATE_HOME": delta["XDG_STATE_HOME"], oe.LAUNCH_STATE_HOME_ENV: launching}
    assert opencode_launch.env_delta(world.integration, "1.2.3", inside)[oe.LAUNCH_STATE_HOME_ENV] == launching
    layout = opencode_spawn.spawn_layout("abc", world.integration)
    from_claude = opencode_spawn.child_env({"XDG_STATE_HOME": launching}, layout, "bridge-path")
    from_opencode = opencode_spawn.child_env(inside, layout, "bridge-path")
    for child in (from_claude, from_opencode):
        assert child[oe.LAUNCH_STATE_HOME_ENV] == launching
        assert child["XDG_STATE_HOME"] == str(layout.directory / "state")


def test_launcher_passes_the_launching_state_home_to_the_session(world, tmp_path):
    installed(world)
    launching = str(tmp_path / "launching-state")
    done = world.launcher("launch", "run", XDG_STATE_HOME=launching)
    assert done.returncode == 0, done.stderr
    env = world.record()["env"]
    assert env[oe.LAUNCH_STATE_HOME_ENV] == launching
    assert env["XDG_STATE_HOME"] == str(world.integration / "xdg-state")


def test_evidence_dir_of_an_opencode_session_lies_outside_the_agent_home(tmp_path, monkeypatch):
    from agentctl import cli_common
    from lib import config_root

    # Model the active profile in the test. A plain shell on a migrated
    # machine may resolve the two roots to different directories.
    for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_AGENT_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "agent-home"))
    assert cli_common.LAUNCH_STATE_HOME_ENV == oe.LAUNCH_STATE_HOME_ENV
    monkeypatch.delenv(cli_common.EVIDENCE_ROOT_ENV, raising=False)
    monkeypatch.setenv("AGENTCTL_SCRATCH_ROOTS", str(tmp_path / "no-scratch-here"))
    launching = tmp_path / "launching-state"
    session_xdg = config_root.agent_home() / "opencode" / "xdg-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(session_xdg))
    monkeypatch.delenv(cli_common.LAUNCH_STATE_HOME_ENV, raising=False)
    with pytest.raises(cli_common.EvidenceDirError, match="refused"):
        cli_common._evidence_session_dir("ses", "stage-1")
    monkeypatch.setenv(cli_common.LAUNCH_STATE_HOME_ENV, str(launching))
    assert cli_common._evidence_session_dir("ses", "stage-1") == launching / "agentctl-evidence" / "ses" / "stage-1"
    monkeypatch.setenv(cli_common.LAUNCH_STATE_HOME_ENV, "relative/state")
    with pytest.raises(cli_common.EvidenceDirError, match="refused"):
        cli_common._evidence_session_dir("ses", "stage-1")
    override = tmp_path / "override"
    monkeypatch.setenv(cli_common.LAUNCH_STATE_HOME_ENV, str(launching))
    monkeypatch.setenv(cli_common.EVIDENCE_ROOT_ENV, str(override))
    assert cli_common._evidence_session_dir("ses", "stage-1") == override / "ses" / "stage-1"


def test_evidence_dir_under_a_scratch_root_is_still_refused_with_the_launching_state_home(tmp_path, monkeypatch):
    from agentctl import cli_common

    monkeypatch.delenv(cli_common.EVIDENCE_ROOT_ENV, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "elsewhere"))
    monkeypatch.setenv(cli_common.LAUNCH_STATE_HOME_ENV, str(tmp_path))
    with pytest.raises(cli_common.EvidenceDirError, match="scratch root"):
        cli_common._evidence_session_dir("ses", "stage-1")


def test_a_single_call_argv_reaches_the_launch_with_the_single_call_agent(world, monkeypatch):
    installed(world)
    monkeypatch.setenv("PATH", world.env()["PATH"])
    argv = host_llm.build_launch_argv(HOST_OPENCODE, "stub/m1")
    assert argv[0] == str(world.binary)
    done = world.launcher("launch", *argv[1:])
    assert done.returncode == 0, done.stderr
    recorded = world.record()["argv"]
    assert recorded[recorded.index("--agent") + 1] == "agent-single-call"
    assert recorded[recorded.index("--model") + 1] == "stub/m1"


@pytest.mark.opencode_credential
@pytest.mark.skipif(os.environ.get("AGENT_OPENCODE_CREDENTIAL_TESTS") != "1",
                    reason="opencode live: credential test of this machine's real provider settings: "
                           "set AGENT_OPENCODE_CREDENTIAL_TESTS=1")
def test_preflight_against_per_machine_provider():
    """The credential convention as this machine has it: a provider resolves and the credential check passes.
    Reads the settings and names no value."""
    assert opencode_env.provider_config() is not None
    assert opencode_launch.credential_problem(os.environ) is None


def test_a3b_unobserved_when_install_outside_stand_in(tmp_path):
    root = tmp_path / "run"
    (root / "home").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "opencode"
    inside = root / "home" / ".claude-agent" / "opencode"
    assert c_a3b.unobserved_reason(root, outside)
    assert not c_a3b.unobserved_reason(root, inside)


class _Root:
    """What `launched.manifest` reads of a harness world: a root and an environment."""

    def __init__(self, root: Path, env: dict[str, str]):
        self.root, self.env = root, env


@pytest.fixture
def seeded_layers(tmp_path):
    """The probe world's layered sources on disk, and the view generator's manifest of them."""
    root = tmp_path / "run"
    for relative, text in ln.marker_files().items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    integration = root / ln.INTEGRATION
    integration.mkdir()
    (integration / "config-dir.layers.json").write_text(json.dumps([str(p) for p in ln.layer_roots(root)]))
    env = {"PATH": path_with_arc_stub(), "HOME": str(root / "home"), "CLAUDE_AGENT_HOME": str(root / ln.AGENT_HOME),
           "AGENT_OPENCODE_HOME": str(integration)}
    return _Root(root, env), integration


def test_probe_manifest_carries_every_seeded_member(seeded_layers):
    world, integration = seeded_layers
    members = ln.manifest(world, integration)
    assert ln.members_missing(members) == []
    assert {ln.member_key(m) for m in members} >= set(ln.seeded_members())
    assert {m["layer"] for m in members} == set(range(len(ln.LAYER_NAMES) + 1))
    assert {"rules", "import", "memory-index", "skill", "agent"} <= {m["kind"] for m in members}
    assert any(m["name"].startswith("specializations/") for m in members if m["kind"] == "skill")


def test_probe_manifest_names_a_seeded_source_the_generator_dropped(seeded_layers):
    world, integration = seeded_layers
    (world.root / ln.layer_base(2) / "agents" / "a3-agent-l2.md").unlink()
    assert ln.members_missing(ln.manifest(world, integration)) == ["L2:agent:a3-agent-l2.md"]


def test_probe_member_seen_only_with_its_own_marker(seeded_layers):
    world, integration = seeded_layers
    members = ln.manifest(world, integration)
    text = " ".join(ln.member_marker(*key) for key in ln.seeded_members())
    assert all(ln.members_seen(text, members).values())
    lost = ln.member_marker(3, "skill", "specializations/a3-role-l3")
    seen = ln.members_seen(text.replace(lost, ""), members)
    assert [name for name, found in seen.items() if not found] == ["L3:skill:specializations/a3-role-l3"]
    assert not any(ln.members_seen("", members).values())


def test_probe_support_file_is_checked_in_the_view_and_not_by_a_model_marker(seeded_layers):
    world, integration = seeded_layers
    layers = [item for layer in ln.layer_roots(world.root) for item in ("--layer-root", str(layer))]
    built = subprocess.run([sys.executable, str(ow.REPO / "scripts" / "opencode-view.py"), "build",
                            "--integration-dir", str(integration), *layers],
                           env={**world.env, "PYTHONPATH": str(ow.REPO / "scripts")},
                           capture_output=True, text=True, timeout=120)
    assert built.returncode == 0, built.stderr
    members = ln.manifest(world, integration)
    carried = ln.support_carried(integration, members)
    assert sorted(carried) == [f"L{index}:skill-support:specializations/_shared/a3-support-l{index}.md"
                               for index in range(len(ln.LAYER_NAMES) + 1)]
    assert all(carried.values())
    assert not any("skill-support" in name for name in ln.members_seen("", members))
    (integration / "config-dir" / "skills" / "specializations" / "_shared" / "a3-support-l2.md").unlink()
    lost = ln.support_carried(integration, members)
    assert [name for name, found in lost.items() if not found] == ["L2:skill-support:specializations/_shared/a3-support-l2.md"]


def test_probe_markers_are_distinct_per_member():
    markers = [ln.member_marker(*key) for key in ln.seeded_members()]
    assert len(set(markers)) == len(markers)


def test_probe_bound_host_reads_the_engine_state(tmp_path):
    state = tmp_path / ln.AGENT_HOME / "agentctl" / "state"
    state.mkdir(parents=True)
    assert ln.bound_host(tmp_path, "s") is None
    (state / "s.json").write_text(json.dumps({"runtime_host": "opencode", "host_binds": [{"host": "opencode"}]}))
    assert ln.bound_host(tmp_path, "s") == {"runtime_host": "opencode", "binds": ["opencode"]}


def test_a3_scenario_runs_the_engine_classify_through_the_shell():
    from opencode_probe.adapter import c_a3

    steps = c_a3.scenario()["models"]["m1"]
    commands = [call["arguments"]["command"] for step in steps for call in step.get("tool_calls", [])]
    assert any("agentctl-cli.py classify" in command and c_a3.SESSION in command for command in commands)


def test_a3b_requires_the_global_opencode_agents_marker_absent_and_the_claude_global_file_is_a_positive():
    assert c_a3b.GLOBAL_AGENTS_PATH in c_a3b.FILES
    assert c_a3b.FILES[c_a3b.GLOBAL_AGENTS_PATH].strip() == c_a3b.GLOBAL_AGENTS_MARKER
    assert c_a3b.GLOBAL_AGENTS_MARKER != c_a3b.STAND_IN_RULES
    assert not any(c_a3b.not_loaded("nothing of either").values())
    assert c_a3b.not_loaded(f"x {c_a3b.GLOBAL_AGENTS_MARKER} y") == {"global_opencode_agents": True}
    assert c_a3b.not_loaded(f"x {c_a3b.STAND_IN_RULES} y") == {"global_opencode_agents": False}
    assert not any(c_a3b.not_loaded(None).values())


def test_a3b_debug_calls_are_the_ones_opencode_2_3_2_accepts():
    assert set(c_a3b.DEBUG_COMMANDS) == {"config", "paths", "agents"}
    assert c_a3b.DEBUG_COMMANDS["paths"] == ()
    assert all(flags == ("--standalone",) for name, flags in c_a3b.DEBUG_COMMANDS.items() if name != "paths")


def test_adapter_subject_files_include_launch_path():
    named = set(adapter.SUBJECT_FILES)
    for path in ("scripts/opencode-launchers.sh", "scripts/install-opencode-host.sh", "scripts/opencode-view.py",
                 "scripts/lib/opencode_launch.py", "scripts/lib/opencode_host_config.py",
                 "scripts/lib/opencode_env.py", "scripts/lib/opencode_spawn.py",
                 "scripts/agentctl/cli_session.py", "scripts/agentctl/cli_plan.py", "scripts/agentctl/state.py",
                 "integrations/opencode/config.template.json"):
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
