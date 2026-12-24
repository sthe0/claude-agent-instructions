---
name: recording-experience
description: The discipline for recording a resolved-task experience leaf — the quality bar (decide before writing), what to record (search-before, scope, schema, ticket-thin, required frontmatter, self-critique), and the auto-trigger of self-improvement from the self-critique. The resolution gate itself stays in CLAUDE.md § On task resolution; this leaf is the execution-time how-to.
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-memory-that-records-every-task-charges-later-tasks-for-entries-they-never-use, regularity:a-reproducible-cause-left-unnormed-fails-again-at-its-next-occurrence, regularity:text-loaded-into-every-session-is-paid-for-by-sessions-that-never-consult-it, regularity:a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves]
grounding_judged: 0c665a2f5571189a426c8e102afc66b4b40bac29b329d7211b89b6f0da69b271
grounding_override: The leaf bundles several clauses resting on different regularities; across two judge rounds the judge alternately names a missing ground and then an irrelevant one among the added grounds, so no single grounded_in satisfies both; the repair is a per-clause split of the leaf, a content change outside this in-place conversion.
created: 2026-06-25
last_verified: 2026-06-27
---

# Recording a resolved-task experience leaf

## Difficulty

At task resolution you must decide *whether* and *how* to record the experience. Recording everything bloats the always-loaded memory surface (worse than a gap); recording nothing loses reusable difficulties. Both failure modes cost future tasks. This procedure is consulted **only at the moment of recording** — after the resolution gate in `CLAUDE.md` § On task resolution has passed — so it lives next to its live tool (`scripts/record-experience.py`) rather than in the always-loaded prompt.

## Principle

To keep memory worth reading while losing no reusable difficulty, record a resolved-task experience leaf only when a future similar task would want to read it first (a non-obvious choice, a reusable overcome difficulty, a missing tool or instruction, or at least rediscovery-threshold-min minutes of rediscovery saved), search before recording and extend an analogous leaf rather than duplicate it, and always re-norm a reproducible factor with agentctl normalize, letting the bar decide only the level (note, leaf or principle).

## Goal class

recording resolved-task experience

## Grounded in

- [[a-memory-that-records-every-task-charges-later-tasks-for-entries-they-never-use]]
- [[a-reproducible-cause-left-unnormed-fails-again-at-its-next-occurrence]]
- [[text-loaded-into-every-session-is-paid-for-by-sessions-that-never-consult-it]]
- [[a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves]]

## Guidance

### Quality bar (decide before writing)

Record only if a future you, opening a similar task, would actually want to **read** this leaf first. Concrete tests — at least one must be a clear "yes":

- Was there a non-obvious choice that would not be visible from the code / commit log alone?
- Was a difficulty encountered and overcome in a way that is reusable?
- Did the task reveal a missing tool, missing memory, or missing instruction?
- Would skipping this leaf cost a future similar task at least `rediscovery-threshold-min` minutes of rediscovery (see `~/.claude-agent/config.md`)?

If none — do not record. Memory bloat is worse than memory gap. The git log + the code are the default record. Skip the leaf entirely for trivial Q&A turns and one-line tasks; the whole rule applies only to substantive work where you planned, delegated, or hit a difficulty.

### normalize-if-reproducible — the ACT is mandatory, the LEVEL is payoff-gated

The quality bar above governs the recording **LEVEL**, never the *re-norming act itself*. A difficulty is a norm-failure; because an activity is constituted by its reproduction, a **reproducible** factor left un-normed simply re-fails. So at difficulty closure the ACT of **normalizing** that factor (re-norming — updating the governing norm: an instruction, a gate, a habit, or at minimum a deliberate in-head note) is **mandatory whenever the factor is reproducible**, independent of any payoff threshold. The engine enforces the act: `agentctl replan` is blocked at DIAGNOSING closure until `agentctl normalize --factor <reproducible cause>` records it, or `replan --normalization-waiver <reason>` is taken for a genuinely one-off factor (see [[experience-leaf-schema]] and the overcome-difficulty skill).

