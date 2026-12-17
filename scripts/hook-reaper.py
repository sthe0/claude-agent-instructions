#!/usr/bin/env python3
"""SessionStart hook: run every registered reaper (stale-residue cleanup) under shared rules.

Difficulty removed: each cleanup script hand-rolled its own throttle, dry-run, ownership
check and log, so a new kind of residue meant another one-off hook that decided alone.
The runner owns those rules; a reaper only proves what it can about its own residue.
Reapers are discovered from Core (scripts/reaper/builtin), a machine-local plugin dir
and the project's .claude/reapers. Contract, flags and layers: docs/operations/reapers.md.

  (no flags)   SessionStart mode: throttled per reaper, always exits 0.
  --dry-run    print one `<NAME> REMOVE|KEEP <path> (<reason>)` line per verdict; change nothing.
  --force-run  run now, ignoring throttle stamps (and not writing them).
  --only NAME  restrict the run to one reaper; the others still veto.
  --list       print `<NAME> <layer> <file>` per discovered reaper.
  --upkeep-only  run only each reaper's `upkeep` (git-worktrees: back up unpushed branches
               to origin) under a lock; exits 0 unless argv is invalid. Started detached
               by hook-branch-backup.py at turn end and session start.
  --no-wait    with --upkeep-only: exit 0 at once if another upkeep run holds the lock.
  --on-pressure  run the reapers whose pressure paths are short of free space; started
               detached by hook-branch-backup.py.
  --holders PATH...  read-only: print `<path> <free|held|unknown> <detail>` (tab-separated) per
               path; exit 0 all free, 3 any held, 4 any unknown. Combines with no other flag.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lib import hook_telemetry  # noqa: E402
from reaper.runner import main  # noqa: E402


def _lower_priority() -> None:
    """Keep automatic cleanup behind interactive work, including any tools it starts."""
    try:
        if os.getpriority(os.PRIO_PROCESS, 0) < 10:
            os.setpriority(os.PRIO_PROCESS, 0, 10)
    except (AttributeError, OSError):
        pass
    try:
        subprocess.run(["/usr/bin/ionice", "-c", "2", "-n", "7", "-p", str(os.getpid())],
                       timeout=2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass


if __name__ == "__main__":
    if sys.argv[1:] in (["--on-pressure"], ["--upkeep-only", "--no-wait"]):
        _lower_priority()
    sys.exit(hook_telemetry.run(main, mechanism="hook-reaper"))
