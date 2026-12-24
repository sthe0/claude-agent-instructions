---
name: skill-catalog-curation
description: "Measure the loaded skill catalog per client. Audit duplicates and usage before proposing a change. Absence from one log does not prove a skill is unused."
review_sources: [scripts/skill-usage-audit.py, scripts/lib/agent_report/skill_usage.py, scripts/setup-symlinks.sh]
type: reference
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Skill catalog curation

A client can put skill names and descriptions in the initial prompt. Check the actual session payload and its token count before estimating the cost of a duplicate. The metadata cost and the cost of loading a full skill are separate.

## What "in the catalog" means here

For the Claude installation, inspect the active config root, project and plugins. Sources can include

- Installed skill directories containing `SKILL.md`. `scripts/setup-symlinks.sh` links the repository's specializations directly under the active root's `skills/`.
- Project-local skills in a checkout the client trusts.
- Enabled marketplace and plugin entries, where supported.

Check the client’s actual catalog again in a fresh session after an authorized change.

## Audit habit

When investigating catalog noise, start with a bounded observation window.

```bash
python3 ~/claude-agent-instructions/scripts/skill-usage-audit.py --days 30
```

Check the selected client, transcript roots and time range. This report separates explicit invocations from textual mentions. It cannot measure billed tokens or subscription usage.

| Recommendation | Meaning |
|---|---|
| `keep` | Skill was actually invoked at least once. |
| `review (mentioned but not invoked)` | No explicit skill invocation and at least three other mentions. A common word can produce false positives. |
| `consider removing from catalog` | No explicit invocation and fewer than three other mentions. Check coverage, alternative names and dependencies before suggesting a change. |

The audit does **not** delete anything — it only reports. Removal is a manual judgement call (a skill might be valuable but rare; a skill might be expected to ramp up).

## How to act on the report

1. Identify duplicate entries and rarely used skills. Check whether a workflow still depends on them.
2. Locate the owner and source of each entry. An installed symlink may be recreated by setup.
3. If a change is authorized, prefer a reversible adjustment in the owning configuration. Preserve access for the intended projects.
4. Confirm the effective catalog and test a representative invocation in the relevant client.

## Why this isn't enforced by a hook

The decision is judgemental: false positives from common-word slugs (`arc`, `run`, `init`) inflate `other-mentions`; rare-but-load-bearing skills look like noise; new skills haven't had a chance to accumulate usage. A linter would either be too strict (deletes useful skills) or too lax (deletes nothing). Discipline + periodic audit > automation here.
