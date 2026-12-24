---
name: cursor-agent-config-location
description: "Identify the Cursor client, version, user and launch mode. A remote server inspection cannot establish where all clients read keys."
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: measurement
given_source: /home/nick/.cursor-server/
created: 2026-05-29
last_modified: 2026-12-24
last_verified: 2026-06-24
---

# Locating the active Cursor configuration

## Difficulty

A remote directory can look like the place to configure a model even when the process making the request runs elsewhere.

## Regularity

On an inspection of /home/nick/.cursor-server/ on the host the0.fun on 2026-05-29, the directory held only VS Code Remote-SSH server binaries (bin/ with bin/linux-x64/ and bin/multiplex-server); data/User/ had no settings.json and data/Machine/ was empty, so no API key, base URL or model selection for Cursor's agent mode was found in that directory. The leaf states, without recording a separate observation, that Cursor's agent mode calls the cursor.com backend from the client and that the custom LLM provider setting (OpenAI-compatible base URL, API key, custom model names) is set in Cursor.app on the local machine under Settings, Models. The leaf also states, as its own inference, that env vars set in the remote user's shell rc (OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL) reach terminal-side CLI and Python tooling run from Cursor's Remote-SSH terminal and do not affect Cursor's agent itself; and that the cursor-agent CLI is a separate headless binary.

## Given

Given from measurement: `/home/nick/.cursor-server/`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

A file or env var under the remote ~/.cursor-server/ or in the remote shell rc that changes the model or key Cursor's interactive agent mode uses, or an inspection of that directory on the same host finding a settings.json, a populated data/Machine/ or a binary other than VS Code server binaries, would show the observed part of the statement false.

## Current guidance

Distinguish an interactive client, a remote editor component and a headless CLI. Locate the process making the request and verify its supported settings for the installed version. Check the effective model or endpoint without exposing credentials.

The inspection above covers one host in May 2026. A missing file there cannot exclude other configuration sources. Changing a remote shell profile or putting a key on a server requires a separate reason and authorization.

## See also

- [[cursor-agent-cli-spawn]] — headless cursor-agent CLI for unattended runs
