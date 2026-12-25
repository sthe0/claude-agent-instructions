---
name: specialization-skill-usage-tracking
description: "Count inline skills and specialist spawns separately. A transcript filter leaves the spawn log shared. Use --no-spawns or a scoped --log for attribution."
review_sources: [scripts/tool-usage-report.py, scripts/lib/agent_report/tool_usage.py]
type: reference
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Specialization and skill usage tracking

## Current guidance

For a retrospective, name the client, project, session titles, period and missing coverage. Count only the events in scope. A tool count cannot tell you how many quota units a provider charged.

| Source | What is counted | Scope |
|---|---|---|
| Claude transcript | `Skill` calls keyed by `input.skill` and `Agent` or legacy `Task` calls keyed by `input.subagent_type` | Project transcripts selected by `--cwd` or a single `--transcript`, then the time window |
| Spawn log | Entries by specialist kind, return marker and exit code. Refused attempts appear separately. | The supplied log, filtered by date. The default log can include unrelated projects and sessions. |

## Check one conversation

Run from the Core checkout with the intended transcript path in `TRANSCRIPT`. This omits the shared spawn log.

```bash
python3 scripts/tool-usage-report.py --transcript "$TRANSCRIPT" --no-spawns --days 0
```

For multiple conversations, check which files are included before combining them. A project can have multiple simultaneous tasks. Check child transcripts separately if needed. When including spawns, pass `--log` with a verified subset matched to the task. State the join keys and any unmatched rows. A date range alone cannot establish attribution.

## Interpreting the table

- The default window is seven days. `--since YYYY-MM-DD` sets the UTC start. Check for missing timestamps before comparing periods.
- Markdown groups repeated purposes and limits the displayed examples with `--max-purposes`. The first line of a skill argument or agent description may be shortened. Spawn rows use markers, status or refusal reasons.
- In `--csv` output, each invocation has a row. The group count repeats on each row. For a total, count the invocation rows or take one count per group. Summing that column double-counts repeated events.

## Evidence

A local 2026-12-24 fixture selected one transcript and a log with two projects. Both spawns appeared. Adding `--no-spawns` retained just the inline call. See `scripts/tests/test_tool_usage_report.py`. For catalog visibility see [[skill-catalog-curation]].
