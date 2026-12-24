---
name: cursor-agent-cli-spawn
guidance: "For a headless Cursor task, verify the installed CLI, authorized profile, supported flags and working directory. Keep credentials out of the prompt."
description: Difficulty it removes — you need a headless agent spawn inside Cursor where claude -p is unavailable. Fact — Cursor Agent CLI (agent -p), API key file ~/.cursor_api_key, Linux install via curl|gunzip|bash, wrapped by spawn-cursor-escape.py.
review_sources: [scripts/spawn-cursor-specialist.py, scripts/spawn-cursor-escape.py]
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/spawn-cursor-escape.py
created: 2026-06-03
last_modified: 2026-12-24
last_verified: 2026-07-30
---

# Cursor Agent CLI spawn (Cursor sessions)

## Current guidance

Check that the task, client and user permit a separate process. Inspect the installed CLI and [specialist wrapper](../../../scripts/spawn-cursor-specialist.py) before relying on old flags. The wrapper checks the configured environment key before the fallback file. Keep the value private. Use the authorized credential source.

A dry run checks prompt construction. A live smoke run can spend quota and needs an approved profile. Check the effective permissions for the specific operation. The observations below are from July 2026. They neither prescribe an installation method nor grant permission to trust a workspace.

## Difficulty

A headless task may require a different launcher in an environment where the expected client is missing or restricted. Identify the supported alternative for that environment.

## Regularity

Inside Cursor, where the Claude Code CLI is not exposed, a headless agent spawn goes through the Cursor Agent CLI: on Linux it is installed with "curl -fsSL https://cursor.com/install | gunzip | bash" (the install URL serves a gzip-compressed script), giving the binary ~/.local/bin/agent (with possibly a cursor-agent symlink). The API key is read from the env var CURSOR_API_KEY or the file ~/.cursor_api_key, and unattended runs take the flags --trust, --force and --approve-mcps. scripts/spawn-cursor-escape.py wraps the overcome-difficulty recursive escape (returning RESOLVED:, INVESTIGATION: or LOOP_DETECTED:) and scripts/spawn-cursor-specialist.py wraps specialization spawns with the same return markers; both enforce the recursion cap from config.md and write a cost log at ~/.local/log/cursor-spawn-costs.jsonl. A Cursor-bound agentctl session (runtime_host=cursor) dispatches spawn stages through spawn-cursor-specialist.py, and the wrappers refuse when AGENTCTL_RUNTIME_HOST names the other host. A smoke on 2026-07-30 with agent 2026.07.23-e383d2b exited 0 with "RESOLVED: ping".

## Given

Given from code: `scripts/spawn-cursor-escape.py`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

Running the install pipeline without gunzip successfully, finding no CURSOR_API_KEY or ~/.cursor_api_key reading in scripts/spawn-cursor-escape.py, or a wrapper smoke on a current agent version failing to return the marker, would show the statement false.

## Historical configuration

In the 2026-07-30 test, the installed client completed a minimal request through the wrapper. The complete setup transcript and example commands are recorded in this file at Git revision `309581c6`. Check the current official installation instructions before any authorized installation.

## See also
