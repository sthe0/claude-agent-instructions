---
name: preflight-plan-edits-against-gate-oracles
description: An agent editing a machine-gated plan pre-flights the edit against the gates' own oracles — size measured the way the size gate measures it, strict parse the way the submission gate parses it, check commands executed the way record-result executes them (negative-control exit polarity, engine preconditions) — and asks reviewers to attest the live bytes with a reproducible digest, before a refusal, a spawn or a launch window is spent.
type: reference
created: 2026-12-06
last_verified: 2026-12-15
---

# Pre-flight plan edits against the gates' own oracles

## Difficulty

The r45e replan loop of core-telemetry-db spent **five replans converging format while the fix itself never changed**: (1) a supplies element missing on the 17→40 edge; (2) stage 17 rendering to 70181 chars over the 70000 `plan-stage-max-chars` limit — measured venue-annotated by the gate, while the raw-file estimate had read 63818 and looked safe; (3) a structural remedy (splitting the node into a doing half and a requirements half) refused by the loader because a requirements-only stage is outside its 8-element stage vocabulary; (4) each byte change invalidating the recorded thinker pass — a cached verdict bound to old bytes, then a digest of an already-deleted file — so a fresh attestation was paid after every refusal. Every defect surfaced only at the moment a gate fired, one submission attempt per catch, and the review spawn was paid on bytes the gates then refused. The report.py engine-acts change was identical from the first replan to the fifth; the loop burned review rounds on grammar the oracles could have checked in seconds.

A second instance of the same class (2026-12-15, same task, same r45e authoring round): the stage-39 negative-control wrapper was born with **inverted exit polarity** — failure legs `exit 1`, healthy discriminating path `exit 0`, which equals the criterion's `expected_exit = 0`, so record-result read a healthy mutation control as "did not fail on bad input" (`control_not_discriminating`) while the control itself was green with both mutants killed. The criterion declared its own inverted polarity as the intended done state (`expected_negative_exit = 0`, done_criterion "the negative control exits 0"), so three plan versions and their reviews — all reading the plan against itself — could not see it; the engine's canonical form (mandate.py's stage template: "the verify_command exits 0 and the negative_control exits 1") and the green stage-17 wrapper both said the opposite. Armed behind **eight capacity-window rounds without one end-to-end execution**, both its defects (the PENDING precondition — record-result refused because next-stage had not been run — and the inverted polarity) surfaced only after the eighth window finally let record-result run it. Stage 36 carried the same inverted wrapper and would have refused identically at its record.

## Guidance

Before submitting an edit to a machine-gated artifact — a replan, a rendering, any artifact a gate will judge — run the gates' own oracles on the candidate bytes, never a re-implementation of what the gate "probably" checks:

- **Size, the way the size gate measures it.** Render through the submission seam itself (`plan_size_blocks`, the venue-annotated render of the typed plan); a raw-file character count is a different measure and diverges exactly at the limit (raw 63818 vs the gate's 70181 here).
- **Parse, the way the submission gate parses it.** Load the plan with the gate's own loader in strict mode (element-named edges, the 8-element stage vocabulary) before submitting; a remedy invented without reading the vocabulary is refused only at the gate, one round later.
- **Attestation on the live bytes, with a reproducible digest.** A recorded reviewer pass binds the digest of the exact bytes the reviewer read. Pre-validate every submission seam **before** the review spawn, so the attestation is paid once, on bytes that will actually clear; after any byte change, ask a fresh attestation on the live file — never reuse a cached-context verdict.
- **Check commands, the way record-result executes them.** A stage's `verify_command` and `negative_control` are engine inputs, not prose: before arming a launch window (or any wait) on them, walk them against the engine's own contract — the negative control must exit a code **different from `expected_exit`** on the discriminating path (canonical form: verify exits 0, negative control exits 1), and the engine's preconditions must hold (the stage is active: `next-stage` before `record-result`). A criterion whose `done_criterion` restates its own wrapper cannot be checked against itself; the engine's stage template and the sibling stages' green wrappers are the oracles. A wrapper never executed once end-to-end is armed but unverified — its first execution must not be behind the eighth launch window.

The same pre-flight applies to any spawn about to be paid on the artifact: an oracle pass costs seconds before the spawn; a refusal after it costs the spawn and the rework round. The goal shape is one replan that clears every machine gate in a single pass, so the review recorded on those bytes stays bound and the chain proceeds without another round.

## See also

- [[probe-contract-before-authoring-engine-artifacts]] — the authoring-time statement of the same rule: read the engine's own contract (parser source, order file, `--help`) before writing an artifact it will parse. This leaf adds the edit side — re-submitting already-reviewed bytes — and the digest-bound attestation axis.
- [[pre-check-review-round-budget-before-spawning]] — the budget these refusals spend: read the remaining review-round budget before spawning each mandatory round.
