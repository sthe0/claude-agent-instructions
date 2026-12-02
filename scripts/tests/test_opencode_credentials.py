"""The credential convention of the OpenCode host: where a setting comes from, and that no credential is committed.

A setting resolves from the environment, then from `opencode.local.toml` under the agent home, and from nowhere
else: a file of that name in a repository, in memory or in the working directory is ignored. The key itself is
named by a variable (`opencode-credential-env`) or held in a mode-0600 file (`opencode-credential-file`), never
written into a generated config. Stdlib, `lib` and the scratch world only.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import opencode_launch_world as ow
from lib import opencode_env, opencode_host_config as hc, opencode_launch

PROVIDER = {"id": "stub", "base_url": "http://127.0.0.1:9/v1"}


@pytest.fixture
def agent_home(tmp_path, monkeypatch):
    home = tmp_path / "agent-home"
    home.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(home))
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "integration"))
    for name in (*hc.ENV_NAMES.values(), ow.CREDENTIAL_ENV):
        monkeypatch.delenv(name, raising=False)
    return home


def write_settings(home: Path, text: str) -> Path:
    path = home / hc.SETTINGS_FILE
    path.write_text(text, encoding="utf-8")
    return path


def test_precedence_env_file_repo_ignored(agent_home, tmp_path, monkeypatch):
    write_settings(agent_home, 'opencode-model-low = "from-file"\nopencode-model-high = "file-high"\n')
    decoy = tmp_path / "repo"
    decoy.mkdir()
    (decoy / hc.SETTINGS_FILE).write_text('opencode-model-low = "from-repo"\nopencode-model-medium = "repo-med"\n')
    (agent_home / "agent-memory").mkdir()
    (agent_home / "agent-memory" / hc.SETTINGS_FILE).write_text('opencode-model-medium = "memory-med"\n')
    monkeypatch.chdir(decoy)
    environ = {"AGENT_OPENCODE_MODEL_LOW": "from-env"}
    resolved = hc.resolve(environ)
    assert resolved["opencode-model-low"] == "from-env"
    assert resolved["opencode-model-high"] == "file-high"
    assert "opencode-model-medium" not in resolved
    assert hc.resolve({})["opencode-model-low"] == "from-file"


def test_source_order_is_env_then_file():
    assert hc.SOURCE_ORDER == ("env", "file")


def test_credential_file_key_env_ignored(agent_home, tmp_path):
    key = tmp_path / "key"
    key.write_text("k\n")
    key.chmod(0o600)
    write_settings(agent_home, f'opencode-credential-file = "{key}"\n')
    environ = {"AGENT_OPENCODE_CREDENTIAL_FILE": str(tmp_path / "elsewhere"), "OPENCODE_CREDENTIAL_FILE": "x"}
    assert hc.resolve(environ)["opencode-credential-file"] == str(key)
    write_settings(agent_home, "")
    assert "opencode-credential-file" not in hc.resolve(environ)


def test_stand_in_endpoint_four_settings(agent_home, monkeypatch):
    write_settings(agent_home, 'opencode-provider = {id = "stub", base_url = "http://127.0.0.1:9/v1"}\n'
                               'opencode-model-low = "m1"\nopencode-credential-env = "WORLD_STUB_KEY"\n')
    body = opencode_env.provider_config()
    entry = body["providers"]["stub"]
    assert entry["settings"]["baseURL"] == "http://127.0.0.1:9/v1"
    assert entry["settings"]["apiKey"] == "{env:WORLD_STUB_KEY}"
    assert list(entry["models"]) == ["m1"]
    assert opencode_env.model_setting("low") == "stub/m1"
    monkeypatch.setenv("AGENT_OPENCODE_MODEL_LOW", "m2")
    assert opencode_env.model_setting("low") == "stub/m2"


def test_provider_read_from_user_config_bytes_unchanged(tmp_path):
    world = ow.LaunchWorld(tmp_path, with_provider_env=False)
    assert world.install().returncode == 0
    before = world.user_config.read_bytes()
    done = world.launcher("launch", "run")
    assert done.returncode == 0, done.stderr
    assert world.user_config.read_bytes() == before
    assert world.record()["config"]["provider"] == json.loads(ow.USER_CONFIG)["provider"]


def test_provider_setting_wins_over_the_user_config(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    assert world.install().returncode == 0
    before = world.user_config.read_bytes()
    assert world.launcher("launch", "run").returncode == 0
    config = world.record()["config"]
    assert "stub" in config["providers"] and "provider" not in config
    assert world.user_config.read_bytes() == before


def test_credential_file_must_be_private(agent_home, tmp_path):
    key = tmp_path / "key"
    key.write_text("k\n")
    write_settings(agent_home, f'opencode-credential-file = "{key}"\n')
    key.chmod(0o644)
    assert "0600" in opencode_launch.credential_problem({})
    key.chmod(0o600)
    assert opencode_launch.credential_problem({}) is None


def test_credential_variable_must_be_set(agent_home):
    write_settings(agent_home, 'opencode-credential-env = "WORLD_STUB_KEY"\n')
    assert "WORLD_STUB_KEY" in opencode_launch.credential_problem({})
    assert opencode_launch.credential_problem({"WORLD_STUB_KEY": "v"}) is None


def test_the_credential_file_of_the_launch_is_a_path_the_gates_deny(tmp_path):
    world = ow.LaunchWorld(tmp_path, with_provider_env=False)
    key = world.root / "key"
    key.write_text("k\n", encoding="utf-8")
    key.chmod(0o600)
    (world.agent_home / hc.SETTINGS_FILE).write_text(
        'opencode-provider = {id = "stub", base_url = "http://127.0.0.1:9/v1"}\nopencode-model-low = "m1"\n'
        f'opencode-credential-file = "{key}"\n', encoding="utf-8")
    assert world.install().returncode == 0
    listed = world.run([sys.executable, str(ow.SCRIPTS / "opencode-gate-bridge.py"), "credential-paths"])
    assert listed.returncode == 0, listed.stderr
    assert str(key.resolve()) in json.loads(listed.stdout)
    assert world.launcher("launch", "run").returncode == 0


def test_the_credential_file_setting_is_never_read_from_the_environment(agent_home, tmp_path, monkeypatch):
    other = tmp_path / "other"
    monkeypatch.setitem(hc.ENV_NAMES, hc.CREDENTIAL_FILE_KEY, "AGENT_OPENCODE_CREDENTIAL_FILE")
    monkeypatch.setenv("AGENT_OPENCODE_CREDENTIAL_FILE", str(other))
    assert hc.CREDENTIAL_FILE_KEY in hc.FILE_ONLY_KEYS
    assert hc.CREDENTIAL_FILE_KEY not in hc.resolve()
    monkeypatch.setattr(hc, "FILE_ONLY_KEYS", frozenset())
    assert hc.resolve()[hc.CREDENTIAL_FILE_KEY] == str(other)


def test_generated_config_never_holds_the_key(tmp_path):
    world = ow.LaunchWorld(tmp_path)
    assert world.install().returncode == 0
    assert world.launcher("launch", "run").returncode == 0
    written = (world.integration / "spawns" / "launch" / "config.json").read_text(encoding="utf-8")
    assert ow.CREDENTIAL_SENTINEL not in written
    assert "{env:%s}" % ow.CREDENTIAL_ENV in written


CREDENTIAL_SHAPES = (
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"""(?i)(api[_-]?key|token|password|secret)["']?\s*[:=]\s*["'][A-Za-z0-9_\-]{16,}["']"""),
)
STAGE_BASE_REF = "refs/cognition-opencode/stage-7-done"


def _git(*argv):
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(ow.REPO), *argv], capture_output=True, text=True, env=env)


def _scanned_files():
    """The files this stage added or changed (against the stage's base ref, and uncommitted ones), plus the
    integration directory's own files. A base ref that does not resolve is a failure, not an empty scan."""
    names = set(p for p in (ow.REPO / "integrations" / "opencode").rglob("*") if p.is_file())
    for arguments in (("diff", "--name-only", STAGE_BASE_REF, "HEAD"), ("ls-files", "-m", "-o", "--exclude-standard")):
        listed = _git(*arguments)
        assert listed.returncode == 0, f"git {' '.join(arguments)} failed (does {STAGE_BASE_REF} resolve?): {listed.stderr}"
        names.update(ow.REPO / n for n in listed.stdout.splitlines() if (ow.REPO / n).is_file())
    return sorted(names)


def test_scan_fails_when_the_base_ref_does_not_resolve(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "STAGE_BASE_REF", "refs/does-not-exist/at-all")
    with pytest.raises(AssertionError, match="does-not-exist"):
        _scanned_files()


def test_added_files_denylist_scan():
    own = Path(__file__).resolve()
    hits = []
    for path in _scanned_files():
        if path == own:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        hits += [f"{path.relative_to(ow.REPO)}: {shape.pattern}" for shape in CREDENTIAL_SHAPES if shape.search(text)]
    assert hits == []


def test_no_local_settings_file_is_tracked():
    listed = _git("ls-files")
    if listed.returncode != 0:
        pytest.skip("not a git work tree")
    assert [n for n in listed.stdout.splitlines() if n.endswith(hc.SETTINGS_FILE)] == []
