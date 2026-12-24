# Pre-land instruction smoke test

An instruction change (a rule, a skill, an import, a hook) can pass every unit test and still break the next session that loads it. The recipe builds the committed revision in a throwaway sandbox, runs its static checks and exercises its installed Claude CLI and hooks. Each CLI process runs in a private Linux network namespace with only loopback, a synthetic API key and a local Messages API fixture. The fixture returns a fixed reply for the marker check and requests Read followed by Edit for the hook check. The real CLI emits the load event and executes the tool calls. No provider account or served model is needed.

## Invocation

Each offline CLI launch runs its hooks with a private `TMPDIR` inside
the sandbox. This keeps the session scratchpad and pytest directory
searches local to the probe. A failure to create that directory makes the
probe unavailable.

Build a sandbox of the committed candidate, then verify it:

```
scripts/instruction-sandbox.sh --core-ref HEAD --root /tmp/isb-demo
scripts/instruction-sandbox-verify.sh /tmp/isb-demo
```

`--no-live` skips the live launches (static checks only, no marker written); `--timeout <seconds>` bounds each launch. The verify script prints one line per check and a final verdict:

```
CHECK <name> PASS|FAIL|UNAVAILABLE <detail>
RESULT: PASS|FAIL|UNAVAILABLE
```

It exits 0 for PASS, 1 for FAIL, 3 for UNAVAILABLE and 2 for a usage error. Every check runs even after an earlier FAIL, so one run lists every problem.

With a project layer, build the sandbox with `--project-mount <dir>` and a project composer installed through the sandbox plugin seam (`docs/operations/org-portability.md`). Core ships no composer; without one the sandbox is Core-only.

## Sandbox layout

```
<root>/core/         private clone of the candidate revision (detached, no remote)
<root>/home/         fake HOME; .claude-agent and .cursor composed by the candidate's own setup-symlinks.sh
<root>/project/      only with --project-mount: the project's .claude/ and CLAUDE.md
<root>/sandbox.env   what was built (source, revision, project mount, composer)
```

The candidate must be committed: the sandbox clones a ref, never the working tree. The static checks are the clone's own copies, run with HOME, `CLAUDE_AGENT_HOME`, `CLAUDE_CONFIG_DIR` and `CLAUDE_INSTRUCTIONS_REPO` pointing into the sandbox, so they judge the candidate and not the checkout you are standing in. Session-identity, plugin-directory and canon-path variables from the caller are scrubbed (the list lives in `instruction-sandbox-verify.sh`, `instruction-sandbox-live.py` and `instruction-sandbox.sh`; a test keeps the three equal).

## Checks

| Check | What it proves |
|---|---|
| `static:lint-prose-length` | the candidate's prose ceilings hold |
| `static:verify-layout-contract` | the files, links and hook registry the layout promises exist |
| `static:verify-instructions-sync` | the candidate's instruction tree is internally consistent (it runs the layout check first) |
| `static:lint-hooks-executable` | every hook script is executable in git |
| `project:structure` | the composed project tree has the expected shape (project only) |
| `live:core-marker` | a real session loads `CLAUDE.md` and follows its `@~/.claude-agent/config.md` import — decided by the CLI's own `InstructionsLoaded` load record, with the structured reply a recorded diagnostic that never gates |
| `live:hook-gate-deny` | a session with the Edit tool enabled, asked to edit a production file before any engine plan is approved, is refused by the state gate's PreToolUse hook and the file stays unchanged |
| `live:project-marker` | a session started inside the composed project also sees the project layer (project only) |
| `canon:unchanged` | the canonical checkout and the real config root are byte-identical before and after the run |

