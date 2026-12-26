"""Shared turn-boundary primitive for hooks that read the session transcript.

Difficulty removed: hook-plan-delivery-gate.py needs "when did the current
turn start?" — the transcript is the only observable that captures a turn
opened by a background task-notification (a `queued_command` attachment
entry), which may not fire UserPromptSubmit — harness/version-dependent
(observed firing live 2026-07-03 on this machine; the stale-timestamp premise
held elsewhere) — so engine-side state timestamps cannot be relied on to
advance for it. This module is the single structural home for that predicate.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def _content_items(message: dict) -> list:
    content = message.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return content
    return []


def _is_real_user_prompt(entry: dict) -> bool:
    """A turn boundary: an entry that opens a new turn. Three shapes exist in real
    transcripts: (a) a user entry carrying actual text (a typed prompt, an
    interjection) — not a bare tool_result batch; (b) an injected queued prompt —
    an `attachment` entry with attachment.type == "queued_command" (how a
    background task-notification opens the next turn; verified live 2026-07-03:
    the notification is NOT a user-typed entry, and the mid-turn `queue-operation`
    enqueue record is not the boundary — the queued_command injection is);
    (c) a ScheduleWakeup-fired loop-iteration prompt — a user entry with
    `isMeta: true` and text content (the harness re-enters /loop by injecting a
    user-role prompt; it is machine-generated, not human-typed, but it still opens
    a new turn for delivery-gate segmentation purposes)."""
    etype = entry.get("type")
    if etype == "attachment":
        att = entry.get("attachment")
        return isinstance(att, dict) and att.get("type") == "queued_command"
    if etype != "user":
        return False
    message = entry.get("message")
    if not isinstance(message, dict):
        return False
    return any(
        isinstance(item, dict) and item.get("type") == "text" and item.get("text")
        for item in _content_items(message)
    )


def iso_to_epoch(ts: str) -> float | None:
    """Parse a transcript ISO-8601 timestamp (trailing `Z`) to epoch seconds.
    None on any unparsable value — callers must fall open, never crash."""
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _from_end(path: Path):
    # Share chunking with the Stop hooks. Keep this reader's replacement
    # decoding so a damaged tool-use line still closes off earlier prose.
    from transcript_read import _reverse_lines
    with path.open("rb") as stream:
        for raw in _reverse_lines(stream):
            try:
                entry = json.loads(raw.decode("utf-8", errors="replace"))
            except (ValueError, RecursionError):
                continue
            if isinstance(entry, dict):
                yield entry


def _timestamp(entry: dict) -> float | None:
    raw = entry.get("timestamp")
    return iso_to_epoch(raw) if isinstance(raw, str) else None


def latest_turn_start(transcript_path: Path) -> float | None:
    """Stop at the newest real prompt even when its timestamp is missing."""
    try:
        for entry in _from_end(transcript_path):
            if _is_real_user_prompt(entry):
                return _timestamp(entry)
    except OSError:
        return None
    return None


def _recent_deliveries(path: Path, since: float) -> list[tuple[str, float | None]]:
    """Read closed turns back through the turn containing the presentation.

    In reverse, the first boundary closes the previous turn. Its first
    assistant message in reverse is the only possible final message.
    Always require the opening boundary too. A missing timestamp on a
    boundary cannot end the search early.
    """
    final = None
    closed = False
    results = []
    for entry in _from_end(path):
        if _is_real_user_prompt(entry):
            if closed and final is not None:
                text = _final_text(final)
                if text is not None and (text[1] is None or text[1] > since):
                    results.append(text)
            final = None
            closed = True
            at = _timestamp(entry)
            if at is not None and at <= since:
                break
        elif closed and final is None and entry.get("type") == "assistant":
            final = entry
    results.reverse()
    return results


def _final_text(entry: dict) -> tuple[str, float | None] | None:
    """The (text, epoch) a COMPLETED turn's terminal assistant entry proves was
    delivered — the qualifying shape delivered_final_texts appends — or None when
    the entry does not qualify (message not a dict, no content blocks, any
    tool_use block present, or the last block not text)."""
    message = entry.get("message")
    if not isinstance(message, dict):
        return None
    blocks = _content_items(message)
    if not blocks:
        return None
    if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in blocks):
        return None
    last_block = blocks[-1]
    if not (isinstance(last_block, dict) and last_block.get("type") == "text"):
        return None
    text = "".join(
        b.get("text", "") for b in blocks
        if isinstance(b, dict) and b.get("type") == "text"
    )
    ts = entry.get("timestamp")
    return text, (iso_to_epoch(ts) if isinstance(ts, str) else None)


def delivered_final_texts(transcript_path: Path, *, since: float | None = None
                          ) -> list[tuple[str, float | None]] | None:
    """(text, epoch_ts) for every assistant message that was the FINAL assistant
    output of a COMPLETED turn — the only shape that proves the text actually
    rendered to the user.

    THE TRAP: the transcript faithfully records assistant text that was NEVER
    RENDERED. An assistant message routinely carries [thinking, text, tool_use]
    (or [text, tool_use]) in ONE entry's content blocks — the text preceding a
    same-message tool_use is pre-tool-call text the harness may never show
    (CLAUDE.md's AskUserQuestion turn-split). So mere presence of text in the
    transcript proves nothing; only TERMINAL POSITION, at BLOCK granularity (not
    entry granularity), in a COMPLETED turn counts. "No tool_use ENTRY follows"
    is the wrong test: a message that itself carries [text, tool_use] IS the
    last assistant entry of its segment with no further entry after it, yet its
    text is exactly the pre-tool-call text that never rendered. The test is:
    the terminal assistant message of the segment contains NO tool_use block AT
    ALL, and the collected text is that message's LAST block.

    Walks the JSONL once, segmenting on _is_real_user_prompt boundaries. The
    trailing segment (from the last boundary to end-of-file) is the CURRENT,
    still-open turn — its text may still never render, so it is EXCLUDED
    entirely, never contributing an entry to the result.

    Returns None iff the transcript could not be read/parsed at all — a MISSING
    OBSERVABLE, and the caller must fail open. Returns a list — possibly empty —
    once the transcript was read: an empty list is an OBSERVED NEGATIVE ("read
    fine, nothing was ever delivered") and must DENY, not fail open. Conflating
    the two into a bare [] would force the caller to choose between re-opening
    the bypass (fail open on a genuine negative) or wedging on a transient read
    error (fail closed on a missing observable) — neither acceptable, so the
    distinction is preserved here rather than discarded.

    A qualifying entry's timestamp may itself be missing/unparsable; that entry
    is still returned with epoch_ts=None rather than dropped, since the text DID
    land — only the exact landing time is unknown. The caller (hook_decision)
    treats a None ts as a weaker observable and may degrade to a plain byte
    check rather than the stricter post-dating comparison; dropping the entry
    outright would silently discard a real delivery.

    Streams line-by-line keeping only the current segment's last assistant entry:
    materializing read_text().splitlines() (and every parsed entry) peaked 6.2
    GiB RSS on a 1.1 GiB transcript (measured 2026-12-09) and got the phase gates
    killed.
    """
    try:
        if since is not None:
            return _recent_deliveries(transcript_path, since)
        with transcript_path.open(encoding="utf-8", errors="replace") as fh:
            results: list[tuple[str, float | None]] = []
            last_assistant: dict | None = None
            in_segment = False
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if not isinstance(entry, dict):
                    continue
                if _is_real_user_prompt(entry):
                    # A boundary closes the segment the previous boundary opened;
                    # its terminal assistant text, if any, is now provable.
                    if in_segment and last_assistant is not None:
                        final = _final_text(last_assistant)
                        if final is not None:
                            results.append(final)
                    last_assistant = None
                    in_segment = True
                elif entry.get("type") == "assistant":
                    last_assistant = entry
            # The trailing segment (last boundary -> EOF) is the CURRENT, still-open
            # turn: its last_assistant is discarded by falling out of the loop.
            return results
    except Exception:
        return None


def has_marker_option(tool_input: dict, marker: str) -> bool:
    """True iff ANY option, across every question in an AskUserQuestion input,
    carries `marker` in its label or description — never in a question stem or
    header. Tolerant of schema drift: a malformed payload contributes nothing
    rather than raising. Single walker shared by the plan-delivery hook and the
    resolution-ask scanner so the two cannot disagree on what "carries the marker"
    means."""
    if not isinstance(tool_input, dict):
        return False
    questions = tool_input.get("questions")
    if not isinstance(questions, list):
        return False
    for q in questions:
        options = q.get("options") if isinstance(q, dict) else None
        if not isinstance(options, list):
            continue
        for opt in options:
            if not isinstance(opt, dict):
                continue
            for key in ("label", "description"):
                val = opt.get(key)
                if isinstance(val, str) and marker in val:
                    return True
    return False


def has_marker_in_question_text(tool_input: dict, marker: str) -> bool:
    """True iff `marker` appears in a question stem or header field (not any option).
    Used to produce a specific diagnostic when the marker was placed in the wrong field."""
    if not isinstance(tool_input, dict):
        return False
    questions = tool_input.get("questions")
    if not isinstance(questions, list):
        return False
    for q in questions:
        if not isinstance(q, dict):
            continue
        for key in ("question", "header"):
            val = q.get(key)
            if isinstance(val, str) and marker in val:
                return True
    return False


def ask_user_question_calls(
    transcript_path: Path,
) -> list[tuple[dict, float | None, bool]] | None:
    """(tool input, epoch timestamp, answered) for every AskUserQuestion tool_use
    in the transcript, in file order. `answered` means a LATER user entry carries
    a tool_result with the same tool_use_id and no `is_error` — a declined or
    errored ask is not an answer. The timestamp is None when the tool_use entry's
    own timestamp is missing/unparsable (the ask exists; only its time is unknown).

    A tool_use id is reported once, at its first occurrence. A later occurrence of
    the same id (an untimestamped `api-request-blob` replaying the conversation)
    only fills a timestamp the earlier ones lacked — it never replaces a known
    one, so a replay can neither erase an ask's time nor duplicate the ask.

    None iff the transcript could not be read at all — a MISSING OBSERVABLE; a
    readable transcript with no AskUserQuestion is [] — an OBSERVED NEGATIVE.
    Callers must keep the two apart (see delivered_final_texts).

    Streams line-by-line for the same memory reason as delivered_final_texts
    above.
    """
    asks: dict[str, list] = {}
    order: list[str] = []
    answered: set[str] = set()
    try:
        with transcript_path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if not isinstance(entry, dict):
                    continue
                message = entry.get("message")
                if not isinstance(message, dict):
                    continue
                for block in _content_items(message):
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "tool_use" and block.get("name") == "AskUserQuestion":
                        call_id = block.get("id")
                        tool_input = block.get("input")
                        if not isinstance(call_id, str) or not isinstance(tool_input, dict):
                            continue
                        ts = entry.get("timestamp")
                        epoch = iso_to_epoch(ts) if isinstance(ts, str) else None
                        seen = asks.get(call_id)
                        if seen is None:
                            asks[call_id] = [tool_input, epoch]
                            order.append(call_id)
                        elif seen[1] is None:
                            seen[1] = epoch
                    elif btype == "tool_result" and not block.get("is_error"):
                        call_id = block.get("tool_use_id")
                        if isinstance(call_id, str) and call_id in asks:
                            answered.add(call_id)
    except Exception:
        return None
    return [(asks[i][0], asks[i][1], i in answered) for i in order]
