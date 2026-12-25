# Global memory

Index of memories applicable across all projects on this machine. Entries are pointer lines to leaf files in `leaves/`.

Clients that expand the import in `CLAUDE.md` load this index. Others can open it on demand. Respect `memory-index-max-bytes` in [config.md](../config.md) and check the active loader. A 2026-07-23 probe found a 200-line and 25,000-byte limit on one Claude Code AutoMem path.

## How to use

- **Read:** open this file, then the relevant leaf. Do not load every leaf at session start.
- **Write:** respect the requested scope, including report-only boundaries. Resolve the storage destination first. Record durable cross-project facts in a leaf and add a single pointer. See [memory usage](leaves/memory-usage.md).
- **Project-only facts** belong in `<project_cwd>/.claude/agent-memory/` instead.

## Reasoning and coordination practices

- [Coordination and reasoning practices sub-index](leaves/coordination/MEMORY.md) — coordination, reasoning, planning, verification and engineering-practice leaves (the first group is also named inline in CLAUDE.md); one pointer here keeps the root index small.

## Tooling and mechanics

- [verify-final serialized for tree-mutating checks](leaves/verify-final-serialized-for-tree-mutating-checks.md) — When final checks mutate the same tree, prevent races. Isolate concurrent writers and run verify-final with AGENTCTL_VERIFY_FINAL_PARALLEL=1.
- [Review a draft order safely](leaves/topo-driver-clobbers-pair-records.md) — Review a stage-free order draft via plan-review-topological.py (unit:base, scope=order). A staged file is a plan. Check its identity before review.
- [Language-reminder hook coverage gap](leaves/language-reminder-hook-coverage-gap.md) — A prompt hook can miss autonomous continuations. Carry the user's language through tool results and notifications.
- [Stop-gate turn delimitation blind spot after compaction](leaves/stop-gate-turn-delimitation-compaction-blind-spot.md) — When a turn-end check misfires after compaction, inspect how it identifies real user turns and synthetic replay entries in that client version.
- [Subagent resume and transcripts](leaves/subagent-resume-and-transcripts.md) — Before resuming or inspecting a subagent, identify its client, parent session and transcript root. Check that the selected client supports resume.
- [settings.json env precedence](leaves/claude-code-settings-env-precedence.md) — Check the launch path, client version and configuration sources before inferring environment precedence. Use a harmless test variable in isolation.
- [agent_home() env overrides defeat a HOME-only patch in tests](leaves/agent-home-env-overrides-defeat-home-patch-in-tests.md) — When testing configuration lookup, isolate the client and agent roots too. CLAUDE_CONFIG_DIR or CLAUDE_AGENT_HOME can override a temporary HOME.
- [Remote sudo access](leaves/remote-sudo-access-paths.md) — Remote sudo access denied? Check the exact account, operation and existing permissions. Request only the missing resource under the applicable policy.
- [SSH ControlMaster group cache](leaves/ssh-controlmaster-group-cache.md) — Suspect a reused SSH connection after a group change. Check multiplexing first. Compare with a fresh authorized login without disrupting shared sessions.
- [Stale forwarded SSH agent socket hangs git auth](leaves/ssh-stale-forwarded-agent-sock-hang.md) — A Git operation hanging during SSH authentication can point to a stale forwarded agent socket. Check the live connection and socket ownership.
- [macOS shell portability gotchas](leaves/macos-shell-portability-gotchas.md) — Test shell scripts with the target Bash and sed versions. Check empty arrays, regular expressions and early pipe closure under pipefail.
- [Inline grep is ugrep in the agent shell](leaves/ugrep-inline-grep-dollar-anchor.md) — When a literal shell search fails, check the actual grep implementation, quoting and pattern mode. Use fixed-string matching for a literal.
- [Permission dialogs and memory scope](leaves/user-ask-calibration-opencode-gates.md) — Distinguish a model question from a client permission dialog. Honor current memory scope, write grants and repository publication rules.
- [NBSP cannot ride model emission](leaves/nbsp-cannot-ride-model-emission.md) — When exact text matters, compare bytes across composition, storage and emission. Preserve required spaces and verify the actual rendered output.

