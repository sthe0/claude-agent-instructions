---
name: DeepSeek v4 API specifics
description: "Verify provider model IDs, endpoint and reasoning controls for the selected API and SDK. The May 2026 DeepSeek example is historical."
type: reference
schema: regularity/v1
converted_from: leaf/v1
given: doc
given_source: https://api-docs.deepseek.com/guides/thinking_mode
created: 2026-05-29
last_modified: 2026-12-24
last_verified: 2026-06-24
---

# DeepSeek API observations from May 2026

## Difficulty

Provider aliases, supported request fields and client forwarding rules can change independently.

## Regularity

DeepSeek's OpenAI-compatible chat-completions API at https://api.deepseek.com/v1 (checked 2026-05-29) exposes the model ids deepseek-v4-pro and deepseek-v4-flash; the legacy aliases deepseek-chat and deepseek-reasoner map to v4-flash non-thinking and v4-flash thinking. Thinking mode is on by default for both v4 models and is toggled through extra_body={"thinking": {"type": "enabled"}} (or "disabled"), not through the OpenAI Responses-API reasoning parameter. reasoning_effort accepts "high" (the default for regular requests) and "max".

## Given

Given from doc: `https://api-docs.deepseek.com/guides/thinking_mode`. The statement is taken as known from that source, not induced from recorded experience.

## Refutation

A call to https://api.deepseek.com/v1 with extra_body thinking type disabled still returns reasoning output, or the API rejects deepseek-v4-pro / deepseek-v4-flash as unknown models, or reasoning_effort accepts a level other than high and max, or the legacy aliases map to different models.

## Current guidance

Verify the account's supported models and current provider documentation for the selected endpoint. Check how the installed SDK serializes reasoning controls. Use a minimal authorized request only if necessary. Recheck any pricing or compatibility claim before relying on it.

## Historical example, 2026-05-29

The following request shape and names were recorded against the sources cited in the original case. They are retained for diagnosis of older calls.

**Model names recorded at the time**
- `deepseek-v4-pro` — higher-capability
- `deepseek-v4-flash` — faster

The old notes also refer to the aliases `deepseek-chat` and `deepseek-reasoner`. Resolve them against the provider before reuse.

**API base URL**: `https://api.deepseek.com/v1` (OpenAI-compatible chat completions).

**Thinking mode**:
- Default-on for both v4-pro and v4-flash.
- Explicit toggle via OpenAI SDK: `extra_body={"thinking": {"type": "enabled"}}` (or `"disabled"`).
- **Not** controlled by the standard OpenAI `reasoning` param — that's the Responses API; DeepSeek uses chat-completions with the extra_body switch.

**Reasoning effort**:
- `reasoning_effort="high"` (default for regular requests) or `"max"` (highest).
- Pass via `extra_body` for ChatCompletions-based SDK callers, or top-level `reasoning_effort=` if the SDK forwards it.

**`openai-agents` SDK integration pattern**:
```python
from openai import AsyncOpenAI
from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel
from agents import ModelSettings

client = AsyncOpenAI(api_key=..., base_url="https://api.deepseek.com/v1")
model = OpenAIChatCompletionsModel(model="deepseek-v4-pro", openai_client=client)
settings = ModelSettings(
    extra_body={"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
)
```

> verified by: docs fetch on 2026-05-29 and live smoke-test against `deepseek-v4-pro` (response payload included `provider_data={'model': 'deepseek-v4-pro', ...}` and a `ResponseReasoningItem` summary, confirming thinking mode active).
