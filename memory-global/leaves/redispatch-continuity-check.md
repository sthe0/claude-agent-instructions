---
name: redispatch-continuity-check
description: "Before repeating work, check delivery edges, the actual worktree and prior results. A declined re-attestation can fall through to a new spawn."
created: 2026-08-28
last_modified: 2026-12-24
last_verified: 2026-12-24
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-dispatcher-that-tracks-a-units-status-but-not-its-artifact-restarts-a-repeat-dispatch-from-nothing, regularity:a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on, regularity:a-controls-defects-surface-only-when-it-is-executed, regularity:a-remedy-named-in-prose-can-denote-a-cheap-query-or-an-expensive-rewalk, regularity:a-stage-control-is-re-evaluated-after-its-world-has-changed]
grounding_judged: 3d95fab28ecdbecec44b18cf9e138345b7f957893c8f0be95532ca042a4048fa
grounding_override: The leaf bundles several clauses resting on different regularities; across two judge rounds the judge alternately names a missing ground and then an irrelevant one among the added grounds, so no single grounded_in satisfies both; the repair is a per-clause split of the leaf, a content change outside this in-place conversion.
review_sources: [scripts/agentctl/cli_dispatch.py, scripts/agentctl/cli_replan.py]
type: reference
---

## Difficulty

The dispatcher decides whether to continue a delivery from the dependency edges. See `scripts/agentctl/cli_dispatch.py`, function `_continuation_worktree`. A dependency on a spawned stage qualifies with an explicit `continuation` edge or the default inference. An artifact-only edge does not qualify by itself. A qualifying edge uses the declared delivery worktree or the task default when a repository root is available. An independent stage does not inherit a previous attempt through this mechanism.

Re-dispatch is the normal consequence of a permission block or a verify failure, so
this is not an edge case. Observed 2026-08-28: four successive dispatches of one
stage each forked a different worktree, never saw the completed-and-code-reviewed
deliverable sitting in a sibling worktree, and re-derived it from scratch —
~$25 and ~6 active hours on a deliverable that was already done and whose
`verify_command` already passed. Nothing noticed until the effort-divergence
trigger fired on the absolute replan count, four spawns too late.

## Principle

To avoid re-deriving finished work, before re-dispatching a stage that was dispatched before, list the repo's .claude/worktrees/, check git log in each candidate and run the stage's verify_command directly against it; if it passes, close the stage with agentctl code-review and record-result instead of spawning a developer; after a substantive replan dispatch a formerly passed stage with --re-attest; confirm grants with stage-grants rather than assuming resolve-permission behavior; read a plan's declared field back through the loader rather than trusting the plan's prose.

## Goal class

redispatching a stage without re-deriving finished work

## Grounded in

- [[a-dispatcher-that-tracks-a-units-status-but-not-its-artifact-restarts-a-repeat-dispatch-from-nothing]]
- [[a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on]]
- [[a-controls-defects-surface-only-when-it-is-executed]]
- [[a-remedy-named-in-prose-can-denote-a-cheap-query-or-an-expensive-rewalk]]
- [[a-stage-control-is-re-evaluated-after-its-world-has-changed]]

## Current guidance

1. Inspect the active plan, prior attempt, delivery venue and candidate revisions. Include the declared worktree, `git worktree list` and any relevant partial files. Verify ownership and scope before reusing work.
2. Check what the stage's verification command does, including writes and external effects. Run it in the authorized venue. A passing check alone cannot substitute for the required review or an approved result.
3. For an eligible previously passed stage after replanning, `agentctl dispatch --re-attest` checks the saved stage, current digest, verification and review requirements. A failed eligibility check can fall through to a real spawn. Inspect the stage and budget before using this path.
4. Where the engine permits recording existing work, complete the required review and record the actual result. Re-dispatch only for the remaining work.

## Permission and continuity checks

- **`agentctl resolve-permission --decision granted` was cosmetic as of 2026-08-28 — no longer true for `--scope stage|once`.**
  At the time this was observed, `cmd_resolve_permission` cleared engine state and returned a continuation
  string via `continuations.permission_granted()` without writing to any permissions file or touching
  `spawn-specialist.py`'s static `DEVELOPER_SETTINGS_ALLOW` list, so granting and re-dispatching reproduced
  the identical block every time. The resource-model work since then closed that gap for `stage`/`once`
  scope: `resolve-permission` now additionally **materializes** the grant onto the active stage as a runtime
  `[stage.grants]` entry via `--rule <rule>` / `--add-dir <PATH:MODE>`, validated through the same
  `grants.validate_rule`/`validate_add_dir` path every declared/derived grant passes — see
  `scripts/agentctl/README.md` § Commands, `resolve-permission` row. Confirm via `stage-grants` before
  re-dispatching rather than assuming either the old (cosmetic) or new (materializing) behavior.
- **Claude Code Bash allow-patterns match the literal command string, not a resolved
  path.** `Bash(python3 samples/judge-latency/sample_x.py:*)` does **not** match
  `python3 sample_x.py` issued from inside that directory. Cover the bare-filename
  form too, or pin the invocation's cwd.

**Also: a plan's prose is not evidence about the plan's own fields.** The same plan's
`goal` field asserted that `[meta] delivery_worktree` had been added; `load_plan()`
returned `None`. Read a declared field back through the loader — never trust the
prose that claims it was written. (Instance of [[doubt-own-snapshot]] applied to an
artifact you authored yourself.)

## Historical example

On 2026-10-10 a plain dispatch of a re-armed stage ran the verification again and changed nothing. Check eligibility for re-attestation first. See `_try_reattest` in `scripts/agentctl/cli_dispatch.py` for the conditions and fallback.

## See also

- [[effort-divergence-trigger]] — what eventually caught this, and why an absolute
  replan count is a late signal for a "the work is already done" overrun.
- [[spawning-specialists]] — spawn mechanics, including `--continue-worktree`, which
  is the flag `dispatch` declines to thread for an independent stage.
- [[doubt-own-snapshot]] — the general form of the plan-prose-vs-loader-truth trap.
