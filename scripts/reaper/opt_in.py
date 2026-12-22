"""Per-machine opt-in for a reaper that deletes things nobody else asked it to.

Difficulty removed: a reaper that proves residue dead is still a deletion on a machine whose
owner has not yet seen what it would remove. The machine keeps one file,
``<agent home>/reaper/opt-in.toml``, with ``<reaper NAME> = true`` for each reaper its owner
enabled; plugin-layer reapers may read the same file. A missing, unreadable or malformed
file, a missing key and any value other than the boolean ``true`` all mean off.

The same file may carry a ``[params.NAME]`` table of per-reaper parameters (``params``); a table
never turns a boolean key off or on, and a file that mixes both is well-formed.
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

from lib import config_root
from session_scope import registry as scope_registry


def opt_in_path() -> Path:
    return config_root.agent_home() / "reaper" / "opt-in.toml"


def _load(path: "Path | None") -> "dict[str, object]":
    with open(path or opt_in_path(), "rb") as handle:
        return tomllib.load(handle)


def enabled(name: str, path: "Path | None" = None) -> bool:
    try:
        return _load(path).get(name) is True
    except (OSError, ValueError):
        return False


def params(name: str, path: "Path | None" = None) -> "dict[str, object]":
    """The ``[params.<name>]`` table, or {} when there is none, the file is missing, or it is malformed
    (a malformed file is reported on stderr)."""
    try:
        table = _load(path).get("params", {})
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"reaper: opt-in file unreadable ({type(exc).__name__}: {exc}); no parameters", file=sys.stderr)
        return {}
    entry = table.get(name) if isinstance(table, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


KEEP_KEY = "keep_sessions"
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def keep_sessions(path: "Path | None" = None) -> "list[str] | None":
    """The machine's keep list: session ids that no reaper may remove, in the scope
    registry's ``_safe`` form; None means no list is usable, so every session is kept.

    The key is a top-level array of the opt-in file, before its first table. None —
    keep everything — is returned when the key is absent (a machine without the list
    removes nothing until the list exists), when the file cannot be read or parsed,
    or when the value is not a list whose every element is a string of the id
    characters A-Z a-z 0-9 ``_`` and ``-``. No reaper caches this across a scan."""
    try:
        data = _load(path)
    except (OSError, ValueError):
        return None
    raw = data.get(KEEP_KEY)
    if not isinstance(raw, list):
        return None
    ids: "list[str] | None" = []
    for element in raw:
        if not isinstance(element, str) or not element or any(c not in _ID_CHARS for c in element):
            return None
        ids.append(scope_registry._safe(element))
    return ids
