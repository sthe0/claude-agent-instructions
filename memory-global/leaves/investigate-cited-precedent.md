---
name: investigate-cited-precedent
guidance: "Inspect how the cited run, ticket or revision actually worked. Compare its inputs and environment with the current state before drawing conclusions."
description: When the user points at a specific prior success/precedent (ticket, run, commit, PR) as evidence, read HOW that precedent actually did it before theorizing from the current code snapshot — the present state may have diverged from the precedent's. This includes the **implicit** precedent — when the current task repeats or extends measurement/analysis work in a ticket that already holds prior runs, read those prior artifacts before reconstructing the method from first principles, even if the user never explicitly pointed at them — and the **self-invoked** precedent, where you reach for a prior case unprompted to settle a decision (which queue/venue/channel/tool to route to, or which system/codebase actually owns an entity under investigation) purely by topical or surface similarity, and must re-derive the governing rule or verify ownership directly instead of repeating the destination.
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on, regularity:a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves, regularity:a-good-outcome-obtained-under-an-earlier-state-can-rest-on-ambient-defaults-and-a-destination-that-the-present-snapshot-no-longer-supplies]
grounding_judged: fd78ac541eb6d315243da9a923f6404e700dca659a69a541d6afb004bd98a700
grounding_override: The leaf bundles several clauses resting on different regularities; across two judge rounds the judge alternately names a missing ground and then an irrelevant one among the added grounds, so no single grounded_in satisfies both; the repair is a per-clause split of the leaf, a content change outside this in-place conversion.
created: 2026-07-03
last_modified: 2026-12-24
last_verified: 2026-09-17
---

# Investigate a cited precedent before theorizing from the current snapshot

## Difficulty

When the user cites a concrete precedent ("we measured this in a past ticket", "this landed in commit X", "the green run did Y") as evidence that something is possible or was done differently, building a theory from the **current** code/state instead of reading how the precedent actually worked reaches wrong conclusions and wastes the user's attention. The present snapshot may have diverged from the precedent's state — an assert added since, a default changed, a refactor that moved the load-bearing line — so reasoning from "what the code says now" silently contradicts "what the cited run did then".

## Principle

To reach a correct conclusion about a task that a precedent bears on, read how that precedent actually did it (its ticket thread, run parameters, code state at the time, linked spec) before theorizing from the current snapshot, reconstruct the invariant the precedent relied on and check it against the current defaults, and when reaching for a precedent unprompted to settle a routing or ownership decision, re-derive the governing rule or verify ownership directly rather than repeat the precedent's destination.

## Goal class

conclusions that honour a cited, implicit or self-invoked precedent

## Grounded in

- [[a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on]]
- [[a-memory-leaf-describing-mutable-state-ages-while-its-live-source-moves]]
- [[a-good-outcome-obtained-under-an-earlier-state-can-rest-on-ambient-defaults-and-a-destination-that-the-present-snapshot-no-longer-supplies]]

## Guidance

