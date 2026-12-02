"""agent-report.py opencode-defects: what is open on the OpenCode host, in one list.

Difficulty removed: the OpenCode host's gaps sit in three stores read by three different tools —
difficulty records in the engine state, parity exemptions in each layer's hook table, refused
single calls and spawns in two ledgers — so nobody could say what was still open on the host
without reading all three.

The report lists exactly and in full:

1. the open difficulty records whose host is opencode (the active record of each session and the
   suspended ancestors under it; a record closed by `replan` is no longer open);
2. every exemption of Core's parity table and of each `--layer-root`'s `hook-parity.toml`, with its
   layer, reason and the gap it covers; a layer without a table is listed with no exemptions;
3. every `refused` row of the single-call ledger and the spawn-cost log, with site, reason and time.

Nothing is sampled or summarized away; a section with nothing open is an empty list.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

from lib import config_root, hook_parity
from lib.agent_report.common import LOG_DIR, SPAWN_COST_LOG, parse_ts_or_none, read_jsonl_rows
from lib.host_llm import LEDGER_NAME

OPENCODE_HOST = "opencode"
SINGLE_CALL_LOG = LOG_DIR / LEDGER_NAME
REFUSED = "refused"


def _iso(value) -> str | None:
    """A row's time as UTC ISO text: the single-call ledger writes epoch seconds, the spawn-cost log text."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp = dt.datetime.fromtimestamp(value, dt.timezone.utc)
    else:
        stamp = parse_ts_or_none(value if isinstance(value, str) else None)
        if stamp is None:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(session: str, task_id, record: dict, suspended: bool) -> dict:
    declaration = record.get("declaration") if isinstance(record.get("declaration"), dict) else {}
    return {"session": session, "task_id": task_id, "uid": record.get("uid"), "level": record.get("level"),
            "origin": record.get("origin"), "mismatch": declaration.get("mismatch"), "suspended": suspended}


def open_difficulties(state_dir: Path | None) -> list[dict]:
    """The open difficulty records with host opencode, by session id then record order."""
    found: list[dict] = []
    if state_dir is None or not state_dir.is_dir():
        return found
    for path in sorted(state_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        session = data.get("session_id") or path.stem
        task_id = data.get("task_id") if isinstance(data.get("task_id"), str) else None
        active = data.get("difficulty")
        stack = data.get("difficulty_stack")
        records = [(active, False)] if isinstance(active, dict) else []
        if isinstance(stack, list):
            records += [(r, True) for r in stack if isinstance(r, dict)]
        found.extend(_record(session, task_id, r, suspended) for r, suspended in records
                     if r.get("host") == OPENCODE_HOST)
    return found


def exemptions(layer_roots: list[Path]) -> list[dict]:
    """Every parity exemption of Core's table and of each layer root's table. A layer root with no
    table is one entry with `table` null and no exemption."""
    out: list[dict] = []
    tables = [("core", hook_parity.CORE_TABLE)] + [
        (str(root), root / hook_parity.TABLE_NAME) for root in layer_roots]
    for layer, table_path in tables:
        if not table_path.is_file():
            out.append({"layer": layer, "table": None, "script": None, "event": None, "reason": None,
                        "covers_gap": None})
            continue
        for row in hook_parity.load_table(table_path).get("row") or []:
            exempt = row.get("exempt")
            if exempt is None:
                continue
            out.append({"layer": layer, "table": str(table_path), "script": row.get("script"),
                        "event": row.get("event"), "reason": exempt.get("reason"),
                        "covers_gap": exempt.get("covers_gap")})
    return out


def _single_call_reason(row: dict) -> str | None:
    reason = row.get("reason")
    if isinstance(reason, dict):
        return ": ".join(str(reason[k]) for k in ("code", "detail") if reason.get(k))
    return reason if isinstance(reason, str) else None


def refusals(single_call_log: Path, spawn_log: Path) -> list[dict]:
    out: list[dict] = []
    for row in read_jsonl_rows(single_call_log, warn=False):
        if row.get("outcome") == REFUSED:
            out.append({"ledger": "single-call", "site": row.get("site"), "reason": _single_call_reason(row),
                        "ts": _iso(row.get("ts"))})
    for row in read_jsonl_rows(spawn_log, warn=False):
        if row.get("event") == REFUSED:
            out.append({"ledger": "spawn-cost", "site": f"spawn:{row.get('kind')}", "reason": row.get("reason"),
                        "ts": _iso(row.get("ts"))})
    return out


def report(state_dir: Path | None, layer_roots: list[Path], single_call_log: Path, spawn_log: Path) -> dict:
    return {"difficulties": open_difficulties(state_dir), "exemptions": exemptions(layer_roots),
            "refusals": refusals(single_call_log, spawn_log)}


def render_text(data: dict) -> str:
    lines = [f"Open difficulty records on {OPENCODE_HOST}: {len(data['difficulties'])}"]
    for d in data["difficulties"]:
        lines.append(f"  {d['session']} task {d['task_id']} {d['uid']} level {d['level']} ({d['origin']})"
                     f"{' suspended' if d['suspended'] else ''}: {d['mismatch']}")
    lines.append(f"Parity exemptions: {sum(1 for e in data['exemptions'] if e['script'] is not None)}")
    for e in data["exemptions"]:
        if e["script"] is None:
            lines.append(f"  {e['layer']}: no parity table")
            continue
        lines.append(f"  {e['layer']}: {e['script']} {e['event']} - {e['reason']} (covers gap: {e['covers_gap']})")
    lines.append(f"Refused calls and spawns: {len(data['refusals'])}")
    for r in data["refusals"]:
        lines.append(f"  {r['ts']} {r['ledger']} {r['site']}: {r['reason']}")
    return "\n".join(lines) + "\n"


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent-report.py opencode-defects",
        description="What is open on the OpenCode host: its open difficulty records, every parity "
                    "exemption of Core's table and of each given layer's table, and every refused "
                    "single call or spawn.")
    parser.add_argument("--json", action="store_true", help="print the lists as JSON")
    parser.add_argument("--layer-root", action="append", type=Path, default=[], metavar="DIR",
                        help="a layer whose hook-parity.toml is listed beside Core's (repeatable)")
    parser.add_argument("--state-dir", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--single-call-log", type=Path, default=SINGLE_CALL_LOG, help=argparse.SUPPRESS)
    parser.add_argument("--spawn-log", type=Path, default=SPAWN_COST_LOG, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    state_dir = args.state_dir if args.state_dir is not None else config_root.agentctl_state_dir()
    data = report(state_dir, args.layer_root, args.single_call_log, args.spawn_log)
    sys.stdout.write(json.dumps(data, indent=2) + "\n" if args.json else render_text(data))
    return 0
