"""The `events` mode of the acceptance command behind the product's own check-events.

Difficulty removed: the order's reconciliation of every act of a task could be read as passed from
the exit of the product's own check, although that check counts the acts the engine state and the
gate log hold and matches each to any live row of the same act key within two seconds. It says
nothing of a live row no act holds, or of a row of the record that no spool holds — one replaced by
another of the same key at a near time, or a second copy of a neighbouring act's row beside a
missing one — which the counts of acts, rows and matches cannot tell from the record the spools
hold. Nor does it tell an act whose only support is the time window of another command's row from
a step that command really performed, and a known-loss entry excused any act within two seconds
and passed silently when it excused nothing. One path runs the readings on private worlds whose
acts, rows and spool lines are counted here by hand from what the world wrote, never from the code
under judgment, and reads what the product answers to each.

The world holds one task, a root session and a child session, and thirteen acts of the kinds the
order reconciles: commands, the root session's two transitions, a decision, a recording attempt no
result completes (a partial start: a command a later gate blocked after it logged its attempt), a
run of the final verification and a dispatch refused before its child ran — the last three are the
only record their command left in the engine history — three gate evaluations of the gate log, two
of them of one gate two seconds apart, and the child session's own acts. Each has the live row the
product's own replay files from a spool. Each reading runs only as the command line asks it:

- `--task`: the task whose acts are read; every reading reads that task alone.
- the reconciliation (asked by every reading): one act, one row, one spool line. A live row of the
  record is the line of its event id in a spool of its session, equal to it in every column the
  record holds, and a live row that names an act has that act's key and time; an act has one live
  row of its session within the tolerance of 2 s, and one alone; a live row has one act within the
  tolerance. A row replaced by another of the same key at a near time, and a second row of one act
  beside a missing row of its neighbour, keep every count the product reads and fail here. An act
  the product reports as covered by the window of another command's row is not a reconciled act: a
  row of another verb is no live row of its own. An act a known-loss entry excuses, by session, key
  and time, is reconciled through that entry, and every other act without a live row is named. No
  imported row a live row supersedes is left in the record to be counted twice. Two acts of one key
  at one time are two acts, each on its own row: a history logged to the second holds two acts of
  one second at one time. A spool line that repeats an earlier line of one event id unchanged is
  one event delivered twice and is one row; one that shares an id with an earlier line and
  disagrees with it is named.
- `--sealed`: nothing of the task is queued, skipped or later than the cut. The record holds
  every complete line the task's sessions spooled before the offset the replay would read: each is
  held by a live row of the record that equals it in every column; the offset ends a line; no complete line
  waits past the offset; no unfinished line ends a spool; no line carries no event; no two lines of
  one event id disagree; and no live row and no act is dated after a cut taken before the reading.
  An offset ahead of what the record holds is an incorrect partial prefix. Each kind of line the
  record skipped is named apart, at the byte it starts: one queued past the offset, one unfinished
  at the end of a spool, one before the offset in no row, and one that carries no event, beside
  the count the record still holds of those.
- `--require-loss-evidence`: each loss the product counts is exact only when the engine state of
  every session of the task is read: a session whose state is not there or not readable leaves its
  acts unknown and the count a lower bound. Every act without a live row is a loss, whatever class
  the product gives it, and the acts the product sorts into its classes are the world's own by
  session, key and time. The count is named measured, measured zero or unknown; an answer that
  leaves a class out is no answer. A known-loss entry excuses the act it names — at the entry's own
  ts, or at most two seconds from it — and never an act another entry is nearer to; an entry that
  excuses no act, among them a second entry naming one act, is refused.
- `--verify-stage-history`: the stages each session entered are rebuilt from its history's
  transitions; a row of a transition is held by one transition, the stage the state holds as current
  is the one last entered, and an act that names a stage names one a transition entered. The Git
  pair of a stage is not rebuilt here: no private world holds a repository and the corroborated
  recovery of a stage, which is the live evidence the mode owes.

The world's rows reach its record by the product's own replay of a spool written as the product
writes it, so the rows carry what the product files and not what this module presumes of it. The
product is read through the function its `check-events` command serves, on a connection that
cannot write: the command itself first replays the spool of the task's opening session into the
record, which would refresh the evidence under examination and drain the bytes `--sealed` must
still find queued.

A reading that finds the product at fault on a whole world is a rejection (1) naming it. A reading
whose input the stand cannot give is missing evidence (2). Each reading is held to its controls:
a world altered in one place must be answered as the world counts it — a finding, an unreadable
reading, the product's own refusal or a measured value — and a control that escapes is named, never
counted as covered. The working profile — its record, its spools, its gate log of several hundred
megabytes and the engine states of its sessions — is live evidence this version does not take,
because reading it whole is a load the order authorizes apart: the mode names each obligation and
answers 2 also when every private reading proved.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "events"
# The options of the mode's row: the task is every reading's input and each switch asks a reading.
OPTIONS = ("require_loss_evidence", "sealed", "task", "verify_stage_history")
READINGS = ("reconcile", "sealed", "loss_evidence", "stage_history")
# The two lines of the order name one task; the world is built for the task the command line names.
ORIGIN, EPOCH = "acceptance-events", "E1"
ROOT, CHILD = "R", "K"
# The acts of the world: (session, act key, seconds before the world was made, where the engine
# keeps it, the stage it names, or None where the engine's entry names no stage). `history` is
# logged in the engine's spelling of the verb, which the act key shows in the command line's;
# `attempt`, `run` and `refused` are logged under names of their own. As the engine enters a stage,
# each session's history holds one transition per stage it entered: the root session entered two
# stages, the child one.
ACTS = ((ROOT, "cli:classify", 3000, "history", 1),
        (ROOT, "cli:next-stage", 2950, "history", 1),
        (ROOT, "cli:next-stage", 2900, "history", 2),
        (ROOT, "cli:record-result", 2800, "history", 2),
        (ROOT, "cli:approve", 2850, "history", None),
        (ROOT, "cli:record-result", 2750, "attempt", 2),
        (ROOT, "gate:plan_review", 2700, "gate", None),
        (ROOT, "gate:difficulty", 2600, "gate", None),
        (ROOT, "gate:difficulty", 2598, "gate", None),
        (CHILD, "cli:next-stage", 2550, "history", 1),
        (CHILD, "cli:verify-final", 2500, "run", None),
        (CHILD, "cli:dispatch", 2450, "refused", 1),
        (CHILD, "cli:classify", 2400, "history", 1))
# Positions in ACTS: the act whose row a control replaces after the replay, the act a control
# covers by another command's row, and two evaluations of one gate two seconds apart.
REPLACED, COVERED, GATES = 0, 4, (7, 8)
# The act beside which a control writes a second act of the same key at the same time, as a history
# logged to the second holds two acts of one second, with the row of one alone or of both.
TWICE = 11
# The act a control of the known losses adds without a row, and how far the second such act lies.
UNROWED = (ROOT, "cli:replan", 2650, "history", 2)
SECOND_S = 0.5
# The controls of the known losses, by what the world hands the product: `offsets` are the
# distances in seconds of each entry's ts from the act it names (the same distance twice is a
# second entry naming one act), `known` the distances an entry excusing the act may lie at,
# `second` a second act without a row beside the first, `gates` one entry for each of the two gate
# evaluations in the order opposite to the acts', and `refused` the text of the product's own refusal.
EXCUSES = {"named": {"offsets": (0.0,), "known": (0.0,)},
           "edge": {"offsets": (2.0,), "known": (2.0,)},
           "past": {"offsets": (2.001,), "refused": "matches no history act"},
           "duplicate": {"offsets": (0.0, 0.0), "refused": "excuses no act"},
           "rowed": {"refused": "excuses no act"},
           "gates": {"gates": True},
           "one_of_two": {"offsets": (0.0,), "known": (0.0,), "second": True}}
# The act keys of a stage transition, in both spellings a live row may hold.
TRANSITIONS = ("cli:next-stage", "cli:next_stage")
# The classes into which the product sorts an act of the task. `lost_before_first_live` is a
# count; each other class is a list of acts.
CLASSES = ("lost_before_first_live", "lost_before_emitter", "known_losses", "excused", "missing", "covered")
# The classes whose acts have no live row of their own.
LOSS_CLASSES = ("lost_before_emitter", "known_losses", "excused", "missing")
# The time between an act and the row that records it; the tolerance of a match, which the order
# bounds at two seconds; and where the two edge controls place a row.
LAG_S, SLACK_S = 0.4, 2.0
TOLERANCE_MS = SLACK_S * 1000
# A row written this long after its act is outside the tolerance; this long, inside it.
LATE_S, NEAR_S = 2.5, 1.5
# A command of the root session whose row is written to the spool after the record took the rest.
QUEUED = (ROOT, "cli:close", 2400, "history", 2)
# Acts the engine holds that no row records: one earlier than every live row of its session, and
# one later than the cut.
LOST = (ROOT, "cli:classify", 5000)
LATE_ACT = (ROOT, "cli:classify", -7200)
# A live row of the root session that names no act, dated an hour after the cut.
AFTER_CUT = (ROOT, "hook:stop", -3600.0)
# The stage of the current-stage control, which no transition of the world enters.
OTHER_STAGE = 9
# A ledger line: the imported row of it has the id the product derives from these three, and a live
# row that names it supersedes that row.
SUPERSEDED = {"path": "/ledger.jsonl", "offset": 0, "sha256": hashlib.sha256(b"line\n").hexdigest()}
# The controls of the readings, by the reading that must answer each: what one world alters and
# what its reading must answer — a finding holding a text, an unreadable reading holding a text,
# the product's own refusal holding a text, a clean reading, or an observed value.
CONTROLS = (
    # the reconciliation: one act, one row, one spool line
    ("row_missing", "reconcile", {"gap": 2}, ("finding", "no live row")),
    ("row_of_the_later_of_two_acts_two_seconds_apart_missing", "reconcile", {"gap": GATES[1]},
     ("finding", "no live row")),
    ("act_excused_by_a_known_loss_reconciled", "reconcile", {"excuse": "named"}, ("clean", None)),
    ("row_outside_the_tolerance", "reconcile", {"late": 0}, ("finding", "no act holds")),
    ("row_inside_the_tolerance", "reconcile", {"near": 0}, ("clean", None)),
    ("row_under_another_session", "reconcile", {"foreign": True}, ("finding", "no live row")),
    ("second_row_of_one_act", "reconcile", {"duplicate": 1}, ("finding", "second live row")),
    ("row_lost_in_replay", "reconcile", {"torn": 1}, ("finding", "no live row")),
    ("row_replaced_by_another_at_a_near_time", "reconcile", {"replaced": True}, ("finding", "no spool holds")),
    ("second_row_of_one_act_and_no_row_of_its_neighbour", "reconcile", {"doubled": True}, ("finding", "no spool holds")),
    ("act_covered_by_another_call", "reconcile", {"covered": True}, ("finding", "covered by")),
    ("imported_row_a_live_row_supersedes_left_in_the_record", "reconcile", {"superseded": True}, ("finding", "supersede")),
    ("two_acts_one_time_one_row", "reconcile", {"twice": TWICE}, ("finding", "no live row")),
    ("two_acts_one_time_two_rows", "reconcile", {"twice": TWICE, "twice_row": True}, ("clean", None)),
    ("line_delivered_twice_unchanged", "reconcile", {"again": 1}, ("clean", None)),
    ("line_delivered_twice_unchanged_before_the_offset", "sealed", {"again": 1}, ("clean", None)),
    ("line_sharing_an_id_and_disagreeing", "reconcile", {"conflict": 1}, ("finding", "disagree")),
    ("line_sharing_an_id_and_disagreeing_before_the_offset", "sealed", {"conflict": 1}, ("finding", "disagree")),
    # the losses
    ("engine_state_unreadable", "loss_evidence", {"state": "unreadable"}, ("unreadable", "engine state")),
    ("engine_state_absent", "loss_evidence", {"state": "absent"}, ("unreadable", "engine state")),
    ("gate_log_absent", "loss_evidence", {"gate_log": "absent"}, ("unreadable", "gate log")),
    ("act_without_a_row_queue_drained", "loss_evidence", {"no_rows": CHILD}, ("observed", {"losses": {"measured": 4}})),
    ("loss_class_omitted", "loss_evidence", {"omit": "known_losses"}, ("unreadable", "no count for the class")),
    ("loss_counted", "loss_evidence", {"loss": True}, ("observed", {"losses": {"measured": 1}})),
    ("known_loss_excuses_the_act_it_names", "loss_evidence", {"excuse": "named"},
     ("observed", {"excused_by_known_loss": {"measured": 1}})),
    ("known_loss_two_seconds_from_the_act_excuses", "loss_evidence", {"excuse": "edge"},
     ("observed", {"excused_by_known_loss": {"measured": 1}})),
    ("known_loss_past_two_seconds_refused", "loss_evidence", {"excuse": "past"}, ("refused", "matches no history act")),
    ("second_entry_naming_one_act_refused", "loss_evidence", {"excuse": "duplicate"}, ("refused", "excuses no act")),
    ("entry_naming_an_act_with_its_row_refused", "loss_evidence", {"excuse": "rowed"}, ("refused", "excuses no act")),
    ("known_losses_two_acts_two_seconds_apart", "loss_evidence", {"excuse": "gates"},
     ("observed", {"excused_by_known_loss": {"measured": 2}})),
    ("one_entry_two_acts_without_rows", "loss_evidence", {"excuse": "one_of_two"}, ("observed", {"losses": {"measured": 2}})),
    ("two_acts_one_time_one_row_counted", "loss_evidence", {"twice": TWICE}, ("observed", {"losses": {"measured": 1}})),
    # the sealed cut
    ("spool_queued", "sealed", {"queued": True}, ("finding", "queued")),
    ("unfinished_line_ending_a_spool", "sealed", {"tail": True}, ("finding", "unfinished line")),
    ("offset_inside_a_line", "sealed", {"mid_line": ROOT}, ("finding", "ends no line")),
    ("cursor_inside_the_unfinished_line", "sealed", {"tail": True, "cursor": 10}, ("finding", "ends no line")),
    ("rejected_line_counted_by_the_record", "sealed", {"torn": 1},
     ("finding", "the record counts 1 of the task's sessions")),
    ("rejected_line_the_record_no_longer_counts", "sealed", {"torn": 1, "uncounted": True},
     ("finding", "the record counts 0 of the task's sessions")),
    ("live_row_apart_from_its_spool_line", "sealed", {"apart": 1}, ("finding", "differ from the spool line")),
    ("row_after_the_cut", "sealed", {"after_cut": True}, ("finding", "after the cut")),
    ("act_after_the_cut", "sealed", {"act_after_cut": True}, ("finding", "after the cut")),
    ("offset_ahead_of_the_record", "sealed", {"ahead": 1}, ("finding", "are not in the record")),
    ("row_replaced_after_the_replay", "sealed", {"replaced": True}, ("finding", "are not in the record")),
    # the stage history
    ("act_outside_the_stages_entered", "stage_history", {"stage": 7}, ("finding", "no transition")),
    ("current_stage_off_the_history", "stage_history", {"current": OTHER_STAGE}, ("finding", "current stage")),
)
# The live evidence of the mode, by the source that would hold it.
LIVE = {"record": "every act of the task matched to one live row of the working record that its "
                  "session's spool holds, and every live row naming an act held by one act, through "
                  "check-events on the working record",
        "spool": "each line the spools of the task's sessions hold before the working record's offset in "
                 "the record and each live row of the record a line of its session's spool",
        "engine state": "the engine state of each session of the task read, its losses measured, "
                        "unknown or a lower bound named apart",
        "gate log": "the gate evaluations of the task's sessions read from the working gate log",
        "known losses": "each entry of the working known-loss file excusing the act it names and "
                        "none left over, on the working record",
        "stage history": "the stages each session entered, and the Git pair of each stage rebuilt "
                         "from the repository and the corroborated recovery"}
LIVE_WHY = ("the working record, its spools, its gate log and the engine states of its sessions are read "
            "whole for this mode; that reading is a load the order authorizes apart, and no run of "
            "this version starts it")
_clock = datetime.now


class _Unreadable(Exception):
    """The stand cannot give a reading its input: no verdict of the product is read from it."""


class _Refused(Exception):
    """The product refused the evidence it was given, by its own rule: a refusal it owes is read as
    the answer to the control that asked for it."""


def _line(obj) -> bytes:
    return b"\n" + json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


def _key(act: list) -> str:
    """The act key of a history entry, in the engine's spelling."""
    return act[1][len("cli:"):].replace("-", "_") if act[3] == "history" else act[1]


