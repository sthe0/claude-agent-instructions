# Coordination pilot

Use one switch at a time. Compare similar tasks, including long reviews, infrastructure work and engine changes. Record the model and the switches in force. Track procedural questions, time to each accepted stage, reopened work, missed overruns, manual corrections and unauthorized actions separately. Concurrent child durations overlap. Unknown model prices stay unpriced. On a stale acceptance, an unauthorized action or an unearned pass, disable the affected change and recheck the result against the current order.

## Before plan review

Run `agentctl plan-review-walk --session S --target P --preflight --format json`. Read `data.preflight` for the plan and order digests, independent blockers, warnings, pending inputs and observations from the last submission of those bytes. The walk checks the declared supply edges and grants and parses shell syntax in a clean environment. It never runs plan commands or a model judge. A syntax error, changed order or repeated positive command needs repair before review. Legacy accepted bytes can still be reviewed. Real submission, review and acceptance checks remain authoritative.

Each entry in `blockers` has a matching entry at the same position in `repairs`. It names the field or gate and the expected result. The supplied `recheck_argv` repeats the walk on the exact candidate using `--expect-sha256`. Pass the arguments as a list. A preview of unsaved edits can only match once the same bytes are on disk. After intentional edits inspect the new version and run a fresh walk.

The topological driver runs this once before paid work, refuses a changed version and still reuses current pairs. `AGENTCTL_PLAN_PREFLIGHT=report` records the advice on the normal route. Set it to `0` to skip automatic inspection in the driver and replan. The explicit walk remains available in either mode.

On a critical artifact edge, name the exact path in the producer's outputs and the consumer's supply. Put the schema version in the interface and test it with a minimal record written by the producer and read by the actual consumer. Test empty input and a wrong version independently. Include a positive assertion that the expected work ran. A review of a path cannot prove the semantics of its contents.

For a negative control with positive exit 0, the following shell pattern distinguishes the expected rejection from a broken fixture. Use a safe local fixture and the real checker. Here exit 2 with exactly the indicated message is the contractual error. An unexpected failure exits 126 so the engine refuses to judge it.

```bash
test -r fixtures/v0.json || exit 126
rc=0
out=$(python3 check.py fixtures/v0.json 2>&1) || rc=$?
test "$rc" = 2 && test "$out" = "unsupported version 0" || exit 126
exit 1
```

Submission observations are advisory. A timeout, signal or unavailable command gives no negative evidence. Never retry a publication, a write to an external system or a load test as a probe.

## Review rounds

`agentctl status --session S` reports `review_window` with total spend, the legacy and proposed counts, the effective count and whether either limit is reached. `AGENTCTL_REVIEW_WINDOW=report` compares both on the legacy route. Set it to `0` for the legacy count. The default charges at least the local cycle and every task round since the latest recorded user decision. A missing decision marker charges all rounds. A new stage, a different session and an agent decision cannot refill this window. A release redirects unresolved review. It grants no approval or override and leaves every existing blocker in force.

## Replanning at a ceiling

Replan validates a proposed decision without consuming it. After a later refusal, repair the stated cause and retry within the authorized scope. A concurrent change to the candidate or task counters refuses a stale transition. The task journal holds the previous and proposed counters under the task lock. Readers switch when the session records the matching receipt. A write interrupted after that point can be folded by the next writer.

For a **simultaneous** replans-scale fire and replan ceiling on a user-approved order, complete the diagnosis and prepare a bounded correction P. `fire-acknowledge --decision revise --by agent --continue-plan P` binds it to the latest user approval and both counters. Finish the required review, then use `replan --plan P --renegotiation-decision continue --renegotiated-by agent --renegotiation-note REASON`. Both decisions remain explicit and spend one diagnosis. Changed bytes, an independent ceiling, a customer decision, a waiver, a backstop, a changed approval or an unbounded cost or time window cannot use this route. Ordinary acknowledgements cannot be reused. Set `AGENTCTL_JOINT_REPLAN=0` to disable the combined route.

## Delivery and decisions

