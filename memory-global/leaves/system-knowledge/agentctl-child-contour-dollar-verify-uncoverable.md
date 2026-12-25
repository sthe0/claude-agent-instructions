---
name: agentctl-child-contour-dollar-verify-uncoverable
guidance: "If a linked child cannot validate a verification command, inspect the handoff rules, shell syntax and granted resources before changing the check."
description: "agentctl: a linked child contour can never self-approve when the parent stage's engine-executed verify_command contains $, a backtick, a redirection, a heredoc marker or a subshell paren — the handoff writer drops those segments (grants.py _verify_command_segments feeds derive_stage_grants) while the autonomy checker (gates.py parent_norm_boundary) demands identical grant-entry text or per-segment Bash(<prefix>:*) coverage; recorded incident: a large stage dispatched 2026-12-03 burned its whole planning budget ($16.97, zero code written) at exactly this refusal. Proven workaround: respell the stage verify_command to literal absolute paths (drop the output redirection), declare [stage.grants] with the implementation-call rules and a write add_dir, probe coverage before replan."
type: reference
schema: regularity/v1
given: code
given_source: scripts/agentctl/grants.py
created: 2026-12-04
last_modified: 2026-12-24
last_verified: 2026-12-04
---

## Difficulty

A dispatched linked child returns INCOMPLETE/PERMISSION-REQUEST blocked at its own `approve --by agent` with `unresolved-not-in-handoff`, after burning its whole planning budget, and the refusal reads like a plan gap when it is a structural writer/checker disagreement in the engine: no child carrying such a stage verify can ever pass, so re-reviewing or re-dispatching the same plan text is pure waste. This is the writer-side twin of [2026-12-03-child-contour-verify-bounded-by-handoff-rules](../experience/2026-12-03-child-contour-verify-bounded-by-handoff-rules.md) (the same bind reached from the child's side: a decider the handoff cannot grant).

## Regularity

- The handoff's grant entries come from `derive_stage_grants`; its DR-V leg (`_verify_command_segments`, grants.py:689) **drops every verify_command segment containing `$`, a backtick, a redirection operator, a heredoc marker, or a subshell paren** — such a segment can never yield a `Bash(<prefix>:*)` rule.
- The child's autonomy gate (`parent_norm_boundary`, gates.py:4577) covers an engine-executed verify_command/negative_control it cannot resolve to a resource **only** by (i) identical rule text among the handoff's grant entries or (ii) per-segment coverage by `Bash(<prefix>:*)` rules the handoff holds; the full text carried in `norm` is not consulted. The `final_check` carrying the parent's own verify_command is exempt (origin must be `final_check`).
- Therefore any stage whose verify_command uses shell variables (`E=...; C=$E/...`), `$(...)`, or redirections **cannot be dispatched to a child contour at all**. The parent contour is unaffected (its verify runs engine-side with no autonomy gate), which is why the same `$`-shaped verify passes in-thread and only the dispatch fails.
- Workaround (proven 2026-12-04 on a five-package test-gate stage respelled from plan r17 to r18): (1) respell the stage verify_command to literal absolute paths — same legs, flags, `--pass` names, packages, greps; keep `|| true`; **drop any output redirection** (`tee`/redirect forms are refused by `validate_rule` anyway; only gate artifacts need to exist, the runner captures stdout). The respelled text is exactly what live probes executed (variables expand before exec), so gate-form pinning invariants stay satisfied. (2) Declare a `[stage.grants]` block (plan.py `_parse_stage_grants`): `allow` = the child's implementation-call rules, each of the shape `Bash(<build command>:*)`, `Bash(python3 <checker>:*)`, plus the stage's named VCS status/diff/add/commit and push command forms (whatever the stage's `means` already declares, exactly as a proven sibling handoff carried them); `add_dirs` entries are **inline tables** `{path = "...", mode = "write"}`, not `"path:mode"` strings. (3) Probe before replan (decisive, seconds): `planmod.load_plan(strict=True)` then `g.derive_stage_grants(s, venue=...)` and `g.bash_command_covered_by_rules([r.rule for r in derived.allow], s.criterion.verify_command)` — must be `True` (the `$`-shaped original gave False — defect reproduced; the respelled text gave True, 12/12 segments covered). Parsed-model field notes: verify text at `stage.criterion.verify_command`, declared grants at `stage.grants`. (4) Tell the resumed child via dispatch `--constraints '@<file>'`: carry the parent verify **verbatim** as its stage verify_command and as its final_check, and do **not** carry the parent's `$`-shaped negative_control (the parent runs it at record-result).
- Recorded incident (2026-12-03): a large dispatched stage whose verify used `E=...; C=$E/...` variables — 3 green review rounds, then approve refused; the handoff held only `Bash(true:*)` plus two grep rules and the Edit rules; **$16.97 spent, zero code written**.

## Given

Given from code: `scripts/agentctl/grants.py` (:689 `_verify_command_segments`, :984 `derive_stage_grants`, :1176 `bash_command_covered_by_rules`), `scripts/agentctl/gates.py` (:4577 `parent_norm_boundary`), `scripts/agentctl/plan.py` (:401 `_parse_stage_grants`), `scripts/agentctl/norm_handoff.py` (:50 `build_record`). The statement is taken as known from that source, not induced from recorded experience; the incident and the workaround probe are recorded experience confirming it.

## Refutation

A later engine version where `derive_stage_grants` keeps `$`-shaped segments, `build_record` carries the verify text as a grant entry, or `parent_norm_boundary` resolves verify-origin items against `norm.verify_command` — any of these makes the workaround unnecessary (then delete this leaf's workaround section). Refuted as a defect (i.e. the block was legitimate) if a child with a `$`-shaped stage verify is shown to self-approve under the current engine without identical grant-entry text.

## Guidance

Until the engine fix lands (user-approved 2026-12-03, pending on the engine-coack branch of this repo — either `build_record` adds the verify text as a handoff grant entry, or the checker resolves verify-origin items against `norm.verify_command` on identical text): **before dispatching any stage whose verify_command is not already literal-path, respell + declare grants + probe as above**; if the probe returns False, do not dispatch — fix the plan text first. Keep the child's `--constraints` note in sync with the respelled text. Org-specific command spellings for the `allow` list stay in the project's own memory/plan files; this leaf records only the mechanism and the shape.

> verified by: engine sources read 2026-12-03 + live coverage probe 2026-12-04 (respelled plan True / original False).
