---
name: solved-by-007-marker-and-usage-stats
description: "Resolution can label a tracker issue. Use --skip-solved-marker when that write is out of scope. The local quality row retains the issue key."
review_sources: [scripts/agentctl/cli_final.py, scripts/agentctl/cli_control.py, scripts/agentctl/solved_marker.py]
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/agentctl/solved_marker.py
created: 2026-07-13
last_modified: 2026-12-24
last_verified: 2026-12-24
---

## Difficulty

A user may authorize work that references an issue while restricting publication. The agent also needs a local record linking the result to the issue, even if the issue itself cannot be updated.

## Regularity

The engine records a quality row including the tracker key before attempting a solved marker. Unless explicitly skipped, the dispatcher can tag a tracker issue or label a fully qualified GitHub issue. A missing or unsupported key, unavailable adapter or failed write yields a skipped result. The marker cannot undo a saved resolution. A local issue key alone is insufficient evidence that a remote label exists.

## Given

Given from code in `scripts/agentctl/cli_final.py` and `scripts/agentctl/solved_marker.py`. Tests in `scripts/tests/test_resolve_solved_marker.py` exercise both the default and the skip path with no real posts.

## Refutation

The claim would fail if the marker dispatcher ran despite the explicit skip, the key disappeared from the quality row, or marker failure revoked the saved resolution.

## Current guidance

- For local-only or read-only work with no authorization to mark the issue, use `agentctl resolve --skip-solved-marker` or `agentctl close --skip-solved-marker` on the confirming call. Provide the other required confirmation inputs. The flag suppresses only the external marker. Check separate plugin obligations.
- The engine can derive the key from `state.tracker_key` or a recognized `state.task_id`. When the label is authorized, inspect `data.solved_marker` for `stamped` and any `skipped_reason`. Check current issue state before claiming the tag still exists.
- The tracker marker, a comment and a status transition are separate writes. See [tracker handling](../../skills/tracker-management/SKILL.md).
- For GitHub, use a fully qualified issue reference and check label availability. A missing label or lack of permission can prevent stamping even when the issue exists. The local report in `scripts/agent-stats.py` can identify issue-linked rows without proving a successful remote write.

## See also

- [[docs-accompany-architectural-change]] — why the resolution gate's new side effect must be reflected on the read-first surface, not just in code.
- [[tracker-write-token]] covers issue permissions and connector selection.
- [[policy-effectiveness-tracking]] — the sibling per-session ledger + scoping convention `agent-stats.py` mirrors.
- `scripts/agentctl/README.md` § Plugins — the `tracker` plugin's when/what-where split this leaf parallels.
