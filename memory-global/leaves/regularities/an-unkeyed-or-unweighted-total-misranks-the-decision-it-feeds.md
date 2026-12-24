---
name: an-unkeyed-or-unweighted-total-misranks-the-decision-it-feeds
guidance: "A total can mislead if the units differ from the decision, events are double counted or the data cannot be linked to the task."
description: A measurement counted in a unit other than the decision's (raw tokens for a cost decision), counting events more than once, or lacking a key to the thing decided about ranks the alternatives differently from the decision's real unit, however accurate its totals.
type: reference
schema: regularity/v1
generality: 2
induced_from: [2026-08-20-transcript-token-accounting-must-be-price-weighted, 2026-06-29-cost-tracking-three-levels-attribution, 2026-07-03-quality-regression-tracking-instrument, de614-round6-replan-pair-telemetry]
created: 2026-10-27
last_modified: 2026-12-24
last_verified: 2026-12-16
---
# A measurement counted in a unit other than the decision's (raw tokens for a cost decision), counting events more than once, or lacking a key to the thing decided about ranks the alternatives differently from the decision's real unit, however accurate its totals

## Regularity

A measurement whose unit is not the unit of the decision it feeds — raw tokens where the decision is about cost and token classes are priced differently — ranks the alternatives differently from that unit; one that counts an event in several places inflates what it counts; one whose observations carry no key to the thing the decision is about (the stage, the plan, the revision) cannot attribute its totals to any alternative. Each of these defects leaves the totals accurate while the decision drawn from them is wrong.

## Generality

Level 2 — ranges over measurements built to inform a choice. It is not claimed for a measurement kept only as a record with no decision attached.

## Refutation

A decision observed to rank its alternatives identically under the unweighted and the decision-unit measure, and under keyed and unkeyed observations, across many uses would show the misranking does not occur for that decision.

## Induced from

- [[2026-08-20-transcript-token-accounting-must-be-price-weighted]] - duplicate usage rows and unweighted token counts inverted the ranking of remedies.
- [[2026-06-29-cost-tracking-three-levels-attribution]] - cost records not keyed by stage or plan could not be folded upward.
- [[2026-07-03-quality-regression-tracking-instrument]] - quality ratings with no link to the instruction revision could not name a commit range to blame.
- [[de614-round6-replan-pair-telemetry]] - a replan counter keyed to what moved while the budget decision was about planning corrections: a pre-agreed round's pair receipts crossed the absolute ceiling and re-fired the scale; totals accurate, ceiling decision wrong.
