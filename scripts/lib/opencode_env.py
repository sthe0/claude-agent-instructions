"""The environment and inline config of an `opencode run` single call.

One module builds what `lib.host_llm` hands the child: the XDG_* and OPENCODE_* isolation that keeps
the user's own OpenCode config out of the call, the tool-less agent `agent-single-call` (every tool
denied), and the generated config file that carries the provider. The per-machine settings live in
the uncommitted `opencode.local.toml` under the agent home, each also settable from the environment
(`lib.opencode_host_config` holds the names, the order and the one setting that is file-only):

    opencode-provider = { id = "<provider id>", base_url = "<OpenAI-compatible base URL>" }
    opencode-model-low = "<model id>"       # also -medium, -high; "<provider id>/<model id>" is accepted
    opencode-credential-env = "<NAME>"      # the API key is read by OpenCode from this env var
    opencode-credential-file = "<path>"     # or from this file

Without `opencode-provider` the `provider` block of the user's `~/.config/opencode/opencode.json[c]`
is read, never written. A credential is only ever named here, never held in a file Core commits.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Mapping

from . import config_root
from . import opencode_events as oe
from . import opencode_host_config
from .opencode_host_config import SETTINGS_FILE, TIERS
from .runtime_models import HOST_OPENCODE

AGENT_NAME = "agent-single-call"
OPENAI_COMPATIBLE_PACKAGE = "aisdk:@ai-sdk/openai-compatible"
DISABLE_AUTOUPDATE = "OPENCODE_DISABLE_AUTOUPDATE"
ISOLATION_ENV_KEYS = (
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "OPENCODE_CONFIG",
    "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT", DISABLE_AUTOUPDATE,
)
_COMMENTS = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)


def settings() -> dict:
    return opencode_host_config.resolve()


def user_config_provider() -> dict | None:
    """The `provider` block of the user's own OpenCode config; the file is only read."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        try:
            text = base.joinpath(name).read_text(encoding="utf-8")
        except OSError:
            continue
        text = _COMMENTS.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
        try:
            provider = json.loads(text).get("provider")
        except (ValueError, AttributeError):
            continue
        if isinstance(provider, dict) and provider:
            return provider
    return None


def provider_setting() -> dict | None:
    value = settings().get("opencode-provider")
    if isinstance(value, dict) and value.get("id") and value.get("base_url"):
        return {"id": str(value["id"]), "base_url": str(value["base_url"])}
    return None


def model_setting(complexity: str) -> str | None:
    """The `<provider id>/<model id>` launch id of a tier, or None when none is configured."""
    if complexity not in TIERS:
        raise ValueError(f"unknown complexity {complexity!r}; must be one of {TIERS}")
    value = settings().get(f"opencode-model-{complexity}")
    if not isinstance(value, str) or not value:
        return None
    if "/" in value:
        return value
    provider = provider_setting()
    return f"{provider['id']}/{value}" if provider else value


def _bare_model(launch_id: str) -> str:
    return launch_id.split("/", 1)[-1]


_KEY_NAMES = frozenset({"apikey", "api_key"})
_REFERENCE = re.compile(r"\{(env|file):[^{}]+\}")


def has_literal_key(block: object) -> bool:
    """True when `block` (a provider block read from the user's OpenCode config) holds an API key by
    value: any `apiKey` string that is not an `{env:NAME}` or `{file:PATH}` reference."""
    if isinstance(block, dict):
        return any(
            (str(name).lower() in _KEY_NAMES and isinstance(value, str) and not _REFERENCE.fullmatch(value))
            or has_literal_key(value)
            for name, value in block.items())
    if isinstance(block, list):
        return any(has_literal_key(item) for item in block)
    return False


def provider_config() -> dict | None:
    """The generated config body that carries the provider; None when no provider is available."""
    configured = provider_setting()
    if configured is None:
        user = user_config_provider()
        return {"provider": user} if user else None
    table = settings()
    models = {}
    for tier in TIERS:
        launch_id = model_setting(tier)
        if launch_id:
            models[_bare_model(launch_id)] = {"name": _bare_model(launch_id)}
    options = {"baseURL": configured["base_url"]}
    if table.get("opencode-credential-env"):
        options["apiKey"] = "{env:%s}" % table["opencode-credential-env"]
    elif table.get("opencode-credential-file"):
        options["apiKey"] = "{file:%s}" % table["opencode-credential-file"]
    body = {
        "providers": {configured["id"]: {
            "name": configured["id"], "package": OPENAI_COMPATIBLE_PACKAGE,
            "settings": options, "models": models,
        }},
        "enabled_providers": [configured["id"]],
    }
    small = next((model_setting(t) for t in TIERS if model_setting(t)), None)
    if small:
        body["small_model"] = small
    return body


