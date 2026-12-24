---
name: sweep-replaced-model-before-first-review
guidance: "After changing who acts, when a wait starts or which revision ships, check all plan fields for assumptions inherited from the previous design."
description: When a plan revision changes the model of a stage (who does the work, when a wait starts, which commit is released), list every sentence of the replaced model in EVERY field of the plan (assumptions and grant lists included) BEFORE the first review of the revision; editing sentence by sentence after each review round spends the review budget one leftover per round.
type: reference
created: 2026-12-14
last_modified: 2026-12-24
last_verified: 2026-12-14
---

# Sweep the replaced model before the first review of a revision

## Difficulty

A storage-budget task (2026-12-13 to 2026-12-14), sixth revision of its plan. The revision moved the fix of two
remarks of the review robot from stage 2 into a second run of stage 1. The plan was edited sentence by sentence: a sentence changed
when a review named it. Each further review round named one more sentence of the replaced model that no round before
had touched, and the engine counted 28 review rounds on the session before the revision was reviewed as a whole. The
sentences found one at a time:

- stage 1 `method`: the executor applies the reference package and the durable copy (the second run brings only the
  fix);
- stage 2 `expected_result_image`: the session waits for the review from the moment the pull request is published
  (the procedure starts that wait later);
- the grant of the script of the reference package in five grant lists and in the resource request (no step runs it);
- assumption A7 of the part above the stages: step 1 of stage 1 repeats the check of the reference on the tree the
  branch is moved to;
- two full stops lost in `knowledge` fields.

A listing of every field on 2026-12-14 found the last four kinds in one pass.

## Rule

Before the first review of a revision that changes the model of a stage:

1. Write the replaced model as a list of its key phrases: the old executor, the old event that starts a wait, the old
   commit or package, the old script, the old grant rule.
2. List every sentence of the plan that holds one of them, in every field of every stage and in the part above the
   stages (assumptions, resource request, grants). A script that walks the plan tree does this in one run; reading by
   eye does not.
3. Decide each listed sentence: true of the new model, or edit it now.

## Two findings of the same cycle

- A stage whose rendered size stands close to `plan-stage-max-chars` turns every correction into a shortening of
  another sentence. Two stages of that plan were rendered at 69778 and 69828 characters against a limit of 70000. Leave
  a margin of some thousand characters when a plan is drafted.
- `plan-review-delta` reports the review owed by the changed stages and does not read the whole-plan review record.
  It can report no gap for the stages while `replan` is refused for a whole-plan record bound to an earlier path of
  the plan. After the stage reviews pass and the replan is still refused, read the list of review records.

## Scope

A revision that changes the model of a stage. An edit of a number or of one command needs no such listing.