Each presentation has a `presentation_id`. It binds the action, draft or plan path and digest, time of the show, text, grants, understanding, locale, manifests, remote head and superseded version as applicable. A new show has a new id. The latest proof for each action survives verification of another action. Repeating verification of the same proof keeps the answer boundary.

Present the order, essence or replan diff as the final text of a turn. In the next turn use the corresponding marked question. The hook checks the current version and verifies the completed turn before allowing a marked question at its gate. Other questions retain ordinary classification. If writing fails, repair storage and retry the pending question. A human may confirm actual delivery with the existing audited escape. Neither the marker nor proof alone authorizes approval, a wider grant, a changed cost, a new risk or publication.

After a customer decision on the essence, use `approve --by NAME --presentation-id ID` with the exact optional-stage choices. A repeated command with that identity returns the existing result without resetting any budgets. An order still needs a matching answer in the ledger after delivery. A mismatch requires checking what moved and obtaining the appropriate decision on the changed terms. `AGENTCTL_DELIVERY_PREFLIGHT=0` disables the additional before-show checks and postponements in the hook. Final approval checks stay in force.

## Before spending another launch

Read `data.forecast` on `next-stage`, a dispatch preview or `effort-check`. The current segment supplies the budget and its carried plus booked actuals. Linked, unfinished runs reserve a tier unless their completion has already posted. Running jobs share elapsed minutes. Check the actual role and model before trusting the most recent model hint. The engine's USD field is a comparison unit. It says nothing about a particular provider's invoice.

* `remaining` subtracts actuals and the live reservation. `after` also allows for execution, the mandatory developer review, known checks and one branch refresh. `with_one_fix` adds a correction, another review and another check. For a planning segment the next action is one review. An active execution is reserved only once.
* `unpriced_minutes` names missing estimates. Use `effort-check --session S --check-minutes N --update-minutes M` to try alternatives. The last observed successful uncached run of the same check definition and venue can supply a duration. These scenarios cannot fund work or change an approved budget.
* The point estimate starts at the configured tier. After three observations, half comes from the median of recent launches with this session, task, role, tier and model. The sample is at most twelve launches over seven days. The scenario band includes half and twice the tier, observed outer deciles and the last observation. Both higher and lower outcomes are possible.
* At 50% of either estimate recheck the next launch. At 80% look for a valid checkpoint, shared checks or an unchanged review. A newly posted charge can produce `effort_update` immediately on return. Both signals address the coordinator. Neither creates a customer question. The existing actual-spend and time gates retain their own thresholds.
* The topological driver prices each requested batch before launching it. It counts only open work, sums job costs and estimates elapsed time in parallel waves. Fewer than three measured pair reviews give an unknown estimate. Compare `TOPO-FORECAST` against `TOPO-PAIR` results.
* Set `AGENTCTL_EFFORT_FORECAST=0` to turn off this guidance. Ordinary cost accounting continues. For evaluation compare the stored pre-launch forecast on the dispatch event with the next actual launch in that stage. Track unpriced runs and misses separately.

## Inspect a handoff

For a grant-sensitive launch or a continuation run `agentctl dispatch --session S --preflight`. Use the same budget, effort, model or complexity and constraints as the proposed dispatch. This builds the specialist's actual brief and settings in memory. It does not open a child session, spend a grant, run a control, trigger an effort decision or write a spawn receipt. Cursor still uses its existing `--dry-run` view. The explicit view is for inspection and cannot authorize a launch.

