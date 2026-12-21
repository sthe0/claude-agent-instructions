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

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections import Counter
from pathlib import Path
from typing import Collection, Mapping, NamedTuple, Sequence

from . import config_root, host_llm, opencode_env
from . import opencode_events as oe
from .runtime_models import HOST_OPENCODE

PROBE_PHASE = "child"
AGENT_PREFIX = "specialist-"
SHIM_DIR_NAME = "agent-gates"
SHIM_FILE = "agent-gates.ts"
RUN_FLAGS = ("run", "--standalone", "--auto", "--format", "json")
VERSION_TIMEOUT_S = 30
XDG_ENV = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")
READ_ACTIONS = ("read", "glob", "grep")
FILE_ACTIONS = frozenset({*READ_ACTIONS, "edit", *oe.EDITOR_TOOLS})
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
    """The last word of `<binary> --version` without a leading `v`; empty when it cannot be read. The
    binary runs on scratch config, data, state and cache roots with its updater off, so the call touches
    nothing of the user's."""
    with tempfile.TemporaryDirectory(prefix="opencode-version-") as scratch:
        env = {**os.environ, opencode_env.DISABLE_AUTOUPDATE: "1",
               **{name: os.path.join(scratch, name.lower()) for name in XDG_ENV}}
        try:
            result = subprocess.run([binary, "--version"], capture_output=True, text=True,
                                    timeout=VERSION_TIMEOUT_S, env=env)
        except (OSError, subprocess.SubprocessError):
            return ""
    words = result.stdout.split()
    return words[-1].removeprefix("v") if words else ""


def dropped_env(host: str) -> tuple[str, ...]:
    """The harness session ids a child's environment must not inherit: the OpenCode harness's id names the
    parent on every host, and the Claude session id names the parent when the child is an OpenCode one."""
    return (oe.HARNESS_SESSION_ENV, *(("CLAUDE_CODE_SESSION_ID",) if host == HOST_OPENCODE else ()))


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


def in_harness_root() -> bool:
    """Whether the agent home is inside the probe harness's isolated run root: the one place the
    probe-record and config-root checks are waived."""
    from opencode_probe import core

    return harness_root_of(config_root.agent_home(), core.state_dir()) is not None


