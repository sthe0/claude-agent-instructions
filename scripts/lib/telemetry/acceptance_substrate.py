"""The `substrate` mode of the acceptance command (R3, R5): difficulty mass per functional place.

Every reading of the mode declares a private record, weighs it by the order's own rules —
written here from the declaration alone — and holds the product's answer to it: its command
(`improvement-scan substrate`) and its library. The rules: a difficulty closed inside its
interval weighs 1 below ten minutes, 2 from ten to below sixty and 3 from sixty; one still open
when its task ends weighs 3; one open in a running task weighs nothing yet; an imported cause
with no interval weighs the historical fallback of 2, which is the imported history's alone. A
task ends by resolution or explicit abandonment and, for this weighing alone, by silence
strictly over seven days since its last event, which a later event takes back. One difficulty
weighs once at a place however many critiques and parent paths reach that place; the place
`none` is never ranked; a synthetic task is never read and no task is invented for a difficulty
that has none.

The historical cause fixture is pinned by its content and its row whatever origin files it: 235
unaligned rows with no duration, 22 explicit overrides, 118 candidate replans and no pairing;
115 placed rows scoring 230 at the fallback, exactly three places at the threshold of 28, the
120 rows without a place in the counts only. That distribution is required of the fixture
alone and of no other record.

Where the product's readers do not hold a rule yet, nothing is counted as covered: what they
give there is named as owed. This version reads no working record: where every private reading
holds, the run answers 2 and names the evidence it still owes.
"""
from __future__ import annotations

import dataclasses
import io
import json
import math
from collections import Counter
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path

from lib.telemetry import acceptance
from lib.telemetry.acceptance_history import (
    ACT, END, ENTER, IDENTITY, LEAVE, SCOPE_DAY, THRESHOLD, bind_session, event_row, expected_identity,
    filed_fixture, identity_rejections, private_profile, reading_gaps, scope_moment, scope_read,
    scope_validator_refusals)

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "substrate"
# The options of the mode's row that the mode reads itself; the contract families read the rest.
OPTIONS = ("above_max", "boundary", "calibration", "expect_threshold", "independent",
           "min_calibration_findings", "require_exit_coverage")
FAMILY_FLAGS = ("verify_difficulty_scope", "verify_fixture_identity")
FAULT = "missed-qualifying-place"
ORIGIN = "acceptance:substrate"
MODEL = "claude-opus-x"
CUTOFF = 30 * 1440  # the minute of the record's first day every record is read at
WEEK = 7 * 1440
BOUNDARY = 3  # a threshold the places of exactly this mass reach
PLACES = 3  # the places the historical calibration counts
LOST = 5  # fixture rows a shortened census loses before the fixture is filed again
PLACE = "verification"  # the place the fault takes from the record
FALLBACK = 2  # the imported history's mass where no interval is known
EXITS = ("replan", "unblock", "reset")
CASES = ("closed", "never_closed", "interval_unknown", "open_running")
THRESHOLD_KEY = "substrate-mass-threshold"
TASKS = ("done", "silent", "live", "exact", "back", "cast")
TOKENS_PER_ROW = 100000  # the input tokens of every token row the declaration writes; no other
INPUT_USD_PER_MTOK = 5.0  # what a million input tokens of the declared test model cost, by hand
ROW_USD = TOKENS_PER_ROW * INPUT_USD_PER_MTOK / 1_000_000  # 0.50 dollars a token row
TAKEN = (5, 6, 8)  # in a cause's census row: machinery_induced, mechanism, functional_place
LEAVE_OK = {**LEAVE, "outcome": "ok"}  # a replan that ran: an exit that counts as one

# What no run of this version reads, each obligation named by the rule that would hold it.
RECORD = "the working record"
ABANDONED = "a task ended by an explicit abandonment"
UNCOVERED = "a difficulty whose exit a counted loss may hide"
CRITIQUED = "several critiques of one difficulty at different places"
LIVE = {
    RECORD: "the mass of every functional place recomputed from the sealed working record at a declared "
            "cutoff, which this version does not read; a private record is no report of it",
    ABANDONED: "a task ended by an explicit abandonment: its open difficulty weighs 3 at once, where "
               "the reader ends a task by resolution or by silence alone",
    UNCOVERED: "a difficulty whose exit a counted loss may hide: no number, the least mass it can have "
               "and its ranking marked incomplete, where the reader weighs the gap 3",
    CRITIQUED: "several critiques of one difficulty at different places: each place credited once, "
               "where the reader keeps the last critique alone",
}

# What the order asks of the rules the readers hold not yet, each on its own record of one task
# and one difficulty: its status, its acts and critiques, the cutoff in minutes, what the order
# requires the difficulty to weigh, the places it credits, and readings the order forbids.
RULE_CASES = (
    {"rule": ABANDONED, "status": "abandoned", "acts": ((ENTER, 2), (ACT, 5)), "critiques": (("landing", 2.5),),
     "at": 6, "required": {"one-root#0": ("never_closed", 3)}, "places": {"landing": 3},
     "masked": ({"one-root#0": ("open_running", None)},)},
    {"rule": UNCOVERED, "status": "resolved", "acts": ((ENTER, 2), (END, 5)),
     "critiques": (("verification", 2.5),), "losses": (("one-root", "torn_event", 1),), "at": 10,
     "required": {"one-root#0": ("uncovered", None)}, "places": {"verification": 1},
     "masked": ({"one-root#0": ("never_closed", 3)}, {"one-root#0": ("open_running", None)})},
    {"rule": CRITIQUED, "status": "resolved", "acts": ((ENTER, 2), (LEAVE_OK, 3)),
     "critiques": (("plan_approval", 2.2), ("execution", 2.6)), "at": 10,
     "required": {"one-root#0": ("closed", 1)}, "places": {"plan_approval": 1, "execution": 1},
     "masked": ({"one-root#0": ("never_closed", 3)},)},
)

# A private registry in a diamond, {entry: (kind, the composites the entry is part of, its
# place)}. `e.both` is part of both `c.mid` and `c.left`, which are part of `c.top`: its
# difficulty reaches the place of `c.top` by two paths and is credited there once.
PRIVATE = {"e.mid": ("elementary", ("c.mid",), "execution"), "c.mid": ("composite", ("c.top",), "dispatch"),
           "e.left": ("elementary", ("c.left",), "permission"), "c.left": ("composite", ("c.top",), "verification"),
           "e.both": ("elementary", ("c.mid", "c.left"), "border"), "c.top": ("composite", (), "review"),
           "e.plain": ("elementary", (), "landing")}
# The entries of the five difficulties of the record over parent paths, each closed in a minute.
PATH_ENTRIES = ("e.mid", "e.left", "e.both", "e.mid", "e.plain")
# Counted by hand from PATH_ENTRIES: four difficulties reach `review` (one of them by two
# paths), three `dispatch`, two `execution` and two `verification`, one each of the rest.
HAND_PATHS = {"review": 4, "dispatch": 3, "execution": 2, "verification": 2, "border": 1, "landing": 1,
              "permission": 1}


# --- the declared record ---------------------------------------------------------------------

