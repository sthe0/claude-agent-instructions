---
name: claude-md-elaboration
description: "Rationale for selected Core rules. Check CLAUDE.md for current scope, approval, delivery and memory requirements."
review_sources: [CLAUDE.md]
type: reference
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:text-loaded-into-every-session-is-paid-for-by-sessions-that-never-consult-it]
grounding_judged: f942689aab87a05e4dd147d211c56c8e2142a407dd1f38662ebfcf440206196c
created: 2026-10-26
last_modified: 2026-12-24
last_verified: 2026-10-26
---

# Why the Core instructions use these boundaries

## Difficulty

When a client imports the Core instructions, each extra paragraph uses context on every task. Duplicating a directive in a leaf also leaves two versions to maintain. A role may then follow a dated exception after the actual rule has changed.

## Principle

To keep the always-loaded CLAUDE.md under its character ceiling without deleting any rule, keep each rule's directive in CLAUDE.md and move its rationale, worked detail and enumerations into this leaf under the same heading, editing a rule in CLAUDE.md first and moving the elaboration here when its wording grows back.

## Goal class

keeping an always-loaded rulebook short without losing rules

## Grounded in

- [[text-loaded-into-every-session-is-paid-for-by-sessions-that-never-consult-it]]

## Guidance

Use the [Core instructions](../../CLAUDE.md) for the current rule and the active adapter for available tools. Preserve user constraints, including a request for a report only. Keep the rationale here and verify changeable details at the source.

### Classify task weight first

The risk depends on the effect. A one-line command that publishes a change can carry more risk than a long local comparison. Before deciding how to proceed, identify what will change, what the user authorized and what would demonstrate completion. A short clarification usually needs only an answer. A tracker link can supply evidence without assigning the ticket.

Scope, planning and individual steps are separate decisions. An approved plan can contain small steps executed in context. A change to the destination, external effect or success criterion calls for a fresh scope check. See [[acting-without-asking]] for concrete boundaries.

### Coordination spine

Review the object that exists. An order draft can be reviewed before it contains stages. Plan-specific checks then apply to the version actually under review. Look up the [current commands and state transitions](../../scripts/agentctl/README.md) before replaying a dated recovery sequence. Preserve the current state, command output and relevant revision so a later check can reproduce the decision.

### Escalation to the user

Distinguish a missing fact from a decision reserved to the user. Check accessible sources first. A stale checkout or a missing tool can mimic a contradictory requirement. If a genuine choice remains, explain the effect on the goal, timing or risk. A choice local to one later stage can often wait until that stage while independent work proceeds.

Use the question mechanism available in the current client. Present only the decisions that remain open. When a check requires a specific answer format or an engine marker, preserve it in the supported field. A question alone supplies no authorization.

### Acting without asking

- A read or dry run may still contact a service, spend a quota or update remote state. Check the actual arguments and destination.
- Repeated permission prompts can signal a routing problem. Check the approved profile and target first. Changing a role or granting broader access has its own effects.
- Local edits, a commit, a push, a review comment and integration have different audiences. Preserve the requested stopping point. See [[landing-discipline]].

### When the work is stuck

Keep the intended result, observed divergence and evidence distinct. A red status can mean a broken artifact, a broken check or an unavailable dependency. Establish the cause before repeating the same step. If the problem is effort rather than output, inspect the segment and thresholds in [[effort-divergence-trigger]]. For corrections to behavior, identify the actual rule, missing evidence or unavailable capability before proposing a durable change.

### Delegating to specialists and skills

An inline role retains the conversation. An independent review needs enough context to check the artifact without relying on the author's reasoning. Follow the client's delegation rules, the approved scope and the budget. A continuation may need the same worktree, artifacts or state. See [[spawning-specialists]] and [[delegatable-work-patterns]].

### Long-running jobs

A run link in a local log is invisible to the user. A sleeping process can outlive its reporting channel. Preserve the run identity, choose an available waiter and verify the actual output. See [[long-job-monitoring]].

### On task resolution

Technical verification, the user's confirmation of resolution and authorization to record experience answer different questions. A working implementation can miss the user's requested outcome. A successful one-off task may teach no reusable lesson. See [[recording-experience]] for how to identify and extend an existing difficulty.

### Memory

A personal-looking path can resolve to a shared project directory. Check the resolved path and audience. If one fact appears useful at multiple scopes, choose the most specific authorized home and link to it where appropriate. Check dates and mutable details before using a stored fact. See [[memory-usage]] and [[memory-temporal-frontmatter]].

### Cost discipline

A long transcript can increase later input even when the next message is short. Cache reads, billed units and a provider's quota window measure different things. Keep comparisons within the same launcher, profile, model and accounting window. Consult [[token-economy-plan]] for dated measurements and [[autocompact-threshold-policy]] for client differences.

### Instruction language and instructions repository

The audience of the reply and the maintainers of the repository can use different languages. Apply the current language policy to each artifact. Check the [repository workflow](../../skills/self-improvement/policy.md) before publishing any authorized change.

## See also

- [Core instructions](../../CLAUDE.md) define the current rules.
- [Configuration](../../config.md) defines shared thresholds and budget tiers.
- [[coordinator-objective]] describes how to weigh user time, reliability and cost.
