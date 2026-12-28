#!/usr/bin/env python3
"""Stop hook: the end-of-turn GATE — one loop-safe shell, N pure guardians.

Difficulty removed: an advisory `UserPromptSubmit` reminder merely prints a nudge,
which the model can (and repeatedly did) ignore while absorbed in a technical
sub-thread — so a turn that carried an unmet obligation ends silently. This Stop
hook turns those advisories into a structural turn-boundary check.

Architecture (mirrors agentctl/gates.py one level up):

  - The obligations are a host-neutral rule, `lib/rules/turn_end.py`: it asks the
    judges, loads the engine state, runs the checks, stats/writes the durable
    marker and words the refusal.
  - This file is its Claude Code side: it reads the stdin payload and the
    transcript into the rule's `TurnEnd`, and the rule's answer back into the
    Stop directive.
  - `TURN_GUARDIANS` maps a guardian name to a PURE `(TurnContext) -> list[str]`
    of blocker strings ([] == this obligation is met).

A TURN guardian is pure in the STRONG sense — no subprocess, no network, and no
file I/O — which is affordable precisely because `TurnContext` exists. This is
deliberately stricter than agentctl/gates.py, whose "pure" means only "no
subprocess" (plan_review_blockers legitimately reads the plan file to rebind its
sha256). The purity is enforced BEHAVIORALLY by the test suite, not by grep: a
guardian that delegates its I/O one call deep passes a source search and fails
the test.

Contract (Claude Code Stop hook):
  - stdin: JSON payload with `transcript_path`, `stop_hook_active`, `session_id`.
  - `stop_hook_active` True → exit 0 immediately (loop guard: never block twice
    inside the same stop cycle).
  - On a block: print {"decision":"block","reason":"..."} on stdout, exit 0.
  - Otherwise: exit 0 with no output.

Bounding the cost (never wedge the session). The three loop-safety properties
live in the rule, exactly once — not once per obligation:

  1. The `stop_hook_active` guard caps a single stop cycle to one extra turn.
  2. A durable per-message marker (hash of session + triggering user text under
     <agent-home>/state/turn-gate/) makes the SAME triggering message block at
     most once, even across stop cycles where `stop_hook_active` is not set. It
     keys on the MESSAGE ALONE and deliberately not on the set of guardians that
     fired: keying on the fired set would cap blocks at one per subset, i.e. up
     to 2**N-1 for a single message, and would degrade on exactly the path the
     marker exists to cover.
  3. Fail-open everywhere: any malformed / empty / unreadable input, or any
     unexpected error, results in exit 0 with no block. A guardian that raises
     contributes no blocker rather than wedging the session.

Because the marker keys on the message alone, blockers from ALL fired guardians
are aggregated into ONE block whose reason numbers every unmet obligation. N
obligations therefore cost exactly ONE extra model turn.

THE TRADE, stated rather than hidden: aggregation buys turn-boundedness by giving
up per-obligation enforcement. If the model addresses only obligation 1 of the 2
named in the block, the next stop is allowed and obligation 2 goes unenforced for
that message. This is accepted because the blocker text names every unmet
obligation in one place, and because a Stop hook that can block a session more
than once per message has unbounded blast radius across every session on this
machine. The bounded-at-N alternative (one marker per guardian) is the named
follow-up.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

# Make the sibling shared detector and lib/ importable whether this hook is run
# directly (scripts/ on sys.path[0]) or loaded via importlib in tests.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import hook_telemetry  # noqa: E402
from lib import judge_ledger  # noqa: E402
from lib.host_llm import JUDGE_CHILD_ENV_VAR  # noqa: E402

# judge_ledger itself must import cleanly above for this to record anything —
# it is stdlib-only (see its own module docstring) and is what every other
# import failure here needs a working ledger to be recorded against.
try:
    from long_job_detect import detect as _detect_long_job  # noqa: E402
    import transcript_read  # noqa: E402
    from timer_arm_detect import (  # noqa: E402
        closure_sought as _closure_sought,
        waiter_armed as _waiter_armed,
        iter_bash_commands as _iter_bash_commands,
    )
    from agentctl import advisor  # noqa: E402
    from agentctl.advisor import judge_binary_ask  # noqa: E402
    from lib import judge_budget  # noqa: E402
    from lib.rules import turn_end  # noqa: E402
    from lib.rules.event import REFUSE, Host, TurnEnd  # noqa: E402
except BaseException as exc:
    judge_ledger.import_failed("turn_end", f"{type(exc).__name__}: {exc}")
    raise

# Whole-invocation deadline covering ALL judge calls this hook makes, and the
# registration that must accommodate it (install-reminder-hooks.sh: this budget
# plus interpreter-start headroom). Larger than the single-judge gates' because
# this one invocation runs up to FOUR judges; before the first of these existed
# the hook was registered at 5s and called every judge with advisor's 8s
# default, under every one of these judges' own fastest measured runs — so
# every verdict was computed after the hook was already dead, or never
# computed at all.
#
# The height is a judgement (how long a Stop hook may hold the turn boundary);
# what is machine-checked against lib/judge_latency.py is the size inequality
# `required_budget_s("hook-turn-end-gate.py")` — the three earlier judges at
# their medians plus the last judge's floor plus one second of non-judge
# head-room — so the fourth judge is structurally REACHABLE on a typical turn
# rather than starved by the three ahead of it.
#
# This constant is sized ABOVE that median-based minimum, on the worst-case-safe
# posture: it must hold even when the three earlier judges each run their own
# full per-call ceiling rather than their median, which is the only way to
# guarantee the fourth judge is never converted from a timeout into a budget
# SKIP (a call dropped for want of remaining budget, recorded as
# `stage="budget"`, and indistinguishable from a healthy verdict in every
# timeout statistic). Concretely: ceil(feedback's ceiling) + ceil(binary_ask's
# ceiling) + ceil(silent_closure's ceiling) + outage's floor + head-room =
# 212 + 25 + 36 + 26 + 1 = 300, which leaves exactly outage's own floor uneaten
# in the worst case (300 - 212 - 25 - 36 = 27 >= 26). It is deliberately NOT the
# sum of the four per-call ceilings (212 + 25 + 36 + 55 = 328 before head-room):
# a budget covering four simultaneous worst cases including the outage tail
# would hold the turn boundary even longer to buy a co-occurrence never
# observed. silent_closure's own ceiling (36) is driven by a single outlier
# observation in its latency sample (34.78s, a genuine model call, not a
# fabricated fail-open) — see lib/judge_latency.py's row comment.
#
# 300 itself is a fixed whole-gate worst-case wait, not a derived minimum: the
# 2026-09-28 cap decision (samples/judge-latency/field-cap-decision.json) set
# it directly (a 300 s ceiling; an occasional 5-minute wait is acceptable) after
# merging field-inputs-sample.json's 32 real calls per judge into
# feedback_signal, binary_ask and deferring_disposition's rows with zero
# outliers excluded (exclude nothing). feedback_signal's cap (212) is
# the remainder of 300 after the other four terms; binary_ask's cap (25) is
# its merged row's own `call_ceiling_s`.
_TURN_JUDGE_BUDGET_S = 300

# Per-judge ceiling and floor, one pair per call site. They are NOT one shared
# pair: these four judges answer different prompts and their measured latencies
# differ (lib/judge_latency.py), so a shared ceiling would either truncate the
# slow judge or let the fast one hold budget it cannot use, and a shared floor
# would skip a call the remainder could in fact have carried. Ceiling is at
# least that judge's `ceil(max) + 1`, floor its `ceil(p90)` — both computed per
# row, and the test-suite asserts each constant is `>=` (ceiling) or `==`
# (floor) what the rule computes. The ceilings carry the same `>=` slack shape
# ca7c7e0 established for hook-plan-delivery-gate.py rather than sitting at
# equality: a constant pinned by equality to a computed ceiling has no
# head-room at all against a population already observed to move twice.
_TURN_FEEDBACK_CALL_CAP_S = 212
_TURN_FEEDBACK_MIN_CALL_S = 18
_TURN_BINARY_ASK_CALL_CAP_S = 25
_TURN_BINARY_ASK_MIN_CALL_S = 19
_TURN_SILENT_CLOSURE_CALL_CAP_S = 36
_TURN_SILENT_CLOSURE_MIN_CALL_S = 7
_TURN_OUTAGE_CALL_CAP_S = 55
_TURN_OUTAGE_MIN_CALL_S = 26

# The budget object's OWN floor, a fallback only: every judge call names its
# judge's floor, so this is reached solely by a future call site that forgets to.
# It is the smallest of the four deliberately — the least restrictive value. A
# fallback that skipped a call the remainder could in fact have carried would be
# an invisible recall loss, while one that admits a slightly-too-small call is
# still bounded by that call's own timeout. silent_closure's floor (7) is now the
# smallest, not feedback_signal's (18) as before.
_TURN_JUDGE_MIN_CALL_S = _TURN_SILENT_CLOSURE_MIN_CALL_S

# The names the rule's refusal texts use for Claude Code's actions.
_HOST = Host(
    question_tool="AskUserQuestion",
    background_waiter="Bash(run_in_background:true)",
    scheduled_job="CronCreate",
    wake_up_caveat="`ScheduleWakeup` no-ops outside /loop",
    escalation_rule="CLAUDE.md § Escalation",
)

_sd_store = turn_end.self_diagnose_store
_difficulty_declared = turn_end.difficulty_declared
_load_agentctl_state = turn_end.load_agentctl_state


# ---------------------------------------------------------------------------
# This hook's own record of a turn: the rule's facts beside the Claude Code ones
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TurnContext:
    """Every fact a guardian may need, frozen by the shell so no guardian does I/O.

    last_user_text : the human-authored text of the message that opened this turn.
    invocations    : every tool name, `Skill` id and `subagent_type` the assistant
                     invoked after that message.
    transcript_path: the transcript this turn was read from.
    session_key    : dedup identity of the conversation (harness session_id when
                     present, else the transcript path).
    agentctl_state : the engine's SessionState for this session, or None when no
                     session is readable. Read once, here, by the shell.
    closure_sought : whether this turn already seeks closure — it emitted an
                     inline AskUserQuestion OR armed a deferral timer. Computed by
                     the shell (transcript I/O) via the shared timer_arm_detect
                     detector, so the resolution guardian stays pure.
    long_job_launched : whether this turn ran a Bash command that looks like a
                     detached / orchestrator long-job launch (shared long_job_detect
                     scan over the turn's Bash commands). Computed by the shell.
    autowake_armed : whether this turn armed a harness-tracked auto-wake (a
                     `Bash(run_in_background:true)` waiter or `CronCreate`). Computed
                     by the shell via the shared waiter_armed predicate.
    outage_escalation_sought : whether this turn's assistant text surfaces an
                     external-service failure to the user without a recorded
                     diagnosis (shared outage_escalation_detect prefilter over
                     the concatenated assistant text AND
                     agentctl.advisor.judge_outage_escalation semantic model
                     verdict). Computed by the shell.
    difficulty_declared : whether the engine's SessionState carries a declared
                     difficulty (`state.difficulty.declaration` set). Read once,
                     here, by the shell from agentctl_state.
    self_improvement_feedback : whether the user's message carried genuine
                     agent-behavior feedback (shared si_feedback_detect.find_signals
                     prefilter over the injection-stripped user text AND
                     agentctl.advisor.judge_feedback_signal semantic model
                     verdict). Computed by the shell.
    prose_binary_ask : whether this turn's assistant text ENDS with a binary /
                     confirm question posed in prose instead of via an
                     AskUserQuestion click-gate (language-independent punctuation
                     prefilter + agentctl.advisor.judge_binary_ask semantic model
                     verdict over the concatenated assistant text). Computed by
                     the shell.
    silent_closure_sought : whether this turn's assistant text reaches CLOSURE —
                     a decision taken at a fork point, or requested work declared
                     complete — while posing no question anywhere in the text
                     (shared silent_closure_detect prefilter over the
                     concatenated assistant text AND
                     agentctl.advisor.judge_silent_closure semantic model
                     verdict). Computed by the shell. Distinct from
                     prose_binary_ask (which fires only when a question IS
                     posed, just not via AskUserQuestion) and from
                     resolution_turn_blockers's narrower conjunction (a readable
                     agentctl SessionState AND weight_class SUBSTANTIVE AND
                     every stage PASSED) — this catches a silent decision or
                     completion outside both of those shapes.
    self_diagnose_findings : one pre-formatted line per distinct OPEN, ACTIONABLE
                     self-diagnose CONDITION older than the store's debounce
                     (rows differing only in directory collapse into one line),
                     or empty when this session has already been blocked on them.
                     The store read (and the per-session marker stat) happen in
                     the shell; the guardian only reads the frozen tuple.
    judges_skipped : names of the judges whose prefilter FIRED but whose call
                     was dropped because the invocation's shared judge budget
                     could no longer fit one. No guardian reads it — it exists
                     so that "the judge never ran" is a recorded fact rather
                     than indistinguishable from "the judge said no", which is
                     precisely the confusion this hook was found living in.
    """

    last_user_text: str
    invocations: frozenset[str]
    transcript_path: str
    session_key: str
    agentctl_state: Any | None
    closure_sought: bool = False
    long_job_launched: bool = False
    autowake_armed: bool = False
    outage_escalation_sought: bool = False
    difficulty_declared: bool = False
    self_improvement_feedback: bool = False
    prose_binary_ask: bool = False
    silent_closure_sought: bool = False
    self_diagnose_findings: tuple[str, ...] = ()
    judges_skipped: tuple[str, ...] = ()


def _turn_context(
    facts: turn_end.Facts, invocations: frozenset[str], transcript_path: str
) -> TurnContext:
    return TurnContext(
        last_user_text=facts.turn.said_by_user,
        invocations=invocations,
        transcript_path=transcript_path,
        session_key=facts.turn.conversation,
        agentctl_state=facts.agentctl_state,
        closure_sought=facts.turn.sought_closure,
        long_job_launched=facts.turn.started_long_job,
        autowake_armed=facts.turn.armed_wake_up,
        outage_escalation_sought=facts.outage_escalation_sought,
        difficulty_declared=facts.difficulty_declared,
        self_improvement_feedback=facts.self_improvement_feedback,
        prose_binary_ask=facts.prose_binary_ask,
        silent_closure_sought=facts.silent_closure_sought,
        self_diagnose_findings=facts.self_diagnose_findings,
        judges_skipped=facts.judges_skipped,
    )


def _rule_facts(ctx: TurnContext) -> turn_end.Facts:
    """What the rule's checks read. A TurnContext holds no more of the turn than
    this, so the facts only `gather` needs stay None."""
    return turn_end.Facts(
        turn=TurnEnd(
            said_by_user=ctx.last_user_text,
            said_by_agent=None,
            skills_used=ctx.invocations & turn_end.SATISFYING_SKILLS,
            asked_user="AskUserQuestion" in ctx.invocations,
            started_long_job=ctx.long_job_launched,
            armed_wake_up=ctx.autowake_armed,
            sought_closure=ctx.closure_sought,
            repeated_stop=None,
            session_id=None,
            conversation=ctx.session_key,
        ),
        agentctl_state=ctx.agentctl_state,
        difficulty_declared=ctx.difficulty_declared,
        self_improvement_feedback=ctx.self_improvement_feedback,
        outage_escalation_sought=ctx.outage_escalation_sought,
        prose_binary_ask=ctx.prose_binary_ask,
        silent_closure_sought=ctx.silent_closure_sought,
        self_diagnose_findings=ctx.self_diagnose_findings,
        judges_skipped=ctx.judges_skipped,
    )


# ---------------------------------------------------------------------------
# Guardians — the rule's checks, over this hook's record. PURE.
# ---------------------------------------------------------------------------
def self_improvement_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.self_improvement_blockers(_rule_facts(ctx), _HOST)


def escalation_without_diagnosis_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.escalation_without_diagnosis_blockers(_rule_facts(ctx), _HOST)


def prose_binary_ask_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.prose_binary_ask_blockers(_rule_facts(ctx), _HOST)


def silent_closure_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.silent_closure_blockers(_rule_facts(ctx), _HOST)


def self_diagnose_findings_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.self_diagnose_findings_blockers(_rule_facts(ctx), _HOST)


def resolution_turn_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.resolution_turn_blockers(_rule_facts(ctx), _HOST)


def long_job_autowake_blockers(ctx: TurnContext) -> list[str]:
    return turn_end.long_job_autowake_blockers(_rule_facts(ctx), _HOST)


# guardian name -> pure predicate, in the order the rule numbers its obligations.
TURN_GUARDIANS: dict[str, Callable[[TurnContext], list[str]]] = {
    "self_improvement": self_improvement_blockers,
    "escalation_without_diagnosis": escalation_without_diagnosis_blockers,
    "long_job_autowake": long_job_autowake_blockers,
    "prose_binary_ask": prose_binary_ask_blockers,
    "silent_closure": silent_closure_blockers,
    "self_diagnose_findings": self_diagnose_findings_blockers,
    "resolution": resolution_turn_blockers,
}


# ---------------------------------------------------------------------------
# Reading Claude Code's payload and transcript
# ---------------------------------------------------------------------------
# Transcript parsing is shared with the sibling Stop hooks — see
# transcript_read.py for why it lives in an importable module. `_user_text` is
# role-agnostic on purpose: the same `type=="text"` extraction is what the
# human's prompt and this turn's assistant prose both need.
_user_text = transcript_read.message_text


def _invocations_in(msg: dict) -> set[str]:
    """Every tool name / skill id / subagent_type invoked by an assistant message; a call the
    OpenCode adapter marked `refused` was not invoked."""
    out: set[str] = set()
    for item in transcript_read.tool_use_blocks(msg):
        if item.get("refused"):
            continue
        tool_input = item.get("input") or {}
        if not isinstance(tool_input, dict):
            tool_input = {}
        for value in (item.get("name"), tool_input.get("skill"), tool_input.get("subagent_type")):
            if isinstance(value, str) and value:
                out.add(value)
    return out


@dataclass(frozen=True)
class _Turn:
    user_text: str
    assistant_text: str
    invocations: frozenset[str]
    closure_sought: bool
    long_job_launched: bool
    autowake_armed: bool


def _latest_turn(newest_first: Iterable[dict]) -> _Turn | None:
    """Stop at the last human prompt, ignoring user-role tool results.

    Keep only the prose and facts used by the guardians. Each tool predicate
    asks whether any call qualifies, so it can be folded one entry at a time.
    """
    parts: list[str] = []
    invocations: set[str] = set()
    closure = launched = armed = False
    for entry in newest_first:
        msg = entry.get("message")
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "user":
            text = _user_text(msg)
            if text.strip():
                return _Turn(
                    user_text=text,
                    assistant_text="\n".join(reversed(parts)),
                    invocations=frozenset(invocations),
                    closure_sought=closure,
                    long_job_launched=launched,
                    autowake_armed=armed,
                )
        if role == "assistant":
            invocations.update(_invocations_in(msg))
            if text := _user_text(msg):
                parts.append(text)
        # Shared timer detectors also accept a top-level assistant type.
        if role == "assistant" or entry.get("type") == "assistant":
            closure = closure or _closure_sought([entry])
            launched = launched or any(
                _detect_long_job(c) for c in _iter_bash_commands([entry])
            )
            armed = armed or _waiter_armed([entry])
    return None


def _read_turn(payload: dict) -> tuple[TurnEnd, frozenset[str], str] | None:
    """The ended turn the payload points at, with every invocation and the
    transcript path beside it, or None when it cannot be read (fail-open)."""
    transcript_path = payload.get("transcript_path")
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    path = Path(transcript_path).expanduser()
    if not path.exists():
        return None

    try:
        turn = _latest_turn(transcript_read.iter_transcript_reverse(path))
    except OSError:
        return None
    if turn is None:
        return None

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        session_id = None
    ended = TurnEnd(
        said_by_user=turn.user_text,
        said_by_agent=turn.assistant_text,
        skills_used=turn.invocations & turn_end.SATISFYING_SKILLS,
        asked_user="AskUserQuestion" in turn.invocations,
        started_long_job=turn.long_job_launched,
        armed_wake_up=turn.autowake_armed,
        sought_closure=turn.closure_sought,
        repeated_stop=bool(payload.get("stop_hook_active")),
        session_id=session_id,
        conversation=session_id or transcript_path,
    )
    return ended, turn.invocations, transcript_path


# ---------------------------------------------------------------------------
# Calling the rule and answering
# ---------------------------------------------------------------------------
def _open_budget() -> "judge_budget.JudgeBudget":
    return judge_budget.JudgeBudget(
        _TURN_JUDGE_BUDGET_S, _TURN_JUDGE_MIN_CALL_S, clock=time.monotonic
    )


def _limits(budget: "judge_budget.JudgeBudget") -> turn_end.Limits:
    return turn_end.Limits(
        budget=budget,
        feedback_signal=turn_end.JudgeLimit(_TURN_FEEDBACK_CALL_CAP_S, _TURN_FEEDBACK_MIN_CALL_S),
        binary_ask=turn_end.JudgeLimit(_TURN_BINARY_ASK_CALL_CAP_S, _TURN_BINARY_ASK_MIN_CALL_S),
        silent_closure=turn_end.JudgeLimit(
            _TURN_SILENT_CLOSURE_CALL_CAP_S, _TURN_SILENT_CLOSURE_MIN_CALL_S
        ),
        outage_escalation=turn_end.JudgeLimit(_TURN_OUTAGE_CALL_CAP_S, _TURN_OUTAGE_MIN_CALL_S),
    )


def build_context(
    payload: dict, *, runner: Callable | None = None, budget: "judge_budget.JudgeBudget | None" = None
) -> TurnContext | None:
    """Freeze this turn's facts, or None when the turn cannot be read (fail-open).

    ``runner`` is injected straight into the agentctl.advisor judges (None ->
    each judge fails open to False, exactly like advisor absent). The real
    invocation point (main()) passes advisor.subprocess_runner; tests inject a
    fake runner or omit it entirely to keep the suite free of live model calls.

    ``budget`` defaults to a fresh whole-invocation JudgeBudget opened right
    here, at the top, BEFORE the transcript is read — not after, as it used to
    be. The registration (install-reminder-hooks.sh) covers interpreter start,
    transcript parsing and the guardian run on top of the judge budget itself
    (_TURN_JUDGE_BUDGET_S), and a deadline that opens only after parsing is done
    quietly spends part of that headroom without the budget ever knowing. main()
    passes its own budget through instead of relying on this default, so the
    deadline covers the same span the harness actually times."""
    if budget is None:
        budget = _open_budget()
    read = _read_turn(payload)
    if read is None:
        return None
    turn, invocations, transcript_path = read
    facts = turn_end.gather(
        turn,
        model=runner,
        binary_ask_judge=judge_binary_ask,
        load_state=_load_agentctl_state,
        limits=_limits(budget),
    )
    return _turn_context(facts, invocations, transcript_path)


def decide(
    payload: dict, *, runner: Callable | None = None, budget: "judge_budget.JudgeBudget | None" = None
) -> dict | None:
    """Core decision. Returns a block-directive dict, or None to allow.

    ``runner`` and ``budget`` mean what they mean in build_context()."""
    # Asked before the transcript is opened, so a stop no check is put to reads
    # nothing that could fail.
    if turn_end.silence(bool(payload.get("stop_hook_active"))) is not None:
        return None
    if budget is None:
        budget = _open_budget()
    read = _read_turn(payload)
    if read is None:
        return None
    turn, invocations, transcript_path = read

    def through(guardian: Callable[[TurnContext], list[str]]) -> turn_end.Check:
        return lambda facts, host: guardian(_turn_context(facts, invocations, transcript_path))

    decision = turn_end.decide(
        turn,
        _HOST,
        model=runner,
        binary_ask_judge=judge_binary_ask,
        load_state=_load_agentctl_state,
        limits=_limits(budget),
        checks={name: through(guardian) for name, guardian in TURN_GUARDIANS.items()},
    )
    if decision.verdict != REFUSE:
        return None
    return {"decision": "block", "reason": decision.reason}


def main() -> int:
    if os.environ.get(JUDGE_CHILD_ENV_VAR):
        return 0  # a sandboxed judge subprocess, not a real user turn — allow, no opinion
    judge_ledger.hook_start("turn_end")
    # Opened first, before the stdin payload is even read, so the deadline
    # honestly covers transcript parsing too — not only the judge calls. Under
    # its own try, matching every other step below.
    try:
        budget = judge_budget.JudgeBudget(
            _TURN_JUDGE_BUDGET_S, _TURN_JUDGE_MIN_CALL_S, clock=time.monotonic
        )
    except Exception:
        return 0  # fail-open — a hook must never wedge the session
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    judge_ledger.source_from_payload(payload)
    try:
        directive = decide(payload, runner=advisor.subprocess_runner, budget=budget)
        has_directive = directive is not None
        judge_ledger.final(has_directive=has_directive)
        emit_ok = True
        try:
            if has_directive:
                print(json.dumps(directive, ensure_ascii=True))
        except Exception:
            emit_ok = False
        judge_ledger.emitted(ok=emit_ok, had_directive=has_directive)
    except Exception as exc:
        judge_ledger.discarded(reason=repr(exc))
        return 0  # fail-open — a hook must never wedge the session
    return 0


if __name__ == "__main__":
    sys.exit(hook_telemetry.run(main, mechanism="hook-turn-end-gate"))
