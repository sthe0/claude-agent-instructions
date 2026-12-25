---
name: pre-check-review-round-budget-before-spawning
guidance: "Before dispatching another mandatory review, check the remaining round budget and the engine's release conditions for this task."
description: A multi-version pre-approval planning cycle spends the task-level review-round budget before the corrective cycle needs it — before spawning each mandatory review round, read the remaining round budget (gates.plan_review_release / effort-replan-absolute) and surface the exhaustion as an explicit choice before the pass is paid for, not after.
type: reference
created: 2026-11-30
last_modified: 2026-12-24
last_verified: 2026-11-30
---

# Pre-check the review-round budget before spawning a round

## Difficulty

A recent PR-delivery planning cycle (session 6c549bb8): the pre-approval hardening cycle ran **eight r8 plan versions**, each carrying its own mandatory thinker review round, before the reviewer's four findings were folded in and the plan converged. The task-level `review_rounds` accumulator reached **12 against the reused threshold 5** (`effort-replan-absolute`) — so the converged, digest-bound round-2 **pass stranded at the release gate**: the review was paid for, returned pass bound to the exact plan bytes, and could not be admitted because the budget it needed to be *counted against* was already spent by earlier versions of the same plan. The agent spawned every corrective round without ever pre-checking the remaining budget (`gates.plan_review_release`), so the exhaustion surfaced only after the pass was paid for.

The budget is **task-level and cumulative across versions**: a planning cycle that iterates the plan through many versions spends the same pool the final round needs to be admitted on. A per-round "this round is mandatory" judgment is locally correct and globally insolvent.

## Guidance

Before spawning **any** mandatory thinker review round (a replan whose change tier owes one, a release's fresh pass), read the remaining round budget first:

- `agentctl status` / the task accumulator: `review_rounds` (or `plan_review_rounds`) against `effort-replan-absolute` — the same reused threshold the release valve reads.
- If the remaining budget cannot admit the round's outcome (a pass strands, a revise loops), surface that **before** spawning: the choice is (a) request a review-round release from the user, (b) batch several corrections into one round, or (c) spend the round knowing a release will be needed — an explicit choice, not a post-hoc discovery.
- On a multi-version cycle, prefer **one batched round over many serial rounds**: the coverage gate is satisfied by the final version's review; intermediate versions each cost a round they do not need to be the last.

The engine counts the rounds (`plan_review_rounds`) and releases at the threshold (`plan_review_round_release`), but it does not **pre-check** — it refuses at admission. The pre-check is the planner's own move, one `status` call before the spawn.

## See also

- [[pr-delivery-plans-are-loop-shaped]] — same task's sibling renorm: the churn that spent the budget came from round-shaped drafting.
- [[effort-divergence-trigger]] — the round-release valve and the reused threshold, in full.
- [[question-provenance-gate]] — the plan-approval axis the review rounds serve.