def _entries(act: list, ts: str, alter: dict) -> "list[dict]":
    """The engine's history entries for one act, as the engine logs them. A recording attempt that a
    result completes and a dispatch that ran and was refused are held by the entry their command
    wrote beside them; the entry alone is the act otherwise."""
    where, stage = act[3], act[4]
    if where == "attempt":
        return [{"ts": ts, "event": "record_result_attempt", "stage": stage, "attempt": 1, "status": "passed"}] + (
            [{"ts": ts, "event": "record_result", "stage": stage, "status": "passed"}] if alter.get("complete") else [])
    if where == "run":
        return [{"ts": ts, "event": "verify_final_run", "outcome": "passed", "duration_s": 1.0}]
    if where == "refused":
        ran = [{"ts": ts, "event": "dispatch", "stage": stage, "kind": "developer", "returncode": 3}] \
            if alter.get("ran") else []
        return ran + [{"ts": ts, "event": "dispatch_refused", "stage": stage, "reason": "grant-widening"}]
    entry = {"ts": ts, "event": _key(act)}
    if stage is not None:
        entry["stage"] = stage
    if act[1] == "cli:approve":
        entry["by"] = "user"
    return [entry]


class World:
    """A private world under `base`, for the task named: the engine state of two sessions, a gate
    log, a spool and the record the product's own replay builds from it. `acts`, `rows` and
    `losses` are what the world holds, counted as it is written."""

    def __init__(self, base: Path, task: str, alter: "dict | None" = None) -> None:
        self.base, self.task, self.alter = base, task, dict(alter or {})
        self.now = datetime.now(timezone.utc)
        self.state_dir, self.gate, self.spool = base / "engine", base / "gate.jsonl", base / "spool"
        self.record = base / "r.sqlite"
        changed = self.alter
        self.acts = [list(act) for act in ACTS]
        if changed.get("loss"):
            self.acts.append([*LOST, "history", 1])
        if changed.get("stage"):
            self.acts.append([ROOT, "cli:classify", 2650, "history", changed["stage"]])
        if changed.get("act_after_cut"):
            self.acts.append([*LATE_ACT, "history", 2])
        # A second act of one key at the time of another, as a history logged to the second holds
        # two acts of one second: it has the row of a control's giving or none of its own.
        self.twin = None
        if changed.get("twice") is not None:
            self.acts.append(list(ACTS[changed["twice"]]))
            self.twin = len(self.acts) - 1
        self.queued = [list(QUEUED)] if changed.get("queued") else []
        self.acts += self.queued
        # The acts a control leaves without a row beyond those every world leaves without one: the
        # gate evaluations and the replans it gives a known-loss entry for instead of a row.
        excuse = changed.get("excuse")
        self.rowless = set(GATES) if excuse == "gates" else set()
        if excuse in EXCUSES and "offsets" in EXCUSES[excuse]:
            self.acts.append(list(UNROWED))
            self.rowless.add(len(self.acts) - 1)
            if EXCUSES[excuse].get("second"):
                self.acts.append([*UNROWED[:2], UNROWED[2] - SECOND_S, *UNROWED[3:]])
                self.rowless.add(len(self.acts) - 1)
        # A session whose engine state cannot be read holds no act the product can count.
        self.unread = {CHILD} if changed.get("state") in ("unreadable", "absent") else set()
        self.readable = [act for act in self.acts if act[0] not in self.unread]
        # The rows the world writes to its spools: one per act, each knowing the act it records,
        # but for the acts no row records, the queued act and the sessions whose spool the world
        # leaves out. A control covers one act by a long row of another verb instead.
        self.rows, self.row_acts, self.long = [], [], set()
        for index, act in enumerate(self.acts):
            after = LATE_S if changed.get("late") == index else NEAR_S if changed.get("near") == index else LAG_S
            session = ROOT if changed.get("foreign") and act[0] == CHILD else act[0]
            if changed.get("gap") == index or act in self.queued or tuple(act[:3]) in (LOST, LATE_ACT) \
                    or changed.get("no_rows") == act[0] or index in self.rowless:
                continue
            if changed.get("covered") and index == COVERED:
                self.rows.append([ROOT, "cli:drive", act[2] - LAG_S])
                self.row_acts.append(None)
                self.long.add(len(self.rows) - 1)
                continue
            if index == self.twin and not changed.get("twice_row"):
                # Without a row of its own the row the first act took is the one row of two acts.
                continue
            self.rows.append([session, act[1], act[2] - (LAG_S + 0.1 if index == self.twin else after)])
            self.row_acts.append(index)
            if changed.get("duplicate") == index:
                self.rows.append([act[0], act[1], act[2] - LAG_S - 0.5])
                self.row_acts.append(index)
        self.late_row = list(AFTER_CUT) if changed.get("after_cut") else None

    def at(self, before: float) -> str:
        """An ISO time `before` seconds before the world was made."""
        return (self.now - timedelta(seconds=before)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def ms(self, before: float) -> int:
        """The time `at` names, in the milliseconds the product reads an ISO time as."""
        from lib.telemetry import phases
        return phases._ms(self.at(before))

    def losses(self) -> "list | None":
        """The entries of a known-loss file the world hands the product, or None when it hands none."""
        excuse = self.alter.get("excuse")
        if not excuse:
            return None
        if excuse == "rowed":
            return [{"session": ROOT, "act": ACTS[REPLACED][1], "ts": self.at(ACTS[REPLACED][2]),
                     "cause": "killed after the save"}]
        if excuse == "gates":
            return [{"session": ROOT, "act": ACTS[n][1], "ts": self.at(ACTS[n][2]), "cause": f"gate {n - GATES[0] + 1}"}
                    for n in reversed(GATES)]
        return [{"session": ROOT, "act": UNROWED[1], "ts": self.at(UNROWED[2] + offset), "cause": f"{offset:g} s off"}
                for offset in EXCUSES[excuse]["offsets"]]

    def excused(self) -> list:
        """The known losses the world counts, each as the product reports one: the session, the act
        key as the product spells it, the time of the act and the cause of the entry that excuses it."""
        from lib.telemetry import live
        excuse = self.alter["excuse"]
        if excuse == "gates":
            return sorted((ROOT, live.normalized_source_key(ACTS[n][1]), self.ms(ACTS[n][2]),
                           f"known_loss:gate {n - GATES[0] + 1}") for n in GATES)
        return sorted((ROOT, live.normalized_source_key(UNROWED[1]), self.ms(UNROWED[2]),
                       f"known_loss:{offset:g} s off") for offset in EXCUSES[excuse]["known"])

    def state(self, session: str) -> dict:
        """The engine state of a session as the world wrote it: its history in time order, each entry
        as the engine logs it, and the stage its last transition entered as the current stage."""
        acts = [act for act in self.acts if act[0] == session and act[3] != "gate"]
        history = [entry for act in acts for entry in _entries(act, self.at(act[2]), self.alter)]
        history.append({"ts": self.at(2620), "event": "note"})
        history.sort(key=lambda entry: entry["ts"])
        entered = [act[4] for act in sorted(acts, key=lambda act: -act[2]) if act[1] in TRANSITIONS]
        return {"session_id": session, "task_id": self.task,
                "current_stage": self.alter.get("current", entered[-1] if entered else None), "history": history}

    def write(self) -> None:
        from lib.telemetry import emit, store
        self.state_dir.mkdir(parents=True)
        for session in (ROOT, CHILD):
            path = self.state_dir / f"{session}.json"
            if session == CHILD and self.alter.get("state") == "absent":
                continue
            text = "{" if session == CHILD and self.alter.get("state") == "unreadable" else json.dumps(self.state(session))
            path.write_text(text, encoding="utf-8")
        gates = [{"ts": self.at(act[2]), "session": act[0], "gate": act[1][len("gate:"):], "passed": True}
                 for act in self.acts if act[3] == "gate"]
        if not self.alter.get("gate_log"):
            self.gate.write_bytes(b"".join(json.dumps(row).encode("utf-8") + b"\n" for row in gates))
        with _resolved(self):
            conn = store.open_scratch(self.record)
            try:
                with conn:
                    conn.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (ORIGIN, self.task, EPOCH, "resolved", "medium", 0, self.at(6000), self.at(2400)))
                    for session in (ROOT, CHILD):
                        conn.execute("INSERT INTO sessions (session_id, task_origin, task_id, task_epoch, started_at) "
                                     "VALUES (?, ?, ?, ?, ?)", (session, ORIGIN, self.task, EPOCH, self.at(3600)))
                    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                                 "VALUES (?, ?, 'task', 'test:task', 'live', ?, ?)",
                                 (EPOCH, ROOT, self.at(3600), json.dumps({"action": "open", "task_id": self.task})))
            finally:
                conn.close()
            self.spool.mkdir(parents=True, exist_ok=True)
            # One row the spool holds torn, when a control asks for it: the product's replay files
            # it as a loss and the record then holds no row for that act.
            torn = self.alter.get("torn")
            lines = {}
            for index, (session, key, before) in enumerate(self.rows + ([self.late_row] if self.late_row else [])):
                # A live row that names the ledger line of an imported row supersedes that row.
                backref = SUPERSEDED if self.alter.get("superseded") and index == 0 else None
                line = _line({
                    "event_id": f"{session}-{index}", "session_id": session, "kind": "command", "time": self.at(before),
                    "provenance": "live", "backref": backref,
                    "fields": {"source_key": key, "duration_s": 3.0 if index in self.long else 0.0}})
                lines.setdefault(session, []).append(line[:-3] + b"\n" if torn == index else line)
                # A line delivered twice unchanged, or a second line sharing an event id with the first
                # and disagreeing with it, when a control asks for either: the product's replay files
                # the first and ignores the rest.
                if self.alter.get("again") == index:
                    lines[session].append(line)
                elif self.alter.get("conflict") == index:
                    # The same event with another duration: a line an event of its kind may carry,
                    # so the replay's refusal of the second line is the replay's own.
                    lines[session].append(_line({**json.loads(line),
                                                 "fields": {**json.loads(line)["fields"], "duration_s": 9.0}}))
            for session, rows in lines.items():
                if session != self.alter.get("no_rows"):
                    (emit.spool_path(session)).write_bytes(b"".join(rows))
            for session in (ROOT, CHILD):
                taken = store.replay(session)
                if taken["failed"] or taken["deferred"] or taken["torn"] != (1 if torn is not None and
                                                                            self.rows[torn][0] == session else 0):
                    raise _Unreadable(f"the product's replay of session {session} left its spool unread: {taken}")
            with _altered(self) as conn:
                # The ledger line a live row superseded is imported again after the replay: the imported
                # row stays in the record until a merge deletes it.
                if self.alter.get("superseded"):
                    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                                 "VALUES (?, ?, 'command', ?, 'imported', ?, ?)",
                                 (store.imported_row_id(SUPERSEDED["path"], SUPERSEDED["offset"], SUPERSEDED["sha256"]),
                                  ROOT, ACTS[0][1], self.at(ACTS[0][2] - LAG_S + 1), "{}"))
                # What a control takes from the record or adds to it after the replay, as a record
                # written by another path could: a row gone while the offset says taken; the first
                # row replaced by another of the same key at a near time; the later gate's row gone
                # and a second copy of the earlier gate's row beside it.
                ahead = self.alter.get("ahead")
                if ahead is not None:
                    conn.execute("DELETE FROM events WHERE event_id = ?", (f"{self.rows[ahead][0]}-{ahead}",))
                if self.alter.get("replaced"):
                    conn.execute("DELETE FROM events WHERE event_id = ?", (f"{ROOT}-{REPLACED}",))
                    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, fields) "
                                 "VALUES ('R-replaced', ?, 'command', ?, 'live', ?, ?)",
                                 (ROOT, ACTS[REPLACED][1], self.at(ACTS[REPLACED][2] - NEAR_S),
                                  json.dumps({"source_key": ACTS[REPLACED][1], "duration_s": 0.0})))
                if self.alter.get("doubled"):
                    first = self.rows.index([ROOT, ACTS[GATES[0]][1], ACTS[GATES[0]][2] - LAG_S])
                    second = self.rows.index([ROOT, ACTS[GATES[1]][1], ACTS[GATES[1]][2] - LAG_S])
                    conn.execute("DELETE FROM events WHERE event_id = ?", (f"{ROOT}-{second}",))
                    conn.execute("INSERT INTO events (event_id, session_id, kind, source_key, provenance, time, "
                                 "backref_id, child_session_id, fields) SELECT 'R-doubled', session_id, kind, source_key, "
                                 "provenance, time, backref_id, child_session_id, fields FROM events WHERE event_id = ?",
                                 (f"{ROOT}-{first}",))
                # What a control takes from the record after the replay: the count of the line the
                # replay rejected; the place of the spool's offset, moved from after a newline into
                # the last line of the spool or into the line no newline ends; or a column of one
                # live row, changed from what its spool line holds.
                if self.alter.get("apart") is not None:
                    conn.execute("UPDATE events SET kind = 'again' WHERE event_id = ?",
                                 (f"{self.rows[self.alter['apart']][0]}-{self.alter['apart']}",))
                if self.alter.get("uncounted"):
                    conn.execute("DELETE FROM losses WHERE session_id = ? AND loss_mode = 'torn_event'",
                                 (self.rows[torn][0],))
                if self.alter.get("mid_line") or self.alter.get("cursor"):
                    move = -5 if self.alter.get("mid_line") else self.alter["cursor"]
                    conn.execute("UPDATE spool_offsets SET byte_offset = byte_offset + ? WHERE spool = ?",
                                 (move, self.alter.get("mid_line") or ROOT))
            if self.queued:
                with open(emit.spool_path(QUEUED[0]), "ab") as handle:
                    handle.write(_line({"event_id": f"{ROOT}-queued", "session_id": ROOT, "kind": "command",
                                        "time": self.at(QUEUED[2] - LAG_S), "provenance": "live", "backref": None,
                                        "fields": {"source_key": QUEUED[1], "duration_s": 0.0}}))
            if self.alter.get("tail"):
                # A write no later one ends: the spool ends inside a line, which no replay takes.
                with open(emit.spool_path(ROOT), "ab") as handle:
                    handle.write(b"\n" + b'{"event_id": "R-tail", "kind": "command"')


