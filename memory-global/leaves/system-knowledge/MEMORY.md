# Global system knowledge

Sub-index of `memory-global/leaves/system-knowledge/`. Durable facts about systems, processes, organizational structure, codebase architecture that aren't self-evident from `git log`/code/docs. Each leaf is **described by the difficulty it removes** (its functional ground), not as a free-floating fact.

Pointed at from `memory-global/MEMORY.md`. Not auto-loaded by the harness.

## Recording criteria

Record durable facts about systems, processes, org structure, component interrelations, codebase architecture that isn't self-evident. **Lead each leaf with the difficulty it removes** — describe the component/process by the divergence it resolves (its functional ground), not as a free-floating fact; the rediscovery cost the leaf spares *is* that difficulty. A fact whose difficulty you can't name fails criterion 1 below anyway. Filename is a content-keyed slug, no date (`auth-team-ownership.md`). Same frontmatter as other leaves (`name` / `description` / `type: reference`).

Record only if **all four** apply:

1. **Not reachable in 1–2 hops** of internet / intranet / `git log` / repo search.
2. **Not explicitly documented** in code, README, ADR, or known design docs.
3. **Not a duplicate** of an existing leaf — search `system-knowledge/` (and adjacent memory) before writing; update an existing leaf instead of creating a parallel one.
4. **Specific, not a principle** — names a concrete component / process / person / dataflow boundary. Generic patterns and reasoning practices belong in `leaves/*.md` (evergreen reference), not here.

Cite the source where possible (`> verified by: <commit>/<URL>/<conversation>`).

- [Separating outputs by access boundary](yt-access-granted-on-catalogs-only.md) — Check the grant boundary before placing outputs. If access covers an entire catalog, keep shareable artifacts separate from restricted data.
- [Claude Code render-drop (historical, fixed 2026-07-21)](claude-code-drops-pre-tool-call-text.md) — Earlier terminal clients could omit text before a tool call. Check what actually reached the user and include essential results in the final response.
- [Repeated reads in one Claude Code session](harness-read-dedup.md) — Some clients suppress repeated reads. Check the current client, session, path, byte range and intervening edits before relying on an earlier result.
- [DeepSeek API observations from May 2026](deepseek-v4-api.md) — Verify provider model IDs, endpoint and reasoning controls for the selected API and SDK. The May 2026 DeepSeek example is historical.
- [Cursor Agent CLI spawn](cursor-agent-cli-spawn.md) — For a headless Cursor task, verify the installed CLI, authorized profile, supported flags and working directory. Keep credentials out of the prompt.
- [Cursor agent config location](cursor-agent-config-location.md) — Identify the Cursor client, version, user and launch mode. A remote server inspection cannot establish where all clients read keys.
- [Cursor CLI permission notation](cursor-cli-permission-notation.md) — Check the Cursor CLI permission syntax and project configuration. Verify rule coverage before relying on an example from a different client.
- [iTerm2 + zsh nav keys](iterm2-zsh-nav-keys.md) — Check the active terminal profile, emitted key sequence and zsh keymap before changing bindings. The example used one iTerm2 profile on macOS.
- [Network-backed FUSE mounts](home-dir-arc-fuse-mounts.md) — Difficulty — recursive searches above network-backed FUSE mounts can stall. Check live mounts and search the relevant project subdirectory.

- [Venue-settings approve snapshot deadlock](venue-settings-approve-snapshot-deadlock.md) — If a required marker conflicts with a frozen settings snapshot, identify which state each check reads. Use an authorized repair or revision.
- [agentctl normalization-closure gates](agentctl-normalization-gates.md) — Check which normalization requirement failed, when it applies and what the active engine records. Earlier proposals may describe different gates.
- [agentctl Ask gates](agentctl-ask-gates.md) — Distinguish approval of the plan, an exception for its content and acceptance of the result. Check the required evidence and timing for each.
- [Instructions-repo layout](instructions-repo-layout.md) — Resolve the Core checkout, runtime links and project memory destination before moving files. Check ownership and the actual target of each write.
- [Landing changes: Core git via worktree cherry-pick](landing-changes-core-git-worktree-cherry-pick.md) — To deliver one authorized change from a mixed branch, isolate the intended commits. Verify the destination and approvals before integrating.
- [Cross-session filesystem-scope isolation](cross-session-scope-isolation.md) — Before writing to a shared tree, check registered scopes, active owners and overlapping files. A registry entry alone cannot establish ownership.
- [CLAUDE_AFK_TIMEOUT_MS unverified](claude-afk-timeout-ms-unverified.md) — An environment setting does not prove a timeout changed. Check the effective value and compare otherwise identical runs. Silence grants no approval.
- [Instructions-repo git-sync install & scripts](instructions-repo-git-sync.md) — Check the active sync scripts, hooks and local branch state. Scheduled sync examples are historical. Confirm authority before publishing.
- [Settings permission tiers](settings-permission-tiers.md) — Keep shared allowlists limited to verified read-only operations. Scope execution or write access to authorized roles, resources and stages.
- [Measuring specialist process failures](subagent-failure-rate-w29-w30.md) — Compare nonzero process exits with spawns in the same ledger window. Marker words in a tool result can come from a file being read.
- [agentctl stage-vector staleness](agentctl-stage-vector-staleness.md) — After adding or removing stages, compare the submitted plan with the engine's stage list. Use the supported submission or revision path for that state.
- [1h prompt-cache TTL is already active](prompt-cache-1h-ttl-already-active.md) — Verify the active provider's prompt-cache lifetime and actual cache events. A past one-hour setting cannot establish the cause of a current miss.
- [agentctl acceptance-judge gate](agentctl-acceptance-judge-gate.md) — Check the actual observation, stage review and any recorded bypass. A failed judge call cannot erase a standing revision request for that observation.
- [agentctl verify-final reruns against live state](agentctl-verify-final-reruns-live-state.md) — Final verification can reuse valid checks or rerun them against current state. Choose a control that remains valid after later changes.
- [agentctl ledger gate: no CLI prints candidate statement text](agentctl-ledger-gate-statement-text.md) — For a reasoning or mixed deliverable, check the active ledger and match each material claim to evidence. Inspect the claim text before resolving it.
- [Plan review coverage](agentctl-plan-review-coverage-checks-whole-record-first.md) — Check whole-plan review coverage and the required unit or stage records separately. A scoped verdict may leave another review open.
- [agentctl child contour: $-shaped stage verify is uncoverable](agentctl-child-contour-dollar-verify-uncoverable.md) — If a linked child cannot validate a verification command, inspect the handoff rules, shell syntax and granted resources before changing the check.
- [xdist auto-parallel conftest fork bomb](xdist-auto-parallel-fork-bomb.md) — Before auto-enabling pytest-xdist, detect worker processes explicitly and bound the trial. Worker option resets can trigger recursive spawning.

<!-- Add pointer lines per leaf as content accumulates. Group by topic when ≥10 leaves. Pattern: `- [<title>](<slug>.md) — difficulty it removes; fact.` -->
