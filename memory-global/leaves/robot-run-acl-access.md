---
name: robot-run-acl-access
description: "For jobs running as a service account, check the intended readers and log contents before granting access to any operation."
type: reference
created: 2026-06-16
last_modified: 2026-12-24
last_verified: 2026-06-16
---

# Access to service-account job logs

## Current guidance

Identify which operators need which diagnostic outputs. Check the project's data classification, authorized readers, inherited access and any sensitive contents. Prefer an existing authorized view. Where changes are in scope, configure the smallest required audience, operations and permissions. Verify the effective result using authorized evidence and preserve restrictions on unrelated outputs.

## Historical case

The team could diagnose the training and evaluation steps of a job but lacked access to a later step. Check coverage across all required steps. The original team's access arrangement does not apply to other projects or jobs by default.
