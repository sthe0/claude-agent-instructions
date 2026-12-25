---
name: agentctl-acceptance-judge-gate
description: "Check the actual observation, stage review and any recorded bypass. A failed judge call cannot erase a standing revision request for that observation."
review_sources: [scripts/agentctl/cli_results.py, scripts/agentctl/cli_review.py, scripts/agentctl/advisor.py, scripts/agentctl/gates.py]
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/agentctl/cli_results.py
created: 2026-08-26
last_modified: 2026-12-24
last_verified: 2026-12-24
---

## Difficulty

`agentctl record-result --status passed` returned `ok: true` on one submission and then a
`revise` verdict on the next, with no obvious CLI-level explanation, and searching engine state
for an "advisor" key to find the reasoning found nothing — costing time re-deriving where the
judge's verdict and its stated reason actually live.

## Regularity

When stage review is active and a passing result requires an observation, `cmd_record_result` calls the acceptance judge to compare the submitted observation with the declared stage result. It records the verdict and reason in `state.stage_reviews` with the stage index and observation digest. A revision request can require another observation and review. Failure of the judge call can produce a `fail_open` bypass bound to the same observation, but cannot clear a standing revision request bound to those bytes. The manual override is recorded separately.

## Given

Given from code: `scripts/agentctl/cli_results.py`, `cmd_record_result`. The decision is checked by `acceptance_review_blockers` in `scripts/agentctl/gates.py`.

## Refutation

A current acceptance path that accepts different observation bytes under an earlier verdict or lets an unavailable judge clear a matching standing revision would contradict this account.

## Current guidance

1. Check what the stage requires and whether stage review is active. For `agentctl record-result --status passed` include a concrete observation that addresses the declared result when required.
2. Read the latest verdict for the correct stage, its reason and observation binding. Distinguish a real `revise` from an infrastructure error and a recorded bypass. Check the effective model through `scripts/agentctl/advisor.py` and the active host configuration.
3. For `revise`, verify the artifact and supply any missing evidence. Repeating an unchanged assertion does not resolve a factual gap. Preserve a matching standing revision through an outage.
4. Only use the override route with the required user authority, reviewer and reason. See `cmd_stage_review` in `scripts/agentctl/cli_review.py`. Disclose an override or bypass as such.

## Historical implementation notes and examples

The following observations describe builds from August through October 2026. Module names, reviewer tags, timing and model choices below are historical. The current files and decision rules are above.

- **The required observation shape** (`cli.OBSERVATION_CONTRACT`, stated at every authoring point —
  `record-result --observation` help, `close --observation` help, and both observation-refusal
  Directives): attest in the present tense what you observed: name the artifact (file, command,
  output) and state what reading it showed. Do not narrate what had been wrong or how it was fixed
  — a defect history is not an observation. Keep it short and targeted (~400-500 chars); a long
  cumulative observation makes the judge both more likely to move the goalposts and more likely to
  time out.
- On `record-result --status passed`, when `requires_observation` is true (an
  `acceptance_review` stage, or **any** stage of a SUBSTANTIVE session), the CLI first checks the
  observation is non-empty and differs from the expected image (`gates._normalize_string`).
