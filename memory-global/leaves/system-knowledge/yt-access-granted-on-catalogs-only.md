---
name: yt-access-granted-on-catalogs-only
description: "Check the grant boundary before placing outputs. If access covers an entire catalog, keep shareable artifacts separate from restricted data."
type: reference
created: 2026-12-08
last_modified: 2026-12-24
last_verified: 2026-12-08
---

# Sharing outputs when access covers a catalog

> **Difficulty.** Sharing a single output can expose its neighbors when the permission applies to the whole catalog.

## Current guidance

Check the effective policy of the target storage and the intended audience. If a grant covers a whole directory, choose separate locations before writing public and restricted data. Verify that the export itself is safe to share. Changing access or publishing data requires authority for that action.

## Historical evidence

In the December 2026 example the access process issued grants on whole catalogs. The restriction described that process. Other installations may offer different controls.

Applied instance: a 2026-12 search-quality measurement plan (stage 1) — the masked retrieval JSON goes to its own sibling catalog of the raw `//home/session-analysis/_retrieval-output`, with an invariant "public and raw outputs never share a YT directory". The planner-side rule lives in `skills/specializations/planner/policy.md` § Output-artifact placement review.

> verified by: user statement at the plan-approval gate, 2026-12-08 — «доступ в YT не может выдаваться на отдельные файлы, он выдаётся только на YT-каталоги целиком».
