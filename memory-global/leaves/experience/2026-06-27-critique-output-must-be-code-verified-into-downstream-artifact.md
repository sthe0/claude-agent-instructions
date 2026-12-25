---
name: 2026-06-27-critique-output-must-be-code-verified-into-downstream-artifact
guidance: "Carry both retained properties and required corrections into the next artifact. Verify that the result addresses each item in the critique."
description: "Difficulty — the overcome-difficulty critique already splits a divergence into similarities (what to preserve) and differences (what to change), but the engine discarded that split as prose: Critique stored only functional_ground/replanning_task, cmd_replan never read the critique, and diff_plans was blind to means/conditions changes. So the mapping similarity->preserved-condition / difference->changed-means was 100% model cognition with zero code enforcement, and a replan that removed a difference by changing means was silently classified no_change. Fix: structure the split as Critique fields, add a replan coverage gate (each similarity must substring-land in new-plan conditions/invariants; non-empty differences require a changed means/method multiset), and make diff_plans see+apply means/conditions. Key boundary: code VERIFIES coverage, it does not AUTHOR the item->field mapping (that stays cognition) — the realizable form of 'programmatically use the critique' is a verification gate, not codegen."
type: reference
created: 2026-06-27
last_modified: 2026-12-25
last_verified: 2026-06-29
schema: difficulty/v1
generality: 0
resolution_confirmed_by_user: "user"
refs: [2026-06-26-critique-primitive-unifies-conflict-and-principle.md, 2026-06-25-state-gate-needs-acting-session-at-executing-via-toml.md]
generalized_into: [a-recorded-remedy-is-absent-at-the-act-it-governs, a-judgement-call-contains-a-decidable-sub-decision]
---

# A structured diagnostic split is inert until code verifies its landing in the artifact it should shape

## Difficulty
A diagnostic step produces a structured split (similarity/difference) but the engine keeps only free-text and never feeds it into the downstream artifact (the replanned plan), so the intended mapping is unenforced and a means-only correction is invisible to the plan classifier.

## Order & criterion
Structure the split (Critique fields) -> capture at CLI -> coverage gate in replan -> fix diff_plans blindness -> sync prose. Criterion: pytest 677 green + verify-agentctl OK.

**Acceptance check:** measurable: full agentctl test battery green and verify-agentctl exits 0; coverage gate blocks an uncovered similarity and a means-unchanged difference, passes a correct plan and (back-compat) an empty split.

## Contexts

### 2026-06-27 — Wire critique split into replan (the project's dev machine, claude-agent-instructions Core)
- Where it arose: agentctl engine (state.py Critique, cli.py cmd_critique/cmd_replan, gates.py, plan.py diff_plans) + overcome-difficulty SKILL
- Working plan: Approach A (structure + hard coverage gate) over advisory/prose-only: the user asked for programmatic use, and a verification gate is the form of that compatible with code=control-flow/prose=cognition. One developer spawn for the coupled ~320-line change; manager verified each stage's verify_command and the full battery independently before recording passed.


### 2026-06-27 — Bring all cognition residues to code — hybrid determinism + warn-only advisor
- Where it arose: agentctl engine (gates.py, plan.py, state.py schema 6->9, machine.py, cli.py, new advisor.py) + verify-plan-file.py + agentctl/README.md + doc-bindings.json
- Working plan: 8 stages, one PR-scope, serial (shared cli.py/plan.py/state.py). Each cognition residue reduced to EITHER a deterministic gate (block) OR — when the residue is semantic and has no deterministic oracle — a warn-only advisor that attaches list[str] to directive.data and NEVER flips directive.ok/node. New deterministic blocks: hypothesis distinctness + declaration anti-template (gates); substantive=>TOML-only + mandatory capability_required (plan/cli/verify-plan-file); verify_command mandatory on measurable + acceptance-review requires observation!=expected (plan/state.Criterion/cli); executable [[final_check]] at verify-final (plan/state.FinalCheck/cli._run_check); plan_stack push/pop sub-spine where no-auto-pop is structural via pop's RESOLVED source-node (state.PlanFrame/machine/cli). Manager drove each stage via record-result with the engine re-running verify_command as the gate; verify-final re-ran ALL stage commands defense-in-depth. 766 tests green, 0 skips.


