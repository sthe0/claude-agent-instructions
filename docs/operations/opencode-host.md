# Running the OpenCode host

Difficulty removed: a person who works in OpenCode needs the same coordination spine — plans, gates, specialists — without touching their own OpenCode setup. This page says how to install the host, how to launch a session on it, how a specialist is spawned, what happens when a task changes host, and what the gates do not cover. The decision behind it is [ADR-0015](../adr/0015-opencode-host.md); the full seam-by-seam detail is in [integrations/opencode/README.md](../../integrations/opencode/README.md).

## Install

```
scripts/install-opencode-host.sh install [--integration-dir DIR] [--layer-root DIR]...
scripts/install-opencode-host.sh remove  [--integration-dir DIR]
```

The integration directory is `DIR`, else `$AGENT_OPENCODE_HOME`, else `opencode` under the agent home. Install writes only there: a marker file, a copy of the gate plugin and a generated view of the instructions (`AGENTS.md`, skills, agents). It never reads or writes the user's own OpenCode config, the Claude settings or a repository. `remove` deletes only a directory that carries the marker. A directory that is a symlink, `/`, the home directory or the repository is refused.

## Launch

Source `scripts/opencode-launchers.sh` from the shell profile. It defines:

- `opencode_launch [opencode args]` — start the pinned OpenCode in the integration's environment;
- `opencode_launch --serve [--connection-file PATH]` — start `opencode serve` on a free loopback port. It protects the server with a per-launch password, because the server's shell route runs a command with none of the gates. The `{host, port, password}` file is mode 0600 and is removed on exit;
- `opencode_env_export` — print the launch environment as shell lines to `eval`.

A plain session — bare `opencode` — loads nothing of the integration and stays what the user made it. The launch refuses unless the binary is the pinned version, the integration is installed, the adapter probe record is current and passing, a provider is configured and the credential resolves. It drops `CLAUDE_CODE_SESSION_ID`, so the session binds the OpenCode host and `claude` is never involved. Settings and credentials: [opencode-credentials.md](opencode-credentials.md).

## How the host is detected

`detect_host` in `scripts/agentctl/runtime_host.py` answers from the process's own markers: `AGENTCTL_RUNTIME_HOST=opencode` first, then `CLAUDE_CODE_SESSION_ID`, and the Cursor CLI only when it is actually runnable. A coordinating session binds one host at `classify` and keeps it; every later spawn and every one-shot model call reads that one binding instead of detecting again.

**Takeover.** A task is rebound only by a takeover: a new root session on the other host takes it over. The task records each root's host, so it reads as `mixed` in [host-comparison.md](host-comparison.md). The same root session contradicting its own host stays refused.

## Specialists under OpenCode

`scripts/spawn-specialist.py` starts an `opencode run` child instead of `claude -p` when the session is bound to OpenCode. The child is an OpenCode agent named `specialist-<kind>`, with its own config, data and state roots under the integration directory (`AGENT_OPENCODE_CHILD_HOME` overrides which one). Its permissions are the Claude-shaped allow and deny rules mapped to OpenCode rules, per action, with the credential paths always denied.

A spawn is refused, never redirected to Claude, for one of these reasons: no binary, a version that is not the pin, the shim not installed, no current child-phase probe record, no provider, no credentials, no model. The reason is written to the spawn-cost log and listed by [opencode-defects.md](opencode-defects.md). The same rule holds for one-shot calls (judges, extractors) through `host_llm.launch_single_call`: a site that decides something refuses; a site with a safe default fails open and logs the failure.

## What the gates cover

The shim sees tool calls, prompts, shell calls and idle events that the model makes (a tool call is judged in the `tool.execute.before` hook), so the gates cover model tool calls only. They do not cover:

- a shell command the user types in the interface (`!`) or sends through the server's shell route — it runs with no hook, which is why `--serve` carries a password;
- Code Mode `execute`, which reaches no shell;
- a program that writes by its own logic (`perl -pi`, an inline interpreter): the shell check reads redirects and a list of write commands, a class and not a complete set.

These limits, with the probe cases that measured them, are in [opencode-parity.md](opencode-parity.md) and [opencode-probe.md](opencode-probe.md). Case P9 shows that the `shell.create.before` hook can put the session id into a shell call's environment; the shim also sets `AGENTCTL_RUNTIME_HOST` there through its `shell.hook`.

## Where cost goes

An OpenCode run reports no cost for a proxied model, so a missing cost is recorded as unknown, never zero. Tokens and models come from the integration's own OpenCode store; a machine may price a model in `opencode-prices.toml`. See the cost section of the integration README for which writers read it.
