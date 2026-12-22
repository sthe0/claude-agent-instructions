# Improvement scan

> Command-line reference for `scripts/improvement-scan.py` — the standing self-improvement
> producer/report CLI. For the orchestration that ties these commands into one live-session flow,
> see `skills/improvement-scan/SKILL.md`; for the underlying model, see
> `memory-global/leaves/improvement-scan.md`.

## Overview

`scripts/improvement-scan.py` provides six subcommands (`backlog`, `loss`, `telemetry`,
`sources`, `substrate`, `report`). Each does only the mechanizable rule
part of its responsibility — collection, diffing, scoring, deduplication, rendering — and leaves
every judgment call (classification, functional-ground statement, which candidate is worth acting
on) to whichever live session drives it via the `improvement-scan` skill. The CLI never files a
difficulty, dispatches a specialist, or picks work; it only reports.

## `backlog` — Core+Org backlog reconciliation

Two phases, run in sequence with a classification step in between:

```
python3 scripts/improvement-scan.py backlog \
  --emit-worklist <worklist.json> [--channel <name> ...]
```

Phase A collects raw backlog records (from `--channel`, repeatable, or the configured default
channels) and diffs them against the board state file. Emits only new/changed items plus
`closed_refs`, not a full re-derivation.

The durable board is a **local state file** — `$IMPROVEMENT_SCAN_BOARD_STATE`, default
`~/.local/state/improvement-scan/board.json`; the env var moves it for every subcommand,
`backlog --board-state` for `backlog` only. Phase B writes it atomically (nothing under
`--dry-run`); phase A, `telemetry --board` and `report --board` read it by default. With no state
file phase A cold-starts from an empty board and prints one stderr note; an unreadable or
other-schema state file is moved to `board.json.bak` first, so the next write cannot clobber the
only copy (one rotation: an earlier `.bak` is overwritten). An explicit `--prior` or `--board`
overrides the default; `--out` additionally writes a copy of the board.

A published artifact is a view of that file, never an input: `Artifact action:"read"` returned
HTTP 451 for an artifact minutes after the same session published it, so an artifact cannot be
read back as the store.

```
python3 scripts/improvement-scan.py backlog \
  --worklist <worklist.json> --classifications <classifications.json> \
  --store <store-path>
```

Phase B takes a classifications file (`{"items": {<ref>: {breadth, cost_to_resolve, in_flight,
recommended_next_step, blocked_by?, addresses?}}, "closed_refs": [...]}`) and merges each item's metadata
(title, functional_ground, severity, severity_labeled, reporter, evidence, cost_estimate,
source_digest) from `--worklist`; a field the classification names wins over the worklist's.
Without `--worklist` the classification must carry title, functional_ground, severity and
source_digest itself. An unknown ref, a missing field, or a worklist ref left unclassified
exits 2 naming the ref, as does an `items` that is not an object. `closed_refs` falls back to the
worklist's list when the classifications file carries none. It validates every field against its
closed vocabulary (rejecting the whole call on the first out-of-vocabulary value), scores and
computes the old rubric score (`breadth_weight`, `recurrence_mass` and `cost_to_resolve`, kept
as `old_score`), which is now a tie-break input only; the rank itself is min/week from the
`loss` subcommand below (until `loss` has run, the board still carries an old-formula `rank`,
which the report ignores). It applies the hard partial order from any explicit `blocked_by`
edges, writes the new board JSON to the state file, and stores `Finding` rows.

A classification may also carry the loss fields: `signatures` (list of non-empty strings),
`minutes_per_occurrence` (number > 0) with `minutes_basis`, `precision` (0..1) with
`precision_sample` `{n, true}`, `family` (string) and `silent_estimate` (non-empty string).
They are validated on shape; a bad one exits 2 naming the ref. A re-classified item inherits
its previous loss fields. An amendment-only entry for a carried item may hold any subset of
these keys plus `addresses`. Phase A's worklist also lists `loss_unclassified`: open board items
with neither signatures nor a silent estimate.

Migration: a board written before the loss fields existed loads without loss. Every item keeps
its old classification, score and `severity_labeled`, and gains empty signature and precision
fields. Old boards never stored `severity`, `cost_to_resolve` or `old_score`, so these load
empty: fix cost sorts as unknown and the old-score tie-break falls back to the legacy score
until the item is re-classified. Such items sit under *Awaiting loss classification* until classified; none is dropped.

