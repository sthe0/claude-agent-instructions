#!/usr/bin/env python3
"""SessionEnd writes local markers only. No database or process on this hook."""
from __future__ import annotations

import json
import sys

from lib import hook_telemetry
from lib.telemetry import emit, live
from lib.telemetry.meter import activity


def _session_id() -> "str | None":
    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        return None
    value = payload.get("session_id") if isinstance(payload, dict) else None
    return emit.session_file_stem(value)


def _write_end_marker(session: str) -> None:
    emit.ensure_private_dir(live.spool_dir())
    live.append_line(live.end_marker_path(session), emit.now_iso().encode("utf-8") + b"\n")


def main() -> int:
    session = _session_id()
    if session is None:
        return 0
    activity.emit("end", session=session)
    try:
        if live.enabled():
            _write_end_marker(session)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-telemetry-session-end"))
