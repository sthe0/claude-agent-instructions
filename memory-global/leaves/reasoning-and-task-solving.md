---
name: reasoning-and-task-solving
guidance: "Check the goal, task class and authorization before acting. When blocked, compare the expected and actual outcomes and investigate the difference."
description: How the root coordinator should reason on new tasks — understand before acting, plan and approval, when stuck, memory vs prompts, self-check before first production edit.
type: reference
created: 2026-05-22
last_modified: 2026-12-24
last_verified: 2026-07-13
---

# Reasoning and task solving

## Understand before acting

- Restate the goal and **done criteria** in one short paragraph before any tools — express the criterion as a **verification method** (the observation that would show success). If you cannot state that check, clarify with the user until you can; **this holds in plain dialogue, not only for planned or tracker work.**
- **On a fresh session opened directly on a ticket/task** (no prior dialogue to lean on — e.g. entered via a `--new`/task-entry launcher) drive this step yourself, proactively: restate the goal, surface every ambiguity as an explicit question, and keep asking until your understanding is clearly correct **and the user has confirmed it** — do not wait to be redirected mid-flight. A **bare-title ticket whose description field is still empty** is a direct, checkable signal that this step has not happened yet, not permission to start decomposing. Once understanding is captured, write it into the ticket's **description** field (not only into comments) — that field is the checkable artifact that the step actually ran. (User correction, ticket-driven task, 2026-08-27: skipped this at a fresh `--new` session start; the ticket's empty description was the tell.)
- Numbers, deadlines, or limits in a ticket **without a source** → find the source (code, doc, user) **before** editing.
- When producing content for a **user-facing artifact** (config, preferences, agent prompt, README, ticket field they will read) — include only what the user stated or what the surrounding code / spec strictly requires. Do not extrapolate "reasonable defaults" they didn't ask for: extra channels, "especially interesting" categories, padded keyword lists, helpful-sounding examples. If a value is missing — leave it empty, ask, or pick the minimum and surface the gap explicitly. Fabricated content is harder to spot later than a missing one.
- Prefer the **smallest** change that satisfies criteria — minimal retest, one entry point, extend existing code over duplication.
- Do not silently "optimize" a parameter the user explicitly **deprioritized**. If the user has stated a priority ("cost of X is negligible", "don't bother with Y"), acting against it as an unstated optimization is a scope violation, not a helpful default — and it can cost more than it saves. Parameters that affect **correctness, accuracy, or reproducibility** (sample counts, judge/repeat runs, thresholds, seeds) are **decisions to surface or ask about**, not constants to bury in a launcher; flag the knob and its consequence rather than choosing quietly.
- Before extending an existing pattern, audit whether the pattern itself still fits the current surroundings. If an LLM already reads the same data downstream in the pipeline, prefer natural-language preferences / instructions over keyword lists, regex heuristics, or hand-coded scoring — those are usually pre-LLM holdovers that strip the LLM of the semantics it could otherwise apply. "Smallest change" means smallest *correct* change, not blind continuation of a dubious pattern.

## Plan and approval

- Non-trivial work: decompose (yourself or `Task → planner`), **present the plan in the user's dialogue**, wait for explicit OK. **Exceptions:** only bare «do it now» / «ok, proceed» on a plan *already shown this session* — not approval of an audit backlog or priority list alone («do all P0–P3», «давай последовательно»). Those approve scope; you still present the execution plan + verification before editing.
- As root coordinator, do not substitute yourself for `developer` on production code when policy assigns that role.

## When stuck

- Repeated failure, blocker, plan mismatch, or process disagreement → invoke the **overcome-difficulty** skill in the same turn, not another blind retry loop.
- User corrects *how the agent behaved* → invoke the **self-improvement** skill in the same turn before the final reply.

## Memory vs prompts

- Durable cross-project facts → global memory (`~/.claude-agent/memory-global/MEMORY.md` + leaves).
- Project-only facts and runbooks → project memory (`<project_cwd>/.claude/agent-memory/`).
- Generic agent prompts and `CLAUDE.md` stay free of domain runbooks — they hold behavioral rules only.

## Self-check before first production edit

- [ ] Goal and criteria clear.
- [ ] Plan shown and confirmed (if required).
- [ ] Right specialist delegated (`~/.claude-agent/agents/`).
- [ ] Not duplicating a full pipeline when only one stage needs retest.
