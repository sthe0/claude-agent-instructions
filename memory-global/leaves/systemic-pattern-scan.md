---
name: systemic-pattern-scan
description: "Investigate repeated friction or a structural gap. Keep a one-off consultation proportionate and check scope before changing the system."
review_sources: [CLAUDE.md, scripts/improvement-scan.py]
type: reference
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-12-24
---

# Systemic pattern scan

**Premise.** Your instructions (`CLAUDE.md`, memory, skills, hooks, scripts) **are the plan you work by.** It is a persistent, multi-session plan, but a plan all the same. Therefore `overcome-difficulty` applies to it naturally: when the actual behavior across sessions diverges from what the plan expected, OD's Expected/Actual/Mismatch frame works without any meta-translation.

Use this check for reproducible failures, a missed rule or evidence of repeated cost. A routine consultation does not by itself require a cross-session review or a new leaf.

## When to scan

When the signal warrants investigation, start with the narrowest relevant history.

1. Search relevant experience in the authorized project and global scopes.
2. Compare the mechanism, context and impact. Shared words alone do not establish recurrence.
3. Evidence that can justify a broader review includes
   - A matching mechanism across earlier incidents.
   - Repeated friction in different stages of the current task.
   - The friction is a category your CLAUDE.md / skill / memory **claims to address**, but didn't fire (rule exists, behavior doesn't).
   - The friction is structural — e.g. a section that consistently outgrows its container, an index that loses scanability, a script that mis-classifies new file types.

If the evidence is weak, document the uncertainty in the task response where relevant. Apply the separate normalization and feedback rules in `CLAUDE.md` when they are triggered.

## Running OD against the agent-system

In clients with a `Skill` tool, use the registered skill name. In other clients, follow the applicable procedure directly. Supply the expected behavior and observations, for example

```
Skill(skill="overcome-difficulty", args="
Plan (persistent): agent system = CLAUDE.md + memory + skills + hooks.

Expected: when situation <X> arises, the system should <Y>
  (per <CLAUDE.md § Z> / <leaf A> / <skill B's trigger>).
Actual: across <N> recent experience leaves and the current task,
  situation <X> arose <M> times; <Y> happened <0 / rarely / late>.
Mismatch: rule exists at <location>, but the trigger does not fire /
  the structure does not contain the growth / the dispatch is missing.
")
```

Use the investigation to distinguish a missing mechanism from unclear wording. Either kind of correction may suffice.

| Architectural improvement | Rule patch |
|---|---|
| New memory node (sub-index, dedicated leaf) | Rewording an existing paragraph |
| New trigger-leaf with concrete signals and examples | Adding "remember to do X" |
| New hook / script / verifier | Bolding existing text |
| Structural refactor (2→3 memory levels, new sub-skill, new agent kind) | Adding another copy of the rule in another file |
| New file-naming convention picked up by tooling | Adding "and also Y" to an existing rule |

Compare the smallest effective correction with a structural change. Account for runtime, maintenance, added context and the cost of mistakes.

## Routing the proposal

1. Describe the affected decision, evidence, scope, expected gain and a check for regression.
2. Apply only changes authorized for the current task. For a report-only task provide the finding and proposed remedy.
3. If a separate decision is necessary, ask for that decision. Keep unrelated improvements independent of task acceptance. For an order requiring integration, verify the delivered revision before asking for resolution. In that case landing has already happened by then.
4. On approval, follow the applicable Core editing and verification workflow. On rejection, respect the boundary and any limits on memory writes.

## Historical example

Across the 2026-05-27 session — a past audit + follow-ups — multiple instances of the same shape surfaced:

- a domain-expert subagent existed in `.claude/agents/` but had **0 invocations** in 9 transcripts.
- `overcome-difficulty` was rule-mentioned 3 times in global CLAUDE.md but had **0 invocations** in those same 9 transcripts.
- `fewer-permission-prompts` skill existed but I audited prompts by hand instead.
- A range of skills (a VCS skill, a VCS-review skill, a secrets skill, a code-search skill, a paste-sharing skill, …) were available but I tackled their domains via direct `Bash`.

**Systemic pattern:** *capability exists in the registry → trigger does not fire → user has to point it out*. Repeated across the domain-expert subagent, OD, skill-pool. Not a one-off.

**Architectural improvements** that came out of OD-style analysis:
- **Project-memory trigger leaves** with concrete signals + examples (a domain-expert-subagent trigger leaf, an overcome-difficulty trigger leaf). These are not "another copy of the rule" — they're a *project-local activation surface* the global rule lacked.
- **Skill-first dispatch** (global discipline leaf + project mapping table). New navigation surface, not a louder rule.
- **Allow-list review.** Compare the effective permissions with the intended policy. Correcting a mismatch requires appropriate authorization.
- **Memory hierarchy with sub-indexes** (this leaf's neighbor). Structural refactor from physical-3-level / navigational-2-level to coherent 3-level.

The examples suggest possible changes. Check the actual failure and user scope before selecting one.

## Anti-patterns

- **Adding another copy of the existing rule.** Check whether the intended reader gets the rule when it matters. Extra copies can drift.
- **Assuming that an index is loaded.** Confirm the client's actual lookup behavior before relying on a sub-index to surface advice.
- **Equating a repeated phrase with a systemic problem.** Verify the underlying cause before proposing a permanent rule.
- **Offloading the diagnosis.** Use available evidence to present an actionable recommendation.
- **Silently extending the scope.** Authorization to report a problem does not imply authorization to edit the system.

## See also

- [Core instructions](../../CLAUDE.md) on task resolution, normalization and feedback.

- `~/.claude-agent/skills/overcome-difficulty/SKILL.md` — the analysis tool (applies naturally to agent-system-as-plan).
- `~/.claude-agent/skills/self-improvement/SKILL.md` — the writer of the architectural change.
- [memory-hierarchy.md](memory-hierarchy.md) — sister leaf produced by the same kind of analysis; demonstrates the "architectural, not patch" distinction.
- [[improvement-scan]] — the `telemetry` producer of `scripts/improvement-scan.py` mechanizes this leaf's manual cross-session friction scan (§ When to scan's recurrence check across experience leaves): it reads session ledgers directly, on its own resume cursor, and reports candidates for a live session to ground and route through this same OD/architectural-vs-patch discipline — it does not replace this leaf's judgment calls, only the collection pass that used to be done by hand.
