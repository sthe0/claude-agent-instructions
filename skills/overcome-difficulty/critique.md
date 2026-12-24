## 3. Critique

Formulate the **essence** of the local mismatch — split it cleanly into two parts:

| | structured as | role on replan |
|---|---|---|
| **What matched expectation** | `--invariant-to-preserve` (repeatable) | each must reappear as a stage **condition/invariant** in the corrected plan |
| **What did not match** | `--difference-to-remove` (repeatable) | their presence requires a **changed means/method** in the corrected plan |

State concretely as `local fact → local expectation → local gap`. The split is recorded **structurally** (not just prose): the engine verifies *coverage* on `replan` — every similarity you name must be carried into some stage's conditions/invariants, and naming any difference forces a means/method to actually change. It does **not** author the item→stage mapping (that is your cognition); it only checks the dataflow lands.

Before concluding a difficulty is intractable or that the only options are costly, restate the **functional ground** (the underlying desired-vs-actual, stripped of any framed mechanism) and enumerate the **simplest primitive** that removes it — especially one already demonstrated in code/artifacts you've read. Mechanism-fixation (solving "can API X pin the path?" instead of "how do I get real data to a controlled path?") is a common way investigation declares a false dead-end.

<!-- Language exception: обеспечение/знание-о-материале/целеполагание are the settled SMD source-ontology terms named here; preserved verbatim for traceability. -->
**Route the fault — `--failure-address` (which обеспечение was inadequate).** A затруднение is overcome by fixing its **обеспечение**, and the critique must decide which kind proved inadequate: **resource обеспечение** (`resource`) — the материал/средство, your model of what you were transforming, was wrong; or **normative обеспечение** (`normative`) — the норма/способ, the целеполагание itself, was wrong (the goal, or the norm you set to reach it, was inadequate). «Норма — тоже ресурс»: these are two special cases of ONE act, both reducing reflexively to знание — NOT an is/ought (`сущее`/`должное`) tag (that v3 typing was rejected, ADR-0004 §R2). Where routing genuinely does not apply, say so explicitly with `not_applicable`; do not leave it unset, as the closure gate (`gates.failure_address_blockers`) blocks `replan` on a bare omission so the routing is DECIDED rather than silently skipped. A `normative` critique must also name the norm that failed with `--norm-target` (repeatable: `stage:<n>` of the current plan, or a norm file under a linked worktree, a memory root, `skills/` or `plans/`), and the closing replan must name each file target in the `renorms` of a stage that edits it — otherwise it is refused, and `--normalization-waiver` is refused for a record carrying targets.

Then derive a **replanning task** for the root coordinator. The task must name:

- Which stages of the current plan are affected (refine / rebuild / drop / merge / insert).
- New done criteria for each affected stage.
- Updated means and resources per affected stage — ready / obtain via task / ask user — and new executors if means change.

End with one explicit sentence: **"Replanning task for the root: …"**.

Record it: `agentctl critique --session <id> --functional-ground … --replanning-task … [--invariant-to-preserve …]… [--difference-to-remove …]… [--failure-address resource|normative|not_applicable] [--norm-target stage:<n>|<file>]… --cause-category <category> --machinery-induced true|false --mechanism <registry id|none> --functional-place <place|none> [--cause-note …]` (the former Cyrillic spellings are still accepted as aliases). The four cause flags are required: the members come from `scripts/lib/telemetry/tables/` (`other` needs `--cause-note`; a machinery-induced cause takes its place from the registry entry of its mechanism; `--mechanism none` when the cause was not the agent system's own process). `--norm-target` is required with `normative` and refused with the other addresses. In the new plan, give each file target a re-norming stage with `renorms = ["<abs path>"]`; the edit is owed (`pending_renorms`) until the file's bytes change — the stage cannot pass, and `verify-final` / `resolve` refuse, while it is open. This completes the diagnosis; one closure act remains before `replan`.
