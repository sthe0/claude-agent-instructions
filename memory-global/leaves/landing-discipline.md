---
name: landing-discipline
description: Committed work must reach its terminal VCS state — trunk/main — not sit on a personal branch, and it lands before verify-final and the marked resolution ask; the checkpoint-vs-delivered distinction, land mechanisms, branch deletion as part of landing, and the land → verify-final → resolution-ask ordering contract.
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them, regularity:a-coordinate-shifts-while-the-content-it-addressed-stays, regularity:a-stage-control-is-re-evaluated-after-its-world-has-changed, regularity:a-shared-resource-moves-under-others-action, regularity:a-worktree-from-origin-main-with-one-cherry-pick-carries-only-that-commits-diff, regularity:a-credential-that-opens-a-pull-request-may-lack-the-right-to-merge-it]
created: 2026-07-02
last_verified: 2026-10-08
grounding_override: "user-approved 2026-11-03: the judge finds a listed ground irrelevant (the cherry-pick ground); the r11 revision rules allow no ground removal, so the defect is recorded; an irrelevant ground only causes a spurious revisit on refutation; removal is tracked as a follow-up issue. It also finds the ordering before verify-final and the cleanup step ungrounded, under the same follow-up."
grounding_judged: a068e4e0d11b1580ca3e14214bc873d6bf529361ee313cef147b69806b0fb003
---

# Landing discipline — push, then land into trunk/main before the resolution ask

The short rule and its trigger live in CLAUDE.md § On task resolution; this leaf carries the full narrative, the delivery mechanisms, and the ordering contract.

## Difficulty

`resolve` records task-done but has **no VCS-integration beat**, so committed work strands — first **locally** (unpushed: no remote backup, defeating the "push after each commit" safety net), then on a **personal remote branch reported as "delivered" while never landed into trunk** ("подвисла ветка"). The sharpest form: when landing isn't a trivial fast-forward — a review-gated repo lands via PR, **never** a fast-forward — a fast-forward-only rule silently excludes the case and the branch is called done while it sits outside trunk.

## Principle

To make committed work visible to everything that reads trunk, push and land it into trunk/main through the repo's landing mechanism (a land by `scripts/land-branch.py` for a repo with no distinct reviewer, PR create-publish-merge with a plain merge commit for a review-gated one), delete the branch and its task-scoped scratch resources as part of landing, and do this before verify-final and the marked resolution ask.

## Goal class

committed work reaching its terminal VCS state

## Grounded in

- [[a-change-outside-the-state-its-consumers-read-is-unseen-by-them]]
- [[a-coordinate-shifts-while-the-content-it-addressed-stays]]

## Guidance

**The terminal state is trunk/main, not a personal branch** — work parked on a personal remote branch is a *checkpoint*, never "delivered"; striving to land it is the default, **never a passive "tell me if you want to push"**.

**Ordering contract:** land first, as its own step, before `verify-final`; then `agentctl verify-final`; then the resolution `AskUserQuestion` carrying the `[resolution-ask]` marker with the agent-proposed 1-5 rating as its first option. The landing is never an option inside that ask — a separate `AskUserQuestion` is only for a trunk push that needs confirmation (pre-authorized pushes and a landing stage approved with the plan just run). Engine backstops: the landed check proves this task's commits reached trunk; a git-delivery plan declares a landed check or `landing_waiver`; `resolve` refuses an unlanded delivery branch, and `resolve --quality` refuses without a `[resolution-ask]` answered after `verify-final`. The landing step:

