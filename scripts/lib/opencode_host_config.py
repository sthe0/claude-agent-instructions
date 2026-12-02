"""The per-machine settings of the OpenCode host, resolved from the environment and one uncommitted file.

Settings: `opencode-provider` (a table `{id, base_url}`), `opencode-model-low|medium|high`,
`opencode-credential-env` (the NAME of the variable that holds the API key) and
`opencode-credential-file` (the path of a mode-0600 file that holds it). The file is
`opencode.local.toml` directly under the agent home; a file of that name in a repository, in memory or in
the working directory is never read, so a credential left there is ignored.

Each setting is looked up in SOURCE_ORDER; the first source that holds it wins. The credential file's own
path is read from the file only (FILE_ONLY_KEYS): `opencode-gate-bridge.py credential-paths` lists the
paths the gates deny from that file, so a path taken from the environment would be used by the launch and
denied by no gate.
"""
from __future__ import annotations

import json
import os
import tomllib
from typing import Mapping

from .config_root import agent_home
from .opencode_events import SETTINGS_FILE

SOURCE_ORDER = ("env", "file")
TIERS = ("low", "medium", "high")
PROVIDER_KEY = "opencode-provider"
CREDENTIAL_ENV_KEY = "opencode-credential-env"
CREDENTIAL_FILE_KEY = "opencode-credential-file"
MODEL_KEYS = tuple(f"opencode-model-{tier}" for tier in TIERS)
KEYS = (PROVIDER_KEY, *MODEL_KEYS, CREDENTIAL_ENV_KEY, CREDENTIAL_FILE_KEY)
FILE_ONLY_KEYS = frozenset({CREDENTIAL_FILE_KEY})
ENV_NAMES = {
    PROVIDER_KEY: "AGENT_OPENCODE_PROVIDER",
    CREDENTIAL_ENV_KEY: "AGENT_OPENCODE_CREDENTIAL_ENV",
    **{f"opencode-model-{tier}": f"AGENT_OPENCODE_MODEL_{tier.upper()}" for tier in TIERS},
}


def settings_path():
    return agent_home() / SETTINGS_FILE


def _file_table() -> dict:
    try:
        return tomllib.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _from_env(key: str, environ: Mapping[str, str], _table: Mapping) -> object | None:
    name = ENV_NAMES.get(key)
    if key in FILE_ONLY_KEYS or name is None:
        return None
    text = environ.get(name)
    if not text:
        return None
    if key != PROVIDER_KEY:
        return text
    try:
        return json.loads(text)
    except ValueError:
        return None


def _from_file(key: str, _environ: Mapping[str, str], table: Mapping) -> object | None:
    return table.get(key)


_SOURCES = {"env": _from_env, "file": _from_file}


def resolve(environ: Mapping[str, str] | None = None) -> dict:
    """The settings that some source holds, keyed by setting name."""
    env = os.environ if environ is None else environ
    table = _file_table()
    resolved: dict = {}
    for key in KEYS:
        for source in SOURCE_ORDER:
            value = _SOURCES[source](key, env, table)
            if value is not None and value != "":
                resolved[key] = value
                break
    return resolved
