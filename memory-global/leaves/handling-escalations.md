---
name: handling-escalations
description: "Route specialist replies by their parsed marker and engine directive. Check permissions, unclear intent, technical failure and delivered evidence separately."
review_sources: [skills/specializations/_shared/marker-protocol.md, scripts/agentctl/dispatch.py, scripts/agentctl/cli_dispatch.py]
type: reference
created: 2026-06-04
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Handling specialist escalations

Use the [shared protocol](../../skills/specializations/_shared/marker-protocol.md), the specialist's role and the returned directive. `scripts/agentctl/dispatch.py` recognizes the markers and `scripts/agentctl/cli_dispatch.py` routes dispatched children.

## Current guidance

Inspect the extracted marker and actual stage status before retrying. A marker alone never grants authority or proves completion.

- `PLAN-READY:` on dispatch parks for explicit user approval of the fresh plan. Follow the directive and present the plan before implementing it.

- `CLARIFY:` asks for a missing fact or choice. Answer from evidence if possible. Ask the user about unresolved intent.

- `REPLAN:` reports a plan-level mismatch. Evaluate the proposed change against the order and follow the engine's approval path.

- `PERMISSION-REQUEST:` concerns a specific action. Check the resource, existing grant and user authority before deciding. Preserve a denial. After an authorized change, inspect `agentctl stage-grants` before retrying. The client can still impose its own restrictions.

- `ESCALATE:` and `LOOP_DETECTED:` can park a blocked stage. Resolve the cause and any outstanding user decision before resuming.

- `INCOMPLETE:` calls for a checkpoint. Inspect the partial work and remaining criterion. Resume only what remains.

- `COMPLETED:` calls for a comparison against the user's intent, actual artifact and required checks. Record the observed result.

- `REVIEW:` carries a review verdict in the review workflow. Generic dispatch can park this marker as blocked. `RESOURCE-REQUEST` inside a completion is a nested request.

## Technical failures

An infrastructure failure or exhausted context can produce `CHILD_INFRA_FAILURE` or `CHILD_EXHAUSTED` without a normal reply. Check existing work and whether a retry, smaller brief or eligible re-attestation is warranted. For malformed output, inspect the raw reply before assuming the work failed.
