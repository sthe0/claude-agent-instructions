---
name: wall-clock-deadline-tests-flake-under-cpu-oversubscription
guidance: "A busy host can cause deadline tests to fail without a code change. Check load and repeat under comparable conditions before assigning cause."
description: Verify legs carrying hard wall-clock-deadline tests flake probabilistically under CPU oversubscription with the code unchanged; fire them only in a load-gated calm window (5-min loadavg <= nproc)
type: reference
schema: regularity/v1
generality: 1
induced_from: []
rule_derived: "written from the session-retrieval quota-window task's engine difficulty record (three timing-sensitive tests red across three runs of one frozen verify leg on an unchanged tree, 5-min loadavg 30-36 on 12 cores, 2026-12-13) and a parallel deploy-readiness task's load-gate decision; no experience leaf backs it yet - the task is unresolved, so an experience source, when one appears, supersedes the rule mark"
introduced_by: retrieval-quota-window-reclosure
domain: verification
created: 2026-12-13
last_modified: 2026-12-24
last_verified: 2026-12-13
---

# Wall-clock-deadline tests flake under CPU oversubscription

## Regularity

A verify leg whose tests enforce hard wall-clock deadlines — Go test timeouts (the retrieval package's 3s deadlines), a Temporal in-process harness that needs real CPU to advance its timers, in-place mutation rebuilds under FUSE — flakes probabilistically when the machine is CPU-oversubscribed, with the code unchanged. On the0.klg (12 CPUs) at 5-min loadavg 30-36 a CPU-second stretched to ~3 wall-clock seconds, and three different tests went red across three runs of the same frozen leg on the same unchanged tree: the m6 pristine path (TestReviewFixMutationCatalogue), a mutated-build escape (TestStashWriteAdmitted — a stale binary from a 176 s starved rebuild escaping the negative control), and a 3s-deadline panic (TestJevSentinelToken). The engine's record-result design amplifies the dice: every attempt re-runs the whole frozen leg (positive leg and negative control), and no green cache is written until the acceptance judge passes in the same call — so a judge-blocked or flaked attempt re-rolls every timing-sensitive test. The norm (re-norming, destination=method): such a verify leg or record-result attempt fires only inside a load-gated calm window — 5-min loadavg <= nproc (12 on the0.klg). Gate the launch, not the retry. A <=8 gate from the parallel deploy-readiness task proved unreachable in practice: hung foreign ymake renderers hold a permanent floor around 8.

## Generality

Level 1 — bounds the machine (the0.klg, a shared 12-core host that other sessions' suites oversubscribe) and the test class (tests carrying hard wall-clock deadlines or real-timer harnesses; slow in-place rebuilds under FUSE). Not claimed for deadline-free CPU-bound tests, nor for a machine whose load the agent fully owns, nor for a flake that reproduces at loadavg below nproc.

## Induced from

No leaf: both sources are session records, not recorded experience. The quota-window task's engine difficulty record (2026-12-13) contributes the observed mechanism — three distinct tests red across three runs of one frozen leg on an unchanged tree at 5-min loadavg 30-36 on 12 cores, closed as cause flaky_or_loaded_verify with failure-address resource, its normalization factor recorded level=leaf destination=method. A parallel deploy-readiness task contributes the gate calibration — its stricter <=8 load gate proved unreachable because hung foreign ymake renderers hold a permanent floor around 8, so the gate sits at nproc instead. An experience leaf, when the task resolves and records one, supersedes the rule mark.

## Refutation

A frozen leg fired at 5-min loadavg <= nproc that still flakes on timing alone (same test, calm window, unchanged tree) would refute the gate's sufficiency — the tests would be too brittle for any window and the fix would belong in the tests, not the schedule; a flake reproducing reproducibly at load well below nproc would refute the oversubscription cause itself.