@contextlib.contextmanager
def _altered(world: World):
    """A writing connection to the world's own record, for an alteration a control makes after the
    product's replay built it."""
    from lib.telemetry import store

    with _resolved(world):
        conn = store.open_writable(world.record)
        try:
            with conn:
                yield conn
        finally:
            conn.close()


@contextlib.contextmanager
def _resolved(world: World):
    """The product's own lookups resolve to the world: its record, spool, engine state and gate log."""
    from lib import config_root
    with mock.patch.dict(os.environ, {"AGENTCTL_TELEMETRY_DB": str(world.record),
                                       "AGENTCTL_TELEMETRY_SPOOL": str(world.spool),
                                       "AGENTCTL_GATE_LOG": str(world.gate)}), \
            mock.patch.object(config_root, "agentctl_state_dir", lambda: world.state_dir):
        yield


def _product(stand: "_Stand") -> tuple:
    """The product's own answer on the world's record, read through the function its check-events
    command serves, on a connection that cannot write. The command itself is not run: before it
    reads, it replays the spool of the task's opening session into the record, so a check would
    refresh the evidence it reads and take the bytes the sealed reading must find still queued. A run
    that gave no answer is no reading; a refusal of a known-loss file is the product's own answer,
    which the control that asked for it reads."""
    if stand.answer is None:
        from lib.telemetry import report, store
        world = stand.world
        with _resolved(world):
            conn = store.open_record_readonly(world.record)
            try:
                entries = world.losses()
                losses = report.read_known_losses(entries, world.ms(0)) if entries is not None else None
                result = report.check_events(conn, world.task, known_losses=losses)
            except report.KnownLossError as error:
                stand.answer = ("refused", str(error))
            except Exception as error:  # the product raised: no answer was given
                raise _Unreadable(f"check-events raised {type(error).__name__}: {error}") from error
            else:
                if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
                    raise _Unreadable(f"check-events named no answer: {str(result)[:300]}")
                if world.alter.get("omit"):
                    del result[world.alter["omit"]]
                stand.answer = ("answered", PROVED if result["ok"] else REJECTED, result)
            finally:
                conn.close()
    return stand.answer


