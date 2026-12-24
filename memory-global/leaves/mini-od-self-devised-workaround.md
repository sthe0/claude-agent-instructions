---
name: mini-od-self-devised-workaround
guidance: "When a workaround fails, compare the expected result with what happened. Investigate that mismatch before asking for a decision."
description: Extend the mini-OD (Expected/Actual/Mismatch) discipline to any blocker met while building or running a self-devised workaround, not only a failed orchestrated job — and use the Mismatch sentence as the escalation question when own research can't close it.
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-blocker-not-stated-as-a-checkable-sentence-gets-neither-investigated-nor-asked-about, regularity:a-generic-failure-message-names-a-surface-shared-by-many-causes, regularity:a-question-escalated-by-reflex-spends-the-users-attention-a-held-channel-would-have-saved, regularity:a-step-that-ran-is-not-thereby-a-step-that-worked, regularity:a-probe-observes-only-the-domain-it-reads]
grounding_judged: 25e2104c5f68d2f57ffea32f698898ab5c3cebe92e349f00a79b4ae600481355
grounding_override: "user-approved 2026-11-03: the judge finds a listed ground irrelevant (the probe-domain and step-ran-versus-worked grounds); the r11 revision rules allow no ground removal, so the defect is recorded; an irrelevant ground only causes a spurious revisit on refutation; removal is tracked as a follow-up issue."
created: 2026-09-03
last_modified: 2026-12-24
last_verified: 2026-09-03
---

# Mini-OD binds on a self-devised-workaround blocker too

## Difficulty

CLAUDE.md's mini-OD rule (inline Expected/Actual/Mismatch before relaunch or log-diving) is scoped to a failed *orchestrated job* — CI run, orchestrator work item, build graph. A blocker met while building or running a workaround **you invented yourself** (a credential exchange, a wrapper script, a one-off build) gets no equivalent discipline. Without it, the response to such a blocker drifts into one of two failure modes: silent improvisation past the blocker (try approach after approach with no declared Mismatch, no escalation), or silent stalling (no progress, no question) — until the user notices and has to specify the next concrete step themselves. Both defeat the point of mini-OD: neither produces a structured investigation, and neither produces an articulated question.

## Principle

To keep a blocker met while building or running a self-devised workaround from being improvised past or stalled on in silence, state the Mismatch as one concrete checkable sentence before a second alternative approach, and when own research cannot close it, ask the user that same sentence via AskUserQuestion; treat an engine refusal that follows your own action as a symptom to diagnose (last success, input diff, the refusing check's code) and escalate only what you lack authority for.

## Goal class

structured handling of a blocker met in self-devised work

## Grounded in

- [[a-blocker-not-stated-as-a-checkable-sentence-gets-neither-investigated-nor-asked-about]]
- [[a-generic-failure-message-names-a-surface-shared-by-many-causes]]
- [[a-question-escalated-by-reflex-spends-the-users-attention-a-held-channel-would-have-saved]]

## Guidance

The same declare-before-retry discipline binds before a **second** alternative approach to *any* blocker met while building or executing a self-devised workaround, not only an orchestrated-job failure. State the Mismatch as one concrete, checkable sentence — what specifically is missing, unclear, or blocking — not a vague "it didn't work" or "still stuck".

Tie the Mismatch directly to escalation. If your own investigation (CLAUDE.md § Escalation's "own research precedes escalation") cannot close that Mismatch, that same sentence **is** the question to ask the user via `AskUserQuestion` — don't keep improvising past it in silence, and don't let the user discover the blocker only by watching you stall and having to direct the next step themselves. Declaring the Mismatch explicitly is what makes the question askable in the first place: a blocker never named as a sentence has no content to escalate, so it gets neither investigated structurally nor asked about — it just sits until someone else notices.

Concrete instance (2026-09-03): a control-run subtask hit a genuine local blocker (a stale forwarded credential-agent socket, then a hung credential exchange requiring a hardware confirmation neither the agent nor its fork could give) while assembling a one-off workaround. Neither blocker got a declared Expected/Actual/Mismatch before the next approach was tried, and neither produced a question to the user — the user instead had to name each next concrete step (route through a specific host, rebuild via the project's build tool, locate the exact command that triggered the auth exchange) one at a time. A declared Mismatch at the first blocker ("the forwarded agent socket resolves to a dead session — is a fresh login expected, or should I read the key from disk directly?") would have surfaced the same question the user ended up answering anyway, several steps earlier and without needing to be asked twice.

## An engine refusal after my own action is a symptom to diagnose, not a decision to hand over

A gate or dispatcher refusal whose text says only the user can override it (for example a prompt-size ceiling) is not by that fact a user decision. When it follows a step I took myself, first find the last success (same stage kind, earlier in the session), diff the inputs that changed since (plan path, state fields, flags), and read the refusing check's code to see what feeds the number. Fix the cause with a sanctioned verb. Concrete instance (2026-10-10): after a no_change `replan --plan` given a snapshot path outside `plans/`, the engine stored that path, the stage-brief projection (eligible only inside `plans/`) switched off, and the whole 643 KB plan was inlined; the refusal read "only the user can override" while the cause was my own argument, found in a few reads. Escalate only what I lack authority for: bypassing a gate, widening permissions, changing scope, or a direct edit of engine state (bring the diagnosed cause and the proposed repair, not an open "how to proceed").

## See also

- [[workflow-debug-investigation]] — the mini-OD investigation pattern this extends (baseline → topology → code delta).
- [[capability-before-offload]] — the inverse failure: doing for the user what you could do yourself. This leaf is about the case where the missing piece genuinely belongs to the user (a decision, a credential only they hold) and staying silent instead of asking is the defect.
