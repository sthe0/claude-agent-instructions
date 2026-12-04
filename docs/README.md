# Documentation

The full documentation for this agent system, organized **general → specific**. The top-level [project README](../README.md) is the minimal entry point — what the system is, the core mental model, and how to start; this tree is everything below that. Read the sections top-to-bottom for a guided path, or jump to the one you need.

## Concepts — the four foundational ideas

The whole system rests on these. Everything else exists to serve one of them.

- [Difficulty](concepts/difficulty.md) — the foundational object: a divergence between a desired and an actual state; the agent's universal job is to remove it.
- [Task](concepts/task.md) — the form every action takes; classified by weight, with routing following from the class.
- [Universal manager-actor](concepts/manager-actor.md) — the single executor; one disciplined actor that resolves small tasks itself and coordinates specialists for large ones.
- [Memory model](concepts/memory-model.md) — the means of accumulating experience in overcoming difficulties; the three scopes and how to pick one.

## Architecture — how the system is built

How the layers compose, the coordination engine and its state machine, and the consensus architecture for distributing instructions across developers.

- [The seven-layer model](architecture/layers.md) — the seven layers (substrate → distribution) and how each constrains the one below it.
- [The coordination engine and its state machine](architecture/coordination-engine.md) — `agentctl`, the spine it drives, and the two non-skippable gates.
- [The consensus architecture](architecture/consensus-architecture.md) — the canonical narrative of distributing one evolving Core across a team.
- [Instruction layering](architecture/instruction-layering.md) — the applicable Core < Team < Personal precedence + replace-vs-merge contract.
- [Personal layer](architecture/personal-layer.md) — the highest-precedence, machine-local layer's scope and authority.
- [Core-difficulty mass threshold](architecture/core-difficulty-calibration.md) — calibration of the flagging threshold for the difficulty-accumulation channel.

## Processes — how a task moves through the system

The task lifecycle and the sub-processes it invokes: planning, difficulty/replan, self-improvement, resolution, partition.

- [The task lifecycle](processes/task-lifecycle.md) — end to end: weight classification → routing → the coordination spine → resolution.
- [Planning](processes/planning.md) — when a plan is required, the planner specialist, the activity ontology a plan must cover, and the approval gate.
- [Difficulty and replan](processes/difficulty-and-replan.md) — what happens when a stage diverges: declare → investigate → critique, then revise the plan.
- [Self-improvement](processes/self-improvement.md) — how a user's correction of agent behaviour becomes a durable instruction or memory change.
- [Resolution and experience](processes/resolution-and-experience.md) — closing a task: the resolution gate, criterion types, and recording experience.
- [Partition](processes/partition.md) — cutting an approved plan into independently-shippable units via markers M1–M4.

## Components — the parts and where they live

The skills, agents, hooks, scripts, memory scopes, settings, and the Cursor mirror.

- [Skills](components/skills.md) — the machine-checked inventory of flat skills (inline) and specializations (spawned).
- [Agents and the spawn model](components/agents.md) — the specialization roles the manager delegates to, and how each is spawned.
- [Hooks](components/hooks.md) — the harness-run scripts that enforce the non-skippable gates and fire the reminders, including the memory-retrieval hook that nominates relevant memory leaves for each prompt.
- [Scripts](components/scripts.md) — the coordination engine, the verification guards, the setup wiring, and the experience tooling.
- [Memory scopes](components/memory-scopes.md) — the three scopes (personal / global / project) and the shared leaf-and-index shape.
- [Settings and permissions](components/settings-and-permissions.md) — the layered settings.json, the permissions CLI, and the action taxonomy.
- [Plan dashboard](components/plan-dashboard.md) — the read-only view of live agentctl tasks: liveness, stage progress, and per-phase time and cost.
- [The Cursor mirror](components/cursor-mirror.md) — the thin Cursor rule and its sync discipline.
- [Skills (symlinks)](components/skills-symlinks.md) — how the runtime `~/.claude-agent/skills/` symlink tree is laid out.

## Operations — running and maintaining the repo

Setup and distribution, the git workflow, the verification-guard suite, and layer maintenance.

