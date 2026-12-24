---
name: instructions-repo-layout
guidance: "Resolve the Core checkout, runtime links and project memory destination before moving files. Check ownership and the actual target of each write."
description: Canonical layout of ~/claude-agent-instructions/ — global tree, runtime symlinks, and project-memory symlink. Prevents layout/disk mismatch when adding, moving, or deleting files.
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/verify-layout-contract.sh
created: 2026-06-26
last_modified: 2026-12-24
last_verified: 2026-08-26
---

## Difficulty

When disk disagrees with the canonical layout — a file exists but isn't in the contract, a symlink points to the wrong target, or a new script is placed in the wrong directory — resolving the mismatch requires knowing the authoritative layout. This leaf is that authority for the global tree, runtime symlinks, and per-project memory symlink.

## Regularity

The layout contract recorded in the leaf for ~/claude-agent-instructions/ lists: CLAUDE.md, config.md and README.md at the root; agents/ and agents-local/ (agents-local/ marked gitignored); skills/ with flat skills (overcome-difficulty, self-improvement, tracker-management) and a specializations/ container (planner, developer, thinker, yandex-cloud-expert, tech-writer); skills-local/ (marked gitignored); mcp-local/ (marked gitignored and registered into <config root>/.claude.json, and absent from the leaf's runtime-symlink table); cursor/ (rules, agents, scripts); memory-global/ with MEMORY.md and leaves/ (leaves/experience/ named YYYY-MM-DD-slug.md, leaves/system-knowledge/ with slug-only names); permissions/; docs/; scripts/ (setup, verification, hook and spawn scripts); githooks/ (pre-commit running verify-all.py --staged, commit-msg running verify-self-improvement-edit.py, post-commit push reminder). Per the leaf, after setup-symlinks.sh the $CLAUDE_AGENT_HOME directory (default ~/.claude-agent) holds symlinks CLAUDE.md, config.md, agents/ entries, skills/<flat> from skills/<name>/, skills/<specialization> flattened from skills/specializations/<name>/, skills/<local>.md from skills-local/*.md, and memory-global/, plus ~/.cursor/rules/claude-code-sync.mdc and ~/.cursor/agents/<name>.md. The leaf records the per-project shared memory as a symlink $CLAUDE_AGENT_HOME/projects/<cwd-hash>/memory pointing to <project_cwd>/.claude/agent-memory, created by scripts/setup-project-memory.sh. The leaf's tree places setup-project-memory.sh under scripts/ and project-specific scripts in each project's own .claude/scripts/.

## Given

Given from code: `scripts/verify-layout-contract.sh`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

scripts/verify-layout-contract.sh run on a clean checkout reports a mismatch between the tree and this layout, or setup-symlinks.sh produces a runtime path or source different from the table.

## Guidance

### Global tree (`~/claude-agent-instructions/`)

```
CLAUDE.md
config.md                            # numeric coordination constants — single source of truth
README.md
agents/                              # reserved for future Task-spawned subagents
  README.md
agents-local/                        # gitignored; per-machine subagents
  README.md
skills/                              # flat skills + specializations container
  overcome-difficulty/SKILL.md       # flat skill (invoked inline)
  self-improvement/SKILL.md + policy.md
  tracker-management/SKILL.md
  specializations/
    planner/SKILL.md                 # specialization skill (spawned as claude -p)
    developer/SKILL.md
    thinker/SKILL.md
    yandex-cloud-expert/SKILL.md
    tech-writer/SKILL.md             # Russian technical writer / editor (README, docs, plan & comment polishing)
skills-local/                        # gitignored; machine-local single-file skills
mcp-local/                           # gitignored; registered into <config root>/.claude.json
cursor/
  README.md
  rules/
    claude-code-sync.mdc             # global Cursor rule (alwaysApply); mirrors CLAUDE.md
  agents/
    README.md
    developer-spawn.md               # Cursor-only specialization wrapper over $CLAUDE_AGENT_HOME/skills/developer/SKILL.md
    planner-spawn.md                 # Cursor-only specialization wrapper over $CLAUDE_AGENT_HOME/skills/planner/SKILL.md
    thinker-spawn.md                 # Cursor-only specialization wrapper over $CLAUDE_AGENT_HOME/skills/thinker/SKILL.md
  scripts/
    install-cursor-links.sh          # wires ~/.cursor/rules/* and ~/.cursor/agents/*
    migrate-cursor-namespace.sh      # helper for migrating other machines / project roots
memory-global/
  MEMORY.md                          # global memory index (auto-memory format)
  leaves/*.md                        # evergreen reference leaves
  leaves/experience/*.md             # post-resolution task experiences (see CLAUDE.md § On task resolution); named YYYY-MM-DD-<slug>.md
  leaves/system-knowledge/*.md       # durable facts about systems/processes/components (see CLAUDE.md § Memory § system-knowledge); slug-only filenames
permissions/                         # operational workflow-level grants (not memory)
  global.json                        # cross-machine grants
  README.md                          # schema + CLI usage
docs/                                # optional documentation
scripts/
  setup-symlinks.sh
  setup-project-memory.sh
  doctor.sh                            # new-user readiness preflight ("am I ready to start?"): claude CLI, $CLAUDE_AGENT_HOME/CLAUDE.md symlink, engine hooks in settings.json, agentctl, git hooks — read-only
  verify-instructions-sync.sh
  verify-layout-contract.sh
  verify-all.py                        # entry point for instruction-policy checks
  verify-language.py                   # English-by-default policy
  verify-cross-refs.py                 # intra-repo link / inline-path resolution check
  # Cursor mirror lint moved to cursor/scripts/lint-cursor-mirror.py
  verify-self-improvement-edit.py      # commit-msg gate: requires review marker for self-improvement edits
  lint-prose-length.py                 # hard ceiling on CLAUDE.md / cursor mirror / SKILL.md / policy.md
  verify-experience-leaf.py            # require `resolution_confirmed_by_user` + (for schema:difficulty/v1) the difficulty-centric sections on `**/experience/*.md` (PreToolUse hook + verify-all)
  verify-leaf-structure.py             # verify non-experience leaves: the old flat leaf form is retired, leaves declare a grounded schema and keep ## Difficulty/See also; grandfathered SK leaves keep the difficulty-lead baseline (subsumes verify-difficulty-lead.py)
  record-experience.py                 # generate / extend difficulty-centric experience leaves (search/new/extend/ticket); auto-maintains the experience/MEMORY.md sub-index (see memory-global/leaves/experience-leaf-schema.md)
  hook-self-critique-reminder.py       # PostToolUse Write: nudge to invoke `self-improvement` when an experience leaf has substantive § Self-critique
  hook-prompt-reminders.py             # UserPromptSubmit: self-improvement feedback, tracker / tracker-publish / ticket-plan-sync, experience-record, language, instructions-refresh and context-growth reminders
  hook-session-due.py                  # SessionStart: throttled due checks (self-diagnose, phase3, promote-scan, policy-scorecard, budget-calibration, sigma-sentinel, improvement-scan, judge-ceiling-drift, curator offer)
  hook-resolution-reminder.py          # UserPromptSubmit: nudge when user reply is brief gratitude — do NOT treat as resolution confirmation
  hook-burn-rate-guard.py              # UserPromptSubmit: fast-burn companion to policy-scorecard.py's 7-day spend flag — warns when the last 15 min AND the last 3 h are both past a multiple of the declared medium-tier rate; advisory, throttled per band per session
  install-reminder-hooks.sh            # idempotently wire the canonical reminder-hook set into machine-local settings.json (hooks are not merged from base.json)
  set-context-cap.sh                   # set the context window (and so the auto-compaction trigger): writes CLAUDE_CODE_AUTO_COMPACT_WINDOW + autoCompactWindow into base.json, deletes the two deprecated keys, refuses windows under ~210k
  lint-permissions.py                  # permissions JSON schema check
  permissions-cli.py                   # CLI for permissions/*.json
  spawn-specialist.py                  # `claude -p` spawn wrapper (recursion cap, budget, permissions, cost log)
  cost-report.py                       # aggregate spawn cost log (prices through lib/transcript_cost.py, the single dated rate table + message.id dedup shared with policy-scorecard.py and hook-burn-rate-guard.py)
  tool-usage-report.py                 # aggregate Skill / Agent / spawn invocations per task — feeds experience leaf § Cost, effort, and tool usage
  memory-audit.py                      # informational memory leaves audit
  skill-usage-audit.py                 # informational: which user-invocable skills are actually invoked vs only catalog-loaded (see memory-global/leaves/skill-catalog-curation.md)
  offload-large.sh                     # pipe-through wrapper for Bash outputs > N bytes → /tmp/cc-scratch/ + head+tail digest (see memory-global/leaves/large-tool-output-discipline.md)
  session-start-digest.sh              # bootstrap aggregator: cwd + arc/git state + agent-memory listing in one call (replaces 4–5 separate startup Bash calls)
  sync-instructions-repo.sh
  install-git-hooks.sh
  install-sync-cron.sh
  install-sync-systemd-timer.sh
  apply-mcp-local.sh
githooks/
  pre-commit                           # runs verify-all.py --staged
  commit-msg                           # runs verify-self-improvement-edit.py
  post-commit                          # push reminder
```

**Forbidden in global `scripts/`:** project-specific or machine-specific scripts (VCS-mount helpers, project-specific runbook scripts, etc.) — those belong in the relevant project's own `.claude/scripts/` tree.

### Runtime symlinks after `setup-symlinks.sh`

`$CLAUDE_AGENT_HOME` is the isolated config root — `~/.claude-agent` by default (`scripts/lib/config-root.sh` / `lib/config_root.py`); the personal `~/.claude` is only a legacy fallback read on not-yet-migrated machines. Runtime state (`agentctl/`, `plans/`, `projects/`, `projects.d/`) lives beside these symlinks under the same root.

| Runtime path | Source in repo |
|---|---|
| `$CLAUDE_AGENT_HOME/CLAUDE.md` | `CLAUDE.md` |
| `$CLAUDE_AGENT_HOME/config.md` | `config.md` |
| `$CLAUDE_AGENT_HOME/agents/<global>.md` | `agents/<name>.md` (currently none — directory reserved) |
| `$CLAUDE_AGENT_HOME/agents/<local>.md` | `agents-local/*.md` (gitignored) |
| `$CLAUDE_AGENT_HOME/skills/<flat>/` | `skills/<name>/` (excluding the `specializations/` container) |
| `$CLAUDE_AGENT_HOME/skills/<specialization>/` | `skills/specializations/<name>/` — flattened so the catalog sees them by name |
| `$CLAUDE_AGENT_HOME/skills/<local>.md` | `skills-local/*.md` (gitignored) |
| `$CLAUDE_AGENT_HOME/memory-global/` | `memory-global/` |
| `~/.cursor/rules/claude-code-sync.mdc` | `cursor/rules/claude-code-sync.mdc` |
| `~/.cursor/agents/<name>.md` | `cursor/agents/<name>.md` |

Project-specific rules / agents / skills / memory live in **each project's own** `<project_cwd>/.claude/` tree (not in this repo), and are wired by the project's own setup or by `scripts/setup-project-memory.sh` for memory.

### Project memory symlink (per project, not in this repo)

For each project where shared agent memory is desired:

```
<project_cwd>/.claude/agent-memory/        ← committed in the project's git
$CLAUDE_AGENT_HOME/projects/<cwd-hash>/memory  →  <project_cwd>/.claude/agent-memory
```

The symlink is created by `scripts/setup-project-memory.sh`, usually invoked from `<project>/.claude/scripts/setup-local.sh`. The native Claude Code auto-memory mechanism then reads and writes through the symlink, so the actual files live in the project tree and other developers inherit them on clone.

Each product repo may ship `.claude/scripts/setup-local.sh` (Cursor symlinks, skills, memory) and `.claude/scripts/README.md` — not in this global repository.

## See also

- `skills/self-improvement/policy.md` § File structure — repo layout intro and `### On structure change` procedure.
- `scripts/verify-layout-contract.sh` — enforces this contract at commit time.
