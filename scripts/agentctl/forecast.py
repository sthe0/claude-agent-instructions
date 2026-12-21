"""Read-only coordinator estimates, independent from effort accounting and approval.

Only this engine session's recent completed launches can inform the next one.
The configured tier stays the prior. Bands are scenarios, not confidence
intervals. USD is the engine's cost scale, not a provider invoice.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from statistics import median

from . import child_runs, cost, effort, effort_segments as segments, gates
from .config import Thresholds

_LOOKBACK = 7 * 86400
_SAMPLE = 12


def recent_rows(path: Path | None = None, limit_bytes: int = 4 << 20, *, session=None) -> list[dict]:
    """Bound the extra I/O for a preview. Accounting always uses its full reader."""
    try:
        with (path or cost.COST_LOG).open("rb") as stream:
            start = max(0, stream.seek(0, 2) - limit_bytes)
            stream.seek(start)
            lines = stream.read(limit_bytes).splitlines()
    except OSError:
        return []
    marker = json.dumps(session).encode() if session and session.isascii() else b''
    out = []
    for line in lines[1 if start else 0:]:
        # A busy host writes many unrelated rows. Parse only possible spawns.
        if b"spawner_session" not in line or marker not in line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _amount(value):
    if type(value) in (float, int) and 0 <= value < float("inf"):
        return float(value)
    return None


def _band(nominal, observations):
    # A single expensive retry must not move every subsequent point estimate.
    # With little history show a half / full / double run sensitivity band.
    observed = [v for v in observations if v is not None]
    mid = nominal
    low, high = nominal * .5, nominal * 2
    if len(observed) >= 3:
        mid = (nominal + median(observed)) / 2
        ordered = sorted(observed)
        # Small samples have long tails. Keep the nominal sensitivity band
        # and extend it to include the observed outer deciles.
        low = min(low, ordered[len(ordered) // 10])
        high = max(high, ordered[-1 - len(ordered) // 10])
    if observed:
        low = min(low, observed[-1])
        high = max(high, observed[-1])
    return {"low": round(low, 4), "mid": round(mid, 4), "high": round(high, 4)}


def _model(row):
    names = row.get("models")
    if isinstance(names, list) and len(names) == 1 and isinstance(names[0], str):
        return names[0]
    return None


def _estimate(rows, state, stage, kind, tier, model, thr):
    tier_cost = effort.stage_budget(tier, thr)
    candidates = [r for r in rows if r.get("kind") == kind and r.get("budget_tier") == tier]
    # Last observed model is a hint only, never a request to change routing.
    hint = model or next((_model(r) for r in reversed(candidates) if _model(r)), None)
    matched = [r for r in candidates if hint and _model(r) == hint][-_SAMPLE:]
    usd = [_amount(r.get("cost_usd")) for r in matched]
    minutes = [v / 60000 for r in matched if (v := _amount(r.get("duration_ms"))) is not None]
    if kind == "in-thread":
        tier_cost["usd"] = 0.
    previous = None
    if stage is not None:
        for r, amount in reversed(list(zip(matched, usd))):
            if (r.get("stage_index") == stage.index and amount is not None
                    and state.plan_path and r.get("plan_path") == state.plan_path
                    and (not r.get("plan_sha256") or r["plan_sha256"] == state.accepted_plan_digest)):
                previous = {"usd": amount, "outcome": r.get("return_marker")}
                break
    return {"kind": kind, "tier": tier, "model_hint": hint,
            "samples": len(usd) - usd.count(None), "unpriced": usd.count(None),
            "usd": _band(tier_cost["usd"], usd),
            "minutes": _band(tier_cost["minutes"], minutes), "previous": previous}


def _reserve(state, rows, now, thr, current):
    """Elapsed time is already booked. Future time on live jobs overlaps.

    Distinct children incur distinct costs. Never add a reservation for an
    already posted completion. No PID probe can change a recorded run.
    """
    observed = {r["child_session_id"] for r in rows if isinstance(r.get("child_session_id"), str)}
    seen = set()
    spend = duration = 0.
    same = False
    stages = {s.index: s for s in state.stages}
    for run in state.effort_child_runs:
        if not isinstance(run, dict) or run.get("ended") is not None:
            continue
        pid, start = run.get("dispatcher_pid"), _amount(run.get("started"))
        if start is None or start > now or not child_runs.pid_alive(pid):
            continue
        index = run.get("stage_index")
        child = run.get("child_session")
        key = child or (pid, start, index)
        if key in seen:
            continue
        seen.add(key)
        same |= current is not None and current.index == index
        if child and child in observed:
            continue
        stage = stages.get(index)
        tier = run.get("budget_tier") or (effort._stage_tier(stage) if stage else "medium")
        terms = effort.stage_budget(tier, thr)
        spend += terms["usd"]
        duration = max(duration, terms["minutes"] - (now - start) / 60)
    return {"runs": len(seen), "usd": round(spend, 4), "minutes": round(duration, 4)}, same


def _check_minutes(state, stage):
    if stage is None or not stage.criterion.verify_command:
        return 0.
    from .cli_common import _check_definition_digest
    digest = _check_definition_digest(stage.criterion)
    for event in reversed(state.history):
        if (event.get("event") == "stage_check_duration" and event.get("definition") == digest
                and event.get("venue") == stage.criterion.verify_venue
                and (elapsed := _amount(event.get("seconds"))) is not None):
            return round(elapsed / 60, 4)
    return None


def project(state, *, rows=None, now=None, tier=None, model=None, check_minutes=None,
            update_minutes=None, thr=None) -> dict | None:
    """An advisory forecast against the active segment, never a second fire site."""
    if os.getenv("AGENTCTL_EFFORT_FORECAST") == "0":
        return None
    now = time.time() if now is None else now
    ledger = state.effort_segments
    # Legacy open_span_of backfills missing spans. The forecast must not.
    a = segments.current_arming({"armings": [dict(x) for x in ledger.get("armings", ())]})
    if a is None:
        return None
    stage = state.active_stage()
    if stage is not None and a["segment"].startswith(segments.STAGE_PREFIX):
        uid = state.stage_uid(stage.index)
        if uid and a["segment"] != segments.stage_segment(uid):
            return None
    if stage is None and a["segment"] != segments.PLANNING:
        return None
    thr = thr or Thresholds()
    floor = max(ledger.get("session_floor") or 0, now - _LOOKBACK)
    if rows is None:
        rows = recent_rows(session=state.session_id)
    history = sorted((r for r in rows
                      if isinstance(r, dict) and r.get("spawner_session") == state.session_id
                      and r.get("event") == "spawn" and r.get("task_id") == state.task_id
                      and floor <= effort.row_written_at(r) < now), key=effort.row_written_at)
    tier = tier or (effort._stage_tier(stage) if stage else effort._REVIEW_TIER)
    kind = (stage.spawn_kind() or "in-thread") if stage else "thinker"
    if kind == "developer" and tier == "small" and state.runtime_host != "cursor":
        tier = "medium"
    action = _estimate(history, state, stage, kind, tier, model, thr)
    review = None
    if stage and stage.needs_control() and gates.code_review_active(state):
        review = _estimate(history, state, stage, "code-reviewer", effort._REVIEW_TIER, None, thr)
    actual = segments.arming_actual(a)
    budget = a.get("budget") or {}
    reserved, busy = _reserve(state, history, now, thr, stage)
    checks = _check_minutes(state, stage) if check_minutes is None else _amount(check_minutes)
    update = _amount(update_minutes)
    missing = [k for k, v in (("checks", checks), ("branch_update", update)) if v is None]
    remaining, after, with_fix = {}, {}, {}
    signal = 0
    for scale in segments.SCALES:
        limit = _amount(budget.get(scale))
        if not limit:
            remaining[scale] = after[scale] = with_fix[scale] = None
            continue
        used = actual[scale]
        signal = max(signal, 80 if used >= limit * .8 else 50 if used >= limit * .5 else 0)
        remaining[scale] = round(limit - used - reserved[scale], 4)
        later = (review[scale]["mid"] if review else 0.)
        if scale == "minutes":
            later += (checks or 0.) + (update or 0.)
        next_amount = action[scale]["mid"]
        after[scale] = round(remaining[scale] - (0. if busy else next_amount) - later, 4)
        # One correction also reruns checks and review. A branch refresh
        # is a separate, one-off allowance.
        refresh = (update or 0.) if scale == "minutes" else 0.
        with_fix[scale] = round(after[scale] - next_amount - later + refresh, 4)
    advice = {0: "", 50: "recheck the next launch against the remaining estimate",
              80: "reuse verified work and narrow repeat work within the approved scope"}[signal]
    return {"advisory": True, "basis": "Core estimates, scenario bands only",
            "arming_id": a["arming_id"], "budget": dict(budget),
            "actual": actual, "reserved": reserved, "remaining": remaining, "in_flight": busy,
            "next": action, "review": review, "check_minutes": checks, "update_minutes": update,
            "unpriced_minutes": missing, "after": after, "with_one_fix": with_fix,
            "signal": signal, "advice": advice}


def data(state, **kwargs):
    """Keep optional advice independent of the validity of the main command."""
    try:
        report = project(state, **kwargs)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError):
        return {"forecast": {"advisory": True, "unavailable": True}}
    return {"forecast": report} if report else {}



def review_prior(state, *, rows=None, now=None):
    """Previous topological reviews only. A unit review is not a full stage."""
    if os.getenv("AGENTCTL_EFFORT_FORECAST") == "0":
        return {}
    now = time.time() if now is None else now
    floor = max(now - _LOOKBACK, state.effort_segments.get("session_floor") or 0)
    if rows is None:
        rows = recent_rows(session=state.session_id)
    values = sorted((r for r in rows if isinstance(r, dict) and r.get("kind") == "thinker"
                     and r.get("review_pair") and r.get("spawner_session") == state.session_id
                     and r.get("task_id") == state.task_id and floor <= effort.row_written_at(r) < now),
                    key=effort.row_written_at)
    last = _model(values[-1]) if values else None
    samples = [v for v in values if last and _model(v) == last][-_SAMPLE:]
    return {"review_prior": {"model_hint": last, "samples": [
        [_amount(r.get("cost_usd")), _amount(r.get("duration_ms"))] for r in samples]}}


def review_batch(prior, results, jobs, width):
    """Price work once per requested batch. Durations overlap within its width."""
    estimates = list(prior.get("samples", ()))
    estimates.extend((r.cost_usd, r.duration_ms) for r in results)
    samples = estimates[-_SAMPLE:]
    prices = [v for v, _ in samples if _amount(v) is not None]
    durations = [v for _, v in samples if _amount(v) is not None]
    waves = math.ceil(jobs / max(1, width))
    return {"jobs": jobs, "parallel": min(width, jobs), "waves": waves,
            "usd": round(median(prices) * jobs, 4) if len(prices) >= 3 else None,
            "minutes": round(median(durations) * waves / 60000, 2) if len(durations) >= 3 else None}