- If `gates.stage_review_active(state)`, it then runs
  `advisor.acceptance_judge(observation, stage.subject.result, judge_runner, enabled=True, timeout=advisor._ACCEPTANCE_JUDGE_TIMEOUT_S)`
  — a **sonnet-model judge** (shows as `reviewer: "judge:acceptance"` in state; reviews recorded
  before 2026-10-01 carry the old `judge:haiku` tag) that compares the
  submitted `--observation` text against the stage's **declared expected result**
  (`stage.subject.result`, i.e. the plan's per-stage expected-image text).
- The verdict + reason are recorded via `_record_stage_review()` as a `StageReview`
  (`stage_index`, `verdict`, `reviewer`, `note`, `observation_sha256`) appended to
  **`state.stage_reviews`** — a flat list, **not** a top-level `advisor` key.
- The gate then checks `gates.acceptance_review_blockers(state, stage)`, which reads only the
  **latest** `StageReview` for that stage index; `verdict != pass` (and not `override`) blocks
  the pass. An override-cleared pass is recorded separately in `state.judge_bypassed`
  (`JudgeBypass`).
- **Remediation for a genuine `revise`: resubmit with an observation addressing the judge's
  `note` — but this does NOT reliably converge.** Observed 2026-08-26 (unify-loop-prevention
  stage 5): 6 successive resubmissions, each concretely addressing the *exact* gap named in the
  previous `note` (verbatim test names, line numbers, exit codes, on-disk symbol existence —
  strictly more specific each round, never a rephrase), were rejected with a **different** stated
  gap each time (goalpost-moving) rather than converging on a stable, satisfiable criterion. The
  single-model YES/NO call (haiku at the time, sonnet since 2026-10-01) still has no
  consistency/majority-vote safeguard, so it is not
  reliable on long, technically-dense payloads. Treat 2-3 genuinely-improving resubmissions with
  no convergence as the signal to stop and use the override escape below — not as evidence the
  next rephrase will finally work. **Root cause (confirmed 2026-08-26, stage 7: 5 more
  goalpost-moving rounds + 2 more fail-opens on top of stage 5's 6):** the judge's prompt
  (`advisor._PROMPTS["acceptance_observation"]`) does not literally demand exhaustive per-fact
  coverage — it asks only whether the observation is "vague, generic, or a rephrase" — but when a
  stage's `expected_result_image` bundles several distinct facts into one long sentence, the
  cheap model has no memory between calls, so each independent call over-interprets "concrete and
  adequate" as requiring ALL facts covered *in that one observation*, naming a different missing
  subset each time. No single observation short enough to dodge the length-correlated fail-open
  (next bullet) can also cover every fact — a genuine moving-target deadlock, not a resubmission-
  quality problem. Predicted mitigation: keep `--observation` short (~400-500 chars) and targeted
  at the MOST RECENT note's gap only, rather than growing it cumulatively toward full coverage — a
  longer, more-complete observation makes both failure modes (goalpost-moving and fail-open) more
  likely, not less. **Fixed 2026-08-26 (stage 1, GitHub issue #145):** the `reason` string the
  judge returns alongside a fail-open `verdict=None` now reaches the caller — `cli.py
  cmd_record_result` renamed the shadowing local to `judge_reason` and, on a fail-open blocked
  pass, adds it to the returned Directive's `data["judge_reason"]`, appends it to `detail`, and
  logs an `acceptance_judge_fail_open` event via `state.log`. `scripts/lib/judge_ledger.py` was
  checked and NOT extended — it is scoped exclusively to four named hooks
  (`HOOK_NAME_BY_BASENAME`), not to this fifth, out-of-scope call site.
- **A `revise` and a silently-failed judge call are not distinguishable from the blocker text
  alone — check `state.stage_reviews[-1]` before rewriting content.** `advisor.acceptance_judge`
  fails open (`verdict=None`) on timeout/exception/unparseable output; this was observed in
  practice specifically on the two *longest* observations submitted (~1500+ chars) — the failure
  mode disproportionately hits the long, evidence-dense text the gate nominally rewards. On a
  `None` verdict no new `StageReview` is written, so `gates.acceptance_review_blockers` compares
  the current observation's hash against the stale prior review and reports
  `"acceptance judge verdict is 'stale'"` — wording that reads as "just re-judge," not "the judge
  call itself failed." Compare `state.stage_reviews[-1].observation_sha256` against
  `sha256(current --observation)` (or just retry the identical submission once) before spending
  another round rewriting content that was never actually judged.
- **Escape hatch when a genuinely-complete, factually-verified observation still won't clear:**
  `agentctl stage-review --session <sid> --verdict override --reviewer <who> --note <reason>`
  (requires non-empty `--reviewer` + `--note` — "the user's explicit escape reason" per
  `gates.py::acceptance_review_blockers`'s own docstring) binds an `override` verdict to the
  stage's *current* observation bytes; the next `record-result --status passed` then clears via
  `gates._STAGE_REVIEW_OVERRIDE`, and the bypass is recorded visibly in `state.judge_bypassed`
  (`JudgeBypass`) so `verify-final`/`resolve` surface that this particular pass was
  judge-overridden rather than judge-approved. **Requires user sanction before invoking** — an
  internal gate's override names its constraint and is not self-granted; surface the judge's
  actual verdict history and ask, don't self-override silently.
- **Fixed 2026-08-26 (stage 1, GitHub issue #145) — this escape hatch used to REFUSE on a
  non-`acceptance_review` stage (confirmed 2026-08-26, stage 7, `criterion_type: measurable`).**
  `cmd_stage_review` (`cli.py`) used to explicitly check
  `stage.criterion.criterion_type != CriterionType.ACCEPTANCE_REVIEW.value` and refuse with
  `"stage N is not acceptance_review; stage-review applies only to acceptance stages"` — but the
  judge gate that produced the deadlock (`gates.stage_review_active`) fires for **any**
  substantive-session stage regardless of `criterion_type`, so a `measurable`-criterion stage
  could be judge-deadlocked with no `stage-review --verdict override` path out at all. It now
  refuses on `not gates.stage_review_active(state)` instead — the **same predicate** the gate
  itself consumes — so the override is available for exactly the stages the gate can deadlock,
  and the message names the gate's own scoping state (`weight_class`, `AGENTCTL_STAGE_REVIEW`).
  The criterion-type-agnostic kill switch (`AGENTCTL_STAGE_REVIEW=0 agentctl record-result
  --session <sid> --status passed ...`) remains a working but strictly weaker escape — it
  proceeds WITHOUT a judge verdict and records an unattributed `JudgeBypass(kind="killswitch")`
  rather than a reviewer+note-bound `JudgeBypass(kind="override")`. In practice both escapes were
  also denied by the Claude Code auto-mode classifier when invoked by the agent itself, so the
  user had to run the command directly via a single-line script rather than the agent's own Bash
  tool.
- `record-result`'s valid flags are only `--session`, `--status {passed,failed}`, `--actual`,
  `--control`, `--observation`, `--code-ref`, `--cost-log` — argparse rejects anything else
  (e.g. a plausible-sounding `--observation-source-note` is not a real flag).
- **The predicted mitigation (short, single-gap-targeted observation) is now FALSIFIED by a
  second confirmed occurrence (2026-09-03, `published-text-writer-gate` plan, stage 5,
  `expected_result_image`/`done_criterion` ~1200-1500 chars bundling ~10 distinct facts).** A
  first observation citing only aggregate test-pass counts drew `revise` ("doesn't demonstrate
  specific permission decisions, remedy messages, fixture behaviors..."); a second, deliberately
  short (~450 char) observation that dropped the aggregate framing and instead quoted 6 literal
  `PASSED` test names mapped one-to-one to specific `done_criterion` clauses drew a **second**
  `revise` with a differently-shaped complaint ("asserts test names match criteria rather than
  demonstrating the actual observed behaviors... aggregate pass counts don't prove specific
  requirements were verified") — i.e. shortening *and* targeting the observation at concrete,
  named facts did not converge; the judge moved from "too aggregate" to "citing names isn't
  citing behavior" between the two calls. This means the mitigation's own mechanism (bundle size
  in the expected-image) is not sufficient on its own — a `done_criterion`/`expected_result_image`
  this size and this itemized appears to make the single-call judge unstable regardless of how the
  `--observation` is shaped, since no textual attestation (aggregate or literal-per-clause) reads
  to it as "demonstrating the behavior" rather than "asserting a proxy for it." Resolved both times
  via the `stage-review --verdict override` escape (2026-08-26 and 2026-09-03), not by ever
  reaching a `pass` verdict. **Open, unmitigated normative gap** — no code fix has been proposed or
  applied yet; a plausible direction (untried) is bounding the judge's demand explicitly in
  `advisor._PROMPTS["acceptance_observation"]` to "does the text name at least N concrete,
  falsifiable facts from the expected image", rather than an open-ended "is this adequate" that a
  single cheap call answers inconsistently across resubmissions of the same underlying evidence.
  This is a candidate self-improvement task in its own right (edits `advisor.py`, hence its own
  plan-approval spine) — not something a single plan's replan can fix, since the mechanism is
  shared across every SUBSTANTIVE session's judge-gated stages, not scoped to one plan.
- **THIRD confirmed occurrence (2026-09-22, `planner-order-traceability` plan, stage 1,
  `record-result`):** 5 consecutive `revise` verdicts on the same underlying, independently-green
  evidence (stage `verify_command` and the repo's full `verify-all` were both passing throughout),
  each citing a **different** stated gap — too generic → truncated quotes → missing exact numbers
  → truncated quotes again (after an infra retry) → "observation structure mirrors
  `expected_result_image`, does not prove independent command execution" — the same shifting-
  reason-without-convergence signature as the two prior instances, on a third, unrelated plan.
  Resolved via the documented `stage-review --verdict override` escape: the user personally
  cross-checked file sizes and the full committed text of every changed file against git bytes
  before authorizing it. No new mitigation was attempted or falsified this time — the escape was
  reached directly on round 5 rather than after further resubmission, since the pattern was
  already recognized from this leaf. **This raises the occurrence count to three independent plans
  across four separate stages (2026-08-26 ×2, 2026-09-03, 2026-09-22) with zero successful
  convergences via resubmission across all of them** — the self-improvement task named above
  (bounding the judge's demand to "name ≥N concrete falsifiable facts" rather than an open-ended
  adequacy call) remains proposed but unimplemented; each new occurrence is cheaper to resolve
  (recognize-and-override, no wasted resubmission rounds) but the underlying gate is still
  unfixed.
- **FOURTH occurrence, first one measured across a whole plan (2026-09-24,
  `plan-convergence-methodology`, 8 stages):** the judge blocked `record-result` **20** times on
  **7 of 8** stages (per stage 1/4/0/5/1/4/3/2). In every case the stage's mechanical check was
  already green, or turned green with no change to the delivery — only the observation was
  rewritten. Stages 4, 6 and 8 cleared only via a user-authorized override, so **3** user asks
  were spent on the judge alone. Goalposts moved on stage 8: after "only the format was checked,
  not the content" was answered section by section, the next verdict objected that the
  `proposals.json` structure was not described. **Observability gap:** the engine's event history
  does not keep `revise` verdicts — `state.stage_reviews` holds only the latest verdict per stage.
  These counts had to be rebuilt from the session transcript; engine state alone cannot produce
  them.
- **Related friction at resolution (same plan):** a 2-line fix to two `verify_command`/
  `final_check` checks at verify-final (a foreign unparsable file in the live `plans/` corpus; a
  `weight_class` case mismatch against the quality ledger storing `SUBSTANTIVE`) changed the plan
  digest. That (1) staled the recorded `AcceptanceReview`, so the user had to re-accept the same
  deliverables; (2) re-armed a whole-plan question enumeration, which raised 18 candidates, none
  about the changed checks; (3) hit a review-round budget reported "exhausted at round 1", which
  required a whole-plan thinker review. Budget roughly one extra user ask plus ~30 engine calls
  for any verify-final check fix; keep final checks robust to live, shared corpora
  (explicit, bounded skip-lists) at authoring time.

- **R4 fix (2026-09-25, `convergence-levers-r1-r2-r4` plan, stage 2): the judge now runs strictly
  AFTER the stage's mechanical check, and a judge CALL failure fails genuinely open instead of
  wedging the pass.** Two of this leaf's own long-standing gaps are addressed here. First, a red
  `verify_command`/`landed` check previously did not stop `cmd_record_result` from also spending a
  judge call on the same submission; the check now runs first, and only a green result (or a stage
  with no check at all) reaches the judge — `_venue_tree_identity`/`_cached_check_hit` cache a
  green result against a content identity git itself computes: a disposable copy of the venue's
  real index (never the real one), `git add -A` + `git write-tree` against that copy via a
  `GIT_INDEX_FILE=<tmp>` env prefix, digested together with HEAD sha; fails safe (`None`, so the
  check always re-runs) on any non-zero/empty git call or on a gitlink (mode 160000) in the temp
  index. A repeated `record-result` on an unchanged tree skips re-running the command but still
  re-queries the judge every time (the judge is never cached, only the mechanical check is). Two
  documented limits: the cache assumes the check reads only the venue tree — a check that also
  reads files outside it (the plan TOML, `proposals.json`, ...) can be served stale even though its
  own venue is unchanged; and a change confined to a `.gitignore`d file is invisible to `git add -A`
  exactly as it would be to a real commit, so it never invalidates the cache. Second, and more directly
  relevant to the "stale"-wording confusion documented above: a `None` verdict (judge disabled,
  timed out, non-zero exit, no output, or an unparseable answer — every `_classify` fail-open path)
  now auto-records a `JudgeBypass(kind="fail_open", note=<the judge's own reason>)` bound to the
  submitted observation's sha256, and `gates.acceptance_review_blockers` accepts that bypass in
  place of a passing `StageReview` — the pass proceeds immediately, with no `stage-review --verdict
  override` round-trip needed for a judge-call failure. A **genuine** `revise` verdict (the judge
  answered and said no) is unaffected by this change: it still blocks, and still needs either a
  better observation or the override escape above. Every verdict, including `revise`, now writes an
  `acceptance_judge_verdict` entry to `state.log` (stage, verdict, reason, `observation_sha256`),
  which closes the "these counts had to be rebuilt from the transcript" observability gap the
  fourth occurrence hit — a future occurrence can read `state.log` directly instead of replaying
  the session transcript by hand. `advisor.acceptance_judge` also now shares `_classify`/
  `_record_result`/`_record_raised` with `judge_binary_ask`, so every call (verdict or fail-open)
  writes a `judge_ledger` `decided` line — previously it called `begin_attributed_call` but never
  `decided`, so a busy session's judge calls left zero ledger rows.

- **FIFTH occurrence (2026-10-01, `pre-land-instruction-smoke-test` plan, stage 3) — first
  observed CONVERGENCE via resubmission since the R4 fix, not an override.** Unlike every prior
  occurrence above, this one cleared with a genuine `pass` verdict after 3 resubmissions, each
  addressing the judge's stated gap concretely (read the reason straight from `state.log`'s
  `acceptance_judge_verdict` entries per the R4 fix, rather than hunting the ledger) — no
  `stage-review --verdict override` was needed. The gaps named were narrower and more literal than
  the "aggregate vs specific" goalpost-moving documented above: round 1 named five missing
  sub-claims by topic (canon-snapshot evidence, named evidence files, installer confirmation,
  "no root created"), round 2 named one of those five still missing, round 3 pointed at a single
  clause — the `expected_result_image`'s "with an explicit message" — and was satisfied once the
  observation quoted the literal refusal string verbatim. Tentative read: a judge gap stated as a
  *specific missing clause* (quote this exact fact) converges on resubmission; a judge gap stated
  as a *qualitative adequacy complaint* ("doesn't demonstrate", "asserts a proxy for") is the
  pattern that goalpost-moves instead — consistent with, not yet proof against, the open mitigation
  proposed above (bound the judge's demand to "name ≥N concrete facts"). Same plan separately
  reproduced the "Related friction at resolution" plan-digest-staling-`AcceptanceReview` bullet
  verbatim: a single narrow, non-substantive `invariants`-field clarification (no `criterion`/
  `verify_command`/`grants`/goal change) staled the already-recorded whole-plan review and forced a
  fresh `accept`, which — because `accept --author` must match `order.customer_id` — required a
  genuine new `AskUserQuestion` re-confirming the same R1-R6 verdicts rather than any self-granted
  bypass ([[resolve-by-user-needs-real-ask]]).

- **Mitigation applied (2026-10-01)** — at the user's request, `advisor.acceptance_judge` moved
  from the low tier (haiku) to the medium tier (sonnet), instead of leaving the open-ended
  adequacy call on the cheapest model. **Regression risk, stated first:** `advisor._prompt_argv`
  derived lean isolation from the tier (`lean = complexity == _JUDGE_COMPLEXITY`), so changing
  the tier alone would have silently dropped lean isolation for this judge. `_prompt_argv` now
  takes a keyword-only `lean` (default `None` keeps the tier-derived value for every other
  caller) and `acceptance_judge` passes `lean=True` explicitly; the test
  `test_acceptance_judge_dispatches_medium_complexity_with_lean_isolation` asserts model and lean
  on the same launch and was shown RED against the pre-change tree and against a naive tier swap.
  Mechanism: `_ACCEPTANCE_JUDGE_COMPLEXITY = "medium"`, and `JUDGE_REVIEWER` became the
  model-neutral `"judge:acceptance"`. Scope was kept narrow: the other nine binary judges in
  `scripts/agentctl/advisor.py` were checked the same day and showed only two latency-ceiling
  WARNs, unrelated to verdict quality, so they stay on haiku. The separate `_JUDGE_MODEL = "haiku"`
  judges in `agentctl/procedure.py`, `conditions.py` and `result_image.py` were not checked and are
  not changed. Every `agentctl` call is a fresh process, so new code applies at once; what persists
  is data: a `stage_review` written before this landed keeps its `judge:haiku` tag permanently
  (verdicts are never relabeled), a historical marker rather than a sign of stale code.
  `_record_stage_review` in `agentctl/cli.py` recognizes both tags as automated, so such a verdict
  stays replaceable by a fresh judge verdict instead of being frozen as a protected human override.
  2026-10-01 is the cutover date: `acceptance_judge` latency records mix haiku samples before it
  with sonnet samples after it, and its 185 s last-resort ceiling is still derived from the haiku
  family. The untried "name >= N concrete facts" prompt-bounding mitigation above remains
  available and is not superseded by this change.

## See also

- [[question-provenance-gate]] — the sibling plan-approval-axis gate (`premise` plugin); this
  leaf covers the resolution-axis acceptance-judge gate instead.
