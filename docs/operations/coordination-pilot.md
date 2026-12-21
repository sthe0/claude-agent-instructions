# Coordination pilot

Use one switch at a time. Compare similar tasks, including long reviews, infrastructure work and engine changes. Record the model and the switches in force. Track procedural questions, time to each accepted stage, reopened work, missed overruns, manual corrections and unauthorized actions separately. Concurrent child durations overlap. Unknown model prices stay unpriced. On a stale acceptance, an unauthorized action or an unearned pass, disable the affected change and recheck the result against the current order.

## Before plan review

Run `agentctl plan-review-walk --session S --target P --preflight --format json`. Read `data.preflight` for the plan and order digests, independent blockers, warnings, pending inputs and observations from the last submission of those bytes. The walk checks the declared supply edges and grants and parses shell syntax in a clean environment. It never runs plan commands or a model judge. A syntax error, changed order or repeated positive command needs repair before review. Legacy accepted bytes can still be reviewed. Real submission, review and acceptance checks remain authoritative.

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