@dataclasses.dataclass
class World:
    """A private record as declared, before it is written; every time is a minute from the
    record's first day. `tasks`: (id, the status the record holds, whether it is marked
    synthetic). `sessions`: (id, the parent session or None, the task it is bound to or None).
    `acts`: (the session, what its command did, the minute). `causes`: (the session, the ordinal
    of the difficulty, whether machinery induced it, the registry entry or `none`, the place of
    a cause no machinery induced, the minute of its critique). `proxies`: imported causes (the
    id, the (session, ordinal) they are aligned to or None, the place, the basis of the place);
    a proxy is the cause of a difficulty that has no critique of its own. `tokens`: (the task,
    the message, the minute). `losses`: (the session, the mode, the count)."""
    tasks: tuple = ()
    sessions: tuple = ()
    acts: tuple = ()
    causes: tuple = ()
    proxies: tuple = ()
    tokens: tuple = ()
    losses: tuple = ()

    def owner(self, session: str) -> "str | None":
        """The task a session is bound to; None for a session bound to no task."""
        return next((task for held, _parent, task in self.sessions if held == session), None)

    def cast(self, task: "str | None") -> bool:
        """Whether the record marks the task synthetic."""
        return task is not None and any(held == task and synthetic for held, _status, synthetic in self.tasks)

    def status(self, task: str) -> str:
        return next(status for held, status, _synthetic in self.tasks if held == task)


def _key(task: str) -> tuple:
    """The key of a task in the record."""
    return (ORIGIN, task, f"{task}-epoch")


def _at(minute: float) -> str:
    return scope_moment(minute)


def _write(path: Path, world: World) -> None:
    """Write the declaration to a new private record, every row through the writer the product
    uses for a row of its kind: a task, a session and its events as the contract families write
    them, a cause as the recorder files one from a critique, an imported cause as the importer
    files one, a loss as the reader of a session counts one."""
    from lib.telemetry import cause, importer, store, sync, tables

    path.parent.mkdir(parents=True, exist_ok=True)
    conn = store.open_scratch(path)
    try:
        for task, status, synthetic in world.tasks:
            store.merge_rows(conn, "tasks", [{"origin": ORIGIN, "task_id": task, "epoch": _key(task)[2],
                                              "opened_at": _at(0), "status": status, "synthetic": int(synthetic)}],
                             ("origin", "task_id", "epoch"), "ignore")
        for session, parent, task in world.sessions:
            if task is None:
                store.merge_rows(conn, "sessions", [{"session_id": session, "core_head": "h", "started_at": _at(0)}],
                                 ("session_id",), "ignore")
            else:
                bind_session(conn, session, _key(task))
            if parent is not None:
                conn.execute("UPDATE sessions SET parent_session = ? WHERE session_id = ?", (parent, session))
        for session, fields, minute in world.acts:
            event_row(conn, session, fields, moment=_at(minute))
        versions = [tables.load(table).version for table, _ in cause.VERSION_FIELDS.values()]
        for session, index, machinery, entry, place, minute in world.causes:
            fields = {"difficulty_index": index, "cause_category": "implementation_defect",
                      "cause_category_table_version": versions[0], "machinery_induced": machinery,
                      "mechanism": entry if machinery else cause.NO_MECHANISM,
                      "mechanism_table_version": versions[1], "functional_place": place,
                      "functional_place_table_version": versions[2], "cause_note": None}
            event_id = event_row(conn, session, fields, moment=_at(minute), kind="critique")
            sync._file_causes(conn, ORIGIN, session, [(event_id, "critique", _at(minute), fields)])
        for index, (cause_id, link, place, basis) in enumerate(world.proxies):
            conn.execute(importer._FIXTURE_INSERT, (
                cause_id, cause_id, None, "implementation_defect", versions[0], 0, cause.NO_MECHANISM,
                versions[1], place, versions[2], None, ORIGIN, ORIGIN, "0" * 64, index, basis, None,
                link[0] if link else None, link[1] if link else None, None, 1))
        for task, message, minute in world.tokens:
            store.merge_rows(conn, "token_usage", [{
                "message_id": message, "session_id": f"{task}-root", "role": "root", "phase": "other",
                "input_tokens": TOKENS_PER_ROW, "output_tokens": 0, "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "ts": _at(minute), "task_origin": ORIGIN, "task_id": task, "task_epoch": _key(task)[2],
                "model": MODEL}], ("message_id",), "ignore")
        for session, mode, count in world.losses:
            store.add_loss(conn, session, mode, count)
        conn.commit()
    finally:
        conn.close()


def _world() -> World:
    """A record of six tasks read at the cutoff where each rule of the weighing is one
    difficulty's own. `done` is resolved: four difficulties of its root, closed at 1, 30 and 90
    minutes and one never exited, and one of its child closed at a minute through an aligned
    proxy. `silent` is open with no event for more than a week; `live`, `exact` (silent for
    exactly seven days) and `back` (returned after a week of silence) are running; `cast` is
    synthetic. Three imported causes are aligned to nothing."""
    def acts(task: str, *steps) -> tuple:
        return tuple((f"{task}-root", fields, minute) for fields, minute in steps)

    def critiques(task: str, *filed) -> tuple:
        return tuple((f"{task}-root", index, machinery, entry, place, minute)
                     for index, machinery, entry, place, minute in filed)

    return World(
        tasks=tuple((task, "resolved" if task == "done" else "open", task == "cast") for task in TASKS),
        sessions=tuple((f"{task}-root", None, task) for task in TASKS) + (("done-child", "done-root", "done"),),
        acts=acts("done", (ENTER, 10), (LEAVE_OK, 11), (ENTER, 20), (LEAVE_OK, 50), (ENTER, 60), (LEAVE_OK, 150),
                  (ENTER, 200), (END, 300)) + (("done-child", ENTER, 100), ("done-child", LEAVE_OK, 101))
               + acts("silent", (ENTER, 2), (ACT, 101)) + acts("live", (ENTER, 2), (ACT, 43190))
               + acts("exact", (ENTER, 2), (ACT, CUTOFF - WEEK)) + acts("back", (ENTER, 2), (ACT, 102), (ACT, 43100))
               + acts("cast", (ENTER, 2), (LEAVE_OK, 3)),
        causes=critiques("done", (0, False, "none", "plan_approval", 10.5), (0, False, "none", "plan_approval", 10.5),
                         (1, True, "cli:plan-review", "plan_review", 21), (2, False, "none", "verification", 61),
                         (3, False, "none", "landing", 201))
               + critiques("silent", (0, False, "none", "effort_control", 3))
               + critiques("cast", (0, False, "none", "verification", 2.5)),
        # The same id filed twice is one row of the record; `fixture:none` is placed nowhere.
        proxies=(("fixture:child", ("done-child", 0), "dispatch", None),
                 ("fixture:first", None, "resolution", None), ("fixture:first", None, "resolution", None),
                 ("fixture:second", None, "resolution", None), ("fixture:none", None, "none", None)),
        tokens=(("done", "m-1", 30), ("done", "m-2", 120), ("silent", "m-3", 50)))


def _diamond() -> World:
    """One task and five difficulties of a minute whose machinery entries lie in the private
    registry's diamond."""
    def difficulty(index: int) -> tuple:
        return (("paths-root", ENTER, 2.0 + 3 * index), ("paths-root", LEAVE_OK, 3.0 + 3 * index))

    return World(
        tasks=(("paths", "resolved", False),), sessions=(("paths-root", None, "paths"),),
        acts=tuple(act for index in range(len(PATH_ENTRIES)) for act in difficulty(index)),
        causes=tuple(("paths-root", index, True, entry, PRIVATE[entry][2], 2.5 + 3 * index)
                     for index, entry in enumerate(PATH_ENTRIES)))


