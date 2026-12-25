---
name: resolve-by-user-needs-real-ask
description: "Only attribute acceptance or a rating to the user when their actual answer supports it. Check the evidence required for the specific command and mode."
review_sources: [CLAUDE.md, scripts/agentctl/cli_final.py, scripts/agentctl/cli_review.py, scripts/agentctl/gates.py]
type: feedback
created: 2026-09-15
last_modified: 2026-12-24
last_verified: 2026-09-15
---

# Evidence for user confirmation

## Current guidance

For work under [Core's resolution procedure](../../docs/processes/resolution-and-experience.md), ask about the verified result through the applicable channel. A small change can skip formal plan approval. That never supplies the user's answer or rating.

- `agentctl resolve --by user` attributes resolution to the user. Record only a real confirmation and the supported rating. Where the resolution gate is active, check the answered marker after the latest final verification, including the correct child identity when applicable.
- `agentctl accept --author user` records acceptance by the named author. Check the actual customer of record and the evidence for each requirement.
- A client limitation, an exemption from a transcript check or a missing transcript cannot supply permission to claim a response. Preserve existing valid answers. If a mistaken attribution occurred, disclose it and correct the record through the supported procedure.

## Historical incident

**Why:** During the `subagent-destructive-guard` plan's post-landing cleanup step
(2026-09-15, session `f65204f0-...`, a project on this fleet), a `SMALL_CHANGE`-classified
follow-up task (repoint a hook path in `settings.json` + remove the now-landed worktree)
was resolved via `agentctl resolve --by user --quality 5 ...` with NO preceding
`AskUserQuestion` — CLAUDE.md's in-thread resolution carve-out ("for in-thread work
without a formal plan, the final-summary moment IS the gate — recap and ask via
AskUserQuestion in the same turn") was skipped because the step felt too small to
bother the user about. The engine happily accepted the call — nothing structural
catches a coordinator self-attesting `--by user` — so this was caught only on the
agent's own self-review before reporting completion to the user, and corrected with a
genuine `AskUserQuestion` immediately after.

The earlier implementation accepted an unsupported attribution in this case. Check today’s active gate and the actual response before drawing conclusions from a successful command.

## See also
- [outcome-format.md](outcome-format.md) — resolution/outcome reporting discipline
