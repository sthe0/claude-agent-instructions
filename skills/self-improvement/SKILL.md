---
name: self-improvement
description: TRIGGER when the user gives substantive correction/feedback about agent behavior — corrects, rejects, or clarifies an action/conclusion, states a principle (e.g. "always Z"), evaluates agent quality, proposes changes to instructions/agents/skills/memory/repo/workflow, or reminds you this skill should have run (a reminder counts as feedback — invoke this turn). Diagnose what went wrong and write concrete edits to ~/claude-agent-instructions/. Also self-initiated on a second hand-rolled repeat of the same complex action with no skill/tool covering it (propose-skill-on-repeated-workaround.md), and on a fair review miss — a human or robot reviewer's fair finding on a change our own review passed (verify it in code, then Beat 1 on the miss itself). SKIP for neutral confirmation ("ok", "thanks") or pure non-evaluative questions.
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

Self-improvement edits the agent's own instructions / config — itself a **state-changing task**, gated by the agentctl spine like any other (config and instructions are production; the dedicated `si-propose`/`si-apply` two-beat gate was retired and **only memory writes are gate-exempt**). Run it as a **two-beat** task so one response never overloads diagnosis + authoring + editing + committing. The cognition below (re-read, classify, author edits, the `AskUserQuestion`) is yours; the engine holds the standard plan-approval gate around the edit.

### Beat 1 — diagnosis and proposal (same turn as the trigger)

Produce **text only** — no edits to the instructions repo yet. Goal: a reviewable proposal the user can accept, refine, or reject.

