---
name: effort-divergence-trigger
description: "Check the live segment, multiple and floor. A passing stage settles. Distinguish spend and time decisions from the task's replan limits."
review_sources: [config.md, scripts/agentctl/effort_segments.py, scripts/agentctl/effort.py, scripts/agentctl/cli_common.py, scripts/agentctl/cli_results.py, scripts/agentctl/cli_replan.py, scripts/agentctl/cli_session.py, scripts/agentctl/README.md]
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: doc
given_source: scripts/agentctl/README.md
created: 2026-08-05
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Effort divergence during planning and execution

## Current guidance

Inspect the active segment, its actuals, estimates, recent decisions and the engine's directive. Use `agentctl effort-check` as a read-only report. Identify which decision is open before retrying a command. Keep the task identity and history intact.

- **Live spend or time overrun.** Check both the configured multiple and the minimum excess on the same scale. Identify the cause and options, then give the user the figures and the decision about continuing, revising or abandoning. A live spend or time alert blocks self-approval and self-grants. Acknowledging an alert alone may leave the session in diagnosis.
- **Passing stage.** A passing result settles the stage. A high observed cost can produce a retier record for future estimates. A pre-existing open alert can still block recording the pass. Check that blocker separately.
- **Replan count.** On an order with a user-approved version, the coordinator can address its own planning error within the approved boundary. Declare the post-alert difficulty, investigate, critique the concrete difference, normalize as required and prepare a real correction. Use `agentctl fire-acknowledge --by agent --decision revise` only if the engine allows it. An agent cannot choose on the user's behalf to abandon or expand scope.
- **Replan ceiling.** The count that blocks a replan and the alert requiring acknowledgment are separate. At the ceiling, a permitted continuation needs `agentctl replan --plan <path> --renegotiation-decision continue --renegotiated-by <actor> --renegotiation-note <reason>`. For a simultaneous ceiling, follow the combined directive and supply the same candidate to `agentctl fire-acknowledge --by agent --decision revise --continue-plan <path>`. A refusal requires addressing the stated condition or obtaining the actual customer decision. Keep review, approval and the limit since the user's last decision intact.
- **Reopening.** For an authorized return to a resolved order, use `agentctl reset --session <id> --task <slug> --reopen-reason <reason>` with the original task slug. The engine compares `--task` to the previous `task_id` exactly. Renaming the same order makes it appear new and bypasses the reason and reopen limit checks. Preserve its identity and history. When required, `--reopen-user-decision` must reflect a decision the user actually made.

## Difficulty

A whole-task total alone can hide a costly planning phase or a single stage running far beyond its estimate. Replanning without identifying the cause can repeat the same work.

## Regularity

In the current agentctl segment ledger, planning is measured from classification. Spend and active minutes for planning and each live stage are compared with the segment's own budget at specified judging acts. A scale can fire when both the multiple and its excess floor are reached. A passing stage settles without raising a new spend or time fire, and can record a retier at the multiple alone. Stage budgets depend on declared cost tiers and therefore on the planner's estimate. Linked descendant effort contributes to actuals. Replans have a separate count across sessions of the task. Interaction counts are recorded without gating. The segment comparison does not impose a review-round limit. A migrated session can temporarily retain a whole-window comparison.

## Given

Given from doc: `scripts/agentctl/README.md`, [Per-stage rule](../../scripts/agentctl/README.md#per-stage-rule-558). The observations are also testable in `scripts/agentctl/effort_segments.py`, `scripts/agentctl/cli_results.py` and `scripts/tests/test_effort_segments.py`.

## Refutation

A current non-migrated session in which planning remains unmeasured, a live spend fire occurs below either threshold, or a passing result itself raises a new spend fire would contradict the rule. A separate review-round release or a pre-existing blocker does not establish such a counterexample.

## Per-stage rule

- The planning segment has a fallback estimate until an agreed planning estimate replaces it. Stage identity, including continuation across a replan, matters more than the displayed stage number. Closing has its own accounting.
- Spending includes linked descendants. Active minutes are different from elapsed time. The ledger can book late rows to the segment responsible for them. The estimates, actual costs and subscription usage answer different questions.
- User decisions can close an accounting period. Self-approved replans preserve the active period for a continuing stage. Consult [the threshold definitions](../../config.md) for the applicable multiple, floors, replan and review limits.
- A replan within scope can still require review. Read the actual engine decision, including any decision that crosses the configured backstop. Never infer approval from a prior attempt or from the numbers alone.

## Earlier observations

**Whole-plan spend and wall-clock comparison.** Superseded for these two scales by the per-stage rule outside the migration window.

The August and September 2026 investigations uncovered costs hidden before approval, repeated replan alerts and a gap between acknowledgment and leaving diagnosis. The old whole-plan calculation compared post-approval totals against the plan estimate. It is relevant to historical data and the migration window. Its old rule about a passing stage initiating diagnosis does not apply to a current segment.

The December 2026 investigation reproduced a combined planning alert and replan ceiling. The bounded revision route is exercised by `scripts/tests/test_replan_autonomy_boundary.py`. Diagnose from the live session because the route depends on the open record, the approved order and the actual correction.

## See also

- [[function-place-difficulty]] for identifying the missing assumption behind an overrun.
- [[policy-effectiveness-tracking]] for the feedback loop using recorded effort.
- [[plan-cost-tier-empirical-stage-underestimate]] for repeated errors in stage estimates.
- [[2026-08-17-diagnosing-has-no-exit-to-the-customer]] for the earlier difficulty of reaching the customer from diagnosis.
