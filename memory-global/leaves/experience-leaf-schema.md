---
name: experience-leaf-schema
description: "Search for a recurring difficulty, extend a match, and keep the current action separate from the historical incident and verification date."
review_sources: [scripts/record-experience.py, scripts/verify-memory-guidance.py, scripts/verify-experience-leaf.py]
type: reference
created: 2026-06-11
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Experience leaf schema (`difficulty/v1`)

The atomic unit of recorded experience is a **recurring difficulty**, not a one-off task. A difficulty is a divergence between the plan and reality (the same object `overcome-difficulty` localizes). One leaf records one difficulty and accumulates every **context** in which that difficulty arose, with the plan that removed it in each context. As contexts accumulate, the leaf exposes what is *common* across resolutions and what *varies* — which is the basis for a general solution.

The first answer to a new instance belongs in `guidance`. Keep it within 160 characters, including the condition that would change the action. Keep the original incident in `description` and the dated examples. Label obsolete workarounds as historical. The pointer and the sub-index should present the same current advice.

This is the single source of truth for the schema. `CLAUDE.md` § On task resolution points here; `scripts/record-experience.py` generates leaves to this shape; `scripts/verify-experience-leaf.py` enforces it. **Ordinary (non-experience) leaves** use the `principle/v1`, `regularity/v1` or `ontology/v1` shapes (the retired `leaf/v1` form is described in [leaf-schema.md](leaf-schema.md)).

**Generality 0, below two layers.** `difficulty/v1` is the **generality-0 profile** of the difficulty-record model: a recorded difficulty is a statement at generality level 0 — "worked once, here." When a difficulty recurs across contexts and its commonality is lifted into a claim a *different* task can consume, it is induced **up** into a **regularity** — `schema: regularity/v1`, stored under `regularities/` (schema: [regularity-leaf-schema.md](regularity-leaf-schema.md)), the knowledge layer: a claim about how things are, refuted by a contradicting observation. A **principle** (`schema: principle/v1`, under `principles/`, [principle-leaf-schema.md](principle-leaf-schema.md)) is the norm layer above it: it names a goal class and is grounded in knowledge, typically regularities, named in `grounded_in` ([ADR-0013](../../docs/adr/0013-regularity-vs-principle.md)). The sections differ because each leaf answers a different question: this profile records *what worked in which context*, a regularity *the refutable claim it generalizes to*, a principle *what to do for which goal*. The retired `leaf/v1` ordinary-leaf shape is **separate and unrelated** — it is not a point on this chain.

## The difficulty graph (cycles allowed)

Leaves link to each other via the `refs:` frontmatter list and inline `[[slug]]` references. The links form a **graph, not a DAG** — cycles are expected, because the framework is self-referential:

```
order → plan → implementation → difficulty → induced order → plan → …
```

A child difficulty that arose while resolving a parent is referenced, never inlined: record it as its own leaf (or extend an existing one) and link it from the parent's `## Contexts` at the point it arose. `verify-experience-leaf.py` enforces this: a standalone leaf that names side/child difficulties in prose without an inline `[[slug]]` link is rejected (advisory in the full-corpus scan, blocking at write/commit time). No tooling assumes acyclicity.

## Current guidance