`addresses` is an optional list of 12-hex telemetry store keys (the `Store key` the report
prints) naming the measured cluster(s) a backlog item removes. Phase B checks only the shape
(anything else exits 2 naming the ref) and persists it on the board; whether a key still
resolves is decided at report time, because clusters resolve out between runs. A classification
carrying only `addresses` for a ref already on the board (and not in the worklist) amends that
item: it replaces its `addresses` (`[]` clears) and changes nothing else; any other field on
such an entry, or a ref on neither the worklist nor the board, exits 2.

## `loss` — measured-loss ranking

```
python3 scripts/improvement-scan.py loss [--board-state <path>] [--days 14] [--until <iso>] \
  [--projects-root <dir> ...] [--hits-cache <path>] [--emit-samples <samples.json>] \
  [--sample-size 10] [--store <store-path>]
```

Reads the board state file, counts for every item with `signatures` the distinct sessions
whose transcripts hit a signature inside the window, and rewrites the board with each item's
`loss_measurement` and lane `rank`. Rank is min/week = est sessions/window × min/occurrence /
(days/7). Counting surfaces are `tool_result` blocks, `system` entries and attachments whose
type starts with `hook`; assistant text, thinking, tool_use inputs and user text never count.
Known limit: `async_hook_response` attachments are not counted as hits. A `tool_result` whose
originating call was discussing or filing (input holds the signature, `#N` / `issues/N` of the
item, or `gh issue` / `file-difficulty.py` / `improvement-scan.py`) is excluded.

Hit cache: `~/.local/state/improvement-scan/loss-hits.json` (`--hits-cache`), keyed per
transcript by mtime and size, holding timestamps of hits per signature. A transcript is reopened
only when it grew or a signature it has not scanned yet is wanted; a transcript last modified
before the window start is skipped. A corrupt or absent cache is a full rescan. `--dry-run`
writes neither cache nor board.

`--emit-samples` writes seeded excerpts (one hit per session, up to `--sample-size`) for the
items whose `precision` is missing or was judged on a different signature set. The model judges
them and amends `precision` and `precision_sample` through phase B. Unjudged precision counts as
1 and the row says so (upper bound).

Report lanes, in order:

- **Measured loss**: columns min/week, sessions/window raw → estimated, min/occurrence, basis,
  fix cost, members.
- **Silent lane**: items without a signature, with their qualitative estimate.
- **Awaiting loss classification**: items not yet rankable or silent-qualified: no signature
  and no silent estimate; or signatures but no `minutes_per_occurrence`; or no `loss`
  measurement yet, or one older than the current signature set (run `loss`). A signature
  without measurement is never moved into the silent lane.

Every open item is in exactly one row. A family (shared `family` id) is one row: its loss is
computed once over the union of its members' hit sessions, each shared session charged at the
per-session max of p × minutes, so a family is never the sum of its members. In the loss lane,
rows sort by min/week descending, then tie-break inputs: severity (labelled first, higher mass
first), fix cost ascending, old score descending, ref. The silent and awaiting lanes sort by the
tie-break inputs alone. `blocked_by` is a hard order only within a lane; an edge crossing lanes
imposes none.

`report --board` JSON carries `findings`, `loss`, `silent` and `awaiting`; a `loss` row has
`ref`, `family`, `members`, `min_per_week`, `sessions_hit`, `sessions_est`, `min_per_occurrence`,
`basis`, `fix_cost`, `window_days`.

### Design choices

`loss` enumerates transcripts through `config_root.iter_transcripts` (subagents included) over
the same `projects_roots()` root set that `policy-scorecard` globs, so both see the same sessions. The hit cache is a new mtime-gated file
instead of `LedgerCursor`: the cursor stores one position per session for one fixed question,
while the loss scan asks a different question per signature, and a changed signature set must
rescan without resetting anything else. A per-transcript cache keyed by signature does that.

## `telemetry` — session pattern detection

Two modes:

```
python3 scripts/improvement-scan.py telemetry --emit-evidence <evidence.json> --days <window>
```

Scan mode uses a half-open interval ending at the scan start or the ISO time
given with `--until`. The policy ledger keeps the whole-session statistics and a
separate dated slice for detectors. Only recorded engine transitions count as replans.
Repeated message IDs contribute usage once across the main and child transcripts.
Unpriced model tokens have their own buckets and contribute to token totals only.
The evidence bundle reports the number of unpriced messages in the window.

