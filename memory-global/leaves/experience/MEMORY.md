# Global resolved-task experience

Find the underlying difficulty below. Each pointer gives current advice. Check the dated contexts for evidence before reusing a workaround. New records appear under monthly headings until the next review.

**By date.** Search filenames here for `YYYY-MM-` or `YYYY-MM-DD-`. To find a later occurrence, search the dated `###` headings inside the leaves.

## Order, scope and agreement

- [Use the actual presentation artifact when approval depends on its content. Check whether formatting or retyping changed the version shown.](2026-08-26-plan-delivery-gate-exact-content-match.md)
- [Agree on what can be verified now and what requires a later observation window. Never label an unmeasured improvement as demonstrated.](2026-08-22-acceptance-carveout-for-multiweek-measurement.md)
- [When effort diverges, check the replan decision and who may make it. Continued work, a scope change and abandonment have different conditions.](2026-08-17-diagnosing-has-no-exit-to-the-customer.md)
- [Map every requested outcome to a plan step and a check. Compare the complete plan with the original order before presenting it.](2026-08-05-scope-substitution-at-plan-authoring.md)
- [Use existing authority for in-scope work. Before deferring to the user, identify the missing decision and which timeout actually controls the operation.](2026-08-05-deferring-ask-gate-and-the-binding-timeout-layer.md)
- [For a managed approval, present the actual version under review and bind the response to it. Verify delivery through the active channel.](2026-07-18-plan-presentation-two-act-delivery-gate.md)
- [Before claiming user acceptance, check what the user actually observed. A thank-you, a pause or a pushed diff alone cannot confirm the result.](2026-05-25-resolution-gate-confirm-before-record.md)
- [Surface changes to architecture or scope before implementation. Explain the consequence of a new configuration file and check it against the agreed result.](2026-05-24-silent-architectural-decision-config-as-file.md)

## Plans, dependencies and replanning

- [Apply the relevant precedent while writing the check. If an advisory appears inapplicable, verify the difference in this case before dismissing it.](2026-10-12-stage-control-recorded-norm-not-mobilized.md)
- [Inspect review candidates and stage outcomes. If all stages are settled, next-stage can advance from PARTITIONED without manual state edits.](2026-10-12-replan-gate-machinery-wedges-correction.md)
- [If review changes the intended result, reconcile it with the agreed acceptance criteria before judging the delivered change.](2026-07-23-expected-image-stale-vs-codereview-normative-reconcile.md)
- [Premise gate blocking replan after a verify_command change? Standalone question-enumerate is retired. Check review candidates and their disposition.](2026-07-20-agentctl-premise-gate-blocks-venue-refinement-replan.md)
- [Locate a check where the required signal is actually observable. Test both a real violation and a compliant run through the live event path.](2026-07-04-topological-gate-when-signal-unobservable.md)
- [Keep the approved plan intact while preparing a revision. Verify the selected plan, its digest and the stage being dispatched after replan.](2026-07-03-engine-replan-artifact-discipline.md)
- [Check where and when each stage and final check runs. Replan through the supported route if its command would read the wrong worktree.](2026-06-29-agentctl-verify-venue-worktree-needs-substantive-replan.md)
- [Before exempting a path from a gate, check what process produces the file. A plan is an output of planning and has its own write rules.](2026-06-24-gate-exemption-is-category-error-for-result-images.md)

## Verification conditions and evidence

