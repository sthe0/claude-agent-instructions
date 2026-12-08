---
name: spawning-specialists
description: Full mechanics of spawning a specialist via claude -p — spawn template inputs, budget tiers, file-access scope (--workdir, stage-grant provenance, write add_dir shape, symlink/launch-surface residuals), recursion cap, monitoring a running spawn, after-spawn checks, bypassPermissions discipline, return markers.
type: reference
created: 2026-06-04
last_verified: 2026-09-26
---

# Spawning specialists

A **spawned specialist** is a fresh Claude Code process (`claude -p`) with a specialization skill appended to its system prompt. No parent conversation history, but the same CLAUDE.md, memory, skills, and tools. Use this mode when inline (see `CLAUDE.md` § Invoking specialists) is not sufficient: large scope, fresh-context-as-feature, multi-stage work, or you want the spawn-cost log entry.

## When NOT to spawn — tiny-edit-in-large-file

Means is chosen by *what the work needs to hold in context*, not only by work type. A spawn carries a ~150k autocompact ceiling (`spawn-specialist.py` pins the child's window via `CLAUDE_CODE_AUTO_COMPACT_WINDOW` + top-level `autoCompactWindow` in `--settings`, and the client derives the trigger from it — see [[autocompact-threshold-policy]]); a developer that full-Reads a large file (>~1000 lines) re-reads it after each autocompact and **thrashes** — the harness emits *"Autocompact is thrashing: context refilled to the limit within N turns"*, the process dies `MALFORMED`, and **no commits land**. This is mis-assigned means: the task is tiny (a few-line edit, or restoring an existing commit) but the executor cannot hold the file context.

To remove this divergence: when the edit is surgical (≤ a few lines) but the target file is large, or the change is "restore an existing commit", **do it in-thread** — `arc cherry-pick <sha>` recovers a commit without dumping its diff into context; a ranged Read (`offset`/`limit`) + Edit touches only the edit region, never the whole file. If a spawn is genuinely unavoidable (multi-file, needs fresh context), the dossier **must** forbid full-file Reads (ranged only) and route large command outputs through `head` / `scripts/offload-large.sh`. Two consecutive `MALFORMED`-with-thrash on the same step is the overcome-difficulty signal — switch means, do not re-spawn a third time.

## Spawn-readiness for gated writes (state-gate)

`hook-state-gate.py` authorizes production Edit/Write by the **acting session's own** engine node — and a spawned specialist runs under a **fresh, unclassified** session that inherits none of the parent's execution authority. So spawning a `developer` for gated writes while the child has no plan/classification → every write is denied and the spawn burns its whole budget. Before such a spawn, ensure the child can reach `EXECUTING` in its own session: a `.toml` plan (markdown plans are structure-verified but do **not** populate `state.stages`, so `next-stage`/`dispatch` never reach an execution node — only `.toml` does). If you can't guarantee that, apply the reviewed code in-thread after driving *your* session to `EXECUTING` instead. See [experience/2026-06-25-state-gate-needs-acting-session-at-executing-via-toml.md](experience/2026-06-25-state-gate-needs-acting-session-at-executing-via-toml.md).

A **linked** spawn (`--session` + `--stage-index`, so a norm handoff exists) is the exception: the child is gated by its **own** session's node, not by the parent's, and drives that session only through `scripts/agentctl-own.py` (fixed `--session`, fixed verb set; spawn pre-assigns the id as `AGENTCTL_OWN_SESSION`). Its plan declares `[meta.order] parent_norm = <norm_digest>` and carries the parent stage's `verify_command` verbatim, then self-approves after its own thinker review. A child difficulty that is the parent's norm returns `REPLAN`; the parent's `dispatch` verifies the child's state record and opens `DIAGNOSING` with `data['norm_mismatch']` — the root then diagnoses and replans that stage as for any failed stage. Decision: [ADR-0010](../../docs/adr/0010-child-contour.md).

The parent also sees what such a child costs and how its escalation ends ([ADR-0011](../../docs/adr/0011-parent-accounting.md)). Each cost row carries `spawner_session`, so the parent's stage spend includes the rows of every linked descendant, once. The child's run time counts toward the stage's wall-clock. The escalation carries a typed link (`escalated_to` on the child difficulty, `escalated_from` on the parent's), dispatch opens at most one parent difficulty per child difficulty, and the child side reads the parent's closure on demand. A child escalation that dispatch never adopted blocks the parent's `verify-final` until `adopt-escalation --child <sid>` opens its counterpart; that verb is the root's, not a spawned process's.

