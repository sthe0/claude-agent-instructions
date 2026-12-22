"""Last-activity helper for the session reaper rules (R2, R4).

Difficulty removed: a reaper that removes a session's residue by age needs one
definition of when that session was last active, shared by every rule, or the
rules disagree about the same directory and the runner's keep-wins arbitration
makes the disagreement permanent.

``last_activity`` reports the newest of the modification time of the session's
engine state file, the end times of its recorded runs, the modification times of
its transcripts, the heartbeat and modification time of its scope record, and
the newest file time under the directories passed in ``tree_paths`` (a
directory's own time is not activity). It answers a time for every kind of
session — with an engine state file, without one, known only by a transcript,
resolved — and no time (None) only when it cannot report activity: a record of
the session exists and cannot be read or parsed, or nothing of the session is
known at all (no engine state file, no transcript, no scope record and no file
in the ``tree_paths`` directories). No time means "inactivity cannot be
proven", never "inactive": every rule that reads it keeps the entry.

Nothing here reads the wall clock and nothing caches across a scan; each rule
calls the helper once per candidate per scan. Unreadable records are
distinguished from absent ones by existence, so a caller that wants "no record
at all" reads that itself, before it asks the helper.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from lib import config_root
from session_scope import registry as scope_registry


def _state_times(state_path: "Path | None", times: "list[float]") -> bool:
    """Append the state file's mtime and its runs' end times; False when it is
    present but unreadable or unparseable."""
    if state_path is None or not os.path.exists(state_path):
        return True
    try:
        times.append(os.stat(state_path).st_mtime)
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    runs = data.get("effort_child_runs")
    if not isinstance(runs, list):
        return True
    for run in runs:
        if not isinstance(run, dict):
            continue
        ended = run.get("ended")
        if isinstance(ended, (int, float)) and not isinstance(ended, bool):
            times.append(float(ended))
    return True


def _transcript_times(session_id: str, times: "list[float]") -> bool:
    """Append the mtimes of the session's transcripts; False when one is present
    but unreadable (a transcript named for the session is a record of it)."""
    for root in config_root.projects_roots():
        try:
            paths = sorted(root.glob(f"*/{session_id}.jsonl"))
            for path in paths:
                times.append(os.stat(path).st_mtime)
        except OSError:
            return False
    return True


def _scope_times(session_id: str, times: "list[float]") -> bool:
    """Append the scope record's heartbeat and the file's mtime; False when the
    record is present but unreadable or unparseable."""
    scopes = config_root.agentctl_scopes_dir()
    path = scope_registry.scope_path(scopes, session_id)
    if not os.path.exists(path):
        return True
    record = scope_registry.load(scopes, session_id)
    if record is None:
        return False
    try:
        times.append(os.stat(path).st_mtime)
    except OSError:
        return False
    times.append(float(record.heartbeat_ts))
    return True


def _newest_file_time(root: str, best: "float | None") -> "tuple[float | None, bool]":
    """``(newest file time under root, readable)``; a missing root answers
    ``(None, True)`` — nothing known, nothing unreadable. A directory's own
    time is not activity: only files under it count, symlinks not followed."""
    try:
        entries = os.scandir(root)
    except FileNotFoundError:
        return best, True
    except OSError:
        return None, False
    with entries:
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                return None, False
            if stat.S_ISDIR(st.st_mode):
                best, ok = _newest_file_time(entry.path, best)
                if not ok:
                    return None, False
            else:
                best = st.st_mtime if best is None else max(best, st.st_mtime)
    return best, True


def last_activity(
    session_id: str, tree_paths: "tuple[str, ...] | list[str]" = (), now: "float | None" = None
) -> "float | None":
    """The newest activity time of the session, or None when inactivity cannot
    be proven: a record exists and cannot be read, or nothing of the session is
    known at all (``now`` is accepted for the caller's clock and not used)."""
    times: "list[float]" = []
    readable = _state_times(config_root.resolve_agentctl_state_file(session_id), times)
    readable = _transcript_times(session_id, times) and readable
    readable = _scope_times(session_id, times) and readable
    best: "float | None" = max(times) if times else None
    for tree in tree_paths or ():
        best, ok = _newest_file_time(tree, best)
        if not ok:
            return None
    if not readable:
        return None
    if best is None:
        return None
    return best