---
name: YT access is granted on whole catalogs only, never on individual files
description: Difficulty it removes — you plan a result structure with a public (scrubbed) part and place the public file next to the raw restricted output; later you cannot grant the wider audience access to just that file. Fact — in this org, YT access is issued only on whole catalogs (directories), never on individual files/tables inside them, so the public artifact set must occupy its own catalog, disjoint from restricted data.
type: reference
created: 2026-12-08
last_verified: 2026-12-08
---

Difficulty: a plan defines a public artifact — a masked/scrubbed output meant for a wider audience — without fixing its placement relative to the raw restricted output. The implementing stage naturally writes it next to the raw data (constant reuse), and when access is later requested for the public part, there is no way to grant it: a grant on the shared catalog exposes the raw sessions too, and moving already-written data is a migration.

Fact: in this org, access in YT is granted only on **whole catalogs** (directories), never on individual files or tables inside them. Per-file grants are not an option the access-issuing flow supports.

Consequence for designing result structures, especially their public part: the public artifact set gets **its own catalog**, disjoint from restricted data, so the catalog is grantable standalone. Decide the placement at plan time, not in the implementing stage.

Applied instance: a 2026-12 search-quality measurement plan (stage 1) — the masked retrieval JSON goes to its own sibling catalog of the raw `//home/session-analysis/_retrieval-output`, with an invariant "public and raw outputs never share a YT directory". The planner-side rule lives in `skills/specializations/planner/policy.md` § Output-artifact placement review.

> verified by: user statement at the plan-approval gate, 2026-12-08 — «доступ в YT не может выдаваться на отдельные файлы, он выдаётся только на YT-каталоги целиком».