def probe_record_problem(state: Path, version: str, phase_name: str = PROBE_PHASE) -> str | None:
    """Why the probe phase (the child phase by default) has no current accepted record for this tree and
    binary, else None."""
    from opencode_probe import core, record

    try:
        phase = core.get_phase(phase_name)
        suite_hash = core.phase_hash(phase)
    except core.InternalError as exc:
        return str(exc)
    found = record.latest_record(state, phase_name, version, suite_hash)
    if found is None:
        return f"no `{phase_name}` probe record for version {version} and phase hash {suite_hash[:12]} under {state}"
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
    directory = oe.child_integration_dir()
    if not shim_file(directory).is_file():
        return Refusal("not-installed", f"the gate shim is not installed: {shim_file(directory)} is missing")
    state = core.state_dir()
    if not in_harness_root():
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
    resource is relative to it, anywhere else absolute. `*` in a resource matches any string, `/`
    included, so `*` and `<dir>/*` reach everything below."""
    entries = _entries(actions, patterns, effect)
    for pattern in patterns:
        relative = _relative_form(pattern, workdir)
        if relative is not None:
            entries += _entries(actions, [relative], effect)
    return entries


def _file_grant(rule: str, workdir: str) -> tuple[tuple[str, ...], list[str]] | None:
    """The actions and absolute path patterns of a Read or edit-tool rule, else None."""
    tool, spec = _parse_rule(rule)
    if not spec or spec == "*":
        return None
    if tool == "Read":
        return READ_ACTIONS, path_patterns(spec, workdir)
    if tool in EDIT_TOOLS:
        return ("edit",), path_patterns(spec, workdir)
    return None


def map_rule(rule: str, workdir: str, effect: str) -> list[dict] | None:
    """The OpenCode entries of one Claude rule, or None when it has no OpenCode equivalent with probe
    evidence (any tool but Read, the four edit tools and Bash, or a rule without a bounded resource).
    The `external_directory` openings a file allow needs are `permission_config`'s, not the rule's."""
    grant = _file_grant(rule, workdir)
    if grant is not None:
        return _scoped(grant[0], grant[1], workdir, effect)
    tool, spec = _parse_rule(rule)
    if tool == "Bash" and spec and spec != "*":
        resources = shell_patterns(spec)
        return _entries(("shell",), resources, effect) if resources else None
    return None


def _outside_openings(patterns: Sequence[str], workdir: str) -> tuple[list[str], list[str]]:
    """What a grant of these absolute patterns asks OpenCode to open outside the working directory:
    the directories it grants whole (`<dir>/*`) and the parents of the single paths it names."""
    whole: list[str] = []
    parents: list[str] = []
    for pattern in patterns:
        if _relative_form(pattern, workdir) is not None:
            continue
        if pattern.endswith("/*"):
            whole.append(pattern)
        elif f"{pattern}/*" not in patterns:
            parents.append((pattern.rsplit("/", 1)[0] or "") + "/*")
    return whole, parents


SINGLE_FILE_REASON = "no OpenCode form narrower than its directory: the grep and glob resource is the search pattern"


def _under(directory_pattern: str, other_pattern: str) -> bool:
    return other_pattern.startswith(directory_pattern[:-1])


class PermissionPlan(NamedTuple):
    base: list[dict]
    agent: list[dict]
    unmapped: list[str]
    opened: list[str]
    covered: Sequence[str] = ()


TOOL_ACTIONS = {"Grep": ("grep",), "Glob": ("glob",)}
UNREACHED_TOOLS = ("WebFetch", "WebSearch", "Task", "Agent")
UNREACHED_TOOL_PREFIXES = ("mcp__",)


def _entry_key(entry: Mapping) -> tuple:
    return (entry.get("resource"), entry.get("effect"))


def _matching_subsequence(entries: Sequence[Mapping], action: str) -> list[tuple]:
    """``entries``, in order, whose action is ``action`` or the wildcard ``*`` (which matches any action
    under last-match-wins), as ``(resource, effect)`` pairs -- the ordered view `editor_twin_problems`
    compares, so that a `*` entry interleaved between an `edit` entry and its editor twin is weighed
    identically on both sides rather than erased by a position-blind set comparison."""
    return [_entry_key(e) for e in entries if e.get("action") in (action, "*")]


def editor_twin_problems(entries: Sequence[Mapping]) -> list[str]:
    """Where a block (``child_config``'s base or agent permissions) breaks the editor-twin bound: for each
    ``EDITOR_TOOLS`` id, the ordered subsequence of entries matching that id or `*` must equal, element for
    element in resource and effect, the ordered subsequence of entries matching `edit` or `*` -- an editor
    entry is never invented free-hand, an `edit` grant or deny is never silently withheld from the gated
    editor, and the two resolve identically under `evaluate_permission`'s last-match-wins even when a `*`
    entry sits between an `edit` entry and its twin. A same-key check alone would miss that last case: a
    `*` deny between a matched `edit allow *` and `agent_edit allow *` pair resolves `edit` to deny and the
    editor to allow, though every entry still has a same-key twin -- caught here because the two entries'
    *subsequences*, not just their key sets, are compared."""
    edit_seq = _matching_subsequence(entries, "edit")
    edit_counts = Counter(edit_seq)
    problems: list[str] = []
    for tool in oe.EDITOR_TOOLS:
        tool_seq = _matching_subsequence(entries, tool)
        tool_counts = Counter(tool_seq)
        missing = edit_counts - tool_counts
        extra = tool_counts - edit_counts
        problems += [f"{tool} is missing the edit twin {k}" for k in sorted(missing.elements())]
        problems += [f"{tool} has {k} with no edit twin" for k in sorted(extra.elements())]
        if not missing and not extra and tool_seq != edit_seq:
            problems.append(f"{tool}'s twin order diverges from edit's: {tool_seq} != {edit_seq}")
    return problems


def _with_editor_twins(entries: list[dict]) -> list[dict]:
    """``entries`` plus, for every ``edit`` entry, one twin per ``EDITOR_TOOLS`` id with only the action
    renamed -- the derived-equality the gated editor needs to be offered and bounded exactly as ``edit``
    already is (allow and deny, credential denies included), satisfying ``editor_twin_problems``."""
    twins = [{**e, "action": tool} for e in entries if e.get("action") == "edit" for tool in oe.EDITOR_TOOLS]
    return entries + twins


def _denies_a_tool_no_allow_reaches(rule: str, allowed_actions: Collection[str]) -> bool:
    """Whether the base `*` deny already refuses everything this deny rule refuses, so dropping it loses
    nothing. A tool with a known OpenCode mapping is covered only when none of its actions is in an
    emitted allow (`allowed_actions`); any other tool is covered only when it belongs to a family no
    allow reaches (`UNREACHED_TOOLS`, `UNREACHED_TOOL_PREFIXES`). Everything else stays unmapped."""
    tool = _parse_rule(rule)[0]
    if tool in TOOL_ACTIONS:
        return not set(TOOL_ACTIONS[tool]) & set(allowed_actions)
    return tool in UNREACHED_TOOLS or tool.startswith(UNREACHED_TOOL_PREFIXES)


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
    deny rules; the credential deny set last. A rule that cannot be mapped is dropped and reported in
    `PermissionPlan.unmapped`, and the spawner refuses a spawn that has one; the one exception is a deny
    the base deny already covers, reported in `PermissionPlan.covered`: a deny of a tool family no allow
    reaches (`WebFetch`, `WebSearch`, `Task`, `Agent`, `mcp__*`), or of a mapped tool none of whose
    OpenCode actions is in an emitted allow. A `Grep` or `Glob` deny is never covered, since the working
    directory's read allow includes `grep` and `glob`.

    A path outside the working directory is first judged as the action `external_directory` of its
    directory, so every directory a grant reaches outside it is opened, and `PermissionPlan.opened` names
    each opening. Because `*` matches any string, an opening of `<dir>/*` covers all of `<dir>`, and the
    resource of `grep` and `glob` is the search pattern, not a path, so no entry can bound them to one
    file of an opened directory. An allow of a single outside file that no other grant or added directory
    already opens the directory of is therefore unmapped (`SINGLE_FILE_REASON`): its parent stays unopened
    and a read of the file is refused."""
    base = [{"action": "*", "resource": "*", "effect": "deny"}]
    roots = list(dict.fromkeys([workdir, *add_dirs]))
    agent: list[dict] = []
    opened: list[str] = []
    unmapped: list[str] = []
    covered: list[str] = []

    def open_directory(pattern: str) -> None:
        if pattern not in opened:
            opened.append(pattern)
            agent.extend(_entries(("external_directory",), [pattern], "allow"))

    for root in roots:
        patterns = directory_patterns(root)
        for whole in _outside_openings(patterns, workdir)[0]:
            open_directory(whole)
        agent += _scoped(READ_ACTIONS, patterns, workdir, "allow")
    if mode == "acceptEdits":
        for root in roots:
            agent += _with_editor_twins(_scoped(("edit",), directory_patterns(root), workdir, "allow"))
    grants = {rule: _file_grant(rule, workdir) for rule in allow}
    for grant in grants.values():
        for whole in _outside_openings(grant[1], workdir)[0] if grant else ():
            open_directory(whole)
    for effect, rules in (("allow", allow), ("deny", deny)):
        for rule in rules:
            mapped = map_rule(rule, workdir, effect)
            if mapped is None:
                if effect == "deny" and _denies_a_tool_no_allow_reaches(
                        rule, {e["action"] for e in agent if e["effect"] == "allow"}):
                    covered.append(rule)
                else:
                    unmapped.append(f"{effect}: {rule}")
                continue
            grant = grants.get(rule) if effect == "allow" else None
            if grant and any(not any(_under(whole, parent) for whole in opened)
                             for parent in _outside_openings(grant[1], workdir)[1]):
                unmapped.append(f"{effect}: {rule} ({SINGLE_FILE_REASON})")
                continue
            agent += _with_editor_twins(mapped)
    denies = _with_editor_twins(credential_denies(credentials, workdir))
    return PermissionPlan(base + denies, agent + denies, unmapped, opened, covered)


def find_blanket_allow(config: Mapping, opened: Sequence[str] = ()) -> list[dict]:
    """The allow entries of a config, top level or in an agent block, that are wider than a stage's grants:
    any allow of every action; any allow of every resource of an action that is neither a file action nor
    `external_directory`; and any `external_directory` allow whose directory is not in `opened`, the
    directories the stage's grants account for.

    A file action's resource `*` is not limited to the working directory by itself: OpenCode gives a path
    inside the working directory relative, and anything else first needs an `external_directory` allow, so
    `external_directory` is the only outer bound, and for `glob` and `grep` (whose resource is the search
    pattern) the only bound there is."""
    blocks = [config.get("permissions") or []]
    blocks += [(agent or {}).get("permissions") or [] for agent in (config.get("agents") or {}).values()]
    unbounded = FILE_ACTIONS | {"external_directory"}
    found = []
    for block in blocks:
        for entry in block:
            if entry.get("effect") != "allow":
                continue
            action, resource = entry.get("action"), entry.get("resource")
            if action == "*" or (resource == "*" and action not in unbounded) or (
                    action == "external_directory" and resource not in opened):
                found.append(entry)
    return found


def redacted_config(config: Mapping) -> dict:
    """A copy of a child's config with each provider's block replaced by a marker, for a print or a log:
    a block taken from the user's own OpenCode config may carry a literal key."""
    body = dict(config)
    for key in ("provider", "providers"):
        if isinstance(body.get(key), Mapping):
            body[key] = {name: "<redacted>" for name in body[key]}
    return body


def child_config(kind: str, plan: PermissionPlan, shim_directory: Path) -> dict:
    """The inline config body of a child: the provider, the gate shim and the kind's agent."""
    body = dict(opencode_env.provider_config() or {})
    body["plugins"] = [f"{oe.FILE_SPEC_PREFIX}{shim_directory}"]
    body["permissions"] = plan.base
    body["agents"] = {agent_name(kind): {"permissions": plan.agent}}
    return body


def evaluate_permission(entries: Sequence[Mapping], action: str, path: str, workdir: str) -> str:
    """OpenCode 2.3.2's own verdict on ``action`` at an absolute ``path``, from a list of ``{action, resource,
    effect}`` permission entries (``permission_config``'s shape): the last matching entry wins, ``*`` in a
    resource matches any string (``/`` included), a path inside ``workdir`` is matched relative to it (as
    ``child_config``'s entries carry both forms), and a path outside it must first be allowed as an
    ``external_directory`` of its own directory. No match at all denies. The single evaluator the gated editor
    uses for a child's write scope (E6) and the permission tests exercise, not a copy."""
    def verdict(act: str, resource: str) -> str:
        found = "deny"
        for entry in entries:
            if entry.get("action") in (act, "*") and fnmatch.fnmatchcase(resource, str(entry.get("resource", ""))):
                found = entry.get("effect", "deny")
        return found

    if path == workdir or path.startswith(workdir + "/"):
        return verdict(action, path[len(workdir) + 1:] or ".")
    if verdict("external_directory", path.rsplit("/", 1)[0] + "/*") != "allow":
        return "deny"
    return verdict(action, path)


def is_root_launch(environ: Mapping[str, str]) -> bool:
    """Whether ``environ`` is a real root launch's own environment: ``OPENCODE_CONFIG`` resolves to the one
    fixed path a root launch always writes (``opencode_launch.launch_config_file``, keyed off the integration
    directory ``environ`` itself implies — the same override-or-``agent_home()`` fallback ``protected_paths``
    uses). A spawned child's own config sits at a different path under the same integration
    (``spawn_layout``'s ``spawns/<id>/config.json``, never ``spawns/launch/config.json``), so it never
    matches; neither does an environment with ``OPENCODE_CONFIG`` unset or pointing anywhere else. There is
    no positive-evidence shortcut here — root is earned by matching the real launch path, not assumed from
    absence (E6)."""
    config_path = environ.get(oe.OPENCODE_CONFIG_ENV)
    if not config_path:
        return False
    from . import opencode_launch  # deferred: opencode_launch imports this module

    integration = environ.get(oe.INTEGRATION_ENV) or str(config_root.agent_home() / "opencode")
    launch_path = opencode_launch.launch_config_file(Path(integration))
    return os.path.realpath(config_path) == os.path.realpath(launch_path)


def child_permission_entries(environ: Mapping[str, str]) -> list[dict] | None:
    """The requesting child's own permission entries (``child_config``'s single ``agents`` block), from the
    file ``OPENCODE_CONFIG`` names in ``environ``; None only for a real root launch (``is_root_launch``),
    bounded by the rows only. Anything else — a missing or unreadable config, a malformed one, an agent with
    no entries, ``OPENCODE_CONFIG`` unset entirely — is an empty list, which ``evaluate_permission`` denies
    every path: there is no fallback confinement that reads absence of a record as root (E6)."""
    if is_root_launch(environ):
        return None
    config_path = environ.get(oe.OPENCODE_CONFIG_ENV)
    if not config_path:
        return []
    try:
        config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    agents = config.get("agents") if isinstance(config, dict) else None
    if not isinstance(agents, dict) or not agents:
        return []
    block = next(iter(agents.values()))
    entries = block.get("permissions") if isinstance(block, dict) else None
    return entries if isinstance(entries, list) else []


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
    """The paths of one spawn under the integration directory. Names only; nothing is created.

    Every XDG root, `XDG_DATA_HOME` included, lives under the spawn's own `directory`: a child's
    session store must not be the one a concurrent root or sibling spawn has open, since OpenCode
    keeps its sessions in a single SQLite file per data home and a second writer on the same file
    hits `database is locked`."""
    home = Path(integration or oe.child_integration_dir())
    directory = home / "spawns" / spawn_id
    return SpawnLayout(
        directory, directory / "config.json", directory / "extra-rows.toml", directory / "gates.log",
        directory / "setup.marker",
        {"XDG_CONFIG_HOME": str(directory / "config"), "XDG_DATA_HOME": str(directory / "data"),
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


def remove_layout(layout: SpawnLayout) -> None:
    """Delete the spawn's own directory, config, extra rows, gate log, state, cache and data (session
    store) alike: the config may hold a provider block taken from the user's own OpenCode config, and
    the data directory is this spawn's own, not the integration-wide one. Any reader of the child's
    usage (the spawn-cost ledger) must run before this, while the store still exists.

    Inside a probe harness run root the directory stays: it is scratch by construction, holds a stub
    provider only, and the live cases read its `gates.log` and `config.json` after the spawner exits."""
    if not in_harness_root():
        shutil.rmtree(layout.directory, ignore_errors=True)


def child_env(base: Mapping[str, str], layout: SpawnLayout, bridge: str) -> dict:
    """The child's environment: `base`, which the spawner has already cleared of the parent's harness ids
    (`dropped_env`), the per-spawn roots, the config file and the variables that point the shim at the
    bridge, its log and the extra rows."""
    return opencode_env.session_env(
        base, xdg=layout.xdg, config_file=layout.config_file, integration=layout.integration, bridge=bridge,
        gate_log=layout.gate_log, setup_marker=layout.setup_marker,
        state_home=opencode_env.launching_state_home(base),
        extra={oe.EXTRA_ROWS_ENV: str(layout.extra_rows_file)})


def launch_argv(kind: str, model: str) -> list[str]:
    """The child's command line, prompt excluded (it travels on standard input)."""
    return [host_llm.binary_for(HOST_OPENCODE), *RUN_FLAGS, "--model", model, "--agent", agent_name(kind)]


def resume_argv(kind: str, model: str, session: str) -> list[str]:
    return [*launch_argv(kind, model), "-s", session]


def new_spawn_id() -> str:
    return uuid.uuid4().hex


def payload_from_events(stdout: str, model: str | None = None) -> dict | None:
    """A Claude-shaped result payload (`result`, `session_id`, `is_error`, `cost_usd`) of an `opencode run`
    JSON event stream: the last `text` part (Claude's `result` holds only the final message), the session
    id of the events, an error when an event is of type `error`. None when the stream carries no event."""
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
    payload = {"type": "result", "result": texts[-1] if texts else "", "session_id": session, "is_error": error,
               "cost_usd": None}
    if model:
        payload["modelUsage"] = {model: {}}
    return payload
