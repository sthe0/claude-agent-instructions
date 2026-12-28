"""What an agent still owes when its turn ends.

`decide` is silent on a repeated stop and in a spawned specialist, asks the model
judges their yes-or-no questions within one time budget, runs the checks in `CHECKS`
and refuses the turn's end once per user message, naming every unmet obligation.

Each check is pure: it reads the frozen `Facts` and does no I/O. Everything that
costs I/O is gathered into `Facts` first."""
from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agentctl import advisor
from lib import judge_ledger
from lib.rules.event import REFUSE, Decision, Host, TurnEnd, allow, cannot_judge, refuse
from outage_escalation_detect import detect as _detect_outage
from si_feedback_detect import find_signals, strip_injected_context
from silent_closure_detect import detect as _detect_silent_closure

try:
    from lib import config_root
except Exception:  # pragma: no cover - fail-open if the resolver is unavailable
    config_root = None

try:
    import self_diagnose_store
except Exception:  # pragma: no cover - fail-open if the store is unavailable
    self_diagnose_store = None

# Kill-switches for the semantic judges: set to "0" to force a given judge off
# without a code change. Direction is safe-by-default: an unset or
# unrecognised value leaves the detector ENABLED, so a forgotten wire never
# silently disables the obligation.
_BINARY_ASK_KILLSWITCH_ENV = "CLAUDE_BINARY_ASK_SEMANTIC"
_SI_FEEDBACK_KILLSWITCH_ENV = "CLAUDE_SI_FEEDBACK_SEMANTIC"
_OUTAGE_ESCALATION_KILLSWITCH_ENV = "CLAUDE_OUTAGE_ESCALATION_SEMANTIC"
_SILENT_CLOSURE_KILLSWITCH_ENV = "CLAUDE_SILENT_CLOSURE_SEMANTIC"

# Skills whose invocation this turn satisfies the self-improvement discipline.
SATISFYING_SKILLS = frozenset({"self-improvement", "overcome-difficulty"})


@dataclass(frozen=True)
class JudgeLimit:
    """One judge's per-call ceiling and floor, in seconds."""

    cap_s: int
    min_call_s: int


@dataclass(frozen=True)
class Limits:
    """The deadline all judge calls draw down, and each judge's own bounds."""

    budget: Any
    feedback_signal: JudgeLimit
    binary_ask: JudgeLimit
    silent_closure: JudgeLimit
    outage_escalation: JudgeLimit


@dataclass(frozen=True)
class Facts:
    """Everything a check may need, frozen so that no check does I/O.

    turn           : the ended turn as the host reported it.
    agentctl_state : the engine's SessionState for this session, or None when no
                     session is readable.
    difficulty_declared : whether that state carries a declared difficulty.
    self_improvement_feedback : whether the user's message carried genuine
                     agent-behavior feedback (si_feedback_detect prefilter over
                     the injection-stripped text AND the model judge).
    prose_binary_ask : whether the agent's text ENDS with a binary / confirm
                     question posed in prose instead of through the question tool
                     (punctuation prefilter AND the model judge).
    silent_closure_sought : whether the agent's text reaches CLOSURE - a decision
                     taken at a fork point, or requested work declared complete -
                     while posing no question anywhere (prefilter AND judge).
                     Distinct from prose_binary_ask (which fires only when a
                     question IS posed) and from the resolution check's narrower
                     conjunction.
    outage_escalation_sought : whether the agent's text surfaces an external-service
                     failure to the user without a recorded diagnosis (prefilter
                     AND judge).
    self_diagnose_findings : one pre-formatted line per distinct OPEN, ACTIONABLE
                     self-diagnose CONDITION older than the store's debounce,
                     or empty when this conversation has already been blocked on
                     them.
    judges_skipped : names of the judges whose prefilter FIRED but whose call was
                     dropped because the shared budget could no longer fit one. No
                     check reads it - it makes "the judge never ran" a recorded
                     fact rather than indistinguishable from "the judge said no".
    """

    turn: TurnEnd
    agentctl_state: Any | None = None
    difficulty_declared: bool = False
    self_improvement_feedback: bool = False
    outage_escalation_sought: bool = False
    prose_binary_ask: bool = False
    silent_closure_sought: bool = False
    self_diagnose_findings: tuple[str, ...] = ()
    judges_skipped: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Checks - PURE: (Facts, Host) -> list[str]. No subprocess, network, file I/O.
