# Claude / Cursor agent instructions

This repository turns a stock **Claude Code** (and, through a thin mirror, **Cursor**) into a disciplined **universal manager-actor**: one agent that takes any task and drives it to a verified result — planning, delegating to specialists, checking its own work, and accumulating reusable experience as it goes. The instructions, skills, coordination engine, and memory in this repo are what impose that discipline.

The repo is the single source of truth for both tools. It installs into its **own isolated config root** — `~/.claude-agent` by default, overridable with `CLAUDE_AGENT_HOME` — so a stock `claude` on your personal `~/.claude` is never touched; you run the system with `claude-task` / `claude-agent`. Edits appear at runtime via symlinks under that root (and `~/.cursor/` for Cursor). The canonical instruction file for both is the same [CLAUDE.md](CLAUDE.md); the Cursor rule (`cursor/rules/claude-code-sync.mdc`) is a thin mirror for the things Cursor cannot do natively (no Skill tool, no auto-memory writes).

This README is the minimal entry point — what the system is, the core mental model, and how to start. Everything below that lives in [docs/](docs/README.md), the full documentation tree organized general → specific.

## Core concepts

The whole system rests on four ideas. Everything else — every rule, skill, hook, and memory file — exists to serve one of them.

1. **Difficulty** — the foundational object: *a divergence between a desired state and the actual state.* The agent's universal job is to remove difficulties; every rule and component has a **functional ground**, the specific difficulty it removes. Full concept: [docs/concepts/difficulty.md](docs/concepts/difficulty.md).
2. **Task** — the form every action takes. Removing a difficulty is framed as a task, classified by weight — **chat**, **small change**, **substantive** — with routing following from the class. Full concept: [docs/concepts/task.md](docs/concepts/task.md).
3. **Universal manager-actor** — the single executor. The main Claude Code dialog *is* the manager; it resolves a task itself when small, or coordinates specialists when large. One disciplined actor wearing different hats, not a swarm. Full concept: [docs/concepts/manager-actor.md](docs/concepts/manager-actor.md).
4. **Memory** — the means of **accumulating experience in overcoming difficulties.** It closes the learning loop *difficulty → overcame it → recorded how → reused it next time.* Full concept: [docs/concepts/memory-model.md](docs/concepts/memory-model.md).

### Root + projects

