---
name: coordinator-pitfalls
description: "Check for scope drift, missing evidence, repeated questions and premature completion. Start with the decision currently blocking progress."
review_sources: [CLAUDE.md, scripts/spawn-specialist.py, scripts/agentctl/cli_final.py, scripts/proc_tree.py]
type: reference
created: 2026-05-22
last_modified: 2026-12-24
last_verified: 2026-09-27
---

# Typical coordinator pitfalls

Use the [Core instructions](../../CLAUDE.md) for the active workflow. Check the client's tools and the user's requested outcome first. A historical workaround may rely on a different setup.

## Scope and authority

| Signal | What to check |
|---|---|
| A ticket link, an empty description or an ambiguous artifact name | Read the available order, surrounding conversation, project rules and current status. Identify the intended repository, reader and result. Clarify only the material uncertainty that remains. |
| A previous task appears unfinished | Check the live task, assigned branch, existing artifacts and acceptance evidence before repeating any work. |
| The user approved a list of findings | Track which actions were requested. Apply any separate plan approval and publication requirements. An audit alone ends with its report. |
| A small implementation step changes architecture, a public contract, risk or the destination | Re-evaluate the class and approval boundary. Surface the consequence before acting. A choice inside the agreed scope can usually proceed. |
| A root coordinator is about to delegate or edit | Check the task class, phase, client restrictions, stage executor and grants. Use an inline role where permitted. See [[delegatable-work-patterns]]. |
| A process correction arrives | Separate clarification of the requested result from feedback on the agent's behavior. Apply the relevant feedback workflow and respect limits on edits. |
| The answer requires a decision | Present all material options or explain omissions. Use the supported confirmation mechanism. Preserve answers already given for the same decision. |
| A command or MCP tool looks read-only | Check the contract, actual arguments, affected resource and data recipient. A name, search prefix or dry-run flag alone cannot establish safety. See [[acting-without-asking]]. |
| One access path failed | Check supported alternatives within the same authority. Diagnose authorization, configuration and availability separately. Ask only for the remaining capability and never expand permissions on your own. |

## Execution

| Signal | What to check |
|---|---|
| A domain term or a required field is unclear | Find the source or identify the missing decision. Avoid silently inventing or dropping fields. Keep project facts in their authorized scope. |
| An existing pattern uses a heuristic | Confirm which parts are mechanically decidable. A ranking can suggest candidates. Check their meaning and suitability separately. |
| A path appears to be in the project | Inspect symlinks, repository ownership, ignore rules and the intended audience. Isolate Core edits in a worktree. Preserve unrelated work. |
| A tool rewrites a file or a concurrent edit appears | Re-read before dependent actions. Locate the generator or authoritative source. Check that the result survives regeneration. |
| A child may be working in the wrong directory | Match the wrapper's session, transcript and working directory. Verify the authorized scope and the actual writes. The newest transcript can belong to a different task. See [[spawning-specialists]]. |
| Work stopped or passed to a new executor | Check both uncommitted changes and commit history. Verify the dependency, previous worktree and actual handoff before repeating work. |
| A long operation is still running | Follow [[long-job-monitoring]]. Capture the operation identity, preserve the exit status and check its output. An early return can leave an external operation running. |
| A single stage fails | Reproduce at the narrowest useful scope. Compare the order of events, parent actions and cancellation with a known-good run. Retain the required final integration checks. |

## Diagnosis and evidence

| Signal | What to check |
|---|---|
| A requirement seems impossible | Check source freshness, runtime configuration and the relevant client's capabilities. See [[doubt-own-snapshot]]. Report the exact unmet condition before proposing a substitute. |
| The same explanation repeats without new evidence | Restate the expected and observed results. Seek evidence that distinguishes competing explanations, including a transient delay. See [[reasoning-and-task-solving]]. |
| All design options use one mechanism | Start from the user's goal. Vary independent choices and compare the resulting options against the same criteria. |
| A proposed threshold or retry count lacks evidence | Check the configured limit, measured distribution and consequence of a miss. Label a provisional estimate and state its assumptions. |
| A search found nothing | Distinguish absence in the inspected scope from inability to inspect it. Check alternate names, clients and registration paths before claiming completeness. See [[verdict-covers-the-evidence-domain-it-claims]] and [[2026-09-27-negative-finding-amplified-from-bounded-probe]]. |
| An internal tool fails repeatedly | Verify the failure and its impact. Use an authorized alternative where available. Apply [[systemic-pattern-scan]] when the cause recurs or the mechanism itself is missing. |

## Delivery and acceptance

| Signal | What to check |
|---|---|
| A stage finished | Compare its actual output with the expected result, then check the original user goal and remaining stages. Completing a plan satisfies a planning request only. |
| A branch has commits | For approved trunk delivery, land before the resolution ask and verify the integrated result. A report, local commit, branch or PR can itself be the requested endpoint. See [[landing-discipline]]. |
| The user says thanks or a session pauses | Confirm what was observed and who accepted it. Do not infer acceptance or a quality rating from silence or gratitude. |
| Resolution was refused | Read the blockers and check the actual evidence, actor, timing and marker requirements in [the resolution handler](../../scripts/agentctl/cli_final.py). Reuse valid evidence. Ask again only for a genuinely missing decision. |
| Preparing the final response | Verify outstanding blockers against current evidence. Report the delivered result, material decisions, checks and unverified parts. State any limits on the scope of measurements. |
