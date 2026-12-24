---
name: overrun-causes-are-planning-gaps
description: "Explain the overrun using the active segment and its estimates. Check planning gaps, retry costs and external causes before proposing the next step."
review_sources: [CLAUDE.md, scripts/agentctl/effort.py]
type: feedback
created: 2026-12-03
last_modified: 2026-12-24
last_verified: 2026-12-03
---

# Diagnosing an effort overrun

## Current guidance

Identify the segment, measured amount, baseline, unit and triggering condition. Inspect `agentctl effort-check` and the underlying evidence. A spend breakdown shows where effort went. Establish why it exceeded the estimate, including external changes or failures. If evidence is incomplete, mark the cause as uncertain.

Follow [[effort-divergence-trigger]] for the applicable response. For a spend or time alert present the causes, remaining risks and options before the user's decision. A replan-count alert has a separate procedure. Distinguish provider quota from local estimates.

**Why:** three repeats, each caught by the user. 2026-11-20 (cognition-opencode, stage 1): «это не причины перерасхода, это опись того, куда были потрачены деньги. Причинами должны служить выявленные пробелы в том, как ты строил план и оценивал трудозатраты». 2026-12-01 (same task, stage 6): the task is to understand «что именно в наших процессах устроено таким образом, что оценка расхода делается неадекватной, а план — дефектным». 2026-12-03 (disk-guard-remainder, stage 2 — 88.75 min actual against a 10-min label estimate): at the fire ask I again opened with the expense inventory; user: «ты снова вместо анализа проблем планирования и оценки проводишь учёт перерасхода».

## Six diagnostic questions

Use evidence for each applicable question. Identify the remaining stages exposed to the same cause and state the basis for any revised estimate.

1. Which premises about the object was the plan built on, and which had I not observed before writing it (was cheap recon possible)?
2. What was the estimate derived from — a size label (`cost_tier`, assuming «every step passes first try») or the measured duration of the verify chain the stage actually runs?
3. Did the executor know the rule the reviewer would judge by, or learn it from remarks?
4. What did each fix round cost, including setup, retries and checks?
5. Were the checks and controls run in engine form before execution — and was the unit cost of each real run measured before the fan-out?
6. Which process arrangement produced the gap — where does the engine take its estimate, where does the rule live, what reminds the agent of it at fire time?

Measure the current verification path and estimate the number of rounds before reusing a figure from an earlier project.
