"""Read-only evidence shared by policy-scorecard and improvement-scan.

Only engine history proves that a replan happened. A transcript can quote,
propose or retry the same transition. Legacy interface ledgers also require
the review record to tell a blocking concern from a note.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from lib import config_root, engine_session_binding
from lib.transcript_cost import iter_jsonl, parse_ts_or_none


def engine_id(session: str) -> str:
    return engine_session_binding.resolve(session) or session


def covers(scope: dict, since: datetime, until: datetime) -> bool:
    """A later window can reuse totals until it loses or gains its first event."""
    lo, hi, first, future = (parse_ts_or_none(scope.get(k)) for k in ("since", "until", "first", "future"))
    return bool(lo and hi and lo <= since and hi <= until
                and (first is None or first >= since) and (future is None or future >= until))


def _state(engine: str) -> dict:
    try:
        path = config_root.resolve_agentctl_state_file(engine)
        data = json.loads(path.read_bytes()) if path else None
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("session_id") != engine:
        return {}
    return data


def _history(data: dict):
    history = data.get("history")
    if isinstance(history, list):
        yield from (event for event in history if isinstance(event, dict))


def replan_times(engine: str) -> list[datetime | None] | None:
    data = _state(engine)
    if not isinstance(data.get("history"), list):
        return None
    return [parse_ts_or_none(e.get("ts")) for e in _history(data) if e.get("event") == "replan"]


def _review_index(engine: str) -> dict:
    data = _state(engine)
    ledger = data.get("concern_ledger")
    found = defaultdict(list)
    if not isinstance(ledger, dict):
        return found
    for event in _history(data):
        if event.get("event") != "plan_pair_review" or event.get("verdict") != "revise":
            continue
        ts = parse_ts_or_none(event.get("ts"))
        bodies, ids = event.get("concerns"), event.get("concern_ids")
        if not ts or not isinstance(bodies, list) or not isinstance(ids, list):
            continue
        plan, unit = event.get("target"), event.get("pair")
        if not isinstance(plan, str) or not isinstance(unit, str):
            continue
        for body, cid in zip(bodies, ids):
            if not isinstance(body, str) or not isinstance(cid, str):
                continue
            record = ledger.get(cid)
            if isinstance(record, dict):
                key = (plan, unit, hashlib.sha256(body.encode()).hexdigest())
                found[key].append((ts, record.get("effective")))
    return found


def confirmed_gaps(path: Path, engines: set[str], since: datetime | None = None,
                   until: datetime | None = None) -> Counter:
    """One ledger pass. Last applicable disposition per plan and unit wins.

    The old writer stamped the ledger just before saving the review. Only
    accept an old row when the same engine, plan, pair, concern and nearby
    save all agree. Ambiguous and unplaced entries are not confirmations.
    """
    last = {}
    legacy = {}
    for entry in iter_jsonl(path):
        engine, plan, unit = (entry.get(k) for k in ("session", "plan_path", "unit"))
        if not all(isinstance(k, str) and k for k in (engine, plan, unit)) or engine not in engines:
            continue
        if entry.get("condition") != "C4":
            continue
        ts = parse_ts_or_none(entry.get("ts"))
        if ts is None or (since and ts < since) or (until and ts >= until):
            continue
        key = engine, plan, unit
        if entry.get("outcome") == "false-alarm":
            last[key] = False
        elif entry.get("outcome") == "confirmed-gap":
            severity = entry.get("effective")
            if "effective" not in entry:
                digest = entry.get("concern_sha256")
                if not isinstance(digest, str):
                    continue
                if engine not in legacy:
                    legacy[engine] = _review_index(engine)
                matches = legacy[engine].get((plan, unit, digest), ())
                levels = {v for at, v in matches if abs((at - ts).total_seconds()) <= 5 and isinstance(v, str)}
                severity = "blocking" if levels == {"blocking"} else None
            if severity == "blocking":
                last[key] = True
    return Counter(key[0] for key, confirmed in last.items() if confirmed)
