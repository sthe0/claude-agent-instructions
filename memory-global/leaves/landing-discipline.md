---
name: landing-discipline
description: "For approved integration, land the branch before final verification. Verify before the resolution AskUserQuestion. Respect local commit and PR limits."
review_sources: [CLAUDE.md, scripts/hook-resolution-reminder.py, scripts/agentctl/gates.py, scripts/agentctl/cli_final.py]
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them, regularity:a-coordinate-shifts-while-the-content-it-addressed-stays, regularity:a-stage-control-is-re-evaluated-after-its-world-has-changed, regularity:a-shared-resource-moves-under-others-action, regularity:a-worktree-from-origin-main-with-one-cherry-pick-carries-only-that-commits-diff, regularity:a-credential-that-opens-a-pull-request-may-lack-the-right-to-merge-it]
created: 2026-07-02
last_modified: 2026-12-24
last_verified: 2026-12-24
grounding_override: "user-approved 2026-11-03: the judge finds a listed ground irrelevant (the cherry-pick ground); the r11 revision rules allow no ground removal, so the defect is recorded; an irrelevant ground only causes a spurious revisit on refutation; removal is tracked as a follow-up issue. It also finds the ordering before verify-final and the cleanup step ungrounded, under the same follow-up."
grounding_judged: a068e4e0d11b1580ca3e14214bc873d6bf529361ee313cef147b69806b0fb003
---

# Landing discipline for orders that require integration

The short rule and its trigger live in CLAUDE.md § On task resolution; this leaf carries the full narrative, the delivery mechanisms, and the ordering contract.

## Difficulty

A pushed working branch may still leave trunk users without the requested change. Conversely, an order limited to local work or a PR can be violated by integrating it. Check the requested destination before choosing the delivery sequence.

## Principle

To make committed work visible to everything that reads trunk, push and land it into trunk/main through the repo's landing mechanism (a land by `scripts/land-branch.py` for a repo with no distinct reviewer, PR create-publish-merge with a plain merge commit for a review-gated one), delete the branch and its task-scoped scratch resources as part of landing, and do this before verify-final and the marked resolution ask.

## Goal class

committed work reaching its terminal VCS state

## Grounded in

- [[a-change-outside-the-state-its-consumers-read-is-unseen-by-them]]
- [[a-coordinate-shifts-while-the-content-it-addressed-stays]]

## Guidance

**Determine the agreed delivery target first.** For a report, local commit, draft or PR-only order, stop at that boundary. Where required by the engine, declare `[meta] landing_waiver` in the plan with the real reason. A plan with a delivery worktree cannot substitute a resolve-time waiver. For a plan without such a worktree, follow the applicable `resolve --landing-waiver` directive. Never waive a requested integration merely because a check failed.

<!-- protected-action: push-trunk -->
Trunk/main-push needs explicit confirmation. Check that approval covers the destination and commits. Permission to commit locally or push a personal branch is insufficient.

**Exception: the user's personal area.** A shared repository can hold a directory that belongs to the user alone. When project or personal memory records the user's standing grant for that directory, the session merges its own request there itself, without a further question and without waiting for an approval mark. Before merging, read the request's file list: a single file outside the directory puts the whole request back under the rule above. Required automated checks still have to pass. Memory of the grant names the directory and the merge command. *(Difficulty removed: a finished request in the user's own directory waited for an approval and a confirmation nobody needed. User correction 2026-12-27.)*

**For an authorized trunk delivery**, land in its own step before `verify-final`. Check the integrated result against the requested target. After the last successful verification, ask for explicit confirmation with the 1-5 quality rating. Where the engine requires it, use `[resolution-ask]` for the root or the child-specific marker in the driving conversation. Add `--skip-solved-marker` when writing a ticket label is outside scope. The following mechanics apply to authorized integration.

- **(a)** For an authorized personal branch delivery, push the agreed commits to the declared remote. Check shared-branch protections and the separate Core confirmation policy before any trunk operation.
- **(b)** then **land into trunk/main via that repo's landing mechanism** — a land by `scripts/land-branch.py` (ref-only git operations: a trunk that moved is merged into the branch and the merge is pushed, with full branch cleanup and three named refusals; `--remote-only` skips the local `git branch -f` when the local trunk is checked out or pinned under foreign WIP), *or* a PR create→publish→merge for a **review-gated repo** (a GitHub Core PR the owner merges; org-specific PR ship/merge commands live in **project memory**, not Core — org specifics stay out of Core prose);
- **(b′)** **an instruction-surface landing passes the pre-land smoke gate first** (`scripts/instruction-smoke-gate.py`; recipe in `docs/operations/pre-land-instruction-smoke-test.md` § Landing gate). `land-branch.py` reuses an admitted record bound to the candidate and the live remote tip or runs the smoke itself, and refuses (exit 2, nothing pushed) on FAIL or on UNAVAILABLE without `--smoke-waiver "<reason>"`; a diff touching only docs / memory / tests / the top-level README needs no smoke and says so. A refusal is a result, not an obstacle: fix the candidate (FAIL) or rerun/waive (UNAVAILABLE), never route around it with a raw `git push` — the `githooks/pre-push` hook refuses the same push for a candidate without an admitted record. The live smoke launches `claude -p` on a model the sandbox may not serve: when both live checks come back UNAVAILABLE, look at the launch output for a model-access error before waiving, and pass the served model instead (`land-branch.py --smoke-model <alias>`, `instruction-smoke-gate.py run --model <alias>`). A plan for a multi-day branch schedules both landing-time environment facts up front: a fresh trunk merge right before the pre-landing check (trunk drift, e.g. a renumbered ADR), and the smoke model by name. *(Difficulty: plan-hypertext, 2026-10-17 — each fact surfaced only at landing and cost a replan.)*
- **(b″)** **a landing also passes the pre-land suite gate** (`scripts/suite-gate.py`; `docs/operations/pre-land-full-suite-gate.md`): the full suite runs on the candidate in an isolated root, and a failure the remote tip's own run lacks refuses the landing (exit 2, nothing pushed). A change touching only `.md` files under `memory-global/` or `docs/` is exempt. `--suite-waiver "<reason>"` admits only an UNAVAILABLE run, never a FAIL; the hook checks the same record, so the same rule holds: fix the failure, never push around it.
- **(c)** Check ownership and outstanding work before branch or worktree cleanup. Respect retention requests. The landing tool can delete merged task branches by default. Use `--keep-branch` if deletion is outside scope or preservation is needed. Never delete unrelated work.

