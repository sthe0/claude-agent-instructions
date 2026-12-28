---
name: spawning-specialists
description: "Before you spawn a developer or other specialist for a stage, check the handoff, worktree, permissions, model and actual spending limit."
review_sources: [scripts/spawn-specialist.py, scripts/agentctl/cli_dispatch.py, scripts/hook-state-gate.py, scripts/lib/rules/plan_gate.py, scripts/lib/kind_baselines.py, scripts/proc_tree.py, config.md]
type: reference
created: 2026-06-04
last_modified: 2026-12-24
last_verified: 2026-09-26
---

# Spawning specialists

A spawned specialist runs in a separate process. Pass the working directory, relevant decisions and constraints. Check each scoped grant against the required operation. An inline invocation retains the current dialogue. Resolve the active client, model and project path before assuming the Claude CLI examples below apply.

## When NOT to spawn — tiny-edit-in-large-file

Size the work by how much context the current host and child actually need. Read the effective window and reserve from that invocation. Prior measurements of compaction and per-spawn cost are specific to their client and model.

For surgical changes to large files, prefer a bounded read and a targeted patch. Use inline execution only under the current small-change or approved in-context rules. Preserve the plan, review and permission requirements of the task.

## Spawn-readiness for gated writes (state-gate)

`hook-state-gate.py` checks the acting session, node, target and applicable bindings. A parent at EXECUTING cannot confer its execution state on a new session. Check the actual classification route. A small change can use a synthetic stage. A substantive implementation follows its approved plan.

A **linked** spawn (`--session` + `--stage-index`, so a norm handoff exists) receives a handoff. As with other sessions, the child is gated by its **own** session's node, not by the parent's, and drives that session only through `scripts/agentctl-own.py` (fixed `--session`, fixed verb set; spawn pre-assigns the id as `AGENTCTL_OWN_SESSION`). Its plan declares `[meta.order] parent_norm = <norm_digest>` and carries the parent stage's `verify_command` verbatim, then self-approves after its own thinker review. A child difficulty that is the parent's norm returns `REPLAN`; the parent's `dispatch` verifies the child's state record and opens `DIAGNOSING` with `data['norm_mismatch']` — the root then diagnoses and replans that stage as for any failed stage. Decision: [ADR-0010](../../docs/adr/0010-child-contour.md).

The parent also sees what such a child costs and how its escalation ends ([ADR-0011](../../docs/adr/0011-parent-accounting.md)). Each cost row carries `spawner_session`, so the parent's stage spend includes the rows of every linked descendant, once. The child's run time counts toward the stage's wall-clock. The escalation carries a typed link (`escalated_to` on the child difficulty, `escalated_from` on the parent's), dispatch opens at most one parent difficulty per child difficulty, and the child side reads the parent's closure on demand. A child escalation that dispatch never adopted blocks the parent's `verify-final` until `adopt-escalation --child <sid>` opens its counterpart; that verb is the root's, not a spawned process's.

## Current guidance

For an authorized spawn, check the selected host, permissions and delivery directory. For example, `spawn-specialist.py --budget medium` selects an expected tier. Use `spawn-specialist.py --max-budget-usd <cap>` for a lower ceiling where supported. Inspect `spawn-specialist.py --project-settings <path>` and effective grants when a child cannot write.

### Spawn template

Use `scripts/spawn-specialist.py` — it handles process concerns (recursion-cap check, budget-tier resolution, permission digest, return-marker validation, cost log). Run `--help` for the flag list; `--dry-run` previews the assembled prompt and command.

Cognitive inputs the manager supplies (mechanics are in `--help`):

