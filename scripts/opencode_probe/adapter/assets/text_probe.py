#!/usr/bin/env python3
"""Stand-in row of the adapter probe: records the assistant text the shadow transcript holds when the row runs.

Appends one JSON line per run to the file named by ``ADAPTER_TEXT_MARK``: the hook event, the tool the event is
about, the text blocks of the transcript's assistant records at that moment and a wall-clock stamp (ms). It
never blocks.
"""
import json
import os
import sys
import time

payload = json.loads(sys.stdin.read() or "{}")
texts = []
try:
    with open(payload.get("transcript_path") or "", encoding="utf-8") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            message = record.get("message") or {}
            if record.get("type") != "assistant" or not isinstance(message.get("content"), list):
                continue
            texts.extend(b.get("text") for b in message["content"] if b.get("type") == "text")
except OSError:
    pass
mark = os.environ.get("ADAPTER_TEXT_MARK", "")
if mark:
    with open(mark, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"event": payload.get("hook_event_name"), "tool": payload.get("tool_name"),
                                 "texts": texts, "t": time.time() * 1000}) + "\n")
sys.exit(0)