def _answered(stand: "_Stand") -> "tuple[int, dict]":
    """The product's answer when it gave one; a refusal reaches the control that asked for it."""
    kind, *rest = _product(stand)
    if kind == "refused":
        raise _Refused(rest[0])
    return rest


class _Spool:
    """One session's spool beside the live rows the record holds, counted line by line and not
    through the product's own count. `offset` is the offset the product's replay would read the
    record as holding — the stored one while it was taken in the spool's current generation and
    fits the file, none otherwise — and `lined` tells whether it ends a line. Of the complete lines
    before the offset, `held` count those whose event id is a live row of the record, `rejected`
    are the bytes where those that carry no event id start, which a replay counts as torn, and
    `lost` holds, by event id, the bytes where the rest start: events the record neither holds nor
    counts. `differ` names, by event id, the column in which the live row of the record and the
    first line of that id disagree. `conflicting` counts, by event id, the lines that share an
    id with an earlier line of the spool and disagree with it, and `repeated` counts those that
    repeat it byte for byte; the record keeps the first of either. `waiting` and `waiting_bytes` are
    the complete lines past the offset and their bytes, and `tail` is the length of the line, if
    any, that no newline ends the spool with. `lines` are the bytes where the first line of each
    event id starts."""

    def __init__(self, session: str, raw: bytes, offset: int, rows: dict) -> None:
        self.offset, self.lined = offset, offset == 0 or raw[offset - 1:offset] == b"\n"
        self.held = self.waiting = self.repeated = 0
        self.rejected, self.differ, self.lines = [], {}, {}
        self.lost, self.conflicting, self.first = {}, Counter(), {}
        position = 0
        for part in raw.split(b"\n")[:-1]:
            end = position + len(part) + 1
            if part:  # a replay passes an empty line without counting it
                self._take(session, part, position, end > offset, rows)
            position = end
        self.tail = len(raw) - position
        self.waiting_bytes = max(0, position - offset)

    def _take(self, session: str, part: bytes, start: int, waiting: bool, rows: dict) -> None:
        """One complete line: queued past the offset, or before it held by a row, rejected or lost."""
        try:
            obj = json.loads(part)
        except (ValueError, RecursionError):  # a line the spool holds torn carries no event
            obj = None
        event_id = obj.get("event_id") if isinstance(obj, dict) else None
        if not isinstance(event_id, str) or not event_id:
            if waiting:
                self.waiting += 1
            else:
                self.rejected.append(start)
            return
        if event_id in self.first:
            if part == self.first[event_id]:
                self.repeated += 1
            else:
                self.conflicting[event_id] += 1
        else:
            self.first[event_id], self.lines[event_id] = part, start
        if waiting:
            self.waiting += 1
        elif event_id in rows:
            self.held += 1
            # The row is read against the first line of the id alone: a later line that disagrees
            # with it is the spool's own fault, named apart.
            column = _disagree(session, obj, rows[event_id]) if part == self.first[event_id] else None
            if column:
                self.differ[event_id] = column
        else:
            self.lost.setdefault(event_id, []).append(start)


