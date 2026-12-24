---
name: a-replan-strengthened-verify-leg-is-executed-before-its-stage-closes
guidance: "Run the strengthened check on the intended revision before closing the affected stage. First discovering a broken command at final verification is too late."
description: A verify_command strengthened by a replan joins the order's acceptance at approval — execute the strengthened form before the changed stage closes (probe-run from a worktree at the latest trunk), never first at verify-final.
type: reference
created: 2026-12-04
last_modified: 2026-12-24
last_verified: 2026-12-05
---

## Difficulty

A replan that strengthens a frozen verify leg — disk-guard-remainder stage 3's suite command gaining the `env CLAUDE_CONFIG_DIR=<iso> CLAUDE_AGENT_HOME=<iso>` isolation wrapper in plan v4 — left the strengthened command unexecuted until `verify-final`. Its first execution then happened *after* the repair stage had verified and landed a different, ambient form of the same suite, so a latent defect inside the strengthened check itself (a test reading the ambient agent home in-process, invisible to every ambient run) surfaced only **after** the landing — forcing an extra repair stage and a second landing (stage 7 of that plan).

## Guidance

Treat a strengthened verify_command as part of the order's acceptance from the replan's approval on. Any replan that strengthens a frozen verify leg must execute the strengthened form — a probe-run from a worktree at the latest trunk — **before the stage it changes closes**, or fold the strengthened command into the closing stage's own verify. Ambient green never covers the strengthened form: a latent defect in the check reads as wrapped-red-at-both-tips + ambient-green-at-both — the *check* is broken, not the delivery — and every stage that lands under the unexecuted strengthened leg is landing without the proof the approved plan carries.

## See also

- [agent_home() env overrides defeat a HOME-only patch in tests](agent-home-env-overrides-defeat-home-patch-in-tests.md) — the fixture-family isolation defect this leg exposed twice (stages 6 and 7).
- [Landing discipline](landing-discipline.md) — land before `verify-final`, ask after.
- [Verify the right axis, report honestly](verify-right-axis-report-honestly.md) — ambient execution is a different axis from the strengthened one.