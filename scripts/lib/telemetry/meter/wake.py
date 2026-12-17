"""One profile-scoped collector. SessionStart may revive it without importing SQLite."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ..locks import lease
from . import activity


def ensure_running():
    """Pass the locked descriptor across exec so concurrent sessions never race to spawn."""
    if not activity.enabled():
        return False
    root = activity.directory()
    with lease(root / "worker.lock") as fd:
        if fd is None:
            return False
        # A long-lived process needs neither session overrides nor provider credentials.
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "CLAUDE_AGENT_HOME",
                                         "CLAUDE_CONFIG_DIR", "XDG_STATE_HOME", "XDG_CONFIG_HOME")
               if k in os.environ}
        env["AGENTCTL_TELEMETRY"] = "off"
        env["CLAUDE_CONFIG_DIR"] = str(root.absolute().parents[1])
        subprocess.Popen(
            [sys.executable, "-B", "-m", "lib.telemetry.meter.worker", str(fd)],
            cwd=Path(__file__).resolve().parents[3], env=env, pass_fds=(fd,), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
