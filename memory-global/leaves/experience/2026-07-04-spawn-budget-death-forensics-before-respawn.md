---
name: 2026-07-04-spawn-budget-death-forensics-before-respawn
guidance: "When a child hits its spending cap, inspect its partial output, commits and remaining work before retrying. Distinguish the tier label from the real limit."
review_sources: [config.md, scripts/spawn-specialist.py]
# The description records the original incident. Use guidance for current action.
description: "A claude -p specialist that dies at --max-budget-usd returns MALFORMED/no marker and the engine routes to BLOCKED — but the work on disk (or in the transcript) is often complete or mostly complete. 5 occurrences across two tasks (planner: artifact fully complete, zero respawn; stage-1 developer: ~70% done + red contract tests; a second developer nearly at budget but finished; plus a capture-plan planner whose full TOML was on disk, and a thinker plan-REVIEW whose verdict+findings were complete in the transcript despite MALFORMED): forensic inspection (target artifact on disk, git status/diff, spawn transcript jsonl) before respawning saved a full budget each time. For a review/analysis spawn that writes no file, the deliverable lives in the transcript text — extract it, don't respawn. Partial work → continuation brief (done-work-is-correct-keep-it + exact remaining contract as red tests) respawned on a cheaper model finishes for a fraction of the original budget."
type: reference
schema: difficulty/v1
generality: 0
resolution_confirmed_by_user: "user"
refs: [memory-global/leaves/experience/2026-07-02-dead-spawn-scope-file-blocks-next-writer.md, memory-global/leaves/experience/2026-06-24-developer-marker-not-on-line-1-false-block.md]
plan_file: /home/the0/.claude-agent/plans/fix-scope-hook-lineage-and-replan-gaps-v1.toml
created: 2026-07-04
last_modified: 2026-12-24
last_verified: 2026-08-11
generalized_into: [a-two-valued-judge-absorbs-could-not-look]
---

# Budget exhaustion

## Current guidance

A tier describes expected size. Check the actual process cap and observed exit before attributing a missing response to budget exhaustion. Reuse any verified output. Historical tier amounts describe earlier runs.

The dated cases below record earlier behavior and recovery attempts.

## Difficulty
Desired: a budget-dead spawn's completed/partial work is recognized and reused. Actual: MALFORMED/no-marker + BLOCKED node reads as 'stage failed', inviting a from-scratch respawn that redoes done work and doubles cost — or worse, a 'fix' of code that was already correct. The same marker-less return is also produced by a judge-call **abort** ('Connection closed mid-response'), which raises the sharper question of whether the judge **ledger** can hold a false verdict for a call that never completed — worked as its own context below (2026-08-10).

## Order & criterion
1) On budget death, DO NOT respawn yet. Inspect: (a) the stage's target artifact on disk (plan file, commit, edited sources), (b) git status/diff in the work tree, (c) the spawn transcript ~/.claude-agent/projects/<spawn-cwd-hash>/<sid>.jsonl tail. 2) Classify: COMPLETE → verify yourself, unblock, record-result passed (no respawn); PARTIAL → write a continuation brief: list done work as keep-as-is, state the exact remaining contract (ideally the red tests the dead spawn already wrote), respawn a cheaper model (sonnet, medium). 3) Judge completeness against the real artifact schema (e.g. TOML [[final_check]] is top-level, not under meta — a wrong probe mis-reads a complete plan as truncated).

**Acceptance check:** Stage verify_command green without a second full-budget spawn; continuation spawn cost well under the original tier.

## Contexts

### 2026-07-04 — initial
- Where it arose: claude-agent-instructions, task fix-scope-hook-lineage-and-replan-gaps (agentctl-driven, dispatch-spawned planner+developers); 2 more occurrences in the preceding fix-agentctl-core-defects task
- Working plan: 4-stage TOML plan fix-scope-hook-lineage-and-replan-gaps-v1: (1) lineage-aware scope hook, (2) no_change replan refresh+snapshot backfill, (3) issue #16 content-hash review binding, (4) verify+smoke+gated landing. All landed as f47aaa3/f3b52af/00e8823 on origin/main.

