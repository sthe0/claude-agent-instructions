# Versioned settings base

`base.json` is the **machine-independent, policy-grade** slice of the harness's
`~/.claude-agent/settings.json`: the read-only `permissions.allow` allowlist (the
mechanical form of `CLAUDE.md` § Acting without asking carve-out #1), the
default permission mode (`permissions.defaultMode`), plus the universal `env`
block. It is merged into each machine's live settings by
`scripts/apply-settings.sh` (invoked from `setup-symlinks.sh`).

## What belongs here

- **Yes:** side-effect-free Bash/VCS commands, read-only MCP tools, `WebSearch`
  and telemetry or limit settings that are safe on every target machine.
  Check the contract, arguments and destination for each operation.
- **No:** anything that writes or mutates state, machine-specific absolute paths
  (`Read`/`Edit`/`Write` under `/home/<user>/…`), hooks, marketplaces, plugins,
  `model`, and ephemeral per-task grants (e.g. one-off `WebFetch` domains). Those
  stay in the machine-local `~/.claude-agent/settings.json` / `settings.local.json`,
  which are not tracked here.

## Guardrail

Applying the base can change what the agent runs **without a prompt**.
`scripts/lint-settings-base.py` in `verify-all.py` rejects unrecognized
permission patterns. A matching name or command prefix alone cannot establish
the actual effects of a call.

## Merge semantics

`apply-settings.sh` merges `permissions.allow` with base entries first. Existing
local `permissions.defaultMode` and ordinary `env` keys take precedence.
Omitting a key from the base generally leaves a local value intact.

For automatic compaction the installer applies `autoCompactWindow` and
`env.CLAUDE_CODE_AUTO_COMPACT_WINDOW` from the base when defined. It removes
`env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` and `env.CLAUDE_CODE_DISABLE_1M_CONTEXT`
on each run. A backup is written to `<settings>.bak` before each swap.
The [installer tests](../scripts/tests/test_apply_settings_autocompact.py)
check the exceptions, preservation of unrelated settings and a second run.

Not to be confused with `permissions/` — that is **workflow-level** permissions
(higher-level granted actions), a different layer with its own CLI.
