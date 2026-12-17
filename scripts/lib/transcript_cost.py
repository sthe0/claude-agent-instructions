"""Transcript cost accounting: one dated price table, message-id dedup, price weighting.

Difficulty removed
------------------

Two defects with one home.

(1) THE RATES DRIFT AND NOBODY KNOWS SINCE WHEN. The per-token USD rates are an
external value the vendor changes. They lived in ``cost-report.py`` with no
record of when they were last checked, and any second copy elsewhere would keep
reporting the old numbers forever after the first was corrected. This module is
now the single home: ``cost-report.py`` re-exports from here and
``policy-scorecard.py`` reads it through that re-export, so registering a model
or correcting a rate stays exactly one edit — and the date below says how stale
the answer may be.

(2) SUMMING A TRANSCRIPT PER LINE DOUBLE-COUNTS. A transcript JSONL carries the
same assistant message on more than one line, and every one of those lines
repeats the *message-level* ``usage`` object. Adding up ``usage`` line by line
therefore charges one message several times — measured at 1.9-2.1x inflation
over real sessions (GitHub issue #144). The dedup key is ``message.id``, and it
has to sit in the one place every reader passes through, or the next reader
rediscovers the inflation the hard way.

What "price weighting" means here
---------------------------------

The four token types are not interchangeable and must not be summed as a count:
against base input, a cache read costs 0.1x, a cache write 1.25x, and an output
token 5x. Those ratios are not a second table — they are already exactly what
the USD rates below encode, so ``token_cost`` IS the weighting, and there is no
separate weighting constant that could drift away from the prices.

Untrusted input by construction
-------------------------------

Every reader here is tolerant: a missing file, a final line truncated mid-write
by a live session, a row with no ``usage``, an unparseable timestamp. The
callers include a ``UserPromptSubmit`` hook, where raising on any of these would
put a visible error in front of the user on every prompt of every session —
strictly worse than the missing measurement it would be complaining about.

Pure: no network, no subprocess, no writes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

# USD per 1M tokens.
#
# Rates verified: 2026-08-26 against scripts/cost-report.py, which is where this
# table lived until that date and where every ledger row priced so far was
# priced from. That is a PROVENANCE date, not a check against the vendor's
# published rate card: the table was moved here unchanged, and the version it
# came from carried no date at all, so how long these numbers have been stale is
# unknown. Re-read the rate card (the `claude-api` skill) and move
# PRICING_VERIFIED when you actually do — an undated table keeps reporting
# confidently after the rates change, which is the whole reason this line exists.
#
# cache_write = 5-minute cache-creation rate (1.25x base input); cache_read =
# 0.1x base input; output = 5x base input.
#
# This table is also the model REGISTRY: policy-scorecard.py derives its
# per-model token buckets from these keys, so a new model is one row here, not an
# edit in six places. Keys are matched against a model id by substring, so no key
# may be a substring of another.
PRICING_USD_PER_MTOK = {
    "opus":   {"input": 5.0,  "output": 25.0, "cache_write": 6.25,  "cache_read": 0.50},
    "sonnet": {"input": 3.0,  "output": 15.0, "cache_write": 3.75,  "cache_read": 0.30},
    "haiku":  {"input": 1.0,  "output": 5.0,  "cache_write": 1.25,  "cache_read": 0.10},
    "fable":  {"input": 10.0, "output": 50.0, "cache_write": 12.5,  "cache_read": 1.00},
}
PRICING_VERIFIED = "2026-08-26"

_FALLBACK_RATES = PRICING_USD_PER_MTOK["opus"]

# Short content hash of the rate table, stamped onto each ledger row as
# `priced_by` so a rate change announces itself instead of silently splitting the
# ledger across two tables. Derived, never hand-written: a version string nobody
# remembers to bump is the same rotting mirror this table's consumers exist to
# avoid.
PRICING_SHA = hashlib.sha256(
    json.dumps(PRICING_USD_PER_MTOK, sort_keys=True).encode("utf-8")
).hexdigest()[:12]

USAGE_KEYS = (
    ("input_tokens", "input"),
    ("output_tokens", "output"),
    ("cache_creation_input_tokens", "cache_write"),
    ("cache_read_input_tokens", "cache_read"),
)


def known_rates(model: str | None, prices=None) -> dict | None:
    """Only explicit tariffs are suitable for a spend report. Local model ids take precedence."""
    name = model if isinstance(model, str) else ""
    if prices:
        row = prices.get(name, prices.get(name.rsplit("/", 1)[-1]))
        if isinstance(row, dict):
            import math
            rates = {short: row.get(short + "_per_mtok") for _, short in USAGE_KEYS}
            if all(type(v) in (float, int) and 0 <= v < 1e15 and math.isfinite(v) for v in rates.values()):
                return rates
            return None
    return next((v for k, v in PRICING_USD_PER_MTOK.items() if k in name.lower()), None)


def estimate(usage: dict, model: str | None, prices=None) -> float | None:
    """USD at an identified rate. Preserve unknown separately from a zero price."""
    rates = known_rates(model, prices)
    if rates is None:
        return None
    return sum((usage.get(raw, 0) or 0) * rates[short] for raw, short in USAGE_KEYS) / 1_000_000


def rates_for(model: str | None) -> dict:
    """Legacy guardrail weighting, including its conservative default for unknown models."""
    return known_rates(model) or _FALLBACK_RATES


def first_usage(msg: dict, seen: set[str]) -> bool:
    """One contribution per identified message across all files. Anonymous lines stand alone."""
    if not isinstance(msg.get("usage"), dict):
        return False
    mid = msg.get("id")
    if isinstance(mid, str) and mid:
        if mid in seen:
            return False
        seen.add(mid)
    return True


def token_cost(usage: dict, model: str | None) -> float:
    """USD for one message's usage — and the price weighting, in one function."""
    r = rates_for(model)
    return sum(
        (usage.get(raw, 0) or 0) * r[short] for raw, short in USAGE_KEYS
    ) / 1_000_000