# Numbers counted by hand from the declaration of `_world`: what each difficulty weighs, the
# places ranked, the findings at the boundary and one above it, the calibration over two places.
HAND = {
    "counts": {"difficulties": 12, "uncaused": 3, "unplaced": 1,
               "cases": {"closed": 4, "never_closed": 2, "interval_unknown": 3, "open_running": 3}},
    "ranking": [["resolution", 4], ["effort_control", 3], ["landing", 3], ["verification", 3],
                ["plan_review", 2], ["dispatch", 1], ["plan_approval", 1]],
    "machinery": {"resolution": 0, "effort_control": 0, "landing": 0, "verification": 0, "plan_review": 2,
                  "dispatch": 0, "plan_approval": 0},
    "ties": [{"mass": 3, "places": ["effort_control", "landing", "verification"]},
             {"mass": 1, "places": ["dispatch", "plan_approval"]}],
    "findings": {
        # The last number of a row is the spend of its tasks' token rows: `silent` holds one and
        # `done` two, at 0.50 each; imported history is no task's and costs nothing.
        str(BOUNDARY): [["resolution", 4, 2, [], 0.0, 0, 2, 0.0],
                        ["effort_control", 3, 1, ["acceptance:substrate/silent/silent-epoch"], 99.0, 0, 0, 0.5],
                        ["landing", 3, 1, ["acceptance:substrate/done/done-epoch"], 290.0, 4, 0, 1.0],
                        ["verification", 3, 1, ["acceptance:substrate/done/done-epoch"], 290.0, 4, 0, 1.0]],
        str(BOUNDARY + 1): [["resolution", 4, 2, [], 0.0, 0, 2, 0.0]]},
    "calibration": {"nth_place": "effort_control", "nth_mass": 3, "ties_at_nth": ["landing", "verification"],
                    "counted": ["resolution", "effort_control"], "total_mass": 17}}
# The spend of each place's supporting tasks at the boundary, counted by hand from the
# declaration's token rows and never taken from an answer.
HAND_SPEND = {row[0]: row[7] for row in HAND["findings"][str(BOUNDARY)]}


# --- the order's own arithmetic ---------------------------------------------------------------

def _tuples(registry: dict) -> dict:
    """The product's registry ({entry: {kind, part_of, place}}) in the shape this module reads."""
    return {name: (row["kind"], tuple(row["part_of"]), row["place"]) for name, row in registry.items()}


def _shape(registry: dict) -> dict:
    """A registry in this module's shape as the product's library takes it."""
    return {name: {"kind": kind, "part_of": list(part), "place": place}
            for name, (kind, part, place) in registry.items()}


def _reach(registry: dict, entry: str, seen: tuple = ()) -> list:
    """The place of the registry entry and that of every composite above it, once per path: the
    entry's own place first, then those of each composite it is part of."""
    if entry in seen or entry not in registry:
        return []
    return [registry[entry][2]] + [place for parent in registry[entry][1]
                                    for place in _reach(registry, parent, seen + (entry,))]


def _related(registry: dict) -> dict:
    """{place: the places an entry at it is part-of-related to an entry at}."""
    related: dict = {}
    for entry in registry:
        for far in _reach(registry, entry)[1:]:
            near = registry[entry][2]
            if near != far:
                related.setdefault(near, set()).add(far)
                related.setdefault(far, set()).add(near)
    return related


def _ranked(cause: "tuple | None", registry: dict) -> list:
    """The places a cause is credited to that are ranked, most specific first. A cause induced
    by machinery is credited to every place its registry entry reaches; any other to its own
    place alone. The place `none` is never ranked."""
    if cause is None:
        return []
    machinery, entry, place = cause
    reached = _reach(registry, entry) if machinery and entry in registry else [place]
    return [held for held in reached if held != "none"]


def _band(minutes: float) -> int:
    """The mass of a difficulty closed `minutes` after its entry."""
    return 1 if minutes < 10 else 2 if minutes < 60 else 3


def _ended(world: World, task: str, last: float, cutoff: float) -> bool:
    """Whether a task has ended by the cutoff: as the record holds it ended, by resolution or
    explicit abandonment, or by silence strictly over seven days since its last event."""
    return world.status(task) in ("resolved", "abandoned", "ambiguous") or cutoff - last > WEEK


def _spans(world: World) -> list:
    """The difficulties of the declared acts: (the session, its ordinal in the session, the
    minute of entry, the minute of the exit that closed it, or None)."""
    spans, entered, seen = [], {}, Counter()
    for session, fields, minute in sorted(world.acts, key=lambda act: act[2]):
        before, after = fields.get("node_before"), fields.get("node_after")
        if after == "DIAGNOSING" and before != "DIAGNOSING":
            seen[session] += 1
            entered[session] = [session, seen[session] - 1, float(minute), None]
            spans.append(entered[session])
        elif session in entered and before == "DIAGNOSING" and after != "DIAGNOSING":
            entered.pop(session)[3] = float(minute) if fields.get("command") in EXITS else None
    return spans


def _facts(world: World) -> dict:
    """{task: (the minutes from its first to its last event, the replans that ran, its last
    event)} over the acts and the critiques of the sessions it owns."""
    marks: dict = {}
    for session, fields, minute in world.acts:
        ran = fields.get("command") == "replan" and fields.get("outcome") == "ok"
        marks.setdefault(world.owner(session), []).append((minute, ran))
    for session, _index, _machinery, _entry, _place, minute in world.causes:
        marks.setdefault(world.owner(session), []).append((minute, False))
    facts = {}
    for task, rows in marks.items():
        if task is not None and not world.cast(task):
            stamps = [float(minute) for minute, _ran in rows]
            facts[task] = (max(stamps) - min(stamps), sum(1 for _minute, ran in rows if ran), max(stamps))
    return facts


def _items(world: World, facts: dict, cutoff: float) -> list:
    """The difficulties of the declared record with what each weighs, from the declaration
    alone: (the task, its name, its cause, the case, its mass). The cause is (whether
    machinery induced it, the registry entry or `none`, the place of a cause no machinery
    induced) or None for a difficulty with no cause; the last critique of a difficulty is its
    cause. A session no task owns and a synthetic task are in no reading."""
    items = []
    for session, index, entry, exit_at in _spans(world):
        task = world.owner(session)
        if task is None or world.cast(task):
            continue
        if exit_at is not None:
            case, mass = "closed", _band(exit_at - entry)
        elif _ended(world, task, facts[task][2], cutoff):
            case, mass = "never_closed", 3
        else:
            case, mass = "open_running", None
        filed = [cause for cause in world.causes if cause[0] == session and cause[1] == index]
        proxy = next((row for row in world.proxies if row[1] == (session, index)), None)
        if filed:
            cause = (filed[-1][2], filed[-1][3], filed[-1][4])
        elif proxy is not None:
            cause = (False, "none", proxy[2])
        else:
            cause = None
        items.append((task, f"{session}#{index}", cause, case, mass))
    return items


def weigh(world: World, registry: dict, cutoff: float = CUTOFF, imported: "list | None" = None) -> dict:
    """What the declaration of `world` weighs by the order's rules, every number from the
    declaration alone: the difficulties by case, the places ranked with their masses and the
    machinery-induced part of each, the ties, and what supports each place. A difficulty weighs
    once at a place whatever reaches that place; an imported cause with no interval weighs the
    fallback and is no task's. `imported` adds (the name, whether machinery induced it, the
    registry entry or `none`, the place) rows of imported history."""
    facts = _facts(world)
    items = [(task, name, cause, case, mass) for task, name, cause, case, mass in _items(world, facts, cutoff)]
    items += [(None, cause_id, (False, "none", place), "interval_unknown", FALLBACK)
              for cause_id, place in sorted({cause_id: place for cause_id, link, place, _basis in world.proxies
                                             if link is None}.items())]
    items += [(None, name, (machinery, entry, place), "interval_unknown", FALLBACK)
              for name, machinery, entry, place in (imported or ())]
    credit: dict = {}
    for task, name, cause, case, mass in items:
        for place in _ranked(cause, registry):
            if mass is not None:
                credit.setdefault(place, {})[(task, name)] = (cause[0], case, mass)
    order = sorted(credit, key=lambda place: (-sum(mass for _m, _c, mass in credit[place].values()), place))
    masses = {place: sum(mass for _machinery, _case, mass in credit[place].values()) for place in order}
    groups: dict = {}
    for place in order:
        groups.setdefault(masses[place], []).append(place)
    cases = Counter(case for _task, _name, _cause, case, _mass in items)
    spent: dict = {}
    for task, _message, _minute in world.tokens:
        spent[task] = spent.get(task, 0.0) + ROW_USD
    return {
        "counts": {"difficulties": len(items), "uncaused": sum(1 for item in items if item[2] is None),
                   "unplaced": sum(1 for item in items if item[2] is not None and not _ranked(item[2], registry)),
                   "cases": {case: cases.get(case, 0) for case in CASES}},
        "ranking": [[place, masses[place], sum(mass for machinery, _case, mass in credit[place].values() if machinery)]
                    for place in order],
        "ties": [{"mass": mass, "places": places} for mass, places in groups.items() if len(places) > 1],
        "credit": credit, "facts": facts, "spend": spent}


