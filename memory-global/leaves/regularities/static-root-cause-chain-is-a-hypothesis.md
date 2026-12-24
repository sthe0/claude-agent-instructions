---
name: static-root-cause-chain-is-a-hypothesis
description: A static code-reading causal chain is a hypothesis, not a root-cause finding - gate the fix site on a runtime observation of the actual failing value
type: reference
schema: regularity/v1
generality: 2
induced_from: [2026-12-03-2026-12-02-load-flake-static-reading-loser-named-by-repro]
domain: verification
created: 2026-12-03
last_verified: 2026-12-03
---

# A static root-cause chain is a hypothesis, not a finding

## Regularity

A causal chain derived by reading code is one of several plausible candidates, not the failure address: between the suspected branch and the observed failure sit error-code helpers and wrapper layers that bridge, translate or re-classify errors (here: a helper bridging the localstorage conflict code one call before the typed branches, and a commit-error wrap that the reading had classified as must-be-unknown-outcome while it in fact carried a retryable conflict). Two successive static readings of the same flake were wrong in the same way, the second proposing a recognition change that already existed one call upstream - a provable no-op. The first runtime observation of the actual failing value (one instrumented run of the discriminating repro form) named the true failing site, which no reading had suspected. Static reading enumerates candidates; only the observed value discriminates among them.

## Generality

Level 2 — ranges over verification failures root-caused by reading code in systems with error-translation layers between the suspected site and the observed failure (wrappers, error-code helpers, typed-branch re-classification). Not claimed for a failure whose site is directly observable in the error's own text, or in a system with no error-translation layer between reading and observation.

## Induced from

- [[2026-12-03-2026-12-02-load-flake-static-reading-loser-named-by-repro]] — the canonical instance: two static readings of a load-flake, one a provable no-op through an existing error-code bridge, before the sixth repro run observed the actual loser at one instrumented run's cost.

## Refutation

A root-cause chain derived purely by static reading that, without runtime confirmation, reliably names the failing site across a series of such failures — or an observed series where instrumenting the failing value never changed the fix site the reading had chosen — would refute this.
