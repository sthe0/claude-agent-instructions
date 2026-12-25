---
name: language-reminder-hook-coverage-gap
guidance: "A prompt hook can miss autonomous continuations. Carry the user's language through tool results and notifications."
description: the language check in hook-prompt-reminders.py fires only on UserPromptSubmit — autonomous continuation turns (resuming after tool-only/task-notification turns, no fresh user prompt) get no language nudge and can silently lapse into English
type: feedback
schema: principle/v1
converted_from: leaf/v1
grounded_in: [regularity:the-language-reminder-in-hook-prompt-reminders-fires-only-when-a-new-user-prompt-arrives]
grounding_judged: 16b6ef8e3b058d74cffc04b78e1515938cf2e798300a36646a5917c4325b891c
created: 2026-08-25
last_modified: 2026-12-24
last_verified: 2026-09-14
---

## Difficulty

The language check in `hook-prompt-reminders.py` (registered under `UserPromptSubmit` in `~/.claude-agent/settings.json`) reminds the model to reply in the dialogue's detected language, but only fires when a **new user prompt** arrives. A turn generated as a pure continuation — resuming after a batch of tool-result or `<task-notification>` turns with no fresh user text in between — gets no reminder at all, because no `UserPromptSubmit` event fired for it.

Confirmed 2026-08-25 in a project session conducted entirely in Russian: after a long autonomous investigation (tool calls + task-notification turns only, no fresh user prompt in between), the first user-facing reply on resuming was written in English — the rule itself (CLAUDE.md § Instruction language) was correct and known, but the mechanized nudge that operationalizes it never fired for that specific turn shape. The user caught it immediately; the very next turn's reminder fired normally and the lapse self-corrected in one round.

**Second occurrence, 2026-08-26, same project, same turn shape:** a long autonomous git/bash cleanup sequence (no fresh user message in between) ended with a full outcome report composed entirely in English. This is exactly the second independent lapse this leaf's own Guidance named as the trigger to stop deferring and actually build the `Stop`-hook extension.

**Third occurrence, 2026-09-14, a downstream project, same turn shape:** a resolution-gate wrap-up (recording a resolved ticket's result in memory, committing it, landing it to trunk) ran across several tool-only and `<task-notification>`-only turns with no fresh user message in between; the closing report and the following `Stop`-hook reply both landed entirely in English, in a session conducted entirely in Russian. The user caught it a third time ("почему не по-русски?"). [claude-agent-instructions#190](https://github.com/sthe0/claude-agent-instructions/issues/190) — filed after occurrence #2 with a complete implementation plan — was still sitting in `backlog`, unimplemented, when this occurrence happened; the user's occurrence-#2 decision to park it did not anticipate a third hit on the identical turn shape.

## Principle

To keep user-facing replies in the dialogue's established language on a turn that opened with tool results or task notifications rather than a fresh user message, re-check that language yourself before writing the text, since no automated reminder fires on that turn shape.

## Goal class

replies in the dialogue's language on continuation turns

## Grounded in

- [[the-language-reminder-in-hook-prompt-reminders-fires-only-when-a-new-user-prompt-arrives]]

## Guidance

Before writing user-facing text on a turn that opened with tool results / task notifications rather than a fresh user message, explicitly re-check the dialogue's established language yourself — no automated reminder will do it for you on that turn shape. This remains true as a fallback, but is no longer the only mitigation: the second occurrence above fired the Rule-of-Three trigger this leaf itself set, and a concrete `Stop`-hook extension (a new pure guardian in `hook-turn-end-gate.py`, deterministic script-ratio check, no model call) has been proposed and filed as [claude-agent-instructions#190](https://github.com/sthe0/claude-agent-instructions/issues/190) (`backlog`/`layer:core`/`severity:medium`) — the user chose to park it in the backlog rather than implement immediately. Once #190 lands, this leaf's Guidance should be re-verified against the shipped mechanism and this personal-habit fallback demoted to a backstop.

## See also

- CLAUDE.md § Instruction language — the underlying rule this hook operationalizes.
- `~/claude-agent-instructions/scripts/hook-prompt-reminders.py` (`check_language`) — the existing mechanism (formerly a standalone language-reminder hook, merged in the hook consolidation), to be extended by #190.
- [claude-agent-instructions#190](https://github.com/sthe0/claude-agent-instructions/issues/190) — the filed `Stop`-hook extension proposal (backlog, not yet implemented).
