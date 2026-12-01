"""A specialist spawn under the OpenCode host: what `spawn-specialist.py` builds when the session
runs under OpenCode, so the child is an `opencode run` process and never a `claude -p` one.

The module holds the decisions that are rules of the host and leaves the spawn's own steps (the brief,
the grants, the handoff, the cost ledger) to the spawner:

* `preflight` names why a spawn cannot launch (no binary, a version that is not the pin, no installed
  shim, no current child-phase probe record, no provider, no credentials); a refused spawn never
  falls back to Claude.
* `permission_config` maps a child's Claude-shaped allow/deny rules and mode to OpenCode permission
  rules, per action, and emits the credential deny set; nothing it emits is a blanket allow.
* `spawn_layout` and `child_env` give the child its own config, data and state roots under the
  integration directory, with the gate shim, the bridge and the spawn's extra hook rows wired in.
* `launch_argv`, `resume_argv` and `payload_from_events` are the one place that knows the shape of
  the `opencode run` command line and of its JSON event stream.

The integration directory is `opencode_events.integration_dir()`. The shim counts as installed when
`<directory>/agent-gates/agent-gates.ts` exists; the spawner never installs it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Mapping, NamedTuple, Sequence

from . import config_root, host_llm, opencode_env
from . import opencode_events as oe
from .runtime_models import HOST_OPENCODE

PROBE_PHASE = "child"
AGENT_PREFIX = "specialist-"
SHIM_DIR_NAME = "agent-gates"
SHIM_FILE = "agent-gates.ts"
RUN_FLAGS = ("run", "--standalone", "--auto", "--format", "json")
VERSION_TIMEOUT_S = 30
DROPPED_ENV = ("CLAUDE_CODE_SESSION_ID", oe.HARNESS_SESSION_ENV)
READ_ACTIONS = ("read", "glob", "grep")
FILE_ACTIONS = frozenset({*READ_ACTIONS, "edit"})
CREDENTIAL_PATH_ACTIONS = ("read", "edit", "glob", "grep", "webfetch")
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
_RULE = re.compile(r"^([A-Za-z_][\w]*)(?:\((.*)\))?$", re.S)


class Refusal(NamedTuple):
    code: str
    detail: str

    def reason(self) -> str:
        return f"opencode-{self.code}"


def agent_name(kind: str) -> str:
    return f"{AGENT_PREFIX}{kind}"


def shim_file(directory: Path | None = None) -> Path:
    return Path(directory or oe.integration_dir()) / SHIM_DIR_NAME / SHIM_FILE


def binary_version(binary: str) -> str:
    """The last word of `<binary> --version` without a leading `v`; empty when it cannot be read."""
    try:
        result = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    words = result.stdout.split()
    return words[-1].removeprefix("v") if words else ""


def harness_root_of(agent_home: Path, state: Path) -> Path | None:
    """The probe harness's isolated run root `<state>/runs/root.*` (the one that carries the harness's
    marker) that holds `agent_home`, else None. Only the harness creates such a root."""
    from opencode_probe import isolated

    runs = (state / "runs").resolve()
    home = Path(agent_home).resolve()
    for parent in home.parents:
        if parent.parent == runs and parent.name.startswith("root.") and (parent / isolated.MARKER).is_file():
            return parent
    return None


def probe_record_problem(state: Path, version: str) -> str | None:
    """Why the child-phase probe has no current accepted record for this tree and binary, else None."""
    from opencode_probe import core, record

    try:
        phase = core.get_phase(PROBE_PHASE)
        suite_hash = core.phase_hash(phase)
    except core.InternalError as exc:
        return str(exc)
    found = record.latest_record(state, PROBE_PHASE, version, suite_hash)
    if found is None:
        return f"no `{PROBE_PHASE}` probe record for version {version} and phase hash {suite_hash[:12]} under {state}"
    path, rec = found
    problems = record.record_problems(phase, path, rec, None)
    return "; ".join(problems) if problems else None


def credential_problem(settings: Mapping, environ: Mapping[str, str]) -> str | None:
    name = settings.get("opencode-credential-env")
    if name and not environ.get(str(name)):
        return f"the credential variable {name} named in {opencode_env.SETTINGS_FILE} is not set"
    path = settings.get("opencode-credential-file")
    if path and not os.access(Path(str(path)).expanduser(), os.R_OK):
        return f"the credential file named in {opencode_env.SETTINGS_FILE} is not readable"
    return None


def preflight(model: str | None, environ: Mapping[str, str] | None = None) -> Refusal | None:
    """The first precondition a spawn under OpenCode lacks, else None; `model` is the resolved
    `<provider>/<model>` launch id. Reads and runs nothing that writes. The probe-record check is
    waived only for an agent home inside the harness's own isolated run root, which is what a probe
    run's child spawns from."""
    from opencode_probe import core

    env = os.environ if environ is None else environ
    binary = shutil.which("opencode")
    if binary is None:
        return Refusal("no-binary", "`opencode` is not on PATH")
    try:
        pinned = str(core.read_pin()["version"])
    except (core.InternalError, KeyError) as exc:
        return Refusal("version-not-pin", f"the pinned OpenCode version cannot be read: {exc}")
    seen = binary_version(binary)
    if seen != pinned:
        return Refusal("version-not-pin", f"{binary} reports {seen!r}, the pin is {pinned!r}")
    directory = oe.integration_dir()
    if not shim_file(directory).is_file():
        return Refusal("not-installed", f"the gate shim is not installed: {shim_file(directory)} is missing")
    state = core.state_dir()
    if harness_root_of(config_root.agent_home(), state) is None:
        problem = probe_record_problem(state, pinned)
        if problem:
            return Refusal("no-probe-record", problem)
    if opencode_env.provider_config() is None:
        return Refusal("no-provider", f"no `opencode-provider` in {opencode_env.SETTINGS_FILE} under "
                                      f"{config_root.agent_home()} and no provider in the user's OpenCode config")
    problem = credential_problem(opencode_env.settings(), env)
    if problem:
        return Refusal("no-credentials", problem)
    if model is None:
        return Refusal("no-model", "no `<provider>/<model>` for this spawn: pass `--model <provider>/<model>` or set "
                                   f"`opencode-model-<tier>` in {opencode_env.SETTINGS_FILE}")
    return None


