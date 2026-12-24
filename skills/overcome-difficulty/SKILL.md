---
name: overcome-difficulty
description: TRIGGER when the actual result of the plan or one of its stages diverges from the expected result — verification failed, blocker, repeated error, surprising output, plan mismatch, two or more process corrections in a row, long shell loops without progress, same root-cause narrative repeated without new evidence, or the first failure in an external orchestrated job (an orchestrator work item, a CI launch, a scheduler run) before chaotic retries. Work through declaration → investigation → critique to localize the moment of divergence and derive a concrete replanning task that the root coordinator then applies to fix the plan. SKIP when work is progressing as expected, or a one-off retry will obviously succeed without further analysis.
---

# Overcome difficulty

Start at the first missing record. Follow the linked requirements for that action and open its file when details are missing or the revision changed. Resolve sibling files under the loaded skill directory (normally `~/.claude-agent/skills/overcome-difficulty/`). After compaction use the existing record. Avoid rereading completed phases or reopening the same diagnosis.

## What counts as a difficulty

A mismatch, a check you cannot perform, an engine-routed effort divergence, a failed external job or exhausted review budget calls for diagnosis before another attempt. Repeated explanations without evidence also qualify. See [signals and routing](triggers.md). For exhausted reviews reflect and normalize first, then seek a fresh pass. A permitted override is the last resort.

## Proactive self-diagnosis (standing obligation)

Work through a nonempty self-diagnosis list too. A failing instruction, gate or habit in the agent system routes to `self-improvement`. In `DIAGNOSING`, record phases in engine order. Without the engine produce the same artifacts in-thread.

## 1. Declaration

State the global expected result, actual result and mismatch in the conversation. Defer attribution. Record [declaration](declare.md) with `agentctl declare --session <id> --expected … --actual … --mismatch …`.

## 2. Investigation

Use the [investigation checklist](investigate.md) to isolate the first divergence. Compare process, means, intermediate results, baseline, topology, code changes and relevant prior attempts. Test at least two competing hypotheses with confirming and falsifying observations. Check whether the plan itself failed. Record `agentctl investigate --session <id> --localized-expectation … --localized-actual …`.

## 3. Critique

Apply [critique and cause routing](critique.md) before `agentctl critique … --cause-category … --machinery-induced true|false --mechanism … --functional-place …`. Separate invariants to preserve from differences to remove. Record functional ground, cause category, machinery involvement, mechanism, functional place and explicit failure address. Normative failures require norm targets and file edits must have corresponding `renorms` stages. Name the affected stages, new checks, methods, resources and executors. End with “Replanning task for the root: …”.

## 4. Normalization — re-norming the reproducible factor

Review prior factors and use the [normalization rules](normalize.md). Record reproducible causes with `agentctl normalize`. When the underlying coupling repeats, present its structural removal alongside another patch. Only genuine one-offs without norm targets allow a reasoned waiver. Close refuted leaves.

## Handoff back to the root

Follow [handoff and nested record handling](handoff.md). For a new difficulty inside an open one, use `difficulty-open` and `difficulty-close`. Never overwrite the parent. Respect the shared depth cap. Before review, pass `check-coverage` and run `plan-review-delta --session <id> --plan <path> --brief` once for the batch. Require thinker review where owed, bound to the reviewer's own digest of the corrected plan. Cover changed stages and dependencies, with whole-plan coverage for meta or order changes. Follow `replan` and any required reapproval. Resume the original task and verify.

## Escape to a fresh context (recursive)

Work inline by default. Before any escape consult [eligibility, budget and results](escape.md) and [policy](policy.md). Use only a fresh manager through the wrapper for genuine nonconvergence. Prefer a simple check or clarification when sufficient. At the depth cap or `LOOP_DETECTED:`, stop and ask the user. In Cursor use only `spawn-cursor-escape.py` after two full unsuccessful inline cycles. Never invoke the Claude CLI there.
