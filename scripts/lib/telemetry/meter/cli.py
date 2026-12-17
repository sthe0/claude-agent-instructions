"""Local resource meter commands. None of these commands replay the event archive."""
from __future__ import annotations

import json
import sys

from . import db
from .collect import collect


def run(args):
    try:
        if args.action == "report":
            from .report import report
            result = report(args.hours, args.limit)
        elif args.action == "status":
            result = db.status()
        else:
            result = collect(initialize=args.action == "init")
    except (OSError, ValueError, db.Error) as exc:
        print(f"meter: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