Interface findings count distinct plan and unit pairs in the bound engine session.
An override cancels the last finding. For older records without a severity, the
same review and concern must have a matching blocking disposition in engine history
within five seconds. Unresolved old entries are excluded. The scan reads the
escalation ledger once. Changes to detector results, transcript mtime or window
length invalidate the cursor. Use a new cursor for a full replay. A stale
whole-session total cannot substitute for missing dated evidence during a degraded run.

The ledger refresh is bounded at
900 s (a catch-up refresh after a long gap rescans hundreds of sessions); set
`IMPROVEMENT_SCAN_REFRESH_TIMEOUT_S` to a positive integer to override. A refresh that fails or
exceeds the bound still makes the run DEGRADED (exit 1). The `--emit-evidence` and report outputs
are plain overwrites with no `.bak`; only the board state file is backed up.

```
python3 scripts/improvement-scan.py telemetry --grounds <grounds.json> \
  [--board <board.json>] --store <store-path>
```

Grounds mode takes a list of ground records (`detector`, `functional_ground`, `title`,
`evidence_refs`, optional `cost_signal`, optional `recommended_next_step`), dedups each against the
given board and against existing experience leaves, and stores survivors as `Finding` rows —
logging every dedup outcome, not just the ones it keeps.

The experience-leaf dedup is a two-step join. `record-experience.py search` only nominates
candidate leaves (ranked by term overlap, no cut-off); a model judge
(`agentctl/advisor.py::judge_same_difficulty`) alone decides whether a ground is the same
difficulty as a candidate. The run prints one summary line, `dedup outcomes: no-match=N
dedup-match=M board-match=B search-failed=K judge-unavailable=J`. `judge-unavailable` means no
verdict was obtained (the `AGENTCTL_ADVISOR=0` killswitch, a timeout, an unparseable answer) and
the finding is stored anyway; `search-failed` means the search subprocess itself failed.

A ground is judged against the board's open items the same way (word overlap nominates, the
judge decides; identical text joins outright), so a reworded ground is a `board-match`, not a
new finding. `file-difficulty.py` — the step after the scan — checks open records before filing:
on a judged match it files nothing and comments the evidence on the matched record (exit 0),
or under `--no-comment-on-match` refuses naming the ref (exit 3).
`record-experience.py new` likewise asks a judge before refusing in favour of `extend`.

## `report` — unified ranked output

```
python3 scripts/improvement-scan.py report --store <store-path> --format md|json
```

Renders every stored `Finding` from both producers into one cost-first-ranked report, never
interleaving measured and unmeasured cost bands. With a readable `--board` (default: the board
state file) the loss lane opens the report; the silent and awaiting lanes follow the measured
telemetry findings.

At report time each backlog item's `addresses` keys are looked up among the open telemetry rows
of the same report. The highest measured cluster cost among them (or the item's own measured
cost, if larger) becomes the item's cost, shown with a `via <key>` note when the cluster's is the
larger; the item then follows its cluster's own row at equal cost, by proxy score. The cost is
copied, never summed across items sharing a cluster. Keys matching no open row are listed as
`dangling` (markdown and JSON) even when another key resolved; an item whose keys match only
unmeasured rows, or none, stays in the unmeasured band.

The report ends with the `substrate` section (JSON key `substrate`, with a `status` that names
why it was not computed — no telemetry record, a missing config row).

## `substrate` — difficulty mass per functional place

```
python3 scripts/improvement-scan.py substrate [--format text|json] \
    [--threshold N | --threshold-above-max | --calibrate --places N] \
    [--check [--min-findings K] [--expect-threshold V]] [--now ISO]
```