def resolve_model(explicit: str | None, complexity: str | None) -> str | None:
    """The `<provider>/<model>` launch id: an explicit `--model` that carries a provider, else the tier's
    setting; None when neither names one."""
    if explicit and "/" in explicit:
        return explicit
    return opencode_env.model_setting(complexity) if complexity else None


def _parse_rule(rule: str) -> tuple[str, str | None]:
    match = _RULE.match(rule.strip())
    return (match.group(1), match.group(2)) if match else (rule.strip(), None)


def _absolute(spec: str, workdir: str) -> str:
    if spec.startswith("//"):
        return spec[1:]
    if spec.startswith("~"):
        return os.path.expanduser(spec)
    if spec.startswith("/"):
        return os.path.normpath(workdir + spec)
    return os.path.normpath(os.path.join(workdir, spec))


def path_patterns(spec: str, workdir: str) -> list[str]:
    """OpenCode resource patterns of a Claude path spec: `//abs` is absolute, `~/` the home, `/x` relative to
    the working directory; a trailing `/**` covers the directory and everything under it."""
    resolved = _absolute(spec, workdir)
    if resolved.endswith("/**"):
        base = resolved[:-3].rstrip("/") or "/"
        return [base, base.rstrip("/") + "/*"]
    return [resolved]


def directory_patterns(path: str) -> list[str]:
    base = str(path).rstrip("/") or "/"
    return [base, base + "/*"]


def shell_patterns(spec: str) -> list[str]:
    if spec.endswith(":*"):
        prefix = spec[:-2]
        return [prefix, f"{prefix} *"] if prefix else []
    return [spec] if spec and spec != "*" else []


def _entries(actions: Sequence[str], resources: Sequence[str], effect: str) -> list[dict]:
    return [{"action": a, "resource": r, "effect": effect} for a in actions for r in resources]


def _relative_form(pattern: str, workdir: str) -> str | None:
    """The form OpenCode gives a path inside its working directory (relative to it), else None."""
    base = workdir.rstrip("/") or "/"
    if pattern == base:
        return "."
    if pattern == base.rstrip("/") + "/*":
        return "*"
    if pattern.startswith(base.rstrip("/") + "/"):
        return pattern[len(base.rstrip("/")) + 1:]
    return None


