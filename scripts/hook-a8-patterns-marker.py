"""PreToolUse marker hook for A8's ``patterns_visible`` probe leg (stage 21, rule 8).

Not a production gate: a no-op row distinct from the resource-grant row (``hook-resource-grant-check.py``),
installed only by the probe's own dedicated ``patterns_visible`` leg (``AGENT_OPENCODE_PROBE_PATTERNS_MARKER``
in the spawner's environment, scripts/spawn-specialist.py) so that leg's own gate-log entry can prove, by
this script's own basename appearing in that entry's ``rows`` field, that the spawn's extra rows were loaded
and matched for that exact call id -- the one clause the three confinement legs can never observe, since
their own kill switch (``AGENTCTL_RESOURCE_HOOK=0``) leaves their extra-rows file empty by construction.

Never denies: it exists only to be a real, loadable row (``opencode_events.command_of`` requires the script
file on disk before any row can run at all), never to decide anything.
"""
from __future__ import annotations

import sys


def main() -> int:
    sys.stdin.read()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