What `rediscovery-threshold-min` then decides is only the **LEVEL** — where the re-norming lands on the note → leaf → principle ladder (`agentctl normalize --level`):

- **below the bar** → an in-head note / a one-line tweak in place (level omitted or `note`); no experience leaf;
- **at/above the bar** → a `leaf` (this procedure);
- **recurring across contexts** (`principle-promotion-threshold`) → a `principle` ([[principle-leaf-schema]]), the norm cited over a regularity induced from the recurrence ([[regularity-leaf-schema]]).

So: *reproducible ⇒ always re-norm (the ACT); the quality-bar tests decide only how durably you record it (the LEVEL).* A one-off factor that genuinely will not recur is the sole case that closes with a waiver instead of a record.

### What to record

The unit of experience is a **recurring difficulty** (a plan-vs-reality divergence — the object `overcome-difficulty` localizes), not a one-off task. One leaf records one difficulty and accumulates every context it arose in, plus the plan that removed it in each.

- **Search before recording (mandatory; engine-gated).** `scripts/record-experience.py search "<keywords>"` ranks existing leaves by `description` + `## Difficulty`. If an analogous leaf exists, **extend** it (`record-experience.py extend …`) rather than duplicate — accumulated contexts of one difficulty expose recurring patterns and justify a general solution; else create a new leaf (`record-experience.py new …`). This discipline is also **enforced at write time**: `new` refuses to fragment an analogous leaf without `--justify-new "<reason>"`, so the search step cannot be bypassed by omission.
- **Child difficulties: extract, never inline.** A side/child difficulty met while resolving the parent is recorded as its own leaf (or `extend` an analogous one) and linked inline `[[slug]]` from the parent's `## Contexts` at the point it arose — never described in prose inside `## Contexts` / `## Cost`, where `record-experience.py search` (it ranks only `description` + `## Difficulty`) cannot find it. `verify-experience-leaf.py` blocks a leaf that names side/child difficulties without an inline `[[slug]]` link (advisory in the full-corpus scan, blocking at write/commit time). **Reusable capabilities extract the same way**: a command recipe or procedure useful beyond the current task is its own leaf, **named and described by the capability** (e.g. `puncher-request-headless`, `idm-role-request-headless`) — never a section of a task leaf, whose description ranks by the task's difficulty, so lexical retrieval cannot surface the buried capability to a later ask; on the second manual use, propose a skill ([[propose-skill-on-repeated-workaround]]). (Trigger: the headless Puncher recipe buried at ~line 308 of a task leaf was missed twice before the ask reached the user — 2026-10-27 calibration, 2026-11-30 user correction.)
- **Scope.** Cross-project → `~/.claude-agent/memory-global/leaves/experience/`. Project-specific → `<project_cwd>/.claude/agent-memory/experience/`.
- **Schema and tooling.** Leaves follow `schema: difficulty/v1` (sections **Difficulty / Order & criterion / Contexts / Cost**, free-form `refs:` into the difficulty graph — cycles allowed, the framework is self-referential) — generality 0, below the two layers above it: a recurring difficulty is induced into a `regularity/v1` knowledge leaf ([regularity-leaf-schema.md](regularity-leaf-schema.md)) and a `principle/v1` norm cites regularities ([principle-leaf-schema.md](principle-leaf-schema.md)). Full schema + search / extend / new / ticket flow: [experience-leaf-schema.md](experience-leaf-schema.md). Generate via `scripts/record-experience.py` (auto-updates the `experience/MEMORY.md` sub-index); `verify-experience-leaf.py` enforces the shape. For standalone leaves, the **`## Cost` section must not contain an unreplaced TODO** — fill it from the figure surfaced by `agentctl resolve` (the plan/task `CostRollup`); `verify-experience-leaf.py` rejects the generated placeholder.
- **Ticket-driven work → thin leaf.** When the task is a ticket, the full structured record lives **in the ticket** (the `tracker-management` skill posts it via `record-experience.py ticket`); the leaf is a thin pointer (`ticket:` frontmatter + one-line reusable hook). Single source of truth — no duplication.
- **Required frontmatter `resolution_confirmed_by_user: "<quote>"`** — enforced by `verify-experience-leaf.py` (PreToolUse hook + `verify-all.py`). Writing on assumed resolution is a recurring failure mode; the check makes "confirm → record" mechanical.
- **At resolution (or periodically) → `promote-scan` for regularity induction.** `record-experience.py promote-scan` surfaces difficulties whose accumulated recurrence (Σ `### ` context blocks across all leaves sharing the same functional ground) has reached `principle-promotion-threshold` (config.md; default 3). A flagged cluster is a candidate to induce into a `regularity/v1` leaf (`record-experience.py promote`; a principle is written on top only when a goal class calls for one); a cluster spanning ≥2 distinct leaves also signals fragmentation worth merging via `extend`. Run at resolution or whenever you notice repeated friction in the same area.
- **Every new leaf starts with `generalized_into: []`** (the tools stamp it). When a regularity is induced from a leaf, link both sides with `record-experience.py link <leaf> <regularity>`; a project leaf feeding a global regularity goes through a sanitized case written by `record-experience.py case-add`. `record-experience.py provenance --of <regularity>` lists the experience to consult before revising a regularity. See [regularity-leaf-schema.md](regularity-leaf-schema.md) and [principle-leaf-schema.md](principle-leaf-schema.md) § Provenance completeness.
- **Self-critique feeds self-improvement.** Agent-system friction is itself a difficulty about the agent system — record/extend its leaf (context = this task) and invoke `self-improvement` the same turn (§ Auto-trigger below). For friction recurring across ≥2 leaves, run `Skill(overcome-difficulty)` against the agent-system-as-plan first — the replanning task is an architectural improvement, not a rule tweak. Full discipline: [systemic-pattern-scan.md](systemic-pattern-scan.md).

