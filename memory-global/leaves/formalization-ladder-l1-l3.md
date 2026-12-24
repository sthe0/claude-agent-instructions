---
name: formalization-ladder-l1-l3
guidance: "Choose evidence to fit the claim. Distinguish provenance, reproducible calculations and formal proof. Check coverage separately."
description: The L1-L3 formalization ladder for a reasoning/research deliverable — a criterion for when to climb and an explicit L3 refusal criterion — plus the honest enumeration residual the claim-provenance ledger cannot close.
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:a-proof-assistant-checks-the-validity-of-formal-inference-steps-not-the-truth-of-an-empirical-measurement, regularity:a-judgement-call-contains-a-decidable-sub-decision, regularity:agentctl-ledger-gate-statement-text]
grounding_judged: 39e3ad44a8104fea24219903017564fa542fb9fd9c327e2395f7890e8740c141
grounding_override: "user-approved 2026-11-03: the judge finds part of the rule ungrounded (L2 numeric recompute, and why a model rather than a regex finds the claims); the remaining grounds cannot be removed and no non-thin regularity covers the gap under the r11 revision rules, so the defect is recorded rather than papered over; the repair is a per-clause split of the leaf or a new regularity, tracked as a follow-up issue."
type: reference
created: 2026-07-14
last_modified: 2026-12-24
last_verified: 2026-07-28
---

## Difficulty

A reasoning/research task can be "verified" at wildly different depths, and both extremes fail. Verify too shallow — accept prose because it reads confidently — and fabricated claims (a decision, a judgment, a number invented by proximity and presented as fact) ship as conclusions. Verify too deep — reach for LEAN / calculus of constructions / combinatory logic on an *empirical* claim — and effort is spent trying to prove the unprovable: a load or cost measurement has no formal derivation to check, so a proof engine adds ceremony without adding grounding. Without a stated ladder *and a stop rule*, the agent oscillates between ungrounded confidence and over-formalization, and cannot say which rung a given claim actually needs.

## Principle

To verify a reasoning or research deliverable at the depth it needs, ground every load-bearing claim in a closed claim ledger (L1), recompute numeric derivations from their measured inputs (L2), and refuse full formalization (L3) for empirical claims such as load, cost or latency measurements; leave the discovery of which claims are load-bearing to the model, not to a regex.

## Goal class

proportionate verification depth of reasoning and research deliverables

## Grounded in

- [[a-proof-assistant-checks-the-validity-of-formal-inference-steps-not-the-truth-of-an-empirical-measurement]]
- [[a-judgement-call-contains-a-decidable-sub-decision]]

## Guidance

Treat formalization as a three-rung ladder. Each rung names **when to climb to it** and, for the top, **when to refuse**.

