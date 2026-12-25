# Coordination constants

Keys and values for the coordination machinery; edit values here, refer to them by key. Full meaning and basis of each key: `docs/operations/config-rationale.md`.

| Key | Value | Meaning |
|---|---|---|
| `max-recursion-depth` | `5` | Hard cap on `AGENT_RECURSION_DEPTH`; a spawn above it is forbidden, escalate to the user. |
| `loop-sensitivity-depth` | `2` | From this depth a spawned level checks for re-framing of an ancestor's task and returns `LOOP_DETECTED:`. |
| `budget-small-usd` | `1.00` | Expected-size telemetry label for small specialist work; not a kill-cap. |
| `budget-medium-usd` | `3.00` | Expected-size telemetry label for typical specialist work (default tier); not a kill-cap. |
| `budget-large-usd` | `8.00` | Expected-size telemetry label for cross-cutting work; fallback for `spawn-runaway-ceiling-usd`. |
| `spawn-runaway-ceiling-usd` | `40.0` | Single `--max-budget-usd` passed to every spawn; kills a runaway spawn only. |
| `small-change-max-lines` | `200` | Hand-written production-line bound of the small-change (inline) class; basis in `docs/operations/inline-size-calibration.json`. |
| `substantive-wall-clock-min` | `30` | Expected minutes from which a task is substantive. |
| `rediscovery-threshold-min` | `5` | Rediscovery minutes a future task must save for a resolved task to earn an experience leaf. |
| `claude-md-max-lines` | `400` | Line ceiling on `CLAUDE.md`; extract a section to a leaf above it. |
| `claude-md-max-chars` | `39500` | Character ceiling on `CLAUDE.md` (UTF-16 code units, the harness's own unit). |
| `readme-max-lines` | `140` | Line ceiling on README.md; deeper material lives under docs/. |
| `cursor-mirror-max-lines` | `220` | Line ceiling on `cursor/rules/claude-code-sync.mdc`. |
| `skill-md-max-lines` | `200` | Line ceiling on any SKILL.md; detail goes to policy.md or a leaf. |
| `policy-md-max-lines` | `400` | Line ceiling on any skill policy.md. |
| `core-difficulty-mass-threshold` | `8` | Severity mass at which a Core-difficulty cluster is flagged for a batched Core change. |
| `difficulty-channel` | `github` | Channel for filing Core difficulties from non-author machines; auto-detected per machine. |
| `advisor-mode` | `substantive` | When the agentctl advisory judge activates: `off` or `substantive`; `AGENTCTL_ADVISOR` overrides. |
| `child-contour-linking` | `on` | Kill switch linking a spawned specialist into its own engine contour; `AGENTCTL_CHILD_LINKING` overrides. |
| `task-title` | `on` | Use `classify --title` for the owning tmux pane and repair placeholder Claude titles on resume or prompt. `AGENTCTL_TASK_TITLE` overrides. |
| `child-noanswer-recovery` | `on` | Kill switch for recovering a spawned child that returned no marker (usage limit → retry; else one resume asking for the marker); `AGENTCTL_CHILD_NOANSWER_RECOVERY` overrides. |
| `conditions-securing` | `on` | Kill switch requiring each substantive stage's `conditions` line to end with a securing mark (probe / probe-revised / means / risk); decided once per session; `AGENTCTL_CONDITIONS_SECURING` overrides. |
| `principle-promotion-threshold` | `3` | Context-block count at which promote-scan flags an experience cluster for a regularity leaf. |
| `skill-description-max-chars` | `850` | Character ceiling on a SKILL.md frontmatter `description:`. |
| `always-loaded-surface-advisory-chars` | `80000` | Advisory-only ceiling on the aggregate always-loaded surface; never fails. |
| `memory-index-max-bytes` | `24000` | UTF-8 bytes cap on `memory-global/MEMORY.md` (harness truncates at 25000); see memory-index-max-bytes-derivation.md. |
| `phase3-due-sessions-floor` | `30` | Minimum scanned sessions before a Phase-3 firing verdict counts as evidence. |
| `phase3-due-data-window-days` | `14` | Minimum days since the Phase-3 baseline stamp before its verdict is trusted. |
| `effort-divergence-multiple` | `5.0` | Ratio of a segment's actual to its own budget at which, beside the floor, its spend or wall-clock scale fires; planning and each stage are judged separately. |
| `effort-stage-minutes-small` | `10` | Expected active minutes of a small-tier stage; also prices in-thread stages. |
| `effort-stage-minutes-medium` | `25` | Expected active minutes of a medium-tier stage. |
| `effort-stage-minutes-large` | `60` | Expected active minutes of a large-tier stage. |
| `effort-fire-floor-usd` | `8.00` | Dollars a segment's actual must exceed its budget by, beside the multiple, before its spend scale fires. |
| `effort-fire-floor-minutes` | `60` | Active minutes a segment's actual must exceed its budget by, beside the multiple, before its wall-clock scale fires. |
| `effort-replan-absolute` | `5` | Replan count (and pre-approval review rounds) at which the effort trigger fires or the round release opens. |
| `effort-replan-backstop` | `6` | Replans since the user's last decision after which the agent may no longer acknowledge an effort fire itself. |
| `review-round-backstop` | `6` | Review rounds since the user's last decision after which the agent may no longer record a review override. |
| `effort-absolute-interactions` | `43` | User-interaction count recorded (record-only, never gating) as an effort crossing. |
| `review-pairwise-min-edges` | `2` | Reliance edges below which a multi-stage plan gets one whole-plan review instead of pairwise review. |
| `review-parallel-max` | `6` | Cap on concurrent pair-reviewer spawns within one topological-review level. |
| `verify-final-parallel-max` | `2` | Cap on checks `verify-final` runs at once (1 = serial); also bounded by the free-CPU worker budget. |
| `review-cycle-acts` | `20` | Counted review acts in one pre-approval cycle at which PLAN_READY routes into DIAGNOSING. |
| `review-cycle-active-minutes` | `77` | Active minutes in one pre-approval review cycle at which PLAN_READY routes into DIAGNOSING (only while a migrated window arming is open); also fixes the planning fallback's wall-clock fire point. |
| `review-stage-nonpass-streak` | `3` | Consecutive non-passing stage-scoped reviews of one stage at which PLAN_READY routes into DIAGNOSING. |
| `root-bash-call-max-min` | `2` | Longest foreground Bash call the root makes; longer ones run with `run_in_background`. |
| `root-silent-max-min` | `25` | Longest stretch the root stays silent to the user while specialists are in flight. |
| `fanout-cap-extra-tasks` | `512` | Extra threads/processes a fan-out trial under `scripts/cap-run.sh` may add to the user's task count. |
| `fanout-cap-timeout-s` | `3600` | Wall-clock limit in seconds for one capped fan-out trial. |
| `suite-gate-timeout-s` | `7200` | Wall-clock limit in seconds for one full-suite run of the pre-land suite gate (the candidate's, or the tip baseline's), counted from when its worker slots are held. |
| `suite-gate-keep-max-mb` | `2048` | Size in MB the suite gate's kept store (baselines, failing runs' evidence, registered stores) is trimmed to after each run, least recently used first. |
| `suite-gate-catalogue-max-age-h` | `24` | Hours a stored mutation-catalogue pass may be reused by the suite gate; an older pass runs again, and the retention sweep drops it first. |
| `suite-gate-failure-evidence-runs` | `3` | Newest failing gate runs whose evidence (log, JUnit XML, failure list, core tree) is evicted last, oldest first, and only when nothing else is left and the store still exceeds `suite-gate-keep-max-mb`. |
| `test-slots-total` | `auto` | Shared pytest-xdist worker slots. `auto` uses two thirds of available CPUs after accounting for sustained CPU steal, rounded down with a minimum of one. A positive integer fixes the budget up to the available CPUs. |
| `test-slots-per-run` | `auto` | Worker slots per run, including explicit `-n`. `auto` starts at one third of available CPUs, rounded down with a minimum of one. Automatic runs can receive fewer workers under contention. A positive integer overrides the fraction up to the shared limit. |
| `test-slots-dir` | `/tmp/core-test-slots-<uid>` | Fixed per-user directory of the slot lock files; never derived from HOME or TMPDIR. |
| `test-slots-max-wait-s` | `14400` | Longest a parallel test run waits in the slot queue; past it the run fails to start (the suite gate: UNAVAILABLE) naming the holders. |
| `memory-leaf-max-bytes` | `74000` | Byte size above which `self-diagnose.py` flags a difficulty/v1 leaf `oversized-leaf`. |
| `memory-leaf-max-contexts-multiple` | `27` | Multiple of `principle-promotion-threshold` in `### ` contexts above which the same flag fires. |
| `plan-stage-max-chars` | `70000` | Largest rendered size of one plan node; over it blocks `submit-plan` and topological review. |
| `plan-field-inline-max-chars` | `3000` | Longest prose field a plan prints inline; longer ones are externalized (advisory). |
| `review-history-inline-max-chars` | `20000` | Longest re-review history a review prompt prints inline; longer, it prints an index and the history sits in view files. |
| `reaper-pressure-free-percent` | `10` | Fallback free-space percentage for `--on-pressure` on machines without `pressure-free-gib` in `reaper/opt-in.toml`. |
| `given-regularity-max-age-days` | `180` | Age in days of a given regularity's `last_verified` beyond which the grounding judge reports `unverified_given`. |
| `resource-grant-hook` | `on` | Kill switch for the resource-grant PreToolUse hook in a linked child; `AGENTCTL_RESOURCE_HOOK` overrides. |
| `resource-grant-hook-timeout-s` | `20` | Seconds the harness gives the resource-grant PreToolUse hook before it kills it and falls through. |
| `resource-grant-judge-timeout-s` | `15` | Seconds the opaque-code judge may run; at most `resource-grant-hook-timeout-s` minus 5. |
| `resource-estimate-drift-repeat` | `2` | Distinct tasks in which one executor kind's resource request must under-estimate before self-diagnosis proposes an edit to that kind's skill. |
| `time-profile-half-life-days` | `7` | Half-life in days of the session age weight in `agent-report.py time-profile`; a session this old counts half as much as one that just ended. |
| `telemetry-prune-retention-days` | `70` | Age in days beyond which `telemetry.py prune` deletes the telemetry record's rows of every kind the per-kind map does not list; per-task aggregate rows are never pruned. |
| `telemetry-prune-kind-days` | `gate=14, decision=14` | Per-kind retention overrides of `telemetry.py prune`, `kind=days, kind=days`; a kind absent from this row keeps `telemetry-prune-retention-days` and is reported as unmapped in the prune result. |
| `telemetry-abandon-window-days` | `7` | Days of silence after which an unresolved task counts as ended in `improvement-scan.py substrate`, so a difficulty it left open weighs as never closed. |
| `substrate-mass-threshold` | `28` | Difficulty mass per functional place at or above which `improvement-scan.py substrate` reports the place as a substrate-adequacy finding. |

Per-machine values live uncommitted beside this file (`agent-identity.local`, `term-rulesets/*.toml`); see `docs/operations/config-rationale.md` and `docs/operations/org-portability.md`.