1. **Search first (mandatory).** `scripts/record-experience.py search "<keywords>"` ranks existing experience leaves by `description` + `## Difficulty` body. This is how recurring difficulties get merged instead of duplicated.
2. **Extend an analogous leaf.** `record-experience.py extend --leaf <path> --context-label <label> --context-where <setting> --plan <resolution>` adds the occurrence and updates `last_modified`. Revisit the common lesson and the index if the new evidence changes it. Only a separate substantive check renews `last_verified`.
3. **Create a leaf only for a distinct difficulty.** `record-experience.py new` uses `--description` for the case. Pass `--guidance` for current advice when the case is longer than 160 characters or might imply an obsolete action. The index and retrieval pointer use the advice.
4. **For authorized ticket reporting**, `record-experience.py ticket --ticket <key>` produces a thin pointer and a draft. Verify that the referenced record exists and that publishing the draft is in scope. Reading a ticket alone never authorizes a post.
5. **Periodically → run `promote-scan`.** `record-experience.py promote-scan` clusters the corpus by functional ground (reusing the same similarity measure as steps 1–3), sums the `### ` context blocks across each cluster's leaves (occurrences), and prints every cluster. Any cluster whose total occurrences ≥ `principle-promotion-threshold` (config key; default 3, the Rule-of-Three) is flagged as a regularity-induction candidate — its member leaves should be distilled into a `regularity/v1` leaf with `induced_from` pointing back (`record-experience.py promote`); a principle is written afterwards, grounded in regularities. When a cluster has ≥2 distinct member leaves, `promote-scan` additionally reports fragmentation — those leaves cover the same difficulty and should be merged via `extend`. Flag-only: `promote-scan` never writes a leaf.
6. **Writes route through a worktree.** Run from the main checkout, the write subcommands (`new`, `extend`, `ticket`, `set-last-verified`; global scope) do not leave an uncommitted edit in canon: `scripts/lib/worktree_route.py` cuts a worktree from `origin/main`, runs the write there, commits, lands on `origin/main`, fast-forwards canon and removes the worktree. It refuses (exit 1, nothing written) when the fetch fails, canon has unpushed commits, or its tree is dirty; if a later step fails it keeps the worktree and prints the step and its path. Run from a linked worktree, the write happens there and nothing else. `search`, `promote-scan` and `--scope project` are not routed. The edit-ledger stamps the routed child writes record worktree paths (attribution only, fail-open). A child that fails having written nothing leaves no worktree. `WORKTREE_ROUTE_DISABLE=1` switches routing off; it is a test seam, not for normal use. Every script that can write files is classified in `scripts/canon_writers.toml` and checked by `scripts/verify-canon-writers.py`.

On a split, give each new cluster a `guidance` field when the description is long or historical. The source retains its verification date and new clusters start as `unverified` until checked.

## Standalone leaf shape

```
---
name: <slug>                              # kebab; for new leaves the file is YYYY-MM-DD-<slug>.md
guidance: "<current action and applicability, up to 160 characters>"
description: "<original case and recurring difficulty>"
review_sources: [scripts/record-experience.py]
type: reference
schema: difficulty/v1
generality: 0                             # optional; implied 0 when absent (this is the generality-0 profile)
tier: 1                                   # optional; implied 0 when absent — difficulty tier (ADR-0002), emit only for tier-1
resolution_confirmed_by_user: "<user's literal confirmation quote>"
created: <YYYY-MM-DD>                      # required — date first recorded (record-experience stamps it)
last_modified: <YYYY-MM-DD>              # date of a content change
last_verified: <YYYY-MM-DD>              # substantive check, or unverified for a legacy case
refs: [<slug § stage>, …]                 # optional; free-form links into the difficulty graph (cycles OK)
plan_file: <abs path>                     # optional; the as-executed planner plan, if one exists
---

# <difficulty title>

## Difficulty
The invariant essence of the divergence (reality vs plan) — what kept going wrong, stated once, independent of any single occurrence.

## Order & criterion
The order for the result/resource that removes the difficulty, **plus the acceptance check** — how you know the order was met. As the difficulty recurs this is refined toward the general form.

## Contexts
One `###` subsection per occurrence. Each: where/when it arose (+ `[[ref]]` if it surfaced inside another difficulty) and the **plan that worked there**. A first occurrence is a single context with no synthesis yet — i.e. the simple four-part record. Do not inline a child difficulty's resolution; reference its leaf.

### <YYYY-MM-DD — short context label>
- Where it arose: …
- Working plan: …

## Common core & variations
Appears once the leaf has **≥2 contexts**. The shared solution (the general answer) vs what differed per context. This section is the payoff of merging.

## Cost
Per occurrence: `$` on `claude -p` spawns + wall-clock + user-intervention count (`scripts/cost-report.py --since <task-start>`), and the specialization/skill usage table (`scripts/tool-usage-report.py --since <task-start>`). Kept because cost analytics are still wanted across occurrences.

