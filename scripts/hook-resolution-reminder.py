#!/usr/bin/env python3
"""UserPromptSubmit hook: nudge the agent to ask for explicit resolution
when the user's prompt is brief gratitude — ambiguous between "thanks
for the work" and "task is over".

At the landing moment (every stage PASSED, verify-final not yet run) it says
to land first; at the resolution gate it also checks whether the working branch is
cleanly landable into trunk (`land-branch.py --check`) and, if so,
appends a branch-hygiene line so a confirmed-resolved task doesn't
leave an unmerged branch behind. The check is best-effort and silent
on any failure — it never blocks or alters the gate nudge itself.

Safety net for the prose rule in CLAUDE.md § On task resolution:
the agent should close substantive tasks proactively when the plan's
`## Final verification` has passed (recap + explicit ask). If that
proactive close was missed and the user replies with bare gratitude,
this hook prevents the agent from treating "спасибо" / "thanks" as
silent confirmation.

Recurring failure mode this addresses (see experience leaf
2026-05-25-resolution-gate-confirm-before-record): agent finishes
work, user thanks, agent closes without writing the experience leaf
or asking for resolution.

Matches either:
  (a) Brief gratitude: ≤ MAX_WORDS tokens AND a gratitude keyword.
  (b) Resolution meta-question: ≤ META_MAX_WORDS tokens AND a gratitude
      keyword AND a meta-keyword about asking / being resolved / done.
      Catches prompts like "спасибо, почему не спрашиваеш решена ли
      задача?" where the user explicitly reminds the agent of the gate
      but the prompt is too long for (a).

Detection is intentionally permissive — false positives (extra
reminder when the user is fine) are cheap; false negatives (silent
miss of a resolution gate) are expensive.

State-aware path: when an agentctl session is being driven and the
engine is parked at the resolution gate (node == RESOLUTION and
resolution.passed is falsy), the nudge fires regardless of the
user's phrasing — the gate is objectively open, so the agent must
not close without an explicit confirmation. Sessions with no state
file fall back to the gratitude/meta heuristics above (prose mode).

PreToolUse/AskUserQuestion branch (this module's second registration):
the UserPromptSubmit path above only ever runs when a NEW user message
arrives while the gate is open — when the coordinator drives straight
from a passing verify-final into composing its own resolution ask
within one turn, no user prompt intervenes and DIRECT_PUSH_NO_PR_HINT
never gets a chance to steer the menu before it is already shown. This
second entry point runs on every AskUserQuestion tool call instead: when
landing is pending or the gate is open AND direct_push_no_pr_hint applies to the delivery
repo, it consults the semantic judge
agentctl.advisor.judge_landing_discipline_ask on the ask's own text —
unconditionally, with NO regex/content-based prefilter gating whether
the judge is consulted (see that judge's docstring: an arbitrary-content
regex is a fragile classification mechanism even when demoted to a
filter, and must not gate consultation of the judge either) — and DENIES
the tool call only when the judge confirms the menu proposes a
PR/merge-review delivery path. Fail-open in every other case (gate
closed, hint inactive, judge unavailable/errors/times out, or the judge
says the menu already proposes direct push).

Exit 0 always; emit stdout (becomes additional system context) on the
UserPromptSubmit path, or a PreToolUse deny JSON on the PreToolUse path.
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
from lib import hook_telemetry  # noqa: E402
from lib import judge_ledger  # noqa: E402

# judge_ledger itself must import cleanly above for this to record anything —
# it is stdlib-only (see its own module docstring) and is what every other
# import failure here needs a working ledger to be recorded against.
try:
    from lib import config_root  # noqa: E402
    from lib import judge_budget  # noqa: E402
    from lib.host_llm import JUDGE_CHILD_ENV_VAR  # noqa: E402
    from lib.ask_text import flat_text  # noqa: E402
    from lib.rules import task_reminders  # noqa: E402
    from lib.rules.event import Host  # noqa: E402
    from agentctl import advisor as _advisor  # noqa: E402
except BaseException as exc:
    judge_ledger.import_failed("landing_discipline", f"{type(exc).__name__}: {exc}")
    raise

try:
    from agentctl.state import RESOLUTION_ASK_MARKER  # noqa: E402
except Exception:
    RESOLUTION_ASK_MARKER = "[resolution-ask]"

try:
    from difficulty_channel import authority  # noqa: E402
except Exception:
    authority = None  # degrade silently — the direct-push-no-PR hint just won't fire

LAND_BRANCH_SCRIPT = Path(__file__).resolve().parent / "land-branch.py"
GIT_TIMEOUT_SEC = 5

_HOST = Host(question_tool="AskUserQuestion")
BRANCH_HYGIENE_HINT = task_reminders.landable_text(_HOST)
MERGED_LEFTOVER_HINT = task_reminders.MERGED_LEFTOVER_ADVICE
DIRECT_PUSH_NO_PR_HINT = task_reminders.DIRECT_PUSH_ADVICE
UNPUSHED_BRANCH_HINT = task_reminders.unpushed_text(_HOST)
LANDING_PENDING_MESSAGE = task_reminders.landing_reminder(_HOST, RESOLUTION_ASK_MARKER)
PARKED_GATE_MESSAGE = task_reminders.closing_reminder(_HOST, RESOLUTION_ASK_MARKER)

# Safe-by-default kill-switch for the PreToolUse judge consult: unset or any
# value other than "0" leaves the classifier enabled, matching every other
# semantic judge's env convention in this repo.
_LANDING_DISCIPLINE_KILLSWITCH_ENV = "CLAUDE_LANDING_DISCIPLINE_SEMANTIC"

# This hook's own whole-invocation judge budget for the single
# judge_landing_discipline_ask call (K=1 — HOOK_CALL_SEQUENCE in
# lib/judge_latency.py declares one call for this hook), so at K=1 the budget
# IS the per-call ceiling. lib/judge_latency.call_ceiling_s("landing_discipline")
# is 17s (ceil(max=15.38)+1); 22s gives 5s of real headroom over that measured
# ceiling, joining the `>=` shape every other single-call hook here already
# uses rather than an equality tie — see
# test_a_single_call_hooks_budget_is_never_what_truncates_its_call in
# scripts/tests/test_judge_latency.py.
_LANDING_DISCIPLINE_JUDGE_BUDGET_S = 22

# Below this remaining budget the call cannot plausibly finish and would only
# spend the wait on a guaranteed timeout — lib/judge_latency.call_floor_s(
# "landing_discipline") = ceil(p90=6.37) = 7, comfortably above the fastest
# run observed (3.88s).
_LANDING_DISCIPLINE_JUDGE_MIN_CALL_S = 7

_LANDING_DISCIPLINE_DENY_REASON = (
    "This menu appears to propose a PR for a direct-landing repository. "
    "Check the requested destination and current authorization before choosing a delivery route. "
    "Preserve local-only results and required reviews. See memory-global/leaves/landing-discipline.md."
)

MAX_WORDS = 6
META_MAX_WORDS = 20

# Brief gratitude keywords across languages. Excludes "ok"/"good" (too
# common as mid-task acknowledgments) and "done" (often used by the
# agent / user about completing a sub-step, not the task).
GRATITUDE_RE = re.compile(
    r"\b(thanks|thank\s*you|thx|спасибо|спс|пасиба|merci|"
    r"perfect|идеально|отлично|cool|круто|super|супер|"
    r"great|превосходно|nice|wonderful|amazing|excellent|"
    r"окей|👍|🙏|❤️|💯|🎉)\b",
    re.IGNORECASE | re.UNICODE,
)
# Meta-keywords signaling a question about the resolution gate itself
# (the user pointing at "why didn't you ask if it's done?"). Paired with
# a gratitude keyword to keep the false-positive rate low.
META_RE = re.compile(
    r"(спрашивае(ш|шь)|спросил[аи]?|почему\s+не|реш(ен|ён)а?|"
    r"закрыт[аоы]?|готов[оаы]?|закры|ask(ed|ing)?|"
    r"why\s+(didn'?t|not|haven'?t|aren'?t|don'?t)|"
    r"resolved|done|finished|closed|ready)",
    re.IGNORECASE | re.UNICODE,
)
WORD_RE = re.compile(r"\w+", re.UNICODE)


def is_brief_gratitude(prompt: str) -> bool:
    words = WORD_RE.findall(prompt)
    if not words or len(words) > MAX_WORDS:
        return False
    return bool(GRATITUDE_RE.search(prompt))


def is_resolution_meta_question(prompt: str) -> bool:
    words = WORD_RE.findall(prompt)
    if not words or len(words) > META_MAX_WORDS:
        return False
    return bool(GRATITUDE_RE.search(prompt) and META_RE.search(prompt))


def _state(session_id: str) -> dict:
    """The session's state file, or {} when it is missing or corrupt."""
    path = config_root.resolve_agentctl_state_file(session_id) if session_id else None
    if path is None:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def resolution_gate_open(session_id: str) -> bool:
    return task_reminders.resolution_open(_state(session_id))


