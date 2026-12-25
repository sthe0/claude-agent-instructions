---
name: ask-user-question-split-turn
guidance: "For gated plan approval, present the agreed version through the supported channel and verify its delivery evidence before asking for approval."
description: The plan-presentation delivery gate — the essence rendering must land as a completed turn's final message bound to plan_sha256 before cmd_approve, scoped by a fail-open classifier to the ask it identifies as the approval ask; hook-plan-delivery-gate.py enforcement, its two-prover split, its second (replan_diff) receipt kind and DIAGNOSING carve-out, and its residuals. (The former universal AskUserQuestion turn-split is retired — the client render bug it worked around is fixed on 2.1.216.)
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/hook-plan-delivery-gate.py
type: feedback
created: 2026-07-14
last_modified: 2026-12-24
last_verified: 2026-08-27
---

## Difficulty

Plan approval must prove an *act of presentation* actually occurred: the plan's essence rendering has to reach the user as a completed turn's **final** message, bound to the exact plan version, before `cmd_approve` may pass. Delivery is observable ONLY by a hook — agentctl never sees a transcript — so the approval gate needs a hook to PRODUCE the proof and `cmd_approve` to CONSUME it, or a plan can be "approved" with nothing shown.

> **Historical note (2026-07-21).** This leaf formerly also carried a *universal* AskUserQuestion turn-split: on clients up to v2.1.211, same-turn text preceding a tool call could be dropped from render and transcript, so every confirmation ask had to be deferred to its own turn behind a `sleep 2` timer, enforced by dedicated turn-boundary and answer-delivery hooks. That client behavior was **re-measured false on client 2.1.216** (2026-07-21) — text preceding a same-turn tool call now renders and persists — so the universal split and those enforcement hooks were **retired**; see [claude-code-drops-pre-tool-call-text.md](system-knowledge/claude-code-drops-pre-tool-call-text.md) for the forensic history. An ask may now share its turn with preceding text and tool calls. What remains live — and what this leaf now documents — is the **plan-presentation delivery gate**, which is grounded on receipt-binding to the plan version, not on any client render behavior.

## Regularity

Delivery of a plan's essence is observable only to hooks, because only hooks receive a transcript_path and agentctl never sees a transcript. hook-plan-delivery-gate.py stamps a source=hook delivery receipt bound to plan_sha256 only when it positively verifies that the registered essence landed as the final assistant message of a completed turn, strictly after the receipt that registered it; cmd_approve requires that stamp. The check applies only to an AskUserQuestion that advisor.judge_approval_ask classifies as the plan-approval ask; when the classifier is absent, slow or malformed, is_approval_ask resolves to False and the hook allows the call without stamping. A second receipt kind, replan_diff, is stamped by the same hook for asks carrying the literal marker [authorize-replan], and a refinement or no_change diff applied at node DIAGNOSING with a complete difficulty record needs no presentation. The gate shows that those exact bytes landed bound to that plan version; it does not show that the essence is meaningful, faithful to the plan, or read. The former universal AskUserQuestion turn-split was retired after the client behavior it worked around was re-measured false on client 2.1.216.

## Given

Given from code: `scripts/hook-plan-delivery-gate.py`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

cmd_approve passes for a plan whose essence was registered but never emitted as the final message of a completed turn; or the hook stamps a delivery receipt on a fail-open allow; or the client drops text preceding a same-turn tool call on 2.1.216 or later.

## Guidance

**The plan-presentation two-turn flow is still required** — but for a structural reason, not a render bug. The delivery gate can only observe the essence as a terminal block of a *completed* turn, so the approval ask must fall in a separate, later turn: register the essence (`present-plan --kind essence`), arm a `sleep 2` timer in that same turn, emit the essence as that turn's **final** message, and open the next turn directly with the approval `AskUserQuestion`. Receipt-binding to `plan_sha256` is what forces the split.

### Machine enforcement — what the delivery gate actually checks (and what it does not)

- **Scope — a classifier, not every ask at the node.** The receipt/freshness/delivery/marker checks below apply only to an `AskUserQuestion` that `advisor.judge_approval_ask` identifies as the plan-approval ask — **not** to every `AskUserQuestion` raised at node `PLAN_READY`. A second coordinator-supplied "this is the approval ask" marker was considered and rejected: the coordinator supplying it proves only that the coordinator SAID this is the approval ask, never that it IS one, so the classifier is a fail-open model judgement over the ask's own text instead.
- **Fail-open direction — load-bearing.** On any absent, slow or malformed classifier call, `is_approval_ask` resolves to `False` and the hook short-circuits to an unverified ALLOW: an unavailable classifier can only WIDEN what is allowed through, never deny a question the user needed answered. This is safe only because the irreversible act it protects — recording approval — stays fail-**closed** one layer down: `main()` stamps a delivery receipt only when `gate_decision` returns `delivery_verified=True`, never on a fail-open ALLOW, and `cmd_approve` refuses without that stamp regardless of what the hook let through. See [ADR-0006](../../docs/adr/0006-premise-invalidation-scope.md) invariant 4. Escape: `AGENTCTL_PLAN_PRESENTATION=0` disables the classifier entirely (kill-switch also reachable as `CLAUDE_APPROVAL_ASK_SEMANTIC=0`).
- **Delivery check** (`hook-plan-delivery-gate.py` + the `PlanPresentation` receipt), once an ask IS classified as the approval ask: the registered essence rendering must have landed as a COMPLETED turn's **FINAL** assistant message — terminal at BLOCK granularity, strictly after the receipt that registered it — bound to the current `plan_sha256`. On positive verification, and **only** there, the hook stamps a `source=hook` delivery receipt; `cmd_approve` requires that stamp. This is a DELIVERY guarantee, grounded on the receipt binding to the plan version, not on any client render behavior.
- **NOT machine-checked (perception):** that the rendering faithfully renders the plan, and that the essence is genuinely self-contained. tech-writer authors these; the thinker's plan-review checks them. Describing either as enforced is a defect — do not repeat it.

