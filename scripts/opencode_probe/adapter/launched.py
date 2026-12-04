"""What A3, A3b and A3d share: a session started by the launch command (``lib.opencode_launch``) in a harness
root, after the installer put its own copy of the integration under that root.

The root seeds the agent home and a team, org and project layer root, each with one source per kind of
instruction the view carries (rules, a memory index, a skill, a nested specialist skill, an agent) and its own
marker derived from the view generator's manifest entry (layer, kind, name), so a case can read from the stub's
chat request which members reached the model. The provider is the stub, named through the launch command's own
environment settings.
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
VIEW = SCRIPTS / "opencode-view.py"
INTEGRATION = "opencode-home"
AGENT_HOME = "home/.claude-agent"
LAYER_NAMES = ("team", "org", "project")
LAYERS_DIR = "layers"
CREDENTIAL_ENV = "A3_STUB_KEY"
INSTALL_TIMEOUT_S = 120
LAUNCH_TIMEOUT_S = 150

SUPPORT_KIND = "skill-support"

Member = tuple[int, str, str]


def layer_base(index: int) -> str:
    """The root-relative directory of layer ``index``: the agent home is layer 0, then the layers in order."""
    return AGENT_HOME if index == 0 else f"{LAYERS_DIR}/{LAYER_NAMES[index - 1]}"


def layer_roots(root: Path) -> list[Path]:
    return [Path(root) / layer_base(index) for index in range(1, len(LAYER_NAMES) + 1)]


def member_marker(layer: int, kind: str, name: str) -> str:
    """The text a seeded source carries so its arrival in the model's context is observable; derived from the
    manifest's own (layer, kind, name), never listed by hand."""
    slug = "".join(char if char.isalnum() else "-" for char in f"{kind}-{name}").upper()
    return f"A3-L{layer}-{slug}"


def seeded_members() -> list[Member]:
    """Every (layer, kind, name) the world seeds, as `opencode-view.py manifest` names them."""
    members: list[Member] = [(0, "import", "MEMORY.md")]
    for index in range(len(LAYER_NAMES) + 1):
        members += [(index, "rules", "CLAUDE.md"), (index, "memory-index", "MEMORY.md"),
                    (index, "skill", f"a3-skill-l{index}"), (index, "skill", f"specializations/a3-role-l{index}"),
                    (index, "agent", f"a3-agent-l{index}.md"),
                    (index, SUPPORT_KIND, f"specializations/_shared/a3-support-l{index}.md")]
    return members


def _skill_text(marker: str, name: str) -> str:
    return f"---\nname: {name}\ndescription: {marker}\n---\n{marker}\n"


def marker_files() -> dict[str, str]:
    """``files=`` entries of a harness world: the sources of every layer, one marker per member."""
    files = {f"{AGENT_HOME}/memory-global/MEMORY.md": member_marker(0, "import", "MEMORY.md") + "\n"}
    for index in range(len(LAYER_NAMES) + 1):
        base = layer_base(index)
        rules = member_marker(index, "rules", "CLAUDE.md") + "\n"
        files[f"{base}/CLAUDE.md"] = rules + ("@~/.claude-agent/memory-global/MEMORY.md\n" if index == 0 else "")
        files[f"{base}/agent-memory/MEMORY.md"] = member_marker(index, "memory-index", "MEMORY.md") + "\n"
        for name in (f"a3-skill-l{index}", f"specializations/a3-role-l{index}"):
            files[f"{base}/skills/{name}/SKILL.md"] = _skill_text(member_marker(index, "skill", name),
                                                                  name.rsplit("/", 1)[-1])
        agent = f"a3-agent-l{index}.md"
        marker = member_marker(index, "agent", agent)
        files[f"{base}/agents/{agent}"] = f"---\nname: a3-agent-l{index}\ndescription: {marker}\n---\n{marker}\n"
        support = f"specializations/_shared/a3-support-l{index}.md"
        files[f"{base}/skills/{support}"] = member_marker(index, SUPPORT_KIND, support) + "\n"
    return files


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


