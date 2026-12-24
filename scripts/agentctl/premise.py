"""Question-provenance model: a pure structural closure check over raised questions.

Substantive plan construction raises questions ("is X true?", "should we do Y?").
An unanswered question left implicit is a free premise smuggled into the plan —
validate_questions is the type-check that catches it, in the same DFS-free,
per-item closure form as ledger.validate_ledger (mirrored deliberately: same
tolerant dict round-trip, same per-disposition required-field table, same
disposition-gated Candidate cross-check). Unlike ledger.py this module has no
graph/cycle structure to check — a Question's only edge is its `target`, which
points OUT at the plan/stage it was raised against, not at another Question — so
there is no DFS pass here, only per-question field and cross-reference checks.

Vocabulary: a Question's `target` names an activity-ontology element via
ELEMENT_NAMES, imported from text_shape.py rather than restated here or pulled
from plan.py. plan.py's TOML/tomllib/state.py machinery is heavier than this
module needs (premise.py is pure: no filesystem, subprocess, or network access),
and ledger.py's precedent is to stay dependency-free of the plan/session
machinery — so ELEMENT_NAMES was LIFTED out of plan.py into text_shape.py (its
value is unchanged) as the single shared home, and both plan.py and this module
import it from there. This satisfies "reuse plan._ELEMENT_NAMES (or a vocabulary
lifted out of it)" via the lift branch.

Fail-closed asymmetry vs validate_ledger: validate_ledger treats an EMPTY claim
bag as itself a blocker (a ledger with nothing to gate on would vacuously close).
validate_questions does NOT — a plan stage that raised no questions is not
thereby suspect; the empty bag is the normal case for a stage that didn't need to
ask anything, not a smuggled free variable. What must never be empty is a
question's disposition once raised (rule 4: 'open' always blocks) — the
per-question closure is enforced, not the existence of questions at all.

Per-stage binding (F6): a disposed Question that targets `stage:<n>.<element>`
carries `disposed_at_key`, a digest of stage n's OWN current definition, supplied
by the caller as `stage_keys[n]` (opaque to this module — whatever the caller
hashes, e.g. a sha256 of the stage's TOML fields). A question is invalidated only
when the value at ITS OWN bound stage's key changes, never by an edit to any
other stage — the whole-plan-sha design this replaces would invalidate every
question on any unrelated stage edit. `plan.goal` / `plan.done_criterion`
targets get the same binding via `meta_keys`, the caller-supplied plan-level
twin of `stage_keys` (#123).

Order coverage (validate_order_elements) is the second bag this module holds: the
elements of the ORDER the plan answers, each covered by a stage or cut with a
reason. Same per-item closure form, opposite empty-set rule — an empty question bag
is an honest silence, an empty order bag is 'nobody looked' (argued at
validate_order_elements).

Pure module: no filesystem, subprocess, or network access.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .text_shape import ELEMENT_NAMES, INTERFACE_ELEMENT
from .text_shape import PLACEHOLDER_SET as _PLACEHOLDER_SET
from .text_shape import WHOLE_STAGE_ELEMENT
from .text_shape import normalize_string as _normalize_string

VALID_DISPOSITIONS = frozenset({"open", "researched", "escalated", "assumed", "retired"})

# Dispositions that bind to a specific stage definition (F6) — 'open' has nothing
# to bind yet, 'retired' has deliberately walked away from the target.
_KEY_BOUND_DISPOSITIONS = frozenset({"researched", "escalated", "assumed"})

TARGET_RE = re.compile(r"^stage:(\d+)\.([a-z_]+)$")

# --- typed escapes from the mandatory enumeration cross-check ------------------
# Retired with the enumerator: kept so recorded escapes still load. The text below
# describes the route as it ran.
# The cross-check used to discharge itself fail-open: the flag flipped because the
# pass RAN, whatever it returned. A runner failure now blocks approve until one of
# these is recorded — typed rather than left to the free-text `note`, for the same
# reason delivery.DELIVERY_ESCAPE_REASONS is typed: 'advisor_timeout x N' is a work
# item (raise the bound, fix the runner), N notes are an archive nobody reads.
ESCAPE_ADVISOR_UNAVAILABLE = "advisor_unavailable"
ESCAPE_ADVISOR_TIMEOUT = "advisor_timeout"
ESCAPE_ADVISOR_ERROR = "advisor_error"
# A quota/session-limit refusal is its own reason, not folded into advisor_error:
# it names a resource ceiling the operator can raise or wait out, while
# advisor_error is everything else (a genuinely broken runner). Collapsing the
# two hid a fleet-wide judge outage behind a generic error label with no
# work-item signal to raise the bound.
ESCAPE_ADVISOR_QUOTA = "advisor_quota"
# Our own inability to hand the judge subprocess a credential — distinct from the
# quota reason, which classifies the SERVICE's refusal. They have different
# operators and different fixes ("wait or raise the ceiling" vs "the isolation
# seam could not read a local token"), and collapsing them would hide the one
# failure mode the seam can itself cause behind the one it cannot. It is not
# hypothetical: isolation replaces CLAUDE_CONFIG_DIR, the client resolves auth at
# that root, and for two stages that made every isolated judge answer nothing at
# all while a fail-open advisor reported success.
ESCAPE_ADVISOR_CREDENTIAL = "advisor_credential"
# The plan's content exceeded the OS argv limit (E2BIG) when the worker tried to launch
# the judge subprocess with the prompt text in argv. Distinct from advisor_error so that
# a fleet-wide rise in this bucket is a split-the-plan work item, not a runner-health
# alarm — the two have different operators and different fixes.
ESCAPE_ADVISOR_OVERSIZE = "advisor_oversize"
ESCAPE_MANUAL_ENUMERATION_DONE = "manual_enumeration_done"
ESCAPE_ENUMERATION_NOT_LANDED = "enumeration_not_landed"

# The six INFRASTRUCTURE reasons — the pass landed and its runner broke, nobody
# did the work by hand. Named as its own tuple (rather than left implicit as
# "ENUMERATION_RUNNER_FAILURE_REASONS minus manual") so a caller that needs the
# infra/work-was-done distinction — plugins_premise._tally's runner_failure bucket —
# reads it off the closed set instead of re-deriving it with a second condition that
# a new reason could silently fall through.
ENUMERATION_INFRA_FAILURE_REASONS = (
    ESCAPE_ADVISOR_UNAVAILABLE,
    ESCAPE_ADVISOR_TIMEOUT,
    ESCAPE_ADVISOR_ERROR,
    ESCAPE_ADVISOR_QUOTA,
    ESCAPE_ADVISOR_CREDENTIAL,
    ESCAPE_ADVISOR_OVERSIZE,
)

# Admissible only against a run that actually FAILED (enumerated_runner_ok is False).
# advisor_unavailable is in the set but is never the reason the blocker pre-selects:
# it names the injected-stub / advisor-absent path, which a live session reaches as
# advisor_error, and only a caller who KNOWS the advisor was not there should choose
# it. classify_runner_failure therefore returns one of the other five only.
ENUMERATION_RUNNER_FAILURE_REASONS = ENUMERATION_INFRA_FAILURE_REASONS + (
    ESCAPE_MANUAL_ENUMERATION_DONE,
)

ESCAPE_ENUMERATE_ROUNDS_EXHAUSTED = "enumerate_rounds_exhausted"

ENUMERATION_ESCAPE_REASONS = ENUMERATION_RUNNER_FAILURE_REASONS + (
    ESCAPE_ENUMERATION_NOT_LANDED,
    ESCAPE_ENUMERATE_ROUNDS_EXHAUSTED,
)


def parse_target(target: str) -> tuple[str, int | None, str | None] | None:
    """Parse a Question.target address. Returns (kind, stage_index, element) where
    kind is 'goal' | 'done_criterion' | 'stage', or None if the target does not
    parse as a legal address (unknown literal, malformed stage form, or an
    element outside ELEMENT_NAMES)."""
    if target == "plan.goal":
        return ("goal", None, None)
    if target == "plan.done_criterion":
        return ("done_criterion", None, None)
    m = TARGET_RE.match(target or "")
    if not m:
        return None
    element = m.group(2)
    if element not in ELEMENT_NAMES:
        return None
    return ("stage", int(m.group(1)), element)


@dataclass
class Question:
    id: str
    target: str
    question: str
    own_research: str = ""
    disposition: str = "open"
    answer: str = ""
    source: str = ""
    derivation: str = ""
    basis: str = ""
    risk: str = ""
    reason: str = ""
    disposed_at_key: str = ""
    # The control this question's answer could flip, named at raise time and
    # resolved against the plan THERE. Empty for every question minted before the
    # naming was required — those still discharge the gate; see validate_questions.
    control: str = ""
    # Set by invalidate_stale_dispositions when the stage field this question was
    # disposed against has changed since disposal. Surfaces in question-list output
    # so the mismatch is visible without waiting for the approve gate. Cleared when
    # the key is again valid (e.g. the edit was reverted on a later replan).
    stale_note: str = ""
    # The question's kind, "" for a plain one. A kind names a question the engine itself
    # words and reads (see gates.QUESTION_KIND_BINDING_CONDITIONS); a record saved before
    # kinds existed loads as a plain question.
    kind: str = ""


def questions_from_dicts(raw: list[dict]) -> list[Question]:
    return [
        Question(**{
            "id": d["id"],
            "target": d["target"],
            "question": d.get("question", ""),
            "own_research": d.get("own_research", ""),
            "disposition": d.get("disposition", "open"),
            "answer": d.get("answer", ""),
            "source": d.get("source", ""),
            "derivation": d.get("derivation", ""),
            "basis": d.get("basis", ""),
            "risk": d.get("risk", ""),
            "reason": d.get("reason", ""),
            "disposed_at_key": d.get("disposed_at_key", ""),
            "control": d.get("control", ""),
            "stale_note": d.get("stale_note", ""),
            "kind": d.get("kind", ""),
        })
        for d in raw
    ]


def questions_to_dicts(questions: list[Question]) -> list[dict]:
    return [
        {
            "id": q.id,
            "target": q.target,
            "question": q.question,
            "own_research": q.own_research,
            "disposition": q.disposition,
            "answer": q.answer,
            "source": q.source,
            "derivation": q.derivation,
            "basis": q.basis,
            "risk": q.risk,
            "reason": q.reason,
            "disposed_at_key": q.disposed_at_key,
            "control": q.control,
            "stale_note": q.stale_note,
            "kind": q.kind,
        }
        for q in questions
    ]


# Per-disposition required free-text fields (rules 5-9), reused for the
# anti-template placeholder check (rule 10).
_REQUIRED_FIELDS = {
    "escalated": ("own_research", "answer"),
    "researched": ("own_research", "answer", "source", "derivation"),
    "assumed": ("own_research", "basis", "risk"),
    "retired": ("reason",),
}


def _accepted_keys(element_keys: dict[str, str], element: str) -> tuple[str, ...]:
    """The stamps rule 12 lets stand for a question on `element`: that element's own
    current key, and the whole stage's.

    The whole-stage key is not a hole to be tightened later. It is the only thing a stamp
    written before the map carried per-element entries can match, and there is no
    migration that could rewrite those stamps — a stamp is a digest of a plan version that
    may no longer exist anywhere. Dropping it would flip every question disposed by an
    older engine to a staleness blocker in one step."""
    accepted = (element_keys.get(element), element_keys.get(WHOLE_STAGE_ELEMENT))
    return tuple(k for k in accepted if k is not None)


ORDER_BINDING_PREFIX = "iface:"


def order_binding_key(element_keys: dict[str, str]) -> str:
    """The stamp an order element 'covered' by this stage carries: the stage's interface
    token, which moves with what a consumer of the stage relies on (title, result image,
    criterion, output artifacts) and not with how the stage is carried out. "" when the
    key map has no interface entry -- a caller that built it from `stage_element_keys`
    alone -- in which case nothing is stamped and the coverage check is skipped."""
    token = element_keys.get(INTERFACE_ELEMENT)
    return ORDER_BINDING_PREFIX + token if token else ""


def _accepted_order_keys(element_keys: dict[str, str]) -> tuple[str, ...]:
    """The stamps that let an order element's coverage stand: the stage's current binding
    key, the whole-stage key, and the empty string.

    The whole-stage key is the legacy stamp (what `content_digest` held before the binding
    moved to the interface), so a coverage recorded by an older engine still discharges
    until its stage's whole definition moves -- the same bounded residual as in
    `_accepted_keys`: the stamp is a digest of a plan version that may no longer exist,
    so it cannot be migrated. Order bindings recorded before the stamp existed carry ""."""
    return (*(k for k in (order_binding_key(element_keys),
                          element_keys.get(WHOLE_STAGE_ELEMENT)) if k), "")


def _accepted_plan_keys(meta_keys: dict[str, str], element: str) -> tuple[str, ...]:
    """The stamps rule 12 lets stand for a question on `plan.<element>`: that
    element's own current key, and the empty string — the legacy sentinel every
    plan.goal / plan.done_criterion question disposed before this key existed
    carries (disposed_at_key was unconditionally "" for these kinds; see
    cli._bound_stage_key). Dropping the legacy branch would flip every
    already-disposed plan-level question to a staleness blocker in one step —
    the same hazard `_accepted_keys`' WHOLE_STAGE_ELEMENT fallback avoids for
    stages."""
    return (meta_keys.get(element), "")


def validate_questions(
    questions: list[Question],
    *,
    stage_keys: dict[int, dict[str, str]],
    meta_keys: dict[str, str] | None = None,
) -> list[str]:
    """Pure: a question bag + the caller's {stage_index: {element: current_key}} map ->
    blockers (empty iff every raised question is closed). An empty question bag
    is NOT itself a blocker (see module docstring) — only an individual raised,
    undisposed, or malformed question is.

    `stage_keys` is opaque to this module: the caller decides what "current key"
    means for a stage's element (typically a digest of the fields that constitute it) and
    this module only compares a disposed question's stamped `disposed_at_key` against the
    keys the caller supplies. Passing an empty `stage_keys` dict skips BOTH the
    dangling-target check (rule 2) and the key-mismatch check (rule 12) — the caller who
    cannot yet compute keys (e.g. before a plan exists) gets a validator that checks
    disposition-shape only, not binding.

    An inner map is expected to carry both the key of each element and, under the reserved
    WHOLE_STAGE_ELEMENT entry, one for the whole stage; rule 12 accepts EITHER. A missing
    entry of either kind is not an error but it is not a discharge either: an unmatched
    stamp blocks, so the failure direction of an incomplete map is re-confirmation, never
    a silently unchecked question.

    `meta_keys` is the plan-level twin of `stage_keys` — `{'goal': <key>, 'done_criterion':
    <key>}` — checked by rule 12 for a `plan.goal` / `plan.done_criterion` target the same
    way `stage_keys` is checked for a `stage:<n>.<element>` one. Omitted or empty, it skips
    the plan-level half of rule 12 exactly as an empty `stage_keys` skips the stage half —
    the caller who cannot yet compute it (no plan submitted) gets disposition-shape checks
    only, not binding.

    A Question's `control` is deliberately NOT checked here. Naming the control a
    question bears on is enforced at the WRITE seam (cli.cmd_question_raise), because
    every question persisted in a live session before the requirement existed carries
    none — a gate demanding one would convert each of them into a blocker, which is the
    opposite of what the requirement is for.
    """
    blockers: list[str] = []

    for q in questions:
        parsed = parse_target(q.target)
        if parsed is None:
            if q.disposition != "retired":
                blockers.append(f"question {q.id!r} has an unparseable target {q.target!r}")
                continue
            # 'retired' has deliberately walked away from the target (see the
            # _KEY_BOUND_DISPOSITIONS comment), same as the dangling-stage branch
            # below — an unparseable target must not itself keep blocking a question
            # that has already been retired. Fall through to the reason-required
            # check with no stage-scoped kind, so the stage-bound rules further down
            # short-circuit on `kind == "stage"` being false.
            kind, stage_index, element = None, None, None
        else:
            kind, stage_index, element = parsed

        if (
            kind == "stage"
            and stage_keys
            and stage_index not in stage_keys
            and q.disposition != "retired"
        ):
            # 'retired' has deliberately walked away from the target (see the
            # _KEY_BOUND_DISPOSITIONS comment): a dangling edge is the expected
            # end-state of retiring a question whose stage was dropped, and it must
            # not itself keep blocking — retire IS the route out of this blocker.
            # A retired question still falls through to the reason-required check.
            blockers.append(
                f"question {q.id!r} is bound to stage {stage_index}, which the current "
                f"plan does not contain (dangling edge) — retire it with a reason or "
                f"rebind it to a stage that exists"
            )
            continue

        if q.disposition not in VALID_DISPOSITIONS:
            blockers.append(f"question {q.id!r} has unknown disposition {q.disposition!r}")
            continue

        if q.disposition == "open":
            blockers.append(f"question {q.id!r} is open (undispositioned)")
            continue

        required = _REQUIRED_FIELDS[q.disposition]
        for f in required:
            value = getattr(q, f)
            if not value:
                note = (
                    " (own research must precede escalation to the user)"
                    if q.disposition == "escalated" and f == "own_research"
                    else ""
                )
                blockers.append(f"{q.disposition} question {q.id!r} has no {f}{note}")
            elif _normalize_string(value) in _PLACEHOLDER_SET:
                blockers.append(f"question {q.id!r} field {f!r} is a placeholder value {value!r}")

        if q.derivation:
            if q.answer and _normalize_string(q.derivation) == _normalize_string(q.answer):
                blockers.append(
                    f"question {q.id!r} derivation echoes its answer instead of "
                    "explaining the inference"
                )
            if q.source and _normalize_string(q.derivation) == _normalize_string(q.source):
                blockers.append(
                    f"question {q.id!r} derivation echoes its source instead of "
                    "explaining the inference"
                )

        if (
            kind == "stage"
            and q.disposition in _KEY_BOUND_DISPOSITIONS
            and stage_keys
            and stage_index in stage_keys
            and q.disposed_at_key not in _accepted_keys(stage_keys[stage_index], element)
        ):
            blockers.append(
                f"question {q.id!r} is bound to stage {stage_index}'s {element}, which "
                "changed since this question was disposed — re-confirm it against the "
                "current stage or leave it open for re-disposition"
            )

        if (
            kind in ("goal", "done_criterion")
            and q.disposition in _KEY_BOUND_DISPOSITIONS
            and meta_keys
            and q.disposed_at_key not in _accepted_plan_keys(meta_keys, kind)
        ):
            blockers.append(
                f"question {q.id!r} is bound to plan.{kind}, which changed since this "
                "question was disposed — re-confirm it against the current plan or "
                "leave it open for re-disposition"
            )

    return blockers


VALID_ORDER_DISPOSITIONS = frozenset({"raised", "covered", "cut"})

_ORDER_DISPOSE_HINT = (
    "`agentctl order-dispose --id <id> --as covered --stage <n> | "
    "--as cut --reason <text>`"
)

ORDER_BAG_EMPTY = (
    "no element of the order is recorded, so nothing says the plan covers the order "
    "it answers — enumerate the order's elements with `agentctl order-raise --id <id> "
    f"--element <text>`, then dispose each with {_ORDER_DISPOSE_HINT}"
)


@dataclass
class OrderElement:
    """One element of the ORDER the plan answers — the user's ask, decomposed before
    the plan exists. Its `disposition` says what the plan does with it: 'covered' by
    a named stage, or 'cut' with a reason. 'raised' is the undispositioned state and
    always blocks.

    `content_digest` and `stale_note` mirror the Question binding mechanism (#123):
    when an element is marked 'covered', `content_digest` stamps the covering
    stage's key at that moment (`cli._bound_order_stage_key`), and a later replan
    that changes the covering stage's content flags `stale_note` — the same
    "cited field changed under a live disposition" hazard, on the order-coverage
    axis instead of the question-disposition axis."""
    id: str
    element: str
    disposition: str = "raised"
    stage: int | None = None
    reason: str = ""
    content_digest: str = ""
    stale_note: str = ""


def order_elements_from_dicts(raw: list[dict]) -> list[OrderElement]:
    return [
        OrderElement(
            id=d["id"],
            element=d.get("element", ""),
            disposition=d.get("disposition", "raised"),
            stage=d.get("stage"),
            reason=d.get("reason", ""),
            content_digest=d.get("content_digest", ""),
            stale_note=d.get("stale_note", ""),
        )
        for d in raw
    ]


def order_elements_to_dicts(elements: list[OrderElement]) -> list[dict]:
    return [
        {
            "id": e.id,
            "element": e.element,
            "disposition": e.disposition,
            "stage": e.stage,
            "reason": e.reason,
            "content_digest": e.content_digest,
            "stale_note": e.stale_note,
        }
        for e in elements
    ]


def validate_order_elements(
    elements: list[OrderElement],
    *,
    stage_indices: set[int],
    plan_present: bool,
    stage_keys: dict[int, dict[str, str]] | None = None,
) -> list[str]:
    """Pure: an order bag + the current plan's stage indices -> blockers (empty iff
    every element of the order is covered by a stage that exists or cut with a
    reason).

    Fail-closed on the EMPTY bag, the OPPOSITE of validate_questions: a stage that
    asked nothing is not thereby suspect, so an empty question bag is an honest
    silence — but every task HAS an order, so an empty order bag is not 'nothing to
    say', it is 'nobody looked'. The blocker only fires once a plan exists
    (`plan_present`): before submit-plan there is no plan to check coverage of, and a
    blocker with nothing to answer it would fire from the session's first command.

    `stage_indices` is skipped when empty (no plan submitted yet), exactly as
    validate_questions skips its binding checks for the same case.

    `stage_keys`, when given, additionally blocks a 'covered' element whose
    `content_digest` no longer matches its covering stage's current key (#123) —
    the same staleness check `validate_questions` runs for a stage-bound question,
    applied to order coverage.
    """
    blockers: list[str] = []

    if plan_present and not elements:
        blockers.append(ORDER_BAG_EMPTY)

    for e in elements:
        if e.disposition not in VALID_ORDER_DISPOSITIONS:
            blockers.append(
                f"order element {e.id!r} has unknown disposition {e.disposition!r}"
            )
            continue

        if e.disposition == "raised":
            blockers.append(
                f"order element {e.id!r} is raised (undispositioned) — dispose it "
                f"with {_ORDER_DISPOSE_HINT}"
            )
            continue

        if e.disposition == "covered":
            if e.stage is None:
                blockers.append(f"covered order element {e.id!r} names no stage")
            elif stage_indices and e.stage not in stage_indices:
                blockers.append(
                    f"order element {e.id!r} is covered by stage {e.stage}, which the "
                    f"current plan does not contain (dangling edge) — point it at a "
                    f"stage that exists or cut it with a reason"
                )
            elif (
                stage_keys
                and e.stage in stage_keys
                and e.content_digest not in _accepted_order_keys(stage_keys[e.stage])
            ):
                blockers.append(
                    f"order element {e.id!r} is covered by stage {e.stage}, which "
                    "changed since coverage was recorded — re-confirm the coverage "
                    "or cut it with a reason"
                )
            continue

        if e.disposition == "cut":
            if not e.reason:
                blockers.append(f"cut order element {e.id!r} has no reason")
            elif _normalize_string(e.reason) in _PLACEHOLDER_SET:
                blockers.append(
                    f"order element {e.id!r} field 'reason' is a placeholder value {e.reason!r}"
                )

    return blockers


def _collapse_whitespace(text: str) -> str:
    return " ".join(text.split())


def render_coverage_block(
    elements: list[OrderElement],
    stage_count: int,
    accepted_risks: "list[tuple[str, str, str, str, str, str, bool]] | None" = None,
    locale: str = "en",
) -> str:
    """The scope-coverage block: the plan's size and what it does with each element
    of the order, plus (schema 28) every LIVE risk acceptance discharging a `revise`
    concern. Deterministic (covered lines in stage order, cut lines in id order,
    accepted-risk lines in (scope, concern_id) order; no timestamps) because it is a
    GATE input — the essence presented to the user must contain it verbatim, so a
    second hand-written rendering would drift against the check. This is the single
    generator; nothing else composes the text.

    `accepted_risks` is `(scope, concern_id, concern_text, basis, risk, author,
    superseded)` septuples, already narrowed to the live (non-stale) ones by the
    caller — plugins_premise.coverage_block, via gates._risk_acceptance_stale — so
    this function itself never judges staleness; it only renders what it is handed,
    same division of labour as `elements` above. `superseded` (gates.
    _risk_acceptance_superseded) marks an acceptance whose concern id survived a
    plan edit but whose text at that id changed underneath it — kept in the
    rendering rather than dropped, so a customer scanning the essence sees it did
    NOT silently keep discharging. The three free-text fields are collapsed to
    single-line form (internal whitespace collapsed to single spaces) since the
    block is checked line-wise for containment in the presented essence.
    """
    covered = sorted(
        (e for e in elements if e.disposition == "covered"),
        key=lambda e: (e.stage if e.stage is not None else -1, e.id),
    )
    cut = sorted((e for e in elements if e.disposition == "cut"), key=lambda e: e.id)
    accepted = sorted(accepted_risks or [], key=lambda t: (t[0], t[1]))

    # `locale` selects the label vocabulary only (state.PRESENTATION_LOCALES;
    # unknown values collapse to "en", en byte-identical to the pre-locale
    # output): element texts, reasons, scopes, concern ids and stage indexes
    # are machine tokens and never vary by locale.
    from .state import resolve_locale
    labels = {
        "en": {"scope": "[scope] plan has {n} stage(s); order: {m} element(s) "
                        "— {c} covered, {k} cut",
               "covered": "- covered: {e} -> stage {s}",
               "cut": "- cut: {e} — {r}",
               "risk": "- accepted risk: scope {scope!r} concern {cid!r} ({ct!r}) "
                       "— accepted by {a}: basis {b!r}, risk {rk!r}"},
        "ru": {"scope": "[scope] план из {n} шаг(ов); заказ: {m} элемент(ов) "
                        "— {c} покрыто, {k} срезано",
               "covered": "- покрыто: {e} -> шаг {s}",
               "cut": "- срезано: {e} — {r}",
               "risk": "- принятый риск: область {scope!r} замечание {cid!r} ({ct!r}) "
                       "— принято {a}: основание {b!r}, риск {rk!r}"},
    }[resolve_locale(locale)]
    lines = [labels["scope"].format(n=stage_count, m=len(elements),
                                    c=len(covered), k=len(cut))]
    lines += [labels["covered"].format(e=e.element, s=e.stage) for e in covered]
    lines += [labels["cut"].format(e=e.element, r=e.reason) for e in cut]
    lines += [
        labels["risk"].format(scope=scope, cid=concern_id, ct=_collapse_whitespace(concern_text),
                              a=author, b=_collapse_whitespace(basis), rk=_collapse_whitespace(risk))
        + (" — SUPERSEDED: concern text changed at this id, no longer discharges"
           if superseded else "")
        for scope, concern_id, concern_text, basis, risk, author, superseded in accepted
    ]
    return "\n".join(lines)


VALID_CANDIDATE_DISPOSITIONS = frozenset({"raised", "recorded", "dismissed"})

# The reason the ENGINE records when it dismisses an enumeration candidate itself: the
# candidate is addressed to a stage the plan does not contain, so no control of this
# plan could turn on its answer. One fixed token, for the same reason the enumeration
# escapes are typed — 'immaterial x N' is a work item, N hand-written sentences are an
# archive nobody reads.
CANDIDATE_IMMATERIAL = "immaterial: addressed to no control this plan contains"

# A LABEL, not a disposition value: a pair a narrowed pass parsed as addressed to a
# stage OUTSIDE the parts it read is never written into bag['candidates'] at all (the
# pass never read that stage, so it has no standing to disposition it) — it is listed
# under this label in the Directive's data.out_of_scope instead, re-evaluated fresh on
# every pass rather than carried. Never appears in VALID_CANDIDATE_DISPOSITIONS.
CANDIDATE_OUT_OF_EDIT_SCOPE = "out of edit scope: addressed to a stage this pass did not read"

CANDIDATE_UNMOVED_ELEMENT = (
    "out of edit scope: addressed to a stage element that did not change since the last pass")

_STATEMENT_TARGET_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*")


def dismissal_hash(statement: str) -> str:
    """A candidate statement's content identity, for carrying a coordinator's
    dismissal across the id churn a re-enumeration pass produces (a new part/index
    suffix, a fold via a different id than the one the coordinator actually
    dismissed). Strips the leading `[target] ` address, casefolds and collapses
    whitespace, then sha256s the rest.

    Deliberately TEXT IDENTITY ONLY — never a paraphrase/semantic match. Two
    differently-worded questions about the same control get two hashes and neither
    carries the other's dismissal; that is the safe direction (a coordinator who
    dismissed one wording has not thereby dismissed a different one), matching this
    repo's standing rule against regex/hash tricks standing in for meaning.

    The address is stripped for HASHING only — it does not follow that the same
    text re-addressed to a DIFFERENT target is safe to auto-dismiss. A silent
    carry (see `dismissed_hash_lookup`) additionally requires the recorded
    TARGET to match; a same-hash record under any other target — or a legacy,
    pre-target record whose own target was never captured — surfaces only as a
    hint (`dismissal_hint_note`), because this hash alone cannot tell "the same
    question, re-addressed" from "an unrelated stage that happens to provoke
    identical wording". Binding a dismissal to the plan ELEMENT a question
    actually concerns, rather than to a target string plus this text hash, is a
    planned follow-up, not this one."""
    text = _STATEMENT_TARGET_PREFIX_RE.sub("", statement or "", count=1)
    normalized = " ".join(text.casefold().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def dismissed_hash_records(dismissed_hashes: dict | None, content_hash: str) -> list[dict]:
    """Tolerant reader for `bag['dismissed_hashes'][content_hash]`: normalizes it
    to a list of `{reason, from_id, target}` records regardless of whether it
    predates per-target tracking (a bare `{reason, from_id}` dict, its `target`
    absent — read as unknown) or postdates it (a list of such records, one per
    target a coordinator has dismissed this exact text against)."""
    raw = (dismissed_hashes or {}).get(content_hash)
    if raw is None:
        return []
    return raw if isinstance(raw, list) else [raw]


def dismissed_hash_lookup(
    dismissed_hashes: dict | None, content_hash: str, target: str,
) -> tuple[dict | None, dict | None]:
    """`(silent_carry, hint)` for one candidate's content hash + target — at most
    one is non-None. A record whose own `target` exactly matches `target` is the
    silent carry (the binding rule: same text AND same target address); any other
    same-hash record, including a legacy target-less one, is a hint only.
    Deterministic tie-break among several other-target records: the
    earliest-appended one that names a target, else the earliest one."""
    records = dismissed_hash_records(dismissed_hashes, content_hash)
    for record in records:
        if record.get("target") == target:
            return record, None
    if not records:
        return None, None
    return None, next((r for r in records if r.get("target")), records[0])


def dismissal_hint_note(hint: dict) -> str:
    """The `reason` text stamped on a candidate that stays OPEN because its content
    hash matches an earlier coordinator dismissal recorded under a DIFFERENT
    target (or an unknown one, from a legacy record) — see `dismissed_hash_lookup`.
    Only a pointer for the coordinator to weigh; a same-hash match under another
    target is not proof of a carryable dismissal."""
    target = hint.get("target") or "an unknown target"
    return f"similar to dismissed {hint.get('from_id', '')} for {target}: {hint.get('reason', '')}"


def record_dismissed_hash(
    dismissed_hashes: dict, content_hash: str, *, reason: str, from_id: str, target: str,
) -> None:
    """Write a genuine coordinator dismissal into `bag['dismissed_hashes']`, in
    place. A fresh dismissal for the SAME (hash, target) pair supersedes any prior
    record there — the latest ruling is the one worth carrying."""
    records = [r for r in dismissed_hash_records(dismissed_hashes, content_hash)
               if r.get("target") != target]
    records.append({"reason": reason, "from_id": from_id, "target": target})
    dismissed_hashes[content_hash] = records


def forget_dismissed_hash(dismissed_hashes: dict, content_hash: str, target: str) -> None:
    """Remove the `(content_hash, target)` record from `bag['dismissed_hashes']`,
    used when a dismissal is overturned — disposed as something other than
    'dismissed', or reopened via the retired `question-enumerate --reopen-dismissed` — so it
    stops silently carrying forward a ruling that no longer holds. A legacy
    target-less record is dropped outright along with it: it cannot be attributed
    to one target with any confidence, so keeping it around once ANY dismissal for
    this hash is overturned serves no one."""
    if content_hash not in (dismissed_hashes or {}):
        return
    remaining = [r for r in dismissed_hash_records(dismissed_hashes, content_hash)
                 if r.get("target") not in (target, None)]
    if remaining:
        dismissed_hashes[content_hash] = remaining
    else:
        del dismissed_hashes[content_hash]


@dataclass
class QuestionCandidate:
    id: str
    statement: str
    disposition: str = "raised"
    reason: str = ""
    question: str = ""
    target: str = ""


def question_candidates_from_dicts(raw: list[dict]) -> list[QuestionCandidate]:
    return [
        QuestionCandidate(
            id=d["id"],
            statement=d.get("statement", ""),
            disposition=d.get("disposition", "raised"),
            reason=d.get("reason", ""),
            question=d.get("question", ""),
            target=d.get("target", ""),
        )
        for d in raw
    ]


def question_candidates_to_dicts(candidates: list[QuestionCandidate]) -> list[dict]:
    return [
        {
            "id": c.id,
            "statement": c.statement,
            "disposition": c.disposition,
            "reason": c.reason,
            "question": c.question,
            "target": c.target,
        }
        for c in candidates
    ]


def validate_question_candidates(
    candidates: list[QuestionCandidate], questions: list[Question]
) -> list[str]:
    """Pure: a candidate bag (`qrev-` rows raised by review acts' customer questions,
    or legacy `qenum-` rows of an enumeration cross-check pass) + the question bag
    it references -> blockers (empty iff every candidate is dispositioned). Mirrors ledger.validate_candidates' FORM — a bare 'raised'
    candidate always blocks, 'dismissed' needs a reason, 'recorded' needs a
    pointer that resolves — but does not import ledger.Candidate: its `claim`
    field names the wrong referent for a question-enumeration candidate.
    """
    blockers: list[str] = []
    by_id = {q.id: q for q in questions}

    for cand in candidates:
        if cand.disposition not in VALID_CANDIDATE_DISPOSITIONS:
            blockers.append(
                f"question candidate {cand.id!r} has unknown disposition {cand.disposition!r}"
            )
        elif cand.disposition == "raised":
            blockers.append(f"undispositioned enumeration candidate {cand.id!r}")
        elif cand.disposition == "dismissed":
            if not cand.reason:
                blockers.append(f"dismissed question candidate {cand.id!r} has no reason")
        elif cand.disposition == "recorded":
            if not cand.question:
                blockers.append(f"recorded question candidate {cand.id!r} has no linked question")
                continue
            if cand.question not in by_id:
                blockers.append(
                    f"recorded question candidate {cand.id!r} points at unknown "
                    f"question {cand.question!r} (dangling edge)"
                )

    return blockers


# The note stamped on a question whose dispose binding has gone stale — a typed
# constant so a later `question-list` parser can identify these reliably rather
# than pattern-matching free text.
STALE_DISPOSITION_NOTE = "stale disposition: cited stage field changed on replan"


def invalidate_stale_dispositions(
    bag: dict,
    stage_keys: dict[int, dict[str, str]],
    meta_keys: dict[str, str] | None = None,
) -> bool:
    """Walk all key-bound-disposed questions; for each whose disposed_at_key no
    longer matches the current stage-element key (or, for a `plan.goal` /
    `plan.done_criterion` target, the current `meta_keys` entry — #123), stamp
    stale_note so the mismatch is visible in question-list output on the next
    replan. The disposition itself is preserved — re-opening would lose the audit
    trail. Clears stale_note when the key is again valid (e.g. the edit was
    reverted on a later replan). Returns True if any question was annotated or
    un-annotated.

    Pure: no filesystem, subprocess or network access.
    """
    questions = questions_from_dicts(bag.get("questions", []))
    changed = False
    for q in questions:
        if q.disposition not in _KEY_BOUND_DISPOSITIONS:
            continue
        parsed = parse_target(q.target)
        if parsed is None:
            continue
        kind = parsed[0]
        if kind == "stage":
            _, stage_index, element = parsed
            if not stage_keys or stage_index not in stage_keys:
                continue  # dangling target: validate_questions handles it separately
            accepted = _accepted_keys(stage_keys[stage_index], element)
        elif kind in ("goal", "done_criterion"):
            if not meta_keys:
                continue
            accepted = _accepted_plan_keys(meta_keys, kind)
        else:
            continue
        note = "" if q.disposed_at_key in accepted else STALE_DISPOSITION_NOTE
        if q.stale_note != note:
            q.stale_note = note
            changed = True
    if changed:
        bag["questions"] = questions_to_dicts(questions)
    return changed


def invalidate_stale_order_dispositions(
    bag: dict, stage_keys: dict[int, dict[str, str]]
) -> bool:
    """Walk all 'covered' order elements; for each whose content_digest no longer
    matches its covering stage's current binding (`_accepted_order_keys`), stamp stale_note (#123) —
    the order-coverage twin of invalidate_stale_dispositions above. The disposition
    itself is preserved. Returns True if any element was annotated or un-annotated.

    Pure: no filesystem, subprocess or network access.
    """
    elements = order_elements_from_dicts(bag.get("order_elements", []))
    changed = False
    for e in elements:
        if e.disposition != "covered" or e.stage is None:
            continue
        if not stage_keys or e.stage not in stage_keys:
            continue  # dangling target: validate_order_elements handles it separately
        note = ("" if e.content_digest in _accepted_order_keys(stage_keys[e.stage])
                else STALE_DISPOSITION_NOTE)
        if e.stale_note != note:
            e.stale_note = note
            changed = True
    if changed:
        bag["order_elements"] = order_elements_to_dicts(elements)
    return changed