# ---------------------------------------------------------------------------
def self_improvement_blockers(facts: Facts, host: Host) -> list[str]:
    """The user's message carried agent-behavior feedback, but neither the
    self-improvement nor the overcome-difficulty skill was used this turn."""
    if not facts.self_improvement_feedback:
        return []
    if facts.turn.skills_used & SATISFYING_SKILLS:
        return []
    return [
        "The user's message carried an agent-behavior-feedback signal, but "
        "neither the self-improvement nor the overcome-difficulty skill was "
        "engaged this turn. Invoke the self-improvement skill now, or "
        "explicitly state in your reply why it does not apply."
    ]


def escalation_without_diagnosis_blockers(facts: Facts, host: Host) -> list[str]:
    """This turn surfaced an external-service failure to the user (a present-tense
    outage cue plus a user-facing escalation frame) without a recorded diagnosis.
    A gate on the question itself denies the same shape when the agent asks; this is
    the turn-end backstop for a TEXT escalation that never went through an ask.

    Fires only under the full conjunction:
      - outage_escalation_sought;
      - overcome-difficulty was NOT used this turn; AND
      - no declared difficulty exists (difficulty_declared).
    """
    if not facts.outage_escalation_sought:
        return []
    if "overcome-difficulty" in facts.turn.skills_used:
        return []
    if facts.difficulty_declared:
        return []
    return [
        "This turn surfaced an external-service failure to the user without a "
        "recorded overcome-difficulty declare. Before ending the turn, reproduce "
        "it with the real client and run overcome-difficulty (>=2 hypotheses, each "
        "with a cheap falsifier); do not leave an unverified outage claim standing."
    ]


def prose_binary_ask_blockers(facts: Facts, host: Host) -> list[str]:
    """This turn ends with a binary / confirm decision posed to the user in PROSE
    (a trailing "записать?", "публикуем v11?", "should I push?", "считаем
    решённой?") instead of through the question tool. The Core instructions
    mandate that tool for every confirmation / defined-set choice so the user
    clicks instead of typing; the recurring lapse is to type the confirm as prose.
    No ask tool is called at all here, so only this turn-end text scan can catch it.

    Fires ONLY under the full conjunction:
      - prose_binary_ask (the final utterance is a confirm question, not
        open-ended or rhetorical);
      - the question tool was not used this turn;
      - the turn is not already seeking closure (sought_closure) - a turn that
        already posed the ask inline must not be nagged.
    """
    if not facts.prose_binary_ask:
        return []
    if facts.turn.asked_user:
        return []
    if facts.turn.sought_closure:
        return []
    return [
        "This turn ends with a binary / confirm decision posed to the user in "
        f"prose instead of via {host.question_tool}. {host.escalation_rule} mandates "
        f"{host.question_tool} for every confirmation / defined-set choice (apply/skip, "
        "push, scope, resolution) so the user clicks instead of typing. Re-pose "
        f"the decision as an {host.question_tool} with the recommended option first — "
        "it may share this turn with any preceding text and tool calls. If the "
        "question is genuinely open-ended (a free-text name/path/sentence), state "
        f"in your reply why {host.question_tool} does not apply."
    ]


