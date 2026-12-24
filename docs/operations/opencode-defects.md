# What is open on the OpenCode host

Difficulty removed: the OpenCode host's gaps are kept in three stores read by three tools — difficulty records in the engine state, parity exemptions in each layer's hook table, refused calls in two ledgers — so nobody could say what was still open on the host without reading all three. One report lists them together. The host is described in [opencode-host.md](opencode-host.md); the decision is [ADR-0015](../adr/0015-opencode-host.md).

## Command

```
python3 scripts/agent-report.py opencode-defects [--json] [--layer-root DIR]...
```

## What it lists

The report lists everything, with no sampling; a section with nothing open is an empty list.

1. **Open difficulty records on the OpenCode host** — the active record of each session and the suspended ancestors under it. A record closed by a replan is no longer open. A record opened before records carried a host counts under its session's host.
2. **Parity exemptions** — every exemption of Core's table ([opencode-parity.md](opencode-parity.md)) and of each `--layer-root`'s `hook-parity.toml`, with the layer, the reason and the gap it covers. A layer without a table is listed with no exemptions.
3. **Refused calls** — every row with outcome `refused` in the single-call ledger and in the spawn-cost log, with site, reason and time. A refusal comes from a launch check such as no binary, a version that is not the pin, no current probe record, no provider or no credentials ([opencode-credentials.md](opencode-credentials.md)).

State files and ledger lines the report cannot read are counted and printed as `unreadable`, never dropped silently.

## Reading it

An empty exemption list does not mean the host has no limits: the limits of the gates themselves (a user's own shell command, a program that writes by its own logic) are documented in [opencode-host.md](opencode-host.md), and the version-bound ones are measured in [opencode-probe.md](opencode-probe.md). The report shows what the system recorded, not what nobody measured.
