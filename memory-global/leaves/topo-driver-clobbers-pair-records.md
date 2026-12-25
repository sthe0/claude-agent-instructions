---
name: topo-driver-clobbers-pair-records
description: "Review a stage-free order draft via plan-review-topological.py (unit:base, scope=order). A staged file is a plan. Check its identity before review."
review_sources: [scripts/plan-review-topological.py, scripts/agentctl/cli_review.py, scripts/tests/test_order_base_review.py]
type: feedback
created: 2026-12-18
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Choose the right review for an order draft

## Current guidance

Inspect the actual TOML before updating a session's reviews.

1. For a valid draft with an order and no stages, follow [the planner's order route](../../skills/specializations/planner/policy.md). The driver recognizes the draft, walks only `unit:base` and records `agentctl plan-review --scope order`.
2. A file containing `[[stage]]` blocks is a plan candidate even when someone calls it a draft. If the task is to review only the order, prepare the valid stage-free document first.
3. For a staged plan verify the active session, plan path and revision. Reviewing the wrong staged file can replace pair records with matching names. Check `agentctl plan-review-compose` against the intended plan before relying on its results.

## Incident in December 2026

A four-stage file described as a draft was reviewed in the session of a five-stage plan. Eleven of sixteen review records were reported lost. This explains the need to check the file's contents. The earlier blanket ban on reviewing drafts was too broad.

See [driver detection](../../scripts/plan-review-topological.py) and [order review tests](../../scripts/tests/test_order_base_review.py).
