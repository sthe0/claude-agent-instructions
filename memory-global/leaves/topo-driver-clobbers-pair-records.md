---
name: topo-driver-clobbers-pair-records
description: plan-review-topological.py run against any non-plan document overwrites session plan_pair_reviews (single-slot, pair-name keys, no plan binding) — never point the driver at an order draft; Core fix pending
type: feedback
created: 2026-12-18
last_verified: 2026-12-18
---

`scripts/plan-review-topological.py` accepts **any** target document, and the pair-review records it writes (`agentctl-cli.py plan-review`) are stored **single-slot, keyed by pair name alone** — no binding to the session's current plan digest, no history. Pair names collide across topologies: a 4-stage order draft and a 5-stage plan share `unit:base..unit:4`, `base-1..base-4`, `3-2`. A driver run against a wrong document therefore executes a full pair topology on it and **silently destroys the live plan's review records** (the internal basket-measurement ticket, 2026-12-18: 11 of 16 r10 pair records lost in one run, ~$5 reviewer spend; recovery only from reviewer transcripts — state snapshots were 0 bytes).

**Why:** the order-review route was assumed scope-limited (`plan-review --scope order` on the CLI), but the **driver script has no order mode** — given a TOML with `[[stage]]` blocks it reviews the full pair topology; the Dec-8 order draft predates the stage-free-draft rule and silently carried 4 stage blocks.

**How to apply:**
1. Before any driver launch, verify the target document: an order draft must be `[meta]` + `[meta.order]` only — **no `[[stage]]` blocks**; the plan file must be the session's current plan.
2. Never launch the topology driver against an order draft; the order review runs via `plan-review --scope order` (or a thinker spawn), not the driver.
3. After any engine-record-writing run, check `plan-review-compose` still passes — compose is the cheap detector of record loss.

Structural fix (refuse non-plan targets in the driver / key pair records by plan digest) belongs in Core — GitHub issue to file from this leaf.