**What the dispatch Directive tells the parent about a returned run's escalations.** Whatever marker the child returned, the Directive names the escalation records the child filed during the run that dispatch opened (`data.child_escalations_filed`, and a sentence in the detail), each marked adopted or not adopted by the parent session. The list only names; it refuses nothing.

- A record routed against the stage's current norm that the parent has not adopted is **unadopted**, and it blocks `verify-final` until `adopt-escalation --child <sid>` adopts it, with or without a replan in between. A replan that changes the stage norm (the fields `stage_norm_digest` covers; an estimate-only change does not count) retires an unadopted record, so the root adopts it first when it means to keep it.
- A record routed against another norm is shown for information only: `adopt-escalation` refuses it and it blocks nothing. (The engine's own text for it is "not adopted by this session"; "for information only" is this leaf's description of that state.)
- The escalation a dispatch verifies as a norm mismatch is adopted by that dispatch itself (the `norm_mismatch` route) and does not hold the replan. The one refusal is `verify-final`'s: every record routed against the stage's current norm and not adopted blocks it, whether or not a returning dispatch named it, and `adopt-escalation` clears it.

## Handing understanding or planning, and the size of a spawn

The orderer of a spawn that hands understanding or planning names its own session with `--session` and declares the size with `--declared-size` and `--size-flags`. A spawn with no declaration counts as small work, and its prompt is the one built before the size check existed.

The size comes from three cases, in this order of authority: (1) the executed stage's own declaration, from `--stage-index`; (2) the class of the session a stage-less spawn serves, read only when that spawn names `--session`, declares a size above 0 or any `--size-flags`, and the session holds an agreed new-form order, in which case a substantive session gets a planning brief (`## The order this planning carries`); (3) the explicit `--declared-size` and `--size-flags`, which can only raise a size inside cases (1) and (2) and decide alone outside them. The rule that fixes how they meet: "a spawn that names --stage-index is decided by case (1) or case (3) before case (2), never by case (2); outside case (1), an explicit --declared-size 0 with no --size-flags is small work whatever the kind, so it never meets case (2) and under case (3) keeps today's prompt".

A brief above the size line carries five headed sections, each on its own heading in `--constraints`, `--context-dossier` or `--done-criterion`: `Place:`, `What is missing:`, `Product:`, `Acceptance checks:`, `Binding conditions:` (an explicit `none` is accepted, an absent part is not). A spawn that executes a stage takes them from the stage; a spawn that hands planning on a session with an agreed order takes them from that order; every other declared spawn above the line is case (3) and carries them in its brief, at any time, a spawn handing understanding before `order-agree` included. Without them the spawn is refused (exit 2). Plan-review spawns carry `--declared-size 0`. Detail: [scripts/agentctl/README.md](../../scripts/agentctl/README.md) § The size line of a spawn and the order part of its brief, and [order-and-method.md](order-and-method.md).

A stage whose approved sub-plan reaches the spawn starts its child with the link on: the child's session begins executing that sub-plan and writes and reviews no plan of its own (`hands_approved_subplan` in `scripts/spawn-specialist.py`, line 2809: only the stage's own executor kind in a work spawn is handed the approved block).

## Spawn template