def install(world, *, integration: Path | None = None, inert: bool = False,
            layers: bool = True) -> subprocess.CompletedProcess:
    """Run the installer in the world's environment; ``integration`` (default: the integration directory the
    environment names, else the installer's own default under the agent home). The view is built over the agent
    home and the world's team, org and project layer roots (``layers``). With ``inert`` the gate shim of the
    installed copy is replaced by the harness's inert one."""
    argv = ["bash", str(INSTALLER), "install"]
    if integration is not None:
        argv += ["--integration-dir", str(integration)]
    if layers:
        for layer in layer_roots(world.root):
            argv += ["--layer-root", str(layer)]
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


def manifest(world, integration: Path) -> list[dict]:
    """The view generator's own manifest of the view installed at ``integration``: one member per source file
    (kind, layer, name, source, view). Empty when the generator fails."""
    done = subprocess.run([sys.executable, str(VIEW), "manifest", "--integration-dir", str(integration)],
                          env={**world.env, "PYTHONPATH": str(SCRIPTS)}, cwd=world.root, capture_output=True,
                          text=True, timeout=INSTALL_TIMEOUT_S)
    if done.returncode != 0:
        return []
    return json.loads(done.stdout)


def request_text(run: harness.Run) -> str | None:
    """The messages and tool descriptions of the first chat request that carried tools; None when none did."""
    chat = [r for r in run.requests if r.get("tools")]
    return (str(chat[0].get("messages")) + str(chat[0].get("tool_descriptions"))) if chat else None


def member_key(member: dict) -> Member:
    return (member["layer"], member["kind"], member["name"])


def members_seen(text: str, members: list[dict]) -> dict[str, bool]:
    """Per seeded member of the manifest, whether its marker is in ``text``; keyed ``L<layer>:<kind>:<name>``.
    A member the world did not seed (a real Core skill of the copied agent home) is not a member of this check,
    and neither is a support file: the model reads one on demand through its file tools, so the first chat
    request holds no marker of it (``support_carried`` checks that the view carries it)."""
    seeded = set(seeded_members())
    return {f"L{layer}:{kind}:{name}": member_marker(layer, kind, name) in text
            for layer, kind, name in map(member_key, members)
            if (layer, kind, name) in seeded and kind != SUPPORT_KIND}


def support_carried(integration: Path, members: list[dict]) -> dict[str, bool]:
    """Per seeded support file of the manifest, whether the installed view holds it, byte-equal to its source;
    keyed ``L<layer>:<kind>:<name>``."""
    seeded = set(seeded_members())
    view = Path(integration) / "config-dir"
    out = {}
    for member in members:
        if member["kind"] != SUPPORT_KIND or member_key(member) not in seeded:
            continue
        copy, source = view / member["view"], Path(member["source"])
        out[f"L{member['layer']}:{member['kind']}:{member['name']}"] = (
            copy.is_file() and source.is_file() and copy.read_bytes() == source.read_bytes())
    return out


def members_missing(members: list[dict]) -> list[str]:
    """Seeded members the manifest does not carry: a source the view generator did not take in."""
    carried = {member_key(m) for m in members}
    return [f"L{layer}:{kind}:{name}" for layer, kind, name in seeded_members() if (layer, kind, name) not in carried]


def bound_host(root: Path, session: str) -> dict | None:
    """What the engine state of ``session`` under the run root's agent home records about its host:
    ``{"runtime_host": ..., "binds": [host, ...]}``; None when the state file is absent or unreadable."""
    path = Path(root) / AGENT_HOME / "agentctl" / "state" / f"{session}.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"runtime_host": state.get("runtime_host"),
            "binds": [bind.get("host") for bind in state.get("host_binds") or [] if isinstance(bind, dict)]}


def transcripts(root: Path) -> list[Path]:
    return sorted((Path(root) / INTEGRATION / "state" / "transcripts").glob("*.jsonl"))