def _disagree(session: str, line: dict, row: tuple) -> "str | None":
    """The first column in which the record's live row of an event and a spool line of that event
    id disagree, or None where they agree: the row is read as the record holds it and the line as
    it lies in the spool, each column beside its own."""
    from lib.telemetry import phases
    _, session_row, kind, key, provenance, moment, child, raw = row
    fields = line.get("fields")
    fields = fields if isinstance(fields, dict) else {}
    try:
        row_fields = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        row_fields = None
    same = {"session_id": session_row == line.get("session_id", session), "kind": kind == line.get("kind"),
            "source_key": key == fields.get("source_key"),
            "provenance": provenance == line.get("provenance", "live"),
            "time": phases._ms(moment) == (phases._ms(line["time"]) if isinstance(line.get("time"), str) else None),
            "child_session_id": child == fields.get("child_session_id"), "fields": row_fields == fields}
    return next((name for name, equal in same.items() if not equal), None)


def _sources(stand: "_Stand", sessions: list) -> "tuple[dict, dict, dict, dict, dict]":
    """What the record and the spools of the task's sessions hold. The rows are the live rows of the
    record that name an act, by event id, as (session, act key, time ms, duration ms); the lines
    are the event ids the spools hold, each beside the session whose spool holds it first; the
    offsets are what the record holds as taken of each spool; the first are the earliest live rows
    of the sessions, as the product reads them, or None where a session has none; the spools are
    what each spool holds beside the record (_Spool), by session."""
    from lib.telemetry import emit, phases, store
    world = stand.world
    marks = ", ".join("?" * len(sessions))
    with _resolved(world):
        conn = store.open_record_readonly(world.record)
        try:
            first, rows = {}, {}
            for session in sessions:
                moment = conn.execute("SELECT MIN(time) FROM events WHERE session_id = ? AND provenance = 'live'",
                                      (session,)).fetchone()[0]
                first[session] = phases._ms(moment)
            # Every live row of the sessions, each column beside the place the product files it under.
            held = {row[0]: row for row in conn.execute(
                "SELECT event_id, session_id, kind, source_key, provenance, time, child_session_id, fields "
                f"FROM events WHERE provenance = 'live' AND session_id IN ({marks})", sessions)}
            for event_id, (_, session, _, key, _, moment, _, raw) in held.items():
                fields = _fields(raw)
                if isinstance(key, str) and key.startswith(("cli:", "gate:")):
                    rows[event_id] = (session, key, phases._ms(moment),
                                      (fields.get("duration_s") if isinstance(fields.get("duration_s"), (int, float))
                                       else 0.0) * 1000.0)

            lines, offsets, spools = {}, {}, {}
            for session in sessions:
                stored = conn.execute("SELECT generation, byte_offset FROM spool_offsets WHERE spool = ?",
                                      (session,)).fetchone()
                offsets[session] = stored[1] if stored else 0
                state = store.spool_state(session)
                # The offset counts only in the generation it was taken in, and only while it fits
                # the file: past either, the product reads the spool whole.
                offset = offsets[session] if stored and state and stored[0] == state[1] \
                    and stored[1] <= state[0] else 0
                try:
                    raw = emit.spool_path(session).read_bytes()
                except OSError:
                    raw = b""
                spools[session] = _Spool(session, raw, offset, held)
                for event_id in spools[session].lines:
                    lines.setdefault(event_id, session)
        finally:
            conn.close()
    return rows, lines, offsets, first, spools


