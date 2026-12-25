---
name: instructions-repo-git-sync
description: "Check the active sync scripts, hooks and local branch state. Scheduled sync examples are historical. Confirm authority before publishing."
review_sources: [scripts/hook-prompt-reminders.py, scripts/sync-instructions-repo.sh, scripts/install-sync-cron.sh, scripts/install-sync-systemd-timer.sh, githooks/post-commit]
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/sync-instructions-repo.sh
created: 2026-07-20
last_modified: 2026-12-24
last_verified: 2026-07-20
---

# Updating the instructions checkout

## Difficulty

A background update can conflict with local work. An older setup may still have a scheduled pull.

## Current guidance

Check the current branch, local changes, installed hooks and actual synchronization policy. The prompt reminder can offer a refresh. It does not itself merge changes. The old cron and systemd installers are deprecated. Avoid scheduling a new pull or changing an existing schedule without authority.

Before an authorized update, preserve local work and check the intended source and destination. [Core's Git policy](../../../CLAUDE.md#instructions-repository-git) distinguishes a local commit from publication. The post-commit reminder does not publish. The details below document the older installation.

## Regularity

For the instructions repo ~/claude-agent-instructions/, background auto-pull is not installed by default and setup-symlinks.sh does not enable it. scripts/install-sync-cron.sh adds the opt-in cron line */10 * * * * sync-instructions-repo.sh pull (log ~/.local/log/claude-agent-instructions-sync.log); scripts/install-sync-systemd-timer.sh is the user-timer alternative where crontab is forbidden. scripts/install-git-hooks.sh installs a post-commit hook that only reminds that a push needs user confirmation and does not auto-push. sync-instructions-repo.sh has the verbs pull (fetch plus rebase or ff-only), push (push if local commits exist) and sync (pull, then push); setup-symlinks.sh applies the runtime symlinks, setup-project-memory.sh links shared agent memory into a project tree, verify-instructions-sync.sh checks symlinks and drift, and verify-layout-contract.sh checks the tree against the layout contract. A cron pull does not perform the reconcile that policy.md requires at the start of a session that edits code or instructions.

## Given

Given from code: `scripts/sync-instructions-repo.sh`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

setup-symlinks.sh installs a background pull cron entry by default, or install-git-hooks.sh installs a post-commit hook that pushes automatically, or a listed script is absent from scripts/ or does what a different row of the table describes.

## Scripts and their effects

- `scripts/sync-instructions-repo.sh` has operations that can change local or remote state. Check the selected operation, worktree and authorization first.
- `scripts/install-git-hooks.sh` installs repository hooks. Check `core.hooksPath` and the actual files in `githooks/`.
- `scripts/setup-symlinks.sh` and `scripts/setup-project-memory.sh` can change live paths. Check targets, ownership and sharing scope.
- The historical cron and timer examples are preserved in this file at Git revision `309581c6`.

## See also

- `skills/self-improvement/policy.md § Git sync (instructions repo)` — the firing rules this leaf's reference was extracted from.
- [instructions-repo-layout.md](instructions-repo-layout.md) — the canonical repo tree and the `setup-symlinks.sh` runtime-path → repo-source table.