### 2026-07-05 — capture-absorb-program-durably (2 more occurrences, incl. a review-verdict variant)
- Where it arose: capture-absorb-program-durably task (agentctl-driven). (a) The **planner** for the capture plan died at the $3 medium cap (MALFORMED) but had written the COMPLETE 5-stage TOML to disk — used the artifact directly (only fix: two single-`"`→`"""` multiline-string typos), zero respawn. (b) The **thinker plan-review** died at the $1 small cap (MALFORMED) but had already emitted `PLAN-REVIEW: REVISE` + two well-formed blocking findings as the last text blocks in its transcript — extracted the verdict from `~/.claude-agent/projects/<hash>/<sid>.jsonl` (assistant text blocks) and recorded it, no respawn.
- New generalization: the pattern isn't limited to file-producing spawns. A **review/analysis** spawn's deliverable is its transcript text; budget-death truncates the *return-marker step*, not the reasoning already written. Parse the transcript's assistant text blocks before concluding "no verdict". The subsequent (cheaper, sonnet) re-review of the revised plan finished cleanly under budget — the continuation-on-cheaper-model half of the pattern held for a review too.


### 2026-07-16 — transport-layer disconnect (API 'Connection closed mid-response')
- Where it arose: agentctl dispatch of a stage-2 developer; the spawn made all edits then the streaming API connection dropped before the marker line → MALFORMED → BLOCKED
- Working plan: onboarding-entrypoint-guard stage 2


### 2026-07-20 — QPROV stage-9 e2e: an oversized ~8-subtask stage exhausts even budget-large ($8)
- Where it arose: question-provenance plan, stage 9 (end-to-end wiring of the premise plugin). The dispatched developer died on error_max_budget_usd at the $8 large tier — not a small/medium cap but the largest — because the stage bundled ~8 sub-tasks (cli wiring + plugin registration + verify-agentctl REQUIRED_PLUGINS + two render paths + hook + three test files). git status/diff showed the on-disk work near-complete: code written, most tests green, only a 2-line residual and a 6-call render-mutation sweep left, plus the report marker never emitted.
- Working plan: 1. On BLOCKED-after-budget-death, inspect BEFORE respawn (git status/diff on the stage's declared files + the spawn transcript jsonl) — same forensic reflex as the 5 prior occurrences. 2. Confirm the deliverable is near-complete on disk. 3. Finish the 2-line residual and the 6-mutation sweep in-thread (manager), zero respawn — a full $8 budget saved. 4. Re-verify independently (pytest green) and record-result --status passed. Criterion: stage e2e tests green + verify-agentctl lists the plugin.

### 2026-07-21 — Core backlog 43/44/45 — three dispatch developers all died at the commit step (budget + live #44 hook denial, compounded)
- Where it arose: agentctl-driven Core task implement-backlog-43-44-45; three spawn:developer stages, one shared worktree, delivered as one PR
- Working plan: Verify each dead spawn's work independently (git status/diff in worktree + run the stage's contract tests) BEFORE any respawn; complete any gap myself; commit in the worktree; agentctl unblock --session <id>; record-result --status passed. Applied 3x, zero respawn.

