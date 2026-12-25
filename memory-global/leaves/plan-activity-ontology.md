---
name: plan-activity-ontology
guidance: "When planning substantive work, check the required elements of each stage against the actual plan schema and the parent order."
description: The 8-element activity-structure ontology a plan must cover, mapped to concrete agentctl/plan.py fields; substantive-only requirement; recursive sub-ordering as the genesis of composite (multi-stage) plans.
type: reference
schema: ontology/v1
converted_from: leaf/v1
created: 2026-06-25
last_modified: 2026-12-24
last_verified: 2026-08-06
---

# Plan activity ontology (the 8 elements a plan must cover)

## Difficulty

A plan stated as a free list of steps silently omits the constituents that decide whether the activity can actually be *performed* and *verified*: what is transformed and into what; by which immutable means and method; under which conditions and which properties must stay unchanged; by which actor holding which capability; and on the strength of which refutable principle the transformation was chosen. The machine TOML validator (`agentctl/plan.py`) and this prose leaf — a now-retired standalone markdown-plan validator once existed alongside them — historically named only a subset and drifted apart, so an author could satisfy the *shape* while leaving the activity under-specified. Functional ground: **a plan is the image of removing a difficulty; an incomplete image is unrealizable or unverifiable.** This leaf fixes the complete element set and where each element lives in the schema, so neither surface can quietly drop one.

## Distinction

Separates the constituents of an activity that a plan must cover, so that a plan stated as a free list of steps cannot silently omit one: the order, the material and its result, the knowledge the method needs, the control criterion (objective control versus subjective acceptance), the means (immutable during the transformation) and the method, the conditions and the preserved invariants, the actor with its capability, the refutable principle (always a norm), and the multi-stage graph in which any element that is not a given becomes the order of a service sub-plan. Each element is mapped to a field of the typed model in agentctl state.py and plan.py, which is canonical.

## Adequacy

The distinction is inadequate if a plan that fills every field of every element can still be unrealizable or unverifiable for lack of a constituent the set does not name, if a stage is found whose real constituent fits no element and no supply edge, or if the same constituent can be filed under two elements with different consequences for validation.

## Guidance

### Source of truth: the typed code model, not this prose