Reads the telemetry record read-only (`lib/telemetry/substrate.py` over `report.tasks()` and
`report.difficulties()`) and ranks functional places by the severity mass of the difficulties
attributed to them. A difficulty is a DIAGNOSING interval (entered by a failed stage, an effort
firing or a review-cycle limit; closed by the next `replan`, `unblock` or `reset`), weighed by
`severity.toml`: its duration band, `never_closed` when its task ended with it open,
`interval_unknown` for an imported cause no interval was aligned to. An open interval of a running
task weighs nothing. A task has ended when RESOLVED or silent longer than
`telemetry-abandon-window-days`. Each difficulty counts at the place of its cause's registry entry
(the cause's own place when it names none) and of every composite above it through `part_of`,
once per place. Place `none` and synthetic tasks are left out.

A finding is every place whose mass reaches `substrate-mass-threshold` (read from the `config.md`
beside the script; absent with no `--threshold` → exit 2). `--threshold-above-max` uses the
largest mass + 1. `--calibrate --places N` needs no threshold: it walks the ranking, skips a
place `part_of`-related to a higher counted one, and prints the Nth counted place's mass, its
ties, the total mass, the counted share and the machinery-induced share. It proposes and stops.

## Time profile

The time profile (`scripts/lib/time_profile.py`, decayed per-session means in
`lib/time_profile_uncertainty.py`) feeds the scan in two places: a measured minutes figure for the
loss ranking and the "Where the time goes" report section. Nothing here files or dispatches.

**`mechanism`.** A board item may carry `mechanism`, a profile key: `unattributed`, or a key that
starts with one of `time_profile.KEY_PREFIXES` (`user:`, `wait:`, `model:`, `tool:`, `skill:`,
`mcp:`, `hook:`, `node:`, `spawn:`, `judge:`). Anything else is rejected at the classify step, naming the item. It is
supplied like `addresses`: in a full entry, or alone on a carried item (an amendment that changes
nothing else); an absent key keeps the old value and `""` clears it. A board written before the
field existed loads with `""` and ranks exactly as before.

**Measured vs guess.** The measurement for a key is the decayed mean of its conditional minutes
(`minutes_when_present`: the time per session in which the key occurs at all), with its standard
error and effective sample size `n_eff`. For an item whose `mechanism` has such a figure with
`n_eff >= 2` and a defined standard error, the mean replaces `minutes_per_occurrence` in the
ranking, and the item is loss-ready without a guess. Otherwise (no mechanism, no figure for the
key, `n_eff < 2`, or an undefined SE) the item's own guess is used exactly as before. A measured
figure is the whole time the mechanism takes, so it is an upper bound on the loss a fix could
remove; the basis text says so. Each loss row carries `minutes_source`: `measured`, `guess`, or,
for a family, `measured` only when every ready member was measured, `mixed` when some were, else
`guess`. Phase B's rank recompute and the `loss` command use the guesses only, so the board's
persisted `rank` can differ from the order of `report`'s lanes, which are recomputed with the
measured minutes: an item with a measured mechanism and no guess is awaiting on the board but
sits in the report's loss lane.

**"Where the time goes".** The section follows the measured-loss lane (markdown) and is the
top-level `time_sinks` key (JSON). Rows are the heavy keys of the partition (`heavy_keys`: those
whose mean exceeds the unattributed remainder) in decreasing decayed mean minutes per session
± SE, with the share of agent-active time (wall-clock without user wait), `n_eff` and the
dominant Core sha: the sha whose sessions have the largest summed decay weight for that key, a
tie going to the sha of the most recent session; a session with no sha counts as `unknown`.

**Reading the profile.** `report` reads the profile only with `--time-profile-state [DIR]` (bare
flag: `TIME_PROFILE_STATE_DIR` or the default state directory). It runs only when `<DIR>/sessions`
exists, i.e. after an earlier `agent-report time-profile` run left a cache, and then re-reads just
the sessions that changed; it never starts the first full pass (minutes of work). Without the
flag or without a cache the profile is treated as empty.

**Edge cases.** The heading is always printed. When it has no rows, `time_sinks` is `[]` and
`time_sinks_status` (also in the markdown wording) says why: `not-requested` (no flag),
`no-cache`, `error` (the cache could not be read; the error goes to stderr) or `empty` (no
profiled sessions); with sessions but no heavy key it says that. Child sessions are not counted
as sessions; their time lies in the parent's overlays.

## `sources` — external ideas

```
python3 scripts/improvement-scan.py sources --emit-items items.json
python3 scripts/improvement-scan.py sources --claims claims.json
python3 scripts/improvement-scan.py sources --emit-candidates cands.json [--subject <id>]...
python3 scripts/improvement-scan.py sources --describe descriptions.json
python3 scripts/improvement-scan.py sources --dossiers dossiers.json
```

Common flags: `--sources <toml>` (default `scripts/external-sources.toml`), `--state-dir <dir>`
(else `IMPROVEMENT_SCAN_SOURCES_STATE`, else `~/.local/state/improvement-scan/sources`), `--store`,
`--max-items N` (lowers, never raises, the file's bound). Exactly one mode flag per call. With
`enabled = false` every mode prints `disabled` and exits 0 without a network call. Isolate
`--state-dir` and `--store` together: phase B upserts the whole claim cache as `external-idea`
rows, so an isolated (smaller) cache against the default store drops the real rows it lacks. `report`
takes the same flags and prints a stderr note when it cannot read the sources file.

The producer reads the user's curated list weekly and picks up only entries it has not judged.
The file is the user's: adding or enabling a source is the user's act, and no mode ever writes it.
`[meta]` carries `armed`, `review_after_weeks`, `enabled`, `max_items_per_run`, `queue_cap` and
`max_external_calls_per_run`; each `[[source]]` has `id`, `name`, `url`, `kind`
(`rss`/`atom`/`telegram`; `html` may be listed but not enabled), `enabled` and a `reason`.
A Telegram source is read from its public `t.me/s/` preview only.

**Phase A (`--emit-items`).** Fetch each enabled source (a failing source is reported as `error`
with its reason and does not stop the others), enqueue unseen entries in a bounded FIFO queue
(overflow drops the oldest and prints the count), take up to `max_items_per_run` round-robin
across sources, and write the items, the open difficulties (`ref` = a telemetry store key or a
backlog `source_ref`) and `rejoin` entries — cached claims facing difficulties that appeared
after they were judged. Nothing is marked seen yet.

**Phase B (`--claims`).** The model's file is validated whole before anything is written; a bad
file exits 2 and leaves state untouched. Every emitted entry needs exactly one disposition:
`{entry_id, skip}` or a full claim (`title`, `difficulty_removed`, `mechanism`, `evidence_level`
in `measured`/`anecdote`/`opinion`, `evidence_basis`, `addresses`, `cited_sources`,
`candidate_sources`). A rejoin entry accepts `{entry_id, addresses}`. Accepted entries are marked
seen, dequeued, cached, and the whole claim cache is upserted into the store as advisory rows of
kind `external-idea` (never part of the difficulty cost bands; the due-hook counts them like any
open advisory row).

**Report lanes.** `report` appends, always, three headings (each `(none)` when empty):
`External ideas addressing our difficulties` — claims whose `addresses` exactly match an open
difficulty ref, ranked measured > anecdote > opinion, then by the matched difficulty's rank, then
first seen; `External ideas with no matching difficulty - is there one?` — the rest, unranked, by
first seen; and `Candidate sources (not added)` with a `### Listed sources with a dossier`
subsection. The join is exact-match only, never a text similarity. An issue or commit that acts on
an idea cites its printed store key. JSON output carries the same lanes under `external_ideas`.

**Dossier.** `--emit-candidates` lists candidate feeds cited by cached claims (dedupe, listed
sources excluded, http(s) only) and, with `--subject`, listed sources; the model answers with
1–6 `statements` per subject, each `{field, text, url}` where `field` is one of the approved
format's descriptive fields (`author_or_publisher`, `affiliation`, `notable_works`, `topic_fit`;
`notable_works` may repeat) — a statement without an http(s) URL or a valid field exits 2 and
writes nothing. The model's statements form the `descriptive` signal, which names the fields no
statement covers as `missing`; code adds the others, each
with status `ok`, `error` or `n/a`: `feed` (alive, entries in the last six months), `local_refs`
(how many cached entries cite the domain), `hn`, `github` and `openalex` (external — bounded by
`max_external_calls_per_run` and 20 OpenAlex calls per run; a call past the bound is an `error`
with note `call bound`; shared hosts are `n/a`) and `evidence_profile` (measured share of the
source's cached claims). A signal that fails is that signal's `error`; there is no composite
score. A row reads `- <subject> | <signal>: <status> [value] | ...` followed by the
statements as `  - [field] text (url)`.

### Refutation condition

The producer is on trial for `review_after_weeks` (8) from `armed`. Once that date passes, phase
A prints a `REVIEW-DUE` line with the runs and cached-claim counts; the reviewer asks whether any
external idea in the matched lane was acted on through an issue or commit citing its store key.
If none was, the producer is refuted: set `enabled = false` (or revise it) rather than letting it
run on. A second refutation: if claim extraction needs more page context than the
`max_items_per_run` bound lets the skill-running model read, an in-script extractor is warranted
instead of more model passes.

## Flags common to all subcommands

- `--store <path>` — the durable findings store (`self_diagnose_store.py`); defaults to
  `CLAUDE_SELF_DIAGNOSE_STORE` or `~/.local/state/claude-self-diagnose-findings.jsonl`.
- `--dry-run` (top-level, before the subcommand) — run the subcommand's logic without writing to
  the store or advancing any cursor.

## The due-hook

The improvement-scan check of `scripts/hook-session-due.py` (SessionStart, throttled weekly) never invokes this CLI. It
only counts already-stored open findings and, if any are open, prints a reminder to invoke the
`improvement-scan` skill — running the producers themselves remains a live session's job.
