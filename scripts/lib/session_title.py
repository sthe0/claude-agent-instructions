"""Repair placeholder Claude titles from the owning task, without writing transcripts."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

from lib import config_root, engine_session_binding

TAIL_BYTES = 64 * 1024
_PLACEHOLDERS = {"", "task", "new task", "untitled", "new session",
                 "задача", "новая задача", "без названия", "новая сессия"}


def placeholder(name: str) -> bool:
    return " ".join(name.casefold().split()).strip(" .…") in _PLACEHOLDERS


def _needs_title(payload: dict, session: str) -> bool:
    """Claude repeats title metadata near the end. Never search the full conversation."""
    path = Path(payload["transcript_path"])
    projects = config_root.agent_home() / "projects"
    if (path.name != session + ".jsonl" or path.parent.parent != projects or path.parent.name == ".."
            or path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode)):
        return False
    with path.open("rb") as stream:
        start = max(0, os.fstat(stream.fileno()).st_size - TAIL_BYTES)
        stream.seek(start)
        tail = stream.read(TAIL_BYTES)
    latest = None
    for line in reversed(tail.splitlines()[int(start > 0):]):
        if b'"ai-title"' not in line[:100] and b'"custom-title"' not in line[:100]:
            continue
        row = json.loads(line)
        if row.get("sessionId") != session or row.get("isSidechain"):
            continue
        if row.get("type") == "custom-title":
            return False
        if row.get("type") == "ai-title" and latest is None:
            latest = row["aiTitle"]
    if latest is not None:
        return placeholder(latest)
    # Never infer a missing title from a truncated tail or race first-turn naming.
    return not start and payload.get("hook_event_name") == "SessionStart"


def _task_title(session: str, current: dict | None, *, resuming: bool) -> str | None:
    from agentctl import pane_title

    sid = engine_session_binding.resolve(session) or session
    if sid != config_root.sanitize_session_id(sid):
        return None
    if sid == session and current is not None:
        state = current
    else:
        path = config_root.agentctl_state_dir() / f"{sid}.json"
        state = json.loads(path.read_bytes())
    if (state.get("session_id") != sid or state.get("node") in (None, "CLOSED")
            or (not resuming and state.get("node") == "RESOLVED")
            or state.get("runtime_host") not in (None, "", "claude")
            or state.get("weight_class") not in ("SUBSTANTIVE", "SMALL_CHANGE")):
        return None
    owner = next((b["root_session_id"] for b in reversed(state.get("host_binds", []))
                  if b.get("root_session_id")), None)
    if owner and owner != session:
        return None
    task = SimpleNamespace(parent_link=state.get("parent_link"),
                           recursion_depth=state.get("recursion_depth", 0))
    if not pane_title.owns_pane(pane_title.read_env(), task)[0]:
        return None
    title, problem = pane_title.normalize_title(state.get("task_title") or "")
    if not problem and title.isprintable() and not placeholder(title):
        return title
    return None


def for_hook(payload: dict, current: dict | None = None) -> str | None:
    """Use only the active profile and native hook identity. A custom name always wins."""
    try:
        event = payload.get("hook_event_name")
        session = payload.get("session_id")
        if (event not in ("SessionStart", "UserPromptSubmit")
                or (event == "SessionStart" and payload.get("source") != "resume")
                or payload.get("session_title") or payload.get("agent_id")
                or not session or session != config_root.sanitize_session_id(session)
                or session != os.getenv("CLAUDE_CODE_SESSION_ID")
                or os.getenv("CLAUDE_CODE_ENTRYPOINT") != "cli"
                or os.getenv("AGENTCTL_RUNTIME_HOST", "claude") != "claude"
                or os.getenv("AGENTCTL_OWN_SESSION") or os.getenv("AGENTCTL_NORM_HANDOFF")
                or not os.getenv("TMUX_PANE") or not _needs_title(payload, session)):
            return None
        return _task_title(session, current, resuming=event == "SessionStart")
    except Exception:
        # A stale binding or damaged metadata must never suppress the hook's context.
        return None


def output(event: str, title: str | None, context: str) -> str:
    """Keep the original plain stdout unless Claude needs a single JSON hook response."""
    if not title:
        return context
    specific = {"hookEventName": event, "sessionTitle": title}
    if context:
        specific["additionalContext"] = context
    return json.dumps({"hookSpecificOutput": specific}, ensure_ascii=False) + "\n"
