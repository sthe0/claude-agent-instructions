"""Tokens, cost and ordered models of OpenCode sessions, read from the store the mechanisms probe (P6)
recorded.

One reader serves every row writer that records usage of an OpenCode run: the single-call ledger,
the spawn-cost log, and the quality and telemetry rows of an OpenCode root. A value the store
does not give is `UNKNOWN_COST` / None, never 0: a row with 0 would read as a free task.

What the store holds is what the latest passing mechanisms record's P6 case says it holds. The
record's `evidence.missing` list names the items P6 could not confirm (`store`, `schema`, `tokens`,
`per-message-model`, `child-session`); each one nulls exactly the fields that rest on it.

On the pinned OpenCode a parent session's own row excludes its child sessions' usage, so a root's
figures are the sum over the root and every descendant row linked by `parent_id`. A spawned
specialist is a separate OpenCode process with its own session; it gets its own spawn row and is
not summed into the root that launched it.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import tomllib
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from lib import config_root, engine_session_binding

UNKNOWN_COST = None
SUM_CHILD_SESSIONS = True
ORDER_MODELS_BY_FIRST_USE = True

STORE_RELATIVE = "opencode/opencode.db"
USAGE_TABLE = "session_v2"
MESSAGE_TABLE = "session_message"
ASSISTANT_TYPE = "assistant"
P6_CASE = "P6"
P6_ITEMS = ("store", "schema", "tokens", "per-message-model", "child-session")
PRICES_NAME = "opencode-prices.toml"
TOKEN_FIELDS = {"input": "tokens_input", "output": "tokens_output", "reasoning": "tokens_reasoning",
                "cache_read": "tokens_cache_read", "cache_write": "tokens_cache_write"}
PRICE_FIELDS = {"input": "input_per_mtok", "output": "output_per_mtok", "reasoning": "output_per_mtok",
                "cache_read": "cache_read_per_mtok", "cache_write": "cache_write_per_mtok"}
REQUIRED_COLUMNS = frozenset({"id", "parent_id", "model", "cost", *TOKEN_FIELDS.values()})
_MILLION = 1_000_000


@dataclass(frozen=True)
class Usage:
    cost: float | None = UNKNOWN_COST
    tokens: dict | None = None
    models: list | None = None


UNKNOWN = Usage()


def data_home(environ: Mapping[str, str] | None = None) -> Path:
    """The XDG data directory an OpenCode process of this environment keeps its store under."""
    env = os.environ if environ is None else environ
    return Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def integration_data_home() -> Path:
    """The XDG data directory of the integration's OpenCode processes (a root launch and a spawned
    child alike). Every row writer that reads a root's figures looks here, never at the data
    directory of its own process: that one may be the user's plain OpenCode store."""
    from lib import opencode_events

    return Path(opencode_events.xdg_roots(opencode_events.integration_dir())["XDG_DATA_HOME"])


def prices_path() -> Path:
    return config_root.agent_home() / PRICES_NAME