1. **Sync first.** Run `~/claude-agent-instructions/scripts/sync-instructions-repo.sh pull` before reasoning — no background auto-pull exists, other machines may have pushed. If `pull` brought commits, reconcile per [policy.md](policy.md) § After pull before proceeding.
2. **Re-read the target files from disk.** Conversation context may hold **stale** `CLAUDE.md` / `agents/*.md` / `skills/*/SKILL.md` / `policy.md` / leaves. `Read` every file you plan to touch immediately before reasoning — on-disk content wins.
3. **Collect signals.** User quote(s), what went wrong, what you already did (tactical fix, commit, revert).
4. **Classify.** Reasoning error / missing tool / wrong delegation / stale or misplaced memory / noise in instructions / wrong place for the content — and behavioral rule vs domain fact (§ Behavioral rule vs domain fact): a rule → instructions, a fact → memory leaf. **A `replan` is one of two distinct things — do not conflate them.** Either (a) a **planning-ability signal** — the plan was wrong or incomplete and a difficulty surfaced it: *this* is a valid self-improvement target, re-norm the planning habit that missed it; or (b) a **user-sanctioned scope expansion** — the user explicitly widened the task mid-flight (a new approved directive): this is a normal approved change, **not** a planning failure — do not re-norm against it, do not record it as a planning-quality lesson, do not treat the mere fact of a replan as agent-fault. Attribute the replan to its cause before deciding whether self-improvement even applies. *(Difficulty removed: a user-driven scope change read as a planning miss produces a spurious self-correction that punishes the agent for doing exactly what the user asked.)*
5. **Locate.** Where does the change belong? Use the table in § Where to put changes.
6. **Propose concrete edits.** Per change: target file, section, before/after wording. No generalities. **Name the difficulty per rule** — for each added/changed behavioral rule, state the functional ground (the desired-vs-actual it removes) in "to achieve X, do Y" form (X the goal, Y the norm resting on a recorded regularity, ADR-0013) per [policy.md](policy.md) § Ground instructions in the difficulty they remove; a rule whose difficulty you cannot name is a prune candidate, not a proposal. **Name the cost against the benefit per rule, too** — what the edit adds to the always-loaded surface if its target is one (`CLAUDE.md`, `config.md`, `memory-global/MEMORY.md`, a skill frontmatter description — see `always-loaded-surface-advisory-chars`; a leaf under `memory-global/leaves/**` costs nothing there) against the concrete future-task cost it saves (rediscovery minutes, a repeated mistake, a wrong routing — per the opening paragraph's cost-vs-benefit rule). A proposal with a real, stated cost but only a speculative or unstated benefit is a defer candidate, not a proposal.

7. **Polish before the ask.** Run the `tech-writer` pass (inline `Skill`) on the proposal text as the **last** step before the `AskUserQuestion`. The proposal is a long reader-facing text, so the standing CLAUDE.md rule (long reply or file-report → tech-writer) binds here as in any other turn; the writer checks not only the wording but that the set of measures reads as *derivable* — which difficulty each removes, why these measures and not others. A content edit after the pass re-runs it. *(Difficulty removed: a Beat-1 proposal shipped as a list of measures with no visible derivation; the user could not tell why the set was what it was and asked for the writer pass after the fact — user correction 2026-10-21.)*

End beat 1 with an `AskUserQuestion`: "Apply these changes?" (`Apply (Recommended)` / `Refine` / `Skip`) — and stop. Do not edit files. **This `AskUserQuestion` is the plan-approval gate** for the change; it is mandatory — free text at the apply-gate is the exact failure mode this skill most often diagnoses, so the skill must model the click-gate. For a **substantive** instruction change (multi-file, architectural, a changed coordination rule), route the proposal through `planner` and the standard plan-approval gate rather than a bare `AskUserQuestion`.

### Beat 2 — apply (after user confirmation)

The confirmation can be terse ("да", "ok", "do it"). On confirmation:

7. **Apply + commit.** Edit the target files (git workflow, English-only, file-structure rules in [policy.md](policy.md) — read it first). One commit per coherent batch ([policy.md](policy.md) § Git sync), carrying the `[self-improvement-reviewed]` trailer (the commit-msg hook enforces it on any `skills/self-improvement/` edit).
8. **Push.** Only after a **separate** explicit confirmation (commit ≠ push). Ask via `AskUserQuestion` (`Push (Recommended)` / `Keep local`).

### When to collapse into one turn

If the user's message **already contains explicit approval to edit** ("сделай эти правки", "apply", "do it now", "сделай все"), the two beats collapse into one response — still steps 1–6 → `AskUserQuestion` (or its pre-approved equivalent) → 7–8 in order, without a stop between 6 and 7.

A bare reminder ("did you run self-improvement?") is **not** pre-approval — run beat 1 only and wait.

### Non-author machines route Core difficulties to a channel (ADR-0001)

Before proposing an edit to a **protected-Core** artifact, check authority with `difficulty_channel.authority.is_author()`. A **non-author** never authors a Core edit — it files the difficulty via `scripts/file-difficulty.py` (propose-not-execute / no-veto; it checks open records before filing — a judged match is commented on, not duplicated, or refused under `--no-comment-on-match`; `record-experience.py new` likewise asks a judge); an **author** runs the normal spine off `core-difficulty-digest.py`. Canonical rule, the exact command, and the tier/queue routing table: [policy.md](policy.md) § Authority before a Core edit + § Routing a difficulty to its queue by tier; the 3-tier queue model: [instruction-dev-queues.md](../../memory-global/leaves/instruction-dev-queues.md).

## Source of truth

| Component | Path |
|---|---|
| Global policy | `~/.claude-agent/CLAUDE.md` |
| Subagents | `~/claude-agent-instructions/agents/*.md` → `~/.claude-agent/agents/` |
| Skills | `~/claude-agent-instructions/skills/<name>/` → `~/.claude-agent/skills/<name>/` |
| Global memory | `~/.claude-agent/memory-global/MEMORY.md` + leaves in `memory-global/leaves/` |
| Project memory (local) | `<project_cwd>/.claude/agent-memory/MEMORY.md` (symlinked from `~/.claude-agent/projects/<cwd-hash>/memory/`) |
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