def silent_closure_blockers(facts: Facts, host: Host) -> list[str]:
    """This turn reaches CLOSURE - a decision taken at a fork point (Cluster A),
    or requested work declared complete (Cluster C) - while posing no question
    anywhere in the text, and through neither of the two channels the other
    checks already cover.

    Two gaps this closes, both outside what the other checks see:
      - Cluster A: a turn that narrates a decision at an ambiguous fork point and
        silently commits to it, posing no question at all.
      - Cluster C's blind spot: a turn narrating completion of requested work
        with no confirmation sought, OUTSIDE the resolution check's narrow
        conjunction - e.g. no agentctl session, a SMALL_CHANGE / CHAT turn, or a
        plan with an unpassed stage.

    Fires ONLY under the full conjunction:
      - silent_closure_sought;
      - the question tool was not used this turn;
      - the turn is not already seeking closure (sought_closure) - an inline ask
        or an armed deferral already satisfies the obligation;
      - prose_binary_ask_blockers does NOT also fire - a turn that already poses a
        question in prose is that check's obligation, and firing both would
        double-count one turn's single missing click;
      - resolution_turn_blockers does NOT also fire - a plan whose every stage has
        PASSED is that check's narrower, more specific obligation.
    """
    if not facts.silent_closure_sought:
        return []
    if facts.turn.asked_user:
        return []
    if facts.turn.sought_closure:
        return []
    if prose_binary_ask_blockers(facts, host):
        return []
    if resolution_turn_blockers(facts, host):
        return []
    return [
        "This turn reaches closure — a decision taken at a fork point, or "
        "requested work declared complete — without posing any question to the "
        "user, in any form. Before ending the turn, either pose the decision or "
        f"the completion confirmation via {host.question_tool} (it may share this turn "
        "with the preceding text), or state explicitly why no confirmation is "
        "needed here."
    ]


def self_diagnose_findings_blockers(facts: Facts, host: Host) -> list[str]:
    """Open ACTIONABLE self-diagnose findings are still open at this turn boundary.

    The session-start scan used to print its worklist to stderr, where it scrolled
    away unread. The findings now persist in a keyed store, and this check is what
    makes them re-surface until each is closed.

    Every gate that keeps this from becoming noise is applied before the tuple is
    frozen: only kinds in the store's explicit ACTIONABLE table (never
    `ceiling-proximity`, which already has its own debounced channel), only rows
    older than ACTIONABLE_MIN_AGE_DAYS, only rows still `open` after ack/snooze
    expiry, and at most once per conversation.
    """
    if not facts.self_diagnose_findings:
        return []
    listing = "\n".join(f"  - {f}" for f in facts.self_diagnose_findings)
    return [
        "Open self-diagnose findings are still unclosed — each has been detected "
        "on every scan and nothing has acted on it:\n"
        f"{listing}\n"
        "Fix each one (the remediation is named above), or dispose of it "
        "explicitly: `python3 scripts/self_diagnose_store.py --ack <key> --reason "
        "<why>` / `--snooze <key> --days N`."
    ]


def resolution_turn_blockers(facts: Facts, host: Host) -> list[str]:
    """A substantive plan whose every stage has PASSED sits at the resolution gate
    with the gate still open, yet this turn shows no sign closure is being sought.
    The engine drives the closing sequence but cannot make the model actually seek
    confirmation; this turns that advisory into a turn-boundary check.

    Fires ONLY under the full conjunction:
      - a readable agentctl SessionState exists (absent -> fail open, never fire);
      - the session is not at CLOSED: a child closed by `agentctl close-child`
        owes no resolution, its task having ended with the RESOLVED sibling;
      - weight_class is SUBSTANTIVE (CHAT / SMALL_CHANGE never resolve this way);
      - a plan is submitted AND every stage's outcome is PASSED
        (all_stages_passed(): False for an empty plan or any unpassed stage);
      - the resolution gate has NOT passed;
      - the turn is not already seeking closure (sought_closure).

    Named LAST in CHECKS so, when it co-fires with self_improvement, the
    aggregated block numbers the resolution obligation last.
    """
    state = facts.agentctl_state
    if state is None:
        return []
    if getattr(state, "node", None) == "CLOSED":
        return []
    # weight_class is persisted as the plain WeightClass value string.
    if getattr(state, "weight_class", None) != "SUBSTANTIVE":
        return []
    all_passed = getattr(state, "all_stages_passed", None)
    if not callable(all_passed) or not all_passed():
        return []
    resolution = getattr(state, "resolution", None)
    if resolution is None or getattr(resolution, "passed", False):
        return []
    if facts.turn.sought_closure:
        return []
    return [
        "Every stage of this substantive plan has PASSED and the resolution gate "
        "is still open, but this turn is not seeking closure. Run "
        "`agentctl verify-final`, then confirm the task is resolved with the user "
        f"via an {host.question_tool} — it may share this turn with the recap text. Do "
        "not close the task until the user confirms; on any verification failure, "
        "run overcome-difficulty instead."
    ]


