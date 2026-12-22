"""Resolve durable evidence paths for both commands and the session reaper."""

from __future__ import annotations

import os
from pathlib import Path

from . import exempt_paths, grants
from .store import safe_session_id


EVIDENCE_ROOT_ENV = "AGENTCTL_EVIDENCE_ROOT"
# The state home an OpenCode session's launcher recorded before it moved XDG_STATE_HOME into the integration
# directory (lib.opencode_events.LAUNCH_STATE_HOME_ENV is the same name).
LAUNCH_STATE_HOME_ENV = "AGENTCTL_LAUNCH_STATE_HOME"


class EvidenceDirError(Exception):
    """Raised when the durable per-stage evidence directory cannot be resolved —
    it would fall under an OS-temp scratch root (exempt_paths.scratch_roots()), or
    grants.validate_add_dir refuses it outright. No fallback search: the caller
    fails loudly rather than silently degrading to a directory nobody granted."""


def _evidence_session_dir(session_id: str, leaf: str) -> Path:
    """`<evidence root>/<session>/<leaf>/` under the root and refusals evidence_dir_for
    documents; shared with the verify-final failure logs."""
    override = os.environ.get(EVIDENCE_ROOT_ENV)
    if override:
        root = Path(override)
        skip_scratch_check = True
    else:
        state_home = next((value for value in (os.environ.get(LAUNCH_STATE_HOME_ENV), os.environ.get("XDG_STATE_HOME"))
                           if value and Path(value).is_absolute()), None)
        root = (Path(state_home) if state_home else Path.home() / ".local" / "state") / "agentctl-evidence"
        skip_scratch_check = False
    path = root / safe_session_id(session_id) / leaf
    if not skip_scratch_check and exempt_paths.under_scratch_root(str(path)):
        raise EvidenceDirError(
            f"evidence directory {path} resolves under an OS-temp scratch root — "
            f"set ${EVIDENCE_ROOT_ENV}, ${LAUNCH_STATE_HOME_ENV} or $XDG_STATE_HOME to a durable location"
        )
    try:
        grants.validate_add_dir(str(path), "write")
    except grants.GrantValidationError as exc:
        raise EvidenceDirError(f"evidence directory {path} refused: {exc}") from exc
    return path