Use `scripts/spawn-specialist.py` — it handles process concerns (recursion-cap check, budget-tier resolution, permission digest, return-marker validation, cost log). Run `--help` for the flag list; `--dry-run` previews the assembled prompt and command.

Cognitive inputs the manager supplies (mechanics are in `--help`):

- `--kind` — specialization name. Resolved from `~/.claude-agent/skills/<kind>/SKILL.md` (global catalog) first, then from the **project-local** `<cwd>/.claude/skills/specializations/<kind>/SKILL.md` (global wins on name collision). Global kinds: `planner` / `developer` / `thinker` / `yandex-cloud-expert` / `tech-writer`; a project ships its own domain experts under its `.claude/skills/specializations/` and they spawn with the same `claude -p` isolation.
- `--plan` — markdown plan with the owned step marked `**<<this step>>**`.
- `--done-criterion` + `--criterion-type` (`measurable` | `acceptance-review`).
- `--context-dossier` — 5–10 line digest of conversation context the specialist cannot read on its own (intent nuances, rejected options, in-session decisions, terminology aliases). Omit if nothing's missable.
- `--budget` (cost ceiling) — see table below. `--complexity` (`low`/`medium`/`high` → haiku/sonnet/opus) sets the sub-agent model by **assessed task difficulty**; rubric in `--help`. `--complexity` and `--model` are a **required, mutually exclusive** pair — there is no per-kind default and no inherit-the-parent-model fallback, so every spawn names a model one way or the other. An optional `--max-complexity` caps the tier a `--complexity` classification may resolve to (default: unset, no cap); it does not affect an explicit `--model`. Budget and complexity are distinct axes — a cheap-budget task can still need opus.
- `--effort` (`low`/`medium`/`high`/`xhigh`/`max`, forwarded to the child's own `claude -p --effort`) — **required, with no inherit-the-parent fallback**, on the same rationale as `--complexity`/`--model`: an optional flag with a default degrades into an unconsidered default under time pressure. Rubric: `low` = cheap dispatch/retrieval/polling; `medium` = standard implementation or analysis (pick when unsure); `high`/`xhigh` = subtle reasoning, architecture, adversarial verification where correctness is load-bearing; `max` = rare, only for the most contested judgment calls. Independent of `--complexity`/`--model` — effort sizes the reasoning depth, model choice sizes the capability tier.
- `--project-permissions <project>/.claude/agent-memory/permissions.json` if inside a project tree.

**Large text travels as a file, never as inline argv.** A dossier, a replanning task, a long brief or a multi-paragraph constraints block goes into a file, and the flag gets `@<path>`: `--constraints @/tmp/constraints.md`, `--done-criterion @/tmp/criterion.md`. Linux caps a single argv string at 131072 bytes (`MAX_ARG_STRLEN`), and the kernel refuses the whole spawn with `E2BIG` *before the child starts* — so the failure lands on the one spawn whose brief was finally substantial enough to matter. Prose that legitimately begins with `@` is doubled (`@@`); a `@` reference to a file that does not exist exits loudly rather than being recorded as literal prose. The same convention holds across every narrative `agentctl` argument — see [`scripts/agentctl/README.md`](../../scripts/agentctl/README.md) § Passing large text.

**Budget tiers** (resolve to `budget-*-usd` in `config.md`):

| Tier | Use for |
|---|---|
| `small` | Single-file edit, narrow analysis, short plan refinement |
| `medium` | Multi-file change with tests, scoped refactor, standard plan — default when in doubt |
| `large` | Cross-cutting change, multi-stage plan, full feature, expensive research |

A specialist that hits its cap returns control with whatever it has.

## File-access scope

Every spawn's prompt carries a generated `## File-access scope` header (`spawn-specialist.py`'s `assemble_prompt`) naming exactly what the child may touch — not a prose brief the child is trusted to honor, but a direct readout of what its `--settings` payload actually materializes:

