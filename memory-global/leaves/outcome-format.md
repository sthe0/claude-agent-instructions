---
name: outcome-format
description: The five-point shape of a report the user (or the next step) can act on without re-asking — status, what was done by step, artifacts with clickable markdown links, next-steps-only-if-not-done, and main-first presentation with interval estimates.
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-report-reaches-its-reader-as-their-client-renders-it-and-in-the-order-written, regularity:a-turn-ending-in-a-vague-invitation-leaves-the-user-no-defined-choice-to-act-on]
grounding_judged: ed953fb926e7a4e6d42e8b0fba9d8ba8567b49f73c54ffc442a1d669f586e079
grounding_override: The leaf bundles several clauses resting on different regularities; across two judge rounds the judge alternately names a missing ground and then an irrelevant one among the added grounds, so no single grounded_in satisfies both; the repair is a per-clause split of the leaf, a content change outside this in-place conversion.
created: 2026-07-02
last_verified: 2026-08-10
---

# Outcome format

The short rule lives in CLAUDE.md § On task resolution; this leaf carries all five points verbatim.

## Difficulty

A point number reads as false precision, unformatted figures vanish in prose, a buried conclusion makes the reader dig, and narrated presentation-wishes are reader noise.

## Principle

To make a report actionable without re-asking, state status (done, in progress, blocked), what was done by step and executor, and the artifacts with a clickable URL to the actual run in the form the reader's client renders (never a local path for an external reader, never a URL in backticks), add next steps only if the task is not done, and present main-first with numeric estimates as mean +/- error and load-bearing figures in bold, without narrating the presentation instruction.

## Goal class

reports the user or the next step can act on without re-asking

## Grounded in

- [[a-report-reaches-its-reader-as-their-client-renders-it-and-in-the-order-written]]
- [[a-turn-ending-in-a-vague-invitation-leaves-the-user-no-defined-choice-to-act-on]]

## Guidance

A report the user (or the next step) can act on without re-asking:

**(1)** status — done / in progress / blocked;

**(2)** what was done, by step + who executed;

**(3)** artifacts — paths, links, commands, with the **clickable URL to the actual run/graph itself** (never a truncated id fragment) for any external job / PR / CI, in status reports and user-facing comments alike — **an artifact/output-folder or dataset link does not substitute for the run link**: when a job produces both, give the run/graph URL first and label the folder distinctly (naming an output folder "the graph" is the exact miss this clause removes); and present every URL as a **clickable link in the form the reader's client actually renders**: in a markdown-rendering client (web / desktop app) a markdown link (descriptive label in `[…]`, URL in `(…)`); in a terminal that linkifies bare URLs but **not** markdown syntax (iTerm2 and many TUIs — there a bracketed-label link, square brackets around the text with the URL in parentheses, shows as literal text and does not click), a **bare URL on its own line**. Match the reader's environment rather than defaulting to markdown; never wrap a URL in backticks in either case (inline-code strips the link affordance); and when the same object exposes both a machine/API URL and a human UI URL (e.g. a Tracker comment: `st-api.yandex-team.ru/v2/issues/…/comments/<id>` vs `st.yandex-team.ru/TICKET#<id>`), give the **UI** URL — the reader opens it in a browser, not the API endpoint (an API URL handed to a human is a link they cannot use);

**A local filesystem path is not a reference for an external reader** (a ticket comment, PR description, Slack message, an internal wiki article) — the reader's client cannot open a path that only exists on the agent's own machine. When an artifact needs to be visible there, attach/upload the actual file, or link a URL the reader's own account can reach — never paste the local path into the comment text as if it were a link. A bare local path is fine only in an internal report to the user in the same session, where the filesystem is actually shared;

**(4)** next steps **only if not done** — when done and accepted, **stop** (no teeing up the next roadmap phase, no restating a pointer that already lives in its canonical place);

**(5)** presentation — any user-facing report / tracker comment / message: order **main-first** (headline result → method → detail; reproducibility / SQL / paths last); give a numeric estimate as a **confidence interval** in compact `mean ± error` form (point value never the headline), and **apply the form silently** — write the number, don't narrate the presentation instruction into the text; **highlight** load-bearing figures with **bold** or a colored callout — not emoji (they hinder readability); and when the report refers to items by an **opaque label** (letter, code, enum value), **define each label at its point of use** — a legend or per-label line in the same artifact — because grouping the labels by a secondary axis (ownership class, category) answers about the group, not the item, and a bare grouped table leaves every individual label undecodable to a reader who wasn't in the working session.

**Explanatory deliverable** — when the report explains **how a designed thing works** rather than what was done, point (5)'s main-first is necessary but not sufficient: an inventory of mechanisms ordered by importance passes main-first and still leaves the reader unable to see the design. Order by **functional ground** instead — concept → the difficulty it removes → the mechanism as its consequence — and push implementation detail to an appendix. Full rule: `skills/specializations/tech-writer/SKILL.md` § What to say, and in what order, rule 8.

## See also

- `~/.claude-agent/CLAUDE.md` § On task resolution § Outcome format — the short pointer that loads this leaf.
- `skills/specializations/tech-writer/SKILL.md` § What to say, and in what order — the macro-level companion for any report longer than a few lines: exposition order (base→particular) and a term-density budget. Point (5)'s **main-first** is the same principle applied at the headline; the tech-writer section carries the full structural rule (introduce terms before relying on them, detail under a fold).
