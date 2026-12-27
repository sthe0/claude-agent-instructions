### Cost and resource assessment

Before settling on an approach, estimate cost and resources for **each candidate option** (evaluate ≥ 2 in non-trivial cases). Dimensions:

| Dimension | What to estimate |
|---|---|
| **Implementation effort** | Wall-clock; specialist budget tier (`budget-small-usd` / `budget-medium-usd` / `budget-large-usd`, see `~/.claude-agent/config.md`); spawn count; recursion depth |
| **Means reused** | Existing libraries / services / scripts / patterns vs new code; project CLI entry points extended vs duplicated |
| **Ongoing resources** | Infra (CPU, storage, quota); operational load (oncall, dashboards, alerts); recurring API / cloud spend |
| **Maintenance surface** | Lines, files, components, endpoints added; cognitive load on future readers; tests and docs required |
| **Stability** | Failure modes; blast radius; degradation behavior; rollback path |

**The best plan is the cheapest and simplest option that remains maintainable and stable** — minimum viable, not minimum effort. Pick the cheapest candidate that still satisfies the maintainability and stability bar; when you pick a more expensive option, name the rejected cheaper alternative and the concrete reason it failed the bar.

Savings that come from **skipping tests, docs, boundary error handling, or rollback paths are not real savings** — that's regression dressed up as optimization. Count those as cost the cheap option pays later, not cost it avoids.

For a permission-sensitive handoff or a retry inspect `dispatch --preflight` with the proposed launch options. Separate privileged edits from the child assignment. Have an independent reviewer return the verdict to the authorized writer. Preserve the same approved stage and verified checkpoints on a continuation.

For repeated PR corrections under fixed checks and a known file set, declare [bounded review rounds](../../../docs/operations/coordination-pilot.md#bounded-pr-review-rounds). Record the input revision and cumulative test identifiers via `pr-round`. Escalate an exhausted limit or changed scope through the normal route.

Before spending another launch, inspect the [effort forecast](../../../docs/operations/coordination-pilot.md). Include review, checks, one correction, branch refresh and running jobs. Early signals prompt a coordinator check. Only actual gates require a decision.

**When the result is a measurement, plan a short trial run first and detail the rest after it.** Write the trial stage in full: the smallest run that goes through the whole path, from launch to a computed figure. Keep the later stages to their goal and done criterion until the trial has run, then fill in volumes, windows, thresholds and commands from what it showed. The trial tests that the path works and how much data it yields; it is [too small to support the measured conclusion](../../../memory-global/leaves/principles/cases/pilot-sample-too-small-to-claim-the-sign.md). It needs the same permissions and safety checks as the full run. Skip it only when the same path has already produced a figure. *(Difficulty removed: a detailed measurement plan was polished through many revisions before any real run, and practice then diverged from it anyway. User correction 2026-12-24.)*

**First-time platform integration** (graph / orchestrator / CI / deploy / container runtime): estimate the **runtime-debug tail separately and large** — environment-specific failures surface only in real runs, with slow iterations (image builds, graph stages), and usually dominate the coding effort, which is a small fraction. And when an approach minimizes blast radius by importing from a neighbouring module or by "not touching" a large shared file, check it against the team's code-review norms (DRY, coupling, no cross-module private imports) **before** finalizing — an architecture reviewers reject gets reversed in review, and the rework exceeds the blast radius saved.

In the plan: name the chosen option per stage, list rejected alternatives with one-line reason, surface ongoing cost / risk in the Risks section.

### Risk assessment

From experience with this task type, past similar tasks (read experience leaves), adjacent areas; surface risks in the plan.
