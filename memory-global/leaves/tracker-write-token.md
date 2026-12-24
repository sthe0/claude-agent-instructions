---
name: tracker-write-token
description: A tracker's write path may need a dedicated write-scoped token distinct from a general-purpose read-only env token; the canonical tracker MCP (v2) exposes write tools, not just reads.
type: reference
created: 2026-06-16
last_verified: 2026-12-08
---

# Tracker write path — separate write token from read-only env token

Creating / editing / linking tracker issues from the shell, when the tracker distinguishes scopes:

- **Prefer a dedicated write-scoped token file** over a general-purpose env token when one exists — some tracker deployments provision a narrower-scoped credential specifically for write operations.
- **A general-purpose env token may be read-only** — it can return success on reads (`GET`/`whoami`-style calls) but **403 on writes** with a scope-required error. Do not assume read success implies write capability.
- **The canonical tracker MCP is NOT read-only.** Tracker MCP v2 (`ya tool mcp connect tracker`) exposes **73 tools including writes** — `create_issue`, `update_issue`, `transition_issue`, `add_comment`, `bulk_*` — alongside reads (`get_issue`, `search_issues`, `list_issue_links`, `get_entity`). The earlier read-only observation belonged to the old verb-parameterized-URL server, which died in the 2026-10-12 DC incident. The local config alwaysAllows only the five read tools, so write verbs prompt per use; the REST/CLI route (`tracker-cli.sh` + `~/.tracker-token`) remains the scriptable write path. Org-specific connection details (endpoint, announcement, migration ticket) live in the relevant project memory.

> verified by: a past session — the general-purpose env token 403'd on a write while the dedicated write-scoped token file succeeded on the same call; the MCP v2 surface confirmed by live probes through the gateway 2026-12-08 (73 tools listed, `get_current_user` returned the user).