A live check appends a plain-text `SANDBOX-MARKER: <random token>` line to a sandbox-owned file (`<root>/core/config.md`, and `<root>/project/CLAUDE.md` for the project check) and asks a session with all tools disabled to repeat it. The token is reachable only through the import, so proving the import resolved is a question about which files the CLI loaded, not about what the model said: before the launch an `InstructionsLoaded` hook (registered in the sandbox settings) appends one JSON line per loaded instruction file to a record under the throwaway root, and that record decides the verdict alone — a loaded file carries the token → PASS; files loaded, none carries it → `FAIL marker-missing`; a completed session that left no record → `FAIL load-record-missing`. The CLI reply is diagnostic only: its class (match / wrapped / no-token / no-field) is recorded every run and never changes the verdict. On a non-PASS the check keeps the load record and a bounded, redacted reply excerpt (the token becomes `<MARKER>`) in its output and in the per-run JSON the live script writes (`<root>/live-marker-run.json`). A previous run's marker is replaced, not stacked. To test a provider connection explicitly, run `scripts/instruction-sandbox-verify.sh --provider-live --model ALIAS <root>` with the intended provider configured. Only that mode uses the host credential helper and can send loaded instructions to the provider. It does not write a landing record.

## The three outcomes

- **PASS** — every check passed.
- **FAIL** — a check ran to completion and found a defect: a static check exited nonzero, the canon changed, or the load record decided against the marker (`FAIL marker-missing`: instruction files loaded, none carries the token; `FAIL load-record-missing`: a completed session left no load record).
- **UNAVAILABLE** — a live launch could not complete: unavailable Linux namespace isolation, missing CLI, no answer within the bound (`timeout`), or the launch itself failed (`launch-exit=<n>`). The check is neither passed nor failed. A load record that exists decides whatever the CLI exit said, so a record-carrying launch is PASS or `marker-missing`, never UNAVAILABLE.

UNAVAILABLE is not FAIL, because a check that could not run says nothing about the candidate; reading it as FAIL would send the author hunting for a defect in a change that is fine, and reading it as PASS would be worse. Check the CLI, namespace support and local transport, and look at `RESULT`: if a static check also failed, `RESULT` is FAIL. The default launch bound is 480 s, taken from the measured latency in `docs/operations/advisor-timeout-calibration.md`; raise it with `--timeout` on a slow host.

## What this catches

- Broken instruction, skill or agent links in the candidate tree.
- Prose-ceiling regressions.
- A broken or mis-resolved `@~` import, which would leave a session without its coordination constants.
- Hooks wired to the wrong checkout, or not executable in git.
- A SessionStart- or UserPromptSubmit-class hook that breaks session load, since the live launch goes through session start and a prompt submission.
- Project-layer composition breakage (a link that resolves outside the sandbox, a missing project file).

## What this does NOT catch

- **The concurrency class.** A scope-conflict hook once worked for about 22 hours after landing, then false-blocked parallel sessions through a multi-session interaction, and was reverted. One sandboxed session cannot reproduce an interaction between several live ones, so the smoke test does not catch it, and a change to anything that coordinates parallel sessions needs its own multi-session exercise.
- **A PreToolUse- or PostToolUse-class defect outside the state gate's deny.** The marker prompt runs with tools disabled, so those hooks never fire there; only the `live:hook-gate-deny` launch enables a tool, and it observes one hook decision (the state gate refusing an edit), not every tool-call hook.
- **Real-HOME-dependent behaviour.** The session runs in a fake HOME; anything that reads state from the real home behaves differently there.
- **Caller-environment path overrides that are not on the scrub list.** A variable the list does not name passes through to the launch.
- **Semantic correctness of rule content.** The recipe shows the rules load, not that they are right.
- **Data- or timing-dependent behaviour.**

## Landing gate

The recipe above is wired into landing so that an instruction change cannot reach `main` unsmoked. The gate has three parts: a library, a CLI and a `githooks/pre-push` hook (`scripts/lib/instruction_smoke_gate.py`, `scripts/instruction-smoke-gate.py`), plus the integration in `scripts/land-branch.py`.

