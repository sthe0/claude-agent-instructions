---
name: pr-delivery-plans-are-loop-shaped
guidance: "When external review is required, plan how to address open findings and recheck the revision. Avoid guessing the number of rounds."
description: A plan whose terminal stage puts work before a required external reviewer must be drafted loop-shaped (a fail-closed loop over the reviewer's open-issue list), not round-shaped (one stage per expected review round) — each actual round landing as a new tail stage is a substantive replan, and review cadence converts 1:1 into re-approval churn until effort-replan-absolute blocks execution.
type: reference
created: 2026-11-30
last_modified: 2026-12-24
last_verified: 2026-11-30
---

# PR-delivery plans are loop-shaped

## Difficulty

A recent PR-delivery planning cycle (session 6c549bb8): the plan's tail stages were drafted **round-shaped** — one issue-specific stage per *expected* reviewer round ("reply to issue N, resolve N, wait CI") — while the done criterion was already generic ("no open issue remains", failing closed on ANY open issue). Each actual reviewer round then landed as a **new tail stage**: a tier-4 stage-set change = substantive replan = hard re-approval gate. External review cadence converted 1:1 into re-approval churn — five cross-session replans, the renegotiation ceiling, a stranded digest-bound thinker pass — all process cost, zero product change. The done criterion being already generic proves the loop was always the right shape; the stage-per-round drafting was pure structure mismatch.

Companion habits from the same task: the first draft under-scoped the delivery path itself (code-review and PR stages appended only after findings arrived), and corrections were applied unbatched (r7 applied twice, 27 seconds apart — two replans for one logical change).

## Guidance

When a plan's terminal stage puts work before a **required external reviewer** (a mandatory PR reviewer, a stakeholder who must approve), draft that stage as a **loop over the reviewer's open-issue list**, never as one stage per expected round:

- Title/method/procedure: "reply to every open reviewer issue; repeat until the open-issue list is empty" — the list read fresh from the reviewer's source (the PR review system's inline comments), new issues folding into the loop, a code change re-entering the fix stage from inside the loop.
- The loop's verify must be **fail-closed on the list itself** (the open-issues-must-be-empty check runs before the CI half) — the generic criterion already carries this; per-issue stages would re-derive it each time.
- Scope the **delivery path** (code review, PR creation, CI wait) into the first draft, not as later tail stages — the plan-approval gate exists so the whole shape is agreed once.
- Apply corrections **batched**: when a review round returns several findings, one replan carries all of them; do not re-arm the plan once per finding.

No engine gate catches a round-shaped draft — `plan_review_rounds` only counts, and `effort-replan-absolute` fires after the churn is spent. The shape is decided at planning time, so the planning-time check is: **a terminal stage naming a specific external issue id re-shapes as the loop.**

## See also

- [[pre-check-review-round-budget-before-spawning]] — same task's sibling renorm: round budget spent before the corrective cycle needs it.
- [[effort-divergence-trigger]] — where the churn surfaces mechanically (the replans absolute scale).
- [[recurring-normalize-factor-is-architecture-signal]] — round-shape drafting is the kind of category factor that recurs across cycles if patched per-instance.