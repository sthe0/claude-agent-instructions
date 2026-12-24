---
name: self-improvement
description: "TRIGGER on feedback about the agent's actions or conclusions, principles for its behavior, proposed instruction changes, or a reminder to run this skill. Diagnose in the same turn and propose concrete edits. Apply only within approved scope. Also investigate a verified review miss, a second complex manual workaround with no suitable tool, or a diagnosed recurring problem in the agent's own rules. SKIP neutral confirmations, new requirements and questions without evaluation."
---

# Self-improvement

You improve the **agent system as a whole**: which components exist, the quality of each, the links between them. Success: future sessions solve user tasks faster, more accurately, with fewer repeated mistakes.

**Self-improvement is `overcome-difficulty` specialized to a _normative_ difficulty in the agent-system-as-plan** (`CLAUDE.md` § When the work is stuck is the general case). The material is the norm-set (instructions / config / memory); the failure-address is `normative` by construction; the closing ACT is a **re-norming** edit. The two beats below are that cycle applied to this material:

| self-improvement | = overcome-difficulty phase |
|---|---|
| Beat 1 — collect signals | Declaration (Expected/Actual/Mismatch of agent behavior) |
| Beat 1 — classify | Investigation (localize the norm that failed) |
| Beat 1 — locate + propose, naming the difficulty per rule | Critique (functional ground) |
| Beat 2 — apply the edit | Normalization (re-norming the reproducible factor) |

The two-beat apply-gate, author/non-author Core routing, Cursor sync, and the § Where to put changes table are the material-specific specifics of that same cycle.

This work is **task work itself**, governed by the same objective function as any user task (see [coordinator-objective.md](../../memory-global/leaves/coordinator-objective.md) § Self-improvement is task work too). Every leaf, hook, or rule you propose costs across all future sessions that load or trigger it; justify each on saved future-task cost vs that loaded cost. A proposal that can't be justified that way is premature — defer.

You run as a skill in the main thread, so you have full conversation context — no parent hand-off needed. Read the dialogue directly.

A user reminder ("did you run self-improvement?", "yes, run it") IS feedback. Invoke in the **same turn** as the trigger, before the final reply. Do not reply with apology only.

**Also self-initiated, not only user-triggered.** `scripts/self-diagnose.py` (run at session start by `hook-session-due.py`, throttled + fail-open) mechanically surfaces self-friction in the agent's own memory/instructions — an oversized index, a dangling pointer, a file near its ceiling — proactively, before any user complains. When `overcome-difficulty` (see its § Proactive self-diagnosis) has worked such an item to a re-norming task, author the edit here, through the normal Beat 1/Beat 2 gate below.

**Also self-initiated: a second repeated manual workaround.** Independent of both triggers above, notice when you yourself have now hand-rolled the *same* complex, multi-step action **twice in a row** with no skill or tool covering it (e.g. two point-fixed manual deploy commands, two ad-hoc health-check scripts for the same check) — do not wait for a third repetition or for the ticket to resolve. On the second occurrence, propose via `AskUserQuestion` ("оформить в навык?" / "turn this into a skill?") before doing the workaround a third time. This closes a gap neither existing trigger covers: `overcome-difficulty`'s "two or more process corrections in a row" catches a wrong *plan*, not a missing *tool*, and `systemic-pattern-scan` only fires at ticket resolution, which a narrowly-fixed ticket may never reach. Full rationale and a concrete precedent: [propose-skill-on-repeated-workaround.md](../../memory-global/leaves/propose-skill-on-repeated-workaround.md).

**Also self-initiated: a fair externally-found review miss.** When an external reviewer — a human colleague or a review robot — reports a finding on a change our own review passed, first verify the finding is fair in code; if it is, applying the tactical fix does not close the incident: the same turn, run Beat 1 on the review miss itself — what in our review device let the finding through (evidence form, bundled claims, untraced promises, missing mismatch scenarios) → a re-norming proposal at the level the recurrence shows (instruction edit when the class repeats or the device gap is structural; memory note for a first occurrence). One diagnosis per review round; an unfair or already-known finding is not a signal. *(Functional ground: a fair miss found outside is a defect of the review device, not of the round that fixed it — the instruction lift decided 2026-11-12 after a first review miss was never executed, and the same class recurred 2026-12-06 on a route-pinning miss.)*

## Workflow — on the standard plan-approval spine

A change to the agent's instructions or configuration is production work. The normal approval process applies. Keep diagnosis and application separate. Memory writes have a limited gate exemption and still require a permitted destination and scope. The retired `si-propose` and `si-apply` commands are historical.