### 2026-12-25 — check-only replan of a measurement order: the coverage gate found none of five critique invariants in the corrected plan, and the operative leaves of PASSED stages are frozen — carry each invariant into the stage the replan re-arms anyway
- Where it arose: Global/Core: the same measurement order, the replan that replaced 33 verify commands (plan v28 replaced by v29). The difficulty was declared, investigated and critiqued with five `--invariant-to-preserve` sentences (the delivered results are unchanged and the seven final checks keep passing, among others). The corrected plan changed only verify commands and negative controls, so it carried none of the five sentences into a stage's `conditions` or `invariants`. Three refusals followed in sequence: (1) `replan --coverage-waiver` was refused because the order carried an unacknowledged alert on the replans scale; (2) `check-coverage --new <plan>` blocked — the coverage gate reads only the `conditions` and `invariants` of stages, not `final_check`, not waivers, not prose notes, and the engine's own model judge listed different invariants on two runs of the same plan; (3) the first fix put the five sentences into the `invariants` of a PASSED stage (39), and `replan` refused: the operative and interface leaves of a PASSED stage (`title`, `invariants`, `conditions`, `done_criterion`, `expected_result_image` and others) are frozen, and editing them needs `--reopen <n>`, which re-arms that stage and every stage depending on it (39, 40, 41 and the publication stage 11).
- Remedy: the five sentences were carried verbatim into the `invariants` of the stage the replan re-arms anyway — the publication stage, which has no dependents — in a copy of that stage's part file, with the part's sha256 updated in the main plan file. Then `check-coverage` reported coverage clear and `plan-review-delta` named no extra review scope. The alert was acknowledged on the separate path: a nested difficulty was opened, declared, investigated, critiqued and normalized, `fire-acknowledge --decision revise --by agent` was taken inside the permitted boundary (a user-approved order, no replan since the customer's last decision), then the replan with `--renegotiation-decision continue`. The joint `--continue-plan` path was refused because no shared diagnosis existed for the correction.
- What this context adds: the coverage gate checks that each critique invariant lands in a stage's conditions or invariants before a replan is admitted, and here the code verified what the author had not done. (a) Run `check-coverage --new <plan>` before paying for a plan review and repeat it until it reports clear; a review of a plan the gate will bounce is wasted. (b) Choose the landing stage for each invariant by the frozen-leaf rule: a PASSED stage cannot receive it without a reopen, so put it into the stage the correction re-arms anyway, the one with the smallest dependent closure. (c) A check-only correction is exactly the case where no invariant lands by itself: the sentences to preserve describe the delivery, and the edit leaves the delivery untouched, so the mapping from invariant to stage is always the author's own act. (d) A review pass recorded by mechanical comparison for a stage whose only change is the carried sentences must be disclosed to the customer as such.
- Cost: three refusals in sequence before the accepted submission; no stage re-armed beyond the publication stage; closing verify-final of 48 checks in 986 s.
- Working plan: measurement order of 41 stages (plan v29: a check-only replan, self-approved inside the order approved as v28)
## Common core & variations
**Common:** Same boundary as the base context: code VERIFIES, it does not AUTHOR. The realizable form of 'use cognition X in code' is a gate or a data-attachment, never codegen and never a model veto.

**Variations:** New corollary this context adds: when even VERIFICATION is non-deterministic (semantic judgement — was the weight class right, is the plan complete, is the observation real), the realizable form is a WARN-ONLY oracle (opt-in, fail-open, directive.data only) — it preserves the code=control-flow/prose=cognition canon precisely because it cannot block. Deterministic-where-possible (hard block immediately, no grandfather), advisory-where-not. Also: 8 stages sharing a file cluster ran serially as one PR (mirrors the base leaf's one-spawn-over-per-stage lesson) but here as 8 separate per-stage developer spawns + manager record-result gating — acceptable because each stage was a distinct file-set delta and the engine's verify_command gate caught regressions between them.

## Cost
1 developer spawn (budget large, complexity high); ~7min wall-clock; 677 tests; manager independent re-verify.

## Self-critique of the agent system
The 5 engine stages were one coherent PR to a single module cluster (shared cli.py) — decomposing into 5 dispatch-spawns would have conflicted and cost ~5x; collapsing to one developer spawn + manager-driven per-stage record-result (each verify_command actually run) kept the spine honest at lower cost. Generalizable: when plan stages share a file and the graph linearizes them, prefer one spawn over per-stage spawns.
