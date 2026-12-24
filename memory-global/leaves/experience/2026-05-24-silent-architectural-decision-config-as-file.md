---
name: 2026-05-24-silent-architectural-decision-config-as-file
guidance: "Surface changes to architecture or scope before implementation. Explain the consequence of a new configuration file and check it against the agreed result."
review_sources: [CLAUDE.md, config.md]
description: Difficulty — making an architectural/scope decision silently inside the implementation turn (a consequence-of-a-change, or a design fork like "config" placement) instead of surfacing it for turn-1 approval. Plus the embedded-prompt literal-drift trap.
type: reference
schema: difficulty/v1
resolution_confirmed_by_user: "<retroactive: rule introduced 2026-05-26; original confirmation not captured at write time>"
refs: [2026-05-26-agent-system-plan-vs-reality-drift]
created: 2026-06-11
last_modified: 2026-12-24
last_verified: 2026-12-24
generalized_into: []
---

# Silent changes to the configuration design

## Current guidance

Check the requested outcome, existing configuration source and actual consumer. Raise choices that change the agreed scope, timeline or risk. Decide routine implementation details within the approved scope. The separate file and symlink were specific to the original installation.

## Difficulty
While implementing an approved change, the agent makes a *second* decision without surfacing it: a consequence-of-the-change that is itself a choice (e.g. rescaling `loop-sensitivity-depth` from 5→2 and the OD budget 5.00→3.00 as a "natural" side-effect of capping max-depth), or a non-obvious design fork resolved by guess (putting a constants table *inside* CLAUDE.md after the user said "вынести в конфиг", then arguing back instead of proposing both options). The user catches each as "you changed X without telling me."

## Order & criterion
In this case the user wanted a separate configuration file and a say in the changes to the limits. Check that consumers read the agreed source, that old copies of each value have been removed where appropriate, and that unrelated limits remain unchanged.

## Contexts

### 2026-05-24 — coordination-machinery refactor (two silent decisions + embedded drift)
Extended the coordination machinery (task-weight triage, CLARIFY/PLAN-READY markers, depth cap, tiered budgets, two-turn self-improvement). Two silent architectural decisions (the budget/depth rescale; constants-as-section vs file) each cost an extra round-trip — and embarrassingly violated the *just-written* two-turn rule. Also missed the embedded recursive-escape prompt in `overcome-difficulty/SKILL.md` line 118 still hardcoding `>= 5` when the constants changed; caught later. Resolution: extracted constants to a top-level `config.md` (symlink `~/.claude/config.md`, `@`-import at end of CLAUDE.md), every literal now references a `config.md` key by name so updates propagate. Commits `06e1f11`, `65619e6`, `e1cd7d0`.

## Cost
In-thread, $0 spawn. The cost was the two extra correction round-trips — the avoidable kind. Same shape as [[2026-05-26-agent-system-plan-vs-reality-drift]] (a rule existed — the two-turn self-improvement rule — and didn't fire), but here the failure was application discipline, not a missing mechanism, so no new machinery was warranted.