**L1 — bookkeeping / type-check (the claim ledger). ~80% of the value; always, for every reasoning/research deliverable.** Every load-bearing claim — a **decision** or **judgment**, not numbers only — must be grounded (`axiom`, cited to a source), derived (`derivation`, from other recorded claims), or explicitly marked (`assumption`). The deliverable is not resolved until the ledger *closes*: no free claim presented as fact, and every enumeration candidate the cross-check raised is recorded or dismissed. This is the Curry-Howard framing — a fabricated ("додуманное") claim is a **free variable in a term asserted to be closed**; closure is the type-check, and it is decidable and LLM-free once the claims are typed. Arm it at `classify --deliverable-kind reasoning|mixed`. **An `axiom` grounded in an external run or artifact must cite an *openable* reference** — the run/graph URL plus its terminal status, and, for a failed-but-salvaged run, the recompute method that recovered the number — not merely name a source. A ground the reader cannot open is indistinguishable from a fabricated one, so an unlinkable external axiom does not close the ledger; a failed run whose number was recovered off-graph reads as "all green" unless the failure and the salvage are stated. This grounding requirement has three delivery-side specializations that inherit it: the tech-writer exposition rule (link the evidence under every conclusion), the `tracker-management` rule (publish every relied-upon run's URL + status in the ticket), and [[long-job-monitoring]] step 0 (cite the run in the durable artifact, not only the launch chat).

**L2 — decidable re-computation. Climb here for a numeric derivation.** Recompute the number from its measured inputs and show the formula plus the inputs, so a reader re-runs the arithmetic. Applies only where a claim *is* a derivation from measured quantities (e.g. quota tokens/hour from λ and window). It does not apply to a judgment or a raw measurement — those are L1 axioms, grounded by citation, not by recomputation.

**L3 — full formalization (LEAN / CoC / combinatory logic). Rare; climb only for a genuinely formal derivation whose inference-step validity is in doubt.** LEAN's real surplus is checking that each inference step in a **formal** derivation is valid — it is *orthogonal* to grounding an empirical axiom. **Explicit refusal criterion: empirical claims — load, cost, latency, quality measurements — are NOT formalizable; do not lift them to L3.** A proof assistant cannot make a measured 0.737 or a $42–50k/mo estimate "more true"; the truth of an empirical axiom rests on the measurement, which L1 grounds by citation. Refusing L3 on empirics is the discipline that prevents the over-formalization failure mode: a ladder without a stop rule invites proving the unprovable.

**Why regex enumeration was rejected.** A regex over the deliverable text is a *formal proxy* that swaps the substantive enumeration of decisions and judgments for surface matching — it "types" strings, not claims. It would report closure on syntax while missing a load-bearing judgment phrased in prose the pattern never anticipated, and flag innocuous matches as claims. Enumeration of what is load-bearing is **perception** (the model's job), not a lexical rule; mechanizing it as regex is the crutch this ladder refuses. The mechanized part is the *closure type-check over already-typed claims* (L1), not the discovery of which sentences are claims.

**The honest enumeration residual — the blind spot Layer B discipline still owns.** The advisory-blocking cross-check (an independent second reading that raises decision/judgment candidates, each of which must be dispositioned) **narrows** enumeration; it does not **close** it. Four residuals survive, and none is caught by structure:

1. **Recall < 100%.** A claim that neither the author nor the independent cross-check surfaces still escapes — the cross-check widens recall, it does not guarantee it.
2. **DECOY.** A load-bearing claim added only to clear the `count > 0` check while the real claims are (wrongly) marked non-load-bearing passes the structural gate — structure counts claims, it does not weigh their loadedness.
3. **Junk-reason dismiss.** A raised candidate can be dismissed with a meaningless reason; the reason string is free text and **cannot be content-checked** — that is perception. The resolve observer surfaces dismiss reasons for audit but cannot guarantee their honesty.
4. **Perception ceiling generally.** Every step that decides *what is load-bearing* or *whether a reason is honest* is the model's judgment; the mechanism can force the questions to be asked and recorded, never that they were answered truthfully.

Name these as the enumeration-honesty blind spot that the coordinator's own discipline (not the mechanism) must cover. The mechanism's guarantee is narrow and real — closure over the *typed, recorded* claims is fail-closed — but it is not a guarantee that the claim set is *complete* or *honestly dispositioned*.

## See also

- `skills/specializations/planner/SKILL.md` § Numbers and deadlines without a source — the numeric special case (L2) this ladder generalizes to every load-bearing decision/judgment; and its `policy.md` detail.
- [plan-activity-ontology.md](plan-activity-ontology.md) — element 7 (refutable principle: source / confidence / refutation), the per-claim grounding shape the ledger records.
- `CLAUDE.md` § Verify the right axis — arms the reasoning-deliverable provenance gate at `classify --deliverable-kind reasoning`; `scripts/agentctl/README.md` § ledger — the L1 closure mechanism.
- [[question-provenance-gate]] — the plan-approval-axis twin of this resolution-axis ledger: the `premise` plugin applies the same rule/perception split (recorded questions dispositioned = form; which questions exist = perception) at plan_approval, and inherits this leaf's RECALL<100% residual verbatim.