* Check `data.handoff` for the executor, cwd, tier after launcher adjustments, prompt length, model argument, configured alias if visible, settings sources, permission mode, write matches, command identifiers and resume choice. A command id is the first 12 hex digits of SHA-256 of the Bash rule body. Arguments stay out of this report. Use `stage-grants` and the approved project settings to inspect the actual rules locally. A missing match is inconclusive. Hooks, managed settings and the runtime remain authoritative.
* `--model` forwards a model the user chose explicitly through the usual accounting and marker route. It excludes `--complexity`. A configured alias is a routing hint. Check actual model use on the returned usage record.
* The plan walk checks protected transformations and missing branch rights before paid review. Dispatch checks the delivery directory and exact artifact inputs when due. Input reports, patterns and future outputs require no file at planning time. An absent remote head cannot authorize publication. A write outside the independent reviewer's grants belongs to an authorized coordinator after the verdict.
* Split protected edits out of the specialist's assignment. On a repeated launch in the same stage, an existing protected file explicitly in `renorms` without a pending norm edit gets a warning. Keep it with the coordinator. The warning grants no write and changes no acceptance condition.
* After an incomplete result, inspect `data.continuation` and the evidence directory. Reapply the same constraints if needed. The preview lists the child's current node and passed stages when the approved work matches. Inspect any `checkpoint.scope.reasons` against the proposed handoff before repeating work. A changed norm needs reconciliation and approval. Use the existing permission and replan routes for changes outside the approved boundary.
* The default `AGENTCTL_DISPATCH_PREFLIGHT=report` keeps handoff predictions advisory during plan review and ordinary launches. The explicit `dispatch --preflight` reports a refusal for missing inputs and protected assignments in every mode. A missing working directory prevents a real launch. The existing permission, approval and grant checks still apply.
* Set `AGENTCTL_DISPATCH_PREFLIGHT=1` to enforce these handoff checks on new plans and launches and include the approved checkpoint reminder on resume. Set `0` to skip automatic handoff inspection and the added reminder. Other values select report mode. Count early refusals, later permission requests, successful continuations and mistaken stops separately before switching modes.

In report mode each ordinary dispatch stores `handoff_preflight` on its existing history event. The blocker and warning counts include zeroes so you can also check misses. Compare these predictions to actual permission requests and incomplete results for the same launch. The stored counts exclude paths and arguments. An explicit preview creates no history event.

## Bounded PR review rounds

Opt in at plan time only for a stage that already has fixed positive and negative checks. Include every eligible file in the stage's outputs or material and describe what stays fixed across rounds. The series is part of the approval, reviewer brief and carry identity. An example in `[[stage]]` follows.

```toml
pr_rounds = { target = "review-17", limit = 3, stop = "zero open findings on the current revision" }
```

Record an input, as the coordinator, before dispatch. The revision is the complete hash read from the review system. The check must independently verify it against the review evidence. These records do not query or change a remote.

```sh
agentctl pr-round --session "$S" --previous first --head "$REV" \
    --file src/a.py --test tests/test_a.py::test_restore --usd 2 --minutes 10
agentctl pr-round --session "$S" --stage 1 --show
```

The second command reads the latest receipt, bound target, estimate and cumulative test identifiers. In the next round supply the receipt as `--previous`. Use the same input to retry an interrupted write. A stale input, unapproved file, exhausted estimate or exceeded limit requires inspection. Replanning remains necessary for a different check, new grants, a larger budget or a new commitment. Reaching the round limit never counts as success.

A launch, code review or result check reserves the current round. During this time the checker may still read it with `--show`. On a busy response wait for the in-flight work to finish, then inspect the latest receipt before retrying. An inconsistent receipt chain requires inspection of the session history.

The approved checker can read `data.round` from the second command as JSON. It must compare the test list to actual collected and passing cases. Reject an absent round, a missing case or an obsolete version. Never interpolate identifiers into a shell program. Make the negative control exercise a real missing case. The stage must still pass the original checks, and tree-only cached results cannot prove the new inputs. The record by itself runs no test and provides no evidence of a passing result.

Inspect the returned work and the stop condition. For a developer stage, bind `code-review` and the passing `record-result` to the latest `--round-receipt` and the same output `--code-ref`. Keep the prior control and observation requirements. A new receipt invalidates the previous review. Publication always follows its own authorization. Set `AGENTCTL_PR_ROUNDS=0` to stop new round records. This leaves existing control and evidence requirements in place.

## Editing a plan in one batch

Use this for several corrections to the **same version** of an existing plan. Get `data.root_digest` from `agentctl plan-digest --plan "$P" --format json` for the version you inspected. Keep that value with the edits. A fresh digest attached to stale edits defeats the version check.

```sh
agentctl plan-edit --session "$S" --plan "$P" --expect-sha256 "$DIGEST" \
  --edits '[{"old_string":"Create a fixture","new_string":"Create a local fixture"},{"old_string":"Test fixture","new_string":"Check fixture lifetime"}]' --preflight
```

