---
name: 2026-12-04-publish-gate-reads-commit-metadata
guidance: "For authorized publication, inspect the entire outgoing range, including commit headers and author metadata. Never rewrite shared history implicitly."
description: The worktree reaper's publish() runs check-org-neutral over the full git log -p range; commit headers carry the author's org email, so the brand rule matches metadata, not content — publication is refused structurally, for any branch the org email authored. The supervised pass resolved all 16 to kept-with-reason; the user chose to fix the gate as a new task.
type: reference
schema: difficulty/v1
generality: 0
generalized_into: []
resolution_confirmed_by_user: "user's AskUserQuestion answers of 2026-12-04: acceptance of all four requirements, quality 4, «Починить сейчас» for the gate defect"
refs: [scripts/reaper/builtin/git_worktrees.py:851-920, scripts/check-org-neutral.py, /home/the0/.local/state/disk-guard/remainder/, ~/.claude-agent/reaper/worktree-overrides.toml]
created: 2026-12-04
last_modified: 2026-12-24
last_verified: 2026-12-04
---

# publish()'s org-neutral range gate reads commit metadata (author email) and refuses every org-authored branch

## Difficulty
publish() in scripts/reaper/builtin/git_worktrees.py gates publication on scripts/check-org-neutral.py over _outgoing_patch = git log -p --no-color --no-ext-diff origin/main..refs/heads/<branch>. The patch form includes commit headers; every commit of the user's branches carries the author's org email (personal login at the org's mail domain), and the org-brand-broad rule — a word-boundary regex on the org's brand name, see the ruleset in check-org-neutral.py — matches the email domain, not any diff content: [org-brand-broad]: None:2 ruleset=org-internal, exit 1. Structurally: no branch authored by that email can ever pass; the secrets seam (ya tool secret-search -) is never reached. Discovered only at apply time of the supervised pass, after 16 per-worktree user answers had been collected.

## Order & criterion
«Продолжить disk-guard: остаток» — R10, R13, R3, R4; order agreed 2026-12-01, plan v3 approved 2026-12-04 (disk-guard-remainder)

**Acceptance check:** every frozen worktree removed with its branch published to backup/<branch> on origin, or kept with a recorded reason; the R3 unattended rule armed behind opt-in with floor 60d

## Contexts

### 2026-12-04 — initial
- Where it arose: the supervised R4 pass over 16 stale Core worktrees on the0's dev VM; the module landed in trunk as 6adadc47
- Working plan: /home/the0/.claude-agent/plans/disk-guard-remainder-v3.toml

## Cost
planning estimate 205 min / 26 USD; wall-clock overruns acknowledged on two stages (R13 158 min vs 10 min; landing 230.9 min vs 50 min); spend 0 USD (local model); quality 4 confirmed by the user

## Self-critique of the agent system
The 16 per-worktree answers were collected before any publication path was probed — one probe of publish() on a single branch would have surfaced the org-gate refusal before spending 16 user answers; probe the gate's real input form (git log -p, not git diff) before collecting per-object authorizations. The override resolution asymmetry (module load_overrides last-wins vs the check's first-row read) was discovered only mid-apply — read both resolution paths before appending override rows. The five holder-held paths were first recorded with the wrong refusal reason and needed a correcting pass; count refusal classes from the outcomes file, not from in-flight impressions (my status text said 10/6, the real split was 11/5).
