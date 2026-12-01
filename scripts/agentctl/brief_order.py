"""The order part of a spawn's brief, and the size line that decides when it is required.

A brief above the size line must carry the five parts of an order: the place the work
serves, what is missing there, the product, the acceptance checks and the binding
conditions. This module is pure: it judges size and parts from values the spawner reads
(the executed stage, the explicit `--declared-size` / `--size-flags`, the brief text) and
returns the verdict; the refusal itself is raised by `spawn-specialist.assemble_prompt`.

Size sources:

  1. the executed stage's own declaration (`--stage-index` naming a stage whose executor is
     `spawn:<kind>`), judged by `plan.stage_above_threshold`;
  2. the session's class for a spawn naming `--session` with a size declaration, on a session
     that has an agreed order (handed planning, R15): the class of the task it serves, never
     lowered by the declaration, which is judged by `classify.above_threshold`;
  3. explicit `--declared-size` / `--size-flags`, judged by `classify.above_threshold`.

Explicit inputs only RAISE the class inside a stage's own declaration or a session's; they
never lower it. Outside both they decide alone, and a spawn that declares nothing is small.
A spawn naming `--stage-index` is never decided by the second source, and an explicit
`--declared-size 0` with no flag is small work that never meets it.

The second source's brief is planning's own order (fixed text quoting R15) with the whole
agreed order as its material; `planning_order_lines` builds it from the order's records.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import classify, gates, plan, submission
from .state import WeightClass

PART_HEADINGS = (
    ("place", "Place:", "place"),
    ("missing", "What is missing:", "what is missing"),
    ("product", "Product:", "product"),
    ("checks", "Acceptance checks:", "acceptance checks"),
    ("conditions", "Binding conditions:", "binding conditions"),
)

_HEADING_RES = tuple(
    (key, re.compile(rf"^[ \t]*(?:#{{1,6}}[ \t]+)?(?:[-*][ \t]+)?\**{re.escape(heading)}\**[ \t]*(.*)$"))
    for key, heading, _name in PART_HEADINGS)

NONE_TEXT = "none"


@dataclass(frozen=True)
class SizeVerdict:
    """Whether the spawn is above the size line, and from which source: `stage` (the executed
    stage's declaration, raised or not by explicit inputs), `session` (the class of the session
    the spawn serves, raised or not by explicit inputs), `explicit` (explicit inputs alone) or
    `undeclared` (nothing declared: small)."""
    above: bool
    source: str


def size_flag_names() -> tuple[str, ...]:
    """The accepted `--size-flags` spellings, the ones `classify.above_threshold` reads."""
    return tuple(classify.SIZE_FLAGS)


def explicit_declared(declared_size: "int | None", size_flags) -> bool:
    return declared_size is not None or bool(size_flags)


def session_case_declared(declared_size: "int | None", size_flags) -> bool:
    """Whether the declaration is one the session source reads: a line count above 0 or any
    flag. An explicit 0 with no flag declares small work, whatever the session."""
    return bool(size_flags) or (declared_size or 0) > 0


def session_class_above(state) -> bool:
    """The class of the task a session serves, as `classify` recorded it at the session's
    `classify`: substantive. The signals behind it are not kept, so this reads the recorded
    class and nothing else."""
    return getattr(state, "weight_class", None) == WeightClass.SUBSTANTIVE.value


def resolve_size(*, stage, declared_size: "int | None", size_flags, thr,
                 session_above: "bool | None" = None) -> SizeVerdict:
    """The one size computation of a spawn. `stage` is the executed stage (None when the spawn
    does not execute one); `session_above` is the class of the session a stage-less spawn
    serves (None when the session source does not apply). Never reads a threshold of its own:
    the line is `thr`'s."""
    explicit = explicit_declared(declared_size, size_flags)
    raised = explicit and classify.above_threshold(declared_size, tuple(size_flags or ()), None, thr)
    if stage is not None:
        return SizeVerdict(plan.stage_above_threshold(stage, thr) or raised, "stage")
    if session_above is not None:
        return SizeVerdict(session_above or raised, "session")
    return SizeVerdict(raised, "explicit" if explicit else "undeclared")