- `--kind` — specialization name. Resolved from `~/.claude-agent/skills/<kind>/SKILL.md` (global catalog) first, then from the **project-local** `<cwd>/.claude/skills/specializations/<kind>/SKILL.md` (global wins on name collision). Global kinds: `planner` / `developer` / `thinker` / `yandex-cloud-expert` / `tech-writer`; a project ships its own domain experts under its `.claude/skills/specializations/` and they spawn with the same `claude -p` isolation.
- `--plan` supplies the current plan. For managed execution use the actual typed plan, stage and handoff from dispatch. Inspect `--continue-worktree` for a dependency that continues a prior spawn. Verify the prior commit before starting fresh.
- `--done-criterion` + `--criterion-type` (`measurable` | `acceptance-review`).
- `--context-dossier` — 5–10 line digest of conversation context the specialist cannot read on its own (intent nuances, rejected options, in-session decisions, terminology aliases). Omit if nothing's missable.
- `--budget` names the estimated work tier. The process limit comes from `spawn-runaway-ceiling-usd` in `config.md` and may be lowered with `--max-budget-usd`. The actual host determines enforcement. Keep both distinct from paid usage and account quota. Select one of `--complexity` and `--model`. `--max-complexity` limits only the complexity route. Check the selected profile for the model mapping.
- `--effort` (`low`/`medium`/`high`/`xhigh`/`max`, forwarded to the child's own `claude -p --effort`) — **required, with no inherit-the-parent fallback**, on the same rationale as `--complexity`/`--model`: an optional flag with a default degrades into an unconsidered default under time pressure. Rubric: `low` = cheap dispatch/retrieval/polling; `medium` = standard implementation or analysis (pick when unsure); `high`/`xhigh` = subtle reasoning, architecture, adversarial verification where correctness is load-bearing; `max` = rare, only for the most contested judgment calls. Independent of `--complexity`/`--model` — effort sizes the reasoning depth, model choice sizes the capability tier.
- `--project-permissions` supplies the project permissions digest. For an eligible dispatched child, `--project-settings` carries validated settings from the delivery venue. Confirm the actual grants, workdir and session before diagnosing a denial.

**Large text travels as a file, never as inline argv.** A dossier, a replanning task, a long brief or a multi-paragraph constraints block goes into a file, and the flag gets `@<path>`: `--constraints @/tmp/constraints.md`, `--done-criterion @/tmp/criterion.md`. Linux caps a single argv string at 131072 bytes (`MAX_ARG_STRLEN`), and the kernel refuses the whole spawn with `E2BIG` *before the child starts* — so the failure lands on the one spawn whose brief was finally substantial enough to matter. Prose that legitimately begins with `@` is doubled (`@@`); a `@` reference to a file that does not exist exits loudly rather than being recorded as literal prose. The same convention holds across every narrative `agentctl` argument — see [`scripts/agentctl/README.md`](../../scripts/agentctl/README.md) § Passing large text.

**Expected work tiers** from `budget-*-usd` in `config.md`

| Tier | Use for |
|---|---|
| `small` | Single-file edit, narrow analysis, short plan refinement |
| `medium` | Multi-file change with tests, scoped refactor, standard plan — default when in doubt |
| `large` | Cross-cutting change, multi-stage plan, full feature, expensive research |

If a child stops early, inspect its exit, result marker, logs, branch and partial artifacts before resuming or retrying. Do not infer the cause or the spend from the expected tier.

## File-access scope

The generated `## File-access scope` describes the requested resources. Confirm the actual working directory, grants, deny rules and applicable client policy. A prompt alone cannot enforce access.

- **Working directory** — check `--workdir` against the intended delivery worktree. Inspect absolute paths if a grant targets another repository.
- **Permission mode** — see [Claude permission mode](#claude-permission-mode) below.
- **Stage grants** — each entry the header lists carries a `Rule:`-shaped destination (`Edit(//abs/path)`, `Bash(git status:*)`, or a `path (mode)` add_dir) plus its **provenance**, one of three:
  - `declared` — the plan author wrote the grant into the stage's `[stage.grants]` table by hand.
  - `derived:DR-V` / `derived:DR-O` / `derived:DR-E` / `derived:DR-R` — `agentctl/grants.py`'s `derive_stage_grants` proposed it automatically from the stage's own declared elements (a `verify_command` segment, an in-venue `.py`/`.sh` output artifact, a developer/tech-writer output artifact or material ref, an outside-venue reference's containing directory). See `scripts/agentctl/README.md` § `[stage.grants]` for the full derivation-rule table.
  - `runtime` — granted for this one stage via `agentctl resolve-permission`, consumed once at dispatch.

  Every entry, regardless of provenance, passes through `grants.validate_rule`/`validate_add_dir` before it can reach the child's `--settings` — a derived or runtime grant is never trusted more than a declared one.

**The write add_dir shape** (what a `write`-mode add_dir grant actually materializes, per `stage_grant_rules`): an ALLOW `Edit(//<path>/**)`, paired with four mandatory guard DENYs under the same prefix — `Edit(//<path>/**/.claude/**)`, `Edit(//<path>/**/settings*.json)`, `Edit(//<path>/**/.git/**)`, `Edit(//<path>/**/.git)` — so a broad write grant can never reach the child's own settings or VCS internals. `validate_add_dir` refuses a `write` add_dir outright (before it ever reaches materialization) if the path is a glob, is not absolute, lies inside a `.git` directory, or is/contains a launch surface; a `read` add_dir only refuses is-or-contains-a-protected-root and never gains an Edit allow at all, so none of the write-mode refusals apply to it. A grant that would land inside a directory another source already denies is refused at validation time as a `GrantShadowError`, never silently shadowed.

**Two named residuals** neither this stage nor stage 2 closes — bounded by review, not by code:
- **Symlink resolution.** `validate_add_dir`/`validate_rule` check the path **string** only; they do not resolve symlinks. A write add_dir whose subtree contains a symlink pointing at a protected root or a launch surface is not caught at validation, and the harness's own `Edit(//<path>/**)` allow matches the literal declared path regardless of what it later resolves to on disk. Bounded by PR-C's (stage 7) global permission-surface guard and by plan-approval review — do not implement symlink resolution here.
- **Launch-surface set is home-anchored.** `widening_targets.is_launch_surface` (and its add-dir sibling `add_dir_is_or_contains_launch_surface`) covers the surfaces reachable under the user's home directory (e.g. `~/Library/LaunchAgents`); it does **not** cover system-wide launch surfaces (`/Library/LaunchDaemons`, `/etc/systemd`). A grant reaching one of those is not refused by this validator — it is a residual for review to catch.

## Recursion cap

`spawn-specialist.py` enforces `max-recursion-depth` (config.md): refuses with exit 3 when the next depth would exceed it. Applies to every `claude -p` invocation, including `overcome-difficulty`'s recursive escape — no exemption.

On refuse — **do not retry**. Stop, summarize for the user (original task, current chain state, what the next spawn would do, why the cap hit), ask whether to continue manually, restart, or accept partial.

## Monitoring a running spawn

Use the transcript path reported by the running wrapper. If none is reported, locate the correct session under the active client root. A historical search can use `projects_roots()` from `scripts/lib/config_root.py` with duplicate paths removed. Restrict reads to the task and verify progress from artifacts and actual exit status.

For an authorized stop, verify ownership, process identity, worktree and outstanding writes. The wrapper uses `proc_tree.launch_supervised` for the child process group. Once installed, `install_teardown` handles catchable termination signals. A forced stop, detached job or remote command can leave work running. Verify the actual exit and check the external job separately. Never infer the group ID from the wrapper PID or signal a group whose membership is uncertain. See [long-job monitoring](long-job-monitoring.md).

## After the spawn (kill or completion)

Before deciding the next move (accept, re-spawn, manual takeover), check **both** uncommitted state *and* commit history on the assigned branch:

```bash
git status -s   # uncommitted changes only
git log -n 5    # whether the spawn committed on-scope work before drifting
```

(same idea on any VCS — check status before log.) A spawn killed for off-scope behavior may still have committed legitimate on-scope work before drifting — `status` is clean, but `log` shows the commit. Skipping `log` has cost a redundant verification spawn in one observed case.

## Claude permission mode

For the Claude CLI path in `spawn-specialist.py`, inspect `resolve_permission_mode` and the grants on this invocation.

1. An explicit `--permission-mode` accepts `default` or `plan`. It takes precedence, even over a write grant. Check the warning and whether the required write is possible.
2. Without an explicit override, `developer` and `tech-writer` use `acceptEdits`. A write-mode directory grant can also select it for another role. Check the accompanying workdir deny rules.
3. Other cases use `default`. Local and managed restrictions still apply. Use the allowed role and resource grants. The wrapper does not accept `bypassPermissions` from the caller.

State the intended worktree, allowed files, read-only references and publication limits. Check that the child can perform the required verification. Escalate an uncovered requirement through the supported channel.

## Long-running checks in a one-shot process

In a one-shot batch invocation, keep the process active until the check finishes or a real blocker must be reported. A detached command alone provides no return channel. If a client supports durable continuation, verify the handoff, wakeup mechanism and ownership before relying on it.

In the recorded container incident the worker ended its turn after starting a background wait. The wrapper received no valid result, while the container kept retrying against an exhausted quota. Check both the command exit and the underlying job before reporting success or starting a replacement.

## Return markers

Put the marker on the first non-empty line. The wrapper also extracts and validates markers after a preamble. Check the actual verdict and terminal condition before treating a formatting issue as failed execution.

- `COMPLETED:` — step done; summary + artifacts.
- `PLAN-READY:` — **planner-only.** Plan ready; manager must obtain explicit user approval before next spawn. Hard gate — except a later plan of a user-approved order, self-approved on the engine's `self_approve`.
- `INCOMPLETE:` — partial; what's done, what's left, blocker.
- `CLARIFY:` — specialist needs one specific fact (path, number, choice between named options) to continue. Manager answers, re-spawns with answer embedded.
- `REPLAN:` — plan-level difficulty; specialist proposes a revision.
- `PERMISSION-REQUEST:` — explicit permission needed for a specific external / irreversible action. Optionally carries a `Rule:` line and a `Resource:` line (the typed resource — file+mode, VCS ref+op, specialist role, service+op-class, dataset+locator — the manager expects `Rule:` to resolve to). A named `Rule:`/`Resource:` gets a `self_grant` pass before any user round-trip: the manager resolves `Rule:` and checks it against the union of the order-approvals ledger and the stage's own effective grants; a match self-grants, a `Resource:` that disagrees with `Rule:`'s own resolution is a `resource_disagreement` and falls through to the user, and no match also falls through.
- `ESCALATE:` — other decision (manager or user) affecting plan / scope.

`CLARIFY:` vs `ESCALATE:` — fact vs decision. Prefer `CLARIFY:` when work resumes immediately on the answer.

Handling each marker after the spawn returns: see [handling-escalations.md](handling-escalations.md).
