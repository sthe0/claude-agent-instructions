"""Reaper `session-evidence-unfinished`: evidence directories of sessions that never finished.

Difficulty removed: a session that never reached RESOLVED leaves its directory in the evidence
store forever, because `core-session-state` keeps every unfinished entry as `not-resolved` and
nothing else ever looked at it — so a busy machine's volume fills with the residue of abandoned
sessions while the finished ones are reclaimed.

Candidates are the top-level entries of the engine's evidence store only (found through
`core-session-state._evidence_root`, so the engine's own resolver decides); the review store is
never a candidate. An entry is removed only when every clause below holds; a failing clause keeps
it with its own slug (`REASONS`), and the verdict's reason begins with the rule's name so the
runner's removal log names the rule.

1. `retention-unset` / `retention-below-floor` — the retention is an integer of days, at least
   `RETENTION_FLOOR_DAYS`, from `[params.session-evidence-unfinished] retention_days` of the
   opt-in file or `--param session-evidence-unfinished.retention_days=N`. Nothing is removed
   without it.
2. `keep-list-unreadable` — the machine's keep list (`opt_in.keep_sessions`) is readable: an
   absent key, an unreadable file and a non-id element all mean no list is usable, and no list
   means no session may be removed under this rule.
3. `no-record` — something of the session is known: an engine state file, a transcript or a
   scope record exists. The entry's own files are not a record of the session; a session known
   only by an entry with old files is kept here, whatever the times of those files.
4. `resolved-session` — the session's engine state is RESOLVED. The entry is kept here and left
   to `core-session-state`; this rule does not change what that reaper removes.
5. `unreadable-record` — the session's activity can be reported (`session_activity.last_activity`
   over the entry itself): no time means a record exists and cannot be read, which is its own
   reason, distinct from `no-record`.
6. `keep-listed` — the session is in the keep list.
7. The proof of life in `reaper.liveness.judge_residue` with the idle floor set to the retention:
   no process holds the entry, no live session owns it, no mount or nested `.git` inside it.
8. `recent-activity` — the newest activity (the session's records and the newest file time under
   the entry) is older than the retention.

Removal is opt-in: `session-evidence-unfinished = true` in `<agent home>/reaper/opt-in.toml`.
Without it a live pass keeps what it would remove (`opt-in-off-would-remove`) and `remove()`
refuses; a dry run still shows `remove`. `remove()` judges every clause again, with fresh state
and a fresh /proc sweep, immediately before deleting through the parent's directory fd.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from lib import config_root
from reaper import liveness, opt_in, session_activity
from reaper.builtin import core_session_state as css
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused, Verdict
from session_scope import registry as scope_registry

NAME = "session-evidence-unfinished"
THROTTLE_HOURS = 24.0
RETENTION_KEY = "retention_days"
RETENTION_FLOOR_DAYS = 3
RESOLVED_NODE = "RESOLVED"

NOT_A_CANDIDATE = "not-a-candidate"
RETENTION_UNSET = "retention-unset"
RETENTION_BELOW_FLOOR = "retention-below-floor"
KEEP_LIST_UNREADABLE = "keep-list-unreadable"
NO_RECORD = "no-record"
RESOLVED_SESSION = "resolved-session"
UNREADABLE_RECORD = "unreadable-record"
KEEP_LISTED = "keep-listed"
RECENT_ACTIVITY = "recent-activity"
OPT_IN_OFF = "opt-in-off-would-remove"
REASONS = (
    RETENTION_UNSET, RETENTION_BELOW_FLOOR, KEEP_LIST_UNREADABLE, NO_RECORD, RESOLVED_SESSION,
    UNREADABLE_RECORD, KEEP_LISTED, RECENT_ACTIVITY,
    liveness.NOT_A_DIRECTORY, liveness.FOREIGN_OWNER, liveness.MOUNT_INSIDE, liveness.SESSION_OWNED,
    liveness.HELD, liveness.HOLDER_SWEEP_INCOMPLETE, liveness.NESTED_GIT, liveness.IDLE_FLOOR,
    liveness.OS_ERROR, liveness.NOT_A_REGULAR_FILE,
)


def _evidence_root() -> "Path | None":
    return css._evidence_root()


def _entries(root: Path) -> "list[str]":
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(str(root), name) for name in names]


def pressure_paths(ctx: ReapContext) -> "list[str]":
    root = _evidence_root()
    return [str(root)] if root is not None else []


def _retention(ctx: ReapContext) -> "tuple[int | None, str | None]":
    value = ctx.params.get(NAME, {}).get(RETENTION_KEY)
    if isinstance(value, str) and re.fullmatch(r"\d+", value.strip()):
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None, RETENTION_UNSET
    if value < RETENTION_FLOOR_DAYS:
        return None, RETENTION_BELOW_FLOOR
    return value, None


def _state_node(state_path: Path) -> "str | None":
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    node = data.get("node")
    return node if isinstance(node, str) else None


def _has_record(session_id: str) -> bool:
    """Something of the session is known: an engine state file, a transcript or a scope record.
    The entry's own files are not a record of the session."""
    if config_root.resolve_agentctl_state_file(session_id) is not None:
        return True
    for root in config_root.projects_roots():
        try:
            if any(True for _ in root.glob(f"*/{session_id}.jsonl")):
                return True
        except OSError:
            return True
    return os.path.exists(scope_registry.scope_path(config_root.agentctl_scopes_dir(), session_id))