def long_job_autowake_blockers(facts: Facts, host: Host) -> list[str]:
    """This turn launched a detached long-running external job but armed nothing
    that wakes the agent, so it would idle silently until the user pings. A
    launch-time advisory merely nudges; this turns the deterministically decidable
    part into a turn-boundary check.

    Fires only under the conjunction:
      - a long job was started this turn;
      - no wake-up was armed this turn.

    A detached poller alone does NOT satisfy it (it logs transitions but never
    calls the agent back).
    """
    if not (facts.turn.started_long_job and not facts.turn.armed_wake_up):
        return []
    return [
        "This turn launched a detached long-running external job but armed no "
        "harness-tracked auto-wake, so the main thread will idle silently until the "
        f"user pings. Arm a harness-tracked `{host.background_waiter}` waiter "
        "that BLOCKS on the job (waits on its PID / polls to a terminal marker) so "
        f"the harness auto-wakes you when it exits — or a `{host.scheduled_job}` peek. A "
        "detached poller alone does NOT auto-wake (it only logs transitions), and "
        f"{host.wake_up_caveat}."
    ]


Check = Callable[[Facts, Host], "list[str]"]

# Order matters: the refusal numbers its obligations in this order, and the
# resolution obligation is named LAST.
CHECKS: dict[str, Check] = {
    "self_improvement": self_improvement_blockers,
    "escalation_without_diagnosis": escalation_without_diagnosis_blockers,
    "long_job_autowake": long_job_autowake_blockers,
    "prose_binary_ask": prose_binary_ask_blockers,
    "silent_closure": silent_closure_blockers,
    "self_diagnose_findings": self_diagnose_findings_blockers,
    "resolution": resolution_turn_blockers,
}

# The facts of the turn each check cannot do without.
_NEEDS = {
    "self_improvement": ("said_by_user", "skills_used"),
    "escalation_without_diagnosis": ("said_by_agent", "skills_used"),
    "long_job_autowake": ("started_long_job", "armed_wake_up"),
    "prose_binary_ask": ("said_by_agent", "asked_user", "sought_closure"),
    "silent_closure": ("said_by_agent", "asked_user", "sought_closure"),
    "self_diagnose_findings": ("conversation",),
    "resolution": ("sought_closure",),
}


def format_reason(blockers: list[str]) -> str:
    """Aggregate every unmet obligation into one reason, so N obligations cost
    exactly one extra model turn."""
    if len(blockers) == 1:
        return blockers[0]
    lines = ["Unmet turn-boundary obligations — address each before ending the turn:"]
    lines.extend(f"{i}. {b}" for i, b in enumerate(blockers, 1))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Gathering: all I/O lives below this line
# ---------------------------------------------------------------------------
def _state_dir() -> Path:
    """Durable marker dir: <agent-home>/state/turn-gate/ (created on demand)."""
    if config_root is not None:
        try:
            return config_root.hook_state_dir("turn-gate")
        except Exception:
            pass
    return Path.home() / ".claude-agent" / "state" / "turn-gate"


