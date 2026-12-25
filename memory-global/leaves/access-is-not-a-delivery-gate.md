---
name: access-is-not-a-delivery-gate
description: "Before making your own access a precondition for handing over a result, name who needs that access for this step; when the recipient reads the artifact themselves, deliver its address and a summary."
type: feedback
created: 2026-12-25
last_modified: 2026-12-25
last_verified: 2026-12-25
---

# Your own access is not a gate on someone else's delivery

## Difficulty

A result already exists in a shared store, and the recipient — a reviewing office, an owning
team, an auditor — reads that store themselves. The agent, lacking read access to the same
path, reports the result as not yet deliverable and proposes to obtain access first: an ACL
check, an IDM request, a grant from the owner. Each of those steps costs the user a decision
and days of waiting, and none of them changes anything about the artifact the recipient was
going to open with their own rights.

The confusion is between two different needs for the same permission. The agent may need read
access *to do its own next step* — to verify content, to compute a digest, to quote a number.
The recipient needs read access *to accept the result*. These are separate questions, and only
the second one bears on whether the result can be handed over. Merging them turns a limit on
the agent's own instruments into a claim about the result's fitness, and the user hears a
blocker where there is none.

Observed twice in a row in one session (25 Dec 2026): first an access-list check and then an
access request were each presented as a precondition for handing a measurement artefact to a
reviewing office that already holds read access to the very directory holding it. The user's
correction both times was the same question: why do *we* need read access before their review?

## Rule

*To achieve a handover that costs the recipient nothing it does not already own, state whose
access each step needs before you make access a condition of delivery.*

- When the artifact exists and the recipient can read it, the deliverable is its **address plus
  a summary** of what was produced — the path, what each file holds, the run's parameters and
  counts, and the caveats. Not a copy, and not a wait.
- When *you* need access for a step of your own, say that plainly as your limitation, and name
  which of your checks it blocks. Do not promote it into a gate on the handover.
- A request for a grant is a separate, substantive action with its own cost. Raise it only when
  a step you actually owe depends on it, and say which step.

This is the delivery-side case of [[capability-before-offload]]: there, the failure is handing
the user work you could do yourself; here, it is handing them an approval request for a
permission nobody's next step requires. Both spend the user's attention on something that is
not theirs to resolve.

## See also

- [[capability-before-offload]] — don't offload an action, decision or question you can close yourself.
- [[own-research-precedes-escalation]] — spend your own channels before the question reaches the user.
- [[verify-right-axis-report-honestly]] — name which axis a check covers and which it leaves open.
