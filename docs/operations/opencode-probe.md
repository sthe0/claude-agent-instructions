# The OpenCode probe suite and the version pin

Difficulty removed: what OpenCode does for each mechanism the gates rely on — whether a hook fires, whether it can refuse a call, what a run reports — differs between versions and is not written down anywhere reliable. A claim about the host that nobody measured breaks silently on the next release. The probe suite measures those mechanisms against one pinned version and records the result with a hash; a launch or a spawn refuses when its binary or the current record does not match. The decision is [ADR-0015](../adr/0015-opencode-host.md); the tool is `scripts/opencode-probe.py`, its logic is the package `scripts/opencode_probe/`.

## What is pinned

`scripts/opencode_probe/pin.toml` holds the pinned `version` (2.3.2) and, per phase, a `last_pass` entry: the version, the sha256 of the suite that ran, the run id and the sha256 of the run's `record.json`. The record itself lives in the probe state directory, outside the repository (`~/.local/state/opencode-probe`, or the directory `AGENT_OPENCODE_PROBE_STATE` names), so the pin carries no machine path. A record is accepted only when its hash matches the pin and the suite hash matches the current tree, so a later change to a probed file makes the record stale.

## Phases and cases

- **mechanisms** — what OpenCode does, measured with a probe plugin and a scripted stub provider. Cases P0–P13: plugin load (P0), the refusing path of every execution route (P1), permission precedence (P2), instruction files reaching the model (P3), the idle hook (P4), the question tool (P5), run outcome and usage (P6), a tool-less agent (P7), a plain session's loads and writes (P8), the session id in a shell call's environment (P9), isolation from the user's service and config (P10), the version refusal (P11), credential denial (P12) and the hook mechanisms that exist (P13). Cases E1–E14 characterise single points: a TypeScript plugin by `package.json` `main` (E1), user shell routes outside the hooks (E2), Code Mode (E3), the answer reaching the after-hook (E4), hook and permission order (E5), the unbounded idle loop (E6), child token counts (E7), `{env:NAME}` substitution (E8), a prompt on standard input (E9), what `--auto` approves (E10), session resume (E11), a serve session leaving the user's data alone (E12), the combined credential deny (E13) and the session id carried by rewriting a shell command (E14).
- **adapter** — cases A1–A7 against the gate shim and bridge: the decision of each path, the instruction view, the tool schemas, project-config routes and global plugin locations.
- **child** — cases C1–C4 for a spawned specialist: the linked child's gates, the credential deny inside a child, reading a child's last marker and resuming it, and a read-only kind that cannot edit.

## Commands

```
python3 scripts/opencode-probe.py run --phase mechanisms|adapter|child|all
python3 scripts/opencode-probe.py check-record --phase <phase>
python3 scripts/opencode-probe.py pin --phase <phase>
python3 scripts/opencode-probe.py negative --phase <phase>
python3 scripts/opencode-probe.py subject-coverage
```

`run` writes a record and `check-record` verifies the latest one against the current tree. `pin` writes `last_pass` only from a fully accepted record. `negative` runs a phase with the plugin's refusals made inert: a case that still passes without the refusals proves nothing, so the negative run must fail where the real run passes. `subject-coverage` fails when a changed subject file is covered by no phase.

## Upgrade

An upgrade is a deliberate act, never a side effect of installing a newer binary. To move to a new OpenCode version: install the binary, run every phase against it, read each failing case before pinning (a changed mechanism may need a gate change or a documented open limit), pin the passing records, regenerate the parity header with `hook-parity.py probe-header`, and run `hook-parity.py check --layer core --strict`. A mechanism that fired but cannot refuse is a result to record; it is never edited into a pass.
