---
name: switching-on-a-recurring-job-is-a-resource-commitment
description: "Before unpausing a schedule or any recurring automatic job, price one run against the remaining shared quota and check whether the change that bounds that spend is still waiting to merge; a change without which the delivered mechanism cannot be switched on belongs to the delivery, not to the next PR."
type: feedback
created: 2026-12-25
last_modified: 2026-12-25
last_verified: 2026-12-25
---

# Switching on a recurring job is a commitment of a shared resource

## Difficulty

A delivery lands, the mechanism it ships is finally real, and the obvious next move is to take
its schedule off pause. The act looks like a toggle — one command, instantly reversible — so it
gets treated as one, and nobody prices it. But a recurring job is not a single action: it is a
standing claim on whatever pool its runs draw from — model-call quota, worker slots, storage,
an external rate limit. From the moment it is unpaused, that pool drains on the job's cadence,
not on the agent's attention, and the first time anyone looks the budget may already be gone.

The second half of the same failure sits one step earlier, in how the work was split. The change
that *bounds* the job's consumption — a retention policy, a cap, a sampling rule — is easy to
carve out of the delivery as a follow-up: it is self-contained, it reviews cleanly on its own,
and the partition markers all say it is independently deliverable. They are right about that and
still wrong about the split, because none of them asks whether the first PR can be *operated*
without the second. When it cannot, two reviewable units are one delivery, and the gap between
them is exactly the window in which switching the mechanism on burns the resource the second
unit was written to protect.

Observed 25 Dec 2026: right after the delivery PR merged, the daily extraction schedule was
unpaused and a run additionally triggered by hand, while the PR splitting artefact retention by
data kind was still open. The user's correction named both halves at once — the chunk quota
would run out fast, and the retention change had been expected inside the PR that just merged.

## Rule

*To achieve a mechanism that keeps running after it is switched on, price one run against the
remaining pool and confirm nothing that bounds that spend is still unmerged — before the toggle,
not after the first bill.*

- Before unpausing a schedule or enabling any recurring automatic job, state two numbers: what
  one run consumes of the shared pool, and what is left of that pool. If you cannot measure the
  first, say so and treat that as a reason to keep it paused, not as a detail to settle later.
- Check whether a change that caps, prunes or samples the job's output is open and unmerged. If
  it is, the schedule stays paused until it lands — the cap is part of switching on, not an
  improvement on top.
- Paused siblings are one decision, not several. A weekly job that feeds on a paused daily job
  will either starve or under-collect, so decide their state together.
- Partition side, as an extra check on the [[partition-markers]] assessment: *can the delivered
  unit be switched on straight after it merges, without the other part?* If not, the parts are
  one delivery. A change that is a precondition for operating the mechanism belongs to the PR
  that ships it, whatever the markers say about reviewability.

## See also

- [[partition-markers]] — the M1–M4 assessment this adds an operability check to.
- [[landing-discipline]] — landing is not the end of a delivery; this names what else it owes.
- [[verify-right-axis-report-honestly]] — a merged PR proves the code axis, not that the thing can run.
