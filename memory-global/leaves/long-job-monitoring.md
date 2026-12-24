---
name: long-job-monitoring
description: "Monitor a long running job to completion. Use the client's wait mechanism, report meaningful changes and verify the terminal result."
review_sources: [CLAUDE.md, scripts/wait-for-pid.sh]
type: feedback
created: 2026-06-22
last_modified: 2026-12-24
last_verified: 2026-10-23
---

# Monitor a long-running job or external workflow

## Current guidance

1. At launch, capture the run ID or process handle and the location of its output. Share the run link when available and safe. Define which terminal status and artifact will establish success.
2. Prefer a supported blocking wait or completion notification. Use the project's waiter when provided. Verify that a wakeup mechanism exists and applies to this mode before relying on it. Keep the turn active while monitoring is required.
3. For jobs that must outlive the session, use a durable watcher only when authorized and supported. Record how its result will reach the user and how it will stop. A detached process alone cannot resume a conversation.
4. Report meaningful transitions, actionable failures and unexpected delays. On completion, inspect the exit code or authoritative job status and the evidence for the actual result. Stop only watchers you own, after verifying their identity.
5. For a review or CI run, distinguish checks, outstanding comments, approval and integration. Recheck the target revision. Follow [[landing-discipline]] for any authorized changes or publication. Ownership alone grants no general bypass of review or CI.

## Local process checks

An empty log can mean buffering. Before restarting, check the original process, children and output location. A broad name match can include the watcher itself. Prefer the launcher's wait handle. Where only a PID is available, capture it at launch and check its identity. This example runs in the Core repository.

```bash
bash scripts/wait-for-pid.sh "$JOB" --expect-substring "agentctl dispatch"
```

This helper checks for a live process with the expected command line. Status 2 means the command did not match. A return of 0 only means the PID stopped responding to the liveness check. Read the job's own result separately.

## Historical incidents

These cases explain the failure modes. Client-specific wakeups and posting procedures depend on the current environment and approvals.

- 2026-06-22, a past live-E2E session (an orchestration-platform meta-WI, ~long run). After launching it I told the user I'd stop polling to save cost and asked them to ping me at the val stage. The user had to ask "так ты следишь за своим запуском?" and then objected to having to push me to monitor. Fix: the detached watcher + self-scheduled wakeup recipe above made the default; `CLAUDE.md` § Long-running jobs strengthened to forbid offloading cadence.
- 2026-07-29, a code review I authored. I opened the review request and moved on to the next stage without monitoring it; a style (formatter) CI check failed and sat red until the user said *"В ревью тесты упали"* and asked that I drive reviews I create to mergeable myself. The norm already lived in § Generalization below (items 3–4) but was unreachable at "review opened" — its trigger read as "hours/days jobs", and [[review-accompanies-code]] (the leaf recalled when opening a review) ended at "open" without handing off here. Fix: this leaf's `description` now names an open review as a monitored process, and [[review-accompanies-code]] links here for the mechanism.
- 2026-08-06, a 12-stage instruction-engine plan. I launched each stage's `developer` via `agentctl dispatch` with `nohup … & disown`, then ended the turn with a status report five minutes in. The user asked *"и почему ты снова остановился?"*, and then *"Мы же на ноутбуке работаем, зачем нам nohup? А почему я не вижу спавна среди запущенных shell-процессов под строкой ввода?"* — two independent costs of the same detach: no completion callback for me, no visible handle for them. The norm was NOT wrong (step 1 already reserves detaching for cross-session survival); it was **unreachable** twice over — its trigger read as "hours/days external jobs", so a tens-of-minutes specialist spawn did not match, and its recorded cost of detaching was only the orphan leak, never the invisibility. The detach itself was a workaround for a background task that had died with zero output twice — a difficulty worked around rather than declared. Fix: the three edits above (trigger widened to spawned specialists, invisibility recorded as a first-class cost of `disown`, and ending-the-turn-over-a-live-job named as its own anti-pattern).

- 2026-09-28, a code review I authored on an internal project's review platform, open across several days. The leaf's own trigger already named "an open code review you authored" as governed (from the 2026-07-29 fix), but I never actually **armed** a poller/waiter for this specific PR — I only re-checked `comment list` when the user explicitly asked, once. Between checks (2026-09-25 → 2026-09-28) the reviewer left 3 new `[major]`/`open` findings, including a genuine correctness bug, that sat unaddressed for up to 3 days until the user asked *"Там комментарии написали в ревью, почему ты не следишь?"*. Root cause: the description names the *class* of process to monitor, but nothing forces the mechanism to actually be launched — and even if it is launched once at "PR opened", a session gap (compaction, new session, days of user-side silence) lets it die with the process and never get re-armed on the next turn that still owns the PR. Fix: § Generalization step 3's poller-arming is not a one-time action tied to "review opened" — **re-verify it is still running (or re-arm it) at the start of any turn that touches a PR you still own**, not only at the PR's creation. Applies to `agentctl status`-adjacent self-location too: re-checking whether external state moved since last observed is part of not trusting a stale session snapshot ([[doubt-own-snapshot]]).
- 2026-11-03, stacked PRs on an internal review platform: no watcher armed at PR creation although the rule above existed, and trunk drift was not in the marker set at all. Fix: § Generalization step 3 now names `TRUNK_DRIFT`.
