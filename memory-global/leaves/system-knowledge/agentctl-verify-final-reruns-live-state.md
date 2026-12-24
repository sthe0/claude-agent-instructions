---
name: agentctl-verify-final-reruns-live-state
description: "Final verification can reuse valid checks or rerun them against current state. Choose a control that remains valid after later changes."
review_sources: [scripts/agentctl/cli_final.py, scripts/agentctl/check_cache.py]
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-stage-control-is-re-evaluated-after-its-world-has-changed]
grounding_judged: e20ae82959bab64a1e0c654fe12ff8949e789830834691ffe7986cae46dbb34a
created: 2026-09-22
last_modified: 2026-12-24
last_verified: 2026-09-22
---

## Difficulty

A stage once asserted an exact comment count. A later authorized comment changed the count, so the repeated check failed despite the earlier step having succeeded. This was observed on 2026-09-22.

## Current guidance

Final verification can reuse or deduplicate eligible checks. When a check runs again, it observes the current contents at the selected venue. See [the runner](../../../scripts/agentctl/cli_final.py) and [cache rules](../../../scripts/agentctl/check_cache.py). Inspect why a check ran or was reused before diagnosing stale state.

## Principle

To keep verify-final passable after legitimate out-of-plan activity, author each stage verify_command to assert only facts the stage itself produces and that stay true once true, and put invariants about the plan's final state, including exact totals, solely in final_check.

## Goal class

verify-final that stays passable once the plan has run

## Grounded in

- [[a-stage-control-is-re-evaluated-after-its-world-has-changed]]

## Designing a durable check

- Verify the affected IDs and intended changes. A global count can change through unrelated activity.
- Put final-state requirements in `final_check`. Preserve evidence of transient intermediate conditions at the time they matter.
- A later mismatch may be a real regression, a changed input, a stale assumption or a check that was too broad. Inspect evidence before deciding which part needs correction.

## See also

- [agentctl stage-vector staleness](agentctl-stage-vector-staleness.md) — a
  different plan/engine staleness trap (stage-count edits after `PLAN_READY`),
  same family of "the engine's cached/re-derived view of a plan can silently
  diverge from what you'd expect."
