"""The per-Core-version report over the telemetry record, and the readers it is built from.

Every reader opens only the record (read-only): no transcript, no engine state file. The view
`agent-report.py core-version` groups tasks by the Core HEAD their opening session ran on and,
per weight class, reports convergence (replans, review rounds, effort fires), reliability
(verify-final red rate and flakes) and resources (minutes, tokens, spend). Beside the shares it
counts the record's losses and the contours no task owns; per mechanism it joins each event to
the one elementary registry entry holding its source key and rolls the count up to composites.

`--task T` adds the self cost of one task: recorder overhead beside its bound, landing minutes
over per-PR landing intervals and land-branch attempts; `--check-self-cost` fails unless all of
them are present and every self-measurement entry fired over the task's sessions.

`--cutoff T` reads the view at the analysis cutoff T: a head's rows then hold exactly the epochs
whose own end (`tasks.ended_at`) lies at or before T, each under the weight class its task row
holds. An act recorded later under such an epoch reopens nothing; an epoch still open at T, one
ended after T and one whose end is recorded without its time are counted apart, never in a row.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime

from lib import config_root, transcript_cost
from lib.telemetry import emit, importer, live, phases, store, sync, tables

DIAGNOSING = "DIAGNOSING"
DIFFICULTY_EXITS = ("replan", "unblock", "reset")
RECORDER_BOUND_MS = 250.0
REPORT_SOURCE = "telemetry:report"
SELF_COST_ENTRIES = ("telemetry:recorder", "telemetry:sync", "telemetry:report",
                     "land:start", "land:attempt", "land:landed")
UNKNOWN_HEAD = "unknown"


def _fields(raw) -> dict:
    return phases._fields(raw)


def _task_key(row) -> tuple:
    return (row[0], row[1], row[2])


def _is_red(fields: dict) -> bool:
    return fields.get("exit") not in (0, None)


# --- readers ----------------------------------------------------------------------------

def task_event_rows(conn, key: tuple, continued=None) -> list:
    """(event_id, session_id, kind, source_key, provenance, time, fields) of the task's events.
    `continued` is the map of sync.continued_by; a caller that leaves it out pays one read of the
    continuation events for this task alone."""
    ids = sync.events_of_task(conn, *key, continued)
    rows = []
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows += conn.execute(
            "SELECT event_id, session_id, kind, source_key, provenance, time, fields FROM events "
            f"WHERE event_id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
    return sorted(((r[0], r[1], r[2], r[3], r[4], r[5], _fields(r[6])) for r in rows), key=lambda r: r[5])


def _spend(conn, key: tuple) -> float:
    return sum(transcript_cost.token_cost(
        {"input_tokens": r[0] or 0, "output_tokens": r[1] or 0,
         "cache_creation_input_tokens": r[2] or 0, "cache_read_input_tokens": r[3] or 0}, r[4])
        for r in conn.execute(
            "SELECT input_tokens, output_tokens, cache_write_tokens, cache_read_tokens, model FROM token_usage "
            "WHERE task_origin = ? AND task_id = ? AND task_epoch = ?", key))


def _minutes(events: list) -> float:
    stamps = [phases._ms(e[5]) for e in events if phases._ms(e[5]) is not None]
    return (max(stamps) - min(stamps)) / 60000.0 if stamps else 0.0


def tasks_with_events(conn, include_synthetic: bool = False) -> "list[tuple[dict, list]]":
    """(tasks() row, its task_event_rows) per task: one pass over the record that a caller
    needing both tasks() and difficulties() hands to difficulties(task_events=...)."""
    out = []
    continued = sync.continued_by(conn)
    for row in conn.execute("SELECT origin, task_id, epoch, status, weight_class, synthetic FROM tasks "
                            "ORDER BY opened_at, task_id").fetchall():
        if row[5] and not include_synthetic:
            continue
        key = _task_key(row)
        events = task_event_rows(conn, key, continued)
        out.append(({
            "task": key, "weight_class": row[4],
            "status": "RESOLVED" if row[3] == "resolved" else "AMBIGUOUS" if row[3] == sync.AMBIGUOUS else "open",
            "last_event_at": events[-1][5] if events else None,
            "minutes": _minutes(events),
            "spend_usd": _spend(conn, key),
            "replans": sum(1 for e in events if e[2] == "command" and e[6].get("command") == "replan"
                           and e[6].get("outcome") == "ok"),
            "synthetic": bool(row[5]),
        }, events))
    return out


def tasks(conn, include_synthetic: bool = False) -> list:
    """One dict per task row: key, weight_class, status (RESOLVED or open), last_event_at,
    minutes, spend_usd (each token row priced by its own model), replans, synthetic."""
    return [task for task, _ in tasks_with_events(conn, include_synthetic)]


def _cause(row) -> dict:
    return {"category": row["cause_category"], "machinery_induced": row["machinery_induced"],
            "mechanism": row["mechanism"], "functional_place": row["functional_place"],
            "mechanism_basis": row["mechanism_basis"], "place_basis": row["place_basis"],
            "interval_unknown": row["interval_unknown"], "imported": row["imported"]}


def _causes_by_slot(conn) -> dict:
    """(session, difficulty index) -> cause, live causes by their own slot, imported ones by
    their alignment."""
    cursor = conn.execute("SELECT * FROM causes")
    names = [d[0] for d in cursor.description]
    slots, unaligned = {}, []
    for values in cursor.fetchall():
        row = dict(zip(names, values))
        if row["imported"]:
            if row["alignment_session"] is None:
                unaligned.append(row)
                continue
            slot = (row["alignment_session"], row["alignment_difficulty_index"])
        else:
            slot = (row["session"], row["difficulty_index"])
        slots[slot] = row
    return {"slots": slots, "unaligned": unaligned}


def _entry_route(prior: list, entry: tuple) -> str:
    if entry[6].get("node_before") == "PLAN_READY":
        return "review_cycle"
    for event in reversed(prior):
        if event[2] == "command":
            break
        if event[3] == "gate:effort_fire" and event[6].get("outcome") != "pass":
            return "effort_fire"
    return "failed_stage"


def difficulties(conn, include_synthetic: bool = False, task_events: "list | None" = None) -> list:
    """One dict per difficulty, read from the command events' node transitions: an entry into
    DIAGNOSING opens one, the next command leaving it closes it. The cause is the one filed for
    the same (session, 0-based difficulty ordinal); an imported cause aligned to no difficulty
    is its own row, keyed by its cause id, with only the cause set. `task_events` is a
    tasks_with_events() result already read (include_synthetic is then not consulted)."""
    causes = _causes_by_slot(conn)
    out = []
    if task_events is None:
        task_events = tasks_with_events(conn, include_synthetic)
    for task, events in task_events:
        ordinal: dict = {}
        open_by_session: dict = {}
        for index, event in enumerate(events):
            if event[2] != "command":
                continue
            before, after, session = event[6].get("node_before"), event[6].get("node_after"), event[1]
            if after == DIAGNOSING and before != DIAGNOSING:
                number = ordinal.get(session, 0)
                ordinal[session] = number + 1
                cause = causes["slots"].get((session, number))
                row = {"difficulty": f"{session}#{number}", "task": task["task"], "entry_at": event[5],
                       "entry_route": _entry_route([e for e in events[:index] if e[1] == session], event),
                       "exit_at": None, "exit_kind": None, "cause": _cause(cause) if cause else None}
                open_by_session[session] = row
                out.append(row)
            elif before == DIAGNOSING and after != DIAGNOSING and session in open_by_session:
                row = open_by_session.pop(session)
                row["exit_at"] = event[5]
                command = event[6].get("command")
                row["exit_kind"] = command if command in DIFFICULTY_EXITS else None
    for cause in causes["unaligned"]:
        out.append({"difficulty": cause["cause_id"], "task": None, "entry_at": None, "entry_route": None,
                    "exit_at": None, "exit_kind": None, "cause": _cause(cause)})
    return out


def task_session_ids(conn, key: tuple) -> list:
    sessions = {r[0] for r in conn.execute(
        "SELECT session_id FROM sessions WHERE task_origin = ? AND task_id = ? AND task_epoch = ?", key)}
    opener = conn.execute("SELECT session_id FROM events WHERE event_id = ?", (key[2],)).fetchone()
    if opener:
        sessions.add(opener[0])
    return sorted(sessions)


def sessions(conn, task: tuple) -> list:
    """The task's sessions as dicts of their session-row columns (session_id only when no row)."""
    out = []
    for session in task_session_ids(conn, task):
        cursor = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session,))
        values = cursor.fetchone()
        out.append(dict(zip([d[0] for d in cursor.description], values)) if values else {"session_id": session})
    return out


