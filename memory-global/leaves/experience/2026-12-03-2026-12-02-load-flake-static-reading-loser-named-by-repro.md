---
name: 2026-12-03-2026-12-02-load-flake-static-reading-loser-named-by-repro
guidance: "Reproduce the full load with instrumentation that identifies the losing operation before choosing a fix from a static reading."
description: Two successive static code readings each named a wrong fix site for a delivered concurrency test load-flake (the second provably a no-op through an existing error-code bridge); the first instrumented full-package run observed the actual loser - a commit-fence Conflict wrapped non-retryable at the pool store Commit site.
type: reference
schema: difficulty/v1
generality: 0
generalized_into: [static-root-cause-chain-is-a-hypothesis]
resolution_confirmed_by_user: "the0, r14 order agreement 2026-12-02 (root cause accepted as an observed mechanism, not a hypothesis)"
refs: [a-fix-at-the-failing-site-leaves-siblings-of-the-same-form]
created: 2026-12-03
last_modified: 2026-12-24
last_verified: 2026-12-03
---

# A load-flake root-caused twice by static reading was wrong both times; the first instrumented full-package repro run named the real loser

## Difficulty
A load-flake of a delivered concurrency test was root-caused twice by static code reading, and both readings were wrong in the same way: each asserted a causal chain from the recover() defer through ErrInterrupted to a non-retryable session end, and each fix was authored against that reading without ever observing the failing value at runtime. The second reading was additionally a provable no-op: the recognition it proposed at the lock-conflict return sites already existed one call earlier in the error-code helper, which bridges the localstorage conflict code before the typed branches. The actual loser, first observed on the sixth repro run, was a localstorage commit-fence storage.Conflict wrapped into the deliberately non-retryable CommitError at the pool store tx.Commit() site - a path the static analysis had dismissed as safe because a commit error must be unknown-outcome.

## Order & criterion
Fix the load-flake in-task (the0, 2026-12-01): keep the delivered concurrency test and repair it at the true failure site rather than quarantining it, then continue the session-retrieval parallelization work on the same branch.

**Acceptance check:** Six consecutive full-package --race runs green on both concurrency tests, plus the four-package gate green - the same re-verification form that had caught the flake.

## Contexts

### 2026-12-03 — initial
- Where it arose: The session-analysis retrieval parallelization task (ticket key in project memory), during re-verification of a delivered concurrency test: one red window in a four-package run under load average 7.7-10.7.
- Working plan: Widen after four green isolation runs: the single-test isolation form stayed green, so the repro was widened to the discriminating form (full-package with the race detector, no test filter) with the suspect paths instrumented. The sixth instrumented run caught a commit-fence Conflict wrapped non-retryable at the pool store Commit site; the fix marks exactly that wrap retryable (a recognition change at the observed site only) and adds recovered-value warnings in both recover() defers.

## Cost
About half a day of repro runs plus two review rounds before the first real observation; the observation itself cost one instrumented run.

## Self-critique of the agent system
The observation gate should have opened at the first failed static reading: the second reading was trusted after the first was wrong, instead of instrumenting the failing value then and there.