The **canonical** definition and enforcer of plan structure is the typed model in **`scripts/agentctl/state.py` + `scripts/agentctl/plan.py`**: the grouped dataclasses (`Subject`, `Means`, `Actor`, `Criterion`, `Principle`, `Supply`, `Outcome`) and the algorithms over them — substantive-field validation, the `Confidence` enum check, and `_validate_graph` (dangling `Supply.on`, unknown substantive `Supply.element`, acyclicity). Enforcement is split across two grades, deliberately: the **loader** (`parse_plan`'s `if strict:` branches) carries only requirements old enough that every plan a live session may re-read already meets them, while a **submission seam** (`scripts/agentctl/submission.py`) carries every newer requirement and runs at exactly the three points plan bytes *enter* a session (`submit-plan`, `replan`'s new side, `approve`'s in-place-edit refresh). A requirement put in the loader instead is retroactive over plans already accepted, with no recovery edge — so new requirements go to the seam. This leaf is a **secondary human-readable mirror** that must track the code; on any divergence, **the code wins**. The author-written TOML stays in a flat per-stage schema (top-level `executor` / `done_criterion` / `criterion_type` / `depends_on`); `parse_plan` maps those flat keys onto the grouped objects, so the grouping is a property of the in-memory model, not of the file syntax.

### The 8 elements → grouped typed fields

A plan has a `[meta]` head and one or more `[[stage]]` blocks; each stage is a full *elementary plan* carrying every element below. The "Code field" column names the grouped dataclass attribute that actually carries the element (the immutable DECLARATION lives in `subject`/`means`/`actor`/`criterion`/`principle`/`conditions`; the mutable execution RECORD lives in `outcome`).

| # | Element | Code field (canonical) |
|---|---------|--------------|
| 1 | **Order** — what must be done | `meta.goal` (free text, always accepted) + `meta.order` (typed `state.Order`, parsed from an additive `[meta.order]` table — `requirements`/`coverage`/`customer_id`; a plan authored before it existed keeps loading without it) |
| 2 | **Material + result** — what is transformed, from what initial state, into what | `stage.subject.material` (initial state + relevant properties) + `stage.subject.result` |
| 2'| **Knowledge** — what must already be known for the method over the means to reach the result image; a place of its own, upstream of both the norm (#7) and the selection of means (#4). Its two structural projections divide the symbols the stage touches: what it *transforms* vs what it *relies on and leaves alone* | `stage.knowledge` + `stage.subject.material_refs` (transformed) + `stage.subject.knowledge_refs` (relied on). Required of a substantive stage **at the submission seam** (`scripts/agentctl/submission.py`), never in the loader — an incoming `Supply(element="knowledge")` edge fills the place instead |
| 3 | **Control criterion** — how conformance of result to order is checked | `stage.criterion.criterion_type` (measurable \| acceptance_review) + `stage.criterion.done_criterion` |
| 4 | **Means** — what is used to carry the material from initial state to result; **immutable during the transformation** | `stage.means.means` |
| 4'| **Method** — how the means is used | `stage.means.method` |
| 5 | **Conditions + preserved invariants** — under what conditions the transformation runs, and which properties of the material must remain unchanged | `stage.conditions` + `stage.subject.invariants`. **The preconditions of STARTING are a place of their own** — `stage.preconditions`, required of a substantive stage at the submission seam, which also refuses a `conditions` exhausted by restating `depends_on`. One field asked for both loads answers the cheaper: the conditions of the transformation were being displaced by an ordering the graph already records |
| 6 | **Actor + capability** — who performs the transformation, with which capability to wield the means in the method | `stage.actor.executor` (`in_thread` \| `spawn:<specialization>`) + `stage.actor.capability_required` |
| 7 | **Principle** — the inference behind choosing this material/method: a pattern of which the chosen transformation is an instance, with a known source, a stated confidence, treated as refutable; **always a норма** (должное), never typed знание-vs-норма a-priori | `stage.principle` = `Principle`(`statement` + `source` + `confidence` (high\|medium\|low, a `Confidence` enum) + `refutation`) |
| 8 | **Multi-stage as an acyclic graph** — a plan may be a sequence or DAG of elementary plans, each bearing all the attributes above | `[[stage]]` blocks + typed `Supply`(on/element/artifact) in `stage.supplies` (the SOLE edge source); `stage.depends_on` is a derived projection; `stage.outcome` records each stage's result. Of a substantive plan the submission seam **requires** every edge to name an `element` from `text_shape.ELEMENT_NAMES` — an edge that names none states an ordering the graph already carries and says nothing about what flows along it |

<!-- Language exception: the user's source ontology is in Russian; the original terms are preserved once for traceability. -->
> Original terms (user's ontology): заказ = order; материал = material; средство = means; способ = method; деятель = actor.

### Weight gating (substantive-only)

The full element set is **mandatory for substantive plans** (`meta.weight_class = "substantive"`) and optional/lighter for `small_change` / `chat`. When `weight_class` is absent, treat the plan **leniently** (new fields optional) so legacy plans keep parsing — strictness applies only where substantive is declared. This mirrors the grandfathering of the retired section form of ordinary leaves: opt-in enforcement, grandfather the rest. See [[leaf-schema]].

### Element 3 splits an objective control from a subjective acceptance

Element 3 (the control criterion) covers two distinct checks the engine used to conflate: an
objective **control** (does the result match the order — `criterion_type = measurable`, checked
by `verify_command`) and a subjective **acceptance** (does the customer accept it —
`criterion_type = acceptance_review`). The latter is a typed hand-off to the customer at the
plan level: `AcceptanceReview` — bound to the accepted plan digest, authored only by
`[meta.order].customer_id`, one verdict per order requirement, gated at `resolution_blockers` —
or an explicit `AcceptanceBypass`, gated on a non-empty `--bypass-reason`. Distinct from the
per-stage `StageReview` (bound to `sha256(observation)`, escaped by an `override` verdict), which
is older and gates a stage rather than resolution. See ADR-0005 for the corpus evidence and the
control-criterion difficulties this distinction surfaced in practice.

### Element 3 — a machine-enforced instance: review of a developer-actor stage

The control criterion (element #3) is normally a per-plan text the manager checks by hand. One instance is enforced by the engine: when the **actor** (element #6, the `executor`) is `spawn:developer`, the criterion's value is **code review**, and `record-result` refuses to record that stage PASSED without a non-empty general `--control` attestation (`Stage.needs_control()` in `state.py`, the precondition in `cmd_record_result`). Review is not a separate obligation bolted on — it is the value element #3 takes when the result is delegated code, with the reviewer a special case of the controller and the developer (element #6) a special case of the executor. The engine enforces the general structural fact (a developer-produced result needs a control attestation); the content stays free-text cognition. There is deliberately **no** review-specific command — the obligation rides the general `record-result --control`. See `scripts/agentctl/README.md` § *Control attestation*.

### Element 7 — the refutable-principle discipline

Material and method must be chosen by *inference*, not "from the ceiling". State the principle, its **source** (where the regularity comes from), its **confidence**, and what observation would **refute** it. This is the same epistemics already required of rules and memory ("name the difficulty", "cite the source for version-dependent claims", "any principle is potentially refutable") applied to the choice of transformation. It ties to the planner's existing "no numbers/claims without a source" rule.

**Where element 7 draws on the memory.** The memory holds two layers behind it ([ADR-0013](../../docs/adr/0013-regularity-vs-principle.md)). A **regularity** (`regularity/v1`, [regularity-leaf-schema.md](regularity-leaf-schema.md)) is knowledge — a claim about how things are, induced from experience and refuted by a contradicting observation; it is the natural `source` of a stage principle's grounding. A **principle** leaf (`principle/v1`, [principle-leaf-schema.md](principle-leaf-schema.md)) is the norm: it names the **goal class** it serves, cites the regularities it rests on in `grounded_in`, and fails by not reaching that goal class. A stage's `Source:` names only knowledge, never a principle: a regularity (induced, given or `order_derived`), an `ontology/v1` leaf or ADR stating a distinction (`ontology:<slug>`), or **singular knowledge** — an experience leaf (`difficulty/v1`) or a case, one incident that stands alone or next to regularities. The highest-ranked principle that fits is applied through its `grounded_in`, and a grounding judge checks each link both ways (see [planner policy](../../skills/specializations/planner/policy.md) § Grounding norm).

<!-- Language exception: сущее/должное/знание/норма/принцип are the settled SMD source-ontology terms this passage uses; preserved verbatim for traceability. -->
**The principle (element 7) is always a норма (должное).** `принцип` is the *most general* member of the norm-series (цель→план→программа→метод→подход→принцип) — the norm from which a whole family of goals/plans/methods is derived. A norm is **never checked for truth**; it is shown *adequate-or-not* to the goals it grounds. So element 7 carries **no** a-priori tag typing it знание-vs-норма (ADR-0004 dropped that `statement_kind` field as a category error): what element 7 carries is *used as* a норма, which is a statement about the functional place it occupies, not about what the statement is in itself. Nothing here denies it a знание reading — the stage's own знание place is element 2' (`stage.knowledge`), and a statement can occupy that place in one stage and ground a norm in another. The сущее/должное character of a **fault** is a POST-HOC product of критика at difficulty closure, not a label the norm wears in advance (see the closure routing below).

That the principle is categorically a норма does **not** collapse the two refutation **modes** — these are the two ways a fault surfaces, not two types of principle:

<!-- Language exception: знание/сущее/норма/должное/принцип/знание-о-материале are the settled SMD source-ontology terms this passage uses; preserved verbatim for traceability. -->
- **знание refuted by the world** — a descriptive claim (a grounding `сущее`, e.g. the знание-о-материале a norm rests on) is **refuted by the world** when observation contradicts it. Its refutation names the observation that would falsify it.
- **норма shown inadequate** — a prescriptive claim (the принцип itself, a `должное`) is never true-or-false but shown **inadequate** when a goal it serves is blocked.

<!-- Language exception: знание/норма/сущее/должное are the settled SMD source-ontology terms this passage uses; preserved verbatim for traceability. -->
There is **one** refutation axis, not two symmetric ones — and it is *reflexively* structured. Only знание is refuted (by the world). A норма shown inadequate is, by the reflexive figure, the discovery that some grounding знание (possibly one reflexive level up) was false: a blocked goal signals that the descriptive premise the norm rested on does not hold. So a principle's `refutation` describes the goal-blockage that would expose it, and the response is **reflexive reconstruction** — repair the grounding знание, then re-derive (renorm) the норма on the corrected ground.

Recording only the norm and its refutation condition (no a-priori kind) lets the engine avoid the category error of demanding a norm be "refuted by the world"; the сущее-vs-должное routing of a *fault* is decided where it belongs — at closure, by `Critique.failure_address` (next paragraph).

<!-- Language exception: обеспечение/сущее/должное/знание-о-материале/целеполагание/синолон are the settled SMD source-ontology terms this passage types; preserved verbatim for traceability. -->
**The fault-address over the *goal* (`failure_address`) — which обеспечение was inadequate.** When a goal-failure closes a difficulty, the critique ROUTES it to the kind of **обеспечение** that proved inadequate. The goal is itself an **organizedness** (a синолон): its **form** is given by the order (`form-from-order`) and its **content** by the знание-о-материале (`content-from-knowledge`) — one form/content unity, superseding the earlier coined goal-homonymy framing. A blocked goal means either the **resource обеспечение** was inadequate (`resource` — the материал/средство, the content the знание-о-материале modelled, was wrong) or the **normative обеспечение** was (`normative` — the норма/способ, the целеполагание, was wrong), or routing explicitly does not apply (`not_applicable`). «Норма — тоже ресурс»: a норма is itself a resource the activity draws on, so these are **two special cases of ONE act** (преодоление затруднения by fixing its обеспечение), both reducing **reflexively to знание** — NOT an is/ought (`сущее`/`должное`) tag; that v3 typing was rejected (ADR-0004 §R2). `FAILURE_ADDRESS_VALUES` = these two обеспечение kinds + the `not_applicable` sentinel, **decoupled** from the retired `StatementKind` enum, and enforced by `gates.failure_address_blockers` as a `replan` precondition at DIAGNOSING closure (a bare `None` blocks so the routing is DECIDED; an explicit `not_applicable` is a legal opt-out that clears; a legacy record carrying an OLD `сущее`/`должное` value is grandfathered — the gate checks only non-None), mirroring the normalization gate over the renorming act. Optional and grandfathered: a critique predating it omits `failure_address` and loads unchanged.

### Means immutability (element 4)

The means does not change during the transformation it serves. If the means itself must be built, acquired, or modified, that is **not** part of the consuming stage — it is a separate service stage (see recursive sub-ordering below).

### Documentation projection is a preserved invariant (element 5)

When an activity transforms an object that has bound documentation, that documentation is a **projection of the object that must stay consistent with it** — i.e. a *preserved invariant* (element 5) of the activity, not an optional follow-up. **Code is a special case of a documented object; a README / concept doc is a special case of documentation.** Changing the object without updating its documentation leaves the invariant violated.

Two currencies, two enforcement grains:

- **Structural currency** — the doc still names code landmarks (sections, symbols) that still exist — is *mechanically* guaranteeable at the **concept grain** (not per-symbol, which rots). The registry [`scripts/doc-bindings.json`](../../scripts/doc-bindings.json) binds each foundational concept to a doc section + a few representative code anchors; [`verify-doc-concepts.py`](../../scripts/verify-doc-concepts.py) (in `verify-all`) asserts the section is present and the anchors resolve.
- **Semantic currency** — the prose *meaning* matches the code *intent* — is **not** mechanically guaranteeable; it is carried by the actor rule (developer SKILL § While developing); the former commit-time soft reminder (a standalone README-currency hook) was removed in the hook consolidation.

So documentation currency is the same element-5 discipline as any preserved invariant: the control criterion (element 3) at final verification should treat "the changed object's bound documentation is still consistent" as part of conformance, with the registry making *which* documentation explicit.

### Reflexive use — the same 8 elements over a norm

<!-- Language exception: перенормирование is the settled SMD source-ontology term; preserved verbatim. -->
When the material is a **norm** (a rule / plan / instruction under revision), these same 8 elements describe every reflexive operation — self-improvement, overcome-difficulty, proactive self-diagnosis — with material=the norm, transformation=re-norming (перенормирование), control=achievability of the norm's result, result=a norm adequate to the order. The reflexive material is sought in **knowledge space (= memory)** rather than an object space. See [[a-norm-is-transformed-by-the-same-activity-figure-as-any-material]].

### Recursive sub-ordering — the genesis of composite plans

Element 8 is **not an independent eighth thing**; it is the *consequence* of one rule:

> **Any element of an elementary plan — the material in its required initial state, the means, the method, the conditions, even the actor or its capability — may fail to be a given. When it is not a given, that element itself becomes the ORDER (element 1) for a service activity, hence for a service (sub-)plan that is itself a full elementary plan with all 8 attributes. The service plan's result supplies the missing element to the parent stage.**

A composite / multi-stage plan is therefore the **acyclic closure of this recursion**, not a flat list declared up front. In the typed model:

- A typed `Supply(on, element, artifact)` in the **consumer's** `stage.supplies` encodes the **producer → consumer** edge: `on` = the producing stage, `element` = which missing element it supplies, `artifact` = the named result. `supplies` is the **SOLE** edge source; `stage.depends_on` is a derived projection (`sorted({s.on for s in supplies})`) — ordering *is* the projection of provision, never a parallel hand-maintained list.
- `Supply.element` / `Supply.artifact` **names the element supplied** (a produced material, a built means, an established condition, a spawned actor). `_validate_graph` rejects a `Supply.on` that points to no stage, a substantive `Supply.element` that is not a known element name, and any cycle in the derived graph. The loader checks the name only **when one is present**; that an edge names an element **at all** is required at the submission seam, per the two-grade split above — so a plan accepted before the requirement existed keeps loading, and only a plan offered as a new norm is refused. The vocabulary itself (`text_shape.ELEMENT_NAMES`) is deliberately not a complete taxonomy of the 8 elements: a name is added when a stage can be shown to **supply** that place, because a validator can tell a name is legal but never that it is the right one, and every unusable name only makes a plausible-wrong pick likelier.
- "Capability acquirable as a separate service subtask" (element 6) is just **one instance** of this general rule; so is `executor = "spawn:developer"` (establishing the actor), and "material produced by an earlier stage".

When planning: if any element of a stage is not already a given, do **not** hand-wave it inside the stage — split it out as a service stage and add a `Supply` edge naming the element it provides.

### Actor sees the whole plan (element 6)

The actor must have the **whole** plan before it, to be guided by it — not only its own stage. This is why a spawned specialist receives the working plan with its step marked, not just an isolated task.

### What the canonical surface enforces

- **`agentctl/plan.py` + `state.py`** (machine, **canonical**, the sole live enforcement surface — plans are TOML-only): `parse_plan` builds the grouped typed objects from the flat TOML keys and enforces, *in code*, for a substantive plan — every stage carries `subject`(material/result), `means`(means/method), `conditions`, `subject.invariants`, and a `Principle`(statement/source/confidence/refutation); the `confidence` is a valid `Confidence` enum value; and `_validate_graph` holds (no dangling `Supply.on`, no unknown substantive `Supply.element`, no cycle). For non-substantive / weight-absent plans these stay optional. Unknown keys are ignored.
  - **Principle (element 7) anti-template** is also mechanically enforced for substantive plans: `_validate_substantive_stage` rejects placeholder subfield values (`todo`/`tbd`/`n/a`/…), a principle whose `refutation` echoes its `statement`, and a `statement` that echoes the stage's `method` (all after normalization) — so a Principle can't be satisfied by restating the stage. The shared normalization/placeholder-set logic lives in `agentctl/text_shape.py`, reused from `gates.py`'s difficulty-record anti-template.
- A rendered prose view of a substantive TOML plan — carrying the same per-stage **Material**, **Means & method**, **Conditions & invariants**, **Principle** (with Source, Confidence, Refutation) subsections — is available on demand via `agentctl plan-render`; it is a projection of the code contract, not a second independent validator.

## See also

- [[leaf-schema]] — the retired `leaf/v1` shape (this leaf now uses `ontology/v1`); the opt-in-enforcement / grandfather pattern reused for weight gating.
- [[experience-leaf-schema]] — the `difficulty/v1` schema; the difficulty graph (cycles allowed) that recursive sub-ordering mirrors (order → plan → difficulty → induced order → …).
- [[partition-markers]] — M1–M4 decide whether a substantive plan ships as one PR or several (delivery partition); orthogonal to this element-completeness axis.
- [[coordinator-objective]] — the objective function a plan's choices are weighed against.
- [ADR-0005](../../docs/adr/0005-activity-act-functional-places.md) — the 8 categorical defects that closed the gap between this leaf and the code model, with corpus evidence, what was deliberately left unimplemented, and the control-criterion difficulties the closing work surfaced.
