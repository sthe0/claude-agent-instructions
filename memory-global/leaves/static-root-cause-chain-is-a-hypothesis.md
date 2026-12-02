---
name: static-root-cause-chain-is-a-hypothesis
description: A static code-reading causal chain is a hypothesis, not a root-cause finding - gate the fix site on a runtime observation of the actual failing value
type: reference
created: 2026-12-02
last_verified: 2026-12-02
---

**Difficulty.** In the session-analysis retrieval task (2026-12; ticket key in project memory) a load-flake of a delivered concurrency test was root-caused twice "by code reading": two successive plan revisions each asserted a static causal chain (Execute's recover() defer swallows a panic into ErrInterrupted, non-retryable, the session ends analysis_error) and each fix was authored against that reading without ever observing the failing value at runtime. Both readings were wrong the same way. The actual loser, first observed on the sixth instrumented repro run, was a localstorage commit-fence `storage.Conflict` wrapped into the deliberately non-retryable `CommitError` at the pool store's `tx.Commit()` site - a path the static analysis had dismissed as safe because a commit error "must" be unknown-outcome. The second reading's fix itself was a semantic no-op: the recognition it proposed to add at the lock-conflict return sites already existed one call earlier in the error-code helper, which bridges the localstorage conflict code before the typed branches.

**Guidance.** Treat a static causal chain as a hypothesis, never as a finding:

- before naming the fix site, observe the actual failing value at runtime - instrument the suspect path and run the strongest cheap repro until it fires; an isolation form that stays green is not evidence, widen to the form that reproduces (here: full-package with the race detector, no test filter, after four green single-test runs);
- falsify the chain over the FULL call path, not only the suspected branch - check what the intermediate helpers already do before proposing to teach them something;
- derive the fix, the verify grep and the negative control from the OBSERVED error, not from the reading.

**Why.** Static reading enumerates plausible candidates; only the observed value discriminates among them. The miss cost two review rounds, one no-op fix and roughly half a day of repro runs - all before the first real observation, which named the losing site in one run.

**How to apply.** When a verification failure is root-caused "by code reading", that is the moment to demand a runtime observation naming the actual losing error before the fix site is chosen. If the repro stays silent, say so explicitly and keep the observation gate open; do not convert the reading into a fix.

See also: [verify-right-axis-report-honestly](verify-right-axis-report-honestly.md), [workflow-debug-investigation](workflow-debug-investigation.md), [pre-check-review-round-budget-before-spawning](pre-check-review-round-budget-before-spawning.md).