def _findings(weighed: dict, threshold: float) -> list:
    """The places of at least `threshold`, heaviest first: (the place, its mass, its
    difficulties, its tasks, their minutes, their replans, its difficulties of unknown interval,
    the cost of its tasks' token rows)."""
    rows = []
    for place, mass, _machinery in weighed["ranking"]:
        if mass >= threshold:
            held = weighed["credit"][place]
            tasks = sorted({task for task, _name in held if task is not None})
            rows.append([place, mass, len(held), ["/".join(_key(task)) for task in tasks],
                         float(sum(weighed["facts"][task][0] for task in tasks)),
                         sum(weighed["facts"][task][1] for task in tasks),
                         sum(1 for _machinery, case, _mass in held.values() if case == "interval_unknown"),
                         float(sum(weighed["spend"].get(task, 0.0) for task in tasks))])
    return rows


def _calibrate(weighed: dict, registry: dict, places: int) -> dict:
    """The calibration over `places` places: down the ranking, a place part-of-related to one
    already counted is skipped, each other place is counted up to `places` and then lies beyond."""
    related, counted, rows = _related(registry), [], []
    composite = {place for _kind, _part, place in registry.values() if _kind == "composite"}
    for place, mass, _machinery in weighed["ranking"]:
        nested = sorted(related.get(place, set()) & set(counted))
        status = "skipped" if nested else "counted" if len(counted) < places else "beyond"
        if status == "counted":
            counted.append(place)
        rows.append([place, mass, place in composite, status, nested])
    total = sum(mass for _place, mass, _machinery in weighed["ranking"])
    nth = counted[places - 1] if len(counted) >= places else None
    nth_mass = next((mass for place, mass, _machinery in weighed["ranking"] if place == nth), None)
    return {"places": places, "nth_place": nth, "nth_mass": nth_mass,
            "ties_at_nth": [place for place, mass, _composite, status, _nested in rows
                            if nth is not None and status != "skipped" and mass == nth_mass and place != nth],
            "counted": counted, "rows": rows, "total_mass": total,
            "counted_share": sum(mass for place, mass, _machinery in weighed["ranking"] if place in counted) / total,
            "machinery_induced_share": sum(machinery for _place, _mass, machinery in weighed["ranking"]) / total}


# --- what the product gives ------------------------------------------------------------------

def _same(expected, observed) -> bool:
    """Whether two readings say one thing: numbers by their value, so 3 and 3.0 are alike and a
    number equals neither a truth nor a text; anything else by its kind and its content. A number
    that is no finite number equals nothing."""
    if isinstance(expected, bool) or isinstance(observed, bool):
        return expected is observed
    if isinstance(expected, (int, float)) and isinstance(observed, (int, float)):
        return expected == observed
    if type(expected) is not type(observed):
        return False
    if isinstance(expected, dict):
        return set(expected) == set(observed) and all(_same(value, observed[key]) for key, value in expected.items())
    if isinstance(expected, list):
        return len(expected) == len(observed) and all(_same(one, two) for one, two in zip(expected, observed))
    return expected == observed


def _differences(expected, observed, where: str) -> list:
    """Where `observed` differs from `expected`, each part named by its place below `where`: a
    part of a dict (`where.part`), an element of a list (`where[0]`) and a dict inside one. A row
    inside a list, a part of another kind and a part with other keys are named as a whole."""
    if type(expected) is type(observed) and isinstance(expected, dict) and set(expected) == set(observed):
        return [line for key in expected for line in _differences(expected[key], observed[key], f"{where}.{key}")]
    if type(expected) is type(observed) and isinstance(expected, list) and len(expected) == len(observed):
        lines = []
        for index, (one, two) in enumerate(zip(expected, observed)):
            if isinstance(one, dict) and isinstance(two, dict):
                lines += _differences(one, two, f"{where}[{index}]")
            elif not _same(one, two):
                lines.append(f"{where}[{index}] is {two}, not {one}")
        return lines
    return [] if _same(expected, observed) else [f"{where} is {observed}, not {expected}"]


def _apart(expected: dict, observed: "dict | None", name: str) -> list:
    """Why a reading differs from the result it is held to: each part that differs named alone
    and as far into the reading as the part goes, so that a reader is shown what differs and
    need not compare whole readings by eye."""
    if observed is None:
        return [f"{name}: the readers gave nothing"]
    return [f"{name}: {line}" for key in expected
            if key not in observed or not _same(expected[key], observed[key])
            for line in _differences(expected[key], observed.get(key), key)]


def _view(weighed: dict, registry: dict, threshold: "float | None" = None, places: "int | None" = None,
          machinery: bool = False) -> dict:
    """The parts of a weighing that are read, in the shape the readers' answers are reduced to."""
    view = {"counts": weighed["counts"], "ranking": [row[:2] for row in weighed["ranking"]], "ties": weighed["ties"],
            "threshold": threshold}
    if machinery:
        view["machinery"] = {place: induced for place, _mass, induced in weighed["ranking"]}
    if threshold is not None:
        view["findings"] = _findings(weighed, threshold)
    if places is not None:
        view["calibration"] = _calibrate(weighed, registry, places)
    return view


def _unbounded(value, where: str = "the reading") -> list:
    """Where a reading holds a number that is no finite number, each place named alone. Such a
    number equals nothing, so a difference taken from it is never seen and it would pass."""
    if isinstance(value, float) and not math.isfinite(value):
        return [f"{where} is {value}"]
    if isinstance(value, dict):
        return [line for key, item in value.items() for line in _unbounded(item, f"{where}.{key}")]
    if isinstance(value, list):
        return [line for index, item in enumerate(value) for line in _unbounded(item, f"{where}[{index}]")]
    return []


def _exits(codes: dict, name: str) -> list:
    """Why a reading of the command is no reading: the command exited other than 0, whatever it
    printed. An answer printed behind a refusal is not the command's."""
    return [f"{name} exits {code}, not 0" for read, code in codes.items() if code != 0]


def _finding_rows(findings: list) -> list:
    """The product's findings in the shape of `_findings`."""
    return [[row["place"], row["mass"], row["difficulties"], sorted(row["tasks"]), float(row["minutes"]),
             row["replans"], row["interval_unknown"], row["spend_usd"]] for row in findings]


def _answer(payload: dict, threshold: "float | None" = None) -> dict:
    """The parts of the command's JSON answer that are read, in the shape of `_view`. The
    threshold is the one the answer itself carries, not the one that was asked for: a command
    that ranks by another threshold than it was asked for differs here."""
    view = {"counts": payload["counts"], "ranking": [[row["place"], row["mass"]] for row in payload["ranking"]],
            "ties": payload["ties"], "threshold": payload.get("threshold", "not shown")}
    if threshold is not None:
        view["findings"] = _finding_rows(payload["findings"])
    return view