**Scratch resources.** Check ownership, current users, uncommitted work and the requested retention period. Clean up only resources created for the task that are safe and authorized to remove. Keep evidence needed for verification or handoff. Inspect what the landing tool and resolution cleanup already removed before doing any separate cleanup.

**Check the repository's integration policy.** A repository may require a pull request, human approval, specific checks or an integration queue even for a sole maintainer. Use the required path and verify that it targets the requested branch.

**If trunk moves**, inspect the new commits and the landing tool's behavior. A clean merge still requires the applicable checks and authorization. Preserve local-only work and unrelated changes.

**A conflicting trunk merge is absorbed by its own pre-landing stage, never inside the landing step.** When both the delivery branch and trunk moved on the same files — the merge is neither a fast-forward nor conflict-free — the plan carries an *absorb* stage **before** the landing stage: fetch, `merge --no-ff --no-commit origin/main` into the delivery branch, resolve the conflicts, run the targeted tests, commit `'Merge origin/main into <branch>'`, push — each a recorded step of its own stage. The landing step then starts from a clean, fast-forward-able state (`land-branch.py` refuses non-ff) and never mixes conflict resolution with the landing act. *(Difficulty: core-telemetry-db r48i, 2026-12-17 — trunk rewrote `scripts/lib/test_slots.py` (`configured()` auto-limits, a pytest subcommand) while the delivery branch carried its own `run --all` rewrite of the same file; the plan was replaced precisely to insert stage 41, the absorb, before the stage-40 landing.)*

**An absorb stage's validity itself expires at the next foreign landing.** The trunk is a shared resource that moves under other sessions' actions at any moment, and an absorb record proves only the trunk state it recorded — so the landing is gated on the ancestry primitive **at the moment of landing**: `git fetch`, then `git merge-base --is-ancestor origin/main HEAD` against the freshly fetched tip — never on an earlier absorbed state, and never on a `--check` verdict formed against a local trunk ref that predates the fetch. A failed ancestry check opens a **fresh absorb iteration** of the same recipe ((i)–(vi) above) against the new tip — never a forced push, never an abandoned branch. *(Difficulty: core-telemetry-db r48j, 2026-12-17 — the de628 session landed 8 commits (`7eedd749`) into main while the stage-41 record stood an hour in the test-slot queue and the difficulty cycle ran; `land-branch.py --check` falsely printed LANDABLE (its trunk ref was stale past the stage-41 absorb), only the fetched ancestry primitive exposed the drift, and the plan was replaced a second time to insert stage 42 ahead of the stage-40 landing.)*

**When landing via `gh pr merge`, use `--merge` (a plain, two-parent merge commit), not `--squash` or `--rebase`, whenever anything downstream tracks the delivered branch-tip commit's ancestry** — e.g. `agentctl`'s `kind="landed"` final_check, which freezes the delivery worktree's pre-merge `HEAD` and later checks it is an ancestor of trunk. A squash (or rebase) merge discards the branch tip and creates a new, unrelated commit hash on trunk, so an ancestry-based check can never pass afterward even though the code genuinely landed — the only fix at that point is a manual, one-off correction of the check against the actual merge commit. Confirm the merge method matches existing precedent in the same repo (`git log --merges` / `gh pr view <n> --json mergeCommit` on a prior landed stage) before merging. *(Difficulty: PR #217 in `claude-agent-instructions` was squash-merged against this convention, silently breaking `unify-loop-prevention`'s own stage-3 landed check — discovered only at verify-final, three stages later.)*

Never hand-roll `checkout` / `reset --hard` / `clean` on a shared tree; leave any parallel-session uncommitted WIP untouched.

`hook-resolution-reminder.py` can report a landable or unpushed branch. It skips branch hints for a declared landing waiver. Check the actual scope before acting on any reminder.

## See also

- `~/.claude-agent/CLAUDE.md` § On task resolution — the short rule + pointer that loads this leaf.
- [[acting-without-asking]] § 2 covers the resource, approved destination and local-only exception.
- `scripts/hook-resolution-reminder.py` — the delivery-point mechanism that nudges the land/push at the gate and cites this leaf.
- regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them — the regularity this rule rests on.
