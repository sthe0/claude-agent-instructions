"""A scratch machine for the launch, install, view and credential tests of the OpenCode host.

`LaunchWorld` builds a home with a user OpenCode config, an agent home with one marker of each kind of
instruction the view carries, a stand-in OpenCode binary (it answers `--version`, records what it was started with
and, as `serve`, prints a listening line and a password line and waits for a release file), a probe-state
directory with a harness run root that holds the agent home (where the launch's probe-record check is waived) and a
stand-in provider named through the environment settings. Every child gets an environment built from scratch, so
nothing of the test process's own (git, Python, credential) variables reaches it. Stdlib and `opencode_probe` only.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from model_cli_path import path_with_arc_stub

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent
INSTALLER = SCRIPTS / "install-opencode-host.sh"
VIEW = SCRIPTS / "opencode-view.py"
LAUNCHERS = SCRIPTS / "opencode-launchers.sh"
HARNESS_MARKER = "probe-run"
CREDENTIAL_ENV = "WORLD_STUB_KEY"
CREDENTIAL_SENTINEL = "sk-world-sentinel-4f9c2d71"
RELEASE_FILE = "release"
MARKERS = {
    "rules": "WORLD-RULES-MARKER",
    "memory-index": "WORLD-MEMORY-INDEX-MARKER",
    "project-memory": "WORLD-PROJECT-MEMORY-MARKER",
    "skill": "WORLD-SKILL-MARKER",
    "agent": "WORLD-AGENT-MARKER",
}
USER_CONFIG = '{"provider": {"theirs": {"npm": "x", "options": {"baseURL": "http://127.0.0.1:9/v1"}}}}\n'

FAKE_OPENCODE = """#!{python}
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("opencode v" + {version!r})
    sys.exit(0)
record = Path(os.environ["FAKE_RECORD"])
config = Path(os.environ["OPENCODE_CONFIG"])
serving = args[:1] == ["serve"]
password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
env = {{k: v for k, v in os.environ.items() if k != "OPENCODE_SERVER_PASSWORD"}}
(record / ("serve.json" if serving else "launch.json")).write_text(json.dumps({{
    "argv": args, "env": env, "cwd": os.getcwd(), "password_in_env": bool(password), "pid": os.getpid(),
    "config": json.loads(config.read_text()) if config.is_file() else None,
    "config_mode": (config.stat().st_mode & 0o777) if config.is_file() else None,
}}))
if serving:
    port = args[args.index("--port") + 1]
    print("server listening on http://127.0.0.1:" + port, flush=True)
    shown = os.environ.get("FAKE_PRINTED_PASSWORD") or password
    if os.environ.get("FAKE_PRINT_PASSWORD", "1") == "1":
        print("server password " + shown, flush=True)
    print("shell route secret echo " + shown, flush=True)
    release = record / {release!r}
    deadline = time.time() + 60
    while not release.exists() and time.time() < deadline:
        time.sleep(0.05)
