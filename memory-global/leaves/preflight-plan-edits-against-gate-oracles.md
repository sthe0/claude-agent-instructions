---
name: preflight-plan-edits-against-gate-oracles
description: An agent editing a machine-gated plan pre-flights the edit against the gates' own oracles — size measured the way the size gate measures it, strict parse the way the submission gate parses it — and asks reviewers to attest the live bytes with a reproducible digest, before a refusal or a spawn is spent.
type: reference
created: 2026-12-06
last_verified: 2026-12-09
---

# Pre-flight plan edits against the gates' own oracles

## Difficulty

The r45e replan loop of core-telemetry-db spent **five replans converging format while the fix itself never changed**: (1) a supplies element missing on the 17→40 edge; (2) stage 17 rendering to 70181 chars over the 70000 `plan-stage-max-chars` limit — measured venue-annotated by the gate, while the raw-file estimate had read 63818 and looked safe; (3) a structural remedy (splitting the node into a doing half and a requirements half) refused by the loader because a requirements-only stage is outside its 8-element stage vocabulary; (4) each byte change invalidating the recorded thinker pass — a cached verdict bound to old bytes, then a digest of an already-deleted file — so a fresh attestation was paid after every refusal. Every defect surfaced only at the moment a gate fired, one submission attempt per catch, and the review spawn was paid on bytes the gates then refused. The report.py engine-acts change was identical from the first replan to the fifth; the loop burned review rounds on grammar the oracles could have checked in seconds.

## Guidance

Before submitting an edit to a machine-gated artifact — a replan, a rendering, any artifact a gate will judge — run the gates' own oracles on the candidate bytes, never a re-implementation of what the gate "probably" checks:

- **Size, the way the size gate measures it.** Render through the submission seam itself (`plan_size_blocks`, the venue-annotated render of the typed plan); a raw-file character count is a different measure and diverges exactly at the limit (raw 63818 vs the gate's 70181 here).
- **Parse, the way the submission gate parses it.** Load the plan with the gate's own loader in strict mode (element-named edges, the 8-element stage vocabulary) before submitting; a remedy invented without reading the vocabulary is refused only at the gate, one round later.
- **Attestation on the live bytes, with a reproducible digest.** A recorded reviewer pass binds the digest of the exact bytes the reviewer read. Pre-validate every submission seam **before** the review spawn, so the attestation is paid once, on bytes that will actually clear; after any byte change, ask a fresh attestation on the live file — never reuse a cached-context verdict.

The same pre-flight applies to any spawn about to be paid on the artifact: an oracle pass costs seconds before the spawn; a refusal after it costs the spawn and the rework round. The goal shape is one replan that clears every machine gate in a single pass, so the review recorded on those bytes stays bound and the chain proceeds without another round.

## See also

- [[probe-contract-before-authoring-engine-artifacts]] — the authoring-time statement of the same rule: read the engine's own contract (parser source, order file, `--help`) before writing an artifact it will parse. This leaf adds the edit side — re-submitting already-reviewed bytes — and the digest-bound attestation axis.
- [[pre-check-review-round-budget-before-spawning]] — the budget these refusals spend: read the remaining review-round budget before spawning each mandatory round.
