"""A compact, read-only view of the current coordination position.

This is advisory. It never advances the state, runs a plan command, or
confers permissions. The same object backs status --brief and compaction.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from lib import config_root, engine_session_binding
from lib.rules import task_reminders
from lib.state_file import replace_state

from . import forecast, gates, plan
from .state import Node
from .store import FileStateStore

# These transitions can be refused without saving the state. Remember only
# machine labels on the exact state file, never stdout, errors, prompts or argv.
_TRANSITIONS = {
    "submit-plan", "order-submit", "order-agree", "present-plan", "approve",
    "plan-review", "plan-review-compose", "dispatch", "next-stage", "code-review",
    "record-result", "accept", "replan", "fire-acknowledge", "resolve-permission",
    "verify-final", "resolve", "pr-round", "partition",
}


def _token(text):
    if (isinstance(text, str) and len(text) <= 64 and text.isascii()
            and text.replace("-", "").replace("_", "").isalnum()):
        return text
    return None


def _version(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size]


def before(args, store):
    if (args.command not in _TRANSITIONS or not getattr(args, "session", None)
            or any(getattr(args, v, False) for v in ("dry_run", "preflight", "show"))):
        return None
    try:
        return _version(store.path(args.session))
    except (AttributeError, OSError):
        return None


def _index(state):
    if state.plan_path:
        try:
            return _version(Path(state.plan_path))
        except (ValueError, OSError):
            return "unavailable"
    return None


def _sidecar(path):
    return path.parent / ".last-refusal" / path.name


def remember(args, store, prior, saved, directive):
    if not prior or directive.ok or directive.action == "error":
        return
    try:
        state_path = store.path(args.session)
        version = _version(state_path)
        if prior != version and (saved is None or saved.session_id != args.session
                                 or saved.node != directive.node):
            return
        state = saved if saved is not None else store.load(args.session)
        # A closed child's state directory takes no new file.
        if (not state or state.session_id != args.session or state.node != directive.node
                or state.node == Node.CLOSED.value):
            return
        path = _sidecar(state_path)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        record = {"version": version, "index": _index(state), "command": args.command, "node": directive.node,
                  "action": _token(directive.action), "marker": _token(directive.marker)}
        replace_state(path, json.dumps(record), 0o600)
    except Exception:
        # The original refusal and return status must always reach the caller.
        pass


def _refusal(store, state):
    try:
        path = store.path(state.session_id)
        row = json.loads(_sidecar(path).read_text(encoding="utf-8"))
        if (row["version"] == _version(path) and row["index"] == _index(state) and row["node"] == state.node
                and row["command"] in _TRANSITIONS):
            return {k: _token(row[k]) for k in ("command", "action", "marker")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def _short(text, limit):
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[:limit-1] + "…"


def _review(state):
    if not state.plan_path:
        return {"version": "none"}
    try:
        path = Path(state.plan_path)
        if not stat.S_ISREG(path.stat().st_mode):
            return {"version": "unavailable"}
        doc, _, digest = plan.load_plan_with_digest(path, strict=False)
        version = ("candidate" if not state.accepted_plan_digest else
                   "accepted" if gates.plan_digest_equivalent(state, digest, state.accepted_plan_digest)
                   else "changed")
        whole, indices = gates.plan_review_delta(state, doc)
        return {"version": version, "whole": whole, "stages": sorted(indices)[:12],
                "stage_count": len(indices)}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, plan.PlanError):
        return {"version": "unavailable"}


def _decisions(state):
    result = []
    for row in reversed(state.history):
        event = row.get("event")
        if event not in {"approve", "order_agree", "resolve_permission", "fire_acknowledge",
                          "risk_accept", "accept_protected_grant", "renegotiation"}:
            continue
        result.append({"event": event, "decision": _token(row.get("decision")),
                       "by_agent": row.get("by") == "agent" if row.get("by") else None})
        if len(result) == 3:
            break
    return result[::-1]


def _pending(state):
    pending = []
    if state.permission_request:
        pending.append("permission")
    if gates.open_fire_record(state):
        pending.append("effort")
    if state.node == "BLOCKED":
        pending.append("blocked")
    if state.node == "DIAGNOSING":
        pending.append("diagnosis")
    if (state.order_agreement_armed or gates.order_agreement_active(state)) and not (
            state.order_agreement or state.order_agreement_exemption):
        pending.append("order")
    if state.node == "PLAN_READY" and not state.approval.passed:
        pending.append("approval")
    return pending


def _next(state, stage, pending, review):
    if state.node in ("RESOLVED", "CLOSED"):
        return "Closed. Check whether a new order is needed."
    if "permission" in pending:
        return "Inspect stage-grants and the pending permission request before resuming."
    if "effort" in pending:
        return "Inspect effort-check and follow the outstanding effort decision."
    if "blocked" in pending:
        return "Review the block and its cause before unblock."
    if "diagnosis" in pending:
        return "Complete the current diagnosis before replan."
    if review["version"] == "unavailable":
        return "Check the plan and its pinned inputs with plan-digest."
    if review["version"] == "changed":
        return "Inspect plan-review-delta --brief. Reconcile this version before execution."
    if "order" in pending:
        return "Check order-list and the outstanding order agreement."
    if task_reminders.plan_is_missing(state.to_dict()):
        return "Author the plan, then submit-plan."
    if state.node in ("PLANNING", "PLAN_READY"):
        if review.get("whole") or review.get("stages"):
            return "Inspect plan-review-delta --brief before another review or presentation."
        if "approval" in pending:
            return "Check current review and delivery evidence before requesting approval."
        return "Run plan-review-walk --preflight on the candidate before review."
    if state.node == "EXECUTING":
        if not stage:
            return "Check ready stages before next-stage."
        last = next((e.get("event") for e in reversed(state.history)
                     if e.get("stage") == stage.index and e.get("event") in {
                         "dispatch", "record_result", "next_stage", "record_result_attempt",
                         "code_review", "stage_review"}), None)
        if last in {"dispatch", "code_review", "record_result_attempt", "stage_review"}:
            return "Inspect the current result and its checks before retrying or recording it."
        if stage.is_spawn():
            return "Inspect dispatch --preflight and confirm the remaining scope."
        return "Check stage evidence before record-result."
    return {
        "CLASSIFIED": "Check classification and route.",
        "ROUTED": "Follow the assigned route and check order obligations.",
        "APPROVED": "Check partition requirements and stage readiness.",
        "PARTITIONED": "Inspect ready stages before next-stage.",
        "VERIFYING": "Check final evidence and outstanding reviews before verify-final.",
        "RESOLUTION": "Check acceptance evidence and outstanding obligations before resolve.",
    }.get(state.node, "Inspect full status.")


def next_step(state):
    return _next(state, state.active_stage(), _pending(state), _review(state))


def build(store, state, *, harness=None):
    stage = state.active_stage()
    pending, review = _pending(state), _review(state)
    estimate = forecast.data(state).get("forecast") or {}
    skipped = [s.index for s in state.stages if s.outcome.status == "SKIPPED"]
    return {
        **parallel_tasks(store, harness, state),
        "session": state.session_id, "task": _short(state.task_id, 90), "node": state.node,
        "goal": _short(state.goal or state.task_title, 240),
        "done": _short(state.overall_done_criterion, 200),
        "accepted": {
            "order": state.order_agreement.understanding_sha256 if state.order_agreement else None,
            "approved": state.approval.passed, "plan": state.accepted_plan_digest or None,
            "grants": state.approved_grants_sha256 or None,
            "skipped": skipped[:12], "skipped_count": len(skipped),
        },
        "decisions": _decisions(state),
        "stage": ({"index": stage.index, "title": _short(stage.title, 130),
                   "status": stage.outcome.status} if stage else None),
        "review": review, "pending": pending, "last_refusal": _refusal(store, state),
        "remaining": estimate.get("remaining"), "signal": estimate.get("signal"),
        "next": _next(state, stage, pending, review),
        "ask": ("Return unresolved decisions to the parent." if state.parent_link else
                "Reuse valid decisions. Ask for missing authority, changed scope, protected actions "
                "or mandatory customer decisions. Budget signals alone are advisory."),
    }


def _child():
    return os.getenv("AGENTCTL_OWN_SESSION") or os.getenv("AGENTCTL_NORM_HANDOFF")


def bound_session(harness):
    if not harness or _child():
        return harness
    try:
        return engine_session_binding.resolve(harness) or harness
    except Exception:
        return harness


def parallel_tasks(store, harness, current):
    """Keep other open root tasks visible without selecting one or reading other profiles.

    Only inspect the states in this conversation's binding. A broken or stale
    sibling must never prevent the primary task from returning its directive.
    """
    if (not harness or _child() or current.parent_link
            or os.environ.get("AGENT_RECURSION_DEPTH", "0") not in {"", "0"}
            or os.environ.get("AGENTCTL_PARALLEL_REMINDER") == "0"):
        return {}
    try:
        if store.root != config_root.agentctl_state_dir():
            return {}
        sessions = engine_session_binding.driven_sessions(harness)
    except Exception:
        return {}
    if current.session_id not in sessions:
        return {}
    rows = []
    for sid in sessions:
        if (sid == current.session_id or sid != config_root.sanitize_session_id(sid)
                or len(sid) > 128):
            continue
        try:
            peer = store.load(sid)
            if (not peer or peer.session_id != sid or peer.parent_link
                    or peer.weight_class != "SUBSTANTIVE" or peer.node == "RESOLVED"
                    or peer.resolution.passed):
                continue
            owner = next((b["root_session_id"] for b in reversed(peer.host_binds)
                          if b.get("root_session_id")), None)
            if owner and owner != harness:
                continue
            node = Node(peer.node)
            action = "Inspect status before resuming."
            if node == Node.VERIFYING and peer.all_stages_settled():
                action = "Check landing and verify-final before closing."
            elif node == Node.RESOLUTION:
                action = "Check outstanding acceptance."
            elif node == Node.BLOCKED:
                action = "Keep parked until the blocker changes."
            rows.append({"session": sid, "task": _token(peer.task_id),
                         "node": node.value, "next": action})
        except Exception:
            continue
    if not rows:
        return {}
    # Keep binding recency within each group. A pending delivery comes first.
    priority = {"VERIFYING": 0, "RESOLUTION": 1, "BLOCKED": 3}
    rows.sort(key=lambda r: priority.get(r["node"], 2))
    return {"parallel_tasks": {
        "items": rows[:4], "more": max(0, len(rows) - 4),
        "note": "Separate tasks. Inspect with status --brief --session ID. "
                "Keep approvals and evidence separate.",
    }}


def compact(payload):
    """Render a bound root session only, with no fallback to another profile."""
    mode = os.getenv("AGENTCTL_COMPACT_BRIEF")
    if (mode == "0" or _child() or payload.get("hook_event_name") != "SessionStart"
            or payload.get("source") not in ("compact", "resume") or payload.get("agent_id")):
        return None
    if mode != "1":
        from lib.scheduled_auth import _glm
        if not _glm(payload):
            return None
    harness = payload.get("session_id")
    if not harness:
        return None
    if payload["source"] == "resume" and len(engine_session_binding.driven_sessions(harness)) < 2:
        return None
    sid = bound_session(harness)
    store = FileStateStore(config_root.agentctl_state_dir())
    state = store.load(sid)
    if not state or state.session_id != sid or state.parent_link:
        return None
    if state.node == "RESOLVED" or payload["source"] == "resume":
        other = parallel_tasks(store, harness, state)
        return {"session": sid, "node": state.node, **other} if other else None
    return build(store, state, harness=harness)