def headed_sections(text: str) -> "dict[str, str]":
    """The five order parts a brief text states as headed sections ('Place:', 'What is
    missing:', 'Product:', 'Acceptance checks:', 'Binding conditions:'): each part's text is
    what follows its heading up to the next of the five headings. A heading may be a markdown
    heading, bullet or bold. A part stated twice reads as its last statement."""
    found: dict[str, list[str]] = {}
    current: "str | None" = None
    for line in (text or "").splitlines():
        for key, pattern in _HEADING_RES:
            m = pattern.match(line)
            if m:
                current = key
                found[key] = [m.group(1)]
                break
        else:
            if current is not None:
                found[current].append(line)
    return {key: "\n".join(lines).strip() for key, lines in found.items()}


def binding_condition_lines(stage, how_kept, decisions, inherited) -> list[str]:
    """Carry the current text of every named condition, or refuse the incomplete handoff."""
    rows = [row for row in gates.with_current_text(stage.binding_conditions, decisions)
            if row["text"].strip()]
    lines = [f"- {row['id']}: {row['text']}" for row in rows]
    seen = {row["id"] for row in rows}
    inherited_by_id = {row["id"]: row for row in inherited or ()}
    for held in how_kept:
        condition_id = held.condition
        if condition_id in seen:
            continue
        row = inherited_by_id.get(condition_id, {})
        text, _version = gates.current_condition_text(
            {"id": condition_id, "text": row.get("text") or ""}, decisions)
        if not text.strip():
            raise ValueError(f"inherited binding condition {condition_id!r} has no current text; "
                             "restore its text in the session carrying the condition before dispatch")
        lines.append(f"- {condition_id} (inherited): {text}")
        seen.add(condition_id)
    return lines


def order_parts(headed: "dict[str, str]", *, stage=None, condition_lines=()) -> "dict[str, str]":
    """The five parts of the brief. A new-form executed stage states place, product, acceptance
    checks and binding conditions itself (an explicitly empty condition list reads as `none`); a
    part the stage leaves blank or unstated, and always 'what is missing', comes from the headed
    sections of the brief text, so the refusal's way on (add the headed section) reaches it."""
    parts = {key: headed.get(key, "") for key, _h, _n in PART_HEADINGS}
    if stage is not None and stage.place is not None:
        stated = {
            "place": (stage.place or "").strip(),
            "product": (stage.subject.result or "").strip(),
            "checks": (stage.criterion.done_criterion or "").strip(),
            "conditions": "\n".join(condition_lines) if condition_lines
            else (NONE_TEXT if stage.binding_conditions_stated else ""),
        }
        parts.update({key: text for key, text in stated.items() if text})
    return parts


def order_part_violations(parts: "dict[str, str]") -> list[str]:
    """The names of the parts a brief above the line lacks: a part that is absent or blank. An
    explicit `none` is text and is accepted."""
    return [name for key, _heading, name in PART_HEADINGS if not parts.get(key, "").strip()]


def refusal_text(violations: list[str], verdict: SizeVerdict, *, stage_index: "int | None") -> str:
    """The refusal a brief above the line gets, naming the missing parts and the way on."""
    where = (f"the declaration of stage {stage_index}" if verdict.source == "stage"
             else "the explicit --declared-size / --size-flags")
    headings = ", ".join(f"'{h}'" for _k, h, _n in PART_HEADINGS)
    return (
        f"this brief is above the size line ({where}) and does not carry the order parts: "
        f"{', '.join(violations)}. Add each as a headed section ({headings}) to --constraints, "
        f"--context-dossier or --done-criterion; an explicit 'none' is accepted, an absent part is "
        f"not. If the work is small, say so with --declared-size 0 and no --size-flags; that "
        f"lowers only a spawn that executes no stage declaring a larger size."
    )


def order_section_lines(parts: "dict[str, str]") -> list[str]:
    """The brief section a stage-scoped spawn carries: the five parts as the stage states them."""
    lines = ["## The order this stage carries", ""]
    for key, heading, _name in PART_HEADINGS:
        lines += [heading, parts[key].strip(), ""]
    return lines