On a **user-cited precedent**, read *that precedent* first — its ticket comments, its run parameters, its code state at that time (a VCS log/blame by date+path, the PR diff, the run's global params) — **before** constructing a hypothesis from the present code. The user chose that exemplar deliberately; it is a load-bearing datum, and honoring it usually collapses the hypothesis space fast (e.g. a green run at the same params means the difference is in state, not in feasibility). Do not keep re-deriving from the current snapshot after the user has explicitly handed you a working example.

This is the positive-exemplar twin of [[doubt-own-snapshot]] (there the user asserts a requirement and you refresh your stale source; here the user hands you a prior success and you go study it). It is also the concrete form of the mini-OD **reference-baseline** pass ([[workflow-debug-investigation]] § Reference baseline): a known-good run *is* such a precedent — diff the failing run against it at block/param order before diving into infra logs.

### Reconstruct the invariant, not the surface knob (ambient defaults drift)

A precedent-type norm ("we did X at param P=v and it worked") often silently depends on an **ambient** parameter or default that was true then and has since drifted. Following the *surface knob* you remember reproduces the visible setting but not the *invariant* the precedent actually relied on. When you invoke a precedent, reconstruct the **invariant** — the relation over all the inputs that had to hold for the good outcome — and check whether it still holds under the **current** defaults, not just whether you set the one knob you recall.

Two traps make this fail. (a) An *ambient default* the precedent silently relied on may have **drifted** since — the invariant held then because a default supplied a factor you never set, and that default is no longer what it was. (b) A same-named parameter may be supplied by a **different code path** than the one you are inspecting: a default you found by grep in one module is not necessarily the default the failing path actually read (different loaders, config layers, or pipelines can each carry their own same-named field). So trace each factor of the invariant from the failing frame back to the real config source it read, and match it against the **observed values** — the error's own numbers — before naming a cause. Reproducing only the surface knob you remember reproduces the setting, not the invariant; and a plausible default on the wrong path is a decoy, not the cause.

### A precedent you reach for yourself is not a rule — re-derive the rule

The sections above cover precedents the user cites and precedents the ticket implies. The same trap fires when **you** reach for a precedent unprompted, on two distinct kinds of decision: **routing** (which queue, venue, channel, or tool an artifact goes to) and **ownership attribution** (which system or codebase actually owns the entity under investigation). In both, the precedent supplies a *destination* — a place, or a system — while the rule supplies a *criterion*; repeating the destination is following the surface knob, and the invariant is the criterion (or the actual fact of ownership) that made the precedent true in the first place.

Before repeating a routing decision by analogy: state the rule's criterion, apply it to the item at hand, and only then check whether the precedent's own driver still applies. If the two disagree, the precedent was an **exception** — name what made it one, in the same reply, rather than leaving the divergence implicit.

Before attributing an entity to a system by analogy (two systems share vocabulary — "OpenHands fork", "CodeAct format", "the same team built both"): that shared vocabulary is a *surface* match, not evidence of *ownership*. Run one cheap, direct check — grep the entity's own name/id in the codebase actually in scope, or ask which runtime owns it — **before** spending research budget inside the other system. A topical match is a hypothesis to verify, not a destination to reuse.

Concrete instance — routing (2026-08-19): a finished-but-parked plan for a **Core** artifact was routed to the org tracker because the two prior parked plans had gone there. The tier rule sends Core backlog to GitHub Issues under the `backlog` label ([[instruction-dev-queues]]); the prior two went to the tracker only because they needed **file attachments**, which the GitHub issue API cannot accept. The driver was a capability constraint, not the tier — and one user question ("why there and not the other venue?") exposed it. The rule had been read in the same session; it was the analogy, not the ignorance, that produced the wrong venue.

Concrete instance — ownership attribution (2026-08-19): investigating a block-parsing defect in one internal agent platform's coding agent, a research agent was spawned into a **second, unrelated** internal platform — a different codebase, different team — solely because a project-local memory leaf about that second platform's layout pattern-matched on shared vocabulary ("same upstream framework fork, same structured-output block format"). The agent's actual code was never checked against the second platform's runtime before the spawn. The user caught it directly, naming the mismatch by project. A single local grep for the entity's own identifiers inside the actual project in scope immediately confirmed every reference lived in that project's own tree — the second platform was never involved. The misdirected agent was stopped and re-spawned correctly scoped. The fix that would have caught this before spending any research budget: the one-grep ownership check above, run *before* reaching into a differently-scoped memory leaf.

### A precedent may live in the artifact's own thread, not just the live dialogue

A cited precedent need not reach you through the live conversation to be binding. When the task is tracked in a ticket, PR, or review thread you are actively managing, another participant's comment in that thread — a suggested reproduction path, a workaround, a diagnosis, or a link to authoritative reference documentation (an API spec, a Swagger/OpenAPI page, an internal guide) — is exactly as load-bearing as something the user says out loud, and just as easy to miss if you re-read the thread only for status, not for prior proposals. Before devising your own alternative approach to a blocker tracked in such a thread, re-read the full thread for an already-suggested path from **any** participant, not only the user, and try that path before inventing a new one — including a documentation link: read the actual spec before falling back to empirical trial-and-error (guessing behavior from response codes, probing routes blind) as your own substitute investigation.

Concrete instance (2026-09-03): a comment on a tracked ticket from a third party suggested reproducing a bug through a specific existing entry point (a web form). Before working through that specific path, several rounds were spent devising alternative one-off approaches (a hand-written client mimicking an internal auth exchange, with a hardcoded client secret) — the already-suggested path was investigated only after the user pointed back at it. The thread itself, not only the live dialogue, was the source of the missed precedent — user correction 2026-09-03.

Concrete instance (2026-09-17): a ticket comment explicitly linked the service's Swagger/OpenAPI documentation as the source for its API surface. Instead of reading it, several rounds were spent empirically probing undocumented endpoints by guessing at HTTP status codes — including two false-positive 200 responses that turned out to be the frontend SPA's HTML shell, not real API responses. Only after the user pointed back at the linked documentation ("почему ты сам не сходил не посмотрел документацию, ссылку на которую явно привёл...") was the actual spec fetched and read, immediately surfacing two richer endpoints unreachable by probing alone. A linked spec/API doc is exactly as load-bearing as a linked reproduction path — user correction 2026-09-17.

### The precedent may be implicit — a repeat/extend task carries its own baseline

The precedent need not be user-cited to be load-bearing. When the current task **repeats or extends** measurement/analysis work (another model, period, basket, cohort) inside a ticket that already holds prior runs, the prior run's artifacts — its output tables, scoring script, result comment — **are** the precedent. Read them *first*, before any first-principles investigation of "how is X measured / where does this number come from / what mechanism produces it here". The last run already answers those in its own output.

Signal you skipped this: you find yourself grepping product code for a billing/metric source, probing ACLs, or theorizing about a mechanism to answer a "how was this measured **here**" question that a prior run in the same ticket already answers. Reading the last run's output collapses the question in one look — field names, the method, and the exact value to reproduce-and-validate against. (Concrete instance: a past cost-measurement ticket — the prior `replay100` table + its plan doc show the whole method at a glance: per-cid `total_input_tokens`/`total_output_tokens` persisted by a small runner patch × `/v1/models` price → mean `$1.437 ≈ $1.44` anchor. The patch is *why* the tokens exist; a clean-image rerun silently drops them. First-principles ACL probes and family-contamination theories all melted once the prior table was read.)

## See also

- [[doubt-own-snapshot]] — the requirement-side twin (refresh your own source before doubting).
- [[workflow-debug-investigation]] — reference-baseline pass; a known-good run is a cited precedent.
- [[reasoning-and-task-solving]] — understand before acting.
- [[instruction-dev-queues]] — the tier→venue rule a self-invoked routing precedent must be re-derived against.