def events(conn, task: tuple, kinds=None) -> list:
    """The task's events as dicts (fields decoded), oldest first; `kinds` filters by kind."""
    names = ("event_id", "session_id", "kind", "source_key", "provenance", "time", "fields")
    return [dict(zip(names, e)) for e in task_event_rows(conn, task) if kinds is None or e[2] in kinds]


# --- the core-version view ----------------------------------------------------------------

def _head(conn, key: tuple) -> str:
    opener = conn.execute("SELECT session_id FROM events WHERE event_id = ?", (key[2],)).fetchone()
    candidates = ([opener[0]] if opener else []) + task_session_ids(conn, key)
    for session in candidates:
        row = conn.execute("SELECT core_head FROM sessions WHERE session_id = ?", (session,)).fetchone()
        if row and row[0]:
            return row[0]
    return UNKNOWN_HEAD


def epochs_ended_by(conn, cutoff_ms: int) -> "tuple[set, dict]":
    """(keys of the epochs that ended by `cutoff_ms`, counts of the other task rows). An epoch
    ends where its task row says it did: an act recorded later under it reopens nothing. An
    epoch still open at the cutoff and one ended after it are counted apart, and so is one whose
    end is recorded without its time, which no cutoff can place."""
    ended, apart = set(), {"open_at_cutoff": 0, "ended_later": 0, "ended_without_time": 0}
    for origin, task_id, epoch, status, stamp in conn.execute(
            "SELECT origin, task_id, epoch, status, ended_at FROM tasks"):
        moment = phases._ms(stamp)
        if moment is None:
            apart["open_at_cutoff" if status == "open" else "ended_without_time"] += 1
        elif moment <= cutoff_ms:
            ended.add((origin, task_id, epoch))
        else:
            apart["ended_later"] += 1
    return ended, apart


def _flakes(checks: list) -> int:
    """(check, plan digest, code ref) groups where a red is later followed by a green, once each."""
    seen_red, flaky = set(), set()
    for fields in checks:
        group = (fields.get("check"), fields.get("plan_digest"), fields.get("code_ref"))
        if _is_red(fields):
            seen_red.add(group)
        elif group in seen_red:
            flaky.add(group)
    return len(flaky)


def _registry() -> "tuple[dict, dict]":
    """(source key -> elementary entry, entry -> its composites, transitively)."""
    members = {n: m for n, m in tables.load("registry").members.items() if m.retired_since is None}
    by_key = {}
    for name, member in members.items():
        if member.attrs.get("kind") == "elementary":
            for key in member.attrs.get("source_keys") or ():
                by_key.setdefault(key, name)
    parents = {}
    for name in members:
        seen, stack = [], list(members[name].attrs.get("part_of") or ())
        while stack:
            parent = stack.pop()
            if parent not in seen and parent in members:
                seen.append(parent)
                stack += members[parent].attrs.get("part_of") or ()
        parents[name] = seen
    return by_key, parents


def _mechanisms(task_events: list, registry) -> dict:
    by_key, parents = registry
    out: dict = {}
    for event in task_events:
        entry = by_key.get(event[3])
        if entry is None:
            continue
        for name in [entry] + parents[entry]:
            slot = out.setdefault(name, {"events": 0, "decisions": 0, "minutes": 0.0})
            slot["events"] += 1
            slot["decisions"] += event[2] == "decision"
            duration = event[6].get("duration_s")
            if isinstance(duration, (int, float)):
                slot["minutes"] += duration / 60.0
    return out


def unresolved_source_keys(conn, registry=None) -> "tuple[dict, dict]":
    """({live source key: count}, {imported source key: count}) of events no elementary entry
    holds."""
    by_key = (registry or _registry())[0]
    live_keys, imported_keys = {}, {}
    for source_key, provenance, count in conn.execute(
            "SELECT source_key, provenance, COUNT(*) FROM events GROUP BY source_key, provenance"):
        if source_key in by_key:
            continue
        target = live_keys if provenance == "live" else imported_keys
        target[source_key] = target.get(source_key, 0) + count
    return live_keys, imported_keys


CORE_LAYER = "core"
FOREIGN_HOOK = "foreign_hook"
TEST_RUN = "test_run"
TEST_LEAK_PREFIX = "test_leak:"
PRE_FIX_WRITER_TEST_RUN = "pre_fix_writer:test_run"
# The manual scale measurement of 2026-11-08 wrote these rows into the live record under source
# key "test", without the structural `test` field; they are a counted loss pinned to exactly
# those rows (read from the live record), never a rule for the key.
SCALE_MEASUREMENT_KEY = "test"
SCALE_MEASUREMENT_LOSS = "scale_measurement:test"
SCALE_MEASUREMENT_WINDOW = ("2026-11-01T00:00:00.000000+00:00", "2026-11-01T01:23:20.000000+00:00")
SCALE_MEASUREMENT_ROWS = 5481
# A judge runner of another task, run from a fork of this code older than the writer marker, wrote
# these rows into the live record under source key "judge:method_statement". Like the scale
# measurement, they are a counted loss pinned to exactly those rows, never a rule for the key.
FOREIGN_JUDGE_KEY = "judge:method_statement"
FOREIGN_JUDGE_LOSS = "foreign_judge_residual:judge:method_statement"
FOREIGN_JUDGE_WINDOW = ("2026-12-08T07:58:10.864006+00:00", "2026-12-14T20:02:39.119172+00:00")
FOREIGN_JUDGE_ROWS = 333


def _foreign_hook_name(source_key: str, layer, mechanism) -> "str | None":
    """The hook name of a row a non-Core layer's dispatcher wrote: its explicit layer is not
    Core and its key is hook:<layer>:<name>."""
    if not isinstance(layer, str) or not layer or layer == CORE_LAYER or not isinstance(mechanism, str):
        return None
    prefix = f"{layer}:"
    if not mechanism.startswith(prefix) or source_key != f"hook:{mechanism}":
        return None
    return mechanism[len(prefix):]


def _failure(cls: str, source_key: str, test_run: bool, epoch, marked: bool) -> dict:
    return {"class": cls, "source_key": source_key, "test_run": test_run, "epoch": epoch,
            "writer_attribute": marked}


def _later(a, b):
    return b if a is None or (b is not None and b > a) else a