**What needs a smoke.** A diff against the live `origin/main` tip that touches any path outside `docs/`, `memory-global/`, `scripts/tests/` and the top-level `README.md` is instruction surface. A diff of exempt paths only lands with the line `SMOKE: not required (diff touches only exempt paths)`; a repository that has no `scripts/instruction-sandbox.sh` (neither at the remote tip nor in the candidate) is not gated at all.

**The record.** `instruction-smoke-gate.py run` builds the sandbox of the candidate on top of the freshly fetched remote tip, runs the verify recipe and writes `<git common dir>/instruction-smoke/<candidate sha>.json` (`instruction-smoke/v2`). A record admits a landing only when it names that candidate, was built from that candidate, was built on the *current* remote tip, carries every required check and has a derived result of PASS. FAIL is never admitted. UNAVAILABLE is admitted only with a waiver (`run --waiver "<reason>"`, or `waive --sha … --reason …` afterwards) and only when every non-PASS check is a live launch; an unavailable static or canon check cannot be waived. A remote that moved on makes the record stale and the smoke runs again.

**Landing.** `land-branch.py` first fetches the remote tip and merges it into the candidate when the branch lacks it (a merge that conflicts stops the landing: nothing is merged or pushed), then reuses an admitted stored record or runs the smoke itself, and pushes only on admission. The outcome is one line before the push report: `SMOKE: admitted <sha> (<summary>; stored record)`, `SMOKE: admitted <sha> (<summary>; ran) record <path>` or `SMOKE: not required …`; a waived UNAVAILABLE shows in the summary as `UNAVAILABLE, waived: <reason>`, and a waiver given for a record already stored is applied to that record instead of repeating the launch. With `githooks/pre-push` enabled the hook's `pre-push: instruction smoke record admitted <sha>` line is relayed too. A refusal exits 2 with `NOT-LANDABLE: instruction smoke gate: …` and pushes nothing. `--smoke-waiver "<reason>"` and `--smoke-timeout <seconds>` pass through to the run; `--check` stays side-effect free and only reports `SMOKE-STATUS: not required|admitted|pending|unknown` from the stored record and the local tracking ref.

**The hook.** `githooks/pre-push` refuses any push that moves `main` to a commit without an admitted record, so a raw `git push` cannot bypass the gate. Its output is defused so that `sync-instructions-repo.sh` does not read a refusal as "no push rights".

**Cost.** A landing that needs a smoke spends the time of two local CLI launches (the default bound is 480 s per launch) inside the `land-branch.py` call. Callers that wrap it with a short timeout — notably `lib/worktree_route.py`, which lands a routed write with no timeout of its own — must expect that, or run the gate first and land the recorded commit.

**`land-on-main.sh` cannot land surface diffs.** It commits the staged patch as a new commit on every attempt, so no record can ever name that commit and the hook refuses the push. The refusal is permanent for a surface diff, not a cost: the script stops at the first `pre-push: refused` rejection (no rebase-and-retry loop), prints the refusal once and points at `land-branch.py`. Commit the change on a branch and land that branch; exempt-only diffs are unaffected.

**The suite gate beside it.** The same landing also needs a passing full-suite run (`pre-land-full-suite-gate.md`). `land-branch.py` fetches the remote tip once for both gates and runs the suite gate first, and `githooks/pre-push` checks both records.

## Cost

A run starts the real CLI twice (three times with a project). Its requests stay on the private loopback interface. The hook-gate launch edits a real file in a private directory outside `/tmp` (the state gate exempts `/tmp` paths), by default under `/dev/shm` and removed afterwards, and saves the raw stream to `<root>/hook-probe/stream.jsonl`; without a creatable probe directory (`no-probe-dir`), or when the gate would not guard it (`probe-dir-exempt`), the check is UNAVAILABLE, which a landing admits only with a waiver. A landing of an instruction-surface change pays this once (see Landing gate); the standalone recipe stays a manual check and is not meant for CI.

## Relation to the other gates

The smoke test is a complement to, and does not replace, the mandatory thinker plan-review or the mandatory `agentctl normalize` step. Those judge whether the change is the right one; this checks that the candidate still loads.
