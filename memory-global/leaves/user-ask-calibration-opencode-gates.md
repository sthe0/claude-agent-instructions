---
name: user-ask-calibration-opencode-gates
description: "Distinguish a model question from a client permission dialog. Honor current memory scope, write grants and repository publication rules."
review_sources: [CLAUDE.md]
type: feedback
created: 2026-11-28
last_modified: 2026-12-24
last_verified: 2026-11-28
---

## Current guidance

A preference to avoid redundant questions applies to actions already authorized in this task and environment. Respect read-only, report-only and project limits. Editing memory, changing client permissions and publishing a commit are distinct actions. Verify the destination and current repository policy for each.

A client dialog reports how the client applies its configuration. Check the active client, effective settings and literal versus resolved path. Do not edit access rules to force a denied action through.

## Historical example

In November 2026 a user authorized a local OpenCode configuration change after repeated prompts. Some rules matched the literal input path rather than its symlink target. The successful settings applied to that installation. Check the current client before diagnosing a similar symptom.

Do not infer a reusable account-wide grant, a fixed list of allowed paths or a publication exception from that incident.
