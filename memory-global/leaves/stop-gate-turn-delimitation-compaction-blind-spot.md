---
name: stop-gate-turn-delimitation-compaction-blind-spot
guidance: "When a turn-end check misfires after compaction, inspect how it identifies real user turns and synthetic replay entries in that client version."
description: "hook-turn-end-gate.py analyze() treats compaction-injected synthetic user-text entries (continuation summary + verbatim replay, incl. bare-text tool-result replays) as turn openers; on a compacted turn a Skill(self-improvement) invocation recorded before the last synthetic entry is invisible, and the gate false-blocks demanding the skill that already ran"
type: reference
created: 2026-12-10
last_modified: 2026-12-24
last_verified: 2026-12-10
---

## Difficulty

On a turn that spans a compaction, the turn-end gate can false-block demanding
self-improvement / overcome-difficulty even though the satisfying skill already
ran earlier in the same logical turn (observed 2026-12-10, session 1e5a20d7:
`Skill(self-improvement)` was invoked immediately after the user's correction,
the turn was then compacted, and the gate at Stop reported "neither the
self-improvement nor the overcome-difficulty skill was engaged this turn").

## Mechanism (reproduced against the live transcript)

`analyze()` in `scripts/hook-turn-end-gate.py` delimits the turn by the LAST
user entry carrying a text block (`message_text` counts any `type=="text"`
block), and the compaction machinery injects several synthetic user-text
entries mid-turn: the continuation summary, and the "kept verbatim" replay of
recent messages — including bare-text replays of tool results (e.g. a Skill
body) and `<system-reminder>` "Called the Read tool…" recordings. The last
synthetic entry becomes the turn opener; every invocation recorded before it —
including the pre-compaction `Skill` call — falls outside `invocations`, and
the blocker fires on the conjunction (the feedback-signal judge fires on the
replayed text, while the satisfying skill is invisible to the slice).

Observed slice at first Stop: `last_user_text` = a `<system-reminder>` Read
recording, `invocations` = {Bash, Edit, Read, Write}; the `Skill(self-improvement)`
tool_use sat ~45 entries earlier, before the last synthetic text entry.

## How to apply

- The loop cannot run away: the gate exits immediately while `stop_hook_active`
  is set (the re-entry guard) and blocks at most once per session, so the
  continuation reply ends the turn regardless of its wording.
- Do NOT re-run the skill: re-executing an already-engaged skill is exactly the
  anti-pattern the harness itself warns against. Reply with the gate's own
  escape — an explicit statement that the skill does not apply because it
  already ran this turn, naming the skill and its already-landed work product.
- Fix direction (Core, needs its own plan): turn delimitation must not treat
  compaction-injected synthetic entries as turn openers — e.g. treat the
  continuation-summary entry as the boundary and collect invocations from the
  whole span since the last HUMAN-authored text (the summary quotes it), or
  mark synthetic entries at write time. `file-difficulty.py` refuses this
  class as a backlog item on the author machine (fix-first), so this leaf is
  the standing record until that fix is planned.
