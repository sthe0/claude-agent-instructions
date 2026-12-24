---
name: probe-contract-before-authoring-engine-artifacts
guidance: "Before writing a plan or control, check the real parser, data contract and consuming code. Confirm that the result loads and reaches its consumer."
description: Before authoring an engine-structural artifact — carrying agreed-order text into a plan, writing a stage's securing marks, typing supplies edges, or naming a tool's contract inside a verify script — read the engine's own contract first (the order file, the parser source, the tool's --help); an artifact written from memory surfaces only at a submit refusal or costs a full review round.
type: reference
created: 2026-12-02
last_modified: 2026-12-24
last_verified: 2026-12-02
---

# Probe the contract before authoring engine artifacts

## Difficulty

The disk-guard-remainder planning cycle (session bb74216a): six review rounds at ~14.3 USD against the ~6–7 the order priced. Rounds 1–5 each grounded one unprobed tool contract inside the check scripts (slices re-reviewed 15→13→4→2→3); round 6 passed all 15 content slices at digest 6ff02021 — and the submit gate then refused three more times on structure no reviewer round covers: the agreed K1 constraint carried paraphrased ("inside it" for "inside the tree"; the order-agreement digest hashes the constraint text itself), 14 securing marks written as prose where the conditions parser requires a literal `cmd => result` shape, one element-less supplies edge where substantive plans require typed elements. The `plan` node event had also never been fired, surfacing only as a submit transition refusal. Every refusal was memory-vs-contract: the artifact was authored from recall, and the first checker of the engine's own grammar was the submit gate, at a round of budget per catch.

## Guidance

Before writing an artifact the engine will parse, hash or type-check, read the thing that does the parsing/hashing/typing — not recall of it:

- **Agreed-order text** → carry verbatim from the order file; the agreement digest is over the text, and one paraphrased word fails the gate.
- **Securing marks** → the `[probe: cmd => result]` literal shape (`conditions_securing.py`); a mark is a parse, not prose.
- **Supplies/depends_on edges** → the plan validator's typed-element requirement for substantive plans (`[[stage.supplies]] on = N, element = "…"`).
- **A tool contract inside a verify script** (flags, exit semantics, accepted identifiers) → probe `--help`/source at planning time; each unprobed contract here cost a full review round to ground.

Reviewers verify content; the submit gate is the first reviewer of grammar. Catching grammar there spends the task-level round budget — the same pool the converged pass needs to be admitted on — so the cheapest moment to ground every engine-facing fact is authoring time. (The user's 2026-11-17 lesson prices the same category on the fix-options side: open the tool's `--help` before offering fixes around its check.)

## See also

- [[pre-check-review-round-budget-before-spawning]] — the budget these grammar catches spent; read the remaining budget before spawning each mandatory round.
- [[verify-artifacts-before-presenting-to-user]] — the same live-bytes-over-memory axis, on the presentation side.
- [[capability-before-offload]] — the `--help` probe on the offload axis.
