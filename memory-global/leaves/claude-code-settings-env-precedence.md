---
name: claude-code-settings-env-precedence
description: "Check the launch path, client version and configuration sources before inferring environment precedence. Use a harmless test variable in isolation."
type: reference
created: 2026-05-24
last_modified: 2026-12-24
last_verified: 2026-06-15
---

# `settings.json` `env` precedence in Claude Code

## Current guidance

Identify the executable and wrapper, effective configuration root, project settings, managed policy, explicit flags and the environment the child receives. Record the version and launch path. Avoid dumping credentials or the full environment.

When precedence matters, compare two distinct harmless values for a neutral test variable in an isolated profile. Inspect only that variable through the same launch path. Change one source at a time and verify the resulting process. A variable restricted by policy can have different behavior.

If a client or wrapper change is authorized, edit the owning source and check both the intended launch and an unaffected one. Respect independent account and configuration boundaries.

## Historical evidence

In a May 2026 remote session, unsetting two shell variables did not remove the settings observed by the launched client. In June, a spawned process received a different compaction value from the one requested by the wrapper. Neither case establishes a universal credential order, nor does either justify changing authentication.