def landing_pending(session_id: str) -> bool:
    try:
        return task_reminders.landing_pending(_state(session_id))
    except Exception:
        return False


def _landing_waived(session_id: str) -> bool:
    """A plan that explicitly lands nothing needs neither VCS nudges nor a PR-menu check."""
    return task_reminders.landing_waived(_state(session_id))


def _delivery_repo_dir(session_id: str, cwd: str) -> str:
    """The tree to probe. A field no path can be made of degrades to cwd: the hook
    must never crash a resolution turn."""
    try:
        return task_reminders.delivery_dir(_state(session_id), cwd)
    except Exception:
        return cwd


def _ask(argv: list[str], expected: tuple[int, ...] = (0,)) -> str | None:
    """Stripped stdout, or None on any failure. A hint is best-effort, so an exit
    code outside `expected` is silent like the rest."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=GIT_TIMEOUT_SEC)
    except Exception:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def landable_branch_hint(repo_dir: str) -> str | None:
    return task_reminders.landable_advice(_ask, [sys.executable, str(LAND_BRANCH_SCRIPT)], repo_dir, _HOST)


def unpushed_branch_hint(repo_dir: str) -> str | None:
    return task_reminders.unpushed_advice(_ask, repo_dir, _HOST)


def direct_push_no_pr_hint(repo_dir: str) -> str | None:
    """The push probe is time-bounded by authority.probe_push_capability's own runner,
    so a network stall cannot hang the turn."""
    if authority is None:
        return None
    try:
        return task_reminders.direct_push_advice(repo_dir, authority.REPO_ROOT, authority.is_author)
    except Exception:
        return None


def merged_leftover_hint(repo_dir: str, trunk: str = "main", remote: str = "origin") -> str | None:
    return task_reminders.leftover_advice(_ask, repo_dir, trunk, remote)


def decide(payload: dict) -> tuple[str, str]:
    """PreToolUse/AskUserQuestion decision: ("deny", reason) or ("allow", "").

    Opened as the very first statement, before resolution_gate_open or
    _delivery_repo_dir ever touch a state file — mirroring every sibling
    decide()'s deadline-first discipline (see hook-plan-delivery-gate.py's
    decide() docstring): the deadline must be live before the first read or
    it quietly spends part of its own headroom before the budget ever knows
    the clock started."""
    budget = judge_budget.JudgeBudget(
        _LANDING_DISCIPLINE_JUDGE_BUDGET_S, _LANDING_DISCIPLINE_JUDGE_MIN_CALL_S,
        clock=time.monotonic,
    )
    if payload.get("tool_name") != "AskUserQuestion":
        return "allow", ""
    session_id = payload.get("session_id") or ""
    if not (landing_pending(session_id) or resolution_gate_open(session_id)) or _landing_waived(session_id):
        return "allow", ""
    repo_dir = _delivery_repo_dir(
        session_id,
        payload.get("cwd") or str(Path(__file__).resolve().parent),
    )
    try:
        hint = direct_push_no_pr_hint(repo_dir)
    except Exception:
        hint = None
    if not hint:
        return "allow", ""

    ask_text = flat_text(payload.get("tool_input") or {})
    # No prefilter, by explicit design: judge_landing_discipline_ask's own
    # docstring states that an arbitrary-content regex is a fragile
    # classification mechanism even when demoted to a filter rather than the
    # decision-maker, and must not gate consultation of this judge either —
    # every ask that reaches this point (gate open, hint applies) consults
    # the judge directly.
    judge_ledger.entered("landing_discipline", prefilter_fired=True)
    remaining_before_call, call_timeout = budget.remaining_and_timeout(
        _LANDING_DISCIPLINE_JUDGE_BUDGET_S
    )
    if call_timeout is None:
        judge_ledger.decided(
            "landing_discipline", stage="budget", verdict=False,
            reason="budget exhausted before call (fail-open)",
            remaining=remaining_before_call, threshold=None,
            ceiling=_LANDING_DISCIPLINE_JUDGE_BUDGET_S,
        )
        return "allow", ""
    proposes_pr, _reason = _advisor.judge_landing_discipline_ask(
        ask_text,
        _advisor.subprocess_runner,
        enabled=os.environ.get(_LANDING_DISCIPLINE_KILLSWITCH_ENV) != "0",
        timeout=call_timeout,
        remaining=remaining_before_call,
        ceiling=_LANDING_DISCIPLINE_JUDGE_BUDGET_S,
    )
    if proposes_pr:
        # Printed here, in the same scope as the judge_landing_discipline_ask
        # call above, rather than via a helper main() invokes afterward --
        # crutch-inventory.py's judge-guard check credits a hard-outcome sink
        # (a permissionDecision=deny dict literal) only when a judge_* call
        # appears in that SAME function scope, not merely in the call graph.
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": _LANDING_DISCIPLINE_DENY_REASON,
            }
        }))
        return "deny", _LANDING_DISCIPLINE_DENY_REASON
    return "allow", ""


def main() -> int:
    if os.environ.get(JUDGE_CHILD_ENV_VAR):
        return 0  # a sandboxed judge subprocess, not a real user turn — allow, no opinion

    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0

    if payload.get("tool_name") == "AskUserQuestion":
        judge_ledger.hook_start("landing_discipline")
        judge_ledger.source_from_payload(payload)
        try:
            decision, _reason = decide(payload)
            has_directive = decision == "deny"
            judge_ledger.final(has_directive=has_directive)
            # decide() itself prints the deny JSON (same scope as its judge
            # call, see decide()'s comment) -- reaching here without an
            # exception means that print, if any, already succeeded.
            judge_ledger.emitted(ok=True, had_directive=has_directive)
        except Exception as exc:
            judge_ledger.discarded(reason=repr(exc))
            return 0  # fail-open — a hook must never wedge the ask
        return 0

    session_id = payload.get("session_id") or ""
    pending = landing_pending(session_id)
    if pending or resolution_gate_open(session_id):
        if _landing_waived(session_id):
            print(task_reminders.WAIVED_LANDING_REMINDER if pending else PARKED_GATE_MESSAGE)
            return 0
        print(LANDING_PENDING_MESSAGE if pending else PARKED_GATE_MESSAGE)
        for hint in task_reminders.branch_advice(
            _delivery_repo_dir(session_id, payload.get("cwd") or str(Path(__file__).resolve().parent)),
            landable_branch_hint, unpushed_branch_hint, merged_leftover_hint, direct_push_no_pr_hint,
        ):
            print(hint)
        return 0

    prompt = payload.get("prompt") or ""
    if not isinstance(prompt, str) or not prompt.strip():
        return 0
    if not (is_brief_gratitude(prompt) or is_resolution_meta_question(prompt)):
        return 0
    print(
        "[resolution-reminder] User prompt is brief gratitude — ambiguous "
        "between 'thanks for the work' and 'task is resolved'. Per "
        "CLAUDE.md § On task resolution, do NOT treat bare gratitude as "
        "confirmation. If the plan's Final verification has passed, close "
        "with a one-line recap (`Requested: X. Delivered: Y.`) and ask "
        "`Considered resolved?` explicitly. Otherwise continue the work."
    )
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-resolution-reminder"))
