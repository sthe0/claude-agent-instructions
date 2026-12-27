#!/usr/bin/env python3
"""Run one non-git landed-check provider: the command agentctl renders for a landed
spec whose ``provider`` is not ``git`` (see ``scripts/agentctl/landed_providers.py``).

Exit 0 when the provider reports the token landed on the target, 1 when it reports
not yet, and 97 (``LANDED_GIT_ERROR_EXIT``, the shared "could not answer" code) when
the provider cannot decide, its plugin is missing or broken, or the call raises. One
stderr line names the reason.

"Cannot decide" is asked again before it is reported, because a rate limit or a dropped
connection usually clears within seconds. The pauses between attempts are
``CLAUDE_LANDED_CHECK_RETRY_DELAYS_S`` (comma-separated seconds, default ``5,20``; an
empty value asks once). A definite answer, a broken plugin and a raised call are final.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentctl.landed_providers import load_provider  # noqa: E402
from agentctl.state import LANDED_GIT_ERROR_EXIT  # noqa: E402

DEFAULT_RETRY_DELAYS_S = "5,20"


def _retry_delays() -> list[float]:
    raw = os.environ.get("CLAUDE_LANDED_CHECK_RETRY_DELAYS_S", DEFAULT_RETRY_DELAYS_S)
    return [float(part) for part in raw.split(",") if part.strip()]


def _ask(provider, token: str, target: str) -> bool | None:
    verdict = provider.is_landed(token, target)
    for delay in _retry_delays():
        if isinstance(verdict, bool):
            break
        time.sleep(delay)
        verdict = provider.is_landed(token, target)
    return verdict


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--target", required=True)
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        # A usage error (argparse exits 2) is a refusal, not a not-landed verdict.
        return 0 if exc.code == 0 else LANDED_GIT_ERROR_EXIT
    try:
        verdict = _ask(load_provider(args.provider), args.token, args.target)
    except (Exception, SystemExit) as exc:
        print(f"landed provider {args.provider!r}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return LANDED_GIT_ERROR_EXIT
    if verdict is True:
        return 0
    if verdict is False:
        return 1
    print(f"landed provider {args.provider!r} cannot decide for token {args.token!r}",
          file=sys.stderr)
    return LANDED_GIT_ERROR_EXIT


if __name__ == "__main__":
    sys.exit(main())
