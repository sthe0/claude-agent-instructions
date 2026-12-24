---
name: question-provenance-gate
description: "Review customer questions, resolve open candidates and show how the plan covers the order. A raised legacy candidate can still block approval."
review_sources: [scripts/agentctl/plugins_premise.py, scripts/agentctl/cli_questions.py, scripts/agentctl/cli_review.py, scripts/agentctl/premise.py]
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-plan-checked-only-against-itself-passes-over-premises-it-leaves-unrecorded-and-parts-of-the-order-it-leaves-out, regularity:incremental-repair-review-has-a-nonzero-finding-floor]
grounding_judged: af326c15e13412540694dfc739219066938c20a491432d0b438efe3ce703f665
type: reference
created: 2026-07-20
last_modified: 2026-12-24
last_verified: 2026-08-26
---

# Planning questions and coverage of the order

## Current guidance

The `premise` plugin checks substantive plans. Review acts can supply `agentctl plan-review --customer-question`. Inspect raised `qrev-` candidates and the actual questions with `agentctl question-list --session <sid> --format md` and the session state.

- When a candidate corresponds to a real question, find or raise that question. Use `agentctl question-candidate-dispose --session <sid> --id <candidate> --as recorded --question <question>`. Resolve the question separately with evidence.
- For an inapplicable candidate, use `agentctl question-candidate-dispose --session <sid> --id <candidate> --as dismissed --reason <reason>`. State the actual reason.
- In a saved session a raised `qenum-` candidate still needs a disposition. The old standalone enumerator exits with code 2. There is no new enumeration step or escape budget. Preserve the stored records and use the same candidate commands.
- Inspect `agentctl order-list --session <sid>`. Cover each recorded element with a current stage or explain a cut. Show the current coverage to the user before approval. Check the actual blockers before changing a plan or asking again.

## Difficulty

An ungrounded planning leap — "the reporter says it reproduces", "the goal is agreed", "that path exists" — dissolves in confident prose and is never addressable by a reviewer: there is no NAMED record, bound to a NAMED plan element, carrying a NAMED source and an asserted inference. The ledger closes this on the *resolution* axis (every load-bearing claim in the deliverable grounded), but a plan is approved and executed long before resolution; a false premise baked in at plan-approval time has already cost the execution before any claim ledger runs. The plan_approval boundary needs its own provenance gate, and — like enumeration for the ledger — *which questions exist* is perception the engine must not regex-extract, while *whether the recorded set is structurally dispositioned* is a decidable form the engine owns.

## Principle

To keep a false premise and a quietly narrowed order out of an approved plan, record every planning question as a named record bound to the plan element it targets and name the control its answer could flip, record each element of the order and mark it covered by an existing stage or cut with a reason, show the covered and cut elements in the essence the user approves, enumerate the order elements from the order's text before submit-plan, and edit the plan for a finding only if it changes what gets built or verified.

## Goal class

plan-approval premise and order-coverage control

## Grounded in

- [[a-plan-checked-only-against-itself-passes-over-premises-it-leaves-unrecorded-and-parts-of-the-order-it-leaves-out]]
- [[incremental-repair-review-has-a-nonzero-finding-floor]]

## Materiality

For each question identify the plan element and the control its answer could change. Inspect available evidence first. Ask a user decision at the point it affects the order, scope, risk or dependent work. An assumption needs a basis and a risk. A researched answer needs the source and derivation. Escalation records the research already attempted.

Edit the plan when the finding changes what gets built or verified. Record the reasoning for points that require no change. Recheck the affected bindings after an edit. Use the supported revision and rebind commands. A stale binding is no reason to overwrite the stored plan path manually.

## What the checks establish

- A plan may raise no questions. Once submitted, its order coverage must be present. The gate checks the recorded items and their disposition, including links to existing questions and stages.
- Check the plan and the rendered scope against the original request. A structural check cannot prove that a recorded source is true, that every requirement was included, or that the linked stage delivers it.
- Review limits and question resolution are different checks. After a release from another mandatory review, inspect remaining questions, coverage and approval requirements.

## Earlier procedure and evidence

The previous implementation ran a separate enumeration pass. Its runner checks, repeated passes and carried dismissals explain older traces. For the detailed history see this file at Git revision `309581c6`. [ADR-0006](../../docs/adr/0006-premise-invalidation-scope.md) explains the binding model. Current behavior is exercised by the [review questions](../../scripts/tests/test_norm_staleness_review_questions.py) and [saved candidate](../../scripts/tests/test_agentctl_question_candidate_dispose.py) tests.
