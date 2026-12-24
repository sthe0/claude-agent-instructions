"""Which engine session a harness session drives.

The harness conversation id (``CLAUDE_CODE_SESSION_ID``, the ``session_id`` in every hook
payload) may drive a different engine session through ``agentctl --session E``. The
production-edit gate only receives the payload, so the cli records here, whenever a verb
saves the state of the session it ran on, that the harness session drives that engine
session; the gate then reads its decision from the engine session it was bound to.

One JSON file per harness session under ``<agentctl dir>/engine-session-bindings``,
holding the bound engine sessions in drive order (the last entry is the most recent).
Recency is the order of the list, not a clock reading, so two drives within one clock
tick still order correctly; each entry's ``ts`` is diagnostic only and is never read back.
A binding whose state file no longer exists is skipped on
read, never trusted.

The same records answer the reverse question, which conversation transcript belongs to an
engine session (``transcript_for_session``): the delivery proof and the writer gate read the
transcript of the conversation that ran the session. ``driving_transcript_for_session`` names
the second transcript a linked child's gates read, that of the conversation which drives it.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path

from lib import config_root

BINDINGS_DIRNAME = "engine-session-bindings"

# The environment variables that carry the harness conversation id, in precedence order:
# Claude Code sets the first; a host without it passes the second.
HARNESS_SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID")


def harness_session_id(environ=None) -> str | None:
    """The harness conversation id of this process, or None when no host supplied one.

    Under the OpenCode runtime marker the order is reversed: the gate shim exports the id of
    the OpenCode session it runs in, and a Claude id inherited from a parent shell must not
    outrank it."""
    env = os.environ if environ is None else environ
    names = HARNESS_SESSION_ENVS[::-1] if env.get("AGENTCTL_RUNTIME_HOST") == "opencode" else HARNESS_SESSION_ENVS
    for name in names:
        value = env.get(name)
        if value:
            return value
    return None


def _bindings_dir() -> Path:
    return config_root.agentctl_dir() / BINDINGS_DIRNAME


def _binding_path(harness_session: str) -> Path:
    return _bindings_dir() / f"{config_root.sanitize_session_id(harness_session)}.json"


def _read(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = data.get("driven") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("session"), str)]


def record_drive(harness_session: str, engine_session: str, now: dt.datetime) -> bool:
    """Record the drive. Report a switch only after the new binding is durable."""
    if not harness_session or not engine_session:
        return False
    engine = config_root.sanitize_session_id(engine_session)
    path = _binding_path(harness_session)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        entries = _read(path)
        switched = bool(entries and entries[-1]["session"] != engine)
        entries = [e for e in entries if e["session"] != engine]
        entries.append({"session": engine, "ts": now.isoformat(timespec="seconds")})
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        try:
            tmp.write_text(json.dumps({"driven": entries}), encoding="utf-8")
            os.replace(tmp, path)
            return switched
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


def driven_sessions(harness_session: str) -> list[str]:
    """Every engine session bound to ``harness_session`` whose state file exists, most
    recently driven first."""
    if not harness_session:
        return []
    entries = _read(_binding_path(harness_session))
    return [
        e["session"] for e in reversed(entries)
        if config_root.resolve_agentctl_state_file(e["session"]) is not None
    ]


def harness_sessions_driving(engine_session: str) -> list[str]:
    """Every harness session recorded as having driven ``engine_session`` (unordered)."""
    if not engine_session:
        return []
    engine = config_root.sanitize_session_id(engine_session)
    return [p.stem for p in binding_paths() if any(e["session"] == engine for e in _read(p))]


def binding_paths() -> list[Path]:
    """Every binding file, sorted by name: the files share one directory, so this is path order
    without comparing thousands of path objects."""
    try:
        return sorted(_bindings_dir().glob("*.json"), key=lambda path: path.name)
    except OSError:
        return []


def harness_index() -> dict[str, list[str]]:
    """``harness_sessions_driving`` for every engine session at once, from one pass over the
    binding files: a reader of many tasks scans the store once rather than once per task."""
    index: dict[str, list[str]] = {}
    for path in binding_paths():
        for engine in dict.fromkeys(e["session"] for e in _read(path)):
            index.setdefault(engine, []).append(path.stem)
    return index


def _is_linked_child(session: str) -> bool:
    return _parent_link(session) is not None


def _parent_link(session: str) -> dict | None:
    """The ``parent_link`` record of linked child ``session``, or None."""
    path = config_root.resolve_agentctl_state_file(session)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    link = data.get("parent_link") if isinstance(data, dict) else None
    return link if isinstance(link, dict) else None


def _shadow_transcripts(name: str) -> list[Path]:
    """The OpenCode shadow transcript of conversation ``name``, written by the gate bridge
    under ``state/transcripts/`` of the integration directory."""
    from lib import opencode_events

    path = opencode_events.shadow_transcript_path(opencode_events.integration_dir(), name)
    return [path] if path.is_file() else []


def transcript_for_session(session: str) -> Path | None:
    """The newest transcript of the conversation that ran engine ``session``, or None.

    A conversation writes its transcript under its harness id, which is the engine session
    id only when the coordinator never passed ``--session``. The candidates are therefore
    ``session`` itself and every harness session bound to it, so continuing an old session
    from a new conversation works. A linked child's harness id equals its engine id by
    construction, and its parent drives it with verbs of its own (approve, resolve) from a
    transcript that may be newer, so a linked child looks only at its own transcript; the
    conversation that drives it is read apart, through ``driving_transcript_for_session``.
    Derived, never supplied: the gated actor must not choose which transcript is checked."""
    if not session:
        return None
    names = [session] if _is_linked_child(session) else [session, *harness_sessions_driving(session)]
    return _newest_transcript(names)


def driving_transcript_for_session(session: str) -> Path | None:
    """The newest transcript of the conversation that drives linked child ``session``, or
    None for any other session.

    A conversation drives a linked child when the bindings of the child name it beside the
    child's own conversation, or, when they name none of which a transcript is found,
    when the bindings of the parent session that the child's ``parent_link`` names tie it
    to that parent. Every
    candidate is a session id taken from a binding, never the newest file of a directory."""
    link = _parent_link(session) if session else None
    if link is None:
        return None
    own = [name for name in harness_sessions_driving(session) if name != session]
    found = _newest_transcript(own)
    if found is not None:
        return found
    parent = link.get("parent_session")
    if not isinstance(parent, str):
        return None
    # The second way also when the first names conversations of which no transcript exists.
    parents = [name for name in harness_sessions_driving(parent) if name != session]
    return _newest_transcript(parents)


def _newest_transcript(names: list[str]) -> Path | None:
    found: list[Path] = []
    for name in dict.fromkeys(names):
        found.extend(config_root.iter_transcripts(f"*/{name}.jsonl"))
        found.extend(_shadow_transcripts(name))
    if not found:
        return None
    return max(found, key=lambda p: p.stat().st_mtime)


def resolve(harness_session: str) -> str | None:
    """The most recently driven engine session of ``harness_session`` that still has a
    state file, or None when nothing is bound (the caller then uses the harness id)."""
    driven = driven_sessions(harness_session)
    return driven[0] if driven else None