def iter_jsonl(path: Path | str) -> Iterator[dict]:
    """Objects from a JSONL file, skipping blank and unparseable lines.

    A missing file yields nothing rather than raising: a live transcript can be
    named by a hook payload and gone by the time the hook opens it, and a
    session still being written can end in half a line.
    """
    p = Path(path)
    try:
        handle = p.open("rb")
    except OSError:
        return
    undecodable = 0
    with handle as fh:
        for raw in fh:
            try:
                line = raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                undecodable += 1
                continue
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj
    if undecodable:
        print(f"iter_jsonl: skipped {undecodable} undecodable line(s) in {p}", file=sys.stderr)


def parse_ts_or_none(value) -> dt.datetime | None:
    """An ISO timestamp as an aware UTC datetime, or None when it will not parse.

    Deliberately NOT ``cost-report.py``'s ``parse_ts``, which raises. That one
    reads ledger rows this system wrote itself, where a bad timestamp is a bug
    worth surfacing; this one reads transcripts, where it is Tuesday. Naive
    values are read as UTC so that a single mislabelled row cannot make a whole
    window's comparisons raise.

    The name says ``_or_none`` because ``cost-report.py`` re-exports from this
    module: two functions called ``parse_ts`` reachable through one import
    surface, with opposite failure behaviour, is a trap for the next reader.
    """
    if not isinstance(value, str) or not value:
        return None
    s = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


@dataclass(frozen=True)
class UsageRow:
    """One assistant message's billed usage, counted exactly once."""

    message_id: str
    ts: dt.datetime | None
    model: str | None
    usage: dict
    usd: float


def iter_usage_rows(path: Path | str) -> Iterator[UsageRow]:
    """Billed messages from a whole transcript, deduplicated by ``message.id``."""
    return rows_from(iter_jsonl(path))


def rows_from(objects: Iterable[dict]) -> Iterator[UsageRow]:
    """Billed messages from already-decoded transcript objects.

    Split out from ``iter_usage_rows`` so the whole-file read and the trailing
    read below share one set of accounting rules — a second copy of the dedup is
    the exact defect this module exists to prevent.

    FIRST occurrence wins. The repeats exist because the harness writes one line
    per content block of the same message and copies the message-level ``usage``
    onto each, so every occurrence carries identical numbers and the choice is
    arbitrary on the values — but first-wins is the one that needs no lookahead,
    so this stays a streaming read over a file that may be gigabytes.

    A row with no ``message.id`` is counted once on its own, never folded into
    another row: the alternative — one shared "no id" bucket — would silently
    drop every such message but the first.
    """
    seen: set[str] = set()
    anonymous = 0
    for obj in objects:
        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        if not first_usage(msg, seen):
            continue
        usage = msg["usage"]
        raw_id = msg.get("id")
        if isinstance(raw_id, str) and raw_id:
            key = raw_id
        else:
            anonymous += 1
            key = f"_anonymous:{anonymous}"
        model = msg.get("model")
        yield UsageRow(
            message_id=key,
            ts=parse_ts_or_none(obj.get("timestamp")),
            model=model if isinstance(model, str) else None,
            usage=usage,
            usd=token_cost(usage, model),
        )


def usage_rows(path: Path | str) -> list[UsageRow]:
    return list(iter_usage_rows(path))


# How much of a transcript's tail one backward step reads. Large enough that an
# ordinary few-hour window is one or two reads, small enough that the common case
# is not a multi-megabyte read to answer a question about the last few minutes.
TAIL_BLOCK_BYTES = 256 * 1024

# Hard stop on the backward walk. A transcript whose tail carries no parseable
# timestamps at all would otherwise be read end to end — i.e. back to exactly the
# cost this function exists to avoid — so the walk gives up and returns what it
# has. Sized well above any plausible few-hour window on a heavy session.
TAIL_MAX_BYTES = 16 * 1024 * 1024


