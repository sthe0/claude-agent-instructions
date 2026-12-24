---
name: cross-session-scope-isolation
guidance: "Before writing to a shared tree, check registered scopes, active owners and overlapping files. A registry entry alone cannot establish ownership."
description: "Deterministic cross-session filesystem-scope isolation: a session-scope registry + online conflict detector + PreToolUse hook that denies/warns when two LIVE sessions overlap the same tree, replacing the reactive git-status/worktree playbook. Isolate, not serialize."
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: docs/operations/cross-session-scope-isolation.md
created: 2026-07-01
last_modified: 2026-12-24
last_verified: 2026-07-01
---

# Cross-session filesystem-scope isolation

## Difficulty

Desired — parallel Claude Code sessions that share one working tree (git checkout or a VCS-specific mount) never collide over it. Actual — one session's uncommitted edits get attributed to, staged by, or clobbered by another, and the only protection is a reactive, perception-heavy manual playbook (detect via `git status`, isolate via `git worktree add` off a pinned SHA, recover via cherry-pick) captured in three experience leaves. There was no session→scope registry, no liveness signal, and no online conflict detector — so a collision was caught only after it had already happened.

## Regularity

Cross-session filesystem-scope isolation in the agent repo is a registry plus an online detector plus hooks, all under scripts/. session_scope/registry.py keeps one JSON record per session at ~/.claude-agent/agentctl/scopes/<session>.json ({heartbeat_ts, cwd, repo_root, vcs, touched_paths[]}), written by hook-scope-track.py after Edit, Write and Bash calls. session_scope/detector.py tests path overlap by normalized ancestor-or-equal prefix, independent of VCS, over other live sessions only (liveness is a heartbeat within 30 minutes); hook-scope-conflict.py, a PreToolUse hook on Edit and Write, denies only a gated path already held by another live session, warns on a non-gated held path, and allows silently for a single session or distinct worktrees and mounts; every hook fails open. session-isolate.sh routes a contended task into its own worktree or mount through a backend contract; Core ships only the git backend, and an org-specific VCS backend is a machine-local plugin that a same-named built-in would shadow. hook-guard-canon-readonly.py denies Edit, Write and git commit under a canonical root (the Core repo's primary checkout, or canon roots named in ~/.claude-agent/canon-roots.local) on any branch, so writing into memory-global/ from the primary checkout is denied and goes through a worktree.

## Given

Given from code: `docs/operations/cross-session-scope-isolation.md`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

Reading scripts/session_scope, hook-scope-conflict.py and hook-guard-canon-readonly.py and finding that two live sessions in distinct worktrees are denied, that a crashing hook denies the tool call, or that an Edit under the primary checkout on main is allowed, would show the statement false.

## Guidance

The subsystem determinizes the **detection** half. Each live session records the filesystem scope it touches; an online detector fires when two *live* sessions overlap. Design law: **isolate, not serialize** — concurrent sessions keep running, each in its own worktree/mount; integration happens only at the land/commit point.

Parts (all under `scripts/`):

- **Registry (Component A)** — `session_scope/registry.py`: one JSON record per session at `~/.claude-agent/agentctl/scopes/<session>.json` = `{heartbeat_ts, cwd, repo_root, vcs, touched_paths[]}`. Pure module, injected clock, atomic writes; a missing/corrupt file is treated as absent. Wired by `hook-scope-track.py` (PostToolUse Edit|Write + Bash) — heartbeat + touched-path accumulation, non-blocking.
- **Detector (Component B)** — `session_scope/detector.py`: `path_overlaps` (normalized ancestor-or-equal prefix test — **VCS-agnostic**, works identically for a git tree path and a non-git VCS mount path), `detect_conflicts` (over OTHER live sessions only; distinct roots never overlap → isolate-not-serialize is automatic), `classify_severity` (`is_gated_path` from `agentctl/exempt_paths` is the ONLY block designation — no hardcoded repo path). Wired by `hook-scope-conflict.py` (PreToolUse Edit|Write, registered AFTER `hook-state-gate.py`).
- **Router (Component C)** — `session-isolate.sh` + `project_entry` backends: routes a contended task into its own worktree/mount. **Backend-blind** — resolves a backend *name* through `project_entry/registry.sh` (built-ins first, then `${CLAUDE_PROJECT_PLUGIN_DIR:-$HOME/.claude/project-entry-plugins}/backends/<name>.sh`) and calls one contract (`backend_detect`/`backend_ensure_workspace`/`backend_compose`). Core ships only the built-in `backends/git.sh` (git worktree at `<repo>-<name>`); a second, org-specific VCS backend (e.g. a FUSE-mounted monorepo tool) is installed as a **machine-local plugin** `backends/<name>.sh` (its own mount-multiplexing convention, per that backend's own setup skill) — a Core built-in backend of that same name would SHADOW the plugin (registry is built-in-first), so Core must not carry one (guarded by a dedicated test asserting Core ships no built-in backend for that VCS). On a machine without such a plugin, `session-isolate.sh` degrades to the git default. Both backends honor `CLAUDE_DRY_RUN` (report the would-be workspace, mutate nothing) via a `*_BIN` stub seam. Two mounts of the same non-git backend are distinct directories, so the same path-prefix overlap logic separates them — the detector needs no backend-specific branch dimension.

The conflict hook's three outcomes: **block** (deny) only for a gated path already held by another live session — the case where a second writer would corrupt an engine-governed path; **warn** (loud stdout advisory, allow) for a non-gated held path; **silent allow** for a single session or two sessions in distinct worktrees/mounts. Liveness = heartbeat within 30 min. Every hook is **fail-open**: malformed stdin / missing registry / any error → allow (exit 0); a hook crash can never wedge a tool call.

Delivery is partitioned: **PR1** = registry (A) + detector (B) + both hooks + docs (the first independently-shippable slice — detection); **PR2** = the git isolation router (C). That VCS backend is **not** a Core deliverable — it ships as a machine-local plugin in an org-specific storage tree, not in this repo.

**The canon-read-only guard** (generalizes the old serving-checkout-off-main guard) is a separate component layered on the same isolation model: `hook-guard-canon-readonly.py` (renamed from `hook-guard-serving-checkout-offmain.py`) DENIES an `Edit`/`Write`/`git commit` whose realpath-normalized target lands under a canonical root — the Core repo's primary checkout, or (where installed) an org-specific canon mount — **on any branch**, dropping the old guard's on-`main` carve-out and `memory-global/` exemption (decision D1). Canon roots are named by a machine-local list, `~/.claude-agent/canon-roots.local` (`config_root.canon_roots_file()`), so a non-git canon is opt-in per install and the public Core repo stays org-neutral. It still fails open for a linked worktree, a second such mount, personal auto-memory under `~/.claude-agent`, `/tmp`, and `git pull`. **Consequence:** recording an experience/self-improvement leaf into `memory-global/` now requires a worktree — the primary checkout denies the write — then land. Two once-per-session offers (never automatic) ride alongside: **D3** — rebase a behind-canon worktree onto canon (fetch-before-count, so the offer reflects the true remote state); **D2/R4** — relocate a session whose cwd is inside a canon, via `session-isolate.sh`.

## See also

- Ops doc: `docs/operations/cross-session-scope-isolation.md`
- Reactive playbook this supersedes: `memory-global/leaves/experience/2026-06-29-resume-paused-task-isolated-worktree-pinned-sha.md` and the two `2026-06-30-*shared-tree*` leaves.