PLANNING_PLACE = (
    "planning, in answer to this session's agreed order. R15: understanding an order and "
    "planning are \"work of the same kind as any other the agent takes\", and \"when either of "
    "the two is handed to an executor, it is handed as an order like any stage (R8)\"."
)
PLANNING_MISSING = (
    "the plan for the agreed order handed below as material: the order is agreed, and nothing "
    "yet says in which stages it is done, at what estimate and with which resources."
)
PLANNING_PRODUCT = (
    "the plan with its sub-plans, estimates and resources (R15: \"the plan with its sub-plans, "
    "estimates and resources\")."
)
PLANNING_CHECKS = (
    "the customer's approval of the plan as the direct check and its review as a mediated one "
    "(R15: \"the customer's agreement or approval as the direct check, the review as a "
    "mediated one\")."
)


def handed_order_problems(docs) -> list[str]:
    """Every way the agreed order(s) in `docs` (the draft agreed and, when the executor side was
    revised, the revision's draft) cannot be handed as material: the completeness and two-sided
    findings `order-submit` applies, read again on the draft now in force. [] == complete."""
    problems: list[str] = []
    for doc in docs:
        for found in (*submission.order_understanding_completeness_violations(doc.meta),
                      *submission.order_sides_violations(doc.meta),
                      *submission.order_customer_side_missing(doc.meta)):
            if found not in problems:
                problems.append(found)
    return problems


def planning_refusal_text(problems: list[str], session_id: str) -> str:
    """The refusal of a handed-planning spawn whose agreed order cannot be handed, naming who
    acts next and how."""
    return (
        f"this spawn hands planning for the agreed order of session {session_id} (an explicit "
        f"--session with a size declaration), and that order cannot be handed as it stands: "
        f"{'; '.join(problems)}. The orderer acts next: repair the order in that session (an "
        f"executor-side part through `order-executor-revise` with a corrected draft, a "
        f"customer-side part through `order-submit` and `order-agree`, which the user agrees "
        f"again; a draft file edited since the agreement is restored to the agreed text, or its "
        f"text is agreed the same way) and spawn again; or hand the work without the session case, naming no --session "
        f"(or one with no agreed order) and carrying the five headed sections "
        f"({', '.join(repr(h) for _k, h, _n in PART_HEADINGS)}) in the brief; or, if the work is "
        f"small, declare it so with --declared-size 0 and no --size-flags."
    )


def _quoted(text: str) -> str:
    return " ".join((text or "").split())


def _binding_rows(rows, kept_ids=frozenset()) -> list[str]:
    """One line per binding condition; an objection raised against it at draft time is shown with
    the user's decision beside it (`kept_ids`: the conditions the user decided to keep)."""
    out = []
    for row in rows or ():
        line = f"- {row['id']} (set by {row.get('set_by') or 'unknown'}): {_quoted(row.get('text'))}"
        objection = row.get("objection")
        if objection and objection.get("text"):
            decision = ("the user kept the condition" if row["id"] in kept_ids
                        else "no user decision on it is recorded")
            line += (f" [objection by {objection.get('raised_by') or 'unknown'}: "
                     f"{_quoted(objection['text'])}; {decision}]")
        out.append(line)
    return out


def _planning_budget_lines(budget: "dict | None") -> list[str]:
    """The planning budget recorded with the agreement: the estimate of the planning this brief
    hands, as agreed. Nothing is computed here; a missing figure reads as not recorded."""
    if not budget:
        return ["Planning budget: none recorded with the agreed order."]

    def figure(value, unit):
        if value is None:
            return f"no {unit} figure recorded"
        return f"{value:g} {unit}" if isinstance(value, (int, float)) else f"{value} {unit}"

    return [f"Planning budget (agreed with the order): {figure(budget.get('active_minutes'), 'active minutes')}; "
            f"{figure(budget.get('usd'), 'USD')}. Derivation: {_quoted(budget.get('derivation')) or 'none recorded'}"]