### 2026-08-10 — JUDGE-CALL ABORT, verdict V4, and the remainder the ledger cannot yet position
- Where it arose: task `judge-import-blindness-and-norm-debt`, Stage 3's investigation into whether an aborted judge call could leave a false verdict in `judge_ledger`. Full finding: [/home/the0/.local/state/claude-judge-budget/connection-closed-finding.md](/home/the0/.local/state/claude-judge-budget/connection-closed-finding.md) — **machine-local and outside any repository** (this host only, hand-authored in Russian, so committing it would need a language exception); the load-bearing numbers are carried in this block so the record stands without it. The norm debt closed here was opened by [[2026-08-05-deferring-ask-gate-and-the-binding-timeout-layer]], whose own largest finding — a fail-open judge has no way to report its own non-execution — is the ledger-side twin of the verdict below. It lands **here** rather than there because the manifestation is a marker-less child return, which is this leaf's subject; a reader arriving from the judge-timeout side should follow the pointer that leaf now carries.
- **Stage 3's verdict, carried verbatim: V4 — "the observation object lies outside this ledger."** The judge ledger records what `_classify` (declaration in `scripts/agentctl/advisor.py`, around line 368) decided from a completed `runner(...)` result; a connection abort that never produces a result for `_classify` to classify has, by construction, nothing to record — the ledger's absence of a `malformed` row is not evidence the abort didn't happen, it is evidence the abort happened somewhere the ledger was never wired to see.
- **The remainder — the enumeration of connection-abort manifestation paths grew from four to six during Stage 3's review, and two of the six are NOT resolved by this verdict.** The first four are covered by V4 as stated. The two new paths are explicitly named here as **NOT excluded but UNPOSITIONABLE** — each is a genuine abort-adjacent defect this task surfaced, but neither has a home in this ledger's own model of what it observes, and each awaits a separate future difficulty rather than being closed here:
  1. **The return-marker extractor in `scripts/lib/marker_extract.py`** (around line 216) launches `claude -p` for return-marker extraction as a bare `run([...])` call with no `judge_ledger` wrapping at all — an abort on THIS call leaves no trace in any ledger, not even the fail-open kind `_classify` produces, because nothing here calls `_classify`.
  2. **An abort arriving AFTER the first response line is indistinguishable from an honest verdict**, because `_classify` (advisor.py:397-401) parses only `lines[0]` of the collected stdout — a connection that stays open long enough to emit one well-formed `YES`/`NO` line and then drops produces the exact same `(verdict, reason, malformed=False, timed_out)` tuple as a judge that ran to completion and meant it. **The load-bearing premise, which must travel with the claim:** `_classify` returns early on `if result.returncode != 0` (advisor.py:392-393), *before* the `lines[0]` parse, so path 2 exists only because the aborted client exits **rc=0** with truncated stdout. That premise was established by reading the client bundle's stream-abort path — on an abort with output already emitted it keeps the emitted content blocks, appends a synthesized error text after them, and exits through the normal generator path — not by staging a live abort; it is a code-read claim, and it is load-bearing. A reader who checks `_classify` alone will otherwise conclude the non-zero branch already closes this path.
- **The claim this block must not reproduce.** Stage 3's investigation initially framed "zero `malformed` rows in the ledger" as evidence "no aborts occurred inside the judge" — that claim is refuted and must not recur: zero `malformed` only negates aborts that happen BEFORE the first meaningful token reaches `_classify`'s parser (the `not lines` branch, advisor.py:395-396); it says nothing about an abort after that point (path 2 above) and nothing about a call `_classify` never sees at all (path 1 above).

## Common core & variations

> Historical analysis. Use the current guidance above for new work.
**Common:** A marker-less spawn return (MALFORMED→BLOCKED) does NOT mean the work failed; the deliverable is often complete on disk. Forensically verify (git status/diff + the stage verify_command) BEFORE re-spawning.

**Variations:** New sub-cause: not budget-death and not marker-not-on-line-1, but a genuine mid-response API transport disconnect AFTER all edits flushed. Same recovery: verified the 3 edits on disk + regression proof, unblocked, recorded passed WITHOUT re-dispatch (a re-spawn would redo correct edits and risk divergence).

## Cost
3 spawns attributed ~$7.9 total; forensics avoided ~2 full respawns (~$6 saved); continuation developer (sonnet/medium) finished stage 1 well under budget. 2026-07-05: planner ($3) + thinker-review ($1) both budget-dead — forensics reused both (plan TOML from disk; REVISE verdict from transcript), avoiding ~$4 of respawns; the 5 capture-stage developers then ran $0.60–$1.95 each (all under budget).

## Self-critique of the agent system
First forensic probe misjudged the planner artifact as incomplete (checked meta.final_check instead of top-level [[final_check]]) — verify the artifact schema before judging completeness. Smoke simulated lineage env rather than end-to-end propagation (thinker N2), compensated by direct code verification of CLAUDE_CODE_SESSION_ID.
