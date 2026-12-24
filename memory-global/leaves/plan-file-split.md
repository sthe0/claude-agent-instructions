---
name: plan-file-split
description: "For large TOML plans, externalize a long field or convert a copy with the supported tools. Keep the references, dependencies and approval state intact."
review_sources: [docs/adr/0012-hypertext-plans.md, scripts/agentctl/cli_plan.py, scripts/agentctl/plan_convert.py]
type: reference
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-10-15
---

# Large plans and external references

## Current guidance

Use [ADR-0012](../../docs/adr/0012-hypertext-plans.md) for TOML plans with hash-pinned references. Check whether the problem is a long field, an oversized stage or the total plan. Keep a small plan in one file when it fits.

- For an authorized field move on an editable plan, `agentctl plan-externalize --plan <path> --stage <index> --field <name>` moves one stage string field. Check the resulting references and the resolved plan.
- To inspect a conversion without changing a registered plan, `agentctl plan-convert --plan <old> --out <dir>` writes to a separate output directory. Inspect the report, resolved content and dependencies. A stage that is still too large may require a substantive revision.
- Live conversion changes the registered plan. Check the order and session state first. A conversion that requires new dependencies needs the applicable plan revision process. Do not rewrite the registered path by hand.

## Historical evidence

The Markdown planner once split plans into an index and one file per stage to limit re-reading. The full worked layout remains in this file at Git revision `309581c6`. The separate Linux argument-length incident was fixed by sending the prompt through standard input (`5d96cd6`). A large argument failure alone does not justify changing the plan structure.
