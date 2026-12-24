---
name: ssh-controlmaster-group-cache
description: "Suspect a reused SSH connection after a group change. Check multiplexing first. Compare with a fresh authorized login without disrupting shared sessions."
type: reference
created: 2026-06-16
last_modified: 2026-12-24
last_verified: 2026-06-16
---

# Group membership on a reused SSH connection

An existing connection can explain a stale group list after a membership change. Other causes include propagation delays and a different effective account or target.

## Current guidance

Verify the intended account and target. Inspect the effective SSH configuration for that destination, including any connection sharing. Check a running master with `ssh -O check host` when applicable.

Where remote inspection is authorized, compare `id` in the affected session with the result from a fresh connection using the same target and account. A one-off comparison can use `ssh -S none host id` when supported by that client.

If only the reused session is stale, use the fresh session or coordinate a restart with the users of the shared connection. Do not remove control sockets, interrupt other sessions or change membership as a diagnostic shortcut.

## Observed case

In June 2026 a new SSH command reused an existing connection. A separate login picked up the updated groups.

## See also

- [[remote-sudo-access-paths]] for a separate check of the requested operation and authority.
