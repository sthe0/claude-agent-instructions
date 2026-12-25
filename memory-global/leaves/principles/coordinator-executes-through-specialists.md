---
name: coordinator-executes-through-specialists
description: "Apply the specialist role inline when permitted. A separate process needs a suitable task, client support and authority to delegate."
review_sources: [CLAUDE.md, skills/specializations/_shared/marker-protocol.md]
type: reference
schema: principle/v1
generality: 2
domain: coordination
grounded_in: [regularity:root-direct-edits-accumulate-context-and-skip-review]
grounding_judged: 186afb808ec1493d88e5894206089f7307a4ec9e6a4a1b55af398d3ecf53fc21
grounding_override: "Stamp: the leaf is not edited in this conversion and its grounded_in is fixed as the leaf states it; the judge finds the listed grounds support the central rule but not every clause, which a later curator split of the leaf can address."
created: 2026-06-26
last_modified: 2026-12-24
last_verified: 2026-12-24
rule_derived: "Seed principle lifted from a coordinator-pitfalls row (ADR-0001 S2.5); no experience leaf recorded."
---

# Choosing how to apply a specialist role

## Current guidance

A role supplies a method. When working inline, keep the conversation and constraints. A spawned process needs its own brief, scope and checks. Follow the client and user restrictions on delegation. A denial to a child never grants the parent permission. A parent can only take a step covered by its own authority.

## Principle

Because root-direct edits accumulate context and skip review ([[root-direct-edits-accumulate-context-and-skip-review]]), for the goal of a lean, controllable and verifiable main thread, achieve production change by **dispatching the work to a specialist** (inline or spawned) rather than editing directly from the root. Root-issued `Bash`/`Edit`/`Write` on substantive production work is a difficulty signal — the exceptions (small change ≤ `small-change-max-lines`; gated repo writes that a spawn would be denied) are named carve-outs, not the default.

## Goal class

A root coordinator thread that stays lean, controllable and verifiable across a long task: low per-turn context cost and every production change reviewed and checkable through a return marker.

## Generality

Level 2 — ranges over the class of coordination tasks: any session where the root is the entry point
and the work exceeds the *small change* bar. It does not claim level 3 because two concrete carve-outs
(small change, gate-denied repo writes applied in-thread) genuinely invert it.

## Grounded in

- [[root-direct-edits-accumulate-context-and-skip-review]] — Production work done directly by the root coordinator accumulates file reads and tool output in the one context every later turn pays for, and passes through no separate actor who could review it.

## Refutation

The principle fails its goal if sessions that dispatch substantive production work end with root contexts no leaner, or with no fewer unreviewed defects, than sessions that edit from the root.

## See also

- [Core instructions](../../../CLAUDE.md) for task classification and specialist selection.
- [[result-checked-against-its-result-image]] — the verification half of the same loop.
- `docs/adr/0001-consensus-architecture.md`.