def difficulty_declared(state) -> bool:
    """True iff the SessionState carries a declared difficulty (a Difficulty whose
    `.declaration` is set) — mirrors gates.difficulty_blockers' `d = state.difficulty;
    d.declaration` access. False for None state or an empty/undeclared difficulty."""
    if state is None:
        return False
    difficulty = getattr(state, "difficulty", None)
    if difficulty is None:
        return False
    return getattr(difficulty, "declaration", None) is not None


def _session_marker_path(conversation: str) -> Path:
    """Per-CONVERSATION marker for the self-diagnose check.

    The generic marker keys on (conversation, triggering message), which caps a
    block at one per MESSAGE — but a standing finding is present all session, so
    that would fire on every message. This second marker is what makes it once per
    conversation instead."""
    digest = hashlib.sha256(conversation.encode("utf-8")).hexdigest()[:32]
    return _state_dir() / f"selfdiag-{digest}"


def _open_self_diagnose_findings(conversation: str | None) -> tuple[str, ...]:
    """The open actionable findings this conversation has not yet been blocked on.

    Fail-open in every direction: no store module, an unreadable or corrupt store,
    or any unexpected error yields an empty tuple and therefore no blocker."""
    if self_diagnose_store is None or conversation is None:
        return ()
    try:
        if _session_marker_path(conversation).exists():
            return ()
        rows = self_diagnose_store.load_rows()
        return tuple(self_diagnose_store.describe_rows(self_diagnose_store.open_actionable(rows)))
    except Exception:
        return ()


def load_agentctl_state(session_id: str | None):
    """Best-effort read of the engine's SessionState. None on any failure.

    Imported lazily: agentctl.store computes its DEFAULT_ROOT at module import,
    so importing it with this module would freeze a root captured before the
    environment (CLAUDE_AGENT_HOME) is in its final state.
    """
    if not session_id:
        return None
    try:
        from agentctl.store import FileStateStore

        return FileStateStore().load(session_id)
    except Exception:
        return None