def load_prices(path: Path | None = None) -> dict:
    """The per-machine price rows, `{model id: {input_per_mtok, output_per_mtok, cache_read_per_mtok,
    cache_write_per_mtok}}` (USD per million tokens), from `opencode-prices.toml` beside the agent home's
    other per-machine files. A missing or unreadable file is no rows."""
    try:
        data = tomllib.loads((path or prices_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("models")
    return {str(k): v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}


def p6_missing(state: Path | None = None) -> frozenset:
    """The items the latest passing mechanisms record's P6 case lists as missing. No readable record,
    or one without P6 evidence, leaves every item missing."""
    try:
        from opencode_probe import core, record

        pin = core.read_pin().get("last_pass", {}).get("mechanisms")
        found = record.pinned_record(state or core.state_dir(), pin)
        case = (found[1].get("cases") or {}).get(P6_CASE) if found else None
        evidence = case.get("evidence") if isinstance(case, dict) else None
        if not isinstance(evidence, dict) or "missing" not in evidence:
            return frozenset(P6_ITEMS)
        return frozenset(evidence["missing"])
    except Exception:  # noqa: BLE001 - a reader that cannot tell what the store holds says nothing
        return frozenset(P6_ITEMS)


def session_id_from_events(stdout: str | None) -> str | None:
    """The OpenCode session id of an `opencode run --format json` event stream: the first event's
    `sessionID`."""
    for line in (stdout or "").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("sessionID"), str) and event["sessionID"]:
            return event["sessionID"]
    return None


def _connect(home: Path | str) -> sqlite3.Connection | None:
    path = Path(home) / STORE_RELATIVE
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _family(con: sqlite3.Connection, root_id: str, with_children: bool) -> list[sqlite3.Row] | None:
    if with_children:
        sql = (f"with recursive family(id) as (select id from {USAGE_TABLE} where id = ? "
               f"union select s.id from {USAGE_TABLE} s join family f on s.parent_id = f.id) "
               f"select * from {USAGE_TABLE} where id in (select id from family)")
    else:
        sql = f"select * from {USAGE_TABLE} where id = ?"
    rows = con.execute(sql, (root_id,)).fetchall()
    return rows if any(r["id"] == root_id for r in rows) else None


def _model_id(raw) -> str | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return raw or None
    if isinstance(raw, dict):
        value = raw.get("id")
        return value if isinstance(value, str) and value else None
    return None


def _model_spelling(raw) -> str | None:
    """A message's model as the host names it elsewhere: `providerID/id` when the store gives a provider,
    the bare id otherwise. Prices stay keyed by the bare id (`_model_id`)."""
    model = _model_id(raw)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    if model and isinstance(raw, dict):
        provider = raw.get("providerID")
        if isinstance(provider, str) and provider:
            return f"{provider}/{model}"
    return model


def _amount(value) -> bool:
    try:
        return type(value) in (float, int) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _price_of(row: sqlite3.Row | Mapping, prices: Mapping) -> float | None:
    """The cost of a row from its token counts and the machine's price row of its model."""
    model = _model_id(row["model"])
    price = prices.get(model) if model else None
    if not isinstance(price, dict):
        return None
    total = 0.0
    for token, column in TOKEN_FIELDS.items():
        count = row[column]
        if not _amount(count):
            return None
        rate = price.get(PRICE_FIELDS[token])
        if not count:
            continue
        if not _amount(rate):
            return None
        total += float(count) * rate / _MILLION
    return total if _amount(total) else None


def _cost(rows: Sequence[sqlite3.Row], prices: Mapping, tokens_known: bool) -> float | None:
    """The summed cost, or unknown when any row's cost is unknown. A stored cost of zero or none is the
    figure of a proxied model that reports none: unknown, unless the machine prices its model."""
    total = 0.0
    for row in rows:
        stored = row["cost"]
        if _amount(stored) and stored > 0:
            total += stored
            continue
        priced = _price_of(row, prices) if tokens_known else None
        if priced is None:
            return UNKNOWN_COST
        total += priced
    return total


@dataclass
class SpendLimit:
    """Track a caller's explicit allowance on OpenCode, which has no CLI dollar flag.

    Streamed steps are deltas. The store includes the whole session, including title
    generation and any resume. Auxiliary calls such as marker extraction run separately.
    """
    cap: float
    model: str
    prices: Mapping = field(default_factory=load_prices)
    session_usd: float = 0.0
    auxiliary_usd: float = 0.0
    reason: str | None = None

    @property
    def total(self) -> float | None:
        return None if self.reason == "unknown-cost" else self.session_usd + self.auxiliary_usd

    def reconcile(self, cost: float | None) -> None:
        if not _amount(cost):
            self.reason = "unknown-cost"
            return
        self.session_usd = max(self.session_usd, cost)
        if self.reason is None and self.session_usd + self.auxiliary_usd >= self.cap:
            self.reason = "max-budget-usd"

    def add_call(self, cost: float | None) -> None:
        if not _amount(cost):
            self.reason = "unknown-cost"
            return
        self.auxiliary_usd += cost
        self.reconcile(self.session_usd)

    def observe(self, line: str) -> bool:
        """Stop on the first unpriced or limit-reaching completed step."""
        try:
            event = json.loads(line)
        except ValueError:
            return False
        if not isinstance(event, dict) or event.get("type") != "step_finish":
            return False
        part = event.get("part")
        if not isinstance(part, dict):
            self.reason = "unknown-cost"
            return True
        amount = part.get("cost")
        if amount is None or (_amount(amount) and amount == 0):
            tokens = part.get("tokens")
            tokens = tokens if isinstance(tokens, dict) else {}
            cache = tokens.get("cache")
            cache = cache if isinstance(cache, dict) else {}
            counts = {**tokens, "cache_read": cache.get("read"), "cache_write": cache.get("write")}
            row = {column: counts.get(key) for key, column in TOKEN_FIELDS.items()}
            row["model"] = self.model.partition("/")[2]
            amount = _price_of(row, self.prices)
        self.reconcile(self.session_usd + amount if _amount(amount) else None)
        return self.reason is not None


active_limit: ContextVar[SpendLimit | None] = ContextVar("opencode_spend_limit", default=None)


@contextmanager
def meter_calls(limit: SpendLimit | None):
    """Attribute only the helper calls of the current spawn, including any retries."""
    token = active_limit.set(limit)
    try:
        yield
    finally:
        active_limit.reset(token)


def _tokens(rows: Sequence[sqlite3.Row]) -> dict:
    """Summed token counts; a field any row leaves NULL is unknown (None), not 0."""
    return {field: None if any(r[column] is None for r in rows) else sum(r[column] for r in rows)
            for field, column in TOKEN_FIELDS.items()}


def _models(con: sqlite3.Connection, ids: Sequence[str]) -> list | None:
    marks = ",".join("?" for _ in ids)
    try:
        messages = con.execute(
            f"select data from {MESSAGE_TABLE} where type = ? and session_id in ({marks}) order by time_created, seq",
            (ASSISTANT_TYPE, *ids)
        ).fetchall()
    except sqlite3.Error:
        return None
    seen: list[str] = []
    for message in messages:
        try:
            data = json.loads(message["data"])
        except (TypeError, ValueError):
            continue
        model = _model_spelling(data.get("model")) if isinstance(data, dict) else None
        if model and model not in seen:
            seen.append(model)
    if not seen:
        return None
    return seen if ORDER_MODELS_BY_FIRST_USE else sorted(seen)


def usage_of(session_ids: Iterable[str], *, home: Path | str, missing: Iterable[str] = (),
             prices: Mapping | None = None, root: bool = True) -> Usage:
    """The usage of the given OpenCode sessions, each with its descendants when `SUM_CHILD_SESSIONS`.

    `missing` is the P6 record's missing list. Unknown for any session id the store does not hold. With
    `root` False the `child-session` item does not apply: a spawn's or a single call's own row does not
    rest on the parent link the way a root's sum does."""
    missing = set(missing)
    ids = [s for s in dict.fromkeys(session_ids) if s]
    if not ids or {"store", "schema"} & missing:
        return UNKNOWN
    if root and "child-session" in missing:
        return UNKNOWN
    con = _connect(home)
    if con is None:
        return UNKNOWN
    try:
        if not REQUIRED_COLUMNS <= {c[1] for c in con.execute(f"pragma table_info({USAGE_TABLE})")}:
            return UNKNOWN
        rows: list[sqlite3.Row] = []
        for session_id in ids:
            family = _family(con, session_id, SUM_CHILD_SESSIONS)
            if family is None:
                return UNKNOWN
            rows.extend(r for r in family if all(r["id"] != seen["id"] for seen in rows))
        tokens_known = "tokens" not in missing
        models = None if "per-message-model" in missing else _models(con, [r["id"] for r in rows])
    except sqlite3.Error:
        return UNKNOWN
    finally:
        con.close()
    return Usage(_cost(rows, load_prices() if prices is None else prices, tokens_known),
                 _tokens(rows) if tokens_known else None, models)


def root_session_ids(engine_session: str | None, host_binds: Sequence[Mapping] = ()) -> list[str]:
    """The OpenCode session ids that drove an engine session, in the order of its `host_binds`: the
    ids a binding file records for it, minus those the binds stamp as another host's, ordered as the
    binds list them (an id no bind names comes last)."""
    driving = engine_session_binding.harness_sessions_driving(engine_session or "")
    binds = [b for b in host_binds if isinstance(b, dict) and b.get("root_session_id")]
    foreign = {b["root_session_id"] for b in binds if b.get("host") != "opencode"}
    own = [b["root_session_id"] for b in binds if b.get("host") == "opencode" and b["root_session_id"] in driving]
    rest = sorted(s for s in driving if s not in own and s not in foreign)
    return list(dict.fromkeys(own + rest))


def root_usage(engine_session: str | None, host_binds: Sequence[Mapping] = (), *, home: Path | str | None = None,
               missing: Iterable[str] | None = None, prices: Mapping | None = None) -> Usage:
    ids = root_session_ids(engine_session, host_binds)
    return usage_of(ids, home=home or integration_data_home(),
                    missing=p6_missing() if missing is None else missing, prices=prices)


def spawn_session_ids(own_session: str | None, spawner_session: str | None) -> list[str]:
    """The child's OpenCode session ids: those that drove its own engine session, not its spawner's, and
    not the engine session itself (the engine binds its own id to itself; that is no OpenCode session)."""
    driving = engine_session_binding.harness_sessions_driving(own_session or "")
    spawner = set(engine_session_binding.harness_sessions_driving(spawner_session or ""))
    own = config_root.sanitize_session_id(own_session) if own_session else None
    return [s for s in driving if s not in spawner and s != own]


def spawn_usage(own_session: str | None, spawner_session: str | None, *, home: Path | str,
                missing: Iterable[str] | None = None, prices: Mapping | None = None) -> Usage:
    """The usage of one spawned child. Exactly one OpenCode session must be the child's: none, or more
    than one, is unknown (never a sum, never a pick)."""
    ids = spawn_session_ids(own_session, spawner_session)
    if len(ids) != 1:
        return UNKNOWN
    return usage_of(ids, home=home, missing=p6_missing() if missing is None else missing, prices=prices, root=False)


def call_usage(stdout: str | None, *, home: Path | str, missing: Iterable[str] | None = None,
               prices: Mapping | None = None) -> Usage:
    """The usage of one single-turn call, from the session id its own event stream carries."""
    session = session_id_from_events(stdout)
    if session is None:
        return UNKNOWN
    return usage_of([session], home=home, missing=p6_missing() if missing is None else missing, prices=prices,
                    root=False)


__all__ = [
    "SpendLimit", "active_limit", "meter_calls",
    "UNKNOWN_COST", "UNKNOWN", "Usage", "data_home", "load_prices", "p6_missing", "session_id_from_events",
    "usage_of", "root_session_ids", "root_usage", "spawn_session_ids", "spawn_usage", "call_usage",
]
