"""The form of an OpenCode event: what it is made of, without what it says.

A live run keeps the forms it saw, and `opencode-rule-compare.py` holds them against its own set of events.
"""
from __future__ import annotations


def form(name: str, data: dict) -> str:
    if "input" not in data:
        return name
    return f"{name} {data['tool']}({','.join(sorted(data['input']))})"


ADDED_BY_THE_PLUGIN = ("cwd", "rowsDigest")


def shape(data: dict) -> dict[str, str]:
    """The names and types of the fields OpenCode filled in, an input's own included. A field that is null in one
    event is missing from another: the plugin's JSON drops what is undefined."""
    named = {key: value for key, value in data.items() if key not in ("input", *ADDED_BY_THE_PLUGIN)}
    named |= {f"input.{key}": value for key, value in (data.get("input") or {}).items()}
    return {key: type(value).__name__ for key, value in named.items() if value is not None}