def gather(
    turn: TurnEnd,
    *,
    model: Callable | None,
    binary_ask_judge: Callable,
    load_state: Callable[[str | None], Any],
    limits: Limits,
) -> Facts:
    """Freeze the facts the checks read.

    ``model`` is handed to the judges; None makes each fail open to False.

    The four judges are evaluated SEQUENTIALLY against one deadline, so the budget
    drops the TAIL, and the drop is RECORDED (`judges_skipped`) rather than
    swallowed, because a judge that silently never ran is an invisible failure."""
    agentctl_state = load_state(turn.session_id)
    said_by_user = turn.said_by_user
    said_by_agent = turn.said_by_agent
    skipped: list[str] = []

    def _judged(
        name: str,
        prefilter_fires: bool,
        call: Callable[[float, float], bool],
        limit: JudgeLimit,
    ) -> bool:
        """One budgeted judge call. Returns the verdict, or False (fail open,
        the direction every judge here already fails in) when the prefilter did
        not fire or the budget can no longer fit a call.

        The bounds are per-CALL: the four judges have measurably different latency
        distributions (lib/judge_latency.py), so one shared pair would either cap
        the slow judge below its own ceiling or hold the budget open for the fast
        one long past the point where it could still have returned. The budget
        object stays shared — the whole point is that the four calls draw down ONE
        deadline.

        ``call`` takes ``(timeout, remaining)`` — the remaining budget at entry is
        handed to the judge function alongside the timeout so its own ``decided()``
        ledger write carries the (remaining, threshold, ceiling) triple."""
        judge_ledger.entered(name, prefilter_fired=prefilter_fires)
        if not prefilter_fires:
            return False
        remaining_before_call, call_timeout = limits.budget.remaining_and_timeout(
            limit.cap_s, min_call_s=limit.min_call_s
        )
        if call_timeout is None:
            judge_ledger.decided(
                name, stage="budget", verdict=False,
                reason="budget exhausted before call (fail-open)",
                remaining=remaining_before_call, threshold=None, ceiling=limit.cap_s,
            )
            skipped.append(name)
            return False
        return call(call_timeout, remaining_before_call)

    # Order is a priority order, since the budget drops from the tail. feedback
    # first: its check blocks the turn on an obligation the user just raised
    # and nothing else re-raises it. binary_ask second. silent_closure third —
    # it has no other backstop, but it is strictly narrower than
    # outage_escalation's audience (most turns never mention an outage; a
    # meaningful fraction reach some kind of closure), so it sits ahead of the
    # judge that already has an independent guard elsewhere. outage_escalation
    # last — it is the only one of the four with a gate on the question itself,
    # so losing it here costs a backstop rather than the sole guard.
    self_improvement_feedback = _judged(
        "feedback_signal",
        said_by_user is not None and bool(find_signals(said_by_user)),
        lambda t, rem: advisor.judge_feedback_signal(
            strip_injected_context(said_by_user),
            model,
            enabled=os.environ.get(_SI_FEEDBACK_KILLSWITCH_ENV) != "0",
            timeout=t,
            remaining=rem,
            ceiling=limits.feedback_signal.cap_s,
        )[0],
        limits.feedback_signal,
    )
    prose_binary_ask = _judged(
        "binary_ask",
        said_by_agent is not None and advisor.binary_ask_prefilter(said_by_agent),
        lambda t, rem: binary_ask_judge(
            said_by_agent,
            model,
            enabled=os.environ.get(_BINARY_ASK_KILLSWITCH_ENV) != "0",
            timeout=t,
            remaining=rem,
            ceiling=limits.binary_ask.cap_s,
        )[0],
        limits.binary_ask,
    )
    silent_closure_sought = _judged(
        "silent_closure",
        said_by_agent is not None and bool(_detect_silent_closure(said_by_agent)),
        lambda t, rem: advisor.judge_silent_closure(
            said_by_agent,
            model,
            enabled=os.environ.get(_SILENT_CLOSURE_KILLSWITCH_ENV) != "0",
            timeout=t,
            remaining=rem,
            ceiling=limits.silent_closure.cap_s,
        )[0],
        limits.silent_closure,
    )
    outage_escalation_sought = _judged(
        "outage_escalation",
        said_by_agent is not None and bool(_detect_outage(said_by_agent)),
        lambda t, rem: advisor.judge_outage_escalation(
            said_by_agent,
            model,
            enabled=os.environ.get(_OUTAGE_ESCALATION_KILLSWITCH_ENV) != "0",
            timeout=t,
            remaining=rem,
            ceiling=limits.outage_escalation.cap_s,
        )[0],
        limits.outage_escalation,
    )

    if skipped:
        # stderr, not stdout: stdout carries the hook's answer to its host. stderr
        # reaches the human's terminal, which is where an "enforcement quietly
        # degraded this turn" note belongs.
        print(
            "hook-turn-end-gate: judge budget exhausted, skipped: "
            + ", ".join(skipped),
            file=sys.stderr,
        )

    return Facts(
        turn=turn,
        agentctl_state=agentctl_state,
        difficulty_declared=difficulty_declared(agentctl_state),
        self_improvement_feedback=self_improvement_feedback,
        outage_escalation_sought=outage_escalation_sought,
        prose_binary_ask=prose_binary_ask,
        silent_closure_sought=silent_closure_sought,
        self_diagnose_findings=_open_self_diagnose_findings(turn.conversation),
        judges_skipped=tuple(skipped),
    )


# ---------------------------------------------------------------------------
# The decision
# ---------------------------------------------------------------------------
def silence(repeated_stop: bool | None) -> Decision | None:
    """The answer for a stop no check is put to, or None when the checks run.
    A host adapter asks before it reads anything about the turn."""
    if repeated_stop:
        return allow()
    # Turn-end obligations (self-improvement discipline, resolution-seeking) are
    # ROOT-coordinator obligations; a spawned specialist's turn-end contract is to
    # emit its return marker. Inert in a specialist session (spawn-specialist.py
    # exports AGENT_RECURSION_DEPTH>=1), else a brief that merely mentions
    # "self-improvement" hijacks the marker into MALFORMED.
    try:
        if int(os.environ.get("AGENT_RECURSION_DEPTH", "0") or 0) >= 1:
            return allow()
    except ValueError:
        pass
    if repeated_stop is None:
        return cannot_judge(["repeated_stop"])
    return None


