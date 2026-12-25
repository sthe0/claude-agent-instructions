# Principles

The norm layer of the memory: generality-graded principles, each a norm ("to achieve X, do Y", where X
is its goal class) that follows from the regularities it rests on (ADR-0013; ADR-0001 § *Principle as
a concept with a generality gradient*). Each leaf carries `schema: principle/v1` — a statement at its
generality level (0 trivial → 3 cross-domain invariant), a goal class, a `grounded_in` link to the
regularities it rests on ([regularities/MEMORY.md](../regularities/MEMORY.md)), and a refutation
condition: a principle fails by not reaching its goal class, whereas a regularity is refuted by a
contradicting observation. Schema: [principle-leaf-schema.md](../principle-leaf-schema.md).

Sub-index of `memory-global/leaves/principles/`. Pointed at from `memory-global/MEMORY.md`. Not
auto-loaded by the harness. **Consumption:** at a plan's `refutable principle` element the planner
retrieves the relevant principle(s) to ground each stage (retrieval-augmented planning). Leaves MAY
carry an optional `domain:` tag (e.g. `domain: coordination`) consumed by
`record-experience.py search --domain`; untagged leaves match any domain filter (orthogonal to the
Level grouping below).

The chain is: experience leaf (`difficulty/v1`, generality 0) → regularity (`regularity/v1`,
knowledge) → principle (`principle/v1`, norm). The three sub-indexes stay physically separate; each
principle pointer below lists, after `←`, the regularities in its `grounded_in`.

## Level 3 — cross-domain invariants

- [Every result is critiqued against its declared result-image](result-checked-against-its-result-image.md) — Compare the actual outcome against the original criterion before accepting the work. Choose evidence proportionate to the task and consequences. ← `a-step-that-ran-is-not-thereby-a-step-that-worked`
- [A complete option space is generated from the functional ground](option-space-spans-axes-from-functional-ground.md) — Generate design options from the underlying difficulty. Vary independent axes and compare candidates against the same criteria. ← `options-recalled-from-known-mechanisms-cluster-on-known-axes`
- [A verdict covers the evidence domain it claims](verdict-covers-the-evidence-domain-it-claims.md) — Limit a verdict to the evidence the check actually covers. Identify anything that could not be observed. ← `a-probe-observes-only-the-domain-it-reads`, `a-two-valued-judge-absorbs-could-not-look`

## Level 1 — sibling-context rules

- [A review loop with a non-zero finding floor does not terminate by construction](review-loop-cannot-measure-its-own-convergence.md) — Use a bounded review process with an explicit decision at the limit. Spend thresholds alone cannot tell whether another round will converge. ← `incremental-repair-review-has-a-nonzero-finding-floor`, `a-review-reads-the-artifact-so-defects-in-its-fit-to-the-machinery-that-executes-it-stay-invisible-to-review`, `a-record-that-does-not-retain-the-variables-a-hypothesis-relates-leaves-it-unanswerable`, `effort-divergence-trigger`
- [A control over a non-hermetic read separates 'could not read' from 'failed'](a-control-over-a-non-hermetic-read-separates-unreadable-from-failed.md) — When a live check cannot observe its input, record the missing evidence. Bound retries on the same target and distinguish an outage from a defect. ← `a-non-hermetic-read-fails-independently-of-the-artifact`, `a-two-valued-judge-absorbs-could-not-look`
- [A gate on form is checked against the property it stands for](a-gate-on-form-is-checked-against-the-property-it-stands-for.md) — A gate that matches the form of an output (marker on the first line, byte-exact text) rejects correct work when the form drifts without the property changing. ← `a-format-varies-while-the-property-it-stands-for-holds`

## Level 2 — task-class rules

