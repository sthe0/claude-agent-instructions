"""Delay repeated login timeouts on an existing recurring task.

Read only the tail of the caller's own transcript. Require a fresh scheduler
event and the same job, prompt and session as a previous failed scheduled
turn. Unknown input always leaves the prompt alone. No credential lookup,
model switch, login attempt or creation of another timer.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import datetime
from pathlib import Path

from lib import config_root

BACKOFF = (20 * 60, 40 * 60, 80 * 60, 120 * 60)
TAIL = 512 * 1024
FAILURE = "Login reached its time limit · Please run /login"


def _glm(payload):
    explicit = payload.get("model") or os.getenv("ANTHROPIC_MODEL")
    models = [explicit] if explicit else [os.getenv(f"ANTHROPIC_DEFAULT_{s}_MODEL", "")
                                           for s in ("SONNET", "OPUS")]
    for model in models:
        if not isinstance(model, str):
            return False
        family, _, version = model.rsplit("/", 1)[-1].partition("-")
        if family.lower() != "glm" or not version[:1].isdigit():
            return False
    return True


def _events(path, session):
    if path.name != session + ".jsonl" or not stat.S_ISREG(path.lstat().st_mode):
        return
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        tail = f.read() if size < 32768 else os.pread(f.fileno(), 32768, size - 32768)
        if b"scheduled_task_fire" not in tail:
            return
        start = max(0, size - TAIL)
        if len(tail) < size:
            tail = os.pread(f.fileno(), size - start, start)
        if len(tail) != size - start or os.fstat(f.fileno()).st_size != size:
            return
    for raw in reversed(tail.splitlines()[int(start > 0):]):
        if not raw.strip():
            continue
        row = json.loads(raw)
        kind = row.get("type")
        if kind in {"file-history-snapshot", "api-request", "api-request-shape",
                    "api-request-route", "api-request-blob", "attachment", "queue-operation",
                    "last-prompt", "ai-title", "agent-name", "mode", "permission-mode",
                    "session-owner", "atis-latch", "tools-used"}:
            continue
        if row.get("sessionId") != session or row.get("isSidechain"):
            return
        yield row


def _time(row):
    return datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()


def _job(row, prompt, user=None):
    if (row.get("type") != "system" or row.get("subtype") != "scheduled_task_fire"
            or not row.get("taskId") or not row.get("cron") or row.get("recurring") is False
            or row.get("prompt") not in (prompt, prompt[:200])):
        return None
    if user is not None:
        if (user.get("type") != "user" or user.get("turnOrigin") != "scheduled"
                or user.get("promptSource") != "system" or user.get("isMeta") is not True
                or not row.get("uuid") or user.get("parentUuid") != row["uuid"]
                or user["message"]["content"] != prompt):
            return None
    return row["taskId"], row["cron"]


def _timeout(row):
    return (row.get("type") == "assistant" and row.get("isApiErrorMessage") is True
            and row.get("error") == "authentication_failed"
            and any(v.get("type") == "text" and v.get("text") == FAILURE
                    for v in row["message"]["content"]))


def _delay(events, prompt, now):
    current = next(events, {})
    # The scheduler writes the fire before the prompt. Some versions
    # already include the user row when the hook opens the transcript.
    user = current if current.get("type") == "user" else None
    fire = next(events, {}) if user else current
    job = _job(fire, prompt, user)
    if not job or not 0 <= now - _time(fire) <= 15:
        return None
    failures = []
    error = None
    for row in events:
        if not error and _timeout(row):
            error = row
            continue
        if not error and _job(row, prompt) == job:
            # A previously suppressed tick may leave only its fire marker.
            continue
        if row.get("type") != "user":
            break
        prior = next(events, {})
        if _job(prior, prompt, row) != job:
            break
        if error is not None:
            when = _time(error)
            if not _time(prior) <= when <= (failures[-1][0] if failures else now):
                return None
            failures.append((when, error["uuid"]))
            error = None
    if not failures:
        return None
    due = failures[0][0] + BACKOFF[min(len(failures), len(BACKOFF)) - 1]
    if due <= now:
        return None
    return job[0], [f[1] for f in failures], due


def _notice(session, task, errors):
    """Claim the most recent error once. Intersection with earlier claimed
    errors keeps the notice quiet as older turns roll out of the byte cap."""
    root = config_root.hook_state_dir("scheduled-auth")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    names = [root / hashlib.sha256(json.dumps([session, task, uid]).encode()).hexdigest()
             for uid in errors]
    try:
        names[0].touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return False
    return not any(p.exists() for p in names[1:])


def check(payload, now):
    """UserPromptSubmit decision. Never consume a manual prompt or a child turn."""
    session, prompt = payload.get("session_id"), payload.get("prompt")
    if (os.getenv("AGENTCTL_AUTH_WAIT") == "0" or not session or not prompt
            or not isinstance(prompt, str) or prompt.lstrip().startswith("/")
            or payload.get("agent_id") or payload.get("attachments")
            or payload.get("turnOrigin", "scheduled") != "scheduled"
            or payload.get("turn_origin", "scheduled") != "scheduled"
            or payload.get("prompt_source", "system") != "system"
            or payload.get("hook_event_name") != "UserPromptSubmit"
            or not _glm(payload)):
        return None
    try:
        delay = _delay(_events(Path(payload["transcript_path"]), session), prompt, now)
        if not delay:
            return None
        task, errors, due = delay
        notice = _notice(session, task, errors)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
    result = {"decision": "block", "suppressOutput": True,
              "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}}
    if notice:
        at = datetime.fromtimestamp(due).astimezone().strftime("%H:%M %Z")
        result["systemMessage"] = (
            f"Scheduled login timed out. Use /login or send a manual prompt. "
            f"The same job may retry at its first tick after {at}. The session and provider are unchanged.")
    return result