## Self-critique of the agent system    (optional)
Agent-system friction observed while resolving this task — missing affordance, stale guidance, wrong default; name the file/section/behavior. This is itself a difficulty **about the agent system**: record or extend a separate difficulty leaf for it (context = this task) and invoke `self-improvement` in the same turn. `hook-self-critique-reminder.py` nudges when this section is substantive. For friction recurring across ≥2 leaves, run `overcome-difficulty` against the agent-system-as-plan first (see [systemic-pattern-scan.md](systemic-pattern-scan.md)).
```

See [memory dates](memory-temporal-frontmatter.md) for the shared contract. A confirmed new case starts with its record date. Adding a context updates `last_modified` and preserves the last actual check.

`generality` is **optional and implied 0** on an experience leaf — its absence *means* generality 0. This is deliberate: making it optional is precisely what avoids migration. Existing experience leaves carry no `generality` field and stay valid unchanged; `record-experience.py` emits `generality: 0` on **newly** created leaves only. There is no forced re-stamping and no conditional-required validator logic — a leaf without the field is the generality-0 profile by default.

### The `tier` field (difficulty tier, ADR-0002)

`tier` is **optional and implied 0** — the same migration-free contract as `generality`. It records the **tier of the difficulty** in the lifting hierarchy of [ADR-0002](../../docs/adr/0002-dialectical-transition.md): **tier 0** is a state-level difficulty `D=(s*,s)` (a divergence between desired and actual *states* — the overwhelming majority); **tier 1** is a difficulty `D⁽¹⁾=(P1,P0)` whose terms are *principles* — a refuted or sought rule, the fuel the σ (principle-revision) operator would consume. A clean run needs no tag: `record-experience.py` emits `tier:` only when `--tier 1` is passed, so absence reads as tier 0. The field is **not** the same axis as `generality` (which grades a record's *reusability*); `tier` grades *what the difficulty is about* (a state vs a principle).

The tag is a **σ-sentinel, not σ machinery** — its sole present purpose is to let `scripts/sigma-sentinel.py` measure the build-trigger for σ (condition **(A)**, re-refutation of an already-promoted principle) without yet building the operator. See [sigma-build-trigger.md](../../docs/sigma-build-trigger.md). `verify-experience-leaf.py` accepts it as an unknown-but-valid key (no validator change), exactly like `generality`.

## Ticket-driven work

Use a thin pointer when the ticket is the authorized system of record. Check the current publication rules and audience. Avoid claiming a report was published until you have verified it.

```
---
name: <slug>
guidance: "<current reusable advice>"
description: "<case for search>"
type: reference
schema: difficulty/v1
resolution_confirmed_by_user: "<quote>"
ticket: <KEY or URL>
created: <YYYY-MM-DD>
last_modified: <YYYY-MM-DD>
last_verified: <YYYY-MM-DD>
---

# <title>

Related ticket: <KEY> (<URL>). Check the ticket for the latest published record.

<optional one-paragraph reusable distillation that a future *different* task needs and could not find by reading this ticket>
```

The ticket writer prints a draft and saves a reference locally. Only an authorized, successful publication establishes that a corresponding record exists in the tracker.

## What `verify-experience-leaf.py` enforces

- **Every** experience leaf: non-empty `resolution_confirmed_by_user` frontmatter (PreToolUse `Write` hook + `verify-all`). Writing on assumed resolution is a recurring failure mode.
- **`schema: difficulty/v1`** leaves additionally:
  - **standalone** (no `ticket:`): require `## Difficulty`, `## Order & criterion`, `## Contexts`, `## Cost` — and the `## Cost` section must not contain an unreplaced TODO placeholder; `agentctl resolve` auto-surfaces the plan cost figure, so the writer can fill the real value immediately.
  - **ticket** (`ticket:` non-empty): require the `ticket:` value to appear in the body (the pointer); sections relaxed — the record lives in the ticket.
- **`generalized_into`** is required on every experience leaf: a list of the regularities (for a project leaf, its project principles or cases) generalizing it; `[]` means not yet generalized. The list is kept two-sided with the regularity's `induced_from` by `record-experience.py link` (never hand-edit one side); a project leaf's route to a global regularity is a sanitized `case/v1` written by `record-experience.py case-add`. Detail: [principle-leaf-schema.md](principle-leaf-schema.md) § Provenance completeness.
- Leaves **without** a `schema:` field keep the legacy confirmation-only check (grandfathered).
- **Temporal fields.** Check required `created` and `last_verified` (an ISO date or `unverified`). Validate `last_modified` when present. Reject retired `last_accessed`.
- **`generality`** is accepted but **not required** on an experience leaf; its absence means generality 0 (the verifier ignores unknown/absent frontmatter keys, so no code change is needed to accept it). A leaf carrying `generality: 0` validates exactly as one without the field — this is the generality-0 profile of the unified model.