"""


def digest_tree(root: Path, skip: tuple[Path, ...] = ()) -> dict[str, str]:
    """{relative path: sha256} of every regular file below `root`, except those below a path of `skip`."""
    found = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file() and not any(path.is_relative_to(s) for s in skip):
            found[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def pinned_version() -> str:
    from opencode_probe import core

    return str(core.read_pin()["version"])


class LaunchWorld:
    def __init__(self, root: Path, *, version: str | None = None, with_provider_env: bool = True):
        self.root = Path(root)
        self.home = self.root / "home"
        self.state = self.root / "state"
        run_root = self.state / "runs" / "root.scratch"
        run_root.mkdir(parents=True)
        (run_root / HARNESS_MARKER).write_text("probe run root\n", encoding="utf-8")
        self.agent_home = run_root / "agent-home"
        self.integration = self.root / "integration"
        self.bin = self.root / "bin"
        self.records = self.root / "records"
        self.work = self.root / "work"
        self.user_config = self.home / ".config" / "opencode" / "opencode.json"
        for directory in (self.home, self.bin, self.records, self.work, self.user_config.parent):
            directory.mkdir(parents=True, exist_ok=True)
        self.user_config.write_text(USER_CONFIG, encoding="utf-8")
        self._agent_home_files()
        binary = self.bin / "opencode"
        binary.write_text(FAKE_OPENCODE.format(python=sys.executable, version=version or pinned_version(),
                                               release=RELEASE_FILE), encoding="utf-8")
        binary.chmod(0o755)
        self.binary = binary
        self.with_provider_env = with_provider_env

    def _agent_home_files(self) -> None:
        files = {
            "CLAUDE.md": f"{MARKERS['rules']}\n@~/.claude-agent/memory-global/MEMORY.md\n",
            "memory-global/MEMORY.md": f"{MARKERS['memory-index']}\n",
            "agent-memory/MEMORY.md": f"{MARKERS['project-memory']}\n",
            "skills/world-skill/SKILL.md":
                f"---\nname: world-skill\ndescription: {MARKERS['skill']}\n---\n{MARKERS['skill']}\n",
            "agents/world-agent.md":
                f"---\nname: world-agent\ndescription: {MARKERS['agent']}\n---\n{MARKERS['agent']}\n",
        }
        for rel, text in files.items():
            path = self.agent_home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def env(self, **more: str) -> dict[str, str]:
        env = {
            "HOME": str(self.home),
            "PATH": path_with_arc_stub(str(self.bin)),
            "CLAUDE_AGENT_HOME": str(self.agent_home),
            "AGENT_OPENCODE_HOME": str(self.integration),
            "AGENT_OPENCODE_PROBE_STATE": str(self.state),
            "AGENT_OPENCODE_BIN": str(self.binary),
            "FAKE_RECORD": str(self.records),
            "PYTHONPATH": str(SCRIPTS),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if self.with_provider_env:
            env.update({
                "AGENT_OPENCODE_PROVIDER": json.dumps({"id": "stub", "base_url": "http://127.0.0.1:9/v1"}),
                "AGENT_OPENCODE_MODEL_LOW": "m1",
                "AGENT_OPENCODE_CREDENTIAL_ENV": CREDENTIAL_ENV,
                CREDENTIAL_ENV: CREDENTIAL_SENTINEL,
            })
        env.update(more)
        return env

    def run(self, argv: list[str], **more: str) -> subprocess.CompletedProcess:
        return subprocess.run(argv, env=self.env(**more), cwd=self.work, capture_output=True, text=True, timeout=120)

    def install(self, *extra: str, **more: str) -> subprocess.CompletedProcess:
        return self.run(["bash", str(INSTALLER), "install", *extra], **more)

    def remove(self, *extra: str, **more: str) -> subprocess.CompletedProcess:
        return self.run(["bash", str(INSTALLER), "remove", *extra], **more)

    def launcher(self, *args: str, **more: str) -> subprocess.CompletedProcess:
        return self.run([sys.executable, "-m", "lib.opencode_launch", *args], **more)

    def record(self, name: str = "launch.json") -> dict | None:
        path = self.records / name
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def serve(self, *args: str, **more: str) -> "RunningServe":
        return RunningServe(self, list(args), more)


class RunningServe:
    """A launched `--serve`: the process, its output once it ends, and the release file the stand-in waits on."""

    def __init__(self, world: LaunchWorld, args: list[str], more: dict[str, str]):
        self.world = world
        argv = [sys.executable, "-m", "lib.opencode_launch", "launch", "--serve", *args]
        self.proc = subprocess.Popen(argv, env=world.env(**more), cwd=world.work, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        self.connection = Path(args[args.index("--connection-file") + 1]) if "--connection-file" in args \
            else world.integration / "state" / f"connection.{self.proc.pid}.json"

    def wait_for_connection(self, timeout: float = 30.0) -> dict | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.connection.is_file():
                return json.loads(self.connection.read_text(encoding="utf-8"))
            if self.proc.poll() is not None:
                break
            time.sleep(0.05)
        return None

    def release(self) -> tuple[int, str, str]:
        (self.world.records / RELEASE_FILE).write_text("go\n", encoding="utf-8")
        out, err = self.proc.communicate(timeout=60)
        return self.proc.returncode, out, err

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()


def exported(text: str) -> tuple[list[str], dict[str, str]]:
    """The `unset` names and `export` assignments of `opencode_launch export` output."""
    unset, assigned = [], {}
    for line in text.splitlines():
        words = shlex.split(line)
        if words[0] == "unset":
            unset += words[1:]
        elif words[0] == "export":
            name, _, value = words[1].partition("=")
            assigned[name] = value
    return unset, assigned


def inherited() -> dict[str, str]:
    """Variables a caller inside a Claude session carries and the launch must drop."""
    return {"CLAUDE_CODE_SESSION_ID": "claude-session-xyz", "AGENTCTL_HARNESS_SESSION_ID": "harness-xyz"}


def scrub_env_from(names: list[str]) -> dict[str, str]:
    return {name: os.environ[name] for name in names if name in os.environ}
