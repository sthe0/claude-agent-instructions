---
name: venue-settings-approve-snapshot-deadlock
guidance: "If a required marker conflicts with a frozen settings snapshot, identify which state each check reads. Use an authorized repair or revision."
description: "Difficulty — dispatch deadlocks for a checkout-root delivery venue: guard A's prescribed post-approve marker creation is the very write guard B's approve-time snapshot refuses to load, and no engine verb refreshes the snapshot mid-flight; the leaf names the sanctioned one-off escape."
type: reference
created: 2026-12-09
last_modified: 2026-12-24
last_verified: 2026-12-09
---

# Venue-settings approve snapshot has no mid-flight refresh path

## Difficulty

A spawned developer never starts: dispatch refuses twice in a row, for contradictory reasons, whenever the delivery venue (`resolve_check_venue("delivery")`) is a checkout root rather than a project subdirectory (an org-VCS working-copy mount root — required when the package under change is resolved by paths relative to that root).

- **Guard A** (`spawn-specialist.py::_child_project_gate`) refuses a child whose start dir loads no project settings while the parent's project registers hooks; its remedy text prescribes creating `.claude/settings.local.json` ({} suffices) at the venue git root (the checkout's root for a working-copy mount).
- **Guard B** (`dispatched_venue` → `changed_venue_settings`, `spawn-specialist.py:904`) refuses any venue settings digest that differs from `state.venue_settings_at_approve` — written **only** by `cmd_approve` (`cli_approval.py:714`) at the PLAN_READY→APPROVED transition. Creating the marker after approve (exactly guard A's remedy) breaks the pin — even for an empty `{}` that merges no permissions into the child's grant.

No legal unblock exists inside the engine: approve from post-approval nodes is `no_action`; `_replan_to_plan_ready` (the only approval re-arm) fires only on a substantive diff kind, and an honest plan is unchanged; `dispatch --re-attest` re-arms PASSED-stage checks only; dispatch never forwards `--allow-child-outside-project`.

## Guidance

Sanctioned resolution (2026-12-09, a spawned developer session on a delivery ticket): one-off refresh under an explicit user decision (AskUserQuestion), through the engine's own store code, then close the difficulty and re-dispatch:

```python
state.venue_settings_at_approve = venue_settings_digests(state.resolve_check_venue("delivery"))
state.log("venue_settings_refresh", by="<user>", reason="<the user's decision + why>")
store.save(state)
```

…then `replan --plan <toml> --reason …` (no_change — closes the difficulty, re-arms the stage), `next-stage`, `dispatch`. Honest only while the pinned document carries no permission rules: the child's grant surface is unchanged and any future edit of the file is again refused. Never refresh when the venue document contains permission rules the user has not seen. Structural fix filed as Core backlog: [sthe0/claude-agent-instructions#608](https://github.com/sthe0/claude-agent-instructions/issues/608).

## See also

- [[2026-06-29-agentctl-verify-venue-worktree-needs-substantive-replan]] — same family (venue + the substantive-replan trap): there a verify-venue correction needs a substantive replan; here an approve-time snapshot needs a re-approve neither can reach.