def _scoped(actions: Sequence[str], patterns: Sequence[str], workdir: str, effect: str) -> list[dict]:
    """Entries of absolute resource patterns as OpenCode matches them: inside the working directory a
    resource is relative to it, anywhere else absolute, and a path outside it is first judged as the
    action `external_directory` of its directory, which an allow must open."""
    entries = _entries(actions, patterns, effect)
    for pattern in patterns:
        relative = _relative_form(pattern, workdir)
        if relative is not None:
            entries += _entries(actions, [relative], effect)
        elif effect == "allow" and pattern.endswith("/*"):
            entries += _entries(("external_directory",), [pattern], effect)
        elif effect == "allow" and f"{pattern}/*" not in patterns:
            entries += _entries(("external_directory",), [pattern.rsplit("/", 1)[0] + "/*"], effect)
    return entries


def map_rule(rule: str, workdir: str, effect: str) -> list[dict] | None:
    """The OpenCode entries of one Claude rule, or None when it has no OpenCode equivalent with probe
    evidence (any tool but Read, the four edit tools and Bash, or a rule without a bounded resource)."""
    tool, spec = _parse_rule(rule)
    if not spec or spec == "*":
        return None
    if tool == "Read":
        return _scoped(READ_ACTIONS, path_patterns(spec, workdir), workdir, effect)
    if tool in EDIT_TOOLS:
        return _scoped(("edit",), path_patterns(spec, workdir), workdir, effect)
    if tool == "Bash":
        resources = shell_patterns(spec)
        return _entries(("shell",), resources, effect) if resources else None
    return None


class PermissionPlan(NamedTuple):
    base: list[dict]
    agent: list[dict]
    unmapped: list[str]


def credential_denies(paths: Sequence[Path | str], workdir: str = "/") -> list[dict]:
    """Deny entries for every credential path on every tool that can read it: the path and what is under it
    for the file tools (also in the form OpenCode gives a path inside the working directory), and any
    command that names it for the shell."""
    entries: list[dict] = []
    for path in paths:
        text = str(path)
        entries += _scoped(CREDENTIAL_PATH_ACTIONS, directory_patterns(text), workdir, "deny")
        entries.append({"action": "shell", "resource": f"*{text}*", "effect": "deny"})
    return entries


def credential_deny_paths() -> tuple[Path, ...]:
    home = config_root.agent_home()
    return oe.credential_paths(oe.integration_dir(), home, oe.configured_credential_file(home))


def permission_config(
    mode: str | None, workdir: str, add_dirs: Sequence[str],
    allow: Sequence[str], deny: Sequence[str], credentials: Sequence[Path | str],
) -> PermissionPlan:
    """The permission entries of a child, last match wins: everything denied; reads of the working
    and added directories allowed; for `acceptEdits` edits of them; the mapped allow rules; the mapped
    deny rules; the credential deny set last. A rule that cannot be mapped is dropped and reported."""
    base = [{"action": "*", "resource": "*", "effect": "deny"}]
    roots = list(dict.fromkeys([workdir, *add_dirs]))
    agent: list[dict] = []
    unmapped: list[str] = []
    for root in roots:
        agent += _scoped(READ_ACTIONS, directory_patterns(root), workdir, "allow")
    if mode == "acceptEdits":
        for root in roots:
            agent += _scoped(("edit",), directory_patterns(root), workdir, "allow")
    for effect, rules in (("allow", allow), ("deny", deny)):
        for rule in rules:
            mapped = map_rule(rule, workdir, effect)
            if mapped is None:
                unmapped.append(f"{effect}: {rule}")
            else:
                agent += mapped
    denies = credential_denies(credentials, workdir)
    return PermissionPlan(base + denies, agent + denies, unmapped)


def find_blanket_allow(config: Mapping) -> list[dict]:
    """The allow entries of a config, top level or in an agent block, that allow every action, or every
    resource of an action that is not a file action. A file action's `*` is the working directory: OpenCode
    gives a path inside it relative, and any other path first needs an `external_directory` allow."""
    blocks = [config.get("permissions") or []]
    blocks += [(agent or {}).get("permissions") or [] for agent in (config.get("agents") or {}).values()]
    return [e for block in blocks for e in block
            if e.get("effect") == "allow" and (e.get("action") == "*" or (
                e.get("resource") == "*" and e.get("action") not in FILE_ACTIONS))]


def child_config(kind: str, plan: PermissionPlan, shim_directory: Path) -> dict:
    """The inline config body of a child: the provider, the gate shim and the kind's agent."""
    body = dict(opencode_env.provider_config() or {})
    body["plugins"] = [f"{oe.FILE_SPEC_PREFIX}{shim_directory}"]
    body["permissions"] = plan.base
    body["agents"] = {agent_name(kind): {"permissions": plan.agent}}
    return body


