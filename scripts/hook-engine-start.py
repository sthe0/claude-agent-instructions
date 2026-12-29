#!/usr/bin/env python3
"""UserPromptSubmit hook: auto-start / re-arm / steer the agentctl engine.

Companion to hook-state-gate.py (the PreToolUse enforcement twin). The gate hard-blocks
production edits when a live session is parked before EXECUTING; this hook fires on every
user prompt and keeps the engine the default control path:

  - No state file       -> AUTO-START a session for this prompt (best-effort `agentctl start
                           --if-absent`), then steer the agent to `classify`. The model no
                           longer has to remember to start the engine — it is always armed.
  - Closed prior task    -> (node==RESOLVED, or a CHAT session terminal at ROUTED) re-arm line:
                           if THIS prompt is a new task, `agentctl reset`; else ignore.
  - Live session         -> a status line (task / node / weight) plus a cheap node-derived
                           next-step hint, so the coordinator stays on the deterministic spine.

Besides auto-start (idempotent `start --if-absent`; never classify — weight is a cognitive
call the gate still enforces), this hook stamps three keys into the live session's state file
on every prompt. The typed engine handles live states. A locked atomic JSON patch
preserves unknown fields when only a raw dictionary is available. The keys are
`last_user_prompt_ts` (the plan-delivery gate falls back to it when there is no session log),
`user_prompt_count` and `effort_actuals['active_minutes']`, the two
hook-stamped effort-divergence actuals (see `_stamp_prompt_ts`). When the user wrote the prompt,
it also marks the time in `<session>.turn.json` beside the state file (agentctl/turn_mark.py).

Every write is best-effort: any failure is swallowed so a hook crash can never wedge the
workflow. Corrupt/unreadable state behaves like "no state". Always exits 0.

UserPromptSubmit stdin JSON carries session_id / cwd / prompt; stdout becomes additional
turn context (mirrors hook-resolution-reminder.py).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import config_root, hook_telemetry  # noqa: E402
from lib.rules import task_reminders  # noqa: E402

SCRIPTS_DIR = Path(__file__).resolve().parent  # `python3 -m agentctl` runs from here

# Nodes from which a fresh prompt may legitimately re-arm the engine for a NEW task.
_CLOSED_NODES = ("RESOLVED",)

# node -> cheap next-step hint for a live session.
_NEXT_HINTS = {
    "CLASSIFIED": "run `agentctl classify`",
    "PLAN_READY": "get explicit user approval, then `agentctl approve --by <user>`",
    "APPROVED": "`agentctl next-stage` to enter EXECUTING",
    "PARTITIONED": "`agentctl next-stage` to enter EXECUTING",
    "EXECUTING": "production edits allowed; `agentctl record-result` after the stage",
}


def _load_state(session_id: str) -> dict | None:
    """Return the parsed state dict, or None when missing / corrupt / unreadable.

    Intentionally checks ONLY the current root (agentctl_state_dir()), not the
    legacy fallback that resolve_agentctl_state_file() adds. The legacy fallback
    is correct for gates (fail-closed means 'old root has nothing' must never
    mean 'allow'), but wrong for this informational hook: a pre-migration session
    in ~/.claude/agentctl/state/ would surface as 'Live session: task=<old-task>'
    throughout an entirely unrelated conversation whose session_id happens to
    collide with the legacy file's name (item I, baa1daea cross-session reminder).
    """
    if not session_id:
        return None
    p = config_root.agentctl_state_dir() / f"{config_root.sanitize_session_id(session_id)}.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


#: Fallback for the per-turn active-minutes cap when config.md is unreadable. Keeping a
#: literal here (key: substantive-wall-clock-min) is what lets the cap live inside its own
#: try/except: a config failure must never cost the last_user_prompt_ts stamp beside it.
_IDLE_CAP_MIN_FALLBACK = 30


def _active_minutes_cap() -> float:
    """Longest interval between two prompts still counted as ACTIVE work.

    A prompt gap is the only wall-clock observable available here, and an unbounded one
    would book an overnight pause as effort — firing the divergence trigger on idleness
    rather than on work. Capped at substantive-wall-clock-min: that is precisely the
    engine's own boundary for "long enough to be its own task", so a gap past it is not
    one continuous stretch of work in any case."""
    try:
        from agentctl.config import Thresholds  # noqa: PLC0415 — hook survives its absence

        return float(Thresholds().substantive_wall_clock_min)
    except Exception:
        return float(_IDLE_CAP_MIN_FALLBACK)


def _covered_gap_seconds(data: dict, state_dir: Path, session_id: str, lo: float, hi: float) -> float:
    """Seconds of the gap `[lo, hi]` during which a linked child ran for this session's
    dispatches — time `effort.actual` already counts through `effort_child_runs`, so the
    prompt-gap clock must not book it again. An open run counts while its dispatcher is
    alive; one whose dispatcher died is first closed in `data` (so the write-back keeps it)
    at its child's last state write, found by the same `child_runs` code the CLI uses.
    0.0 when the helpers cannot be imported or fail: the hook then books the whole gap."""
    try:
        from agentctl import child_runs, effort  # noqa: PLC0415 — hook survives their absence

        runs = data.get("effort_child_runs")
        child_runs.close_dead_runs(runs, state_dir, session_id)
        return effort.covered_seconds(effort.child_run_intervals(runs, hi), lo, hi)
    except Exception:
        return 0.0


def _note_gap_loss(data: dict, lo: float, hi: float, cap: float, booked: float) -> None:
    """Note on the live open run what that run alone cost the booking of the gap `[lo, hi]`
    (`child_runs.note_gap_loss`): what the hook would have booked had the other runs stayed
    and this one not, less `booked`. The dispatcher books it back if the run is dropped for
    having no linked child; the part closed runs cover stays uncounted by the hook.
    Best-effort, like the rest of the stamp."""
    try:
        from agentctl import child_runs, effort  # noqa: PLC0415 — hook survives their absence

        def lost(others) -> float:
            covered = effort.covered_seconds(effort.child_run_intervals(others, hi), lo, hi)
            return min(max(0.0, (hi - lo) - covered) / 60.0, cap) - booked

        child_runs.note_gap_loss(data.get("effort_child_runs"), lo, hi, lost)
    except Exception:
        pass


def _stamp_prompt_ts(session_id: str, now: float) -> None:
    """Best-effort: stamp this turn's boundary and accumulate the two prompt-derived
    effort actuals in the session's state file.

    Try the typed engine first. Fall back to a raw patch for legacy or partial
    files and incomplete checkouts. A missed stamp must never block the prompt.

    Three keys, one write, because they share one observable — the prompt boundary:
      * `last_user_prompt_ts` backs the plan-delivery gate (unchanged);
      * `user_prompt_count` is the interactions actual;
      * `effort_actuals['active_minutes']` accumulates the CAPPED gap since the previous
        prompt. The previous value of last_user_prompt_ts, read here before it is
        overwritten, IS that boundary — no second timestamp field is needed. A first
        prompt (no prior stamp) contributes 0 rather than a guess, and so does a gap that ends
        while the session is BLOCKED.
    The raw fallback coerces each value defensively."""
    if not session_id:
        return
    p = config_root.resolve_agentctl_state_file(session_id)
    if p is None:
        return
    try:
        from agentctl import cli_common  # noqa: PLC0415 — hook survives its absence
        from agentctl.store import FileStateStore  # noqa: PLC0415

        if cli_common.stamp_and_judge(session_id, now, store=FileStateStore(p.parent)):
            return
    except Exception:
        pass
    try:
        from lib.state_file import edit_legacy_state  # noqa: PLC0415

        with edit_legacy_state(p) as data:
            _stamp_raw(data, p.parent, session_id, now)
    except Exception:
        pass


def _stamp_raw(data: dict, state_dir: Path, session_id: str, now: float) -> None:
    previous = data.get("last_user_prompt_ts")
    data["last_user_prompt_ts"] = now

    count = data.get("user_prompt_count")
    data["user_prompt_count"] = (
        int(count) if isinstance(count, (int, float)) else 0
    ) + 1

    # A BLOCKED session waits for a decision, so the gap is not work on the norm; the raw
    # state read is why the node is compared as the literal Node.BLOCKED value.
    if isinstance(previous, (int, float)) and now > previous and data.get("node") != "BLOCKED":
        covered = _covered_gap_seconds(data, state_dir, session_id, previous, now)
        uncovered = (now - previous) - covered
        cap = _active_minutes_cap()
        elapsed = min(max(0.0, uncovered) / 60.0, cap)
        if covered > 0:
            _note_gap_loss(data, previous, now, cap, elapsed)
        actuals = data.get("effort_actuals")
        if not isinstance(actuals, dict):
            actuals = {}
        booked = actuals.get("active_minutes")
        actuals["active_minutes"] = (
            float(booked) if isinstance(booked, (int, float)) else 0.0
        ) + elapsed
        data["effort_actuals"] = actuals


def _mark_user_message(session_id: str, prompt: str) -> None:
    """`last_user_prompt_ts` moves on a notification too; this mark only on the user's words."""
    try:
        from agentctl import turn_mark  # noqa: PLC0415 — hook survives its absence
        from si_feedback_detect import written_by_user  # noqa: PLC0415

        if written_by_user(prompt):
            turn_mark.record_user_message(session_id, time.time())
    except Exception:
        pass