### Retrieval hit/miss

`hook-memory-retrieval.py` surfaces candidate leaves on each prompt and logs what it showed; `record-experience.py` `search`, `extend` and `new` log what the session then used, to `~/.local/log/claude-memory-retrieval.jsonl` (override `CLAUDE_MEMORY_RETRIEVAL_LEDGER`; local, never committed). An `extend`/`search` whose leaf was not surfaced earlier in the same session is a **miss**; `new` rows (the leaf did not exist) and rows without a session are unclassified, never misses. Pass `--session <id>` (or rely on `CLAUDE_CODE_SESSION_ID`) so the row joins to the hook's. `scripts/memory-retrieval-report.py` prints the counts and the missed queries — the evidence for any later change to the ranking.

### Auto-trigger self-improvement from the self-critique

If the **self-critique** names concrete agent-system friction, **invoke `self-improvement` the same turn** (after writing the leaf, before the final reply) — treat the self-critique as if the user said "that was annoying because X, fix it". This turns experience into actual instruction changes instead of dead text. **For systemic patterns** (friction recurring across leaves), invoke `overcome-difficulty` against the agent-system-as-plan first; its replanning task is the architectural proposal `self-improvement` then writes — see [systemic-pattern-scan.md](systemic-pattern-scan.md).

## See also

- `CLAUDE.md` § On task resolution — the resolution gate (confirm before close, recap + `AskUserQuestion`, gratitude ≠ confirmation, Outcome format) that precedes this recording step.
- [experience-leaf-schema.md](experience-leaf-schema.md) — the `difficulty/v1` schema and `record-experience.py` tooling.
- [systemic-pattern-scan.md](systemic-pattern-scan.md) — scanning experience for recurring friction and routing it through `overcome-difficulty` → `self-improvement`.