def _test_run_rows(conn, keys: set, bound, out: dict) -> None:
    """A test run's rows of the unresolved `keys`: a row its fixed writer marked fails whatever its
    time; an unmarked row before the bound is the named loss test_leak:<key>; one at or after it
    was written by a process still running the pre-fix code."""
    failing: dict = {}
    for source_key, moment, marked in conn.execute(
            "SELECT source_key, time, json_extract(fields, '$.writer_marker') IS NOT NULL FROM events "
            "WHERE provenance = 'live' AND json_extract(fields, '$.test') = 1"):
        if source_key not in keys:
            continue
        when = sync.parse_time(moment)
        if marked or bound is None or when is None:
            latest, marked_any = failing.get(source_key, (None, False))
            failing[source_key] = (_later(latest, moment), marked_any or bool(marked))
            continue
        name = f"{TEST_LEAK_PREFIX}{source_key}" if when < bound else PRE_FIX_WRITER_TEST_RUN
        slot = out["excused"].setdefault(name, {})
        slot[source_key] = slot.get(source_key, 0) + 1
    for source_key, (latest, marked_any) in sorted(failing.items()):
        cls = "test_run_marked" if marked_any else "test_run_unbounded"
        out["failures"].append(_failure(cls, source_key, True, latest, marked_any))


def _scale_measurement_rows(group: dict, out: dict) -> None:
    """The pinned loss holds only while every row lies in the measured window and no row is added."""
    first, last = (sync.parse_time(t) for t in SCALE_MEASUREMENT_WINDOW)
    earliest, latest = sync.parse_time(group["earliest"]), sync.parse_time(group["latest"])
    if earliest is None or latest is None or earliest < first or latest > last:
        out["failures"].append(_failure("outside_pinned_window", SCALE_MEASUREMENT_KEY, False, group["latest"], False))
    elif group["count"] > SCALE_MEASUREMENT_ROWS:
        out["failures"].append(_failure("above_pinned_count", SCALE_MEASUREMENT_KEY, False, group["latest"], False))
    else:
        out["excused"][SCALE_MEASUREMENT_LOSS] = group["count"]


def _foreign_judge_rows(group: dict, out: dict) -> None:
    """The pinned residual holds only while every row lies in its window, both edges inclusive,
    and no row is added above the pinned count."""
    window = tuple(sync.parse_time(t) for t in FOREIGN_JUDGE_WINDOW)
    rows = tuple(sync.parse_time(group[key]) for key in ("earliest", "latest"))
    if None in rows or rows[0] < window[0] or rows[1] > window[1]:
        out["failures"].append(_failure("outside_pinned_window", FOREIGN_JUDGE_KEY, False, group["latest"], False))
    elif group["count"] > FOREIGN_JUDGE_ROWS:
        out["failures"].append(_failure("above_pinned_count", FOREIGN_JUDGE_KEY, False, group["latest"], False))
    else:
        out["excused"][FOREIGN_JUDGE_LOSS] = group["count"]


def classify_unresolved(conn, unresolved: dict, bound=None) -> dict:
    """The live rows of `unresolved` source keys, by class, in this order: a row its writer
    flagged as a test run (the structural `test` field, never the key) is read by _test_run_rows;
    a row of another layer's hook resolves as foreign_hook, named per layer; the pinned scale
    measurement is its counted loss, and the pinned judge rows of another task's runner are
    theirs; every other row fails as unresolved. One scan of the record groups the rows; the
    test-run rows take a second."""
    out = {"failures": [], "excused": {}, FOREIGN_HOOK: {}}
    if not unresolved:
        return out
    keys = set(unresolved)
    test_run_keys, plain, scale, foreign = set(), {}, None, None
    for source_key, test, layer, mechanism, marked, count, earliest, latest in conn.execute(
            "SELECT source_key, json_extract(fields, '$.test'), json_extract(fields, '$.layer'), "
            "json_extract(fields, '$.mechanism'), json_extract(fields, '$.writer_marker') IS NOT NULL, "
            "COUNT(*), MIN(time), MAX(time) FROM events WHERE provenance = 'live' GROUP BY 1, 2, 3, 4, 5"):
        if source_key not in keys:
            continue
        if test == 1:
            test_run_keys.add(source_key)
            continue
        name = _foreign_hook_name(source_key, layer, mechanism)
        if name is not None:
            names = out[FOREIGN_HOOK].setdefault(layer, {})
            names[name] = names.get(name, 0) + count
            continue
        if source_key == SCALE_MEASUREMENT_KEY and test is None and layer is None:
            scale = scale or {"count": 0, "earliest": None, "latest": None}
            scale["count"] += count
            scale["earliest"] = earliest if scale["earliest"] is None else min(scale["earliest"], earliest)
            scale["latest"] = _later(scale["latest"], latest)
            continue
        if source_key == FOREIGN_JUDGE_KEY and test is None and layer is None:
            foreign = foreign or {"count": 0, "earliest": None, "latest": None}
            foreign["count"] += count
            foreign["earliest"] = earliest if foreign["earliest"] is None else min(foreign["earliest"], earliest)
            foreign["latest"] = _later(foreign["latest"], latest)
            continue
        latest_so_far, marked_any = plain.get(source_key, (None, False))
        plain[source_key] = (_later(latest_so_far, latest), marked_any or bool(marked))
    if test_run_keys:
        _test_run_rows(conn, test_run_keys, bound, out)
    for source_key, (latest, marked_any) in sorted(plain.items()):
        out["failures"].append(_failure("unresolved", source_key, False, latest, marked_any))
    if scale is not None:
        _scale_measurement_rows(scale, out)
    if foreign is not None:
        _foreign_judge_rows(foreign, out)
    return out


def _row(group: list, all_tasks: int) -> dict:
    totals = {"tasks": len(group), "replans": 0, "review_rounds": 0, "effort_fires": 0,
              "verify_red": 0, "verify_green": 0, "flakes": 0, "minutes": 0.0, "spend_usd": 0.0,
              "tokens": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}}
    for item in group:
        for name in ("replans", "review_rounds", "effort_fires", "verify_red", "verify_green", "flakes"):
            totals[name] += item[name]
        totals["minutes"] += item["minutes"]
        totals["spend_usd"] += item["spend_usd"]
        for name, value in item["tokens"].items():
            totals["tokens"][name] += value
    checks = totals["verify_red"] + totals["verify_green"]
    totals["verify_red_rate"] = totals["verify_red"] / checks if checks else None
    count = len(group)
    totals["share_of_head_tasks"] = count / all_tasks
    totals["per_task"] = {name: totals[name] / count for name in
                          ("replans", "review_rounds", "effort_fires", "flakes", "minutes", "spend_usd")}
    totals["per_task"]["tokens"] = sum(totals["tokens"].values()) / count
    return totals


def _task_measures(conn, task: dict, task_events: list) -> dict:
    commands = [e for e in task_events if e[2] == "command" and e[6].get("outcome") == "ok"]
    checks = [e[6] for e in task_events if e[2] == "check"]
    tokens = conn.execute(
        "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), COALESCE(SUM(cache_read_tokens), 0), "
        "COALESCE(SUM(cache_write_tokens), 0) FROM token_usage WHERE task_origin = ? AND task_id = ? AND task_epoch = ?",
        task["task"]).fetchone()
    return {
        "replans": task["replans"],
        "review_rounds": sum(1 for e in commands if e[6].get("command") == "plan-review"),
        "effort_fires": sum(1 for e in task_events if e[3] == "gate:effort_fire" and e[6].get("outcome") != "pass"),
        "verify_red": sum(1 for f in checks if _is_red(f)),
        "verify_green": sum(1 for f in checks if f.get("exit") == 0),
        "flakes": _flakes(checks),
        "minutes": task["minutes"], "spend_usd": task["spend_usd"],
        "tokens": dict(zip(("input", "output", "cache_read", "cache_write"), tokens)),
    }


def _cause_counts(conn, session_ids: set) -> "tuple[dict, dict]":
    by_category, by_place = {}, {}
    for session, aligned, category, place in conn.execute(
            "SELECT session, alignment_session, cause_category, functional_place FROM causes"):
        if (aligned or session) in session_ids:
            by_category[category] = by_category.get(category, 0) + 1
            by_place[place] = by_place.get(place, 0) + 1
    categories = tables.load("categories").members
    places = tables.load("places").members
    return ({name: by_category.get(name, 0) for name in categories},
            {name: by_place.get(name, 0) for name in places})


