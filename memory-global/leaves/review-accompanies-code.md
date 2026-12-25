---
name: review-accompanies-code
description: "Check whether the change requires review. Verify the review, revision and blocking findings before accepting a code-producing stage."
review_sources: [skills/specializations/developer/SKILL.md, skills/specializations/code-reviewer/SKILL.md, scripts/agentctl/gates.py]
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:what-a-change-does-not-carry-ends-with-its-authors-context, regularity:a-step-that-ran-is-not-thereby-a-step-that-worked, regularity:a-change-outside-the-state-its-consumers-read-is-unseen-by-them, regularity:a-coordinate-shifts-while-the-content-it-addressed-stays]
grounding_judged: 94a5227f7de5eb8d01a6280f719f229e3009907b216b0bf81d40da5885fc4cc7
grounding_override: Seed leaf fixed as class P on the named ground; the rule applies to review-gated work only, which the leaf states in its own scope, so the judge scope_mismatch reads the rule wider than the leaf does.
created: 2026-07-27
last_modified: 2026-12-24
last_verified: 2026-10-12
---

## Difficulty

Three distinct failures, one root — a code-producing stage treated as "produce the artifact" instead of "produce a **reviewed, justified, mergeable** artifact":

1. **Review deferred behind landing.** The change was committed and pushed, but no review request was opened, on the reasoning that the trunk-land is a separate later decision. This silently drags the *review* along with the deferred *merge* — but opening a review is not merging it. A pushed-but-unreviewed commit is not a delivered code change; the reviewer never got the chance to catch anything, and the author's push-success read as a false done-signal. (User correction: *"А ревью с патчем где?"* / *"Почему сам сразу не предложил в ревью положить изменения?"*)
2. **Exemplar mirrored by surface, not semantics; non-obvious fields unexplained.** A config record was cloned from a sibling by *form* without verifying each field against the *target's* actual requirements — so a required field was missed (a routing header the target's quota needs) and an unrelated field was blind-copied. And because the format forbids inline comments (JSON), the change carried no rationale for its non-obvious fields, so a reviewer could not tell required-and-understood from copied-by-inertia. (User correction: the missing routing-pool header and the unexplained `max_stop_sequences_length`.)
3. **Review opened, then abandoned.** The review request was opened — and the author stopped watching it. A red CI check, reviewer comments, and the pending approval sat unattended until the user had to point at them. Opening the review is the *start* of the author's ownership, not the end; a review sitting red or unanswered is not progressing toward merge, and the open-review done-signal (failure 1's fix) silently degraded into a new false done-signal one step later. (User correction: *"В ревью тесты упали. Я хочу чтобы ты сам следил за статусом проверок … и старался самостоятельно довести ревью до состояния, когда его можно вливать."*)

Nothing mechanically couples a code change to *being under review*, to *justifying its non-obvious content*, or to *being driven to mergeable*; the discipline lives only in prose, so under load a change lands pushed-but-unreviewed, surface-cloned, or opened-then-abandoned.

## Principle

To deliver reviewed, justified, mergeable code rather than a pushed artifact, treat an open self-justified review request (not the trunk-land) as part of the code-producing stage's done-criterion for review-gated work, open it only after an independent code-reviewer has accepted the full diff of the current head, justify each non-obvious field against the target's own requirements (in the commit or PR description where the format forbids comments), then drive the review unprompted to mergeable (CI green, comments answered, approval) via the long-job monitor, and re-review behavior-changing fixes made after the stage passed.

## Goal class

delivering reviewed mergeable code changes

## Grounded in

- [[what-a-change-does-not-carry-ends-with-its-authors-context]]
- [[a-step-that-ran-is-not-thereby-a-step-that-worked]]
- [[a-change-outside-the-state-its-consumers-read-is-unseen-by-them]]
- [[a-coordinate-shifts-while-the-content-it-addressed-stays]]

## Guidance

First identify the authorized endpoint. The review-gated rule concerns delivery through human review. Local changes, a draft, a published PR and a merge each need their own evidence. A mention of a repository or reviewer alone grants no publishing authority.

- **Author.** When the stage calls for a published review request, prepare it and verify the current revision passed the required independent review before opening the PR. Verify the open PR itself. A push alone cannot establish that a reviewer received it. Check merge authority separately.
- **Author, when asked to deliver a mergeable change.** Track checks, comments and approval. Fix and test issues within scope. Use the supported wait mechanism in [[long-job-monitoring]]. The stage's earlier review does not cover later functional changes. Re-review the changed code and record the evidence. A self-review note is sufficient only where the applicable rule allows it. In September 2026 two fixes to previously passed stages missed re-review, including one finding that had been scoped out earlier.
- **Author, before any human sees it.** Opening or publishing a review request, and asking a colleague or the user to look at code, require that an independent `code-reviewer` (a separate spawn, not the coordinator) has already accepted the **full diff of the current head**. The coordinator's own read, a partial-file pass, a pass over an earlier commit, and an `override` do not count; a verdict of accept-with-fixes is not an accept until the fixes land and the changed files are re-reviewed. Precedent (2026-10-12): a PR went to review on the coordinator's own pass over 3 of 9 files at an earlier commit; the later independent review returned accept-with-fixes with five should-fix findings. (User rule: send to human review only code a review specialist has already accepted.) A structural form — an engine gate on PR open requiring a recorded `code-review` with `reviewer: code-reviewer` — is tracked as a backlog task.
- **Author, on content.** When cloning an exemplar record/config, justify **each field against the target's own requirements** (endpoint, upstream provider, quota/pool model, protocol) — not against surface similarity to the sibling. Pick the *right* exemplar (one whose requirements match the target's), not the nearest-looking one. State the rationale for each **non-obvious** field (why present, why this value) in the review — and where the format forbids inline comments (JSON, some manifests), that rationale goes in the **commit message / PR description**, which is then the review's explanation of record.
- **Reviewer.** Before publication judge the submitted diff. At delivery check the PR only where an open review is required. Flag unjustified cloned settings as a should-fix and verify the rationale against the target.

**Named escape class** (changes that legitimately land without opening a separate review request):

- A sole-maintained repo with **no distinct human reviewer**, where policy lands direct via fast-forward (per [[landing-discipline]] — PR-vs-ff is set by *reviewer presence*, not surface type).
- Memory writes and gate-exempt scratch (not production).
- A trivial / mechanical change the coordinator is authorized to do in-thread under the small-change class — still stated as such, not assumed.

## See also

- [[landing-discipline]] covers the agreed destination. When integration is required, land and verify before the resolution AskUserQuestion.
- [[long-job-monitoring]] covers how to wait for checks and distinguish review, approval and integration.
- [[tests-accompany-code]] — the symmetric author/reviewer template on the *test* axis; this leaf is its twin on the *review* axis.
- `~/.claude-agent/skills/developer/SKILL.md` § Self-review before COMPLETED (author side)
- `~/.claude-agent/skills/code-reviewer/SKILL.md` § What you review (reviewer side)
- [[mirror-working-caller-before-bypass]] — the runtime-context analogue of "mirror the *right* exemplar by understanding, not surface".
- [[determinize-required-specialist-dispatch]] — the mechanism (`review_dispatch` plugin) that pairs a `spawn:developer` stage's `dispatch` event with `gates.code_review_blockers`; its binding is one-shot at first-passage, which is exactly the gap the post-stage-fix sentence above names.
- regularity:what-a-change-does-not-carry-ends-with-its-authors-context — the regularity this rule rests on.
