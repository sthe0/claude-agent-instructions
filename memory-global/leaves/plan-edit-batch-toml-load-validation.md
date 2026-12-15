---
name: plan-edit-batch-toml-load-validation
description: After any edit batch on a plan file, run a TOML load check (parse + digest) before the next review spawn or plan-review record — a paid review on unloadable bytes cannot bind and burns the round budget.
type: feedback
created: 2026-12-15
last_verified: 2026-12-15
---

The difficulty it removes: a 2026-12-15 plan-review cycle on a live task's r7 plan revision (the internal ticket key stays out of this shared memory) — a review-fix edit batch embedded raw ASCII `"` quotes inside a TOML basic string (stage 8 `method` step 14), so round 2's paid thinker pass could not even be recorded (`agentctl plan-review` rejected the file at line 441), a second paid round (round 3) re-passed the escaped bytes, and the review-round budget exhausted (6 > `effort-replan-absolute` 5) so the recorded bound pass could not clear the gate without a full difficulty cycle plus an agent-authored override.

**Why:** the plan-review gate binds a verdict to bytes the engine must be able to load (a digest-matched pass). A root-authored edit batch that lands after the last validation pass ships unknown-validity bytes to a paid spawn; the reviewer reads prose and will pass un-loadable bytes, wasting the round.

**How to apply:** after ANY edit batch on a plan file under `~/.claude-agent/plans/` — initial authoring, review fixes, grant widenings — run the load validation before the next review spawn or `plan-review` record: `python3 -c "import tomllib; tomllib.load(open('<plan>','rb'))"` plus `sha256sum` for the digest the reviewer will bind. Escaping convention in plan files: embedded ASCII quotes in TOML basic strings as `\"` (r6 of the same task carries 8 precedents). Structural home candidate, not yet normed: the planner policy's validation section — a one-sentence extension covering post-submission edit batches (the existing norm validates only at spawn time); file as a self-improvement Beat 1 on recurrence.