def extra_rows_text(rows: Sequence[Mapping]) -> str:
    out = ["[plugin_tools]", "ids = []", ""]
    for row in rows:
        out.append("[[row]]")
        out += [f"{key} = {json.dumps(value)}" for key, value in row.items()]
        out.append("")
    return "\n".join(out)


def resource_grant_row(matcher: str, script: str, timeout_s: int) -> dict:
    return {"event": "PreToolUse", "matcher": matcher, "script": script, "timeout_s": timeout_s}


class SpawnLayout(NamedTuple):
    directory: Path
    config_file: Path
    extra_rows_file: Path
    gate_log: Path
    setup_marker: Path
    xdg: dict
    integration: Path


def spawn_layout(spawn_id: str, integration: Path | None = None) -> SpawnLayout:
    """The paths of one spawn under the integration directory. Names only; nothing is created."""
    home = Path(integration or oe.integration_dir())
    directory = home / "spawns" / spawn_id
    return SpawnLayout(
        directory, directory / "config.json", directory / "extra-rows.toml", directory / "gates.log",
        directory / "setup.marker",
        {"XDG_CONFIG_HOME": str(directory / "config"), "XDG_DATA_HOME": str(home / "data"),
         "XDG_STATE_HOME": str(directory / "state"), "XDG_CACHE_HOME": str(directory / "cache"),
         "OPENCODE_CONFIG_DIR": str(directory / "config-dir")},
        home,
    )


def write_layout(layout: SpawnLayout, config: Mapping, rows: Sequence[Mapping]) -> None:
    layout.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("config", "state", "cache", "config-dir"):
        (layout.directory / name).mkdir(exist_ok=True)
    Path(layout.xdg["XDG_DATA_HOME"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    layout.config_file.write_text(json.dumps(config, indent=2, sort_keys=True), encoding="utf-8")
    layout.extra_rows_file.write_text(extra_rows_text(rows), encoding="utf-8")


def child_env(base: Mapping[str, str], layout: SpawnLayout, config: Mapping, bridge: str) -> dict:
    """The child's environment: the spawner's with the harness's own ids dropped, the per-spawn roots,
    the inline config and the variables that point the shim at the bridge, its log and the extra rows."""
    env = {k: v for k, v in base.items() if k not in DROPPED_ENV}
    env.update(layout.xdg)
    env.update(oe.PROJECT_CONFIG_OFF)
    env.update({
        "OPENCODE_CONFIG": str(layout.config_file),
        "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        opencode_env.DISABLE_AUTOUPDATE: "1",
        oe.RUNTIME_HOST_ENV: HOST_OPENCODE,
        oe.INTEGRATION_ENV: str(layout.integration),
        oe.EXTRA_ROWS_ENV: str(layout.extra_rows_file),
        oe.GATE_BRIDGE_ENV: bridge,
        oe.GATE_PYTHON_ENV: sys.executable,
        "AGENT_GATE_LOG": str(layout.gate_log),
        "AGENT_GATE_SETUP_MARKER": str(layout.setup_marker),
    })
    return env


def launch_argv(kind: str, model: str) -> list[str]:
    """The child's command line, prompt excluded (it travels on standard input)."""
    return [host_llm.binary_for(HOST_OPENCODE), *RUN_FLAGS, "--model", model, "--agent", agent_name(kind)]


def resume_argv(kind: str, model: str, session: str) -> list[str]:
    return [*launch_argv(kind, model), "-s", session]


def new_spawn_id() -> str:
    return uuid.uuid4().hex


def payload_from_events(stdout: str, model: str | None = None) -> dict | None:
    """A Claude-shaped result payload (`result`, `session_id`, `is_error`, `cost_usd`) of an `opencode run`
    JSON event stream: the joined `text` parts, the session id of the events, an error when an event
    is of type `error`. None when the stream carries no event."""
    texts, session, error, seen = [], None, False, False
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        seen = True
        session = session or (event.get("sessionID") if isinstance(event.get("sessionID"), str) else None)
        part = event.get("part")
        if event.get("type") == "text" and isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif event.get("type") == "error":
            error = True
    if not seen:
        return None
    payload = {"type": "result", "result": "".join(texts), "session_id": session, "is_error": error,
               "cost_usd": None}
    if model:
        payload["modelUsage"] = {model: {}}
    return payload