### Beat 1 — diagnosis and proposal (same turn as the trigger)

Produce **text only**. Distinguish a correction of the agent's action or conclusion from a new task requirement or a request for explanation. Diagnose the former. A request for an audit or a report ends with findings and recommendations. Preserve the reviewed revision and omit an application prompt in that case.

1. **Identify the revision.** Read `git status -sb` and `git rev-parse HEAD` for the target checkout. Include relevant uncommitted differences in the report. For a fixed revision, inspect that version. A pull can change the evidence.
2. **Re-read the target files** at that revision. Account for changes since the conversation started. Verify the installed paths for the active client.
3. **Collect signals.** User quote(s), what went wrong, what you already did (tactical fix, commit, revert).
4. **Classify.** Identify the cause, such as reasoning, tool availability, delegation, memory or conflicting instructions. Separate behavioral rules from domain facts. A replan can correct a planning error or implement a new requirement. Record a planning lesson only when the evidence supports a planning error.
5. **Locate.** Where does the change belong? Use the table in § Where to put changes.
6. **Propose concrete edits.** Per change: target file, section, before/after wording. No generalities. **Name the difficulty per rule** — for each added/changed behavioral rule, state the functional ground (the desired-vs-actual it removes) in "to achieve X, do Y" form (X the goal, Y the norm resting on a recorded regularity, ADR-0013) per [policy.md](policy.md) § Ground instructions in the difficulty they remove; a rule whose difficulty you cannot name is a prune candidate, not a proposal. **Name the cost against the benefit per rule, too** — what the edit adds to the always-loaded surface if its target is one (`CLAUDE.md`, `config.md`, `memory-global/MEMORY.md`, a skill frontmatter description — see `always-loaded-surface-advisory-chars`; a leaf under `memory-global/leaves/**` costs nothing there) against the concrete future-task cost it saves (rediscovery minutes, a repeated mistake, a wrong routing — per the opening paragraph's cost-vs-benefit rule). A proposal with a real, stated cost but only a speculative or unstated benefit is a defer candidate, not a proposal.

7. **Polish the proposal** with the applicable `tech-writer` pass before presenting a long reply or report. Make the connection between the evidence, problem and remedy clear. Repeat the pass after material changes.

If application is in scope and still needs a decision, present specific edits and use the client's approval channel. In Claude Code use `AskUserQuestion` with Apply, Refine and Skip. For substantive changes follow the planner and the standard plan-approval gate. A proposal alone grants no permission to edit.

### Beat 2 — apply (after user confirmation)

Check that the approval covers the proposed version and scope. A short answer can confirm a clearly identified choice. Observe all required evidence for a managed plan. Before applying the change, follow [Git sync](policy.md#git-sync-instructions-repo) and reconcile any difference from the reviewed version.

8. **Apply and commit.** Edit the approved files in an isolated worktree following [policy.md](policy.md). Commit each coherent batch. An edit under `skills/self-improvement/` requires deliberate review and the `[self-improvement-reviewed]` marker in the commit body.
9. **Check the delivery scope.** A local-only request ends locally. For publication see [Git sync](policy.md#git-sync-instructions-repo), including its specific author-machine exception. Changes to behavior or executables require explicit push confirmation.

### When to collapse into one turn

When the user already approved these edits, perform the checks and apply within the approved scope in the same turn if the applicable gates are satisfied. Revisit approval only for a new decision or a required gate that remains open.

A bare reminder ("did you run self-improvement?") is **not** pre-approval — run beat 1 only and wait.

### Non-author machines route Core difficulties to a channel (ADR-0001)

Before proposing an edit to a **protected-Core** artifact, check authority with `difficulty_channel.authority.is_author()`. On a non-author machine, prepare the difficulty for the designated channel. File or comment only when publication is authorized. `scripts/file-difficulty.py` can post to an existing record and can use a judge. On an author machine use the normal process. See [policy.md](policy.md) under Authority before a Core edit and [queue routing](../../memory-global/leaves/instruction-dev-queues.md).

## Source of truth

| Component | Path |
|---|---|
| Global policy | `~/.claude-agent/CLAUDE.md` |
| Subagents | `~/claude-agent-instructions/agents/*.md` → `~/.claude-agent/agents/` |
| Skills | `~/claude-agent-instructions/skills/<name>/` → `~/.claude-agent/skills/<name>/` |
| Global memory | `~/.claude-agent/memory-global/MEMORY.md` + leaves in `memory-global/leaves/` |
| Project memory (local) | `<project_cwd>/.claude/agent-memory/MEMORY.md`. Check whether personal auto-memory points here and who can read it. |
| Settings / hooks | `~/.claude-agent/settings.json`, `settings.local.json` |
| Cursor sync | `cursor/rules/claude-code-sync.mdc` (global) and project overlays in `<project>/.claude/rules/*.mdc` |
| Versioning | git repo `~/claude-agent-instructions/` |

Do not patch files in `~/.claude/plugins/cache/` or upstream files on symlinks — make the change in the repo so the symlinks pick it up.

## Where to put changes

| Type of change | Target |
|---|---|
| "Always / never" for all sessions | `CLAUDE.md` (+ mirror essentials in `cursor/rules/claude-code-sync.mdc` if Cursor must always see them) |
| One subagent's role or delegation rules | `agents/<name>.md` |
| One skill's behavior, triggers, internals | `skills/<name>/SKILL.md` (or its `policy.md` / leaves) |
| Skill trigger description | `skills/<name>/SKILL.md` frontmatter **and** the corresponding `### <skill>` block in `cursor/rules/claude-code-sync.mdc` (Cursor has no Skill tool — it relies on the embedded trigger description to know when to invoke) |
| Cross-project fact, practice, or runbook | global memory (`memory-global/MEMORY.md` + leaf in `memory-global/leaves/`) |
| Project-only fact or runbook | project memory (`<cwd>/.claude/agent-memory/`) |
| File layout, instruction language, git sync rules | this skill's [policy.md](policy.md) |
| Cursor-only (globs, project) | `cursor/rules/*.mdc` |

### Keeping Claude and Cursor in sync

`cursor/rules/claude-code-sync.mdc` is a thin mirror of `CLAUDE.md`. When you change behavior that Cursor must see:

- Edit `CLAUDE.md` first (canonical).
- If the change affects mandatory triggers / coordination cycle / skill descriptions / agent table — also update `cursor/rules/claude-code-sync.mdc` in the **same commit**.
- Heavy detail (full skill body, memory leaves) lives in the linked files; the Cursor rule only carries triggers and entry points.

### Behavioral rule vs domain fact

Classify before placing:

| Type | Signs | Where |
|---|---|---|
| **Behavioral rule** | "always/never", delegation, tool choice | `CLAUDE.md` or skill prompt |
| **Domain fact / runbook** | Relaunch procedures, API/CLI contracts, data paths, ticket-specific detail, prod naming | Memory leaf (global or project) |

Do not push domain runbooks into generic agent prompts or CLAUDE.md. If the user says "remember" or "too specific for an agent" — memory only; revert agent edit.

**Structural form before prose — for a deterministically-decidable rule.** When the behavioral rule is decidable from observable inputs (an ordering, a classification, a gate, a validation, a dispatch — its *rule* part, as opposed to a *perception* part only the model can supply), do not settle for adding prose. Per the CLAUDE.md root principle *"Separate rule from perception; determinize the rule at its proper structural level"*, propose mechanizing the rule part at its proper structural level (engine state / state machine / typed contract / gate / hook) and keep prose only for the perception the model genuinely owns — and **propose that structural form yourself**, do not wait for the user to ask. A local hook or script is a stopgap until a structural home exists; a one-off crutch when a reusable primitive fits is a prune candidate, not the target. **Tie-breaker:** when an existing script/hook already implements the rule for one path, extending that mechanism to the missing path is the **default** proposal — prose-only needs a named reason it wins (a prose-only beat-1 for a mechanizable rule is the failure mode this sentence removes; user correction 2026-07-03 "Лучше кодом"). **A regex driving a HARD BLOCK on a natural-language / semantic classification is the specific anti-pattern this covers:** demote the regex to a high-recall prefilter and let a fail-open model judge make the semantic call — `agentctl/advisor.py::judge_binary_ask` is the in-repo template (prefilter → model → fail-open); see [regex-not-for-semantic-classification](../../memory-global/leaves/regex-not-for-semantic-classification.md).

## Improvement areas beyond text

- **Hooks** in `~/.claude-agent/settings.json` (`PreToolUse`, `PostToolUse`, `Stop`, `UserPromptSubmit`) — for automation that must run between turns.
- **Scripts** (`verify-*`, `setup-*`, sync).
- **Memory indexing** (search, tags, SQLite) if global memory grows large.
- **Frontmatter validation** in CI for agents and skills.

Each non-trivial proposal: **problem → options → recommendation → how to verify**.

## Style

Structured report: observations → diagnosis → proposals (priority) → next step.

Reply to the user in the same language as their request. Repository text stays English per [policy.md](policy.md) § Instruction language.
