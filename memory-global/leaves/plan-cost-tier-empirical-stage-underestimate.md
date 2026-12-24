---
name: plan-cost-tier-empirical-stage-underestimate
description: "Account for repeated measurements, live checks and reviews in stage estimates. Split independent deliverables when one tier hides the real cost."
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-stage-bundling-several-independent-units-of-work-costs-more-than-any-single-cost-tier-prices, regularity:effort-divergence-trigger, regularity:agentctl-acceptance-judge-gate]
created: 2026-08-25
last_modified: 2026-12-24
last_verified: 2026-12-24
grounding_judged: a1f61519aba13c3ea080eabcce96513d75f694b5d6f1359c07ab9dd4176349a1
---

# Plan cost_tier underestimates a multi-slice stage

## Difficulty

To achieve an effort-divergence trigger that fires only on a genuinely wrong
norm (not on every ordinary stage), a plan's `cost_tier` must price what a
stage actually costs in active wall-clock. A stage whose material work is a
real empirical measurement — running a multi-variant campaign against a live
or in-process harness, waiting on results, then clearing its own
acceptance-judge or plan-review rounds — costs far more than a stage that
only edits code and runs a fast unit test, even though both look like one
plan step. Pricing both at `"medium"` (`effort-stage-minutes-medium` = 25
active minutes) understates the empirical stage by an order of magnitude and
manufactures a spurious effort-divergence firing once the real number lands,
forcing a `declare → investigate → critique → replan` cycle to correct an
estimate that a slightly more careful authoring pass would have gotten right
the first time.

## Principle

For stages measured against their declared budgets, include the active time of repeated runs and the possibility of a second observation and review when acceptance is judged. Check the tier against the planned number of controls. Split independent deliverables when their combined verification work exceeds a single stage budget. This keeps the estimate meaningful for diagnosing genuine overruns.

## Goal class

plan cost estimates that match the stage's actual active wall-clock

## Grounded in

- [[a-stage-bundling-several-independent-units-of-work-costs-more-than-any-single-cost-tier-prices]]
- [[effort-divergence-trigger]]
- [[agentctl-acceptance-judge-gate]]

## Current guidance

Estimate the actual control runs in the intended environment. Compare projected active time and spend with the current stage budget. Use the live ledger to distinguish planning from an active stage. The November example below predates per-segment accounting.

The current `cost_tier_floor_advisories` in `scripts/agentctl/plan.py` suggests `large` for `acceptance_review` and at least `medium` for a declared negative control or recognized test runner when a tier is declared. This advisory does not impose a spending cap. The examples below illustrate sizing choices in their own plans.

## Historical examples and sizing heuristics

At plan-authoring time (`planner`, or the root when refining a plan
in-thread), tier a stage `"large"` — not `"medium"` — when its material work
is any of: a multi-variant or multi-repeat measurement campaign (prompt
variants, model comparisons, A/B-style runs) against a real harness (live
HTTP or in-process replay); a stage whose `criterion_type` is
`acceptance_review` and therefore carries an automatic judge-verdict gate
that can bounce and require a strengthened observation; or a stage expected
to accumulate its own mandatory `plan_review` rounds. `"medium"` stays
correct for an ordinary code-change-plus-test stage, even a substantial one.

Concretely observed this session (`de495-fix-codeact-multiblock`,
`ed1e2dd0-8dec-4a05-a802-710612808849`): a stage testing 6 prompt-wording
variants × 3 repeats × 30 in-flight requests, gated by an acceptance-judge
verdict, was priced `"medium"` (25 min) and actually cost most of a 647-minute
session — triggering the effort-divergence mechanism twice on the
`wall_clock` scale before the tier was corrected to `"large"` for it and for
the two other not-yet-run stages sharing the same risk class (a real
external-API/in-process empirical measurement). A pure code+test stage in
the same plan, correctly priced `"medium"`, passed with no divergence at all
— the gap is specifically the empirical-measurement-plus-gate shape, not
plan size in general.

This is a **forward-looking authoring heuristic**, not a retroactive fix: a
stage that already passed keeps its recorded tier (its actual cost is
already folded into the session's measured actuals, not into a forward
estimate) — only not-yet-executed stages of the same risk class get bumped.