- **`--workdir`** — the directory `claude -p` runs in (defaults to the parent's own cwd when unset). A spawn given `--workdir` outside this repo needs **absolute-path** Bash rules in its kind baseline (`KIND_BASELINES`) — the harness matches a `Bash(...)` rule against the literal command string, so a relative-path rule that resolves fine from this repo's root resolves to nothing from a different workdir. A `--workdir` that is in no project (see `docs/components/settings-and-permissions.md` § Child outside any project) is refused with `Refusal: child-outside-project` while the parent's project registers hooks; pass `--allow-child-outside-project REASON` to spawn there knowingly.
- **Permission mode** — `resolve_permission_mode` returns `acceptEdits` for `developer`/`tech-writer` only (the two kinds needing unattended Read/Grep/Write) and `default` for **every other kind**, including thinker/planner/code-reviewer and any kind outside `KIND_BASELINES` — see § Permission mode below for why never `bypassPermissions`.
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

`spawn-specialist.py` prints `transcript=<path>` to stderr within ~10s — the freshest jsonl under `~/.claude/projects/<sanitized-cwd>/` that didn't exist before the spawn. Tail that file periodically (~5 min cadence for `developer` spawns) to catch divergence: wrong `cwd`, writes/commits outside the assigned mount, off-scope work (e.g. running someone else's smoke test). **Kill early** — one rescoped re-spawn is cheaper than waiting for a runaway to exhaust its cap.

**Kill the whole subtree, not the wrapper pid.** A `claude -p` spawn forks children (the model process, tool subprocesses); a bare `kill <pid>` signals only the wrapper and **orphans those children**, which keep running and burning budget. Reap the group: `python3 scripts/kill-tree.py <pid>` (sends SIGTERM to the process group, waits a grace period, then SIGKILL; equivalent to `kill -- -<pgid>`). A spawn launched via `spawn-specialist.py` is already a session/group leader (`proc_tree.launch_supervised`), so its pid *is* its pgid. **Caveat:** the intentionally-detached `nohup … &` pollers from [long-job-monitoring.md](long-job-monitoring.md) are *designed* to survive the session — never reap them this way; kill only the specialist spawn you mean to stop.

## After the spawn (kill or completion)

Before deciding the next move (accept, re-spawn, manual takeover), check **both** uncommitted state *and* commit history on the assigned branch:

```bash
git status -s   # uncommitted changes only
git log -n 5    # whether the spawn committed on-scope work before drifting
```

(same idea on any VCS — check status before log.) A spawn killed for off-scope behavior may still have committed legitimate on-scope work before drifting — `status` is clean, but `log` shows the commit. Skipping `log` has cost a redundant verification spawn in one observed case.

## Permission mode: `acceptEdits` for `developer`, nothing extra for the rest

The wrapper defaults `kind=developer` to `--permission-mode acceptEdits` — the narrowest mode granting the unattended Read / Grep / Write the child needs on the assigned mount. Every other kind gets no mode flag at all and runs on harness defaults; a read-only reviewer or thinker needs no elevation, and passing one "just in case" is over-broad by construction.

**Do not reach for `bypassPermissions`, and do not pass it by hand.** Two independent reasons:

- **Wider than the need.** It waives *every* permission class, not just file writes. A capability beyond writes — running a test command, hashing a file — belongs in an explicit grant (`DEVELOPER_SETTINGS_ALLOW` in `spawn-specialist.py`, or `settings/base.json` when genuinely side-effect-free), where it is reviewable.
- **It is inert on this fleet, which is worse than merely wide.** `/Library/Application Support/ClaudeCode/managed-settings.json` sets `permissions.disableBypassPermissionsMode: "disable"`, and the managed layer outranks CLI args (Managed > CLI > Local > Project > User). The request is silently dropped and the child falls back to the settings `defaultMode` — so a spawn that *looked* unattended in fact ran under prompts nobody was there to answer. On 2026-08-04 this cost six spawns, ~$4.2 and ~40 min: the flag being inert is exactly what misdirected the diagnosis away from the managed layer. Check that file before theorizing about permission behaviour.

