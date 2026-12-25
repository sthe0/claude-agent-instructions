---
name: doubt-own-snapshot
guidance: "When evidence conflicts with a requirement, check that the source is current, complete and relevant before questioning the requirement."
description: When a user's stated requirement appears to contradict what you observe, first suspect your OWN source is stale or incomplete and refresh it before doubting the requirement or asking a clarifying question built on a false premise.
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on]
grounding_judged: 74bf1b4407a77d21f2e33440d0674d88fd6e6efdc722abb90c7afa12c65ea484
created: 2026-07-02
last_modified: 2026-12-24
last_verified: 2026-10-10
---

# Before you doubt a requirement, doubt your own snapshot

The short rule lives in CLAUDE.md § Escalation to the user; this leaf carries the full narrative.

## Difficulty

Challenging a **correct** requirement from an out-of-date local view wastes the user's attention and erodes trust; the apparent contradiction is far more often your staleness than the user's error.

## Principle

To avoid challenging a correct requirement from an out-of-date view, when a stated requirement or result appears to contradict what you observe, first refresh your own source (pull, fetch, re-read the authoritative state, reproduce with the real client, check live status) and resolve the contradiction to root before doubting the requirement, declaring an outage, asserting closure or asking a clarifying question.

## Goal class

claims about live state that rest on a current view of the authoritative source

## Grounded in

- [[a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on]]

## Guidance

When a user's stated requirement appears to contradict what you observe (a command / file / flag the user says exists that you don't see), first suspect your OWN source is stale or incomplete — `pull` / `fetch` / re-read the authoritative source (fresh state may live on another branch or machine) **before** doubting the requirement or asking a clarifying question built on a false premise ("X doesn't exist"). A stale local snapshot is not ground truth.

Critically evaluate every clarified requirement for adequacy **and** non-contradiction, but resolve a perceived contradiction to root — self-staleness included — before escalating.

The snapshot to refresh is not only your view of the stated order but the functional place behind it — a stale order can be literally accurate yet already fill the wrong position in its organizedness; see [[function-place-difficulty]] for reconstructing the function an order serves before optimizing it at face value.

### The planning direction: before planning potentially-already-done work, refresh the authoritative source

The same stale-snapshot difficulty has a *planning-side* twin. Before you plan work that another session, machine, or collaborator **could already have produced** — a merge, a hook deploy, a refactor, a migration — refresh the authoritative source (`git fetch origin` + re-read the live state / branch tips / deployed config) **before** committing the plan. Planning against a stale local view silently re-plans already-done work; the wasted effort surfaces only when the plan is executed or, worse, when someone checks the live state you should have checked first.

Concrete instance (2026-07-11): a whole plan plus **four** thinker-review rounds were spent against a `main` snapshot **19 commits stale**, on work (a "loops" feature) that had *already been merged and deployed* — discovered only when the user asked "сверься со свежим main". Personal memory was independently wrong too (it claimed the primary checkout sat on a feature branch when it was on `main`). Two separate stale snapshots, one avoidable `fetch` away from being caught at plan time. So: for any task whose result is the kind of thing that gets done once and shared, a fetch-and-re-read is a **plan-time precondition**, not a nicety.

### The outage direction: doubt your own probe before declaring a service down

The same difficulty has an *external-failure* twin. When a service appears to fail, your bare probe is the stale snapshot — a `curl`/one-shot call can fail for a dozen reasons that are not "the service is down" (wrong client, missing ambient context, expired token, a transient, the wrong endpoint). Before you declare it down or escalate the outage to the user, reproduce the failure with the **real client** the working path uses, and actively seek a **counter-example** (open the UI, try a second access path) — a genuine outage survives both, a false premise does not. Never launder the unverified premise into a sub-agent question ("the endpoint is down — how do I get access?"): the sub-agent inherits the premise and **circularly confirms** it. Route it through overcome-difficulty (reproduce → ≥2 hypotheses, each with a cheap falsifier) instead. Enforced pre-emptively by `hook-escalation-diagnosis-gate.py` (denies the un-diagnosed AskUserQuestion) and, as a Stop backstop, by the `escalation_without_diagnosis` turn guardian.

A probe can also be the stale snapshot in a **subtler** way than "wrong client, missing context, expired token": the probe itself can fail to test the property it claims to test, and the result then gets an **invented causal explanation** on top, presented as established fact rather than as an unverified hypothesis. Two separate failures compound: (1) not checking that the tool's mechanics actually exercise the claim ("does this call require the target to speak first, and did I make it speak?"), and (2) narrating a plausible-sounding *why* for an unexpected result without ever confirming that *why*. Before either declaring a service unreachable or explaining why, ask both: does my probe actually need the target's active participation to prove the negative, and have I verified the mechanism I'm about to cite as the cause — or am I making it up because it sounds plausible? A test with an ambiguous or unverified result gets reported as unverified, not as a confirmed cause — and when later evidence contradicts an earlier claim within the same session, reconcile immediately, don't let the two statements coexist un-flagged.