Read the diff, changed digest and optional preflight observations. Repeat with `--apply` to write, or use `--edits @file.json` with the same array. Edits are literal, ordered and unique against the intermediate text. The starting index must parse as a comparison baseline. The result must pass the full plan parser with pinned references. Preflight reports submission findings separately. Partial batches, mass replacement, reference part files and stage-less order drafts are outside this command.

Only a root coordinator at a plan-writing node can use it on an owned regular TOML file directly in the active profile's plans directory. The scope and live owner checks run once for the batch. At commit the engine checks the node and file again, and serializes cooperating writers around the atomic replacement. Other editors do not take this lock. On conflict read the new version and rebuild the batch. If interrupted after replacement, compare the current digest with the preview's `after_sha256`. A saved index still needs the applicable submission, replan and approval steps. Set `AGENTCTL_PLAN_EDIT=0` to disable batch writes.

## Later stages

For work whose inputs arrive later, agree on the result, proof, dependencies, critical limits, resources and effort range up front. When the customer explicitly agrees, mark that stage `lazy = true` in the presented plan. At execution time a missing method can be developed via `push-subplan --originating-stage N --plan CHILD` and the normal child review, then `pop-subplan` after resolution. The agreed mark determines the planning allowance. Existing checks, grants, cost accounting and the parent result still apply. A different result or wider authority goes through the normal change process.

## Scheduled login timeouts

A GLM session already running a recurring task can enter a wait after the exact `authentication_failed` login timeout. The existing [UserPromptSubmit hook](https://code.claude.com/docs/en/hooks#userpromptsubmit-decision-control) checks a bounded tail of that session's transcript before booking effort. It requires a fresh scheduler marker and the same job, schedule and full prompt as a failed scheduled turn. The first suppressed tick raises one login notice. The client can still display its own block indicator for a withheld prompt.

The next eligible tick is at least 20, 40, 80 or 120 minutes after the latest failure. No timer is created. A successful response, an intervening manual turn or ambiguous history ends the streak. A person can retry immediately or use `/login`. Automatic recovery may be delayed by the wait plus the time to the next existing tick. A resumed session uses the same checks. A launcher, an explicit resume prompt and login commands remain available. No identity, credential, provider, model or effort setting changes.

Set `AGENTCTL_AUTH_WAIT=0` in the hook environment to disable waiting. A missing scheduler record, an unexpected transcript format, lack of a GLM model signal or a truncated history without a complete failed turn leaves the prompt alone.

## Resuming work

`agentctl status --brief` shows the order, recorded approval and grant digests, recent decisions, active stage, scope of outstanding review, decision boundaries and proposed next step. Without `--session` it follows the engine session the harness drives. Use the full `status` for all stages, `plan-review-delta` for complete review scope and `effort-check` for a fresh spend observation. A recorded approval can coexist with a changed or unreadable file. Reconcile the version before continuing.

Remaining figures use the last booked spend, carried cost and live reservations. Null means unknown. A refusal label is advisory and tied to the same state and plan files. The label records the command, action and marker only. Read the original directive for the full cause. A new state write, including a prompt stamp, can invalidate the label. The summary never authorizes a transition.

A root GLM session receives this summary from the existing SessionStart hook after compaction. `AGENTCTL_COMPACT_BRIEF=0` disables injection, `1` enables it for other root models too. Retrieval, selection and formatting are deterministic. The hook never chooses a substitute model, changes effort or executes a suggested command.

### Parallel tasks in one conversation

When a command switches the active task or resolves it, check `parallel_tasks` in the reply. The same reminder appears in `status --brief` and in the root summary after compaction. On resume the hook returns just the task reminder if there is one. It lists up to four other open substantive tasks bound to this conversation in the current profile, with pending verification and acceptance first. `more` counts additional tasks.

Use `status --brief --session ID` to inspect a task without switching. For a settled plan in `VERIFYING`, check whether delivery is still due and then follow that plan's final checks. Leave a blocked task parked until its condition changes. Each task retains its own approvals and evidence. Set `AGENTCTL_PARALLEL_REMINDER=0` to suppress these reminders.