**A gate may not demand an attestation the spawn cannot produce.** The same incident's root cause was structural: `gates.plan_review_blockers` requires a reviewer-computed `plan_sha256`, while no spawn kind held any hashing capability. Both `shasum` and `sha256sum` are now in `classify.READONLY_BASH` and `settings/base.json`, and `scripts/tests/test_review_attestation_capability.py` binds the requirement to the grant so the pair cannot drift apart again. When adding a gate that requires a spawn to *prove* something, grant the means in the same change.

Elevation of any kind is not a substitute for **prompt-level discipline**:

- The `--constraints` / dossier **must** contain an explicit hard-deny list — no `cd` / no Write / no Edit / no VCS commit outside `<assigned-mount>`, no internal package-build / `docker push` / smoke tests of other tickets — plus a self-check at session start (`pwd` ⊆ expected mount; if not, return `CLARIFY:`).
- Without this discipline the child treats sibling mounts (referenced as "analogs") as fair game for "understanding through execution".

## A spawned specialist has no continuation channel — never background-and-wait-for-notify

A `claude -p` spawn is a **one-shot batch process**, unlike the root/interactive session, which genuinely receives `<task-notification>` when a backgrounded job it started finishes. If a spawned specialist launches a long-running background command (`docker run -d`, `docker wait &`, any `run_in_background`-style step) and ends its own turn assuming it will be "notified later" to continue, nothing calls it back — the process simply terminates once its turn ends, the work is orphaned, and `spawn-specialist.py`'s marker extractor finds no terminal marker and reports `MALFORMED:`, routing the parent session to `BLOCKED`/`ESCALATE`.

**The `--constraints` / dossier for any stage whose control involves a long-running external command must say so explicitly:** execute the command synchronously/blocking within the specialist's own turn (foreground `docker run`, or an inline `docker wait` that is actually awaited before the turn ends) and only return a marker once the real exit is known — never background it and end the turn early. Discovered when a project-ticket stage's `developer` spawn, running a smoke test inside a container it had just built, backgrounded a `docker wait`, wrote "I'll continue once notified", and exited with `MALFORMED` — the underlying container was in fact still running (stuck retrying an exhausted LLM quota, a separate resource-level problem), but the spawn never discovered that because it never blocked on the result at all.

## Return markers

Each specialist's first non-empty line carries one of these. The wrapper validates and prefixes the output with `MALFORMED:` if the marker is missing.

- `COMPLETED:` — step done; summary + artifacts.
- `PLAN-READY:` — **planner-only.** Plan ready; manager must obtain explicit user approval before next spawn. Hard gate — except a later plan of a user-approved order, self-approved on the engine's `self_approve`.
- `INCOMPLETE:` — partial; what's done, what's left, blocker.
- `CLARIFY:` — specialist needs one specific fact (path, number, choice between named options) to continue. Manager answers, re-spawns with answer embedded.
- `REPLAN:` — plan-level difficulty; specialist proposes a revision.
- `PERMISSION-REQUEST:` — explicit permission needed for a specific external / irreversible action. Optionally carries a `Rule:` line and a `Resource:` line (the typed resource — file+mode, VCS ref+op, specialist role, service+op-class, dataset+locator — the manager expects `Rule:` to resolve to). A named `Rule:`/`Resource:` gets a `self_grant` pass before any user round-trip: the manager resolves `Rule:` and checks it against the union of the order-approvals ledger and the stage's own effective grants; a match self-grants, a `Resource:` that disagrees with `Rule:`'s own resolution is a `resource_disagreement` and falls through to the user, and no match also falls through.
- `ESCALATE:` — other decision (manager or user) affecting plan / scope.

`CLARIFY:` vs `ESCALATE:` — fact vs decision. Prefer `CLARIFY:` when work resumes immediately on the answer.

Handling each marker after the spawn returns: see [handling-escalations.md](handling-escalations.md).