**What the two-prover split DOES close** (least obvious, easiest to dismantle by accident): delivery is observable ONLY by the hook — only hooks receive a `transcript_path`; agentctl never sees a transcript. So the hook PRODUCES the proof (a stamp bound to the plan version + rendering) and `cmd_approve` CONSUMES it (`plan_presentation_blockers` requires both a bound receipt and a bound stamp). Therefore `present-plan` → never emit → `approve --by user` FAILS: no ask fires, so the hook never runs, so nothing stamps, so approve refuses. Two properties hold it up, both easy to erode: (i) **ALLOW != VERIFIED** — the hook stamps only on positive verification, never on a fail-open ALLOW, or it would manufacture the proof it exists to demand; (ii) the only remaining path to approval-without-delivery is the explicit, audit-logged, per-plan-version `confirm-delivery --by --note` escape (it exists because a refusal with no reachable exit trains bypasses — experience leaf `2026-07-09-gate-must-execute-what-it-attests`). An escape used routinely rather than exceptionally is the signal to fix the hook, never to widen the escape.

**A second receipt kind now backs the same hook: `replan_diff`.** `hook-plan-delivery-gate.py` carries a SECOND, independent certificate path, guarded by its own cheap prefilter (`_has_marker_option(tool_input, AUTHORIZE_REPLAN_MARKER)`, an ordinary dict walk with no state/transcript I/O) so an ask carrying none of the literal marker `[authorize-replan]` — every ordinary ask — pays nothing beyond it. Past that marker, the hook stamps a `PlanPresentation(kind="replan_diff")` receipt the same way it stamps `essence`: the rendering (a proposed non-substantive edit to an already-approved plan) must have landed as a completed turn's final message before the marked ask fires. This backs `gates.replan_authorization_blockers` (`agentctl/README.md` § Replan authorization), the write-side twin of this leaf's read-side gate — an approved plan must not *change* without the user any more than it must not *execute* under a stale reading of itself. Essence wins precedence when both are simultaneously stampable. The escape mirrors this leaf's too: `confirm-delivery --kind replan_diff` is the identical audited human override, and its docstring says the same thing this leaf's escape does — not a security boundary, audit-trail hygiene only.

One of that gate's three exemptions is a **DIAGNOSING carve-out**, not a second delivery path: a refinement or no_change diff applied while `state.node == DIAGNOSING` and the `Difficulty` record is complete (`declare`→`investigate`→`critique` all filled) needs no presentation at all. This is fully self-attestable by the coordinator's own `critique` call — it is the ORDER's own sanctioned repair route (CLAUDE.md already requires walking that three-step cycle before a corrected plan may even be authored), not a second, quieter way to edit an approved plan. State it plainly as such rather than implying a separate user act occurs at this specific gate; the discipline that keeps it honest is the difficulty-record's own completeness requirement, not this leaf's machinery.

**Three residuals the mechanism does NOT close — real limits, but not silent ones:**
1. **The essence has no lower bound.** `full` renderings get anchor-completeness checking; `essence` gets none, correctly — a summary is a summary. So registering "план готов" as the essence, emitting it, and asking for approval passes every machine check. The gate proves that AN ACT OF PRESENTATION OCCURRED and those exact bytes landed, bound to this plan version — **not** that anything meaningful was shown. It raises the floor from "nothing" to "whatever you registered"; that is a real gain and is not "the user saw the plan". Adequacy of the essence is perception (tech-writer authors, thinker plan-review checks).
2. **Delivery is not reading.** Terminal position in a completed turn proves the harness rendered the bytes, not that the user read them. That is the ceiling of any mechanical check available here.
3. **Classifier recall < 100%.** A genuine approval ask the classifier misreads as unrelated is not an unsafe approval — the fail-closed stamp requirement still catches it, surfacing later as a `confirm-delivery` escape when `approve` refuses for want of a stamp. The observable to watch is the rate of that escape: a rise means the classifier's recall, not the gate's safety, is what needs fixing.

## See also

- `CLAUDE.md` § Escalation to the user — the `AskUserQuestion`-mandatory mandate and the "unanswered question survives the turn" norm.
- [acting-without-asking.md](acting-without-asking.md) § Approved plan — the canonical two-acts plan-approval definition this gate enforces.
- [outcome-format.md](outcome-format.md) — the main-first shape of a final-message artifact.
- [ADR-0006](../../docs/adr/0006-premise-invalidation-scope.md) — invariant 4, the fail-open classifier / fail-closed approval-stamp pairing this leaf documents.
