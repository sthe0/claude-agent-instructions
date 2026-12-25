---
name: review-loop-cannot-measure-its-own-convergence
description: "Use a bounded review process with an explicit decision at the limit. Spend thresholds alone cannot tell whether another round will converge."
type: reference
schema: principle/v1
generality: 1
grounded_in: [regularity:incremental-repair-review-has-a-nonzero-finding-floor, regularity:a-review-reads-the-artifact-so-defects-in-its-fit-to-the-machinery-that-executes-it-stay-invisible-to-review, regularity:a-record-that-does-not-retain-the-variables-a-hypothesis-relates-leaves-it-unanswerable, regularity:effort-divergence-trigger]
domain: coordination
created: 2026-08-25
last_modified: 2026-12-24
last_verified: 2026-12-24
grounding_judged: f77a7fdc96541fbcd25e9699ae3ef6ac67da5b04f3f8b28b308dcdbc0e821876
---

# A review loop with a non-zero finding floor does not terminate by construction

## Principle

In an incremental review loop where each repair can introduce fresh findings, bound the number of rounds and require a recorded decision at the limit. The current agentctl segment cost thresholds and replan count cannot enforce this review limit. Use a separate round control.

Retain the revision, findings and observed outcomes across rounds before inferring why the loop is repeating. Where the proposed defect concerns execution machinery, test the actual operation. Reviewing the artifact again cannot expose a mismatch that is visible only during execution.

## Mechanisms

Four observed reasons to investigate stalled reviews

1. **Unanswerable hypothesis** — if the record retains round identity but not finding count text
   or plan bytes, any volume-law hypothesis is unanswerable, not refuted. The loop cannot tell you
   whether it is converging; only external instrumentation can. Instrument before theorizing.

2. **No verb for "study cannot be done"** — when the review vocabulary admits only *covered/cut*
   for orders and *revise/pass/override* for verdicts, a premise-invalidating finding (the study
   itself cannot proceed as specified) and an ordinary plan defect are indistinguishable: both
   arrive as BLOCKING and route to revise-and-re-review. A finding raised in round 2 was
   re-litigated for eight more rounds before being recorded as a cut.

3. **Iatrogenic floor** — repair is an authoring act at the density where authoring introduces
   defects. The finding count falls to a NON-ZERO FLOOR (measured: 79% of breakers from round 4
   onward were introduced by the immediately preceding round's own fix). A pass-required gate with
   a non-zero floor has no reachable exit. Remedy: freeze finished parts, not shrink the artifact.

4. **Artifact-to-machinery gap** — review reads the artifact; execution reads the machinery.
   Defects that exist only in the fit between them (a stage whose commit the pre-commit spine would
   refuse, a guard watching a constant rather than the live array) are invisible to review at any
   number of rounds; they surface only on first execution.

## Goal class

A plan-review, enumeration or publication loop that ends in a recorded decision at bounded cost, rather than cycling until someone abandons it.

## Generality

Level 1 — holds across a handful of sibling contexts in the agentctl review system: a 12-round
plan-review series, a 15-round independent-review series, the post-approval path where the valve
was wired only to the pre-approval path (so the counter stayed at zero on the path the difficulty
actually travels), and the enumeration axis that had the same non-terminating shape from a
structurally distinct cause. A single iteration-control pattern (pass-required gate, incremental
repair) produces the same non-termination property across each.

## Grounded in

- [[incremental-repair-review-has-a-nonzero-finding-floor]] — A review loop in which each round repairs the previous round's findings keeps producing findings at a floor above zero, because each repair is new material and each fresh reviewer applies a moving standard; the finding count does not trend to zero.

- [[a-review-reads-the-artifact-so-defects-in-its-fit-to-the-machinery-that-executes-it-stay-invisible-to-review]] for the limits of reviewing text alone.
- [[a-record-that-does-not-retain-the-variables-a-hypothesis-relates-leaves-it-unanswerable]] for evidence across rounds.
- [[effort-divergence-trigger]] for the distinction between segment costs, replans and review rounds.

## Refutation

The principle fails its goal if loops with a structural bound still end without a recorded decision — abandoned, or overridden outside the bound — or if the bound is reached so routinely that the released decision is no better informed than a stop at round one.

## See also

- [[2026-08-11-review-loop-cannot-measure-its-own-convergence]] — the generality-0 experience leaf
  among the precedents this principle is grounded in (four contexts, occurrence count ≥ `principle-promotion-threshold`).
- [Effort divergence](../effort-divergence-trigger.md) measures segment costs and tracks replans. A passing stage may record a retier. The review-round release is a separate control.
- `docs/adr/0001-consensus-architecture.md` § *Principle as a concept with a generality gradient*.