def _task_slug(prompt: str) -> str:
    """Derive a short, stable task slug from the prompt's first few words."""
    words = re.findall(r"[a-z0-9]+", prompt.lower())[:6]
    return ("-".join(words)[:48]) or "session-task"


def _is_spawned_session() -> bool:
    try:
        return int(os.environ.get("AGENT_RECURSION_DEPTH", "")) > 0
    except ValueError:
        return False


def _task_id(session_id: str, prompt: str) -> str:
    """A spawned specialist gets a task id of its own: every spawn from one prompt shares its slug."""
    slug = _task_slug(prompt)
    return f"{slug}-{session_id[:8]}" if _is_spawned_session() and session_id else slug


def _autostart(session_id: str, prompt: str) -> bool:
    """Best-effort: create a session if none exists. Returns True on apparent success.

    Only the idempotent `start --if-absent` — never classify (weight is cognitive).
    Any failure (agentctl missing, timeout, non-zero exit) is swallowed; the caller
    falls back to the plain steer line so the workflow is never wedged.
    """
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "agentctl", "start",
             "--session", session_id, "--task", _task_id(session_id, prompt), "--if-absent"],
            cwd=str(SCRIPTS_DIR), capture_output=True, timeout=4, check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _next_hint(state: dict) -> str:
    if task_reminders.plan_is_missing(state):
        return task_reminders.NO_PLAN_YET_STEP
    node = state.get("node")
    if node == "ROUTED":
        # CHAT ends at ROUTED and never comes here; SMALL_CHANGE has no plan to submit.
        return "`agentctl next-stage` to enter EXECUTING"
    return _NEXT_HINTS.get(node, "")