- [Choosing how to apply a specialist role](coordinator-executes-through-specialists.md) — Apply the specialist role inline when permitted. A separate process needs a suitable task, client support and authority to delegate. ← `root-direct-edits-accumulate-context-and-skip-review`
- [A judging artefact is executed before it judges](a-judging-artefact-is-executed-before-it-judges.md) — Exercise a proposed check safely against its actual interface and environment. Verify both an expected pass and a relevant failure. ← `a-controls-defects-surface-only-when-it-is-executed`
- [A shared resource's health is asserted relative to a pinned base](shared-resource-health-asserted-relative-to-a-pinned-base.md) — Compare a shared resource with a measured baseline under matching conditions. Separate pre-existing failures from changes introduced by the task. ← `a-shared-resource-moves-under-others-action`, `a-controls-defects-surface-only-when-it-is-executed`, `a-fix-at-the-failing-site-leaves-siblings-of-the-same-form`, `a-coordinate-shifts-while-the-content-it-addressed-stays`, `a-held-view-of-a-source-keeps-looking-consistent-after-the-source-has-moved-on`
- [A re-norming at principle level sweeps the class](renorming-at-principle-level-sweeps-the-class.md) — When correcting a general rule, check all relevant instances in the affected artifact. Record the reason for any exception that remains. ← `a-fix-at-the-failing-site-leaves-siblings-of-the-same-form`
- [Determinizing a specialist's behavior: a four-step recipe](specialist-behavior-determinization-recipe.md) — For repeated specialist decisions, identify the observable inputs, test the rule on edge cases and reserve judgment for the remaining ambiguity. ← `a-judgement-call-contains-a-decidable-sub-decision`
- [A control names a venue that outlives its last re-run](a-control-names-a-venue-that-outlives-its-last-rerun.md) — Choose a verification location that still exists when the check runs again after cleanup or landing. Test the reference from the final environment. ← `a-stage-control-is-re-evaluated-after-its-world-has-changed`, `a-coordinate-shifts-while-the-content-it-addressed-stays`
- [Delivered identity is established by content or ancestry, not by a coordinate](delivered-identity-is-established-by-content-or-ancestry.md) — Verify delivery by content or ancestry appropriate to the merge method. Recheck references when a branch, line number or commit changes. ← `a-coordinate-shifts-while-the-content-it-addressed-stays`, `a-shared-resource-moves-under-others-action`
- [A re-runnable control asserts a property that holds in every phase it is re-run in](a-rerunnable-control-asserts-a-phase-independent-property.md) — Test a durable postcondition when a check will run again later. Separate temporary preconditions and snapshots from the delivered result. ← `a-stage-control-is-re-evaluated-after-its-world-has-changed`
- [A recorded norm binds only through a trigger into the act it governs](a-recorded-norm-binds-only-through-a-trigger-into-the-act-it-governs.md) — When a known defect recurs, check whether the author sees the advice at the decision point. Automate the part that has a reliable observable condition. ← `a-recorded-remedy-is-absent-at-the-act-it-governs`
- [A spawned child inherits nothing the brief does not name](a-spawned-child-inherits-nothing-the-brief-does-not-name.md) — Verify the child's effective working directory, inputs, permissions and data boundaries. Pass required context explicitly within the approved scope. ← `a-process-boundary-carries-only-what-is-passed-across-it`
- [A defect seen in an artifact is fixed at its writer](a-defect-seen-in-an-artifact-is-fixed-at-its-writer.md) — Find the writer of an incorrect artifact. Correct the source, regenerate the output and check the other consumers affected. ← `a-generated-artifact-is-overwritten-by-its-writer`, `a-fix-at-the-failing-site-leaves-siblings-of-the-same-form`, `a-reproducible-cause-left-unnormed-fails-again-at-its-next-occurrence`
- [A child process shares its parent ambient root until isolated explicitly](a-child-process-shares-its-parent-ambient-root-until-isolated-explicitly.md) — Isolating a child configuration can prevent recursion and collisions. Check that the new root still supplies the required authorized settings. ← `a-child-process-reads-its-parents-ambient-root`
- [A mechanism is done when its consumers and its population are covered](a-mechanism-is-done-when-its-consumers-and-its-population-are-covered.md) — A mechanism that passes its own tests can still be unfinished: judge it against who calls it, who inherits it, and what it replaces. ← `a-mechanism-green-in-isolation-can-lack-consumers-and-population`
- [An action on shared state names its object and leaves others untouched](an-action-on-shared-state-names-its-object-and-leaves-others-untouched.md) — Identify the exact object and confirm ownership before changing shared state. Recheck the target and preserve other sessions' work. ← `a-name-from-position-or-an-empty-variable-designates-a-foreign-object`, `a-shared-resource-moves-under-others-action`
- [A generic failure symptom is traced to its cause before a remedy is applied](a-generic-failure-symptom-is-traced-to-its-cause-before-a-remedy-is-applied.md) — A generic error can have several causes. Gather evidence that distinguishes configuration, access, data and runtime failures before applying a remedy. ← `a-generic-failure-message-names-a-surface-shared-by-many-causes`
- [A metric is keyed and weighted to the decision it informs](a-metric-is-keyed-and-weighted-to-the-decision-it-informs.md) — A measurement whose unit, deduplication key or attribution does not match the decision it supports ranks the wrong remedies or detects nothing. ← `an-unkeyed-or-unweighted-total-misranks-the-decision-it-feeds`
- [A value written to an external channel is cleaned at emission](a-value-written-to-an-external-channel-is-cleaned-at-emission.md) — Check for sensitive values before sending arguments, logs or public content. A downstream refusal may still leave a copy in an earlier channel. ← `a-value-emitted-to-an-external-channel-persists-beyond-recall`
- [An assumed ambient facility is declared with a generic default](an-assumed-ambient-facility-is-declared-with-a-generic-default.md) — Identify which host facilities a tool assumes. Test the supported configuration and the behavior when the facility is absent. ← `a-tool-relies-on-facilities-its-authors-host-supplies-unasked`
- [A dependency's native guarantees are established before compensation is built](a-dependencys-native-guarantees-are-established-before-compensation-is-built.md) — Verify the dependency's guarantees for the installed version before adding a parser, retry or fallback. Recheck after an upgrade. ← `compensation-is-designed-from-the-observed-failure-not-from-the-dependency-guarantees`.

## Cases (case/v1)

Ground-truth cases the regularities were generalized from; each leaf names its `generalized_into` target and carries the source digest of the report it was distilled from.

- [Evocative sample label without provenance](cases/evocative-sample-label-without-provenance.md) — a findings report named data samples with labels implying properties never established. ← `a-probe-observes-only-the-domain-it-reads`
- [Pilot sample too small to claim the sign](cases/pilot-sample-too-small-to-claim-the-sign.md) — a direction-of-effect conclusion drawn from a pilot the full dataset later overturned. ← `a-probe-observes-only-the-domain-it-reads`
- [Pushed to personal branch is not landed](cases/pushed-to-personal-branch-is-not-landed.md) — a task counted as delivered while its commits sat on a personal branch only. ← `a-coordinate-shifts-while-the-content-it-addressed-stays`
- [Review loop shifting grounds never converges](cases/review-loop-shifting-grounds-never-converges.md) — successive revise verdicts rested on changing grounds; half the stages needed manual overrides. ← `incremental-repair-review-has-a-nonzero-finding-floor`
- [Static checks green, live run fails](cases/static-checks-green-live-run-fails.md) — the deciding stage was observable only in a live run that was not performed before success was reported. ← `a-step-that-ran-is-not-thereby-a-step-that-worked`
- [Tests cover resolved path, not raw readers](cases/tests-cover-resolved-path-not-raw-readers.md) — raw readers broke after a record change while the green suite exercised only the resolved view. ← `a-probe-observes-only-the-domain-it-reads`
- [Round-6 replan pair telemetry](cases/de614-round6-replan-pair-telemetry.md) — Two refinements served one agreed goal in this case. Check the actual program change, verification change and recorded effort separately. ← `an-unkeyed-or-unweighted-total-misranks-the-decision-it-feeds`
