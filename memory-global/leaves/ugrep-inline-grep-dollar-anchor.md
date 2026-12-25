---
name: ugrep-inline-grep-dollar-anchor
guidance: "When a literal shell search fails, check the actual grep implementation, quoting and pattern mode. Use fixed-string matching for a literal."
description: In the interactive agent Bash tool `grep` is a shell function exec-ing ugrep, where a mid-pattern `$` is a BRE anchor — a literal pattern like `'--extra-tasks "$extra"'` silently matches nothing; script files run the real GNU grep where it matches. Produce check evidence by re-running the check's own legs from a script file, never by retyping them inline.
type: reference
created: 2026-11-30
last_modified: 2026-12-24
last_verified: 2026-11-30
---

# Inline grep is ugrep in the agent shell; mid-pattern `$` is an anchor there

*Difficulty removed: an evidence artifact for a stage check was produced by retyping the check's `grep` legs inline; the log silently showed an empty leg for a pattern that provably exists in the file, so the evidence looked like the check's own leg had failed — while the check itself, run from a script, passed on the same bytes.*

## What happens

The interactive Bash tool of the agent session wraps `grep` in a shell function: `exec -a ugrep … -G --ignore-files --hidden -I --encoding=UTF-8 --exclude-dir=.git …` (ugrep 7.8.4 on this machine).

- In ugrep's default **BRE** mode, a `$` that is not at pattern end is an **anchor**, so a pattern containing a literal double-quoted dollar — e.g. `'--extra-tasks "$extra"'` — matches nothing even though the text exists. No error: the empty result reads as "leg failed".
- `-F` (fixed-string) matches the same text fine; real GNU grep (BRE) treats a mid-pattern `$` as a literal and matches too.
- Script files (`.sh` run via `bash <file>`) execute in non-interactive bash **without** the function → real GNU grep → the same pattern matches. So the check's own legs and an inline "reproduction" of them run under *different matchers*.

## Detection

- `type grep` → "grep is a function" in the interactive tool; in a script file it is `/usr/bin/grep`.
- `set -x` xtrace shows the `exec -a ugrep` line when the function fires.
- Quick probe: run the same grep inline and from a script file; if only one matches, you are in this trap.

## How to apply

When producing an evidence artifact that reproduces a check's grep legs, **re-run the legs from a script file** (the same matcher the check uses), never retype them inline. If a literal pattern containing `$` must run inline, use `-F` or confirm `type grep` first.

Seen 2026-11-30, stage-7 evidence of core-gate-machine-independent; root-caused via byte dump (`cat -A`), `-F` vs BRE, a script-vs-inline probe, and xtrace.
