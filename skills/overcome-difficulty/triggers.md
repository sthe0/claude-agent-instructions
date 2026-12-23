## What counts as a difficulty

A **difficulty** is a divergence between reality and the plan. Two forms qualify (the engine-routed effort divergence aside):

1. **Result mismatch (canonical):** the actual result of a step does not match the result image the plan declared for that step.
2. **Verification gap:** you cannot perform that check at all — no observable, no signal, no measurement, no way to compare actual against expected. Inability to analyze conformance is itself a difficulty.

Surface signals (verification failed, blocker, repeated error, surprising output, plan mismatch, two or more process corrections in a row, long shell loops without progress, "I don't even know how to tell if this worked", **same root-cause narrative repeated across investigation iterations without new evidence**, **retrying an external workflow / VCS / mount / CLI after failure without a fresh declaration**, **first external job failure in an orchestrated pipeline** — child WI `failure`/`cancel`, CI launch red, unexpected block status) are all manifestations of one of these two underlying forms.

**Review-budget exhaustion is a difficulty too.** When the plan-review round budget is spent, the engine's release message names the **reflection exit** first: run this skill on why the review loop did not converge (declare, investigate, critique with `differences_to_remove`, a real normalization), then act on it. The fresh pass comes second; an agent-authored override comes last and is admitted only with that complete, fresh difficulty record.

**The plan can be the task plan or the agent system itself.** Instructions (`CLAUDE.md`, memory, skills, hooks) are the persistent multi-session plan you work by; the same Expected/Actual/Mismatch frame applies when behavior across sessions diverges from what the instructions intended. See `memory-global/leaves/systemic-pattern-scan.md` for the resolution-time entry point that surfaces these.

When that plan is the **agent system** and the fault is `normative` (a norm — instruction / gate / habit — is what failed), the specialization that owns this cycle is **`self-improvement`**: its two beats map onto declaration → investigation → critique → normalization, closing with a re-norming edit to the instructions. This skill is the general case it specializes.

## Proactive self-diagnosis (standing obligation)

Invoking this skill is not gated on a user-visible failure. Material = the norm itself (see `plan-activity-ontology.md`): the agent's own memory and instructions are a plan, so a mechanically-decidable divergence in them — an oversized memory index, a dangling memory pointer, an instruction file near its ceiling — is already a Declaration waiting to be read, not something to wait for the user to notice. `scripts/self-diagnose.py` determinizes exactly that decidable half; `hook-session-due.py` runs it once per session (throttled, fail-open) and prints any worklist. A non-empty worklist is worked through the same declare → investigate → critique cycle as any other difficulty, with the resulting re-norming edit authored through `self-improvement`.

## What this skill does

You are invoking this skill because either of the above happened. There are three phases — **declaration**, **investigation**, **critique** — each ending in a concrete replanning task you (the root coordinator) then apply, resuming the original user task on the corrected plan.

**The engine owns the sequencing; this skill owns the cognition.** When `agentctl` is driving the session, a failed stage (`record-result --status failed`) routes to the `DIAGNOSING` node and the engine enforces the order and that each phase recorded its artifact: `declare` → `investigate` → `critique`, with `replan` machine-blocked until all three are present (`gates.difficulty_blockers`). So you do not police the ordering yourself — the engine does. What this skill supplies is the *content* of each phase: what the divergence actually is, the ≥2 competing hypotheses, the functional-ground critique, and the recursive escape when the thread won't converge. Each phase below names the command that records its artifact; if the engine is not driving this session, produce the same three artifacts in-thread.