## Second risk class: the multi-slice engine-rewrite stage — tier bump does not fix it

A different failure mode shares the same root cause (a stage's material
bundles several independently-costly units of work priced as one) but does
**not** respond to the empirical-stage remedy above. A stage whose
`Procedure:` enumerates several genuinely independent engineering slices —
each touching a different file/subsystem, each separately verifiable — plus
a from-scratch cross-cutting test suite, is not "one large stage"; it is
several stages wearing one `cost_tier` label. Bumping the label to `"large"`
buys a bigger budget window, but the work itself does not compress: a
one-shot dispatch still has to do the slices in some order, and whichever
slice is scoped/researched first consumes the window regardless of the
label above it.

Concretely observed (`review-prompt-fit`, session `core-wholeplan-review-fix`,
stage 2, "Engine: topo unit records … scoped discharge … read-only walk …
plan-review-compose"): the stage's own `Procedure:` already enumerated 9
steps across two files (`cli.py`: scope parsing, RECORDING, OVERRIDE,
PRIOR-PASS BRANCHING; `gates.py`: SCOPED DISCHARGE, WALK, COMPOSE; plus two
new subcommands, an `improvement-scan.py` detector, and a from-scratch test
file covering 22 named scenarios), tiered `"large"`. One full large-tier
dispatch (2373047 ms, $11.25 — already above the tier label) delivered only
step 1 of 9 (the STATE/data-model slice), correctly and completely, then
returned `INCOMPLETE:` with the developer's own explicit assessment that the
tier was underestimated for the scope. The tier was already the ceiling of
the escalation ladder in this leaf's first risk class — there was nowhere
higher to bump it.

**Guidance:** at authoring time, count the `Procedure:` steps and the files
they touch. When a stage's material spans **≥2 files/subsystems with ≥3
independently-verifiable slices**, or pairs such a rewrite with a
from-scratch test suite covering a double-digit number of named scenarios,
do not price it by tier at all — **decompose it into separate stages** along
the natural slice boundaries (one file/subsystem group per stage, tests
alongside the code that satisfies them), each independently dispatchable
and independently verifiable, with `depends_on` chaining them in sequence.
The tier ladder (small/medium/large) is calibrated for *one* coherent unit
of work; it has no rung for "several units bolted together," and treating a
bundle as if a bigger label could cover it just defers the discovery of the
mismatch to a live dispatch's `INCOMPLETE:` return instead of catching it on
paper.

## Historical case from November 2026

Observed 2026-11-12 (a ticket porting a retrieval prototype into a worker,
plan r25, stage 51 "one-session live run of PR 2 at its restacked head"): the stage was tiered `"small"` (10
active minutes) though it is exactly the first risk class above — a live
run against a real harness, gated by a measurable verify plus an
acceptance-judge pass, plus judge scripts that each run for more than
100 s. It fired `wall_clock` at 146 vs 35 min. Two contributors, one new:

1. **Mispricing (repeat of risk class 1).** The live run itself was 2
   attempts; the cost was the checks around it (a dry run refused on a
   missing config env, a judge-script bug — a module constant reused
   under the same name, shadowing the one the docs check read — found and
   fixed mid-stage, the slow judges re-run) and the acceptance judge
   bouncing the first observation for not naming each expected check.
2. **Planning billed to an executing stage (new).** While stage 51 was
   ACTIVE, three draft replans (r26–r28) for an alternative data source
   were authored and put through three thinker review rounds; the user
   then chose the original local source and the drafts were dropped. The
   effort window is per stage, so the whole planning loop was billed to a
   `"small"` execution stage.

The recorded lesson was to include surrounding verification and clarify any material choice before investing in alternatives. For a current plan, inspect actual segment attribution first and use the sizing criteria above.

## See also

- [Cost-tier floor advisory](../../scripts/agentctl/README.md#cost-tier-floor-advisory) — `submit-plan` now names a stage whose `cost_tier` is below the floor its typed fields set; advisory only.
- [[effort-divergence-trigger]] for the active segment, retier records, thresholds and ownership of decisions.
- [[policy-effectiveness-tracking]] — where estimate-vs-actual is supposed to
  be recalibrated across sessions, this leaf's actual feedback loop.
