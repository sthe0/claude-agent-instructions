---
name: spawned-reviewer-plan-access
description: A spawned reviewer (thinker/code-reviewer) is granted only its workdir, ~/.claude-agent/plans and materialized view dirs — a plan file living elsewhere (engine jobs/tmp, /tmp) is invisible to it, and the harness sha256sum check admits only session working directories; place a byte-identical copy in ~/.claude-agent/plans/ and coordinator-verify sha256 equality, or pass the plan TOML as --plan so the spawner materializes views.
type: reference
created: 2026-12-15
last_verified: 2026-12-15
---

# Spawned reviewers and plan-file access

**Difficulty removed:** a stage-scoped review of a plan living at `/home/the0/.claude-agent/jobs/<job>/tmp/plan.toml` burned a full thinker spawn on a `PERMISSION-REQUEST` return: the spawned session's working directories were only the repo worktree and `~/.claude-agent/plans`, the harness's sha256sum check admits only session working directories, and the brief's named plan path lay outside both — the reviewer could verify the engine contract from repo source but not the plan bytes, so no digest and no attestation (core-telemetry-db, 2026-12-15).

**Mechanics (scripts/spawn-specialist.py, verified 2026-12-15):** there is no `--add-dir` CLI flag. add_dirs are assembled from: the plans dir (`~/.claude-agent/plans`) for PLANS_READ_KINDS (thinker included), `site.add_dirs` (only on the typed-plan path — a markdown brief passed as `--plan` takes the `SitePrompt(non_plan_brief_text)` fallback with EMPTY site add_dirs, so `--view-root` does nothing there), the repo workdir for developer kind, stage grants, the evidence dir, and the plan's own dir. A typed plan TOML passed as `--plan` builds a site prompt that materializes views (node files, `objects/<sha256>` byte copies, MANIFEST.json) under the view root and grants that directory.

**How to apply:** when a review spawn must read and hash a plan file that lives outside `~/.claude-agent/plans`: (1) copy the file byte-for-byte into `~/.claude-agent/plans/` under its own name; (2) coordinator-verify sha256 equality of copy and live file in one command before spawning; (3) point the brief at the copy and state the copy is coordinator-verified byte-identical — the digest computed on the copy binds to the live bytes (identical sha256), and `plan-review --target <live path> --plan-digest <hex>` records against the live path. Tell the reviewer NOT to attempt the live path (it is outside its grants). Record the verdict while the digest still matches the live bytes — any later byte edit invalidates the binding and needs a fresh attestation ([[preflight-plan-edits-against-gate-oracles]]).
