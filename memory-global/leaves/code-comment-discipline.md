---
name: code-comment-discipline
guidance: "Explain non-obvious reasons and constraints in code comments. Keep temporary review history and ticket details out of enduring explanations."
description: Default no comments; comment only when the *why* is non-obvious. Build / config files are not exceptions — never annotate an import / PEERDIR / dependency line with "what this does". Plan stages, rounds and ticket keys are the task's history, never the code's vocabulary.
type: feedback
created: 2026-05-27
last_modified: 2026-12-24
last_verified: 2026-12-21
---

# Code comment discipline

Default to writing **no** comments. Add one only when the *why* would be invisible to a future reader from the names alone: a workaround for a specific bug, an ordering constraint, a pinned-version rationale, a hidden invariant. If removing the comment would not confuse a future reader, do not write it.

**Why:** PR review feedback on a past ticket (2026-05-26): "Many of the comments in this review look redundant. Your instructions should say to prefer expressive code over comments." A series of commits on that branch had landed comments like `# OAuth tokens via the secrets client — canonical VCS client` above a secrets-client import, `# Tracker client used by tracker_fetch.py` above a tracker-client import, `# Standard deps` above a dependency block, `# Prompts and model presets live alongside the code as plain files` above `RESOURCE_FILES`. Each reads the identifier and writes it back as prose — pure noise that ages worse than the code (the comment claims a relationship that may not survive the next refactor).

**Second occurrence (2026-08-31, a monorepo ticket):** five comments in ~150 lines of new test code, and this time not one of them restated an identifier — each carried a real, non-obvious *why* (a library not installable outside the internal environment, an environment variable that would swap the records under the assertions, a constant written out by hand rather than read off the code under test). The rule above passed them all, because it filters comments by **type** and a type filter admits an unbounded number of true *whys*. The customer's verdict supplied the missing half: "комментарии — это тоже код, который нужно поддерживать; код должен быть самодокументируем" — a comment is the last place to record a *why*, after the name and the commit message. Hence the exhaustion clause that now opens the list below. Part of the bloat came from a code-reviewer round that asked for rationale and got comments; the reviewer's charter now names how such a finding is discharged.

**Third occurrence (2026-12-21, a measurement ticket's stage 16):** plan-provenance in product code, a distinct species of "this change" context. A spawned developer (a) commented a pinned model constant with the plan's probe figures and the user's decision date ("the user's model choice of 2026-12-17 (stage-42 probe: ~$0.75/case…)"), (b) named a test `test_arm_bodies_carry_the_stage6_contract` after a plan stage, (c) added `assert CONST == "<CONST's own literal>"` — a change-detector pinning a plan decision, not a behavior test — and (d) the module docstring cited plan stages ("launch stages 4 and 6 of the plan proved"); it survived two merged PRs before the user caught it: «нужно, чтобы было понятно, какую задачу решает тот или иной код, и в идеале — это должно быть понятно без комментариев». The plan is the task's history, never the code's vocabulary; a test asserts behavior, never a constant against its own literal. Recorded in `skills/specializations/developer/SKILL.md` § While developing (2026-12-21).

**How to apply:**

- *Exhaust the code before writing the comment.* A true, non-obvious *why* is not by itself a licence for a comment — first try to make the code carry it: rename the identifier so the constraint lives in the name (`_load_unpatched_broker_config`, not a comment saying the patch path is cleared), extract a named constant or helper, name the test after the property it pins, or write the assertion so it states the property. Only when no name can hold the *why* does it become a comment. And a *why* about **this change** rather than about **this code** ("written out by hand rather than read off the constant, so that editing the constant breaks this test") belongs in the commit message or PR description, not in the file.
- *Build / config files* (`ya.make`, `a.yaml`, `Dockerfile`, `Makefile`, `pyproject.toml`, `setup.py`) **are not exceptions**. An `import` / `PEERDIR` / dependency / `RESOURCE_FILES` entry is its own documentation. Annotate only when the entry is genuinely surprising: a non-default flag, a workaround for an upstream bug, an ordering constraint imposed by the toolchain, a pinned version that exists for a specific compatibility reason.
- *Python / source files* — same rule. Do not introduce comments above class blocks or function bodies that restate the name. Module-level docstrings are fine when the module does something non-trivial; one-line restatements of the class/function name are not.
- *Comments to delete on sight:*
  - `# Standard <X> deps` / `# Core <Y> deps` headers above dependency blocks — the section's grouping is visible from the entries themselves.
  - `# <Library> for <feature>` above a single import where the library name already names the feature (e.g. `import requests` does not need `# HTTP client for the Tracker API`).
  - `# Used by <other_module>.py` — a cross-reference that turns stale the moment either side moves.
  - `# Added for <ticket-id> / <feature>` — historical context, belongs in the commit message.
- *Refactors / PR review* — when you encounter an excessive comment, prefer to **delete** it over rewriting it. A shorter file with no comment beats a tidier comment that still restates the name.
- *Commit messages and PR descriptions* are the right place for "added for ticket X", "this replaces module Y", "we picked library Z because of ...". That context lives in VCS history, not in code.

Linked instructions:

- `skills/specializations/developer/SKILL.md` § While developing — short rule (default no-comments) with concrete antipatterns; this is the form spawned developer agents see.

Related leaves: [[reasoning-and-task-solving]] — "understand before acting" (less code → less commentary).