def losses(conn) -> dict:
    counted = {mode: 0 for mode in sorted(importer.COUNTED_MODES)}
    for mode, count in conn.execute("SELECT loss_mode, SUM(count) FROM losses GROUP BY loss_mode"):
        if mode in counted:
            counted[mode] += count or 0
    return {"counted": counted, "uncounted_modes": sorted(importer._uncounted_modes())}


def unattributed_acts(conn, epochs=None) -> dict:
    """The events that are the work of no task row, by the reason the record holds. An event that
    names the epoch of a task row in its fields and is not its work (sync.unbound_acts) is an act
    of a root recorded after the epoch's end, an act of a session that never validly attached to
    the epoch, or one the record cannot place on either side of an end for want of its time; the
    last keeps the epoch it names and is only counted. An event of a root that names no epoch and
    that the root's own acts of attachment place on no row (sync.unbound_session_acts), such as
    the record of the session itself written before its first opening, is counted under the epoch
    its session row names, and in every reading when the session row names none: no epoch holds
    the acts of a root that attached itself to no task. Over the epochs of `epochs` when given,
    else over every task row of the record."""
    acts = dict.fromkeys(sync.REASONS, 0)
    for epoch, ended_at in conn.execute("SELECT epoch, ended_at FROM tasks"):
        if epochs is None or epoch in epochs:
            for reason in sync.unbound_acts(conn, epoch, ended_at).values():
                acts[reason] += 1
    for session, epoch in conn.execute(
            "SELECT session_id, task_epoch FROM sessions WHERE parent_session IS NULL"):
        if epochs is None or epoch is None or epoch in epochs:
            for reason in sync.unbound_session_acts(conn, session).values():
                acts[reason] += 1
    return acts


def core_version(conn, include_synthetic: bool = False, cutoff_ms: "int | None" = None) -> dict:
    """The view over every task of the record or, with `cutoff_ms`, over the epochs that ended
    by it alone (see epochs_ended_by); the measures of a counted epoch keep all its recorded
    acts, and the report then names the cutoff and the rows it left out."""
    registry = _registry()
    heads: dict = {}
    synthetic = 0
    viewed = set()
    apart = None
    for task, task_events in tasks_with_events(conn, include_synthetic):
        if cutoff_ms is not None:
            if apart is None:
                ended, apart = epochs_ended_by(conn, cutoff_ms)
            if task["task"] not in ended:
                continue
        synthetic += task["synthetic"]
        viewed.add(task["task"][2])
        head = heads.setdefault(_head(conn, task["task"]), {"tasks": [], "events": [], "sessions": set()})
        head["tasks"].append({**_task_measures(conn, task, task_events), "weight_class": task["weight_class"]})
        head["events"] += task_events
        head["sessions"].update(task_session_ids(conn, task["task"]))
    out_heads = []
    for name, head in sorted(heads.items()):
        classes: dict = {}
        for item in head["tasks"]:
            classes.setdefault(item["weight_class"] or "unclassified", []).append(item)
        by_category, by_place = _cause_counts(conn, head["sessions"])
        out_heads.append({
            "head": name,
            "rows": {wc: _row(group, len(head["tasks"])) for wc, group in sorted(classes.items())},
            "causes_per_category": by_category, "causes_per_place": by_place,
            "mechanisms": _mechanisms(head["events"], registry),
        })
    unresolved, imported_unresolved = unresolved_source_keys(conn, registry)
    return {"heads": out_heads, "losses": losses(conn),
            "unattributed_contours": sync.unattached_contour_count(conn),
            "unattributed_acts": unattributed_acts(conn, viewed),
            "unresolved_source_keys": unresolved, "imported_unresolved_source_keys": imported_unresolved,
            "synthetic_tasks_counted": synthetic,
            **({"cutoff": {"analysis_cutoff_ms": cutoff_ms, **apart}} if cutoff_ms is not None else {})}


# --- one task's self cost -------------------------------------------------------------------

def self_cost(conn, task_id: str) -> dict:
    """Recorder overhead, landing minutes, landing intervals and land attempts of every epoch of
    `task_id`, and the event count of each self-measurement entry over the task's sessions."""
    keys = [_task_key(r) for r in conn.execute(
        "SELECT origin, task_id, epoch FROM tasks WHERE task_id = ?", (task_id,))]
    session_ids = sorted({s for key in keys for s in task_session_ids(conn, key)})
    rows = []
    for start in range(0, len(session_ids), 500):
        chunk = session_ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        rows += conn.execute(
            f"SELECT kind, source_key, time, fields FROM events WHERE session_id IN ({marks}) "
            f"OR json_extract(fields, '$.session') IN ({marks})", chunk + chunk).fetchall()
    rows = [(r[0], r[1], r[2], _fields(r[3])) for r in rows]
    overhead_ms = sum(f.get("recorder_s") or 0 for k, _, _, f in rows if k == "command") * 1000.0
    intervals = phases.landing_intervals(
        [{"source_key": s, "time": t, "task": f.get("task_epoch"), "branch": f.get("branch")}
         for k, s, t, f in rows if k == "landing"])
    landing_ms = sum(i["end"] - i["start"] for i in intervals if i["start"] is not None and i["end"] is not None)
    entries = {name: sum(1 for _, s, _, _ in rows if s == name) for name in SELF_COST_ENTRIES}
    return {"task_id": task_id, "epochs": len(keys), "sessions": session_ids,
            "recorder_overhead_ms": overhead_ms, "recorder_bound_ms": RECORDER_BOUND_MS,
            "landing_minutes": landing_ms / 60000.0, "landing_intervals": len(intervals),
            "land_attempts": sum(1 for _, s, _, _ in rows if s == "land:attempt"),
            "entry_events": entries}


def self_cost_failures(cost: dict, min_land_attempts: int, min_landing_intervals: int) -> list:
    failures = []
    if not cost["recorder_overhead_ms"] > 0:
        failures.append("no recorder overhead")
    if not cost["landing_minutes"] > 0:
        failures.append("no landing minutes")
    if cost["land_attempts"] < min_land_attempts:
        failures.append(f"land attempts {cost['land_attempts']} < {min_land_attempts}")
    if cost["landing_intervals"] < min_landing_intervals:
        failures.append(f"landing intervals {cost['landing_intervals']} < {min_landing_intervals}")
    failures += [f"no events of {name}" for name, count in cost["entry_events"].items() if not count]
    return failures


# --- check-events: every engine act has its event row ---------------------------------------

EVENT_MATCH_SLACK_S = 2.0


def agentctl_command_keys() -> frozenset:
    """The act key of every agentctl verb, read from the CLI's own parser."""
    from agentctl import cli
    subparsers = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    return frozenset(live.act_key(verb) for verb in subparsers.choices)


def _covering_windows(conn, session: str, covering_keys: "frozenset | None" = None) -> list:
    """The (key, start, end) ms windows of the session's live command rows: every live row whose
    normalized source key names an agentctl verb (agentctl_command_keys() by default, a drive row
    among them) spans the whole command that wrote it, its time ending the window and its
    duration_s, read with the pool's convention (0.0 when absent or non-numeric), opening it."""
    if conn is None:
        return []
    covering_keys = agentctl_command_keys() if covering_keys is None else covering_keys
    windows = []
    for source_key, moment, raw in conn.execute(
            "SELECT source_key, time, fields FROM events WHERE session_id = ? AND provenance = 'live'", (session,)):
        if live.normalized_source_key(source_key) not in covering_keys:
            continue
        end = phases._ms(moment)
        duration = _fields(raw).get("duration_s")
        if end is None:
            continue
        windows.append((live.normalized_source_key(source_key),
                        end - (duration if isinstance(duration, (int, float)) else 0.0) * 1000.0, end))
    return windows