- [Setup and distribution](operations/setup.md) — wiring the repo onto a machine: the symlink setup, the per-machine settings merge, and how the root and project trees compose.
- [Using Core in another organization](operations/org-portability.md) — the org-portable profile: the internal-identifier test, the ten seams through which a higher layer attaches org-specific facilities (including the landed-check provider seam for non-git deliveries), the three-command onboarding via `setup-org.sh`, the org-agnostic term-neutrality ruleset mechanism (pre-write advisory, commit-message and difficulty-record hard gates), and the honest scope of the "org-neutral" claim.
- [Reapers: stale-residue cleanup](operations/reapers.md) — the one runner that owns throttle, ownership, keep-wins arbitration, the removal log and error isolation, the reaper contract (`NAME` / `scan` / `remove`), the three registration layers (Core built-ins, a machine-local plugin dir, a project's `.claude/reapers/`), the `git-worktrees` reaper, and the dry-run / force-run / only modes.
- [The git workflow](operations/git-workflow.md) — the instruction-repo git discipline: pull before editing, commit after a change, push only after explicit confirmation.
- [Reboot recovery](operations/reboot-recovery.md) — `claude-recover`: a per-minute snapshot of live `claude` sessions and mounts, and a one-command (or boot-time) restore of mounts, free disk space and resumed sessions after a VM reboot.
- [The background debt mandate](operations/background-mandate.md) — a standing, bounded, revocable authority for nightly backlog work: grant / status / stop, what one cycle does, who may label an issue eligible (a delivered digest and a veto window), the notifier plugin seam, the dry run and the timer installer.
- [Verification guards](operations/guards.md) — the verify / lint suite that keeps the repo internally consistent, and how the pre-commit and standalone checks compose.
- [The crutch registry](operations/crutch-registry.md) — mechanically enumerating regex-crutches and prose-crutches, classifying them into a checked-in registry, and re-checking on every run so a fixed instance cannot silently regress.
- [Maintaining a layer over a moving Core](operations/layer-maintenance.md) — the rebase and rerere recipe for keeping a Team or Personal layer current as Core evolves.
- [Difficulty-channel onboarding](operations/difficulty-channel-onboarding.md) — configuring the Core-difficulty filing channel on a new machine (credentials, channel selection, the file-difficulty.py CLI, and the author-side digest).
- [Cross-session filesystem-scope isolation](operations/cross-session-scope-isolation.md) — the deterministic session-scope registry + conflict detector + PreToolUse hook that denies/warns when two live sessions overlap the same working tree/mount; isolate, not serialize.
- [Plan review: routes, severity, round budget](../scripts/agentctl/README.md#topological-review--the-review-route-of-a-spawn-route-plan) — how a plan is reviewed (pairwise on a SPAWN route, whole-plan otherwise), the `blocking:`/`note:` concern severity, the reviewer memory, and the task-level `review_rounds` counter that fires the round release.
- [Planning-convergence contradictions ledger](operations/planning-convergence-contradictions.toml) — the eight doc-versus-mechanism contradictions found in the plan-review engine, each closed by a literal in a repo file or tracked by an issue.
- [Pre-land full-suite gate](operations/pre-land-full-suite-gate.md) — the full test suite run on a committed candidate before it lands on `main`: a failure the remote tip does not already have refuses the landing; the record, the exemption for memory and docs, the waiver and what the gate does not cover.
- [Running the OpenCode host](operations/opencode-host.md) — installing the OpenCode host, launching a session on it, spawning specialists under it, takeover between hosts and what the gates do not cover.
- [OpenCode provider and credentials](operations/opencode-credentials.md) — the per-machine settings, where the API key may live and what a launch refuses.
- [The OpenCode probe suite and version pin](operations/opencode-probe.md) — measuring the pinned OpenCode version, the phases and cases, and the upgrade procedure.
- [OpenCode hook parity](operations/opencode-parity.md) — the checked table of which OpenCode mechanism carries each wired hook, and the strict rules.
- [Comparing coordination hosts](operations/host-comparison.md) — `agent-report.py host-comparison`: task figures per host, the `mixed` group and how cost stays unknown rather than zero.
- [What is open on the OpenCode host](operations/opencode-defects.md) — `agent-report.py opencode-defects`: open difficulty records, parity exemptions and refused calls in one list.
- [Pre-land instruction smoke test](operations/pre-land-instruction-smoke-test.md) — loading a committed candidate revision into a throw-away sandbox, running its own static checks plus a tool-less live session, and what that does and does not catch; plus the landing gate that makes `land-branch.py` and the pre-push hook require an admitted smoke record before an instruction-surface change reaches `main`.

## Decisions — architecture decision records

The [ADR index](adr/README.md) records the significant, hard-to-reverse design decisions. [ADR-0007](adr/0007-stage-norm.md) records `StageNorm`, the stage-norm object behind review scope, PASSED-stage carry-forward and typed edge delivery (operational summary: [agentctl README § StageNorm](../scripts/agentctl/README.md#stagenorm--the-stages-norm-and-its-three-identities)). [ADR-0009](adr/0009-specialist-as-manager.md) records how a parent stage's norm reaches a spawned specialist as its order (`0009-specialist-as-manager.md`: handoff record, loop refusal, grant narrowing). [ADR-0010](adr/0010-child-contour.md) records the child's own contour inside that norm (`0010-child-contour.md`: `parent_norm` self-approval, norm-mismatch escalation, the linked child's state gate and `agentctl-own.py`). [ADR-0011](adr/0011-parent-accounting.md) records the parent-side accounting of that child (`0011-parent-accounting.md`: subtree spend by `spawner_session`, child-run wall-clock, the typed escalation link and `adopt-escalation`).
