---
name: tracker-write-token
description: "Can read a tracker issue but write access is denied? Check authorization, the active connector and the operation's scope before retrying."
review_sources: [skills/tracker-management/SKILL.md]
type: reference
created: 2026-06-16
last_modified: 2026-12-24
last_verified: 2026-12-08
---

# Tracker write permissions

## Current guidance

Reading a tracker issue requires less access than editing or commenting in many deployments. A request to inspect an issue covers reading it. Check authorization for the specific change and recipient before using a write operation.

For an authorized update, check which tools the active client exposes, which account is selected and what the denial says. Distinguish an unavailable tool from an unsupported operation or a missing grant. Use the approved account and connection method for the target. Preserve the existing scope and keep credentials out of logs and memory. A permission denial alone cannot justify broadening access.

## Historical observation

In a 2026-12-08 deployment the tracker connector listed 73 operations including writes. A read-only account could fetch an issue and received HTTP 403 on a write. An account with the required scope could perform it. Tool counts, defaults and access are deployment-specific.