# History records that are the only entry a command left. A command's own entry names its verb, but
# a recording attempt a later gate blocks, a dispatch refused before its child ran and a run of the
# final verification are logged under names of their own; by the verb alone no act is read for
# them, though the command ran and its live row was written.
_ALONE_RECORDS = {"record_result_attempt": "record-result", "dispatch_refused": "dispatch",
                  "verify_final_run": "verify-final"}


def _alone_record(event: str, entry: dict, history: list, index: int, command_keys: frozenset) -> "str | None":
    """The act key of the history record at `index` when it is the only entry its command left, and
    None when the command's own entry holds it or when it is no such record. A recording attempt
    is held by the result that completes it, of the same stage and before the session's next
    attempt; a refused dispatch by the dispatch that ran and was refused immediately before it,
    both written by one invocation. A run of the final verification stands alone."""
    verb = _ALONE_RECORDS.get(event)
    if verb is None or live.act_key(verb) not in command_keys:
        return None
    if event == "record_result_attempt":
        end = next((n for n in range(index + 1, len(history)) if history[n].get("event") == event), len(history))
        held = any(later.get("event") == "record_result" and later.get("stage") == entry.get("stage")
                   for later in history[index + 1:end])
    else:
        before = history[index - 1] if index else {}
        held = (event == "dispatch_refused" and before.get("event") == "dispatch"
                and before.get("stage") == entry.get("stage"))
    return None if held else live.act_key(verb)


def _engine_acts(task_sessions: list, command_keys: "frozenset | None" = None) -> list:
    """(session, act, ms) of every engine-history command and gate evaluation of the sessions. A
    history entry is a command act when its event names an agentctl verb; the entries a verb logs
    about its own steps (an attempt, a verdict, a carried review) are not separate acts, but a record
    that is the only entry its command left is one (_alone_record): a partial start or a refusal is
    an act of the command that made it. Every history command act is returned — an act another
    command's live row already performed (a step a containing command absorbed) is told from a real
    missing act by check_events' covered classification, not dropped here. The gate evaluations are
    always acts."""
    command_keys = agentctl_command_keys() if command_keys is None else command_keys
    acts = []
    for session in task_sessions:
        try:
            data = json.loads((config_root.agentctl_state_dir() / f"{session}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        history = data.get("history") if isinstance(data, dict) else None
        history = [entry for entry in history if isinstance(entry, dict)] if isinstance(history, list) else []
        for index, entry in enumerate(history):
            event = entry.get("event")
            if not event:
                continue
            key = live.act_key(event)
            if key not in command_keys:
                key = _alone_record(event, entry, history, index, command_keys)
                if key is None:
                    continue
            acts.append((session, key, phases._ms(entry.get("ts"))))
    from . import gate_index
    for row in gate_index.rows(config_root.agentctl_gate_log(), set(task_sessions)):
        if row.get("gate"):
            acts.append((row["session"], f"gate:{row['gate']}", phases._ms(row.get("ts"))))
    return acts


def task_sessions_of(conn, task_id: str) -> list:
    keys = [_task_key(r) for r in conn.execute("SELECT origin, task_id, epoch FROM tasks WHERE task_id = ?", (task_id,))]
    return sorted({s for key in keys for s in task_session_ids(conn, key)})


class KnownLossError(ValueError):
    """A known-loss file that cannot excuse anything as written: the check refuses it."""


def read_known_losses(entries, bound_ms: "int | None") -> list:
    """The entries of a known-loss file, each naming one act (session, act key, ts) lost for a
    stated cause before `bound_ms`. Every entry must hold all four, and its ts must fall before the
    bound, so the file names only losses that happened before the fix that closed them."""
    if bound_ms is None:
        raise KnownLossError("known losses need a bound (--known-losses-until or --known-losses-until-landing)")
    if not isinstance(entries, list):
        raise KnownLossError("known losses: `entries` is not a list")
    losses = []
    for entry in entries:
        entry = entry if isinstance(entry, dict) else {}
        cause = entry.get("cause")
        ms = phases._ms(entry.get("ts"))
        if not isinstance(cause, str) or not cause.strip():
            raise KnownLossError(f"known loss without a cause: {entry}")
        if not entry.get("session") or not entry.get("act") or ms is None:
            raise KnownLossError(f"known loss without session, act or ts: {entry}")
        if ms >= bound_ms:
            raise KnownLossError(f"known loss at or after the bound: {entry}")
        losses.append({"session": entry["session"], "act": live.normalized_source_key(entry["act"]),
                       "time_ms": ms, "cause": cause.strip()})
    return losses


def _known_loss_for(losses: list, session: str, source_key: str, ms) -> "dict | None":
    slack = EVENT_MATCH_SLACK_S * 1000.0
    return next((loss for loss in losses if loss["session"] == session and loss["act"] == source_key
                 and ms is not None and abs(loss["time_ms"] - ms) <= slack), None)


def _known_loss_of(acts: list, losses: list, slack: float) -> dict:
    """{index in `acts`: the index in `losses` of the entry that excuses it}, among the acts no live
    row, window or earlier class holds. An entry excuses the act nearest to its ts within the slack
    when that entry is the nearest to the act: the slack stands for an entry's own imprecise ts and
    does not let the entry name an act another entry is nearer to. An entry two acts are alike near
    excuses neither, and stays for check_events to refuse."""
    near = sorted((abs(loss["time_ms"] - act["time_ms"]), m, n)
                  for m, act in enumerate(acts) if act["time_ms"] is not None
                  for n, loss in enumerate(losses)
                  if (loss["session"], loss["act"]) == (act["session"], act["act"])
                  and abs(loss["time_ms"] - act["time_ms"]) <= slack)
    first_of_act, first_of_entry = {}, {}
    for distance, m, n in near:
        first_of_act.setdefault(m, n)
        if first_of_entry.setdefault(n, (distance, m))[0] == distance and first_of_entry[n][1] != m:
            first_of_entry[n] = (distance, None)
    return {m: n for m, n in first_of_act.items() if first_of_entry[n][1] == m}


def check_events(conn, task_id: str, window: "dict | None" = None, command_keys: "frozenset | None" = None,
                 known_losses: "list | None" = None) -> dict:
    """Each engine act of the task's sessions matched to one live event row of the same source key
    and session, recorded at the act or within its command's duration after it; both sides read
    their keys through live.normalized_source_key, so a row stored in either spelling matches. An
    act before the first live event of a session that has live events is a counted loss
    (lost_before_first_live); an unmatched act inside `window` ({from, to}) is an excused loss; an
    act before `window` of a session with no live event was made before any emitter existed, so
    it is a loss named under lost_before_emitter; an unmatched act that one entry of
    `known_losses` (read_known_losses) names by session, act key and a ts within the match slack is
    the counted loss known_loss:<cause> — the entry nearest to the act when the act is nearest to
    the entry (_known_loss_of), each entry excusing one act. An entry that excuses no act is
    refused: one naming no act of the task, one naming an act a row or an earlier class already
    holds, a second entry naming one act, or one two acts are equally near; an unmatched
    command act (never a gate act) whose ts
    falls inside the window of a live command row of another verb (_covering_windows) is a step
    that containing command already performed — reported under covered, consuming no row and
    failing nothing; any other unmatched act fails, every later act of a session with no live
    event among them."""
    keys = [_task_key(r) for r in conn.execute("SELECT origin, task_id, epoch FROM tasks WHERE task_id = ?", (task_id,))]
    task_sessions = sorted({s for key in keys for s in task_session_ids(conn, key)})
    pool: dict = {}
    first_live: dict = {}
    for session in task_sessions:
        for source_key, moment, raw in conn.execute(
                "SELECT source_key, time, fields FROM events WHERE session_id = ? AND provenance = 'live'", (session,)):
            duration = _fields(raw).get("duration_s")
            ms = phases._ms(moment)
            if ms is not None:
                first_live[session] = min(ms, first_live.get(session, ms))
            pool.setdefault((session, live.normalized_source_key(source_key)), []).append(
                (ms, (duration if isinstance(duration, (int, float)) else 0.0) * 1000.0))
    bounds = (phases._ms(window.get("from")), phases._ms(window.get("to"))) if window else None
    slack = EVENT_MATCH_SLACK_S * 1000.0
    verb_keys = agentctl_command_keys() if command_keys is None else command_keys
    covering = {session: _covering_windows(conn, session) for session in task_sessions}
    missing, excused, lost, before_emitter, known, covered, unmatched, matched = [], [], [], [], [], [], [], 0
    acts = [(session, live.normalized_source_key(source_key), ms) for session, source_key, ms
            in sorted(_engine_acts(task_sessions, command_keys), key=lambda a: a[2] or 0)]
    unused = list(known_losses or ())
    for loss in unused:
        if not any(_known_loss_for([loss], *act) for act in acts):
            raise KnownLossError(f"known loss matches no history act of the task: {loss}")
    for session, source_key, ms in acts:
        candidates = pool.get((session, source_key), [])
        hit = next((c for c in candidates if ms is not None and c[0] is not None
                    and c[0] - c[1] - slack <= ms <= c[0] + slack), None)
        if hit is not None:
            candidates.remove(hit)
            matched += 1
            continue
        act = {"session": session, "act": source_key, "time_ms": ms}
        start = first_live.get(session)
        if start is not None and ms is not None and ms < start - slack:
            lost.append(act)
        elif bounds and ms is not None and bounds[0] <= ms <= bounds[1]:
            excused.append(act)
        elif start is None and bounds and ms is not None and bounds[0] is not None and ms < bounds[0]:
            before_emitter.append(act)
        else:
            unmatched.append(act)
    excused_by = _known_loss_of(unmatched, unused, slack)
    for index, act in enumerate(unmatched):
        if index in excused_by:
            known.append({**act, "loss": "known_loss:" + unused[excused_by[index]]["cause"]})
        elif act["time_ms"] is not None and act["act"] in verb_keys and any(
                window_key != act["act"] and window_start <= act["time_ms"] <= window_end
                for window_key, window_start, window_end in covering.get(act["session"], ())):
            covered.append(act)
        else:
            missing.append(act)
    if len(excused_by) != len(unused):
        raise KnownLossError(f"known loss excuses no act — a second entry naming one act, an entry two acts are "
                             f"equally near, or an entry whose act a live row or an earlier class holds: "
                             f"{[loss for n, loss in enumerate(unused) if n not in excused_by.values()]}")
    return {"ok": not missing and bool(keys), "task_id": task_id, "sessions": task_sessions, "matched": matched,
            "missing": missing, "covered": covered, "excused": excused, "lost_before_first_live": len(lost),
            "lost_before_emitter": before_emitter, "known_losses": known}


# --- check-latency: each ended session reaches the record within the bound -------------------

def _reserved_spool_sessions(conn) -> "tuple[int, set]":
    """(unreplayed bytes, sessions the unreplayed rows of the reserved sync spool name)."""
    from lib.telemetry import emit
    pending = sync.unreplayed_bytes(conn, sync.SYNC_SESSION)
    if not pending:
        return 0, set()
    path = emit.spool_path(sync.SYNC_SESSION)
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, path.stat().st_size - pending))
            tail = handle.read()
    except OSError:
        return pending, set()
    named = set()
    for raw in tail.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        session = (row.get("fields") or {}).get("session") if isinstance(row, dict) else None
        if session:
            named.add(session)
    return pending, named