def agent_definition() -> dict:
    return {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}


def config_content() -> str:
    return json.dumps({"agents": {AGENT_NAME: agent_definition()}})


def not_ready() -> tuple[str, str] | None:
    """(code, detail) of what keeps a single call from launching under OpenCode, else None."""
    if shutil.which("opencode") is None:
        return "binary_missing", "`opencode` is not on PATH"
    if provider_config() is None:
        return "provider_unconfigured", f"no `opencode-provider` in {SETTINGS_FILE} and no provider in the user's OpenCode config"
    return None


def _root() -> Path:
    root = Path(tempfile.gettempdir()) / f"opencode-single-call-{os.getuid()}"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _write_if_changed(path: Path, text: str) -> None:
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    scratch = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    scratch.write_text(text, encoding="utf-8")
    os.replace(scratch, path)


def launching_state_home(environ: Mapping[str, str]) -> str:
    """The state home the process that launches an OpenCode session has: the one it already carries from its
    own launch, else `XDG_STATE_HOME` (absolute), else `~/.local/state`. The session's own `XDG_STATE_HOME`
    lies in the integration directory, so the engine reads this variable to place its evidence where a
    Claude session of the same user would. A value inside an integration directory (the default one, or one
    the environment names) is not a state home of the user's: it is passed over, never carried on."""
    inside = _integration_dirs(environ)
    for name in (oe.LAUNCH_STATE_HOME_ENV, "XDG_STATE_HOME"):
        value = environ.get(name)
        if value and os.path.isabs(value) and not any(_is_within(value, root) for root in inside):
            return value
    return str(Path.home() / ".local" / "state")


def _integration_dirs(environ: Mapping[str, str]) -> list[Path]:
    named = [Path(environ[name]) for name in (oe.INTEGRATION_ENV, oe.CHILD_INTEGRATION_ENV) if environ.get(name)]
    return [Path(os.path.realpath(root)) for root in (*named, config_root.agent_home() / "opencode")]


def _is_within(path: str, root: Path) -> bool:
    return Path(os.path.realpath(path)).is_relative_to(root)


def session_env(
    base: Mapping[str, str], *, xdg: Mapping[str, str], config_file: Path, integration: Path, bridge: str,
    gate_log: Path, setup_marker: Path, state_home: str, extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment of an OpenCode session bound to the integration: `base`, the XDG roots, project
    config off, the config file, the runtime-host marker, the state home of the launching process
    (`launching_state_home`) and the variables that point the gate shim at the bridge, its log and its setup
    marker. The launch and a spawned child both build theirs here; `extra` holds what only one of them sets."""
    env = dict(base)
    env.update(xdg)
    env.update(oe.PROJECT_CONFIG_OFF)
    env.update({
        oe.LAUNCH_STATE_HOME_ENV: state_home,
        "OPENCODE_CONFIG": str(config_file),
        DISABLE_AUTOUPDATE: "1",
        oe.RUNTIME_HOST_ENV: HOST_OPENCODE,
        oe.INTEGRATION_ENV: str(integration),
        oe.GATE_BRIDGE_ENV: bridge,
        oe.GATE_PYTHON_ENV: sys.executable,
        "AGENT_GATE_LOG": str(gate_log),
        "AGENT_GATE_SETUP_MARKER": str(setup_marker),
    })
    env.update(extra or {})
    return env


def run_kwargs(base_env: dict | None = None) -> dict:
    """kwargs for `subprocess.run` of one `opencode run` call: the env keeps the real HOME and
    agent home and replaces the config, data, state and cache roots; cwd is an empty directory."""
    root = _root()
    dirs = {name: root / name for name in ("config", "data", "state", "cache", "config-dir", "cwd")}
    for directory in dirs.values():
        directory.mkdir(parents=True, exist_ok=True)
    config_file = root / "config.json"
    _write_if_changed(config_file, json.dumps(provider_config() or {}, indent=2, sort_keys=True))
    env = dict(os.environ if base_env is None else base_env)
    env.update({
        "XDG_CONFIG_HOME": str(dirs["config"]), "XDG_DATA_HOME": str(dirs["data"]),
        "XDG_STATE_HOME": str(dirs["state"]), "XDG_CACHE_HOME": str(dirs["cache"]),
        "OPENCODE_CONFIG": str(config_file), "OPENCODE_CONFIG_DIR": str(dirs["config-dir"]),
        "OPENCODE_CONFIG_CONTENT": config_content(), DISABLE_AUTOUPDATE: "1",
    })
    return {"cwd": str(dirs["cwd"]), "env": env}