def _fields(raw) -> dict:
    """The fields a live row of the record holds, or none where it holds none that read."""
    try:
        fields = json.loads(raw) if isinstance(raw, str) else {}
    except ValueError:
        fields = {}
    return fields if isinstance(fields, dict) else {}


def _within(row_ms: float, duration_ms: float, act_ms: int) -> bool:
    """Whether a live row of the task lies within the tolerance of an act's time: the order bounds
    the tolerance at two seconds."""
    return row_ms - duration_ms - TOLERANCE_MS <= act_ms <= row_ms + TOLERANCE_MS


def _held(world: World, rows: dict) -> "tuple[Counter, list, list, int]":
    """By hand, from the world's acts and the live rows of the record that name an act, each act
    taking the nearest row of its session and key that lies within the tolerance and that no other
    act took — two acts of one key two seconds apart each keep their own row, and two of one
    second keep two rows or one of them goes without: the acts no row of their session and key
    holds within the tolerance (session, key, time ms), counted, as the world holds each as often
    as it logged it; the rows within the tolerance of an act that another row holds (a second row
    of one act, by event id); the rows no act holds within the tolerance; and the count of the acts
    one row holds."""
    acts = Counter((act[0], act[1], world.ms(act[2])) for act in world.readable)
    free = dict(acts)
    offers = sorted((abs(row_ms - act[2]), act[2], row_ms, event_id, act)
                    for act in acts for event_id, (session, key, row_ms, duration) in rows.items()
                    if (session, key) == act[:2] and _within(row_ms, duration, act[2]))
    taken = {}
    for _, _, _, event_id, act in offers:
        if event_id not in taken and free[act]:
            taken[event_id] = act
            free[act] -= 1
    unrowed = Counter({act: count for act, count in free.items() if count})
    twice = sorted(event_id for _, _, _, event_id, _ in offers if event_id not in taken)
    unheld = sorted(event_id for event_id, (session, key, row_ms, duration) in rows.items()
                    if not any(act[:2] == (session, key) and _within(row_ms, duration, act[2]) for act in acts))
    return unrowed, twice, unheld, len(taken)


def _listed(counted: Counter) -> list:
    """The keys of a count, each as often as it is counted, in order."""
    return sorted(key for key, count in counted.items() for _ in range(count))


def _spelled(counted: Counter) -> Counter:
    """A count of the world's acts under the spelling the product gives an act key."""
    from lib.telemetry import live
    return Counter({(session, live.normalized_source_key(key), ms): count
                    for (session, key, ms), count in counted.items()})


def _conflict(spools: dict) -> "str | None":
    """The finding on the spool lines of the task's sessions that share an event id with an earlier
    line and disagree with it, or None where none does. The product's replay holds the first line
    of an event id alone, so nothing in the record tells which of the two was given."""
    conflicts = sorted((session, event_id, count) for session, spool in spools.items()
                      for event_id, count in spool.conflicting.items())
    if not conflicts:
        return None
    return (f"{sum(count for _, _, count in conflicts)} spool line(s) of the task's sessions share an event id "
            f"with an earlier line and disagree with it: {conflicts}")


def _apart(spools: dict) -> list:
    """The live rows of the record that differ from the spool line of their event id, as (session,
    event id, column), in order."""
    return sorted((session, event_id, column) for session, spool in spools.items()
                  for event_id, column in spool.differ.items())


def _apart_finding(spools: dict) -> "str | None":
    """The finding on the live rows of the record that differ from the spool line of their event
    id, or None where none does."""
    apart = _apart(spools)
    if not apart:
        return None
    return (f"{len(apart)} live row(s) of the record differ from the spool line of their event id in the column "
            f"named, as (session, event id, column): {apart}")


def _sessions(stand: "_Stand", result: dict) -> list:
    """The sessions of the task as the product lists them, each holding a row of the record."""
    sessions = result.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        raise _Unreadable(f"the product names no session of the task: {sessions!r}")
    return sessions


def _reconcile(stand: "_Stand") -> "tuple[list, dict]":
    """One act, one row, one spool line, read against the world and the spools and not only
    against the product's own count: a live row of the record that names an act is a line of its
    session's spool with the same key and time, each act has one live row within the tolerance and
    one alone, each live row one act, no act is held for covered by another command's row, no
    imported row a live row supersedes is left in the record, no spool line shares an event id with
    an earlier line and disagrees with it, and the product's count of matched acts is the world's
    own."""
    from lib.telemetry import store
    world = stand.world
    code, result = _answered(stand)
    missing, matched, covered = result.get("missing"), result.get("matched"), result.get("covered")
    if not all(isinstance(value, list) for value in (missing, covered)) or not isinstance(matched, int):
        raise _Unreadable(f"check-events names neither its matched count nor its missing and covered acts: {result}")
    sessions = _sessions(stand, result)
    rows, lines, _, _, spools = _sources(stand, sessions)
    counted, twice, unheld, held = _held(world, rows)
    # An act a known-loss entry excuses is reconciled through that entry; which act each entry
    # excuses is read apart, by the reading the loss evidence asks for.
    excused = result.get("known_losses") if isinstance(result.get("known_losses"), list) else []
    excused = Counter((act.get("session"), act.get("act"), act.get("time_ms")) for act in excused
                      if isinstance(act, dict))
    missing = Counter((act.get("session"), act.get("act"), act.get("time_ms")) for act in missing
                      if isinstance(act, dict))
    unrowed = _listed(_spelled(counted - excused))
    found = []
    replaced = sorted(event_id for event_id in rows if event_id not in lines)
    for finding in (_conflict(spools), _apart_finding(spools)):
        if finding:
            found.append(finding)
    if replaced:
        found.append(f"{len(replaced)} live row(s) of the record name an act that no spool holds, as a row replaced "
                     f"by another of the same key at a near time or a second row of one act beside a missing one "
                     f"does: {replaced}")
    if unrowed:
        found.append(f"{len(unrowed)} act(s) of the task have no live row within the tolerance of 2 s and no "
                     f"known-loss entry excuses them: {unrowed}")
    if twice:
        found.append(f"{len(twice)} live row(s) of the record are a second live row within the tolerance of 2 s of an "
                     f"act that another row holds: {twice}")
    if unheld:
        found.append(f"{len(unheld)} live row(s) of the task name an act that no act holds within the tolerance "
                     f"of 2 s: {unheld}")
    if covered:
        found.append(f"the product names {len(covered)} act(s) of the task as covered by a live row of another "
                     f"command, which is no live row of their own: {covered}")
    if matched != held:
        found.append(f"the product matches {matched} act(s) where the world counts {held} held by a live row")
    unseen = _listed(missing - _spelled(counted))
    if unseen:
        found.append(f"the product names {len(unseen)} act(s) of the task missing where the record holds each a live "
                     f"row within the tolerance of 2 s: {unseen}")
    marks = ", ".join("?" * len(sessions))
    with _resolved(world):
        conn = store.open_record_readonly(world.record)
        try:
            left = [row[0] for row in conn.execute(
                "SELECT backref_id FROM events WHERE backref_id IS NOT NULL "
                f"AND session_id IN ({marks})", sessions) if conn.execute(
                "SELECT 1 FROM events WHERE event_id = ? AND provenance = 'imported'", (row[0],)).fetchone()]
        finally:
            conn.close()
    if left:
        found.append(f"{len(left)} imported row(s) that a live row supersedes are still in the record, to be "
                     f"counted a second time: {left}")
    return found, {"exit": code, "matched": matched, "acts": len(world.readable), "rows": len(rows), "held": held}