SYNC_OUTAGE = "sync_outage"
SYNC_LOCK_CONTENTION = "sync_lock_contention"
SYNC_LOCK_CONTENTION_NOTE = (
    "late sessions whose first trigger fell while the sync held the store's write lock through "
    "materialize; the cause is attributed to the window as a whole, not proven per session")
DEFERRED_JUDGED_AFTER_S = sync.RETRY_CEILING_S + 600.0
PRE_FIX_LATE = "pre_fix_late"
IMPORT_ONLY = "import_only"
PRE_FIX_CAUSE_PREFIX = "pre_fix_cause_"
PRE_FIX_CAUSE_SYNC_COMMIT_WAITS = "pre_fix_cause_sync_commit_waits_foreign_retries"
PRE_EMITTER = "pre_emitter"
IMPORT_SESSION_PREFIX = "import:"
LANDED_SOURCE_KEY = "land:landed"
LANDED_AT_MAX_LAG_S = 600.0
_FRACTIONAL_SECOND = re.compile(r":\d\d[.,]\d")
# The rows the record writes about itself (the sync, the report, the importer, a pre-commit run, a
# landing); a session holding nothing else did no work of its own.
RECORD_OWN_SOURCE_KEYS = (*SELF_COST_ENTRIES, importer.SELF_SOURCE_KEY, "precommit")
SYNTHETIC_TASK = "synthetic_task"
ONLY_RECORD_OWN_ROWS = "only_record_own_rows"


class LatencyInputError(ValueError):
    """An outage window or a pre-fix-late entry check-latency refuses (exit 2)."""


def outage_end_from_landing(conn, landing: dict):
    """The `landed_at` of a landing record, bound to the record's land:landed event whose tip or
    pushed head is the record's head (the earliest when several are): it may not precede that event
    nor follow it by more than LANDED_AT_MAX_LAG_S. A landed_at written without a fractional second
    is compared with the event's time truncated to the second, one with a fraction exactly; a naive
    or malformed landed_at is refused. Only landing rows are read."""
    head, text = landing.get("head"), landing.get("landed_at")
    if not head or not isinstance(text, str) or not text:
        raise LatencyInputError("the landing record needs head and landed_at")
    try:
        claimed = datetime.fromisoformat(text)
    except ValueError as err:
        raise LatencyInputError(f"landed_at {text!r} is not an ISO time") from err
    if claimed.tzinfo is None:
        raise LatencyInputError(f"landed_at {text!r} carries no UTC offset")
    whole_seconds = not _FRACTIONAL_SECOND.search(text)
    events = []
    for moment, raw in conn.execute("SELECT time, fields FROM events WHERE kind = 'landing' AND source_key = ?",
                                    (LANDED_SOURCE_KEY,)):
        fields = _fields(raw)
        if head in (fields.get("tip"), fields.get("pushed_head")) and sync.parse_time(moment) is not None:
            events.append(sync.parse_time(moment))
    if not events:
        raise LatencyInputError(f"no {LANDED_SOURCE_KEY} event of head {head} in the record")
    landed_event = min(events)
    if whole_seconds:
        landed_event = landed_event.replace(microsecond=0)
    if claimed < landed_event or (claimed - landed_event).total_seconds() > LANDED_AT_MAX_LAG_S:
        raise LatencyInputError(f"landed_at {claimed.isoformat()} is not within {LANDED_AT_MAX_LAG_S:.0f} s "
                                f"after the {LANDED_SOURCE_KEY} event at {landed_event.isoformat()}")
    return claimed


def _synthetic_proofs(conn) -> dict:
    """{session: proof} of the sessions whose task rows mark them synthetic."""
    proofs = {r[0]: SYNTHETIC_TASK for r in conn.execute(
        "SELECT s.session_id FROM sessions s JOIN tasks t ON t.origin = s.task_origin AND t.task_id = s.task_id "
        "AND t.epoch = s.task_epoch WHERE t.synthetic = 1")}
    proofs.update({r[0]: SYNTHETIC_TASK for r in conn.execute(
        "SELECT session_id FROM events WHERE kind = 'task' AND json_extract(fields, '$.synthetic') = 1")})
    return proofs