def _oldest_ts_in(chunk: bytes, *, skip_partial_head: bool) -> dt.datetime | None:
    """The first parseable timestamp inside one raw block, or None.

    Read as the block's oldest, which holds because the harness appends each row
    as it happens, so file order is timestamp order. Were a row ever written out
    of order the cost is bounded either way: a too-late reading only makes the
    backward walk read one more block than it needed.
    """
    lines = chunk.split(b"\n")
    if skip_partial_head:
        lines = lines[1:]
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            ts = parse_ts_or_none(obj.get("timestamp"))
            if ts is not None:
                return ts
    return None


def iter_tail_jsonl(
    path: Path | str,
    since: dt.datetime,
    *,
    block_size: int = TAIL_BLOCK_BYTES,
    max_bytes: int = TAIL_MAX_BYTES,
) -> Iterator[dict]:
    """Objects from the tail of a JSONL file, reaching back to ``since``.

    Why this exists rather than filtering ``iter_jsonl``: the caller is a
    ``UserPromptSubmit`` hook that asks about the last few hours, and the file it
    asks about grows without bound over a session — measured at 809 ms of pure
    parsing on a 120 MB transcript, against a 5 s harness timeout, on every
    prompt. Reading only the tail makes the cost a function of the WINDOW rather
    than of the session's whole history.

    Blocks are read backwards from EOF and the walk stops once a block's
    earliest-in-file timestamp precedes ``since`` — so the yielded range always
    OVERRUNS the window rather than clipping it, and the caller's own window
    filter is what decides membership. Objects are yielded in file order.

    Tolerant on the same terms as ``iter_jsonl``: a missing or unreadable file
    yields nothing, and the block boundary's leading partial line is dropped
    exactly when there is more file behind it.
    """
    p = Path(path)
    try:
        size = p.stat().st_size
        handle = p.open("rb")
    except OSError:
        return
    chunks: list[bytes] = []
    pos = size
    with handle as fh:
        while pos > 0 and (size - pos) < max_bytes:
            step = min(block_size, pos)
            pos -= step
            try:
                fh.seek(pos)
                chunk = fh.read(step)
            except OSError:
                break
            chunks.append(chunk)
            oldest = _oldest_ts_in(chunk, skip_partial_head=pos > 0)
            if oldest is not None and oldest < since:
                break
    blob = b"".join(reversed(chunks))
    if pos > 0:
        # More file behind what was read: the first line is a fragment of a row
        # whose beginning was never read, and json.loads would reject it anyway.
        _, _, blob = blob.partition(b"\n")
    for line in blob.split(b"\n"):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj


def tail_usage_rows(
    path: Path | str,
    since: dt.datetime,
    *,
    block_size: int = TAIL_BLOCK_BYTES,
) -> list[UsageRow]:
    """``usage_rows`` restricted to the tail that reaches back to ``since``.

    Dedup is by ``message.id`` within the tail, which is the same answer the
    whole-file read gives for any row inside the window: every repeat of a
    message carries an identical ``usage`` object, so which occurrence wins
    cannot change a cost.

    ``block_size`` is exposed so a test can force the multi-block path on a small
    fixture; production has no reason to pass it.
    """
    return list(rows_from(iter_tail_jsonl(path, since, block_size=block_size)))


def price_weighted_usd(rows: Iterable[UsageRow]) -> float:
    return sum(row.usd for row in rows)


def window_rate(
    rows: Iterable[UsageRow],
    window_h: float,
    *,
    anchor: dt.datetime | None = None,
    min_span_h: float = 0.0,
) -> float | None:
    """USD per hour over the trailing ``window_h`` hours, or None to abstain.

    The denominator is the span the transcript ACTUALLY covers inside the window,
    not the window's nominal length: a session younger than the window would
    otherwise be divided by time that never happened, and read as cheap. The
    opposite error — a session two minutes old whose first expensive turn reads
    as an enormous per-hour rate — is what ``min_span_h`` is for. Below it this
    returns None, which every caller must treat as "no answer", not as zero.

    There are three separate abstentions, all returning None: no dated row at
    all; FEWER THAN TWO dated rows inside the window (one row spans no time, so
    there is no rate to compute); and an observed span below ``min_span_h``.

    ``anchor`` is where the window ends, and callers asking a question about NOW
    must pass it. Defaulting to the last message's own timestamp answers "how
    fast was this session burning while it was running", which on a resumed or
    long-idle session is a different question with a much larger answer.
    """
    dated = [r for r in rows if r.ts is not None]
    if not dated:
        return None
    end = anchor if anchor is not None else max(r.ts for r in dated)
    start = end - dt.timedelta(hours=window_h)
    inside = [r for r in dated if start <= r.ts <= end]
    if len(inside) < 2:
        return None
    span_h = (end - min(r.ts for r in inside)).total_seconds() / 3600.0
    if span_h <= 0 or span_h < min_span_h:
        return None
    return price_weighted_usd(inside) / span_h