def _unnamed(session_id: str | None) -> bool:
    """Whether the id names no session: missing, empty or with no usable character."""
    if not session_id:
        return True
    if config_root is None:
        return False
    return config_root.sanitize_session_id(session_id) == config_root.sanitize_session_id(None)


def _judge_check(name: str, check: Check, facts: Facts, host: Host) -> list[Decision]:
    """One check's answer: a refusal per blocker it names, or what it lacks. A check
    that raises answers nothing — an obligation is never worth a wedged turn."""
    lacking = [fact for fact in _NEEDS.get(name, ()) if getattr(facts.turn, fact) is None]
    if lacking:
        return [cannot_judge(lacking)]
    try:
        found = [refuse(blocker) for blocker in check(facts, host) or []]
    except Exception:
        return []
    # Without a session there is no engine state. This check cannot answer then; the
    # escalation check takes it as no diagnosis on record and refuses. The check runs
    # first: a refusal it can already make stands.
    if not found and name == "resolution" and _unnamed(facts.turn.session_id):
        return [cannot_judge(["session_id"])]
    return found


def _marker_path(conversation: str, said_by_user: str) -> Path:
    digest = hashlib.sha256(
        (conversation + "\0" + said_by_user).encode("utf-8")
    ).hexdigest()[:32]
    return _state_dir() / digest


def _refuse_once(facts: Facts, blockers: list[str]) -> Decision:
    """Refuse the turn's end, once per (conversation, triggering user message) —
    never keyed on the set of checks that fired."""
    conversation, said_by_user = facts.turn.conversation, facts.turn.said_by_user
    lacking = [name for name, value in (("conversation", conversation), ("said_by_user", said_by_user))
               if value is None]
    if lacking:
        return cannot_judge(lacking)
    marker = _marker_path(conversation, said_by_user)
    try:
        if marker.exists():
            return allow()
    except OSError:
        pass  # cannot stat — rely on the repeated-stop guard, still block once
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass  # best-effort; the repeated-stop guard still caps the loop

    # A standing self-diagnose finding is present all session, so the per-message
    # marker above would let it fire on every message. Consume its per-conversation
    # marker here, once the block that carries it is actually issued.
    if facts.self_diagnose_findings:
        try:
            session_marker = _session_marker_path(conversation)
            session_marker.parent.mkdir(parents=True, exist_ok=True)
            session_marker.touch()
        except OSError:
            pass

    return refuse(format_reason(blockers))


def decide(
    event: TurnEnd,
    host: Host,
    *,
    model: Callable | None,
    binary_ask_judge: Callable,
    load_state: Callable[[str | None], Any],
    limits: Limits,
    checks: Mapping[str, Check] | None = None,
) -> Decision:
    """Whether the turn may end. ``checks`` replaces CHECKS for a host adapter that
    runs them through functions of its own."""
    silent = silence(event.repeated_stop)
    if silent is not None:
        return silent
    # An empty name would give every unnamed conversation the same once-only marker.
    if event.conversation == "":
        event = replace(event, conversation=None)
    facts = gather(event, model=model, binary_ask_judge=binary_ask_judge,
                   load_state=load_state, limits=limits)
    answers = [
        answer
        for name, check in (CHECKS if checks is None else checks).items()
        for answer in _judge_check(name, check, facts, host)
    ]
    blockers = [answer.reason for answer in answers if answer.verdict == REFUSE]
    # No obligation unmet: write no marker, so a check that would fire on a later
    # stop of the same message still gets its chance.
    if blockers:
        return _refuse_once(facts, blockers)
    missing = dict.fromkeys(name for answer in answers for name in answer.missing)
    return cannot_judge(missing) if missing else allow()
