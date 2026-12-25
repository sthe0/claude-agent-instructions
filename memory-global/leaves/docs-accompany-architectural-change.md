---
name: docs-accompany-architectural-change
description: "When user-facing architecture changes, update the canonical overview with the code. Verify existing coverage before claiming a documentation exception."
review_sources: [CLAUDE.md, README.md]
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:what-a-change-does-not-carry-ends-with-its-authors-context, regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them]
grounding_judged: 4e6a2829b12098a675eb8a3f223a33b0f4e796b153a46c35961205c838ce3c5b
grounding_override: "user-approved 2026-11-03: the judge finds part of the rule ungrounded (reaching the ADR from the README, and its tension with always-loaded cost); the remaining grounds cannot be removed and no non-thin regularity covers the gap under the r11 revision rules, so the defect is recorded rather than papered over; the repair is a per-clause split of the leaf or a new regularity, tracked as a follow-up issue."
created: 2026-06-26
last_modified: 2026-12-24
last_verified: 2026-12-24
---

## Difficulty

When "done" is gated on a *measurable* criterion (tests green, PR merged), the human-facing documentation falls outside the definition of done and is silently skipped — the implementer carries the new mental model in their head and forgets that a future reader of the repo has only the README. An ADR or design doc written *during* the work documents the **decision**, but if nothing links it from the canonical read-first surface, the implemented architecture is invisible to anyone who does not already know the file path. This recurs (the user's "опять забыл"): the same omission lands every time an architectural change ships its code without updating its overview.

## Principle

To keep an architectural change discoverable after its implementer's context is gone, update the canonical read-first surface (top-level README and the relevant docs index) in the same delivery, so that a reader of the README alone can reach the change and its ADR.

## Goal class

documented architecture reachable from the read-first surface

## Grounded in

- [[what-a-change-does-not-carry-ends-with-its-authors-context]]
- [[a-change-outside-the-state-its-consumers-read-is-unseen-by-them]]

## Guidance

**The rule is symmetric to [[tests-accompany-code]]: the user-facing overview accompanies the architectural change, in the same delivery.**

- **Author (developer / coordinator).** Any change that introduces or alters a *user-facing architecture* — a new subsystem, a changed coordination model, an accepted ADR — updates the canonical read-first surface (top-level `README.md`, and the relevant `docs/` index) in the same delivery. Writing the ADR is necessary but **not sufficient**: an ADR nobody links is not documented. The done-criterion for an architectural task includes "a reader of README alone can discover the change and reach its ADR".
- **Reviewer / resolution gate.** Before declaring an architectural change resolved, check the read-first surface reflects it; a green test suite verifies the *runtime* axis, not the *documentation* axis. "Tests pass" ≠ "documented".

**Named escape class** (architectural changes that legitimately ship without a README touch — name the reason, don't omit silently):

- Purely internal refactor with no change to the externally-described architecture or vocabulary.
- A change already fully covered by an existing README section (verify by reading it, don't assume).
- Work explicitly scoped as code-only with a follow-up doc task tracked elsewhere (cite the task).

## See also

- [[tests-accompany-code]] — the symmetric default on the runtime axis (output accompanies the artifact it describes)
- [[plan-activity-ontology]] — the README update is part of a stage's *result*/control-criterion, not optional polish
- [README documentation map](../../README.md#documentation-map) and the [documentation index](../../docs/README.md) identify the overview and supporting pages.
- regularity:what-a-change-does-not-carry-ends-with-its-authors-context — the regularity this rule rests on.
