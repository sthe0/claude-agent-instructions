---
name: agent-home-env-overrides-defeat-home-patch-in-tests
guidance: "When testing configuration lookup, isolate the client and agent roots too. CLAUDE_CONFIG_DIR or CLAUDE_AGENT_HOME can override a temporary HOME."
description: A test fixture that patches only HOME does not isolate configuration resolved through config_root.agent_home() — CLAUDE_CONFIG_DIR and CLAUDE_AGENT_HOME (exported by every agent launcher) outrank HOME, so the test silently reads the live machine opt-in/overrides; pin both env vars in the fixture.
type: reference
created: 2026-12-04
last_modified: 2026-12-24
last_verified: 2026-12-05
---

# agent_home() env overrides defeat a HOME-only patch in tests

`scripts/lib/config_root.py::agent_home()` resolves the agent home by env override first — CLAUDE_CONFIG_DIR, then CLAUDE_AGENT_HOME — and only then falls back to the on-disk default roots (the installed agent home if present, else the legacy personal root). Every agent launcher exports the first two, pointing at the live agent home. A test fixture that isolates the world by patching only `HOME` therefore isolates nothing for config read through this seam: the module still resolves the real machine agent home and reads the machine's live reaper opt-in and overrides.

Symptom seen (2026-12-04, disk-guard-remainder): `test_unlanded_branch_worktree_is_kept_with_the_commit_count` expected the off-state reason `"unlanded 2"` and failed at final re-verification with `"unlanded 2, idle 0.0d under the 60d floor"` — the plan's own stage 5 had armed the machine opt-in in between, and the base `repo` fixture's HOME patch never guarded the env-override path. The suite's own `unlanded_repo` fixture (redirects the agent home) and `test_opt_in_absent` (patches `CLAUDE_CONFIG_DIR` itself) show the correct pattern.

Sibling case (2026-12-05, same task, stage 7): `scripts/tests/test_plan_convert.py` read the ambient agent home in-process — its world fixture seeded SKILL.md fixtures and inherited the machine opt-in armed by stage 5, with no env pin in the test process. The fix pins the env overrides in-process in the world fixture, plus a regression guard that fails when the pin is removed; landed `4ec79309` (stage 6's base-`repo`-fixture fix: `29c64018`).

Rule: a fixture touching agent-home-dependent config (reaper opt-in, overrides, plugin dir) pins `CLAUDE_CONFIG_DIR` and `CLAUDE_AGENT_HOME` to the fixture's temp world — a HOME patch alone is not isolation for this seam. Related: [[2026-07-01-isolate-tool-config-root-per-root-auth]] (the seam's design), [[a-child-process-reads-its-parents-ambient-root]] (the general shape: a child process reads its parent's ambient root).
