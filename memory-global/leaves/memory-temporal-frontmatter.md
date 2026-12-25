---
name: memory-temporal-frontmatter
description: "Check the last verified date of a memory leaf separately from creation and edits. Adding an example does not renew verification."
review_sources: [scripts/memory_dates.py, scripts/record-experience.py, scripts/stamp-memory-dates.py, scripts/memory-audit.py]
type: reference
schema: ontology/v1
converted_from: leaf/v1
created: 2026-06-29
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Memory dates

## Difficulty

A new example, a mechanical edit or a file copied today can make obsolete advice look current. A recent date alone cannot establish that the recommendation still works.

## Distinction

Creation records the first entry. Modification records a content edit, including another occurrence of a difficulty. Verification records a substantive check of the current recommendation against its sources, including relevant conditions and exceptions.

## Adequacy

The distinction fails if extending a historical case advances the date of the last check or if a checkout resets the age of all facts. Both events must leave the prior verification intact.

## Current guidance

Use top-level fields on leaves in all scopes. Indexes have no temporal fields.

| Field | Required | Meaning |
|---|---|---|
| `created` | yes | Date first recorded. Keep this value on revision. |
| `last_modified` | optional for legacy data | Most recent content edit recorded by the writer or editor. |
| `last_verified` | yes | Last substantive check, or `unverified` for legacy material without check evidence. |

Dates use ISO YYYY-MM-DD. Neither an edit nor a check can predate creation. Edits and checks may occur in either order.

- `record-experience.py new` and `record-experience.py ticket` start with the record date for a confirmed case. `record-experience.py extend` adds a dated example and updates the content date. It preserves any existing check.
- On a manual edit update `last_modified`. After checking the recommendation, relevant code and limits, record `record-experience.py set-last-verified --leaf <path> --date YYYY-MM-DD`. A typography change, automatic merge, comment or another example alone is insufficient.
- `record-experience.py split-apply` keeps the source check date and creates derived leaves with `last_verified: unverified`. Check each derived recommendation separately.
- For migration, `scripts/stamp-memory-dates.py` infers missing creation dates and labels missing checks `unverified`. The date of the last commit and filesystem timestamps provide no review evidence. Preserve prior checks, including old ones.
- `scripts/memory-audit.py --stale-only` uses verification age for review candidates. Unknown checks need inspection. Recheck mutable facts when their sources change even if the date looks recent.
- The retired `last_accessed` field is rejected. Reading memory never changes these dates.

See [experience schema](experience-leaf-schema.md), [usage](memory-usage.md) and [regularities](regularity-leaf-schema.md).
