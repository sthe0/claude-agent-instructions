---
name: 2026-12-14-land-branch-supervised-landing
guidance: "For an authorized landing, verify the branch and gates the supervisor watches. Check its terminal result and actual delivery before reporting completion."
description: Landing an approved branch through the pre-land gates demanded the agent's continuous attention (poll the suite gate, retry on red, push, pull canon, delete the branch) and the loop stalled or died with the session; land-branch.py --supervise moves the whole loop into a detached supervisor the agent only polls — command recipe, state/log files, FF-only absorb precondition, branch deletion as part of landing.
type: reference
schema: difficulty/v1
generality: 0
generalized_into: []
resolution_confirmed_by_user: "user-confirmed resolution ask of task land-supervise-flag, quality 4 (ledger ~/.local/log/claude-task-quality.jsonl, 2026-12-14); the literal ask quote is pre-compaction, the ledger row is the surviving record"
refs: [landing-discipline, ssh-stale-forwarded-agent-sock-hang]
created: 2026-12-14
last_modified: 2026-12-24
last_verified: 2026-12-14
---

# Supervised branch landing via land-branch.py --supervise

## Difficulty
Landing an approved branch needed continuous agent attention across turns: watch the suite gate, retry on refusal, push, pull canon, delete the branch. Whenever the session was busy or died mid-loop the landing stalled with invisible state, and a stale forwarded ssh-agent socket silently hung git auth mid-push.

## Order & criterion
Land the approved --supervise feature (5becac7e) on origin/main: re-pin scripts/script_effects.toml for the edited land-branch.py, extend the land_branch resolver grammar with the three new flags, pass the suite gate, land via the detached supervisor, pull canon.

**Acceptance check:** Branch landed on origin/main with the feature live, the supervisor state file reports LANDED, canon pulled to the landed head, local branch deleted by the supervisor.

## Contexts

### 2026-12-14 — initial
- Where it arose: 2026-12-14: the feature's own landing (task land-supervise-flag, SMALL_CHANGE, quality 4). 2026-12-18: three uses in telemetry-store-bloat-fix — the telemetry branch 6413709f and the negctl leaf b10d3e83 (each first-attempt, attempt 1 exit 0), plus the earlier tech-writer branch 9841fcd2 landing the same session verified.
- Working plan: env -u SSH_AUTH_SOCK python3 scripts/land-branch.py --supervise --branch <br> --remote-only [--keep-branch] --supervise-attempts 8, backgrounded; state /tmp/land-<branch>.state, log /tmp/land-<branch>.log; wait via bash scripts/wait-for-pid.sh <pid> backgrounded plus self-scheduled wakeups. land-branch.py is fast-forward-only: absorb-merge origin/main into the branch BEFORE starting. Branch deletion is part of landing, no separate ask; worktree-held branches stay on the daily-ask path. The smoke gate self-exempts memory/exempt paths; the suite gate always runs and reuses fresh baselines. env -u SSH_AUTH_SOCK is mandatory: a stale forwarded agent socket silently hangs git auth.

## Cost
land-supervise-flag: SMALL_CHANGE, spend $0 (IN_THREAD), wall-clock 1806 min of a 25.4-min budget, quality 4 user-confirmed, ledger 2026-12-14. The three telemetry uses each landed on attempt 1.

## Self-critique of the agent system
The leaf survived as a debt only because the checkpoint carried it: record-experience.py new was blocked on 2026-12-15 by a preflight worktree-route refusal (canon ahead-4 of a foreign live session) and the tool has no defer state, so the pending write lived in checkpoint prose until the canon synced. The checkpoint mechanism worked; no instruction change proposed.
