---
name: 2026-12-03-child-contour-verify-bounded-by-handoff-rules
guidance: "Check that every child verification command is covered by the parent's handoff and the allowed execution context before self-approval."
description: In a linked child contour, self-approval resolves every engine-run command (verify_command, final_check, negative_control) against the parent handoff's rule_patterns ONLY; the child cannot add a runner the handoff lacks, so plan a child stage so that every claim is decided either by a handoff-covered check or by a hand-attested procedure step with evidence — and when a review demands a decider the handoff cannot grant, the fix belongs to the parent (wider handoff or re-dispatch), not the child.
type: reference
schema: difficulty/v1
generality: 0
generalized_into: []
resolution_confirmed_by_user: "the0 (parent session 3bd536af directive, 2026-12-03)"
refs: [https://home/the0/.claude-agent/own-plans/b127f320-62c8-456a-935e-0975ea49d1a8/plan.toml]
created: 2026-12-03
last_modified: 2026-12-24
last_verified: 2026-12-03
---

# A linked child's engine-run verify is bounded by the parent handoff's rule set

## Difficulty
Stage 1 of a ticketed community-skill authoring order (community skill yang-blind-labeling): the stage's own tests could not enter the engine-run verify because the parent handoff's rule_patterns carried no test-runner rule (only the parent's two skill-check scripts, a ya-tool and arc wildcards); python3 -m pytest sat in the parent's base permissions_allow but that list does not feed self-approval eligibility, so a plan stage with pytest in verify_command was refused as unresolved against the handoff. Same bind returned at the round-1 review-fix replan: the review (correctly) blocked the new stage because check-a.py A1-A10 cannot decide the review-item fixes — the unfixed skill at a7c743e3 already passes them — while the only check that could decide them (the extended tests under pytest) is exactly what the handoff cannot grant. Three pairs revise, USD 3.80, and the stage could not proceed inside the contour.

## Order & criterion
Deliver parent stage 1: skill A written, checked by the parent's check-a.py/leak-check.py, tests passing, committed on the ticket branch (commit only, never land).

**Acceptance check:** Parent verify_command exits 0 and the negative control exits 1 (measurable); the test-run clauses were declared honestly in the plan as hand-attested procedure steps with output and mutation proofs in the evidence dir.

## Contexts

### 2026-12-03 — initial
- Where it arose: stage 1 of the order, linked child contour b127f320 under parent 3bd536af; skill dir ai/artifacts/skills/community/yang-blind-labeling in the ticket's parallel mount
- Working plan: Stage 1: keep verify_command = check-a.py && leak-check.py (handoff-covered), move the test run + mutation proofs to hand-run procedure steps recorded in the stage evidence dir, and write the expected_result_image to say which clauses the hand-attested run decides. Round-1 fixes: drafted stage 2 (plan-r2.toml), plan review blocked it; resolution belonged to the parent — PERMISSION-REQUEST naming the exact rule (Bash(python3 -m pytest:*)) or re-dispatch.

## Cost
Stage-1 replan cycle ~USD 1.5; round-1 stage-2 plan review 3 revise pairs USD 3.80; one PERMISSION-REQUEST round-trip

## Self-critique of the agent system
I drafted stage 2 with a verify the handoff could never satisfy before checking the handoff rule set first — the eligibility constraint was already known from stage 1 and should have shaped the stage-2 design (or an immediate PERMISSION-REQUEST before any review spend). The hand-attested-test design of stage 1 was the honest and working answer; stage 2 ignored it.