The instructions are layered by scope. The **root** (this repo) defines the **universal** properties of the manager-actor — the ones that hold for every task on the machine. A **project** adds its own properties on top of the root, so the effective agent is *root ⊕ project-specifics*. Project-specific runbooks, memory, and skills live in each project's own `<project>/.claude/` tree (committed to that project's git), never in this root repo. Several projects can be grouped into a shared **workspace** (a storage tree outside Core, with its own onboarding) that composes on top of the root — see [Multi-project workspaces](docs/operations/setup.md#multi-project-workspaces-optional).

**Two hosts.** The engine runs under Claude Code and under OpenCode. The Claude Code path is unchanged; the OpenCode host is an opt-in integration that you install and launch separately, and a plain `opencode` session is untouched. Start with [docs/operations/opencode-host.md](docs/operations/opencode-host.md) and [ADR-0015](docs/adr/0015-opencode-host.md).

## Documentation map

[docs/README.md](docs/README.md) is **the** documentation index — read it top-to-bottom for a guided path, or jump to the section you need.

| Section | What it covers |
|---|---|
| [Concepts](docs/concepts/) | The four foundational ideas above, in full. |
| [Architecture](docs/architecture/) | The layered build, the coordination engine and its state machine, and the consensus architecture for distributing instructions across a team. |
| [Processes](docs/processes/) | The task lifecycle and its sub-processes: planning, difficulty/replan, self-improvement, resolution, partition. |
| [Components](docs/components/) | The parts and where they live: skills, agents, hooks, scripts, memory scopes, settings, the Cursor mirror. |
| [Operations](docs/operations/) | Running and maintaining the repo: setup and distribution, the git workflow, the verification guards, layer maintenance. |
| [Decisions](docs/adr/README.md) | The architecture decision records for significant, hard-to-reverse choices, among them [ADR-0012](docs/adr/0012-hypertext-plans.md) on hypertext plans. |

## Setup

> **User install vs Core install — how to switch (read this first).** This system installs into its **own** config root (`~/.claude-agent`, override with `CLAUDE_AGENT_HOME`) and you run it with **`claude-task`** / **`claude-agent`**. Your **personal** `claude` on `~/.claude` is never touched. **That is the switch: bare `claude` = your personal install; `claude-task` / `claude-agent` = the Core system.** Auth is per-root, so you log the Core root in once (see [One-time login](docs/operations/setup.md#one-time-login-auth-is-per-root)). Every install path below — command or conversation — leaves bare `claude` yours and adds the Core entry points alongside it.

**Requirements** — `doctor.sh` **fails** (not just warns) if any is missing: **Claude Code ≥ 2.0.20** (the system is skill/plugin/hook-driven; the Skill tool landed in 2.0.20, so that is the floor), plus **git** and **python3** on `PATH` (needed by the launchers, the `agentctl` engine, and the git workflow). Optional: pytest-xdist (`pip install pytest-xdist`) — the Core test suite runs in parallel when it is present.

**Optional: `gh` (GitHub CLI)** — the transport behind the `github` tracker backend's `tracker_read` / `tracker_comment` / `tracker_publish_plan` / `tracker_plan_marker` verbs (reading ticket context, posting comments, publishing approved plans, fetching posted comments back for plan-sync comparison). `doctor.sh` **warns**, not fails, when it's missing or unauthenticated — install it, then `gh auth login`. See [docs/operations/setup.md](docs/operations/setup.md).

### Fastest path — one command

```bash
git clone git@github.com:sthe0/claude-agent-instructions.git ~/claude-agent-instructions
echo 'source ~/claude-agent-instructions/scripts/claude-launchers.sh' >> ~/.bashrc && source ~/.bashrc
onboard   # setup-symlinks + readiness check + any machine-local onboard.d/*.sh hooks
```

Core already cloned: just `onboard`. On a machine with org-specific workspace storage, a machine-local `onboard.d/` hook mounts storage and wires project configs automatically (see [Multi-project workspaces](docs/operations/setup.md#multi-project-workspaces-optional)). After setup, `claude-task` self-initializes: it probes `onboard.d/` hooks with `--needs-init` and runs `onboard` when initialization is needed (e.g. after a reboot dropped a storage mount).

### Or — let Claude bootstrap itself

Nothing to copy. Open Claude Code anywhere and send it the repo URL:

> Look at https://github.com/sthe0/claude-agent-instructions and initialize yourself per the README.

A stock Claude fetches this README, **checks the Requirements above first**, runs the Setup steps (clone, `setup-symlinks.sh`, `doctor.sh`), and reports when it is green — showing what it will run before changing anything, calling out the user↔Core switch explicitly, and finishing by telling you how to start your first task (below). Works in any language you write in.

<!-- reaper-timer-question -->
Setup also offers the disk-guard timer (a systemd user timer that runs the pressure reaper every minute). When Claude runs setup without a terminal, nothing is installed silently: Claude puts the question "Install the disk-guard timer? [Y/n]" to the user, with installing as the default, and on a yes runs `install-reaper-timer.sh --tmpdir "$TMPDIR"` from the canonical checkout so the units run landed code (or reruns setup with `--reaper-timer=yes`; `--reaper-timer=no` records a decline). The question installs only the timer.
<!-- /reaper-timer-question -->

### Equivalent steps

Prefer a manual run over the bootstrap prompt? Full command sequence (clone, `setup-symlinks.sh`, `doctor.sh`), auth-per-root mechanics, and push-rights notes: [docs/operations/setup.md](docs/operations/setup.md).

### Using this in another organization

Core is org-neutral by default — **internal-only** facilities (a company monorepo, an in-house tracker) attach as **opt-in** plugins, never assumed. Publicly-reachable services stay available (e.g. `yandex-cloud-expert`, since `yandex.cloud` is public). Onboarding in a new org is three commands:

```bash
~/claude-agent-instructions/scripts/setup-symlinks.sh   # symlinks + settings + hooks
~/claude-agent-instructions/scripts/setup-org.sh        # detects the difficulty channel (→ github off-corp), writes per-machine identity
~/claude-agent-instructions/scripts/doctor.sh           # expect all [ OK ]
```

Git itself needs no special setup — Claude uses `git`/`gh` natively. Org-specific runbooks go in each project's `<project>/.claude/`, never in Core. The opt-in surface and what stays vendor-flavored (and why it's harmless) are in [docs/operations/org-portability.md](docs/operations/org-portability.md).

## Getting started — your first task

Once `doctor.sh` shows all `[ OK ]`, start a task the same way every time: open `claude-agent` in the directory you want to work in and describe what you need in plain language (English or Russian — the agent replies in the language you write). You do **not** invoke the engine, pick a skill, or write a plan by hand — a hook arms the coordination engine on your first message and the agent routes the work itself.

```
cd ~/my-project && claude-agent
> Add retry-with-backoff to the HTTP client and cover it with a test.
```

For anything beyond a quick question or a small one-file change, the agent classifies the task as *substantive*, writes a plan, and **stops at the approval gate** — it shows you the plan and changes nothing in your code until you approve. After approval it executes, verifies, and asks you to confirm the task is resolved. Use `/clear` between unrelated tasks.

Mention a ticket key (e.g. `ABC-123`) anywhere in your request and the `tracker-management` skill loads the ticket's context and posts progress back. A ticket task always goes through the plan → approval → execution spine. The full walkthrough of what happens end to end is the task lifecycle in [docs/processes/task-lifecycle.md](docs/processes/task-lifecycle.md).

### Task-entry wrappers (optional)

Instead of `cd`-ing into a working copy by hand, `claude-task` does the whole entry in one step — resolves the issue, makes an isolated working copy, `cd`s into it, and launches `claude`:

```
claude-task ABC-123              # resolve a tracker issue → isolated git worktree + launch
claude-task --new "title"        # create an issue, then enter
claude-task <name>               # named scratch workspace (no tracker)
```

The manual `cd ~/my-project && claude-agent` flow still works — `claude-task` is an optional shortcut. (Bare `claude` is your untouched personal install, **not** the system.) It selects a **workspace** backend (`git` worktree by default; a plugin-supplied mount backend where present) and a **tracker** backend (GitHub Issues by default), auto-detected and overridable; auth variants `claude-<profile>` (e.g. `claude-team`) are the same entry on a machine-local auth profile. Backend/registry detail: [docs/operations/setup.md](docs/operations/setup.md#starting-a-task-with-claude-task) and [docs/operations/org-portability.md](docs/operations/org-portability.md).

`claude-task` / `claude-team` also give the agent the first turn: it reads whatever ticket context and prior plan/branch/comment artifacts already exist and either opens a requirements dialogue or resumes in-flight work without re-asking what's already settled — see [docs/operations/setup.md § The opening dialogue](docs/operations/setup.md#the-opening-dialogue).

## Pointers

- **Skills** — a packaged procedure or role under `skills/`. Flat skills run inline; specializations are spawned per plan step. The full, machine-checked inventory of both kinds lives in [docs/components/skills.md](docs/components/skills.md).
- **Agents** — the specialization roles the manager delegates to, and how each is spawned: [docs/components/agents.md](docs/components/agents.md). No shipped Task-spawned subagents currently; machine-local ones go in `agents-local/`, project-local ones in `<project_cwd>/.claude/agents/`.
- **Git workflow** — pull before editing, commit after a change, push only after explicit confirmation: [docs/operations/git-workflow.md](docs/operations/git-workflow.md).
- **Background debt mandate** — an opt-in, bounded, revocable authority for nightly backlog work that ends in pull requests for you to review: [docs/operations/background-mandate.md](docs/operations/background-mandate.md).

### Not in this repository

| What | Where |
|---|---|
| Project memory & runbooks | `<project_cwd>/.claude/agent-memory/` (project's git) |
| Extra agents | `~/.claude-agent/agents/` (system root) |
| Local scripts | `~/.claude/scripts-local/` (personal — machine-local, never in the system root) |
| Local skills | `~/.claude-agent/skills/` (system root; single-file `skills-local/*.md`, gitignored fallback) |

## License

Licensed under the Apache License, Version 2.0 — see [LICENSE](LICENSE). Copyright 2026 Fedor Solovev. Attribution (the [NOTICE](NOTICE) file) must be preserved in redistributions and derivative works.
