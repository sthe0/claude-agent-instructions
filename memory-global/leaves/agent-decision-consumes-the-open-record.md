---
name: agent-decision-consumes-the-open-record
guidance: "Check which open difficulty record supports the decision. A qualifying agent decision consumes that record and cannot reuse it for another decision."
description: Each agent-authored agentctl decision (plan-review override, fire-acknowledge, renegotiation continue) consumes the OPEN difficulty record's content-id — one decision per record; on a release's reflection exit run the override while the nested record is still open, then difficulty-close, then fire-acknowledge, or the consumption retargets onto the parent and strands the later act.
type: reference
created: 2026-11-30
last_modified: 2026-12-24
last_verified: 2026-11-30
---

# One agent decision consumes the open record

## Difficulty

A recent PR-delivery planning cycle (session 6c549bb8): an agent-authored `plan-review --verdict override --reviewer agent` and an agent `fire-acknowledge --by agent` were both needed to exit a review-budget release. Both acts consume **the open record's content-id** (`state.difficulty`, the sha256-of-{declaration,investigation,critique} prefix in `agent_ack_difficulty_ids`) — one agent decision per record, and a record that already discharged an earlier decision is refused. The corrective chain was run in the wrong order: `difficulty-close` on the nested release record **before** the override, so the close made the **parent** the open record again and the override consumed the **parent's** id — spending it before the fire-acknowledge could use it. The fire-ack then refused ("this difficulty record already discharged an earlier fire", ESCALATE_TO_USER), and the only way through was a fresh nested record (declare → investigate → critique → normalize) consumed by the fire-ack instead.

## Guidance

The consumption rule: **an agent-authored decision consumes the OPEN record** (`_difficulty_id(state.difficulty)`) — the record at the top of the difficulty stack, and after `difficulty-close`, the parent. So on a release's reflection exit, where a chain needs several agent-authored acts, order them:

1. **`plan-review --verdict override --reviewer agent`** — while the nested release record is **still open** (it consumes that record's id);
2. **`difficulty-close`** — archives the nested record, parent becomes open;
3. **`fire-acknowledge --by agent --decision revise`** — consumes the **parent**'s id (or a fresh complete record if the parent is spent).

Never run `difficulty-close` first when a later act in the same chain still needs to consume a record: closing swaps the open record, retargeting the next consumption onto the parent — an id that may already be spent. A refused agent decision names the spent record in its refusal; the honest repair is a **fresh** nested record worked complete (declare with hypotheses ≥2, critique with structured cause and `differences_to_remove`, a real normalize — a waiver does not discharge), then let the refused act consume that.

The same rule covers `renegotiation continue` and any future agent-authored decision: check `agent_ack_difficulty_ids` in the state before authoring one — if the open record's id is already in the list, the act will refuse.

## See also

- [[effort-divergence-trigger]] — the fire-acknowledge contract and the agent/user split of fire ownership.
- [[pre-check-review-round-budget-before-spawning]] — the budget whose exhaustion routed the session into the release this chain exits.
- `scripts/agentctl/cli_common.py` `_agent_self_decision_refusal`, `cli_replan.py` `cmd_fire_acknowledge` — the mechanical source of the rule.