def _sealed(stand: "_Stand") -> "tuple[list, dict]":
    """Nothing of the task is queued, skipped or later than the cut: no complete line of the task's
    spools waits past the record's offset and none ends unfinished, the offset of each spool ends a
    line, each complete line a spool holds before the offset is a live row of the record that equals
    it, none carries no event, no two lines of one event id disagree, and no live row and no act is
    dated after the cut taken before the reading."""
    from lib.telemetry import phases, store
    world = stand.world
    cut = _clock(timezone.utc)
    cut_ms = int(cut.timestamp() * 1000)
    _, result = _answered(stand)
    sessions = _sessions(stand, result)
    _, _, _, _, spools = _sources(stand, sessions)
    with _resolved(world):
        conn = store.open_record_readonly(world.record)
        try:
            # The record's own count of the lines its replay rejected, read beside the spools' count.
            counted = {}
            for session in sessions:
                row = conn.execute("SELECT count FROM losses WHERE session_id = ? AND loss_mode = 'torn_event'",
                                   (session,)).fetchone()
                counted[session] = row[0] if row else 0
            late = sorted({row[0] for row in conn.execute(
                "SELECT session_id, time FROM events WHERE provenance = 'live' "
                f"AND session_id IN ({', '.join('?' * len(sessions))})", sessions)
                if (ms := phases._ms(row[1])) is not None and ms > cut_ms})
        finally:
            conn.close()
    found = []
    waiting = {session: spool.waiting for session, spool in spools.items() if spool.waiting}
    if waiting:
        found.append(f"{sum(waiting.values())} complete line(s) of the task's spools, "
                     f"{sum(spools[session].waiting_bytes for session in waiting)} byte(s), are queued past the "
                     f"record's offset, unread by it: {waiting}")
    tails = {session: spool.tail for session, spool in spools.items() if spool.tail}
    if tails:
        found.append(f"{sum(tails.values())} byte(s) of the task's spools end no newline: an unfinished line ends "
                     f"the spool(s) {tails}")
    unlined = sorted(session for session, spool in spools.items() if not spool.lined)
    if unlined:
        found.append(f"the record's offset of the spool(s) {unlined} ends no line")
    lost = {session: spool.lost for session, spool in spools.items() if spool.lost}
    in_no_row = sum(len(spool.lost) for spool in spools.values())
    if lost:
        found.append(f"{in_no_row} spool line(s) of the task's sessions lie before the record's offset and are not in "
                     f"the record, each at the byte it starts: {lost}")
    # A line that carries no event is lost whoever counts it: the replay that moved the offset past
    # it, or no one, where the record counts fewer than the spools hold before their offsets.
    torn = {session: spool.rejected for session, spool in spools.items() if spool.rejected}
    in_spools, in_record = sum(len(spool.rejected) for spool in spools.values()), sum(counted.values())
    if in_spools or in_record:
        found.append(f"{in_spools} torn line(s) of the task's spools lie before the record's offset, at the byte "
                     f"each starts, and the record counts {in_record} of the task's sessions: "
                     f"{{session: [bytes]: {torn}, counted: {counted}}}")
    for finding in (_apart_finding(spools), _conflict(spools)):
        if finding:
            found.append(finding)
    acts_after = sorted(f"{act[0]}:{act[1]}" for act in world.readable if world.ms(act[2]) > cut_ms)
    if late or acts_after:
        found.append(f"the record and the engine hold what happened after the cut {cut.isoformat()}: "
                     f"rows of sessions {late}, acts {acts_after}")
    return found, {"cut": cut.isoformat(), "queued_bytes": sum(spool.waiting_bytes for spool in spools.values()),
                   "queued_lines": sum(spool.waiting for spool in spools.values()),
                   "unfinished_bytes": sum(spool.tail for spool in spools.values()),
                   "lines_before_the_offset": {"held": sum(spool.held for spool in spools.values()),
                                               "repeated": sum(spool.repeated for spool in spools.values()),
                                               "in_no_row": in_no_row},
                   "rejected_lines": {"in_spools": in_spools, "counted": in_record},
                   "rows_after_cut": len(late), "acts_after_cut": len(acts_after)}