def build_message(session_id: str) -> str:
    data = _load_state(session_id)
    if data is None:
        return (
            f"[engine-start] No agentctl session for this prompt — the coordination engine "
            f"is idle. If this request is substantive or will touch production code, run "
            f"`agentctl start --session {session_id} --if-absent --task <slug> --goal '<goal>'` "
            f"then `agentctl classify ...` to arm the spine. Production edits are gated until "
            f"you classify."
        )

    node = data.get("node")
    weight = data.get("weight_class")
    task = data.get("task_id")

    if node == "CLOSED":
        closure = next((e for e in reversed(data.get("history", [])) if e.get("event") == "close_child"), None)
        sibling = f" Session `{closure['superseded_by']}` continues the task." if closure else ""
        return (
            f"[engine-start] Prior task '{task}' is closed (node=CLOSED): `agentctl close-child` "
            f"closed this child.{sibling} No engine verb moves a closed session."
        )

    closed = node in _CLOSED_NODES or (weight == "CHAT" and node == "ROUTED")
    if closed:
        return (
            f"[engine-start] Prior task '{task}' is closed (node={node}). If THIS prompt is a "
            f"NEW task, re-arm the engine: `agentctl reset --session {session_id} --task <slug> "
            f"--goal '<goal>'`. Otherwise ignore this line."
        )

    hint = _next_hint(data)
    line = f"[engine-start] Live session: task={task} node={node} weight={weight}."
    if hint:
        line += f" Next: {hint}."
    return line


def main(argv: list[str] | None = None) -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    session_id = payload.get("session_id") or ""
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        # still nudge on an empty prompt? No — nothing to steer; stay silent.
        return 0

    try:
        from lib.scheduled_auth import check
        waiting = check(payload, time.time())
    except Exception:
        waiting = None
    if waiting:
        print(json.dumps(waiting))
        return 0

    # A long-lived session can outlast the collector after host memory pressure.
    # No prompt or session data enters the profile-wide liveness check.
    try:
        from lib.telemetry.meter.wake import ensure_running
        ensure_running(automatic=True)
    except Exception:
        pass

    # Engine is the default control path: if no session exists yet, create one now
    # (idempotent, best-effort) so the agent never has to remember `agentctl start`.
    data = _load_state(session_id)
    if data is not None and data.get("node") == "CLOSED":
        # No stamp: it would write the closed child's state file, kept as close-child wrote it.
        print(build_message(session_id))
        return 0

    if session_id and data is None:
        if _autostart(session_id, prompt):
            _stamp_prompt_ts(session_id, time.time())
            _mark_user_message(session_id, prompt)
            print(
                f"[engine-start] Auto-started agentctl session (task={_task_id(session_id, prompt)}). "
                f"Classify before any production edit: `agentctl classify --session {session_id} "
                f"...` — the gate blocks edits until you do."
            )
            return 0

    _stamp_prompt_ts(session_id, time.time())
    _mark_user_message(session_id, prompt)
    from lib import session_title

    title = session_title.for_hook(payload, data)
    sys.stdout.write(session_title.output("UserPromptSubmit", title, build_message(session_id) + "\n"))
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-engine-start"))
