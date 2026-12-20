"""State persistence — the ONLY filesystem seam in the engine.

machine.py and classify.py are pure; cli.py is the only caller that loads/saves.
Isolating durable IO behind the StateStore Protocol is what lets a later
Variant-3/MCP server swap FileStateStore for a network-backed store without
touching the state machine or classification logic.
"""
from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import os
import tempfile
from pathlib import Path
from typing import Protocol

from lib import config_root

from .state import Node, SessionState

DEFAULT_ROOT = config_root.agentctl_state_dir()


def safe_session_id(session_id: str) -> str:
    safe = "".join(c for c in (session_id or "") if c.isalnum() or c in "-_")
    return safe or "nosession"


_safe = safe_session_id


def stamp_new_history(state: SessionState, now: dt.datetime | None = None) -> None:
    """Give every history event appended since this state was loaded an ISO-8601 UTC
    `ts`, once. The clock lives here, at the store seam, because SessionState.log and
    the gate modules are pure. Events that were already in the file at load time stay
    exactly as they were: stamping a pre-change event with the save time would make a
    session that began before this field existed look as if it began after it. The
    boundary is `SessionState._loaded_history_len`, set at construction (so a loaded or
    `dataclasses.replace`d state treats its existing events as already persisted); a new
    session is built with no history, so all of its events count as appended."""
    start = state._loaded_history_len
    stamp = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")
    for event in state.history[start:]:
        event.setdefault("ts", stamp)
    state._loaded_history_len = len(state.history)


class ClosedChildSave(Exception):
    """A save over a record that is closed on disk, whatever the node of the state in
    memory: a state read before its session was closed is as old as the closure, so the
    record on disk alone decides. No command but `reset --force` writes over a closed
    record, so its closure record stays the last word on the session."""

    def __init__(self, state: SessionState):
        """`state` is the closed record on disk, not the state of the refused save."""
        super().__init__(
            f"session '{state.session_id}' was closed by `agentctl close-child`; "
            "no command moves a closed session, and only `reset --force` discards it")
        self.session_id = state.session_id
        self.state = state


_replacing_closed = contextvars.ContextVar("agentctl_replacing_closed_record", default=False)


@contextlib.contextmanager
def replacing_closed_record():
    """While the block runs, `FileStateStore.save` may write over a record that is closed
    on disk. `reset --force` is the one command that saves inside it: it discards a
    session's record by design, a closed one as any other."""
    token = _replacing_closed.set(True)
    try:
        yield
    finally:
        _replacing_closed.reset(token)


class StateStore(Protocol):
    def exists(self, session_id: str) -> bool: ...
    def load(self, session_id: str) -> SessionState | None: ...
    def save(self, state: SessionState) -> None: ...


class FileStateStore:
    """JSON-file-backed store at <root>/<session_id>.json."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else DEFAULT_ROOT

    def path(self, session_id: str) -> Path:
        return self.root / f"{_safe(session_id)}.json"

    def exists(self, session_id: str) -> bool:
        return self.path(session_id).exists()

    def session_ids(self) -> list[str]:
        """Every session id with a state file, sorted; read-only."""
        if not self.root.is_dir():
            return []
        return sorted(p.stem for p in self.root.glob("*.json"))

    def load(self, session_id: str) -> SessionState | None:
        p = self.path(session_id)
        if not p.exists():
            return None
        return SessionState.from_json(p.read_text(encoding="utf-8"))

    def save(self, state: SessionState) -> None:
        state.check_invariants()
        if not _replacing_closed.get():
            on_disk = self.load(state.session_id)
            if on_disk is not None and on_disk.node == Node.CLOSED.value:
                raise ClosedChildSave(on_disk)
        stamp_new_history(state)
        self.root.mkdir(parents=True, exist_ok=True)
        # Truncate-then-write lost the only good copy on ENOSPC (2026-10-23).
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f"{_safe(state.session_id)}.",
                                   suffix=".tmp")
        try:
            umask = os.umask(0)
            os.umask(umask)
            os.fchmod(fd, 0o666 & ~umask)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(state.to_json())
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path(state.session_id))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