def _customer_side_lines(order) -> list[str]:
    side = order.customer_side
    lines = [
        f"Activity: {_quoted(order.activity)}",
        f"Difficulty: {_quoted(order.difficulty)}",
        f"Functional place: {_quoted(order.functional_place)}",
        f"Customer: {_quoted(order.customer)}",
        f"Step of the activity: {_quoted(side.step)}",
        f"Missing there: {_quoted(side.missing)}",
        f"The product the customer side names: {_quoted(side.product)}",
        f"Criterion type: {side.criterion_type}",
        "Acceptance checks of the customer side:",
    ]
    for check in side.checks:
        reason = f" (why this stand-in decides: {_quoted(check.reason)})" if check.reason else ""
        lines.append(f"- {check.id} ({check.kind}): {_quoted(check.text)}{reason}")
    return lines


def _executor_side_lines(order) -> list[str]:
    executor = order.executor_side
    entry = executor.type_entry
    entry_text = (f"{entry.kind} {entry.ref or entry.search_id}".strip() if entry is not None else "")
    lines = [f"Specifics: {_quoted(executor.specifics)}", f"Type entry: {entry_text}", "Requirements:"]
    lines += [f"- {r.id}: {_quoted(r.text)} (derivation: {_quoted(r.derivation)})"
              for r in order.requirements]
    lines.append("Proposals, each with its verdict:")
    lines += [f"- {p.id} [{p.verdict}]: {_quoted(p.text)} (critique: {_quoted(p.critique)})"
              for p in order.proposals] or ["- none"]
    lines.append("Conditions on the product:")
    lines += [f"- {c.id}: {_quoted(c.text)}" for c in order.constraints] or ["- none"]
    return lines


def _beside_lines(beside: "dict | None") -> list[str]:
    beside = beside or {}
    lines = ["Method ideas, each with its verdict:"]
    lines += [f"- {m['id']} [{m.get('verdict')}]: {_quoted(m.get('text'))} "
              f"(critique: {_quoted(m.get('critique'))})"
              for m in beside.get("method_ideas") or ()] or ["- none"]
    lines.append("Conditions on the means:")
    lines += [f"- {c['id']}: {_quoted(c.get('text'))}"
              for c in beside.get("means_conditions") or ()] or ["- none"]
    return lines


def planning_order_lines(customer_order, executor_order, agreement, decisions, beside) -> list[str]:
    """The brief section of a handed-planning spawn: planning's own order (the five parts, fixed
    text quoting R15; the binding conditions are the agreed order's own records the user kept, an
    agreed two-sided order with none reading `none`; then the planning budget recorded with the
    agreement) and the whole agreed order as its material. The customer side comes from the order
    as agreed, the executor side from `executor_order` (the order as last revised), the binding
    conditions at their current text under `decisions`, and the records beside the order (method
    ideas, conditions on means), read from the same draft as the executor side, in a section of
    their own, marked as such."""
    kept_ids = {d["id"] for d in agreement.binding_decisions if d.get("decision") == "keep"}
    bindings = _binding_rows(
        gates.with_current_text(gates.kept_agreed_conditions(agreement), decisions), kept_ids) or [NONE_TEXT]
    lines = ["## The order this planning carries", ""]
    for (_key, heading, _name), text in zip(PART_HEADINGS, (
            PLANNING_PLACE, PLANNING_MISSING, PLANNING_PRODUCT, PLANNING_CHECKS, "\n".join(bindings))):
        lines += [heading, text, ""]
    lines += ["### Estimate of this planning", "", *_planning_budget_lines(agreement.planning_budget), ""]
    lines += ["## The agreed order, handed as the material of this planning", "",
              "### Customer side (agreed by the user)", "", *_customer_side_lines(customer_order), "",
              "### Executor side (shown at agreement, as last revised; not agreed)", "",
              *_executor_side_lines(executor_order), "",
              "### Binding conditions (records of the order, as they now stand)", "", *bindings, "",
              "### Beside the order (records kept beside it, in neither the agreed nor the shown "
              "side)", "", *_beside_lines(beside), ""]
    return lines