def _calibration_view(calibration: dict) -> dict:
    """The product's calibration in the shape of `_calibrate`."""
    return {"places": calibration["places"], "nth_place": calibration["nth_place"],
            "nth_mass": calibration["nth_mass"], "ties_at_nth": calibration["ties_at_nth"],
            "counted": calibration["counted"],
            "rows": [[row["place"], row["mass"], row["composite"], row["status"], sorted(row["nested_with"])]
                     for row in calibration["rows"]],
            "total_mass": calibration["total_mass"], "counted_share": calibration["counted_share"],
            "machinery_induced_share": calibration["machinery_induced_share"]}


def _result(result: dict, threshold: "float | None" = None, places: "int | None" = None) -> dict:
    """The parts of the library's result that are read, in the shape of `_view`."""
    from lib.telemetry import substrate

    rows = substrate.ranking(result)
    view = {"counts": result["counts"], "ranking": [[row["place"], row["mass"]] for row in rows],
            "machinery": {row["place"]: result["places"][row["place"]]["machinery_mass"] for row in rows},
            "ties": substrate.ties(rows), "threshold": threshold}
    if threshold is not None:
        view["findings"] = _finding_rows(substrate.findings(result, threshold))
    if places is not None:
        view["calibration"] = _calibration_view(substrate.calibrate(result, places))
    return view


def _library(path: Path, registry: "dict | None" = None) -> dict:
    """The product's library over a private record at the cutoff, through its own readers."""
    from lib.telemetry import report, store, substrate

    conn = store.open_record_readonly(path)
    try:
        events = report.tasks_with_events(conn)
        return substrate.compute([task for task, _ in events], report.difficulties(conn, task_events=events),
                                 SCOPE_DAY + timedelta(minutes=CUTOFF), WEEK / 1440, registry=registry)
    finally:
        conn.close()


def _command(argv: list) -> "tuple[int, dict]":
    """The product's own command over the private record the profile points to: its exit and
    its JSON answer, empty when it printed none."""
    out = io.StringIO()
    with redirect_stdout(out):
        code = acceptance.load_script("improvement-scan").main(
            ["substrate", "--format", "json", "--now", _at(CUTOFF), *argv])
    text = out.getvalue().strip()
    return code, json.loads(text) if text else {}


def _threshold() -> float:
    """The threshold the order set, from the row of the config the product's command reads."""
    for line in (acceptance.SCRIPTS.parent / "config.md").read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 3 and cells[1] == f"`{THRESHOLD_KEY}`":
            return float(cells[2].strip("`"))
    raise acceptance.ContractError(f"config.md holds no `{THRESHOLD_KEY}` row")


def _spend_gaps(findings: list, hand: dict) -> list:
    """Why the spend a place's finding shows is not what its tasks' token rows cost by hand
    (`hand`: {place: dollars}). The cost of a row is counted from the declaration's tokens and
    the hand price, never from the answer: a finding's own number is no unit for another. A cost
    that is no finite number, or no number at all, differs from every hand count."""
    shown = {row["place"]: row.get("spend_usd") for row in findings}
    return [f"the spend of {place} is {shown.get(place, 'not shown')}, not {cost}"
            for place, cost in hand.items()
            if type(shown.get(place)) not in (int, float) or shown[place] != cost]


def _independent(root: Path) -> "tuple[list, dict]":
    """The independent reading: a declared record where each rule of the weighing is one
    difficulty's own, and one where parent paths cross, read through the library and the
    command and held to numbers counted by hand and to the order's arithmetic. Returns (why the
    product differs, what it gave)."""
    from lib.telemetry import substrate

    registry, threshold = _tuples(substrate.load_registry()), _threshold()
    world, path = _world(), root / "record.sqlite"
    _write(path, world)
    expected = weigh(world, registry)
    violations = _apart({name: HAND[name] for name in ("counts", "ranking", "machinery", "ties")},
                        _view(expected, registry, machinery=True), "the order's arithmetic against the hand count")
    violations += _apart(HAND["findings"], {str(BOUNDARY): _findings(expected, BOUNDARY),
                                            str(BOUNDARY + 1): _findings(expected, BOUNDARY + 1)},
                         "the order's findings against the hand count")
    violations += _apart(HAND["calibration"], _calibrate(expected, registry, 2),
                         "the order's calibration against the hand count")
    library = _view(expected, registry, machinery=True, places=2)
    read = _result(_library(path), places=2)
    violations += _apart(library, read, "the library's reading of the declared record")
    violations += _unbounded(read, "the library's reading of the declared record")

    paths, held = _diamond(), root / "paths.sqlite"
    _write(held, paths)
    crossed = weigh(paths, PRIVATE)
    counted = sorted(HAND_PATHS.items(), key=lambda row: (-row[1], row[0]))
    violations += _apart({"ranking": [list(row) for row in counted], "total_mass": sum(HAND_PATHS.values())},
                         {"ranking": [row[:2] for row in crossed["ranking"]],
                          "total_mass": sum(mass for _place, mass, _induced in crossed["ranking"])},
                         "the places over parent paths against the hand count")
    paths_read = _result(_library(held, _shape(PRIVATE)), places=2)
    paths_view = _view(crossed, PRIVATE, machinery=True, places=2)
    violations += _apart(paths_view, paths_read, "the library's reading of the parent paths")
    violations += _unbounded(paths_read, "the library's reading of the parent paths")

    asked = {"default": ([], threshold), "boundary": (["--threshold", str(BOUNDARY)], BOUNDARY),
             "beyond": (["--threshold", str(BOUNDARY + 1)], BOUNDARY + 1),
             "above": (["--threshold-above-max"], HAND["ranking"][0][1] + 1),
             "calibrated": (["--calibrate", "--places", "2"], None)}
    top = max(mass for _place, mass in HAND["ranking"])
    own = {"default": _view(expected, registry, threshold), "boundary": _view(expected, registry, BOUNDARY),
           "beyond": _view(expected, registry, BOUNDARY + 1), "above": _view(expected, registry, top + 1),
           "calibrated": _view(expected, registry, places=2)}
    answers, codes, given = {}, {}, {}
    with private_profile(root / "command") as record:
        _write(record, world)
        for name, (argv, at) in asked.items():
            codes[name], given[name] = _command(argv)
            # An answer printed behind a refusal is not read as the command's.
            answers[name] = _answer(given[name], at) if codes[name] == 0 else None
            if answers[name] is not None and at is None:
                answers[name]["calibration"] = _calibration_view(given[name]["calibration"])
        violations += _exits(codes, "the command's reading of the declared record")
        for name in own:
            violations += _unbounded(given[name], f"the command's answer {name}")
        # The spend is held to the hand count of the declaration's token rows: a place of the
        # boundary's four places, and the one place beyond it, where imported history alone
        # shows a spend of none.
        for name, hand in (("boundary", HAND_SPEND), ("beyond", {"resolution": HAND_SPEND["resolution"]})):
            if codes[name] == 0:
                violations += _spend_gaps(given[name]["findings"], hand)
    violations += _apart(own, answers, "the command's reading of the declared record")
    return violations, {"library": library, "paths": paths_view, "command": answers, "exits": codes}


# --- the historical fixture -------------------------------------------------------------------
def _fixture_rows() -> list:
    """The imported history as the order weighs it, read from the fixture's file alone: (the row,
    whether machinery induced the cause, the registry entry or `none`, the place)."""
    from lib.telemetry import align

    return [(index, bool(row["machinery_induced"]), row["mechanism"] or "none", row["functional_place"] or "none")
            for index, row in enumerate(align.read_jsonl(align.fixture_path(".jsonl")))]


