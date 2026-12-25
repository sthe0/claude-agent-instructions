---
name: options-recalled-from-known-mechanisms-cluster-on-known-axes
guidance: "A list built from familiar mechanisms can overlook independent choices. Reconstruct the goal before comparing alternatives."
description: An option set produced by recalling mechanisms one already knows varies along the axes those mechanisms already occupy and misses options on axes no recalled mechanism sits on.
type: reference
schema: regularity/v1
generality: 3
induced_from: [coordinator-pitfalls, 2026-06-26-critique-primitive-unifies-conflict-and-principle]
created: 2026-10-27
last_modified: 2026-12-24
last_verified: 2026-10-27
---
# An option set produced by recalling mechanisms one already knows varies along the axes those mechanisms already occupy and misses options on axes no recalled mechanism sits on

## Regularity

An option set produced by recalling known mechanisms clusters on the axes those mechanisms already occupy: the options differ in implementation detail along one or two familiar dimensions (which store, which hook, which file) and leave out whole regions of the design space — passive mechanism against active agent, per-item against batch, mechanical precedence against a synthesized invariant — on which no recalled mechanism happens to sit. Options derived from the function the solution must serve vary along those missing axes as well, because the function does not inherit the recalled mechanisms' shared assumptions.

## Generality

Level 3 — ranges over any design or architecture question answered by enumerating alternatives. It is not claimed for a question whose option space is closed by an external specification (a protocol that admits exactly three modes).

## Refutation

A run of design questions on which a recalled-mechanism option set and a function-derived option set covered the same axes, or on which the recalled set contained the eventually chosen option every time, would show the clustering does not occur for that kind of question.

## Induced from

- [[coordinator-pitfalls]] — "Enumerated variants … from the familiar passive-mechanism catalog only …
  omitting active-agent variants and the cadence axis."
- [[2026-06-26-critique-primitive-unifies-conflict-and-principle]] — the consensus-architecture task
  where the passive-only option set was corrected; the unlock was deriving options from the one
  critique primitive (commonality/difference) instead of a mechanism list.