def _holds_only_record_own_rows(conn, session: str) -> bool:
    marks = ",".join("?" * len(RECORD_OWN_SOURCE_KEYS))
    return conn.execute(f"SELECT 1 FROM events WHERE session_id = ? AND source_key NOT IN ({marks}) LIMIT 1",
                        (session, *RECORD_OWN_SOURCE_KEYS)).fetchone() is None


def _population(conn) -> "tuple[list, list]":
    """(sessions judged, [{session, proof}] excluded): a session leaves the population only when its
    rows prove it synthetic (its task is synthetic, or it holds nothing but the record's own rows)."""
    proofs = _synthetic_proofs(conn)
    judged, excluded = [], []
    for (session,) in conn.execute("SELECT DISTINCT session_id FROM events ORDER BY session_id").fetchall():
        proof = proofs.get(session) or (ONLY_RECORD_OWN_ROWS if _holds_only_record_own_rows(conn, session) else None)
        if proof:
            excluded.append({"session": session, "proof": proof})
        else:
            judged.append(session)
    return judged, excluded


def is_real_session(conn, session: str) -> bool:
    """The session ran here: it is not an import:* key and the record holds a row it wrote while it
    ran (a live row) or a transcript row of it."""
    if session.startswith(IMPORT_SESSION_PREFIX):
        return False
    return conn.execute("SELECT 1 FROM events WHERE session_id = ? AND provenance IN ('live', 'transcript') LIMIT 1",
                        (session,)).fetchone() is not None


def is_import_only(conn, session: str) -> bool:
    """No row of the session came through the live path (every row is imported or from a transcript;
    the sync's rows naming it are the sync's own) and no spool of it exists, so a sync never had
    anything of it to commit."""
    from lib.telemetry import emit
    if conn.execute("SELECT 1 FROM events WHERE session_id = ? AND provenance NOT IN ('imported', 'transcript') "
                    "LIMIT 1", (session,)).fetchone() is not None:
        return False
    stem = emit.session_file_stem(session)
    return stem is None or not emit.spool_path(stem).exists()


def _earliest_time(conn, session: str):
    texts = [r[0] for r in conn.execute("SELECT time FROM events WHERE session_id = ?", (session,))]
    return min(sync.known_times(texts), default=None)


def _second_window_refusal(cause: str, row: dict, window: tuple, now) -> "str | None":
    """Why an entry whose T1 lies in the second pre-fix window ([from, until), open to `now` without
    an until) is refused, or None: that window serves only the cause the PR 7 sync fix removes, and
    the session's first commit must have come, before PR 7 landed when its landing is given."""
    start, until = window
    if not start <= row["T1"] < (until or now):
        return f"T1 {row['T1'].isoformat()} is outside the second window"
    if cause != PRE_FIX_CAUSE_SYNC_COMMIT_WAITS:
        return f"cause {cause} is not {PRE_FIX_CAUSE_SYNC_COMMIT_WAITS}, the only one the second window serves"
    commit = row["A"]
    if commit is None or commit < row["T1"]:
        return "no sync.commit at or after its T1"
    if until is not None and commit >= until:
        return f"first sync.commit {commit.isoformat()} is not before {until.isoformat()}"
    return None


def _pre_fix_causes(conn, entries, rows: dict, landed, span_end, second_window: "tuple | None" = None,
                    now=None) -> dict:
    """{session: status} of the pre-fix-late entries, each checked against the record. An entry is
    valid when its T1 lies in [landed, span_end), or in `second_window` under that window's rules."""
    statuses = {}
    for entry in entries:
        entry = entry if isinstance(entry, dict) else {}
        cause, session = entry.get("cause"), entry.get("session")
        if not isinstance(cause, str) or not cause.startswith(PRE_FIX_CAUSE_PREFIX):
            raise LatencyInputError(f"entry {entry!r}: the cause must start with {PRE_FIX_CAUSE_PREFIX}")
        if not isinstance(session, str) or not session:
            raise LatencyInputError(f"entry {entry!r}: no session")
        import_only = is_import_only(conn, session)
        if not import_only and not is_real_session(conn, session):
            raise LatencyInputError(f"{session}: neither a real session nor import-only")
        row = rows.get(session)
        if row is None or row["status"] != "late":
            raise LatencyInputError(f"{session}: not late by the rule")
        if not landed <= row["T1"] < span_end:
            if second_window is None:
                raise LatencyInputError(f"{session}: T1 {row['T1'].isoformat()} is outside [{landed.isoformat()}, "
                                        f"{span_end.isoformat()})")
            refusal = _second_window_refusal(cause, row, second_window, now)
            if refusal:
                raise LatencyInputError(f"{session}: {refusal} (first window [{landed.isoformat()}, "
                                        f"{span_end.isoformat()}))")
        statuses[session] = f"{IMPORT_ONLY if import_only else PRE_FIX_LATE}:{cause}"
    return statuses


def check_latency(conn, max_seconds: float, landed_at: str, now, outage: "tuple | None" = None,
                  pre_fix_entries: "list | None" = None, pre_fix_second_window: "tuple | None" = None,
                  lock_contention: "tuple | None" = None, judged_floor: "tuple | None" = None) -> dict:
    """Each session of the population that ended after `landed_at`, by the latency rule over
    sync.latency_marks: on_time, late, waiting (no trigger yet), in_flight (a trigger younger than
    the bound, no commit) or sync_deferred (its rows wait in the reserved spool). A late session is
    instead a counted named loss: sync_outage when its T1 is in `outage` ([from, until)), the
    status its pre-fix-late entry names (pre_fix_late:<cause>, or import_only:<cause> for an
    import-only session), or import_only:pre_emitter for an import-only session whose earliest
    timed row precedes `landed_at`. A pre-fix-late entry's T1 lies in [landed_at, outage start), or
    in `pre_fix_second_window` ((from, until or None)) for the one cause that window serves. The
    check fails on a late session and when no session of the population has appeared; it raises
    LatencyInputError on an entry it refuses.

    `lock_contention` ((from, until)): a late session whose T1 lies in [from, until) is the counted
    loss sync_lock_contention; a sync_deferred session whose T1 is at or after `until` is late once
    `now` is more than DEFERRED_JUDGED_AFTER_S past its T1 (the retry of a deferred spool gives up
    RETRY_CEILING_S after its trigger). `judged_floor` ((since, n)): the check also fails when fewer
    than n sessions with T1 at or after `since` were judged on_time or late."""
    landed = sync.parse_time(landed_at)
    pending, spooled = _reserved_spool_sessions(conn)
    deferred_rows = {r[0] for r in conn.execute(
        "SELECT json_extract(fields, '$.session') FROM events WHERE kind = ?", (sync.SYNC_DEFERRED,))}
    rows = []
    skipped = {sync.NO_TIME_ROWS: 0}
    judged, excluded = _population(conn)
    starts = sync.trigger_start_times(conn, skipped)
    for session in judged:
        end, first, commit = sync.latency_marks(conn, session, skipped, starts)
        if end is None or end <= landed:
            continue
        seconds = None
        if commit is None and (session in spooled or (pending and session in deferred_rows)):
            status = "sync_deferred"
        elif first is None and commit is None:
            status = "waiting"
        elif commit is not None:
            seconds = 0.0 if first is None or commit < first else (commit - first).total_seconds()
            status = "late" if seconds > max_seconds else "on_time"
        elif (now - first).total_seconds() <= max_seconds:
            status = "in_flight"
        else:
            status = "late"
        if status == "late" and outage and outage[0] <= first < outage[1]:
            status = SYNC_OUTAGE
        if lock_contention and first is not None:
            if status == "late" and lock_contention[0] <= first < lock_contention[1]:
                status = SYNC_LOCK_CONTENTION
            elif (status == "sync_deferred" and first >= lock_contention[1]
                  and (now - first).total_seconds() > DEFERRED_JUDGED_AFTER_S):
                status = "late"
        rows.append({"session": session, "E": end, "T1": first, "A": commit, "latency_s": seconds, "status": status})
    by_session = {r["session"]: r for r in rows}
    named = _pre_fix_causes(conn, pre_fix_entries or (), by_session, landed, outage[0] if outage else now,
                            pre_fix_second_window, now)
    for row in rows:
        if row["session"] in named:
            row["status"] = named[row["session"]]
        elif row["status"] == "late" and is_import_only(conn, row["session"]):
            earliest = _earliest_time(conn, row["session"])
            if earliest is not None and earliest < landed:
                row["status"] = f"{IMPORT_ONLY}:{PRE_EMITTER}"
    late = [r["session"] for r in rows if r["status"] == "late"]
    ok = not late and any(r["A"] for r in rows)
    by_status = {s: 0 for s in ("on_time", "late", "waiting", "in_flight", "sync_deferred")}
    for row in rows:
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
    losses = {s: n for s, n in by_status.items() if s in (SYNC_OUTAGE, SYNC_LOCK_CONTENTION) or ":" in s}
    result = {"ok": ok, "max_seconds": max_seconds, "landed_at": landed_at, "late": late, "by_status": by_status,
              "losses": losses, "excluded": excluded, "excluded_count": len(excluded),
              sync.NO_TIME_ROWS: skipped[sync.NO_TIME_ROWS], "sessions": rows}
    if SYNC_LOCK_CONTENTION in losses:
        result["loss_notes"] = {SYNC_LOCK_CONTENTION: SYNC_LOCK_CONTENTION_NOTE}
    if judged_floor is not None:
        since, floor = judged_floor
        count = sum(1 for r in rows if r["status"] in ("on_time", "late") and r["T1"] is not None and r["T1"] >= since)
        result["judged_after_landing"] = {"since": since.isoformat(), "count": count, "min": floor}
        result["ok"] = result["ok"] and count >= floor
    return result