- [Tracker write access](leaves/tracker-write-token.md) — Can read a tracker issue but write access is denied? Check authorization, the active connector and the operation's scope before retrying.
- [Auto-compaction](leaves/autocompact-threshold-policy.md) — Check when the client will compact conversation history. Measure remaining context after compaction and the actual threshold for that launcher and model.
- [memory-index-max-bytes derivation](leaves/memory-index-max-bytes-derivation.md) — Check the root index in UTF-8 bytes against the configured cap. Verify any additional line or display limit on the actual client.
- [Policy effectiveness](leaves/policy-effectiveness-tracking.md) — Measure cost, latency and observed outcomes separately. Compare similar tasks, account for missing feedback and identify the active client and profile.
- [Quality-regression investigation](leaves/quality-regression-investigation.md) — Use the quality rubric and observed signals. Distinguish the proposed rating from the user's response and investigate regressions on comparable tasks.
- [Solved-by marker and usage stats](leaves/solved-by-007-marker-and-usage-stats.md) — Resolution can label a tracker issue. Use --skip-solved-marker when that write is out of scope. The local quality row retains the issue key.
- [Agent usage telemetry](leaves/agent-usage-telemetry.md) — Before enabling a usage rollup, check consent, emitted fields, destination and aggregation scope. Inspect the actual payload for sensitive data.

- [Fan-out trial under a cap](leaves/fanout-trial-under-cap.md) — Before trying a new process pool or recursive hook, check the child path for recursion and bound the trial's process count and memory use.
- [Reaper session gate is per module](leaves/reaper-session-gate-is-per-module.md) — a flagless `hook-reaper.py` probe runs EVERY ungated due reaper (builtins admit any session; only `SESSION_SOURCES` carriers are gated), so gate probes are ~1s only AFTER a wiring pass refreshed the stamps; a wiring pass is machine-wide (`_print_summaries` prints one line per due reaper — never assert module-isolated stdout on a real capture).
- [Propose a skill on the second repeated manual workaround](leaves/propose-skill-on-repeated-workaround.md) — If a complex workaround recurs, check existing tools and skills. Propose a reusable solution when the evidence and scope support it.

Workflow-level permissions (separate from memory): `~/claude-agent-instructions/permissions/` + `scripts/permissions-cli.py`. Not a memory leaf — operational config.

## Layers (ADR-0001 substrate)

- [Team layer sub-index](leaves/team/MEMORY.md) — scope/authority of the Team precedence layer (EDIT, shared via the project repo) in the `Core < Team < Personal` ladder; the precedence + replace-vs-merge contract is in `docs/architecture/instruction-layering.md`, the rebase/`rerere` maintenance recipe in `docs/operations/layer-maintenance.md`.

## Principles (ADR-0001 generality tier)

- [Principles sub-index](leaves/principles/MEMORY.md) — the norm layer: generality-graded principles ("to achieve X, do Y"), each with a goal class and `grounded_in` the regularities it rests on; the planner retrieves them at a plan's `refutable principle` element (retrieval-augmented planning). Schema: [principle-leaf-schema.md](leaves/principle-leaf-schema.md).
- [Regularities sub-index](leaves/regularities/MEMORY.md) — the knowledge layer: refutable claims about how things are, induced from recurring experience and refuted by a contradicting observation; what a principle is grounded in. Schema: [regularity-leaf-schema.md](leaves/regularity-leaf-schema.md); decision: ADR-0013.

## System knowledge

- [System-knowledge sub-index](leaves/system-knowledge/MEMORY.md) — durable facts about systems, processes, org structure, codebase architecture that aren't self-evident; recording criteria in `~/.claude-agent/CLAUDE.md` § Memory.

## Resolved-task experience

- [Experience sub-index](leaves/experience/MEMORY.md) — search first. Extend an existing difficulty with a dated case or create a new leaf for a distinct recurring difficulty.
- [Experience leaf schema](leaves/experience-leaf-schema.md) — Search for a recurring difficulty, extend a match, and keep the current action separate from the historical incident and verification date.
- [Publication review](leaves/published-text-writer-gate.md) — Check publication authority first. Where the writer gate applies, verify the required review of the actual outgoing text before sending it.