def _judgement(path: str, ctx: ReapContext, sweep, mounts) -> liveness.Judgment:
    """Every clause of one entry, in order; a REMOVE judgment names no clause that failed."""
    name = os.path.basename(path)

    def keep(slug: str, detail: str) -> liveness.Judgment:
        return liveness.Judgment(KEEP, slug, detail, 0)

    days, problem = _retention(ctx)
    if problem or days is None:
        return keep(problem or RETENTION_UNSET, f"{RETENTION_KEY} must be an integer of at least {RETENTION_FLOOR_DAYS} days")
    retention_s = days * 86400.0
    keep_list = opt_in.keep_sessions()
    if keep_list is None:
        return keep(KEEP_LIST_UNREADABLE, "the keep list is absent, unreadable or not a list of ids; no session may be removed")
    if not _has_record(name):
        return keep(NO_RECORD, "no engine state file, no transcript and no scope record of this session; the entry's own files are not a record")
    state_path = config_root.resolve_agentctl_state_file(name)
    if state_path is not None and _state_node(state_path) == RESOLVED_NODE:
        return keep(RESOLVED_SESSION, "the session's engine state is RESOLVED; the entry is left to core-session-state")
    activity = session_activity.last_activity(name, (path,), ctx.now)
    if activity is None:
        return keep(UNREADABLE_RECORD, "a record of this session exists and cannot be read; inactivity cannot be proven")
    if name in keep_list:
        return keep(KEEP_LISTED, "the session is in the machine's keep list")
    judgment = liveness.judge_residue(
        path, root_dev=os.stat(os.path.dirname(path)).st_dev, now=ctx.now, floor_s=retention_s,
        sweep=sweep, mounts=mounts, owned=lambda p: ctx.owned_path(p) or ctx.owned_session(name),
    )
    if judgment.action == KEEP:
        return judgment
    idle = ctx.now - activity
    if idle < retention_s:
        return keep(RECENT_ACTIVITY, f"newest activity {idle / 86400.0:.1f}d old, under the {days}d retention")
    return judgment


def _verdict(path: str, judgment: liveness.Judgment, ctx: ReapContext, enabled: bool) -> Verdict:
    if judgment.action == REMOVE:
        if not ctx.dry_run and not enabled:
            return Verdict(
                path, KEEP, f"{NAME}: {OPT_IN_OFF}: {judgment.detail}; set {NAME} = true in the machine's reaper opt-in file to remove",
                tags=(f"reason={OPT_IN_OFF}",), size=judgment.size,
            )
        return Verdict(path, REMOVE, f"{NAME}: {judgment.detail}", tags=(), size=judgment.size)
    return Verdict(
        path, KEEP, f"{NAME}: {judgment.slug}: {judgment.detail}",
        tags=(f"reason={judgment.slug}",), size=judgment.size,
    )


def scan(ctx: ReapContext) -> "list[Verdict]":
    root = _evidence_root()
    if root is None:
        return []
    enabled = opt_in.enabled(NAME)
    try:
        mounts: "frozenset[str] | None" = liveness.read_mount_points()
    except OSError:
        mounts = None
    sweep = liveness.sweep_holders()
    return [_verdict(path, _judgement(path, ctx, sweep, mounts), ctx, enabled) for path in _entries(root)]


def remove(path: str, ctx: ReapContext) -> bool:
    if not opt_in.enabled(NAME):
        raise RemovalRefused(f"{OPT_IN_OFF}: {NAME} is not true in the machine's reaper opt-in file")
    parent = os.path.realpath(os.path.dirname(path))
    root = _evidence_root()
    if root is None or os.path.realpath(root) != parent:
        raise RemovalRefused(f"{NOT_A_CANDIDATE}: not a top-level entry of the evidence store")
    try:
        mounts: "frozenset[str] | None" = liveness.read_mount_points()
    except OSError:
        mounts = None
    judgment = _judgement(path, ctx, liveness.sweep_holders(), mounts)
    if judgment.action != REMOVE:
        raise RemovalRefused(f"{judgment.slug}: {judgment.detail}")
    liveness.remove_tree(parent, os.path.basename(path))
    return True