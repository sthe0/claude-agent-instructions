"""One profile-scoped collector. Session hooks may revive it without importing SQLite."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from ..locks import lease
from . import PERIOD, activity


def ensure_running(*, automatic=False):
    """Pass the locked descriptor across exec so concurrent sessions never race to spawn."""
    if not activity.enabled():
        return False
    root = activity.directory()
    with lease(root / "worker.lock") as fd:
        if fd is None:
            return False
        if automatic:
            # The lock survives a crash. Stamp a launch attempt under the lease,
            # even if exec fails. Explicit enable remains immediately available.
            previous = os.fstat(fd)
            if previous.st_size and 0 <= time.time() - previous.st_mtime < PERIOD:
                return False
            os.pwrite(fd, b".", 0)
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
