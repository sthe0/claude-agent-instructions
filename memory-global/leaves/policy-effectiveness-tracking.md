---
name: policy-effectiveness-tracking
guidance: "Measure cost, latency and observed outcomes separately. Compare similar tasks, account for missing feedback and identify the active client and profile."
description: Standing instrument that tracks the model/sub-agent invocation policy over time along two axes — efficiency (token cost, $, the user's attention) and effectiveness (proxies for task-resolution quality) — via a per-session ledger + weekly scorecard, so "policy → measured outcome → policy adjustment" is a closed loop instead of a hand-computed one-off jq audit.
schema: difficulty/v1
type: reference
refs:
  - delegatable-work-patterns
  - token-economy-plan
  - coordinator-objective
  - self-improvement
  - quality-regression-investigation
created: 2026-06-17
last_modified: 2026-12-24
last_verified: 2026-07-28
---

## Current guidance

Compare like tasks over matching time windows. Check the client, launcher, model, billing basis and missing observations. Treat prices in the dated examples as estimates for the original setup. The project-specific billing reference in the July entry is historical. For current interpretation use [[coordinator-objective]].

## Difficulty

The model/sub-agent invocation policy (CLAUDE.md § Cost discipline + § Recognizing when to delegate, operationalized by [[delegatable-work-patterns]]) is only ever measured **ad hoc**. The 48h audit that produced `delegatable-work-patterns.md` (2026-06-17: 21 haiku / 0 sonnet / 27 opus spawns, 44/48 `model:"inherit"`→opus, ~2150 inline main-thread Read+Bash, `Agent` used in only ~21/65 sessions) had to be hand-computed with throwaway `jq`. There is **no standing instrument, no trend, and therefore no closed loop** from "policy → measured outcome → policy adjustment": a rule can be added to CLAUDE.md and no one can tell, a window later, whether it moved the metric it targeted.

## Order & criterion

The instrument is `scripts/policy-scorecard.py` over a per-session ledger `~/.local/log/claude-policy-ledger.jsonl` (one upsert-keyed JSON row per session; a session is re-scanned only when its transcript mtime grew; a manual `quality_rating` survives re-scans). It reuses `scripts/cost-report.py`'s pricing/usage/attention helpers (imported by path — no copy-paste).

**Metrics per session** (efficiency, compliance, attention, effectiveness):

- **Efficiency** — tokens by model (in/out/cache_read/cache_create), main thread (opus) vs `subagents/*.jsonl` (their own model); `$` via the reused pricing table; cache-read share of cost; `$`/session.
- **Policy compliance (headline)** — `Agent` spawn count + model mix; **inherit→opus rate** (spawns that ran opus with no explicit cheap `model:`); **missed-delegation clusters** = main-thread runs of ≥8 consecutive mechanical calls (Read / Bash `cat|grep|rg|tail|head|sed|awk|jq|yt|curl-poll` / Grep / Glob) uninterrupted by an `Agent` spawn — operationalizes Patterns A & B of [[delegatable-work-patterns]].
- **Attention** — AskUserQuestion, your prompts, interrupts, likely-correction prompts (reused `CORRECTION_RE`).
- **Effectiveness proxies** — resolution-confirmed (user-side confirmation phrase present), `REPLAN` count, `overcome-difficulty` invocations, sub-agent failures/non-clean returns, rework edits (repeated edits to the same file path).
- **Manual quality** — `quality_rating` (1–5) + note, attached out-of-band in **batch during the weekly review** (no per-resolution friction, no LLM-judge token cost).

**Modes:** `policy-scorecard.py [--days N] [--project P]` (upsert + print scorecard with trend-vs-previous-window arrows + a Flags section); `--ledger-only` (upsert silently, for the hook); `rate <session_id> <1-5> [--note "…"]` (attach a manual rating; accepts an unambiguous session-id prefix).

**Cadence:** The policy-scorecard check in `scripts/hook-session-due.py` (SessionStart, throttled once/7d via `~/.local/state/claude-policy-scorecard.stamp`) prints a one-line stderr nudge to run it. Nudge only — it does not auto-scan. Cron is avoided on purpose: recurring crons auto-expire after 7 days, breaking a weekly cadence; a throttled hook survives restarts and never expires.

**Sibling instrument — budget calibration.** `scripts/budget-calibration.py` closes the same loop for the spawn budget tiers specifically (`budget-small/medium/large-usd` in `config.md`), which label expected size. Check the actual `--max-budget-usd` value on the selected launcher. A caller can lower the configured `spawn-runaway-ceiling-usd`. See [[coordinator-objective]] for quota and charges. It groups realized spend from `claude-spawn-costs.jsonl` and the task-type-enriched `claude-task-quality.jsonl` by (spawn `kind` × `budget_tier`) and by (`weight_class` × `deliverable_kind`) over `--last N` (default 50) or `--all`, and flags a tier to raise (realized p90 above it) or lower (median far below it). The budget-calibration check in `scripts/hook-session-due.py` mirrors the SessionStart cadence above (throttled once/7d) and, only on a flag, nudges toward `self-improvement` to adjust the `config.md` tier values. Full detail in the code header, not duplicated here.

**Criterion (review procedure — this is the loop closure).** When a Flag fires —
- inherit→opus rate > 0.5,
- missed-delegation clusters > 0.5/session,
- `$`/session up > 25% vs the previous window,
- spend rate per active day > 1.5× the trailing 4-window baseline **and** `$`/prompt not improving,
- sub-agent **process**-failure rate (spawns exiting non-zero) > 1.5× the pooled trailing 4-window baseline,
- resolution-confirmed rate down > 10 points,
- avg manual quality < 3 or down > 0.5 —

→ invoke `self-improvement` to adjust the policy (a CLAUDE.md rule, a delegation default, a hook), **then record the adjustment + the observed metric movement one window later in this leaf** (a Contexts entry). An adjustment with no recorded subsequent movement has not closed the loop.

**Flags carry closure state.** Each fired flag is also upserted into the shared findings store (`scripts/self_diagnose_store.py`) as a `policy-flag` finding, keyed by flag kind + window granularity and never by the formatted message, with the act above as its remediation text. So a standing flag is one row that ages, can be acked or snoozed, re-surfaces once per session at the turn boundary until it is closed, and is resolved out automatically when it stops firing — rather than a stdout line that dies with the run. The scorecard stays a pure reader; routing consults no model and changes nothing it prints.

## Contexts

- **2026-06-17 — instrument built (origin).** Created `policy-scorecard.py`, the ledger, the SessionStart nudge, and this leaf (plan `deep-watching-moore.md`). Baseline reproduction (`--days 2`) matched the hand-computed audit: 54 spawns (28 opus / 22 haiku / 4 sonnet), 46/54 no-explicit-model (24 resolved opus), 2446 main-thread Read+Bash, `Agent` in 23/77 sessions — every ratio matching the 65-session morning audit, absolute counts marginally higher only because the window is measured from wall-clock and captured ~12 newer sessions. First real review (thresholds, first ratings) is pending with the user. No metric-movement entry yet — the loop is armed, not yet closed once.
- **2026-07-03 — per-task quality axis added (quality-regression-tracking).** Trigger: the user's evaluation «после правок инструкций ты стал хуже решать задачи» — the batch manual `quality_rating` was too coarse/late to catch an instruction-edit regression. Extension: `agentctl resolve --quality 1-5` (user-confirmed at every resolution gate) → `~/.local/log/claude-task-quality.jsonl` rows stamped with `instructions_head`; scorecard session rows gained `instructions_head` + user-signal counters (`n_user_questions`, `n_freetext_askuser_answers` beside the existing corrections/interrupts); new flags (task-quality avg < 3.5 or down > 0.5; correction/free-text rate up > 50%) print the suspect instruction-commit range + a hint to run `scripts/quality-regression-investigate.py`. Procedure and fix ladder: [[quality-regression-investigation]]. Metric movement to watch: the new flags stay silent over subsequent windows while instruction edits continue.
- **2026-07-21 — budget calibration instrument added (flat-mode-budget-calibration).** Trigger: the user's directive «во flat-режиме не стоит ограничивать спавны по стоимости ... но записывать потраченный бюджет стоит, чтобы потом использовать эту статистику для коррекции бюджетов» — the per-tier `budget-{tier}-usd` cap was one number playing two incompatible roles (an expected-size label and a runaway kill-switch), so a legitimate large spawn could be truncated on flat billing where the dollar figure carries no money-saving function (see [[flat-max-billing-cost-framing]]). P1 split the roles: `config.md` gained `spawn-runaway-ceiling-usd` (25.0, ~3× the large tier) as the single applied `--max-budget-usd` kill-cap regardless of tier, with `budget-*-usd` demoted to telemetry labels + an optional 2×-tier soft-warn (no kill); fallback to `budget-large-usd` if the ceiling key is ever absent, so the backstop can't silently vanish. P2 enriched `_write_quality_row` (`claude-task-quality.jsonl`) with `weight_class`/`deliverable_kind`/`route`/`budget_tiers` (additive, already computed at classify — previously dropped before the write), with the `spawn_count==0` contract marking "no spawn spend recorded" distinct from "$0 task". P3 is the instrument described above (`budget-calibration.py` + the budget-calibration check in `hook-session-due.py`). Metric movement to watch: no calibration history exists yet at write time — the first real Flags read is pending until enough tasks accumulate spawn-costs + task-quality rows across tiers; revisit this entry once `--all` shows a stable group with n large enough to judge (a handful of tasks is not enough to move a tier).

- **2026-07-28 — flags acquired closure state, and the sub-agent failure axis was rebuilt (efficiency-observability-loop, stage 8).** Trigger: two silent failures found in the instrument itself. (1) **A flag had no act step.** Every Flag was a string printed once and discarded, so nothing recorded that it had fired before, nobody could ack it, and "it stopped firing" was unobservable — the review procedure above existed only as prose with no state to hang it on. Extension: fired flags are routed into the stage-5 findings store as actionable `policy-flag` findings under stable keys (see § Order & criterion), reusing that store's schema, once-per-session surfacing, debounce, ack/snooze and resolve-out unmodified; a `source` field partitions the resolve-out so the two producers cannot wipe each other's worklists. (2) **The `subagent_failures` metric was not a failure rate.** It was a marker-word regex over the joined text of *every* tool result — a `Read` of a file containing `ESCALATE:` counted, and ~93% of its matches were incidental — divided by native `Agent` uses, a different population; its "rate" reached 2.65 and rendered as sound for six weeks. New axis: sub-agent **process**-failure rate, joined to the spawn ledger (`claude-spawn-costs.jsonl` via `agentctl.cost.read_rows`), numerator and denominator over the same rows — `exit_code != 0` out of `event == "spawn"`. The protocol axis (`malformed` / marker-parse) is deliberately kept separate rather than averaged in: at the pinned snapshot 41% of spawns were malformed against 14% exiting non-zero, so a blend would describe neither. The old counter is relabelled in the render, not deleted, with the ledger-derived figure printed beside it. Threshold 1.5× the **pooled** trailing 4-window baseline (proportions from unequal denominators do not average), with a rule-of-three floor for a failure-free baseline; calibrated on the metric's own distribution at a pinned snapshot (`--calibrate-failure-rate --calibrate-until 2026-07-28`, 1182 spawn rows, 36 rolling samples) and pinned by a test that re-derives it. **Honest limit:** that history contains no failure episode, so the threshold is calibrated for *silence* — it can say what is clearly normal and cannot say from this data what a real degradation looks like. **Metric movement to watch — NOT YET OBSERVED, due one window later:** the `policy-flag` finding kind should appear in the store only when a flag genuinely stands (first live firing is still pending — the store file does not exist yet, and a clean scan will not bring it into existence: `upsert_findings` skips the write when the finding set is empty *and* no store exists, so the file's presence stays readable as "something once fired"), and the process-failure rate should stay inside its band while the W29→W30-style volume growth continues. Revisit this entry after the next weekly scorecard run.

## Cost

The instrument's per-run cost is one transcript scan of in-window sessions, made cheap by the mtime-gated upsert (only changed sessions re-read) — the same economy [[token-economy-plan]] is built on. The cost it **removes** is the recurring hand-computed `jq` audit (≈30+ min each) *plus* the larger cost of an unmeasured policy: a delegation/model rule that silently fails to move its target metric, paid as opus-rate inline work indefinitely. See also [[coordinator-objective]] for the metric axes this scores against.
