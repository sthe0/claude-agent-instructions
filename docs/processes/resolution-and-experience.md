# Resolution and experience

> How a task is closed: the resolution gate, the criterion type that shapes the confirmation, and the decision of whether to record the experience. The binding detail lives in CLAUDE.md and the recording-experience leaf; this page describes the flow.

A substantive task is not over when the work looks done. It is closed by an explicit, gated sequence that ends in user confirmation, after which the system decides whether the task taught it anything worth keeping.

## The resolution gate

For a managed task the engine checks the following steps in order.

1. **Verify-final** checks the agreed result with stages settled (PASSED or SKIPPED). A check that still requires evidence must be satisfied before closing. An approved landing waiver preserves the agreed delivery boundary.
2. **Resolve** records explicit confirmation and the agreed quality rating. A ticket key can also trigger an external write. Check the publication scope before calling it.

See [the coordination engine and its state machine](../architecture/coordination-engine.md).

## Resolution stamps the ticket and the usage ledger

`resolve` records the tracker key in the local quality row when available. By default it then attempts to add a `solved_by_007` label on a recognized GitHub issue or a tag through the configured tracker adapter. The fallback key can come from the task ID. Check `data.solved_marker` for the actual result. An unavailable channel or failed marker leaves the local resolution intact.

**When the external stamp is outside scope**, use `--skip-solved-marker` on `resolve` or on the confirming `close` call. This suppresses that write and keeps the local record. The flag does not waive confirmation, verification, plugin phases or workspace cleanup. For a required reporting phase that cannot be published within scope, use the [tracker procedure](../../skills/tracker-management/SKILL.md) to record an explicit skip and reason where supported. Skipping a plugin phase by itself has no effect on the solved marker.

See [the solved marker and usage stats](../../memory-global/leaves/solved-by-007-marker-and-usage-stats.md) for channel requirements and local reporting.

Beyond this machine, an **opt-in** (default OFF) periodic step (`scripts/usage-digest.py emit`) posts an anonymized counts-only aggregate to a per-channel tracking sink, and `usage-digest.py pull` (alias `agent-stats.py --cross-machine`) sums the fleet into one rollup. It never runs on the `resolve` hot path and never emits task ids / keys / paths. Consent contract, emitted schema, the two sink ids, and the private-sink reachability constraint: [the agent-usage-telemetry leaf](../../memory-global/leaves/agent-usage-telemetry.md).

## Criterion type shapes the question

How the task is confirmed depends on how its done criterion is verified:

- **Measurable** — there is an objective check (a test, a command's output, a file's presence). The check is run, and the confirmation question can be generic.
- **Acceptance-review** — there is no objective check, so the user accepts on review. The confirmation question must name the specific observation the user just performed, so that "yes" cannot quietly mean "the explanation sounded right".

The confirmation itself is a one-line recap of requested-versus-delivered followed by a structured question, asked in the user's language. The full rule is in [CLAUDE.md](../../CLAUDE.md) § On task resolution.

## Recording the experience

After confirmation, check whether recording a lesson fits the authorized scope. A report-only request excludes memory edits. The quality bar: record only if a future similar task would want to read it first — a non-obvious choice invisible from the code or commits, a reusable difficulty overcome, a revealed gap in tooling or memory, or a meaningful amount of saved rediscovery. Otherwise nothing is recorded; memory bloat is worse than a gap. When an experience is worth keeping it is written as a difficulty-schema leaf, after searching for an analogous leaf to extend rather than duplicate. The how-to is in [the recording-experience leaf](../../memory-global/leaves/recording-experience.md), and the leaf shape itself in [the experience leaf schema](../../memory-global/leaves/experience-leaf-schema.md).

## See also

- [The task lifecycle](task-lifecycle.md) — where resolution sits in the end-to-end flow.
- [The recording-experience leaf](../../memory-global/leaves/recording-experience.md) — the quality bar and search-before-record discipline.
- [The solved-by marker and usage stats leaf](../../memory-global/leaves/solved-by-007-marker-and-usage-stats.md) — the resolution-gate ticket stamp and the local usage report it feeds.
- [Self-improvement](self-improvement.md) — the sibling process for behavioural corrections.
