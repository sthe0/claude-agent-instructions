---
name: stage-spend-estimate-from-verification-load
description: A developer stage whose method mandates a mutation catalogue and repeated mask-filter suites burns 6-8x the medium tier's dollar label — derive the stage's cost estimate from its verification load and declare a large tier, not the flat medium label
type: feedback
created: 2026-12-11
last_verified: 2026-12-11
---

**Why:** Two same-day spend fires (2026-12-11, two different internal-tracker tickets in the same corporate VCS monorepo) on verification-heavy developer stages priced at the medium tier label ($3): realized stage spends of $24.20 (ticket A, stage 1, x8.07) and $19.63 (ticket B, stage 5, x6.54) — both blocked a passing `record-result` until acknowledged. In both the wall-clock estimate was honest (ticket B's stage came in at 24.7 of 25 budgeted active minutes); only the dollar estimate was wrong. The tier label prices a typical stage, while the plan's own method mandates the cost driver: each mutation-catalogue entry is a separate red/green test cycle, each named test a separate mask-filter run, each iteration re-reading long `ya make` output — expensive model-inference minutes the flat label never counted.

**How to apply:** While drafting a stage whose method contains a mutation catalogue, a negative control, or more than ~3 named-test verification cycles, derive the dollar estimate from the verification load instead of taking the medium tier label: count mask-filter cycles + mutation red/green pairs + full-suite runs, price each from the telemetry of earlier stages of the same plan (or use the large tier label as the floor), and set the stage's declared tier/estimate accordingly (`effort-stage-minutes-large` for the wall-clock axis). The rule part — count the mandated verification invocations before pricing the stage — is decidable at plan-drafting time; the perception part (per-cycle cost from telemetry) stays with the planner.
