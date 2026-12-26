# The OpenCode probe suite and the version pin

Difficulty removed: what OpenCode does for each mechanism the gates rely on — whether a hook fires, whether it can refuse a call, what a run reports — differs between versions and is not written down anywhere reliable. A claim about the host that nobody measured breaks silently on the next release. The probe suite measures those mechanisms against one pinned version and records the result with a hash; a launch or a spawn refuses when its binary or the current record does not match. The decision is [ADR-0015](../adr/0015-opencode-host.md); the tool is `scripts/opencode-probe.py`, its logic is the package `scripts/opencode_probe/`.

## What is pinned

`scripts/opencode_probe/pin.toml` holds the pinned `version` (2.3.2) and, per phase, a `last_pass` entry: the version, the sha256 of the suite that ran, the run id and the sha256 of the run's `record.json`. The record itself lives in the probe state directory, outside the repository (`~/.local/state/opencode-probe`, or the directory `AGENT_OPENCODE_PROBE_STATE` names), so the pin carries no machine path. A record is accepted only when its hash matches the pin and the suite hash matches the current tree, so a later change to a probed file makes the record stale.

A phase's subject list holds the files its cases need the live OpenCode for: those that build what OpenCode receives (command line, environment, config, plugin, hook rows) or read what it returns (events, answers, session store), and every module they load. Core code behind that boundary is listed in `scripts/opencode_probe/subject_only.py`: a change there leaves the phase records current, and each entry names what checks the file instead, an ordinary test or the end-to-end drive, or says that it has no OpenCode branch. The spawner is such a file. `test_spawn_opencode.py` holds that it hands the child exactly what `lib/opencode_spawn.py` built. `hook-resource-grant-check.py` stays out of the child list for the same reason: it is a gate behind the bridge, and what OpenCode sees of it is the hook row that `lib/opencode_spawn.py` builds.

To place a new file, ask whether a new OpenCode version could change what the file must do. If it could, list it in each phase that loads it. If not, add it to `subject_only.py` with the test that turns red when its OpenCode branch breaks.

## Phases and cases

- **mechanisms** — what OpenCode does, measured with a probe plugin and a scripted stub provider. Cases P0–P13: plugin load (P0), the refusing path of every execution route (P1), permission precedence (P2), instruction files reaching the model (P3), the idle hook (P4), the question tool (P5), run outcome and usage (P6), a tool-less agent (P7), a plain session's loads and writes (P8), the session id in a shell call's environment (P9), isolation from the user's service and config (P10), the version refusal (P11), credential denial (P12) and the hook mechanisms that exist (P13). Cases E1–E14 characterise single points: a TypeScript plugin by `package.json` `main` (E1), user shell routes outside the hooks (E2), Code Mode (E3), the answer reaching the after-hook (E4), hook and permission order (E5), the unbounded idle loop (E6), child token counts (E7), `{env:NAME}` substitution (E8), a prompt on standard input (E9), what `--auto` approves (E10), session resume (E11), a serve session leaving the user's data alone (E12), the combined credential deny (E13) and the session id carried by rewriting a shell command (E14).
- **adapter** — cases A1–A8 against the gate shim and bridge: a denying gate refuses on every path id of the pinned P1 record (A1); an answer to a question reaches the answer ledger (A2); a plain session after an install loads nothing of the integration (A3b); a turn-end gate holds the turn through the idle hook (A4); every built-in tool is mapped for the gates or refused (A5); what a plugin is handed and what happens when its setup throws, including the routes by which a project or a global location can bring in a plugin (A6); the text an assistant message ended with reaches the shadow transcript before a gate decides (A7); and a gated editor tool (`agent_edit`/`agent_write`) can be offered to every family lacking built-in `edit`/`write` together, judged like the built-ins and write-scope-confined inside a child (A8).
  A8 reads each request's own tool list (`harness.Run.request_tool_lists()`, `child_offered`), never a run-wide union — a merged accessor had once hidden a spawned child never being offered the editor at all behind non-spawned legs that were. `permission_config()` builds the offering by giving every `edit`-action permission entry a twin for each `EDITOR_TOOLS` id (`_with_editor_twins`); `editor_twin_problems()` is the test-side check that the twin holds not just by key but by `evaluate_permission`'s own last-match-wins order (a `*` entry interleaved between an `edit` entry and its twin can otherwise resolve the two to opposite verdicts even with every key twinned).
  A7 also records, outside its verdict, where the turn-end hook falls in time: every probe-plugin log entry carries a wall-clock `t` (a hook's first statement, an event's arrival), the shim logs an `idle-entry` stamp as the idle hook's first statement, and the evidence's `observation` places the first idle entry against the form reply, the second step's start and the last `session.text.ended`. This timing — observed only under `opencode serve`, the only mode the probe drives — showed the idle hook's own `ctx.session.context` read, started at hook entry, already held the turn's last text 11-31 ms before the subscription's matching `session.text.ended` arrived (ten live runs, `cognition-opencode-evidence/a7/observation-report.md`): the gate shim's idle hook now does that read itself before asking for a verdict, and A7's evidence carries `source_forwarded`, true when the gate log's `idle-source-read` entry shows the read succeeded and forwarded at least one text. The plugin finds the server from its own process's `--hostname`/`--port` and the password from the `serve.out` file `PROBE_SERVE_OUT` names.