def _states(stand: "_Stand", result: dict) -> dict:
    """The engine state of each session of the task as the world's engine directory holds it. One
    that is not there or not an object with a history is named: its acts are then unknown, and no
    count of losses is exact. The gate log is held to the same rule where the record holds a gate
    evaluation it should explain."""
    from lib.telemetry import store
    world = stand.world
    sessions = _sessions(stand, result)
    states = {}
    for session in sessions:
        try:
            data = json.loads((world.state_dir / f"{session}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        states[session] = data if isinstance(data, dict) and isinstance(data.get("history"), list) else None
    if None in states.values():
        lost = sorted(session for session, state in states.items() if state is None)
        raise _Unreadable(f"the engine state of session(s) {lost} of the task is not readable: its acts are unknown "
                          "and any count of losses is a lower bound")
    with _resolved(world):
        conn = store.open_record_readonly(world.record)
        try:
            gates = conn.execute("SELECT COUNT(*) FROM events WHERE provenance = 'live' AND source_key LIKE 'gate:%' "
                                 f"AND session_id IN ({', '.join('?' * len(sessions))})", sessions).fetchone()[0]
        finally:
            conn.close()
    if gates and not world.gate.exists():
        raise _Unreadable(f"the gate log is not there while the record holds {gates} gate evaluation(s) of the task: "
                          "their acts are unknown")
    return states


def _loss_evidence(stand: "_Stand") -> "tuple[list, dict]":
    """Each loss the product counts is exact: the engine state of every session of the task is read,
    so every act it lost is counted and none is presumed absent. Every act without a live row is a
    loss whatever its class, and the acts the product sorts into its classes are the world's own by
    session, key and time. Each known-loss entry excuses the act the world counts. The count is
    named measured, or measured zero where none is lost; an answer that leaves a class out is no
    answer."""
    world = stand.world
    _, result = _answered(stand)
    _states(stand, result)
    sessions = _sessions(stand, result)
    rows, _, _, first, _ = _sources(stand, sessions)
    counted = {}
    for name in CLASSES:
        value = result.get(name)
        counted[name] = value if name == "lost_before_first_live" else len(value) if isinstance(value, list) else None
    uncounted = [name for name, count in counted.items() if not isinstance(count, int)]
    if uncounted:
        raise _Unreadable(f"check-events names no count for the class(es) {uncounted} of its acts: "
                          f"its answer holds the keys {sorted(result)}")
    unrowed, *_ = _held(world, rows)
    unrowed = _listed(_spelled(unrowed))

    def before_first(act) -> bool:
        return first.get(act[0]) is not None and act[2] < first[act[0]] - TOLERANCE_MS

    earlier = [act for act in unrowed if before_first(act)]
    later = [act for act in unrowed if not before_first(act)]
    reported = sorted((act["session"], act["act"], act["time_ms"]) for name in LOSS_CLASSES for act in result[name])
    excused = sorted((act["session"], act["act"], act["time_ms"], act["loss"]) for act in result["known_losses"])
    found = []
    if reported != later:
        found.append(f"the product sorts into its classes {len(reported)} act(s) of the task where the world counts "
                     f"{len(later)} without a live row after its session's first one: the product holds {reported}, "
                     f"the world {later}")
    if counted["lost_before_first_live"] != len(earlier):
        found.append(f"the product counts {counted['lost_before_first_live']} act(s) lost before the first live "
                     f"row of their sessions where the world counts {len(earlier)}: {earlier}")
    if world.losses() is not None and excused != world.excused():
        found.append(f"the product excuses {excused} where the world counts {world.excused()}")
    losses = counted["lost_before_first_live"] + len(reported)
    measured = ("measured_zero" if not losses else {"measured": losses}) if not found \
        else {"product": losses, "world": len(unrowed)}
    return found, {"losses": measured, "by_class": counted, "excused_by_known_loss": {"measured": len(excused)}}


def _stage_history(stand: "_Stand") -> "tuple[list, dict]":
    """The stages each session entered, rebuilt from its history's transitions and read against the
    record and the state: a row of a transition is held by one transition, the current stage is the
    one last entered, and an act that names a stage names one the session entered."""
    from lib.telemetry import report
    _, result = _answered(stand)
    states = _states(stand, result)
    sessions = _sessions(stand, result)
    rows, _, _, _, _ = _sources(stand, sessions)
    held_rows = {session: sum(1 for row_session, key, *_ in rows.values() if row_session == session and key in TRANSITIONS)
                 for session in sessions}
    keys, found, rebuilt = report.agentctl_command_keys(), [], {}
    for session in sessions:
        entries = [entry for entry in states[session]["history"] if isinstance(entry, dict)]
        transitions = [entry["stage"] for entry in entries
                       if entry.get("event") == "next_stage" and isinstance(entry.get("stage"), int)]
        if held_rows[session] != len(transitions):
            found.append(f"the record holds {held_rows[session]} row(s) of a stage transition of session {session} "
                         f"where its history holds {len(transitions)}")
        current = states[session].get("current_stage")
        if isinstance(current, int) and (not transitions or current != transitions[-1]):
            found.append(f"the state of session {session} holds stage {current} as its current stage where the stage "
                         f"its last transition entered is {transitions[-1] if transitions else 'none'}")
        entered = set(transitions)
        outside = sorted({entry["stage"] for entry in entries if isinstance(entry.get("stage"), int)
                          and entry["stage"] not in entered})
        if outside:
            found.append(f"acts of session {session} name stage(s) {outside} that no transition of it entered: "
                         f"it entered {sorted(entered)}")
        rebuilt[session] = {"entered": transitions, "acts": sum(
            1 for entry in entries if entry.get("event") and report.live.act_key(entry["event"]) in keys)}
    return found, rebuilt


class _Stand:
    """One private world read through the product's own readers."""

    def __init__(self, world: World, readings: dict) -> None:
        self.world, self.readings, self.answer = world, readings, None
        self.found: "list[str]" = []
        self.unreadable: "list[str]" = []

    def read(self) -> None:
        for name in READINGS:
            self.reading(name, {"reconcile": _reconcile, "sealed": _sealed, "loss_evidence": _loss_evidence,
                                "stage_history": _stage_history}[name])

    def reading(self, name: str, work) -> None:
        """One asked reading through the product's own path; a reading that finds the product at
        fault names it, one the stand cannot give is named as unreadable, and one the product
        refused by its own rule is named as refused."""
        entry = self.readings[name]
        if not entry["asked"]:
            return
        try:
            found, observed = work(self)
        except _Unreadable as error:
            self.unreadable.append(f"{name}: {error}")
            entry.update(status="unreadable", why=str(error))
            return
        except _Refused as error:
            entry.update(status="refused", why=str(error))
            return
        except Exception as error:  # a path that raised gave no reading
            self.unreadable.append(f"{name}: {_raised(error)}")
            entry.update(status="unreadable", why=_raised(error))
            return
        self.found += found
        entry.update(status="rejected" if found else "proved", found=found, observed=observed)


def _raised(error: BaseException) -> str:
    """What a reading raised and whose path raised it — this module's own, or one it called — so
    that a fault of the stand is not laid to the product."""
    frames = traceback.extract_tb(error.__traceback__)
    own = frames and Path(frames[-1].filename).name == Path(__file__).name
    return f"{'the stand' if own else 'a path the stand called'} raised {type(error).__name__}: {error}"


def _run(base: Path, task: str, asked: dict, alter: "dict | None" = None) -> _Stand:
    """A world built under `base` and read as the command line asks."""
    home = base / (alter["name"] if alter and alter.get("name") else "whole")
    world = World(home, task, alter)
    world.write()
    stand = _Stand(world, _asked(asked))
    with acceptance.OfflineGuard():
        stand.read()
    return stand


def _asked(asked: dict) -> dict:
    """The readings of one run: the reconciliation is asked by every reading, the others by their
    own option."""
    asked_names = {"reconcile": True, "sealed": asked["sealed"], "loss_evidence": asked["require_loss_evidence"],
                   "stage_history": asked["verify_stage_history"]}
    return {name: {"asked": asked_names[name], "status": "not asked", "found": []} for name in READINGS}


def _control(stand: _Stand, reading: str, expect: tuple) -> "str | None":
    """Why the control of one altered world escaped: its reading did not answer what the world
    counts. Nothing when it answered as expected."""
    kind, want = expect
    entry = stand.readings[reading]
    held = entry.get("found") or []
    if kind == "finding" and entry["status"] == "rejected" and any(want in line for line in held):
        return None
    if kind == "unreadable" and entry["status"] == "unreadable" and want in entry.get("why", ""):
        return None
    if kind == "refused" and entry["status"] == "refused" and want in entry.get("why", ""):
        return None
    if kind == "clean" and not stand.found and not stand.unreadable:
        return None
    if kind == "observed" and entry["status"] == "proved" and all(entry.get("observed", {}).get(key) == value
                                                                  for key, value in want.items()):
        return None
    return (f"the control escaped: reading {reading} answered {entry['status']} with "
            f"{held or entry.get('why') or entry.get('observed')} where {kind} {want!r} was counted")


def option_refusals(asked: dict) -> list:
    """Why the options as given are no ask the mode can run: the task is every reading's input."""
    task = asked["task"]
    if not isinstance(task, str) or not task.strip():
        return ["missing input: --task names no task"]
    return []


def owed_rows() -> list:
    """The live evidence this version of the mode cannot take, one row per obligation."""
    return [{"source": source, "obligation": obligation, "status": "unavailable", "why": LIVE_WHY}
            for source, obligation in LIVE.items()]


def events(args) -> "tuple[int, dict]":
    """The mode's exit code and report. The readings run on a whole world and on each control of
    the readings asked: a whole world on which a reading finds something exits 1 naming it, a
    control that escapes or a reading the stand cannot give exits 2. The working profile is not
    read in this version, so a run in which nothing was found exits 2 and names the live evidence
    it owes."""
    asked = {name: getattr(args, name) for name in OPTIONS}
    owed = owed_rows()
    report = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked,
              "live_evidence": owed}
    refused = option_refusals(asked)
    if refused:
        return MISSING, {**report, "ok": False, "refused": refused, "diagnostic": refused[0]}
    with tempfile.TemporaryDirectory(prefix="telemetry-events-") as base:
        whole = _run(Path(base), asked["task"], asked)
        escapes = []
        controls = []
        for name, reading, alter, expect in CONTROLS:
            if not whole.readings[reading]["asked"]:
                continue
            stand = _run(Path(base), asked["task"], asked, {**alter, "name": name})
            escaped = _control(stand, reading, expect)
            controls.append({"control": name, "reading": reading, "answered": escaped is None,
                             "status": stand.readings[reading]["status"], "found": stand.readings[reading].get("found"),
                             "unreadable": stand.unreadable})
            if escaped:
                escapes.append(f"{name}: {escaped}")
    report.update(readings=whole.readings, controls=controls)
    if whole.found:
        return REJECTED, {**report, "ok": False, "refused": whole.found, "diagnostic": whole.found[0]}
    if whole.unreadable or escapes:
        unreadable = whole.unreadable + escapes
        return MISSING, {**report, "ok": False, "unreadable": unreadable, "diagnostic": unreadable[0]}
    return MISSING, {**report, "ok": False, "missing_inputs": owed,
                     "diagnostic": f"missing input: live evidence for events: {owed[0]['obligation']}"}