- [Reproduce the full load with instrumentation that identifies the losing operation before choosing a fix from a static reading.](2026-12-03-2026-12-02-load-flake-static-reading-loser-named-by-repro.md)
- [Choose a verification path that exists when the check runs. Account for worktree cleanup, landing and any file replacement by later stages.](2026-10-12-stage-control-venue-lifetime.md)
- [State when each control must hold. A precondition, an intermediate artifact and a durable postcondition require different observation points.](2026-10-12-stage-control-phase-of-evaluation.md)
- [Distinguish unavailable or transient observations from a missing result. Repeat a bounded check under matching conditions and record the uncertainty.](2026-10-12-stage-control-liveness-nondeterminism.md)
- [Choose a check that distinguishes the change from an existing failure. Preserve required suite evidence and compare failures to the same baseline.](2026-10-12-stage-control-baseline-hostage.md)
- [Run a proposed verification command against the real interface and inputs. Confirm it observes the property the stage promises.](2026-10-12-stage-control-authoring-interface-mismatch.md)
- [Identify the delivered result by its durable coordinates and content. Recheck assumptions about SHAs, line numbers and branch tips after landing.](2026-10-12-landed-state-identity-by-coordinate.md)
- [Report precisely what a probe ruled out. Check alternative roles and observation points before concluding a resource is unused or safe to remove.](2026-09-27-negative-finding-amplified-from-bounded-probe.md)
- [Align a stage's verification with the full material it changes and relevant final checks. Run the decisive check in the intended environment.](2026-07-20-stage-verify-command-narrower-than-final-check.md)
- [Treat a reviewer's proposed cause as a hypothesis. Test a distinguishing prediction before changing a plan or repeating work on that basis.](2026-07-17-reviewer-claim-accepted-on-authority.md)
- [Match resources, inputs and environment across benchmark arms. Check for artifacts created by the measurement procedure itself.](2026-07-16-benchmark-measurement-contamination-env-resource-artifact.md)
- [Tie each material claim to an observation, source or explicit assumption. Record coverage and unresolved uncertainty before concluding an investigation.](2026-07-14-claim-provenance-ledger-reasoning-deliverable.md)
- [Carry both retained properties and required corrections into the next artifact. Verify that the result addresses each item in the critique.](2026-06-27-critique-output-must-be-code-verified-into-downstream-artifact.md)
- [Identify the assumption that would change the design if false. Verify that assumption against a real instance before committing to the design.](2026-06-04-verify-load-bearing-axis.md)

## Review and acceptance gates

- [Check current replan and renegotiation rules before another cycle. Acknowledgment alone may leave work in diagnosis. Avoid automatic task resets.](2026-09-03-published-text-writer-gate-effort-divergence-deadlock.md)
- [Isolate one-shot judges from interactive hooks and recursive dispatch. Verify that a real child launch stays within its intended scope.](2026-08-25-unisolated-judge-subprocess-recursion.md)
- [Distinguish a clean result from an unavailable checker or a partial listing. Verify exit semantics and coverage before relying on either.](2026-08-18-fail-open-gate-exit-zero-and-underfetched-listing.md)
- [Track new, resolved and repeated findings between rounds. Reassess scope and cost when another review stops producing useful changes.](2026-08-11-review-loop-cannot-measure-its-own-convergence.md)
- [Use syntax checks only for observable structure. Test semantic judgments with paraphrases and counterexamples before relying on them as a gate.](2026-07-22-semantic-gate-regex-to-judge.md)
- [If an acceptance verdict is stale, check reviewer availability and the exact stage and evidence binding. Recover through the supported review path.](2026-07-21-agentctl-acceptance-judge-stale-verdict-nested-claude-unavailable.md)
- [Confirm the check ran on the intended input, captured its result and can fail. A zero exit or stored pass alone may hide an unavailable check.](2026-07-09-gate-must-execute-what-it-attests.md)
- [Enforce objective scope checks in code. Keep judgment explicit and document any layer whose enforcement still depends on an unavailable integration.](2026-06-30-policy-as-code-split-judgment-defer-blocked-layer.md)
- [List how each alternative handles conflicts and what decision principle it applies. Check active as well as passive ways to reconcile changes.](2026-06-26-critique-primitive-unifies-conflict-and-principle.md)
- [Check the writing session and file type. A small change can enter execution via next-stage without a TOML plan. Substantive changes follow the plan route.](2026-06-25-state-gate-needs-acting-session-at-executing-via-toml.md)

## Specialist handoff and supervision

- [Check that every child verification command is covered by the parent's handoff and the allowed execution context before self-approval.](2026-12-03-child-contour-verify-bounded-by-handoff-rules.md)
- [Check the delivery directory and validated project settings forwarded to a child. Verify which grants applied before diagnosing a permission failure.](2026-09-23-dispatch-missing-target-project-permissions-forwarding.md)
- [Dependent spawn stages can continue the prior worktree. Check delivery type, worktree path and previous commit before starting fresh from origin/main.](2026-07-21-agentctl-dispatch-no-worktree-continuity-dependent-stages.md)
- [Check what process metadata the current platform exposes. A failed argv search alone cannot show that a compiled application has stopped.](2026-07-11-detect-compiled-claude-exe-via-ps-comm-not-pgrep-argv.md)
- [When a child hits its spending cap, inspect its partial output, commits and remaining work before retrying. Distinguish the tier label from the real limit.](2026-07-04-spawn-budget-death-forensics-before-respawn.md)
- [Before dispatch, compare declared stage inputs with the child's actual readable paths. Diagnose missing access before retrying or changing grants.](2026-07-02-spawn-sandbox-excludes-declared-stage-material.md)
- [Dead spawn scope blocking a writer? Check deregistration and PID evidence before relying on heartbeat TTL. A scope file alone does not prove a live writer.](2026-07-02-dead-spawn-scope-file-blocks-next-writer.md)
- [Verify the monitor itself ran, produced current evidence and reported failures. Silence alone cannot distinguish a healthy system from a broken check.](2026-07-01-monitor-self-defeats-verify-its-own-run.md)
- [Check process discovery on the target operating system. Validate cleanup paths and reject empty variables before any filesystem mutation.](2026-07-01-2026-07-01-engine-spawn-proc-tree-macos-and-rm-empty-var.md)
- [Developer returned a COMPLETED marker after a summary? Check the extracted marker and stage status before rerunning. The first line alone is inconclusive.](2026-06-24-developer-marker-not-on-line-1-false-block.md)

## Permissions, identity and data handling

- [Inventory which authentication paths still depend on a forwarded agent. Test each independently and report any remaining dependency.](2026-12-10-ssh-vm-auth-resilience-skotty-703-honest-end-state.md)
- [Judge a command by the actual operation, resource and arguments. Read the tool contract when its effect is unclear, even for a familiar prefix.](2026-09-22-tool-scope-judged-by-contract-not-pattern.md)
- [A child cannot grant its own destructive action. Preserve the assigned read-only scope and route any new resource request to the authorized decision maker.](2026-09-15-subagent-self-authorized-destructive-action.md)
- [Test both argument order and ownership checks against protected and disposable fixtures. Missing ownership evidence must stop cleanup.](2026-09-03-hygiene-sweep-ownership-check-argument-order-bug.md)
- [Bind a privileged review decision to an authorized principal. A self-supplied reviewer name alone cannot establish identity or authority.](2026-08-27-self-attested-identity-field-needs-declared-principal-check.md)
- [Verify the resolved write destination, including symlinked ancestors and new paths, before applying a checkout boundary.](2026-08-12-symlinked-write-path-defeats-path-based-guard.md)
- [Use isolated copies and redirect every write path, including caches and ledgers, before asking a reviewer to reproduce a fault.](2026-07-28-spawn-repro-must-not-touch-live-data.md)
- [Before authorized publication, inspect generated trailers and other metadata for project-specific or private identifiers as well as the diff.](2026-07-28-agent-emitted-value-leaks-org-key-into-public-history.md)
- [Keep credentials out of argv and logs. Use the tool's protected input channel and verify what a process observer can actually see.](2026-07-08-secret-on-argv-curl-config-stdin.md)
- [If SSH credentials disappear in a long-lived terminal, check the forwarded socket and current connection before changing authentication settings.](2026-07-01-ssh-agent-forward-mosh-orphan-loop-flapping.md)
- [For authorized publication, verify the destination, account, credential source and remote result. Keep secrets out of command lines and logs.](2026-07-01-non-interactive-external-deploy-from-agent-bash.md)
- [Check the active configuration root and account before setup. Keep the agent installation separate from personal settings and preserve existing state.](2026-07-01-isolate-tool-config-root-per-root-auth.md)
- [Check the exact operation, resource and existing grants before claiming a permission block. A denial must not be bypassed through another channel.](2026-07-01-imagined-permission-vs-deterministic-scoped-wrapper.md)

## Working trees and shared state

- [Give a background command an explicit working directory and check where it ran. Verify the resulting files and exit status before retrying.](2026-08-27-bash-background-cd-chain-cwd-reset.md)
- [Identify a saved stash by its own identity when restoring local work. Concurrent activity can change stash positions during a sync.](2026-08-11-sync-stash-identity-not-position.md)
- [Resolve the actual delivery tree from the session or plan before checking landing. The current directory may belong to a different project.](2026-07-21-cwd-keyed-hook-cross-repo-blind.md)
- [When invoking Git for a different worktree from a hook, check inherited index and repository variables. Verify the resulting commit contents.](2026-07-20-git-index-file-env-leak-empty-commit-nested-worktree.md)
- [Distinguish detaching a mount from deleting retained storage. Verify ownership, pending work and authorization before any irreversible cleanup.](2026-07-04-arc-task-mount-teardown-forget.md)
- [Compare the session schema with the code that wrote it. Reproduce in a clean checkout before diagnosing a failure from another session's unfinished changes.](2026-07-03-foreign-wip-schema-leaks-into-session-state.md)
- [Reproduce a shared-tree test failure on a clean, matching baseline before assigning it to the current change or touching another session's files.](2026-06-30-shared-tree-suite-failure-wrong-ownership-attribution.md)
- [Inspect the child commit and staged paths against the assigned change. In a shared tree, exclude unrelated work and verify the committed result.](2026-06-30-2026-06-30-verify-spawned-developer-commit-scope-shared-tree.md)
- [Identify the agreed base commit and pending changes before resuming. Use an isolated worktree when another session is editing the checkout.](2026-06-29-resume-paused-task-isolated-worktree-pinned-sha.md)
- [When a script edits a symlink it ran through, resolve the physical directory before changing the link. Test a second invocation through the same path.](2026-05-29-logical-pwd-self-locating-script.md)

## Publication and integration

- [For an authorized landing, verify the branch and gates the supervisor watches. Check its terminal result and actual delivery before reporting completion.](2026-12-14-land-branch-supervised-landing.md)
- [For authorized publication, inspect the entire outgoing range, including commit headers and author metadata. Never rewrite shared history implicitly.](2026-12-04-publish-gate-reads-commit-metadata.md)
- [For authorized ticket updates, check which progress artifacts the current workflow requires. A ticket mention alone does not grant publication rights.](2026-09-29-tracker-publish-gate-missed-per-stage-artifacts.md)
- [Verify authorization and permissions for the exact remote action. The ability to open a pull request does not imply the ability to merge it.](2026-07-17-2026-07-17-core-pr-landing-with-fine-grained-pat.md)
- [After landing a fix, resolve the configured executable and its checkout. Verify the running path before claiming the change is active.](2026-07-09-landed-not-deployed-checkout-parked-on-feature-branch.md)
- [Identify which client, checkout and sync mode are active. An update offer and an installed automatic pull have different effects on local work.](2026-07-02-periodic-instruction-refresh-offer-not-silent-pull.md)

## Client, configuration and installation

- [Identify the executable and version the SDK actually launches. Reproduce in isolation before considering any version change. Old pins are case evidence.](2026-09-27-claude-code-cli-2-1-197-cpu-hang-pin-2-0-30.md)
- [When adding a required CLI option, exercise the actual callers, including scripts whose tests replace the command with a stub.](2026-08-24-required-flag-strands-stubbed-callers.md)
- [Share task selection across clients. Keep executable, authentication, resume and argument handling specific to the selected client and test each route.](2026-07-31-second-agent-cli-launcher-seam.md)
- [Identify the generator of a broken configuration, fix its inputs or logic, then regenerate twice and verify the actual installed file.](2026-07-31-generated-config-fix-the-generator-not-the-artifact.md)
- [Exercise installation and the documented first command from a clean environment after changing entry points, roots or paths.](2026-07-16-onboarding-drift-after-crosscutting-refactor-needs-mechanical-guard.md)
- [An additive settings merge cannot remove an obsolete key. Use a scoped migration, preserve unrelated values and verify a second run is safe.](2026-07-01-additive-settings-merge-cannot-prune-install-time-invariant.md)
- [Run a stricter validator on the current baseline before rollout. Separate existing findings from new ones and preserve coverage when migrating old inputs.](2026-06-30-validator-tightening-newly-enforces-latent-violations.md)
- [When loading a hyphenated Python module with importlib, register it in sys.modules before executing dataclass definitions. Test the real import path.](2026-06-30-importlib-hyphenated-script-dataclass-sys-modules.md)
- [Separate optional organization integrations from defaults. Test a clean installation without any of the original environment's private services.](2026-06-29-org-portable-core-internal-coupling-opt-in.md)
- [Trace the installed entry point to a real caller. A tested adapter still needs wiring, an operator route and an end-to-end check.](2026-06-27-stub-mechanism-not-deployable-until-caller-cli-onboarding.md)
- [Before relocating text, find the checks and links that depend on its location. Update their targets and verify the material is still covered.](2026-06-26-guard-coupled-doc-relocation.md)

## Memory, instructions and experience

- [Before redesigning a known integration, search the system-knowledge tier for the mechanism and check that its assumptions still hold.](2026-09-18-precedent-retrieval-gap-missing-system-knowledge-search-tier.md)
- [When a prohibited decision pattern keeps returning, inventory its entry points and add a regression check that also accepts legitimate uses.](2026-07-29-crutch-registry-standing-prevention.md)
- [Check whether a statement describes a fact, a distinction or a prescription before promoting it. Inspect partial results before retrying a costly review.](2026-07-14-smd-principle-norm-category-error-and-budget-exhaustion.md)
- [Use deterministic checks for paths, schema and links. Review whether a lesson belongs in global or project memory using its actual scope.](2026-07-14-determinize-memory-org-principle-in-code.md)
- [Give an independently recurring difficulty its own searchable leaf. Link related cases and verify that the links resolve in the intended memory scope.](2026-06-30-mechanize-subdifficulty-extraction-and-audit.md)
- [Trim duplicates and move details behind working links. Stop if a shorter entry loses a trigger, exception or decision the reader needs immediately.](2026-06-25-claude-md-reduction-floor.md)
- [When moving a rule into code, exercise the actual consumer. Compare both permitted and blocked cases against the rule before removing the prose.](2026-06-24-prose-to-code-migration-consumer-and-superset.md)
- [setup-project-memory.sh can migrate populated native auto-memory into an empty project tree. Check privacy and both targets first. Two populated sides stop.](2026-06-11-project-memory-migrate-existing-native.md)
- [Keep organization-specific routes in project memory. Check the current dispatch policy before reusing a tool preference from an old case.](2026-06-04-org-specific-vs-global-placement.md)
- [For non-English skill material, check verify-language.py and keep the allowed language exception within its three-line window.](2026-06-04-non-english-skill-content-language-wall.md)
- [Check each promised capability against its real entry point, consumer and effect. Preserve a reproducer when the implementation drifts from its contract.](2026-05-26-agent-system-plan-vs-reality-drift.md)

## Cost, quality and measurement

- [Check the current definition of a productivity measure and distinguish measured activity from user value. Avoid extra work solely to raise a count.](2026-10-06-season2-metric-instruction-tuning.md)
- [Separate cached input, uncached input and output by model. Prefer actual quota telemetry. Token counts and price estimates measure different things.](2026-08-20-transcript-token-accounting-must-be-price-weighted.md)
- [Run both staged and full-tree checks when generated registries or staged-only policies apply. Compare the exact proposed commit to the verified tree.](2026-08-20-staged-vs-full-verification-and-generated-registry.md)
- [When scope shrinks, reassess verification cost. Check effort by segment and stop repeating reviews that no longer serve the agreed result.](2026-08-04-no-circuit-breaker-on-verification-effort.md)
- [Track observed outcomes and explicit feedback alongside instruction changes. Separate an unobserved result from a confirmed success or failure.](2026-07-03-quality-regression-tracking-instrument.md)
- [Exercise the real default path at least once. Tests that always substitute a binary can miss a broken installed layout.](2026-07-02-seam-stub-tests-never-exercise-default.md)
- [Use stable task, plan and stage identifiers for cost records. Reconcile totals across retries and distinguish measured usage from budget labels.](2026-06-29-cost-tracking-three-levels-attribution.md)
