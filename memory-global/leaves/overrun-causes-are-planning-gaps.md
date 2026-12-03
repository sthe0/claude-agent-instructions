---
name: overrun-causes-are-planning-gaps
description: "An overrun/fire explanation must be a planning-and-estimation-gap analysis (six questions, facts from engine state), answered before the user-facing ask — never an expense inventory"
type: feedback
created: 2026-12-03
last_verified: 2026-12-03
---

When reporting an effort overrun or a broken plan — especially at an effort-divergence fire, whose wall-clock decision is the user's — the «cause» is a gap in how the plan and its estimate were built: which premise I failed to observe before writing the plan, why the estimate was not derived from the actual structure of the work, and which process arrangement produced the gap. A list of what the money bought (fix rounds, live runs, repeated reviews) is an expense inventory, not a cause; re-pricing the remainder by a multiplier from one stage repeats the same defect — the figure is again not derived from how the work operates.

**Why:** three repeats, each caught by the user. 2026-11-20 (cognition-opencode, stage 1): «это не причины перерасхода, это опись того, куда были потрачены деньги. Причинами должны служить выявленные пробелы в том, как ты строил план и оценивал трудозатраты». 2026-12-01 (same task, stage 6): the task is to understand «что именно в наших процессах устроено таким образом, что оценка расхода делается неадекватной, а план — дефектным». 2026-12-03 (disk-guard-remainder, stage 2 — 88.75 min actual against a 10-min label estimate): at the fire ask I again opened with the expense inventory; user: «ты снова вместо анализа проблем планирования и оценки проводишь учёт перерасхода».

**How to apply:** before the fire ask (or any overrun report), answer each of the six with a fact, then name which remaining stages stand on the same gaps — only then give a new estimate, with a source per figure:

1. Which premises about the object was the plan built on, and which had I not observed before writing it (was cheap recon possible)?
2. What was the estimate derived from — a size label (`cost_tier`, assuming «every step passes first try») or the measured duration of the verify chain the stage actually runs?
3. Did the executor know the rule the reviewer would judge by, or learn it from remarks?
4. What does a fix round actually cost (a fresh executor starts clean — a round costs as much as a first pass)?
5. Were the checks and controls run in engine form before execution — and was the unit cost of each real run measured before the fan-out?
6. Which process arrangement produced the gap — where does the engine take its estimate, where does the rule live, what reminds the agent of it at fire time?

Take spend and wall-clock figures from the engine state (`effort_actuals`, `effort_baseline`, the fire record), never from memory. Answer all six BEFORE asking the user the continue/revise/abandon question — the analysis is the input to that ask, not an appendix after it. Known structural remedy (agreed 2026-12-01): [[core-effort-estimate-from-verify-next-task]] — budget a stage from its verify duration × rounds, carry the cause in `fire-acknowledge`, review before expensive runs. Full per-task history and the six-question wording as first given: the leaf of the same name in the originating project's agent-memory store (project scope, recorded with that project's resolved-task experience).