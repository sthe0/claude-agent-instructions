---
name: log-reading-discipline
description: "Aggregate logs before sampling. Limit both bytes and lines, especially for single-line JSON, traces or long fields. Keep sensitive data out of previews."
review_sources: [scripts/offload-large.sh]
type: reference
created: 2026-05-26
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Log-reading discipline

Use counts and narrow filters before reading raw logs. Limit a preview to ten lines per file per call by default and cap the bytes shown. Omit sensitive fields before any output reaches chat.

A short line count alone can still send a huge record. For a large object, project specific fields or read a bounded range from a private file.

## Why

A repeated stack trace can consume much of the context without identifying which requests failed or how often.

## What to do instead

1. **Aggregate in a file or script.** Write counts, histograms, top-N errors, time-bucketed counts to a temp file or stdout pipe; emit only the digest.
2. **Pre-filter by identifier.** `request_id` / `order_id` / `trace_id` / timestamp window — narrow first, then read.
3. **Sample, not stream.** When you need raw lines, take 1–3 representative cases per class of behavior; never the full stream.
4. **Stage the search.** First pass: counts. Second pass: distinct error texts. Third pass: 1–3 example lines for the most relevant class.

## Carve-outs

- For a single long event, count the full record in the aggregate and display only the relevant bounded fields.
- Use the file reader's own range controls for code and documents. Check long-line behavior in the active client.
- When the user needs raw data, agree on the relevant scope and keep disclosure within the authorized audience.

## When to expand

If the sample is inconclusive, revise the hypothesis and choose the next discriminator. Keep the source command's status when filtering output.

## See also

- [[large-tool-output-discipline]] for shell pipelines and byte limits.
- `~/.claude-agent/skills/overcome-difficulty/SKILL.md` — when log search isn't converging.