def _filed_rows(record: Path) -> "tuple[list, list]":
    """(the names the record reads the fixture's rows as; the origin each row was filed under, in
    the order of the rows of the fixture)."""
    from lib.telemetry import align, report, store

    conn = store.open_record_readonly(record)
    try:
        names = sorted(row["difficulty"] for row in report.difficulties(conn))
        origins = [origin for _row, origin in conn.execute(
            "SELECT fixture_row, origin FROM causes WHERE provenance = ? ORDER BY fixture_row", (align.SOURCE,))]
    finally:
        conn.close()
    return names, origins


def _fixture(record: Path, evidence: dict, spec: acceptance.Spec) -> list:
    """The historical fixture filed by the importer's own path and read by the product's readers,
    held to the order's rules counted from the fixture's file alone, to the identity the order
    pins and to the calibration it keeps. A second origin files nothing again; a census that lost
    rows reads as the rows it holds and is refused by the product's own check; a third origin
    restores the rows under the names they had. Returns why the product differs; what it gave is
    added to `evidence`."""
    from lib.telemetry import importer, substrate

    registry, rows = _tuples(substrate.load_registry()), _fixture_rows()
    expected = weigh(World(), registry, imported=rows)
    identity, drift = expected_identity()
    filed = filed_fixture()
    top = max(mass for _place, mass, _induced in expected["ranking"])
    violations = [f"the fixture: {reason}" for reason in drift + identity_rejections(filed, identity)]
    held = _view(expected, registry, THRESHOLD)
    read = _result(_library(record, _shape(registry)), THRESHOLD, places=PLACES)
    violations += _apart({**held, "calibration": _calibrate(expected, registry, PLACES)}, read,
                         "the library's reading of the fixture")
    violations += _unbounded(read, "the library's reading of the fixture")
    answers, codes, given = {}, {}, {}

    def read(name: str, argv: list, at: "float | None") -> "dict | None":
        """The command's answer reduced for the reading, or None where the command refused: an
        answer printed behind a refusal is not read as the command's."""
        codes[name], given[name] = _command(argv)
        answers[name] = _answer(given[name], at) if codes[name] == 0 else None
        if answers[name] is not None and "calibration" in given[name]:
            answers[name]["calibration"] = _calibration_view(given[name]["calibration"])
        return answers[name]

    for name, (argv, at) in (("default", ([], THRESHOLD)), ("above", (["--threshold-above-max"], top + 1)),
                             ("calibrated", (["--calibrate", "--places", str(PLACES)], None))):
        read(name, argv, at)
    violations += _exits(codes, "the command's reading of the fixture")
    for name in given:
        violations += _unbounded(given[name], f"the command's answer {name}")
    violations += _apart({"default": held, "above": _view(expected, registry, top + 1),
                           "calibrated": _view(expected, registry, places=PLACES)}, answers,
                         "the command's reading of the fixture")
    # The distribution the order pins on this fixture alone: the places of at least the threshold,
    # each by the rows it holds, which are all of unknown time, no task's and of no cost.
    at_threshold = [[place, mass, mass // FALLBACK, [], 0.0, 0, mass // FALLBACK, 0.0]
                    for place, mass in sorted(IDENTITY["mass_at_28"].items(), key=lambda row: (-row[1], row[0]))]
    violations += _apart({"findings": at_threshold}, answers["default"], "the order's places at the threshold")
    # The check decides on both sides of the least count asked of it and of the threshold it is
    # held to, each as the arithmetic of the fixture says.
    least = spec.min_calibration_findings
    held_to = THRESHOLD if spec.expect_threshold is None else spec.expect_threshold
    if type(least) is not int or least < 1 or type(held_to) not in (int, float) or not math.isfinite(held_to):
        raise acceptance.ContractError(f"the check of the fixture is asked for {least!r} findings at {held_to!r}, "
                                       "which are no count of findings and no threshold")
    reaches = len(_findings(expected, held_to))
    checks = {"asked": (least, held_to, 0 if reaches >= least else 1),
              "more": (PLACES + 1, THRESHOLD, 1), "another": (PLACES, THRESHOLD - 1, 1)}
    decisions = {}
    for name, (count, threshold, wanted) in checks.items():
        decisions[name] = _command(["--check", "--min-findings", str(count), "--expect-threshold",
                                   str(int(threshold))])[0]
        if decisions[name] != wanted:
            violations.append(f"the command's check {name} answers {decisions[name]}, not {wanted}")

    names, origins = _filed_rows(record)
    lost = filed_fixture(shorten=LOST)
    violations += _apart({"rows": len(rows)}, {"rows": len(origins)}, "the origins of the fixture's rows")
    shortened = _result(_library(record, _shape(registry)), THRESHOLD)
    violations += _apart(_view(weigh(World(), registry, imported=rows[LOST:]), registry, THRESHOLD),
                         shortened, "the library's reading of the shortened census")
    violations += _unbounded(shortened, "the library's reading of the shortened census")
    if not identity_rejections(lost, identity):
        violations.append("the shortened census is read as the fixture's identity")
    importer._import_fixture_causes(importer._Run("fixture:third", None))
    restored = filed_fixture()
    after, filed_under = _filed_rows(record)
    violations += [f"the fixture: {reason}" for reason in identity_rejections(restored, identity)]
    if names != after:
        violations.append("the rows lost are restored under other names than they were filed under")
    if filed_under[LOST:] != origins[LOST:] or set(filed_under[:LOST]) != {"fixture:third"}:
        violations.append(f"the origins after the third filing are {sorted(set(filed_under))}, not the first "
                          "filing's outside the rows lost and the third filing's inside them")
    evidence["fixture"] = {"identity": filed, "shortened": lost, "reading": answers, "exits": codes,
                           "checks": decisions}
    return violations


# --- the rules the readers do not hold yet ----------------------------------------------------
def _rule_world(case: dict) -> World:
    """One task and one difficulty as the rule's case declares it."""
    session = "one-root"
    return World(tasks=(("one", case["status"], False),), sessions=((session, None, "one"),),
                 acts=tuple((session, fields, minute) for fields, minute in case["acts"]),
                 causes=tuple((session, 0, False, "none", place, minute) for place, minute in case["critiques"]),
                 losses=case.get("losses", ()))


def _rules(root: Path) -> "tuple[list, list]":
    """What the product's readers give on each rule they do not hold yet: (why a reading differs
    from everything the case declares, the rules still owed with what the readers gave). A rule
    is held when the reader weighs the difficulty as the order requires and credits the places
    the order credits; where it does not, the reading is owed and is left as such, and a reading
    the case neither requires nor names as the reader's present answer is a difference."""
    violations, owed = [], []
    for index, case in enumerate(RULE_CASES):
        path = root / f"rule-{index}.sqlite"
        _write(path, _rule_world(case))
        observed = scope_read(path, case["at"])
        gaps = reading_gaps(observed["weighed"], case["required"])
        if not gaps and observed["places"] == case["places"]:
            continue
        name = f"the rule of {case['rule']}"
        if gaps and observed["weighed"] not in case["masked"]:
            violations.append(f"{name}: the reader gives {observed['weighed']}, which the order neither "
                               "requires nor names as its present answer")
        violations += scope_validator_refusals(name, case["required"], list(case["masked"]))
        owed.append({"kind": "rule", "source": FAMILY.name, "obligation": case["rule"],
                     "gaps": sorted(gaps), "reading": {"weighed": sorted(observed["weighed"].items()),
                                                       "places": observed["places"]}})
    return violations, owed


# --- the family and the mode ------------------------------------------------------------------
FAMILY = acceptance.Family(
    "substrate-mass", ("substrate",), None, None, (FAULT,), tuple(LIVE.values()),
    entries=("improvement-scan._substrate_run", "lib.telemetry.substrate.compute",
             "lib.telemetry.substrate.calibrate"))


def _positive(spec) -> dict:
    """The declared record, the fixture and each rule's own record read by the product and held
    to the order's arithmetic. What the readers do not hold yet is owed, never covered."""
    root = Path(spec.root)
    violations, evidence = _independent(root)
    with private_profile(root / "fixture") as record:
        violations += _fixture(record, evidence, spec)
    not_held, owed = _rules(root)
    found = violations + not_held
    return {"ok": not found, "diagnostic": found[0] if found else None, "violations": found,
            "evidence": evidence, "owed": owed}


def _census(record: Path) -> "tuple[dict, list]":
    """What the record holds that a weighing reads, row by row: each cause of the fixture with
    every column its weight or its place depends on, by its row of the fixture, and the tasks
    with their status and weight class."""
    from lib.telemetry import align, store

    conn = store.open_record_readonly(record)
    try:
        causes = {row[0]: tuple(row[1:]) for row in conn.execute(
            "SELECT fixture_row, cause_id, session, difficulty_index, cause_category, "
            "cause_category_table_version, machinery_induced, mechanism, mechanism_table_version, "
            "functional_place, functional_place_table_version, cause_note, origin, imported, "
            "fixture_sha256, mechanism_basis, place_basis, alignment_session, "
            "alignment_difficulty_index, interval_minutes, interval_unknown FROM causes "
            "WHERE provenance = ? ORDER BY fixture_row", (align.SOURCE,))}
        tasks = [tuple(row) for row in conn.execute(
            "SELECT origin, task_id, epoch, status, weight_class, synthetic FROM tasks "
            "ORDER BY origin, task_id, epoch")]
    finally:
        conn.close()
    return causes, tasks


def _only_the_fault(held: "tuple[dict, list]", read: "tuple[dict, list]", rows: list, when: str) -> None:
    """Refuse unless the record read `read` differs from the record read `held` by the fault
    alone: the rows `rows` of the fixture differ in the columns the fault takes and in no other,
    no other row differs, no row was added or lost, and no task differs in its status or weight."""
    before, before_tasks = held
    after, after_tasks = read

    def beside(row: int) -> bool:
        kept = tuple(value for index, value in enumerate(before[row]) if index not in TAKEN)
        return tuple(value for index, value in enumerate(after[row]) if index not in TAKEN) != kept

    moved = sorted(row for row in before if before[row] != after.get(row))
    altered_beside = sorted(row for row in moved if row in after and beside(row))
    if moved != sorted(rows) or altered_beside or set(after) != set(before) or before_tasks != after_tasks:
        raise acceptance.ContractError(
            f"the record differs from the one read before the fault by more than the fault {when}: "
            f"rows moved {moved} for rows {sorted(rows)} of the fixture, rows moved outside the columns "
            f"the fault takes {altered_beside}, rows added {sorted(set(after) - set(before))}, rows lost "
            f"{sorted(set(before) - set(after))}, tasks {'moved' if before_tasks != after_tasks else 'as they were'}")


def _negative(spec, fault: str) -> dict:
    """`missed-qualifying-place`: a place that qualifies lost from the record. The baseline is
    shown first: the fixture filed and read whole ranks exactly the places the order names at the
    threshold. The same record is then altered by one thing alone: the place `verification` is
    taken from every row that holds it. Two readings of the record's rows, before the fault and
    after it, show that nothing else moved: no other row, no column beside the three the fault
    takes, no task in its status or weight.

    The control refuses only on proof that the place is gone from the ranking at the threshold
    and that every other place keeps its mass, as the order's arithmetic of the altered fixture,
    the library and the command each read it; each of those facts is its own reason. A baseline
    that is not the fixture's identity, a fault that moved anything else, or a reading that
    differs from the arithmetic in any other way is a defect of this control and is never a
    refusal. A command or a library that still ranks the place after the fault escaped the
    control."""
    from lib.telemetry import align, cause, store, substrate

    if fault != FAULT:
        raise acceptance.ContractError(f"the family knows no fault {fault!r}")
    registry, rows = _tuples(substrate.load_registry()), _fixture_rows()
    stripped = sorted(row[0] for row in rows if PLACE in _ranked((row[1], row[2], row[3]), registry))
    altered = [(row, False, "none", "none") if row[0] in set(stripped) else row for row in rows]
    whole, after = (weigh(World(), registry, imported=part) for part in (rows, altered))
    kept = {place: mass for place, mass, _induced in whole["ranking"] if place != PLACE}
    # By hand from the fixture alone: the rows at the place score the fallback each, there and
    # nowhere else, and the order pins both the score they leave and the places ranked.
    order = [[place, mass] for place, mass in sorted(IDENTITY["mass_at_28"].items(), key=lambda r: (-r[1], r[0]))]
    if (len(stripped) * FALLBACK != IDENTITY["mass_at_28"][PLACE]
            or {place: mass for place, mass, _induced in after["ranking"]} != kept
            or [[place, mass] for place, mass, _induced in whole["ranking"] if mass >= THRESHOLD] != order):
        raise acceptance.ContractError(
            f"the fixture does not admit the fault as one change: {len(stripped)} rows at {PLACE} score "
            f"{len(stripped) * FALLBACK} for the order's {IDENTITY['mass_at_28'][PLACE]}, the places beside "
            f"it score {kept} before the fault and after it "
            f"{dict((place, mass) for place, mass, _induced in after['ranking'])}")
    with private_profile(Path(spec.root) / "fixture-fault") as record:
        identity, drift = expected_identity()
        baseline = filed_fixture()
        refused = drift + identity_rejections(baseline, identity)
        if refused:
            raise acceptance.ContractError(f"the fault's baseline is not the fixture's identity: {refused[0]}")
        code, payload = _command([])
        first = _answer(payload, THRESHOLD) if code == 0 else None
        shown = _apart(_view(whole, registry, THRESHOLD), first, "the command's reading of the baseline")
        if code != 0 or shown:
            raise acceptance.ContractError(f"the fault's baseline is not read as the fixture is: "
                                           f"{shown[0] if shown else f'the command exits {code}, not 0'}")
        held = _census(record)
        conn = store.open_for_merge()
        try:
            conn.execute("UPDATE causes SET machinery_induced = 0, mechanism = ?, functional_place = ? "
                         "WHERE provenance = ? AND functional_place = ?",
                         (cause.NO_MECHANISM, "none", align.SOURCE, PLACE))
            changed = conn.execute("SELECT changes()").fetchone()[0]
            conn.commit()
        finally:
            conn.close()
        if changed != len(stripped):
            raise acceptance.ContractError(f"the fault moved {changed} rows, the fixture holds {len(stripped)} at {PLACE}")
        _only_the_fault(held, _census(record), stripped, "as it was applied")
        reading = filed_fixture()
        _only_the_fault(held, _census(record), stripped, "after the readings")
        wanted = _view(after, registry, THRESHOLD)
        library = _result(_library(record, _shape(registry)), THRESHOLD)
        code, payload = _command([])
        last = _answer(payload, THRESHOLD) if code == 0 else None
        if code != 0:
            raise acceptance.ContractError(f"the command exits {code} on the altered record, not 0")
        if PLACE in {row[0] for view in (library, last) for row in view["findings"]}:
            # The fault is in the record and a reader still ranks the place it was taken from.
            still = {name: sorted(row[0] for row in view["findings"])
                     for name, view in (("the library", library), ("the command", last))}
            return {"escaped": f"the record lost {PLACE} at {len(stripped)} rows and is still read ranking it "
                              f"at {THRESHOLD}: {still}", "fault": fault,
                    "observed": {"rows at the place": len(stripped), "ranking": still, "census": reading}}
        differences = _apart(wanted, library, "the library's reading of the altered record")
        differences += _apart(wanted, last, "the command's reading of the altered record")
        differences += _unbounded(library, "the library's reading of the altered record")
        differences += _unbounded(last, "the command's reading of the altered record")
        if differences:
            raise acceptance.ContractError(f"the altered record is not read as it is: {differences[0]}")
    # What the census of the altered fixture is by hand: the rows at the place are counted
    # without one and score nothing there; every other place keeps the score read before the fault.
    by_hand = {"placed_score": IDENTITY["placed_score"] - len(stripped) * FALLBACK,
               "without_place": IDENTITY["unplaced_counted_only"] + len(stripped),
               "ranked_at_28": sorted(place for place in IDENTITY["mass_at_28"] if place != PLACE)}
    moved = [f"{name} is {reading.get(name)}, not {value}" for name, value in by_hand.items()
             if reading.get(name) != value]
    moved += [f"the place {place} scores {reading['mass'].get(place)}, not {mass}"
              for place, mass in kept.items() if reading["mass"].get(place) != mass]
    if moved:
        raise acceptance.ContractError("the altered record's census differs from the fixture's by more than "
                                       f"the fault: {moved[0]}")
    still = [row[0] for row in last["findings"]]
    return {"rejected": [
        f"{fault}: the record no longer ranks {PLACE} at {THRESHOLD}; it ranks {still}",
        f"{fault}: {len(stripped)} rows no longer score at {PLACE}; the fixture's places score "
        f"{reading['placed_score']}, not {IDENTITY['placed_score']}",
        f"{fault}: {len(stripped)} rows more are counted without a place and ranked nowhere: "
        f"{reading['without_place']}, not {IDENTITY['unplaced_counted_only']}"],
        "fault": fault,
        "observed": {"rows at the place": len(stripped), "ranking": last["ranking"], "census": reading}}


def asked_of(args) -> dict:
    """The options of the mode's row as the parsed command line gives them, an absent one as None.
    The threshold asked for is a number where the text is one and the text itself otherwise, so
    that a line is refused for what it says and never for the way the command line carries it."""
    asked = {name: getattr(args, name, None) for name in OPTIONS}
    text = asked["expect_threshold"]
    if isinstance(text, str):
        try:
            asked["expect_threshold"] = float(text)
        except ValueError:
            pass
    return asked


def option_refusals(asked: dict) -> list:
    """Why the options as given are no reading the order asks for: a number bounding the
    calibration is given only with the calibration, the threshold it is held to is the order's
    own row and the least count of findings is at least one."""
    refused = []
    for name in ("expect_threshold", "min_calibration_findings"):
        if asked[name] is not None and not asked["calibration"]:
            refused.append(f"unrecognized options: --{name.replace('_', '-')} is given without --calibration")
    threshold = asked["expect_threshold"]
    if threshold is not None and (isinstance(threshold, str) or threshold != _threshold()):
        refused.append(f"unrecognized option value: --expect-threshold {threshold} is not the "
                       f"order's {_threshold()}")
    if asked["min_calibration_findings"] is not None and asked["min_calibration_findings"] < 1:
        refused.append(f"unrecognized option value: --min-calibration-findings {asked['min_calibration_findings']} "
                       "is no count of findings")
    return refused


def spec_of(args) -> acceptance.Spec:
    """The contract run the options ask for: every field of the contract specification the parsed
    command line carries, the mode's own reading beside the families and each reading with its
    controls. The coverage of an exit is the difficulty-scope family's to read."""
    fields = {field.name: getattr(args, field.name) for field in dataclasses.fields(acceptance.Spec)
              if hasattr(args, field.name)}
    # A number the line leaves out is the specification's own, not an absent one; a threshold
    # given is the number the line names.
    if "expect_threshold" in fields:
        fields["expect_threshold"] = asked_of(args)["expect_threshold"]
    for name in ("expect_threshold", "min_calibration_findings"):
        if fields.get(name) is None:
            fields.pop(name, None)
    fields.update(substrate=True, require_positive_and_negative=True,
                  verify_difficulty_scope=bool(fields.get("verify_difficulty_scope") or args.require_exit_coverage))
    return acceptance.Spec(**fields)


def owing(spec: acceptance.Spec, families: list) -> list:
    """The live evidence a run cannot take, one row per obligation: the working record, each
    rule the readers do not hold yet and what each enabled contract family owes."""
    rows = [{"source": FAMILY.name, "obligation": obligation} for obligation in LIVE.values()]
    return rows + [{"source": family.name, "obligation": obligation}
                   for family in families if spec.enabled(family) for obligation in family.live]


def enableable(families: list) -> list:
    """The contract families the options of the mode's row can enable."""
    return [family for family in families if set(family.flags) & set(FAMILY_FLAGS)]


def unreached_rows(families: list) -> list:
    """Each product function a family names that the delivery does not hold, as rows."""
    return [{"mode": COMMAND, "kind": "product entry", "source": family.name, "obligation": reason}
            for family in (*families, FAMILY) for entry in family.entries
            for reason in (acceptance.unreached(entry),) if reason]


def owed(families: list) -> list:
    """What no run of this version of the mode can take, one row per item: the live evidence of
    the mode and of each family its row can enable, and each product function a family names
    that the delivery does not hold."""
    families = enableable(families)
    rows = [{"mode": COMMAND, "kind": "live evidence", "source": family.name, "obligation": obligation}
            for family in (FAMILY, *families) for obligation in family.live]
    return rows + unreached_rows(families)


def substrate(args, families: list) -> "tuple[int, dict]":
    """The mode's exit code and report. The private readings run first: a reading that finds a
    defect, a control that escapes and a reading that cannot be taken are its answers. Where
    every private reading holds, the working record is still not read and the run answers 2
    naming what it owes: no reading of a private record stands in for it.

    A control asked for by name (`--fault`) answers 1 only when its own reading refused the
    fault and nothing else on the stand differed. A fault the control did not catch answers 2
    with the stand's own words for it: a miss is neither a refusal nor a proof. A fault beside
    which another reading differed answers 2 as well: that is no answer about the fault."""
    asked = asked_of(args)
    base = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked}
    refused = option_refusals(asked)
    if refused:
        return MISSING, {**base, "ok": False, "refused": refused, "diagnostic": refused[0]}
    spec = spec_of(args)
    owed_rows = owing(spec, families)
    code, run = acceptance.run_guarded(spec, (*families, FAMILY))
    # Each rule the product's readers do not hold yet is owed beside the live evidence of the
    # family that owes it, with what they gave on its own record: a private reading that holds
    # is no proof of such a rule.
    for entry in run.get("families", []):
        if entry["family"] == FAMILY.name:
            owed_rows[len(FAMILY.live):len(FAMILY.live)] = entry["modes"].get("owed", [])
    report = {**base, **run, "missing_inputs": owed_rows}
    if code == PROVED:
        if spec.fault is not None:
            return MISSING, {**report, "ok": False, "escaped": spec.fault, "diagnostic": run["diagnostic"]}
        return MISSING, {**report, "ok": False,
                         "diagnostic": f"missing input: live evidence for {owed_rows[0]['source']}: "
                                       f"{owed_rows[0]['obligation']}"}
    return code, report


FAMILY.positive, FAMILY.negative = _positive, _negative