# --- the report's own usage event and the CLI -----------------------------------------------

def task_opener_session(conn, task_id: str) -> "str | None":
    """The session that opened the latest epoch of `task_id`: the task's engine root; when that
    epoch's opening event is not in the record, the task session with the latest event."""
    row = conn.execute(
        "SELECT e.session_id FROM tasks t JOIN events e ON e.event_id = t.epoch WHERE t.task_id = ? "
        "ORDER BY t.opened_at DESC LIMIT 1", (task_id,)).fetchone()
    if row:
        return row[0]
    keys = [_task_key(r) for r in conn.execute(
        "SELECT origin, task_id, epoch FROM tasks WHERE task_id = ? ORDER BY opened_at DESC LIMIT 1", (task_id,))]
    latest = None
    for session in (task_session_ids(conn, keys[0]) if keys else ()):
        last = conn.execute("SELECT MAX(time) FROM events WHERE session_id = ?", (session,)).fetchone()[0] or ""
        if latest is None or last > latest[0]:
            latest = (last, session)
    return latest[1] if latest else None


def usage_session(conn=None, task_id: "str | None" = None) -> str:
    """The session a report run is charged to: the engine root of the task the run reports on,
    else the harness session, else the report's own pseudo-session."""
    env_session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if conn is not None and task_id:
        try:
            opener = task_opener_session(conn, task_id)
        except Exception:
            opener = None
        if opener:
            return opener
    return env_session or REPORT_SOURCE


def emit_usage(view: str, conn=None, task_id: "str | None" = None) -> None:
    """One `report` event per run of a report or check, so the report path is measured too; a run
    charged to a real session replays that session's spool so the next read of the record sees it."""
    session = usage_session(conn, task_id)
    try:
        live.emit_event(session, "report", REPORT_SOURCE, {"view": view, "session": session})
        if session != REPORT_SOURCE:
            store.replay(session)
    except Exception:  # telemetry is fail-open
        pass


def unstamped_row_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM events WHERE time = ''").fetchone()[0]


def _print(payload: dict, fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    for head in payload.get("heads", ()):
        print(f"HEAD {head['head']}")
        for wc, row in head["rows"].items():
            print(f"  {wc:<14} tasks={row['tasks']} replans/task={row['per_task']['replans']:.2f} "
                  f"red_rate={row['verify_red_rate']} flakes={row['flakes']} minutes={row['minutes']:.1f} "
                  f"spend=${row['spend_usd']:.2f}")
    for name in ("losses", "unattributed_contours", "unattributed_acts", "unresolved_source_keys",
                 "imported_unresolved_source_keys", "synthetic_tasks_counted", "cutoff", sync.NO_TIME_ROWS,
                 "self_cost", "failures", "excused", FOREIGN_HOOK, "self_cost_failures"):
        if name in payload:
            print(f"{name}: {json.dumps(payload[name], sort_keys=True, default=str)}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent-report.py core-version", description=__doc__.split("\n\n")[0])
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--task", help="add the self cost of this task id")
    parser.add_argument("--include-synthetic", action="store_true")
    parser.add_argument("--check", action="store_true", help="exit 1 on a live source key no registry entry holds")
    parser.add_argument("--check-self-cost", action="store_true", help="with --task: exit 1 on a missing self cost")
    parser.add_argument("--min-land-attempts", type=int, default=1)
    parser.add_argument("--min-landing-intervals", type=int, default=1)
    parser.add_argument("--test-leak-until-landing", metavar="F",
                        help="with --check: landing record bounding the fix of the test-run leak")
    parser.add_argument("--cutoff", metavar="T",
                        help="read the view at this analysis cutoff: ISO 8601 or epoch milliseconds")
    parser.add_argument("--json", action="store_true", help="same as --format json")
    args = parser.parse_args(argv)
    if args.check_self_cost and not args.task:
        parser.error("--check-self-cost needs --task")
    cutoff_ms = phases._ms(args.cutoff) if args.cutoff else None
    if args.cutoff and cutoff_ms is None:
        print(f"core-version: --cutoff {args.cutoff!r} names no time", file=sys.stderr)
        return 2
    try:
        landing = None
        if args.test_leak_until_landing:
            with open(args.test_leak_until_landing, encoding="utf-8") as handle:
                landing = json.load(handle)
    except (OSError, ValueError) as err:
        print(f"core-version: {err}", file=sys.stderr)
        return 2
    conn = store.open_readonly()
    if conn is None:
        emit_usage("core-version")
        print("no telemetry record", file=sys.stderr)
        return 2
    try:
        emit_usage("core-version", conn, args.task)
        bound = outage_end_from_landing(conn, landing) if landing is not None else None
        payload = core_version(conn, args.include_synthetic, cutoff_ms)
        payload[sync.NO_TIME_ROWS] = unstamped_row_count(conn)
        if args.check:
            payload.update(classify_unresolved(conn, payload["unresolved_source_keys"], bound))
        if args.task:
            payload["self_cost"] = self_cost(conn, args.task)
    except (ValueError, TypeError, KeyError, AttributeError) as err:
        print(f"core-version: {err}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    status = 0
    if args.check and payload["failures"]:
        status = 1
    if args.check_self_cost:
        payload["self_cost_failures"] = self_cost_failures(
            payload["self_cost"], args.min_land_attempts, args.min_landing_intervals)
        status = 1 if payload["self_cost_failures"] else status
    _print(payload, "json" if args.json else args.format)
    return status