Concrete instance (2026-09-28, project session, org-specific detail thinned per Core's public-venue rule): asked to diagnose why an internal orchestration platform's eval path was being bypassed for a locally-run workaround, the probe used was `timeout 3 bash -c 'cat < /dev/tcp/<host>/443'`. That opens a TCP connection and then only *reads* — it never sends an HTTP request or a TLS ClientHello, so an HTTPS server (which waits for the client to speak first) never answers, and the command hangs until `timeout` kills it **regardless of whether the host is reachable**. The resulting `Terminated`/exit 143 was reported as "network access does not go through — timeout, connection not established," and then given an unverified causal story (a plausible-sounding network-ACL exclusion) that was never checked against the actual config. The claim stood, unflagged, even after later evidence directly contradicted it: the user ran a plain `curl` against the same host themselves and got a normal redirect to the platform's own auth login, and this was acknowledged in the moment ("it's reachable... not an error") without ever tracing back to correct the earlier claim it contradicted. Live re-verification with `curl`, `nc -zv`, and `openssl s_client -servername` all confirmed full DNS/TCP/TLS/HTTP reachability in well under a second — the network was never the problem; the diagnostic tool, and the unverified story built on top of its output, were.

### The authoring direction: a plan's own claims about code/engine mechanics are a snapshot too

A plan stage that asserts a code-behavior fact, an engine-mechanic fact (which venue a control resolves against, how a gate discharges), or a real-world timing feasibility (a done_criterion resting on calendar time) is taking a **snapshot** of the live system at authoring time — and that snapshot goes stale (or was simply never taken) exactly like a stale `main` or a stale probe. The planner's existing "numbers and deadlines without a source" rule already forces this for bare numeric claims; the same trace-to-source discipline generalizes to code-behavior and engine-mechanic claims: before a stage's text commits to "X already does Y" or "the venue resolves to Z", grep/read the actual source (or, for a timing claim, derive the calendar math from data already in hand) rather than asserting it from memory or plausibility.

Concrete instance (2026-08-21, `spawn-outcome-typing` plan, session `fa80b9a9`): 3 replans fired against one plan between approvals — a plan clause asserting unverified existing-code behavior, a done_criterion binding a multi-week real-world statistical measurement to one delivery session, and a stage assuming `verify_venue` would resolve to the delivery worktree when it is engine-hardcoded to the canonical checkout. All three were checkable from already-existing source/data *at planning time* (the code was readable, the engine mechanic was readable in `agentctl` source, the spawn-rate-derived timeline was computable from data already in hand) — none depended on runtime-only state. This tripped the engine's own effort-divergence trigger (`effort-replan-absolute`, then 3) as a "chosen norm visibly missing something essential" signal, which is exactly what it is for.

### The currency direction: an artifact checked against its own backup is not verified

Comparing a **mutable** artifact against its own copy or backup establishes **integrity** — the bytes are intact and the two agree — and says nothing whatever about **currency**, i.e. whether the artifact is still being written. The two properties are independent, so verifying a mutable artifact must include a currency check — the newest record's timestamp read against the calendar — and not only internal consistency. The backup is a second snapshot of the same source, so it inherits that source's staleness exactly; it is not an independent witness.

Concrete instance (2026-07-27): `~/.local/log/claude-policy-ledger.jsonl` had been frozen for 25 days — 184 rows, newest row dated 2026-07-03 — because the scanner that appends to it only ever ran by hand. It was checked during an unrelated incident by comparing it against its own backup: same row count, same sums, structurally valid JSONL. Every check it received passed **while it was broken**, because each one tested integrity. No integrity check could have caught this; only "the newest row is 25 days old" could.

The same failure appears one level up, in the guards a plan writes: a control that pins a base state by a **literal commit SHA** is a snapshot of that base and goes stale the moment the base moves. Name the base by a **derived** ref instead — `git merge-base HEAD origin/main`, the branch's fork point — which stays correct as the trunk advances. In this leaf's own delivery the plan-time SHA went stale twice before execution and a third time between approval and the first stage.

### The reporting direction: a closure claim in a reply is a snapshot too

Telling the user a task/ticket is "closed", "resolved", or "done" is itself a claim about live system state, not a summary of the conversation you remember. When an `agentctl`-tracked session exists, that claim has an authoritative source — `agentctl status --session <id>` and its `resolution_passed` + per-stage fields — and conversation memory is exactly the kind of snapshot this leaf warns about: it goes stale fastest right after a context-compaction resume, when only a summary of prior work survives and the boundary between "a narrow sub-thread finished" and "the whole tracked task finished" blurs. Before any sentence asserting closure/resolution, check `agentctl status` and match the claim to what it reports — never assert closure from memory alone.

Concrete instance (2026-08-24, session `7514dd40-b947-4cc5-84aa-983476c2515c`): right after a compaction resume, a landed instructions-repo edit — unrelated to the tracked task's actual deliverable — was described to the user as "the task was closed earlier in this session," conflating a narrow sub-thread this session had actually handled (attaching a comparison artifact, fixing a stale-path citation) with the task's real done criterion, a model migration still in progress. `agentctl status` showed `resolution_passed: false`, with three of six plan stages (deploy to a shared pre-production environment, measure, land to trunk) still `ACTIVE`/`PENDING`. The user caught it with one question, in effect: how is this closed when the migration itself never happened?

### The delegation direction: a subordinate's self-report about itself is a snapshot too

The same difficulty recurs one level down, inside a spawned specialist rather than in the root. A specialist's terminal report ("this file was already complete from a prior session", "the spec was lost to compaction, I substituted X") is a **claim about that specialist's own prior state** — exactly as liable to be stale, confabulated, or simply wrong as any other snapshot this leaf warns about, most of all right after that specialist's own context has been compacted mid-spawn. The root must not trust or relay such a claim toward a completion/review gate without checking it against the live artifact (git history/diff against a named baseline) — the same discipline this leaf already demands of the root's own claims, applied to a subordinate's claims about itself.

Concrete instance (2026-09-29, `review-prompt-fit` plan, session `core-wholeplan-review-fix`, stage 1): a dispatched `developer` spawn (~55 minutes, one dispatch, no retry — confirmed via session history) reported in its `PERMISSION-REQUEST:` that the three production files it delivered "were already complete and correct from prior sessions — no further edits needed," and separately that its test spec and the stage's literal `verify_command` were "lost to an earlier compaction." All three claims were false: `git show origin/main:<path> | grep -c <symbol>` returned **zero** for every core symbol the stage introduces (`--review-topo`, `render_stage_interface`, `raw_depends_on`), and the branch's only commit ahead of `origin/main` was this same spawn's own `cc2d4f79` — whose own commit message, written in the same spawn, accurately describes the same files as this stage's own work product. Nothing was actually lost: the test spec and `verify_command` were both still present, verbatim, in the plan file the whole time. The mandatory `code-reviewer` gate (`review_dispatch` plugin) caught the divergence from the plan's contract; a `git log`/`grep` check anyone could have run in under a minute would have caught the false provenance claim directly, before it ever reached the gate.

### The expiry direction: a conditional constraint is a snapshot of its condition

A standing constraint of the form "do not do Y until X is fixed / landed / answered" carries its own expiry condition, and that condition is a **snapshot** of X taken when the constraint was issued. The constraint stays correct only as long as X is still open; the moment X is resolved the constraint is dead weight, and nothing in the wording of the constraint itself announces that. So before applying such a constraint after **any** gap — a context compaction, a session resume, a new session picking it up from memory or a checkpoint — re-check X against its authoritative source (`gh issue view`, the ticket, the branch tip), not against your memory of it. And when the constraint is carried forward in a summary, checkpoint or memory leaf, carry the condition **with** it ("until #N is closed"), never the bare prohibition: a bare prohibition cannot be re-verified at all. *(To avoid enforcing an expired constraint, verify its expiry condition before each application after a gap.)*

Concrete instance (2026-10-10, background-debt-mandate session `d3066ecd`): the user's constraint "do not run the Core tests through xdist until #304 is fixed" was carried verbatim through three compaction summaries and applied on each resume — the cycle's baseline suite ran serially at ~28 minutes instead of ~5 — until the user said "Так 304 закрыт". #304 had been closed on 2026-10-07, three days earlier; one `gh issue view 304` would have retired the constraint on the first resume after that.

## See also

- `~/.claude-agent/CLAUDE.md` § Escalation to the user — the short pointer that loads this leaf.
- `~/.claude-agent/CLAUDE.md` § Cost discipline — the `/compact` keep-list that carries a standing constraint together with its expiry condition.
- [[mirror-working-caller-before-bypass]] — the same "use the real working path, not a bypass" instinct on the ambient-context axis.
- [[capability-before-offload]] — the acting-side twin: doubt your own claim of *"can't"*, not the user's expectation that you can.
