## Escape to a fresh context (recursive)

Use this when working through declaration → investigation → critique in the current thread is **not converging**: the same difficulty keeps re-appearing in different costumes, plan-rework iterations chase their tail, you can feel the parent thread is anchored on a wrong frame, or accumulated context noise is more burden than help.

Mechanism: spawn a **fresh manager** through `scripts/spawn-specialist.py --kind manager` — the **empty specialization**: a depth n+1 manager with no role `SKILL.md` and no appended marker protocol. That keeps the full Claude Code built-in system prompt, the same `CLAUDE.md`, the same memory, the same skills, the same subagent infrastructure; only the conversation history is empty. The wrapper also supplies the depth cap, budget ceiling and telemetry that a hand-written `claude -p` would lack.

The escape is **always the empty specialization**, never a role-preloaded process — even when the difficulty arose inside a specialist (e.g. inside a spawned developer process). The whole point of the escape is a fresh perspective without anchors. If the fresh manager determines it needs a specific specialist to resolve the sub-difficulty, it will spawn one itself via the standard spawn template (per its own freshly-built plan).

Each spawn can itself spawn another (overcome-difficulty escape can recurse) up to the depth cap defined below.

### Invocation

Before spawning, verify the would-be `AGENT_RECURSION_DEPTH` does not exceed `max-recursion-depth` (see `~/.claude-agent/config.md`) — if it would, follow the hard depth cap below and do not spawn. Choose the budget tier per `~/.claude-agent/config.md` — `budget-medium-usd` is the default for overcome-difficulty escapes; `budget-large-usd` only when the difficulty likely needs deep exploration. The `spawn-specialist.py --kind manager` recipe (with the self-contained escape brief) and how it works: [policy.md](policy.md) § Invocation.

### Reading the result

The child returns one marker on stdout: **`RESOLVED:`** (apply + continue), **`INVESTIGATION:`** (incorporate findings; retry inline / escalate / accept partial), **`LOOP_DETECTED:`** (stop, summarize, ask the user — do not re-spawn on the same difficulty), **`PERMISSION-REQUEST:`** (the child needs an action outside its grants; route as for any specialist); a budget-cap exit without a marker is treated as `INVESTIGATION:`. Detail: [policy.md](policy.md) § Reading the result.

### Safeguards

- **Hard depth cap.** Before spawning, check `$AGENT_RECURSION_DEPTH`. If the spawn would push it **above** `max-recursion-depth` (see `~/.claude-agent/config.md`), **do not spawn**. Instead: stop, summarize the chain for the user (original task, where the recursion is now, what the next spawn would have done), ask whether to continue manually, restart with a clean approach, or accept a partial result. This cap is shared with the global one in `~/.claude-agent/config.md`.
- Per-level budget, visible depth, loop sensitivity at depth ≥ `loop-sensitivity-depth`, persisted transcripts: [policy.md](policy.md) § Safeguards.

### When NOT to escalate

- One more inline retry would obviously succeed (transient error, missed flag).
- The difficulty is a simple lookup — `grep`, `git log`, `ls` — no need for a fresh context.
- Asking the user a clarifying question would be cheaper than recursion.
- You are at the cap (`AGENT_RECURSION_DEPTH` equals `max-recursion-depth`) — escalate to the user instead.
- A previous level returned `LOOP_DETECTED:` — escalate to the user, do not re-spawn on the same difficulty.

Inline overcome-difficulty (the phases above) is the default. Spawn only when the current thread genuinely won't converge.

### Cursor (use spawn-cursor-escape.py)

In **Cursor**, do **not** invoke the `claude` CLI for recursive escape (global hard gate) — use `~/claude-agent-instructions/scripts/spawn-cursor-escape.py` after **two** full inline cycles without convergence. The wrapper invocation, flags, and result handling: [policy.md](policy.md) § Cursor (use spawn-cursor-escape.py).