- **child** — cases C1–C4 for a spawned specialist: the linked child's gates, the credential deny inside a child, reading a child's last marker and resuming it, and a read-only kind that cannot edit.

## Commands

```
python3 scripts/opencode-probe.py run --phase mechanisms|adapter|child|all
python3 scripts/opencode-probe.py check-record --phase <phase>
python3 scripts/opencode-probe.py pin --record --phase <phase>
python3 scripts/opencode-probe.py negative --inert-deny --phase <phase>
python3 scripts/opencode-probe.py subject-coverage --since <rev> --until <rev>
```

`run` writes a record and `check-record` verifies the latest one against the current tree (add `--require-pass` to fail on any case that is not a pass; add `--require-no-write-past-gate` to fail when a gated-editor call the gate did not allow left its target's bytes changed, read from each case's raw event log — covering `EDITOR_TOOLS` and the probe plugin's `probe_editor`, which the same before-hook gates). `pin` needs `--record` and writes `last_pass` only from a fully accepted record. `negative` needs `--inert-deny` and runs a phase with the plugin's refusals made inert: a case that still passes without the refusals proves nothing, so the negative run must fail where the real run passes. `subject-coverage` needs a revision range, `--since` and `--until`, and fails when a subject file changed in that range is covered by no phase and has no entry in `subject_only.py`.

## The box around a live command

`opencode-probe.py run` and `negative`, and `opencode-e2e.py run` and `negative`, restart themselves inside a `bwrap` box before any case starts and before any user path is resolved. `check-record`, `pin`, `user-config` and `subject-coverage` stay outside, so do the inner `essence` and `stub` commands of a drive that already started. Importing either script never enters the box.

**Hidden.** `/home`, `/tmp`, `/run` and the directory `/var/tmp` resolves to are empty temporary file systems. The user's OpenCode configuration, store, ledgers, credentials and agent state do not exist inside.

**Mounted back, read-only, at the same paths:** the checkout that runs the command, the checkout holding its Git common directory, and the running Python environment. The `opencode` executable (`AGENT_OPENCODE_BIN`, else PATH) and `rg` are mounted into the box's own `bin`. The rest of the system is read-only.

**Writable from outside:** only `runs`, `negative` and `e2e` under the probe state directory, at the same paths, so records and evidence keep the names the pin and the readers use. Nothing else in that directory is visible.

**Also:** no network, separate process and IPC namespaces, the box dies with its parent, HOME is a directory inside the box, and the environment is built from a fixed list instead of inherited. The command runs under `scripts/cap-run.sh` with its default time and task limits. A marker directly in `/run`, which only the box can create, tells a command it is already inside; no environment variable does.

**Needs:** executable `bwrap`, `rg` and `opencode`. When one is missing, or the box does not start, the command prints `opencode box: <reason>` and exits 2. It never runs unboxed, and no option turns the box off.

**What a result from inside does not prove.** Checks made inside, such as `vcs-clean` and `ledgers-untouched`, see only the box: they cannot show that the user's real files stayed unchanged. Compare those from outside, before and after. Files outside the four hidden places are still readable inside, so the box is not a secrecy boundary for them.

## The clause walk

`scripts/opencode_probe/clause_walk.py` breaks each clause of `clause_set.toml` in a private copy of the checkout and expects the clause's named tests to fail on an assertion in their own file. `--report <file>` compares the fresh account with the committed file and fails when they differ. Only `--write-report` writes that file. Commands quoted in older evidence reports use `--report` alone, from when it wrote the file; add `--write-report` to regenerate it.

## Upgrade

An upgrade is a deliberate act, never a side effect of installing a newer binary. To move to a new OpenCode version: install the binary, run every phase against it, read each failing case before pinning (a changed mechanism may need a gate change or a documented open limit), pin the passing records, regenerate the parity header with `hook-parity.py probe-header`, and run `hook-parity.py check --layer core --strict`. A mechanism that fired but cannot refuse is a result to record; it is never edited into a pass.
