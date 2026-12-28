# ADR-0015: OpenCode as a second coordination host — the engine is unchanged, a seam carries the differences

- Status: Accepted 2026-12-04
- Operations pages: [opencode-host.md](../operations/opencode-host.md), [opencode-credentials.md](../operations/opencode-credentials.md), [opencode-probe.md](../operations/opencode-probe.md), [opencode-parity.md](../operations/opencode-parity.md), [host-comparison.md](../operations/host-comparison.md), [opencode-defects.md](../operations/opencode-defects.md)

## Context

The difficulty: the coordination engine, its gates and its specialists were written for Claude Code. A person who works in OpenCode could not run the same spine, and a naive port would have lost the gates silently. Claude Code wires a hook by event, matcher and script; OpenCode has plugin events instead, so a gate that Claude Code enforces simply may not exist there. Three further gaps follow from running a second host: the model calls the engine makes (judges, extractors, spawned specialists) shelled out to `claude`; the OpenCode run reports no cost for a proxied model, so a task could read as free; and nothing said which host a task had run on, so the two hosts' figures could not be compared.

The hypothesis that failed first was a prose rule ("the OpenCode user must keep the same hooks"). A rule the host cannot enforce is skipped exactly where it matters, and an OpenCode version that changes an event breaks the gates with no signal. The decision therefore moves the decidable half into code and measurement, and leaves the engine itself alone.

## Decision

1. **One engine, a host seam.** The engine's state machine, plans and gates are not forked. What differs sits behind a few named seams: `detect_host` and the sticky host binding in `scripts/agentctl/runtime_host.py`; `host_llm.launch_single_call` in `scripts/lib/host_llm.py` for every one-shot model call; and `opencode_launch` (`scripts/opencode-launchers.sh`) plus the specialist spawn in `scripts/lib/opencode_spawn.py`. Launches follow the host: a session bound to OpenCode launches OpenCode children and OpenCode single calls, and never falls back to `claude` — launches follow the host or are refused with a named reason.
2. **The gates ride a plugin shim.** The OpenCode plugin `agent-gates.ts` forwards each tool, prompt, shell and idle event to `opencode-gate-bridge.py`, which runs Core's unchanged hook scripts and answers allow or deny; a deny makes the shim throw, so OpenCode refuses the call. The hook scripts are not rewritten for OpenCode. (Amended by [ADR-0016](0016-host-neutral-rules.md): the rules of three hooks now live outside the hook scripts, in a form that names no host. The bridge still runs the hook scripts.)
3. **The pinned version is the contract.** Every claim about what OpenCode does is measured by the probe suite against one pinned version, 2.3.2, and recorded with a hash in `pin.toml`. A launch or a spawn refuses when the binary is not the pin or the matching probe record is not current. A mechanism the probe did not see is documented as open, never assumed.
4. **Parity is a checked table.** `parity.toml` states, for each hook the installer wires, which OpenCode mechanism takes it over and on which execution paths that mechanism was seen to refuse. `hook-parity.py check --strict` fails a denying row that is exempt or unmapped. A denying row that no recorded mechanism can carry stops the work (stopping rule K7) rather than weakening the check.
5. **Credentials stay per machine.** The provider and credentials come from the environment or one uncommitted file under the agent home, and no value is copied into a generated config or a repository.
6. **The host is recorded, so it can be compared.** Each task's host binding, cost and refusals are written to the existing ledgers; `agent-report.py host-comparison` sets tasks per host side by side (a task that changed host is `mixed`), and `agent-report.py opencode-defects` lists what is still open on the OpenCode host.

## Rejected alternatives

- **A prose rule only.** Rejected: the host cannot enforce it, and a lost gate is silent.
- **Rewriting the hooks as native OpenCode plugins.** Rejected: it forks the gate logic into two codebases that drift apart; the shim keeps one set of hook scripts.
- **Falling back to `claude` when OpenCode cannot launch a child.** Rejected: it would run a task on a host the user did not choose and mix two hosts' behaviour inside one task without a record.
- **Trusting the latest OpenCode release.** Rejected: an event or a tool schema can change between releases and break a gate without any error; the version pin and the probe record turn that into a refused launch.
- **Reading a provider key from any place that holds it.** Rejected: a key found in a repository or in generated config would spread; only the two named sources are read.

## Consequences

- The Claude Code host keeps working unchanged; the OpenCode host adds the shim, the launcher and the probe suite.
- Upgrading OpenCode is a deliberate act: run the probe suite, pin the new passing records, refresh the parity table.
- Open limits are written down, not hidden: a shell command a user runs from the interface (`!`) is not bound to an engine session, a program that writes by its own logic escapes the shell write check, and a spawn whose cost the store does not report is left out of the booked spend and counted as unpriced, never as zero. Details are in the operations pages above.
- Assumption: the pinned record's measurements hold for the pinned binary only; a different binary invalidates them, which is why the launch checks the version.
