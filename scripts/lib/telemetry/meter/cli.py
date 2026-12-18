"""Local resource meter commands. None of these commands replay the event archive."""
from __future__ import annotations

import json
import sys

from . import db, worker


def run(args):
    try:
        if args.action == "report":
            from .report import report
            result = report(args.hours, args.limit)
        elif args.action in ("status", "enable", "disable"):
            result = {"status": worker.status, "enable": worker.enable, "disable": worker.disable}[args.action]()
        else:
            result = worker.tick(initialize=args.action == "init")
    except (OSError, ValueError, db.Error) as exc:
        print(f"meter: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
