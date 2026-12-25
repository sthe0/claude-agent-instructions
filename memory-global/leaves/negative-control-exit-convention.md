---
name: negative-control-exit-convention
guidance: "A negative control must exercise the intended failure. Preserve the checker's exit status and distinguish a failed launch from a detected defect."
description: An agentctl negative control discriminates iff its exit code differs from the stage's expected_exit — a wrapper must propagate the checker's red exit (pytest 1), never translate "tests fell on the known-bad input" into exit 0; exit {126,127} means the control never ran (refused)
type: feedback
created: 2026-12-01
last_modified: 2026-12-24
last_verified: 2026-12-01
---

# The negative control's exit code IS its verdict — propagate the red, never translate it

## Difficulty

At `record-result`, after a stage's verify goes green, the engine runs the stage's `negative_control` and reads ONE bit from it: its exit code. A wrapper script that runs the checker against the known-bad input, sees it correctly go red, prints "NEGCTL OK" and exits 0 has inverted the contract: exit 0 == the stage's `expected_exit` == "did not discriminate", so the engine routes the session to DIAGNOSING with `control_not_discriminating` — on a stage whose checker is perfectly healthy. Observed 2026-12-01: six wrapper scripts (`parallel-checks/s1..s6-negctl.sh`) shared the same one-line inversion; stage 1's green verify (5 passed) plus a correctly-red control (5 failed on the pristine copy) still cost a full `declare → investigate → critique → normalize → replan` cycle.

## Contract (read from the engine, not assumed)

- `cli_common.py::_run_check` returns `matched = (returncode == expected_exit)`; at `cli_results.py:501-528` `neg_matched` → `failure_kind = control_not_discriminating` → DIAGNOSING.
- **exit ≠ expected_exit (typically 0)** → the control discriminates → the stage may pass.
- **exit == expected_exit** → did not discriminate → DIAGNOSING.
- **exit ∈ NEGATIVE_CONTROL_REFUSED_EXIT_CODES = {126,127}** (`checkrun.py:102`) → the control itself never ran (typo, missing binary, broken setup) — refused without spending a verdict; never cache.

## Guidance

- A `negative_control` wrapper must let the checker's own red exit become the wrapper's exit. "OK" prose belongs in stdout messages, never in the exit code. The intuition to invert: on the known-bad input, GREEN is the failure.
- Correct wrapper shape over a pytest checker: rc 0 (checker green on known-bad — non-discriminating) → exit 0; rc 1 (checker red — discriminates) → exit 1; rc ≥ 2 (the control run itself broke — collection error, bad cd) → exit 127, so the engine refuses instead of misreading it.
- `ROOT.md` already prescribes the purest form — "the literal Bash invocation that exercises the checker on a known-bad input" — which passes the exit code through by construction; every wrapper layer added on top is one more chance to translate the verdict away.
- The engine's README §record-result ("negative control") states the exit semantics explicitly — ground the wrapper's exit convention in it at authoring time, before the first `record-result` pays for the discovery.

## See also

- [[plan-control-criterion-hygiene]] — sibling class: norm 7 covers a check *script* that is broken (never runs cleanly); this leaf covers a script that runs cleanly but *encodes its verdict inverted* — a defect no dry-run of the script mechanics catches, because the mechanics are fine.
- [[universal-negative-control-via-mutation-catalogue]] — what a negative control should assert; this leaf is only about how its verdict must be encoded in the exit code.