- **(a)** if the branch is unpushed / ahead of upstream, **push** it first — pushing a personal / working branch is pre-authorized (CLAUDE.md § Acting without asking #4), a checkpoint you just do;
- **(b)** then **land into trunk/main via that repo's landing mechanism** — a land by `scripts/land-branch.py` (ref-only git operations: a trunk that moved is merged into the branch and the merge is pushed, with full branch cleanup and three named refusals; `--remote-only` skips the local `git branch -f` when the local trunk is checked out or pinned under foreign WIP), *or* a PR create→publish→merge for a **review-gated repo** (a GitHub Core PR the owner merges; org-specific PR ship/merge commands live in **project memory**, not Core — org specifics stay out of Core prose);
- **(b′)** **an instruction-surface landing passes the pre-land smoke gate first** (`scripts/instruction-smoke-gate.py`; recipe in `docs/operations/pre-land-instruction-smoke-test.md` § Landing gate). `land-branch.py` reuses an admitted record bound to the candidate and the live remote tip or runs the smoke itself, and refuses (exit 2, nothing pushed) on FAIL or on UNAVAILABLE without `--smoke-waiver "<reason>"`; a diff touching only docs / memory / tests / the top-level README needs no smoke and says so. A refusal is a result, not an obstacle: fix the candidate (FAIL) or rerun/waive (UNAVAILABLE), never route around it with a raw `git push` — the `githooks/pre-push` hook refuses the same push for a candidate without an admitted record. The live smoke launches `claude -p` on a model the sandbox may not serve: when both live checks come back UNAVAILABLE, look at the launch output for a model-access error before waiving, and pass the served model instead (`land-branch.py --smoke-model <alias>`, `instruction-smoke-gate.py run --model <alias>`). A plan for a multi-day branch schedules both landing-time environment facts up front: a fresh trunk merge right before the pre-landing check (trunk drift, e.g. a renumbered ADR), and the smoke model by name. *(Difficulty: plan-hypertext, 2026-10-17 — each fact surfaced only at landing and cost a replan.)*
- **(b″)** **a landing also passes the pre-land suite gate** (`scripts/suite-gate.py`; `docs/operations/pre-land-full-suite-gate.md`): the full suite runs on the candidate in an isolated root, and a failure the remote tip's own run lacks refuses the landing (exit 2, nothing pushed). A change touching only `.md` files under `memory-global/` or `docs/` is exempt. `--suite-waiver "<reason>"` admits only an UNAVAILABLE run, never a FAIL; the hook checks the same record, so the same rule holds: fix the failure, never push around it.
- **(c)** **branch deletion — remote, local, and its linked worktree — is PART of landing, not a separate ask** (user directive 2026-07-03: "всегда удаляй ветки после вливания"). `land-branch.py` does it by default (`--keep-branch` is the explicit opt-out); manual landing paths (PR merge, remote-only push) must end with the same deletion. `hook-resolution-reminder.py`'s merged-leftover probe nudges when a merged-but-undeleted branch remains.

**Any task-scoped scratch resource is torn down together with the branch at the gate** — not just its linked worktree. A worktree, a checked-out mount, a scratch container / VM, a temp clone: each was provisioned *for this task*, so each is cleaned up at the resolution gate alongside the branch, and the cleanup is folded into the landing step — never left as undisclosed local residue whose existence the user must rediscover. Two constraints ride along: (1) a live process **cannot tear down a resource it is sitting inside** (a mount / container is busy while your cwd is within it — POSIX `EBUSY`), so change out of it first; (2) tear down the resource itself, **never** force-purge its underlying store / volume, which may also hold unrelated state. The concrete teardown command for a non-git resource lives in **project memory**, not Core prose.

**"Review-gated" is defined by a distinct human reviewer, not by surface type.** A repo is review-gated when a separate person must approve the merge before it lands — that, and only that, selects PR create→publish→merge over a fast-forward. This is **orthogonal** to the executable-surface push-*confirmation* gate (CLAUDE.md § Instructions repository): "executable surface keeps a separate gate" governs *when you may push to trunk* (an explicit user OK), **not** whether you open a PR. So for a repo where you hold direct push rights and no distinct reviewer gates merge — e.g. the user's own instructions repo — **fast-forward land is the default; a PR there is the [[capability-before-offload]] anti-pattern** (an extra merge click offloaded onto the user). Reserve the PR flow for repos a separate human must review before merge. *(User correction 2026-07-11: "Зачем в PR? У тебя же есть все права".)*

**Landing is not contingent on a trivial fast-forward**: a trunk that moved is merged by the landing tool itself (no rebase needed), and a repo that gates on review lands via PR — neither is a licence to leave the branch stranded. <!-- protected-action: push-trunk --> Trunk/main-push needs explicit confirmation, which is its own separate ask before `verify-final` — the default you present is **landing, recommended**.

**A conflicting trunk merge is absorbed by its own pre-landing stage, never inside the landing step.** When both the delivery branch and trunk moved on the same files — the merge is neither a fast-forward nor conflict-free — the plan carries an *absorb* stage **before** the landing stage: fetch, `merge --no-ff --no-commit origin/main` into the delivery branch, resolve the conflicts, run the targeted tests, commit `'Merge origin/main into <branch>'`, push — each a recorded step of its own stage. The landing step then starts from a clean, fast-forward-able state (`land-branch.py` refuses non-ff) and never mixes conflict resolution with the landing act. *(Difficulty: core-telemetry-db r48i, 2026-12-17 — trunk rewrote `scripts/lib/test_slots.py` (`configured()` auto-limits, a pytest subcommand) while the delivery branch carried its own `run --all` rewrite of the same file; the plan was replaced precisely to insert stage 41, the absorb, before the stage-40 landing.)*

**An absorb stage's validity itself expires at the next foreign landing.** The trunk is a shared resource that moves under other sessions' actions at any moment, and an absorb record proves only the trunk state it recorded — so the landing is gated on the ancestry primitive **at the moment of landing**: `git fetch`, then `git merge-base --is-ancestor origin/main HEAD` against the freshly fetched tip — never on an earlier absorbed state, and never on a `--check` verdict formed against a local trunk ref that predates the fetch. A failed ancestry check opens a **fresh absorb iteration** of the same recipe ((i)–(vi) above) against the new tip — never a forced push, never an abandoned branch. *(Difficulty: core-telemetry-db r48j, 2026-12-17 — the de628 session landed 8 commits (`7eedd749`) into main while the stage-41 record stood an hour in the test-slot queue and the difficulty cycle ran; `land-branch.py --check` falsely printed LANDABLE (its trunk ref was stale past the stage-41 absorb), only the fetched ancestry primitive exposed the drift, and the plan was replaced a second time to insert stage 42 ahead of the stage-40 landing.)*

**When landing via `gh pr merge`, use `--merge` (a plain, two-parent merge commit), not `--squash` or `--rebase`, whenever anything downstream tracks the delivered branch-tip commit's ancestry** — e.g. `agentctl`'s `kind="landed"` final_check, which freezes the delivery worktree's pre-merge `HEAD` and later checks it is an ancestor of trunk. A squash (or rebase) merge discards the branch tip and creates a new, unrelated commit hash on trunk, so an ancestry-based check can never pass afterward even though the code genuinely landed — the only fix at that point is a manual, one-off correction of the check against the actual merge commit. Confirm the merge method matches existing precedent in the same repo (`git log --merges` / `gh pr view <n> --json mergeCommit` on a prior landed stage) before merging. *(Difficulty: PR #217 in `claude-agent-instructions` was squash-merged against this convention, silently breaking `unify-loop-prevention`'s own stage-3 landed check — discovered only at verify-final, three stages later.)*

Never hand-roll `checkout` / `reset --hard` / `clean` on a shared tree; leave any parallel-session uncommitted WIP untouched.

`hook-resolution-reminder.py` surfaces this for **git** (landable or unpushed branch); an org's common infra surfaces it for a review-gated personal branch ahead of trunk — those org specifics stay out of Core and live in project memory.

## See also

- `~/.claude-agent/CLAUDE.md` § On task resolution — the short rule + pointer that loads this leaf.
- [[acting-without-asking]] § carve-out #4 — personal-branch push is pre-authorized.
- `scripts/hook-resolution-reminder.py` — the delivery-point mechanism that nudges the land/push at the gate and cites this leaf.
- regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them — the regularity this rule rests on.
