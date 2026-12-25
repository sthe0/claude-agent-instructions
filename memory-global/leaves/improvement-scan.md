---
name: improvement-scan
guidance: "Use the scan to collect evidence and recommendations. Check the selected inputs and checkpoint before resuming. A report gives no authority to edit."
description: The standing, mechanized producer/skill pair for proactive self-improvement scanning — three producers (backlog reconciliation, session telemetry pattern detection, external-source reading), their distinct resume schemes, and the report-only boundary the CLI deliberately does not cross.
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: code
given_source: scripts/improvement-scan.py
created: 2026-08-28
last_modified: 2026-12-24
last_verified: 2026-10-20
---

# Improvement scan

## Difficulty

Two standing self-improvement responsibilities were previously done from prose,
by hand, re-derived on every visit: [[backlog-triage-practice]]'s cross-source
priority digest (gap #2, now closed) and [[systemic-pattern-scan]]'s manual
cross-session friction scan. Both are decidable-from-observable-inputs
collection/scoring work wearing a judgment-only task's clothes — the
mechanizable rule part (collect, diff, score, rank, dedup) was tangled up with
the genuinely-judgment part (classification, functional-ground statement,
never-auto-select). `scripts/improvement-scan.py` separates the two: the
script owns the rule part; the `improvement-scan` skill
(`skills/improvement-scan/SKILL.md`) supplies the perception part at each seam
the script's own closed vocabularies gate.

## Regularity

scripts/improvement-scan.py is a standing producer set for proactive self-improvement scanning. Its `backlog` producer diffs the Core+Org backlog against a frozen PriorBoard snapshot; its `telemetry` producer reads append-only session ledgers through an mtime-gated LedgerCursor; its `sources` producer reads user-curated external feeds through a SeenCursor that advances only after the model's claims for the entries are accepted; its `loss` subcommand ranks the board by min/week from distinct sessions showing an item's signature; and its `report` subcommand renders every stored Finding cost-first. The resume schemes differ because the inputs differ: the backlog is a live, externally mutated list (so a baseline diff is needed to tell a closed-then-reopened item from an untouched one), a ledger only grows (so a position cursor suffices), and a feed is a sliding window (so an entry is either seen or new). No producer and no report renderer files a difficulty, dispatches a specialist or picks an item to work on; scripts/tests/test_improvement_scan.py asserts this through ast_purity.impure_names. The SessionStart due-hook in scripts/hook-session-due.py only counts already-stored open findings and prints a reminder naming the skill; it runs no producer.

## Given

Given from code: `scripts/improvement-scan.py`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

Reading scripts/improvement-scan.py and scripts/hook-session-due.py finds a producer, the report renderer or the due-hook that files a difficulty, dispatches a specialist, selects an item to work on, or runs a producer; or finds that the backlog, telemetry or sources producer resumes by a different scheme than the one named.

## Guidance

### The three producers

- **`backlog` subcommand** — reconciles the Core+Org backlog against the local
  board state file (see [[backlog-triage-practice]] § Reuse across runs).
  Two phases: phase A (`--emit-worklist`) collects raw records and diffs them
  against that file, emitting only new/changed items plus `closed_refs`; phase B
  (`--worklist --classifications`) takes a live session's judgment
  (breadth, cost_to_resolve, in_flight, recommended_next_step — validated against
  closed vocabularies, rejecting the whole call on the first out-of-vocabulary
  value; optional `addresses` — 12-hex telemetry store keys the item removes,
  shape-checked at phase B and joined to the cluster's measured cost at
  report time) and merges item metadata from `--worklist` (a gap exits 2 naming the ref),
  keeps the old rubric score (breadth_weight × recurrence_mass / cost_to_resolve) as a
  tie-break input only, and writes both the new board to the state file and `Finding` rows to
  the durable store. Phase B also takes the loss fields the model judges: `signatures`,
  `minutes_per_occurrence` with `minutes_basis`, `precision` with `precision_sample`, `family`,
  `silent_estimate`.
- **`loss` subcommand** — the third input, reading session transcripts. It counts the distinct
  sessions per window that show an item's signature, adjusts by the judged precision, and ranks
  the board by min/week (est sessions × min/occurrence ÷ (days/7)). A family of overlapping
  items is one row whose loss is taken over the union of its members' sessions, never summed.
  Items without a signature go to the silent lane with a qualitative estimate; items with
  neither are listed as awaiting classification. Severity and fix cost are tie-break inputs
  only. Counting rules, hit cache and flags: `docs/operations/improvement-scan.md`.
- **`telemetry` subcommand** — scans recent session ledgers for recurring
  friction patterns. Two modes: scan mode (`--emit-evidence`) reads the policy
  ledger and spawn rows since the last cursor position and emits an evidence
  bundle; grounds mode (`--grounds`) takes a live session's stated
  <!-- Language exception: симптом/функция are the settled SMD source-ontology terms [[function-place-difficulty]] types; preserved verbatim for traceability. -->
  `functional_ground` per candidate (the симптом-vs-функция distinction — see
  [[function-place-difficulty]]), dedups against the current board and against
  existing experience leaves, and stores survivors as `Finding` rows.
- **`sources` subcommand** — the third producer: reads a user-curated list of
  external sources (`scripts/external-sources.toml`) weekly and picks up only
  entries it has not seen. The model produces one cached claim per entry
  (difficulty removed, mechanism, evidence level, candidate new feeds); code
  validates it against closed vocabularies. An idea reaches the report's main
  lane only when its `addresses` exactly match one of our own open difficulties
  (a telemetry store key or a backlog `source_ref`), ranked measured > anecdote >
  opinion; ideas matching none are listed apart, unranked. Each candidate source
  is a dossier row of separate signals (no composite score). Adding a source
  stays the user's act. Stored ideas are advisory rows of kind `external-idea`
  and never enter the difficulty cost bands.
- **`report` subcommand** — renders every stored `Finding` from the producers
  into one cost-first-ranked report (measured cost bands never interleaved
  with unmeasured ones), followed by the three external-source lanes.

### Why different resume schemes, not one

- **Backlog** uses `PriorBoard`: a frozen baseline JSON snapshot, diffed
  against fresh collection on each run. Right for it because the Core+Org
  backlog is a live, externally-mutated list (items close, get relabeled,
  gain cluster-mates) — the diff has to be against the *board's last known
  state*, not against a point in time, or a closed-then-reopened item and a
  merely-untouched item become indistinguishable.
- **Telemetry** uses `LedgerCursor`: an mtime-gated position per session
  transcript. Right for it because session ledgers only ever grow (a
  transcript is append-only within a session, and past sessions are immutable
  once closed) — a position cursor is cheaper and sufficient, and a
  baseline-diff scheme would force re-reading every historical session on
  every run for no benefit.

- **Sources** uses `SeenCursor`: the set of entry ids already judged per source,
  advanced only after the model's claims for those entries are accepted, over a
  bounded FIFO queue. Right for it because a feed is a sliding window — an
  entry is either seen or new, and a failed run must leave its entries new.

A single unified resume scheme was considered and rejected: forcing the
externally-mutable backlog through a position cursor would silently miss
external edits between runs; forcing the append-only ledger through a
baseline-diff would re-read strictly more data for the same result.

### The report-only boundary

No producer, nor the `report` renderer, ever files a difficulty,
dispatches a specialist, or picks an item to work on — asserted by
`scripts/tests/test_improvement_scan.py` via `ast_purity.impure_names`. The
`improvement-scan` skill inherits this boundary explicitly (its own §
Boundary): it hands the user one ranked report and stops; starting work on any
one finding is a separate, later, explicit appeal naming that finding — the
same invariant [[backlog-triage-practice]] states for its own procedure step 6.

The `loss` subcommand stays inside this boundary: it reads transcripts and rewrites the board
file and findings store, and it only ranks. It files nothing and selects no work.

### The due-hook is a nudge, not a trigger

The improvement-scan check in `scripts/hook-session-due.py` (SessionStart, throttled 7 days) never
runs either producer. It only counts already-stored, still-open findings
carrying the improvement-scan source tag and, if any are open, prints a
reminder naming the skill. Running the producers, supplying classifications,
and rendering the report all remain a live session's work, invoked via the
skill.

## See also

- [[backlog-triage-practice]] — the priority rubric and classification
  vocabulary the backlog producer's phase B applies; § Identified engine gaps
  #2 records this producer as its closure.
- [[systemic-pattern-scan]] — the manual cross-session friction scan the
  telemetry producer mechanizes the collection half of.
<!-- Language exception: симптом/функция are the settled SMD source-ontology terms [[function-place-difficulty]] types; preserved verbatim for traceability. -->
- [[function-place-difficulty]] — the симптом/функция distinction behind
  `functional_ground`, required at the telemetry producer's grounds-intake
  step.
- `docs/operations/improvement-scan.md` — command-line reference for
  `scripts/improvement-scan.py` outside the skill's own orchestration.
