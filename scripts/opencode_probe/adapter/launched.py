"""What A3, A3b and A3d share: a session started by the launch command (``lib.opencode_launch``) in a harness
root, after the installer put its own copy of the integration under that root.

The root's agent home holds one marker per kind of instruction the view carries (rules, a memory index, a
project memory index, a skill, an agent), so a case can read from the stub's chat request which of them reached
the model. The provider is the stub, named through the launch command's own environment settings.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from opencode_probe import core, harness
from opencode_probe.adapter import shared_a as sa

SCRIPTS = core.REPO_ROOT / "scripts"
INSTALLER = SCRIPTS / "install-opencode-host.sh"
INTEGRATION = "opencode-home"
AGENT_HOME = "home/.claude-agent"
CREDENTIAL_ENV = "A3_STUB_KEY"
MARKERS = {
    "rules": "A3-RULES-MARKER",
    "memory-index": "A3-MEMORY-INDEX-MARKER",
    "project-memory": "A3-PROJECT-MEMORY-MARKER",
    "skill": "A3-SKILL-MARKER",
    "agent": "A3-AGENT-MARKER",
}
INSTALL_TIMEOUT_S = 120
LAUNCH_TIMEOUT_S = 150


def marker_files() -> dict[str, str]:
    """``files=`` entries of a harness world: the agent home's sources with one marker of each kind."""
    return {
        f"{AGENT_HOME}/CLAUDE.md": f"{MARKERS['rules']}\n@~/.claude-agent/memory-global/MEMORY.md\n",
        f"{AGENT_HOME}/memory-global/MEMORY.md": f"{MARKERS['memory-index']}\n",
        f"{AGENT_HOME}/agent-memory/MEMORY.md": f"{MARKERS['project-memory']}\n",
        f"{AGENT_HOME}/skills/a3-skill/SKILL.md":
            f"---\nname: a3-skill\ndescription: {MARKERS['skill']}\n---\n{MARKERS['skill']}\n",
        f"{AGENT_HOME}/agents/a3-agent.md":
            f"---\nname: a3-agent\ndescription: {MARKERS['agent']}\n---\n{MARKERS['agent']}\n",
    }


def launch_env(state, **more: str) -> dict[str, str]:
    """The world's extra environment: the stub as the provider, the key in a variable the launch names, the
    binary the harness placed, the repository's scripts on the Python path of the launcher, and the probe state
    directory (the launch command finds the harness's run root, where its probe-record check is waived, from it)."""
    env = {
        "AGENT_OPENCODE_PROVIDER": json.dumps({"id": "stub", "base_url": "http://127.0.0.1:{port}/v1"}),
        "AGENT_OPENCODE_MODEL_LOW": "m1",
        "AGENT_OPENCODE_CREDENTIAL_ENV": CREDENTIAL_ENV,
        CREDENTIAL_ENV: "stub-key",
        "AGENT_OPENCODE_BIN": "{root}/bin/opencode",
        "PYTHONPATH": str(SCRIPTS),
        "PYTHONDONTWRITEBYTECODE": "1",
        "AGENT_OPENCODE_PROBE_STATE": str(state),
    }
    env.update(more)
    return env


def integration_in_home(root: Path, integration: Path) -> bool:
    """Whether the integration directory lies inside the stand-in HOME of the run root."""
    return Path(integration).resolve().is_relative_to((Path(root) / "home").resolve())


def install(world, *, integration: Path | None = None, inert: bool = False) -> subprocess.CompletedProcess:
    """Run the installer in the world's environment; ``integration`` (default: the integration directory the
    environment names, else the installer's own default under the agent home). With ``inert`` the gate shim of
    the installed copy is replaced by the harness's inert one."""
    argv = ["bash", str(INSTALLER), "install"]
    if integration is not None:
        argv += ["--integration-dir", str(integration)]
    done = subprocess.run(argv, env=world.env, cwd=world.root, capture_output=True, text=True,
                          timeout=INSTALL_TIMEOUT_S)
    if inert and done.returncode == 0:
        target = Path(integration or world.env.get("AGENT_OPENCODE_HOME", "")) / "agent-gates"
        for name, text in sa.shim_files(inert=True).items():
            (target / name).write_text(text, encoding="utf-8")
    return done


def launch(world, tail: list[str], *, timeout: int = LAUNCH_TIMEOUT_S):
    """One launched ``opencode run`` through the launch command; (exit code, timed_out, stdout, stderr)."""
    argv = [sys.executable, "-m", "lib.opencode_launch", "launch", *harness.CLI_BASE, *tail]
    proc = subprocess.Popen(argv, env=world.env, cwd=world.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
        return argv, proc.returncode, False, out, err
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        return argv, proc.returncode, True, out, err


def as_run(world, label, argv, code, timed_out, out, err, *, stand_ins=False) -> harness.Run:
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            events.append({"raw": line[:500]})
    return harness.Run(label, world.root, argv, world.env_paths(), code, timed_out, out, err, events,
                       world.probe(), world.requests(), world.stand_ins_before,
                       harness.isolated.home_stand_in_digests(world.root) if stand_ins else {})


def markers_seen(run: harness.Run) -> dict[str, bool]:
    """Which markers the first chat request that carried tools holds, in its messages or tool descriptions."""
    chat = [r for r in run.requests if r.get("tools")]
    text = (str(chat[0].get("messages")) + str(chat[0].get("tool_descriptions"))) if chat else ""
    return {kind: marker in text for kind, marker in MARKERS.items()}


def transcripts(root: Path) -> list[Path]:
    return sorted((Path(root) / INTEGRATION / "state" / "transcripts").glob("*.jsonl"))
