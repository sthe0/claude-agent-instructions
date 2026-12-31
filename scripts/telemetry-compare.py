#!/usr/bin/env python3
"""Compare the phase shares the telemetry record gives with the shares the transcripts give.

  telemetry-compare.py --historical --premises P --transcripts-snapshot T [--min-historical-tasks N]
  telemetry-compare.py --live [--min-tasks N] [--synthesize] [--max-synthetic N]

Given both flags, it runs both sides and prints {"historical": …, "live": …}; the exit is the worse
of the two.

Both sides cover one task set and are cut at the same boundaries: each task contributes, per
session, only the span of its own event rows there, so a session that served two tasks gives each
its own part. The record side reads the session's points through phases.py (live command events,
else the imported reconstruction); the transcript side reads the agentctl Bash calls of the
session's transcript through the same phases.py functions.

One common time mask decides, for every task and session, the time all three paths share: the
record, the transcript with each transition placed at its call, and the transcript with each
transition placed at its result. Before any task is chosen, the time that another task's epoch
of the same session covers is removed from both, whether or not that epoch is chosen. Time
that no point of a path covers, and the time around a point that has no time, is removed from
all three. Landing time counts once, as the union of its intervals, and only in the time that
remains. A task left with no common time leaves its census under a counted reason of its own.

--historical: the tasks whose last act is at or before premises.json's analysis_cutoff and that
hold imported rows; the transcripts come from the snapshot (streamed member by member, never the
frozen reference aggregate). A task is left out of both sides, and counted, when a root,
spawned-specialist or Agent-tool contour has no transcript in the snapshot, has one the record
never imported, a session of it was only partly recorded or is placed by the reconstruction and
the live record together, a session holds a row of an unnamed source, or its recorded input is
not fully replayed; a judge contour needs no transcript.

--live: non-synthetic, ended tasks whose every session is live from its first event (no
transcript-derived event row other than spawn-cost and judge rows), with a transcript for every
non-judge contour, no partly recorded session and every spool committed; each exclusion is
counted under its own key before --synthesize tops the set up to --min-tasks with synthetic tasks.

Each share is pooled time in a phase over pooled classified time, across tasks, so a long task
weighs more than a short one; both are printed as exact numerators and denominators. A phase
agrees when its shares differ by at most max(2 pp, half the transcript side's reconstruction
interval), compared on the exact ratios; the sampling SE is reported, never added. The interval
is spanned by placing each transition at its Bash call's tool_use or at its tool_result time.

Exit 0 when every phase agrees; 1 when one differs; 2 when evidence is missing or unfit (too
few tasks, a snapshot other than the one premises.json names, no record).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import tarfile
from bisect import bisect_right
from fractions import Fraction
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import config_root, time_profile, time_profile_uncertainty  # noqa: E402
from lib.telemetry import importer, phases, profile_check, report, store, sync  # noqa: E402

TWO_POINTS = Fraction(2, 100)
EXIT_OK, EXIT_DIFFER, EXIT_PREMISE = 0, 1, 2
JUDGE_ROLE = "judge"
RECORDED = ("imported", "transcript", "live")
TRANSCRIPT_DERIVED = ("imported", "transcript")
LIVE_EXEMPT_KINDS = ("spawn_cost", "judge")
PARTIAL_LOSS = "partial_session_before_first_live_event"
ENDED = ("resolved", "abandoned", "ambiguous")
DRIVER = Path(__file__).resolve().parent / "telemetry-synthetic-task.py"
LIVE_KEYS = ("live_tasks_synthetic", "live_tasks_imported_only", "live_tasks_mixed_provenance",
             "live_tasks_without_transcript", "live_tasks_transcript_corrupt",
             "live_tasks_partially_recorded", "live_tasks_open", "live_tasks_spool_uncommitted",
             "live_tasks_without_common_time")
HISTORICAL_KEYS = ("historical_tasks_without_transcript", "historical_tasks_transcript_not_imported",
                   "historical_tasks_partially_recorded", "historical_tasks_mixed_source",
                   "historical_tasks_unresolved_provenance", "historical_tasks_spool_uncommitted",
                   "historical_tasks_transcript_corrupt", "historical_tasks_without_common_time")
PATHS = ("record", "call", "result")
NO_TIME = "no classified time"


# --- phase ms over a window ---------------------------------------------------------------

def _union(spans) -> list:
    """`spans` as disjoint half-open intervals in order; an empty or reversed one is dropped."""
    out: list = []
    for lo, hi in sorted(spans):
        if lo >= hi:
            continue
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def _outside(spans, cuts) -> list:
    """The part of `spans` that no interval of `cuts` covers; the two may interleave freely."""
    cuts = iter(_union(cuts))
    cut = next(cuts, None)
    out: list = []
    for lo, hi in _union(spans):
        a = lo
        while cut is not None and cut[1] <= a:
            cut = next(cuts, None)
        while cut is not None and cut[0] < hi:
            if cut[0] > a:
                out.append((a, cut[0]))
            a = max(a, cut[1])
            if a >= hi:
                break
            cut = next(cuts, None)
        if a < hi:
            out.append((a, hi))
    return out


def _inside(spans, cuts) -> list:
    """The part of `spans` that the intervals of `cuts` cover, as disjoint intervals in order."""
    return [(max(lo, a), min(hi, b)) for lo, hi in _union(spans) for a, b in _union(cuts) if a < hi and lo < b]


def phase_ms(points, landing, window) -> dict:
    """Per-phase ms of `points` inside `window` (lo_ms, hi_ms); landing intervals take their
    overlap from whatever phase the points name, the union of them counted once."""
    lo, hi = window
    out: dict = {}
    for start, end, phase in phases.phase_intervals(points):
        a, b = max(start, lo), min(hi if end is None else end, hi)
        if b <= a:
            continue
        inside = sum(b2 - a2 for a2, b2 in _union([(max(a, i["start"]), min(b, i["end"])) for i in landing
                                                   if i["start"] is not None and i["end"] is not None]))
        out[phase] = out.get(phase, 0) + (b - a) - inside
        if inside:
            out[phases.LANDING] = out.get(phases.LANDING, 0) + inside
    return out


def record_phase_ms(conn, session: str, window) -> dict:
    points, landing = phases.session_points(conn, session)
    return phase_ms(points, landing, window)


def _path_cover(points, hi: int) -> "tuple[list, list]":
    """(covered, ambiguous) spans of one path's points up to `hi`, in milliseconds. Time is
    covered from the path's first timed point on. A point that has no time leaves the time from
    the timed point before it to the timed point after it — to `hi` when none follows — without
    a phase either path could name."""
    timed = [ts for ts, _ in points if ts is not None]
    if not timed:
        return [], []
    ambiguous, opened, last = [], [], None
    for ts, _ in points:
        if ts is None:
            if last is not None:
                opened.append(last)
        else:
            ambiguous.extend((min(start, ts), max(start, ts)) for start in opened)
            opened, last = [], ts
    ambiguous.extend((start, hi) for start in opened)
    return [(min(timed), hi)], _union(ambiguous)


def common_mask(window, others, points_by_path: dict) -> "tuple[list, dict]":
    """The spans of one epoch's `window` in one session on which every path places the time,
    and what each reason removed. `others` are the windows of the epoch's fellows in the
    session, taken before any task is chosen; `points_by_path` holds each path's points in the
    path's own order. Each span of time is removed once and stands under the first reason that
    removes it, so the reasons and the common time add up to the window."""
    lo, hi = window
    kept = _outside([(lo, hi)], others)
    removed = {"epoch_overlap": _outside([(lo, hi)], kept)}
    for name, points in points_by_path.items():
        covered, ambiguous = _path_cover(points, hi)
        for reason, spans in (("uncovered", _outside(kept, covered)), ("ambiguous", _inside(kept, ambiguous))):
            removed[f"{reason}:{name}"] = spans
            kept = _outside(kept, spans)
    return kept, removed


def masked_phase_ms(spans: list, points, landing) -> dict:
    """Per-phase ms of one path over the common spans alone."""
    out: dict = {}
    for window in spans:
        _add(out, phase_ms(points, landing, window))
    return out


_UNREADABLE = object()


class _CallCollector:
    """The Bash calls of one session's transcript lines, fed one line at a time: it keeps only
    the tool_use entries still waiting for their result and the calls, never a line. `calls`
    holds a call for each of them, [tool_use stamp, tool_result stamp or None, fields], in the
    order of the tool_use lines. `unreadable` counts the lines that are not JSON objects: a
    transition one of them carried is a transition neither timing can place, so a session with
    one is not compared."""

    def __init__(self):
        self.pending, self.calls, self.unreadable = {}, [], 0

    def finish(self) -> "tuple[list, int]":
        """(calls, unreadable lines) once every line was fed. A call that never got its result
        stays among the calls with no result time: the time of its transition is then unknown
        on the path that places transitions at results."""
        self.pending = {}
        return self.calls, self.unreadable

    def feed(self, obj) -> None:
        if obj is _UNREADABLE:
            self.unreadable += 1
            return
        message = obj.get("message") if isinstance(obj, dict) else None
        blocks = message.get("content") if isinstance(message, dict) else None
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                call = [obj.get("timestamp"), None, importer._bash_fields((block.get("input") or {}).get("command"))]
                if call[2] is not None:
                    self.pending[block.get("id")] = call
                    self.calls.append(call)
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in self.pending:
                call = self.pending.pop(block["tool_use_id"])
                call[1], call[2]["exit"] = obj.get("timestamp"), importer._tool_exit(block)


def transcript_calls(lines) -> list:
    """(tool_use stamp, tool_result stamp or None, fields) of each Bash call in a transcript's
    lines, in the order of the tool_use lines."""
    collector = _CallCollector()
    for obj in lines:
        collector.feed(obj)
    return collector.finish()[0]


def _node_of(fields: dict):
    """The node a verb leaves: the one the tables fix, else a node they do not name, which
    counts as other."""
    return phases.VERB_NODE.get(fields["verb"], fields["verb"])


def call_path(calls, at_result: bool) -> "tuple[list, list]":
    """(points, landing intervals) of a transcript's calls, each transition placed at its call's
    tool_use time, or at its tool_result time when `at_result`. On the call path the points
    keep the order of the tool_use lines; on the result path they follow result time, and
    results that share a time keep the order of their calls, as the record keeps the order in
    which the commands ran. A point
    that has no time on the path stays among them: the time from the point before it to the
    one after it then has no phase. A call that never got its result has no place in the order
    of results and nothing bounds its transition: on the result path the time from its call to
    the end of the window has no phase, and from the first result on when its call has no time
    of its own."""
    stamped = [(time_profile.epoch_or_iso_ms(c[0]), time_profile.epoch_or_iso_ms(c[1]), c[2]) for c in calls]
    engine = [(used, result, _node_of(f)) for used, result, f in stamped if f.get("program") == "agentctl-cli.py" and f.get("verb")]
    if not at_result:
        points = [(used, node) for used, _, node in engine]
    else:
        # a sort by time alone is stable: results at one time stay in the order of their calls
        finished = sorted(((result, node) for _, result, node in engine if result is not None),
                          key=lambda point: point[0])
        points = list(finished)
        late = [used for used, result, _ in engine if result is None]
        if late and finished:
            # nothing bounds the transition of a call that got no result: from its call on the
            # node is unknown, and from the first result on when its call has no time
            times = [t for t, _ in finished]
            starts = []
            for used in late:
                cut = max(bisect_right(times, used) - 1, 0) if used is not None else 0
                starts.append((max(used, times[cut]) if used is not None else times[cut], cut))
            start, cut = min(starts)
            points = finished[:cut + 1] + [(start, finished[cut][1]), (None, finished[cut][1])]
    # the landing helper converts a time itself and reads none that is already in ms, so it
    # is given the times as the transcript wrote them
    moments = [result if at_result else used for used, result, _ in calls]
    stamps = [result if at_result else used for used, result, _ in stamped]
    landing = phases.call_landing_intervals(
        [(moment, f.get("exit")) for moment, stamp, (_, _, f) in zip(moments, stamps, stamped)
         if f.get("program") == phases.LAND_PROGRAM and stamp is not None])
    return points, landing


class Paths:
    """The points of each session on the three paths — the record, the transcript at call
    time and the transcript at result time — read once per run. `calls_of` gives a session's
    Bash calls and the number of its transcript lines no reader parses."""

    def __init__(self, conn, calls_of):
        self._conn, self._calls_of, self._read, self._masked = conn, calls_of, {}, {}

    def of(self, session: str) -> dict:
        """path -> (points, landing intervals); `corrupt` beside them is that line count."""
        if session not in self._read:
            calls, corrupt = self._calls_of(session)
            self._read[session] = {"record": phases.session_points(self._conn, session),
                                   "call": call_path(calls, False), "result": call_path(calls, True),
                                   "corrupt": corrupt}
        return self._read[session]

    def masked(self, key, windows: dict, by_session: dict) -> "tuple[dict, dict, dict, list]":
        """`masked_epoch` of `key`, read once: a census and the sides then see the same time."""
        if key not in self._masked:
            self._masked[key] = masked_epoch(key, windows, by_session, self)
        return self._masked[key]


# --- shares and agreement -----------------------------------------------------------------

def _add(total: dict, part: dict) -> None:
    for phase, ms in part.items():
        total[phase] = total.get(phase, 0) + ms


def side_shares(per_task: list) -> dict:
    """{phase: {numerator, denominator, share, se}} over tasks, each a {phase: ms} dict. The
    share pools the ms, so that time weighs and tasks do not; it comes with the exact numerator
    and denominator it is computed from. The SE is that of the per-task shares, reported apart."""
    pooled: dict = {}
    for part in per_task:
        _add(pooled, part)
    total = sum(pooled.values())
    out = {}
    for phase in sorted(pooled):
        shares = [Fraction(p.get(phase, 0), sum(p.values())) for p in per_task if sum(p.values())]
        mean = sum(shares, Fraction(0)) / len(shares) if shares else Fraction(0)
        se = (math.sqrt(float(sum((s - mean) ** 2 for s in shares) / (len(shares) - 1) / len(shares)))
              if len(shares) > 1 else 0.0)
        out[phase] = {"numerator": pooled[phase], "denominator": total,
                      "share": pooled[phase] / total if total else 0.0, "se": se}
    return out


def tolerance(stat: dict) -> "Fraction | float":
    return max(TWO_POINTS, time_profile_uncertainty.reconstruction_half_width(stat["lo"], stat["hi"]))


def _ratio(stat: dict) -> Fraction:
    return Fraction(stat["numerator"], stat["denominator"]) if stat["denominator"] else Fraction(0)


_NO_SHARE = {"numerator": 0, "denominator": 0, "share": 0.0, "se": 0.0}


def verdict(result: dict) -> int:
    """The exit of an agreement: 0 when every phase agrees, 1 when one differs, 2 when there is
    no classified time to compare on."""
    if "error" in result:
        return EXIT_PREMISE
    return EXIT_OK if result["ok"] else EXIT_DIFFER


def agreement(record: list, early: list, late: list) -> dict:
    """Per phase: the record share and the transcript share with its (lo, hi) interval and SE,
    each printed with the exact ms it is computed from, the tolerance and whether the difference
    lies within it. The tolerance, max(2 pp, half the interval), and the comparison are made on
    the exact ratios and are inclusive; the floats are for reading."""
    rec, at_use, at_result = side_shares(record), side_shares(early), side_shares(late)
    if not any(stat["denominator"] for stat in rec.values()):
        return {"ok": False, "error": NO_TIME, "phases": {}}
    out, ok = {}, True
    for phase in sorted(set(rec) | set(at_use) | set(at_result)):
        a, b, archive = at_use.get(phase, _NO_SHARE), at_result.get(phase, _NO_SHARE), _ratio(rec.get(phase, _NO_SHARE))
        share = _ratio(a)
        lo, hi = min(_ratio(a), _ratio(b)), max(_ratio(a), _ratio(b))
        stat = {"lo": lo, "hi": hi, "se": a["se"]}
        stat["tolerance"] = tolerance(stat)
        stat["difference"] = abs(archive - share)
        passed = stat["difference"] <= stat["tolerance"]
        out[phase] = {"record": float(archive), "transcript": float(share), "lo": float(lo), "hi": float(hi),
                      "se": a["se"], "tolerance": float(stat["tolerance"]), "difference": float(stat["difference"]),
                      "difference_at_result": float(abs(archive - _ratio(b))),
                      "record_ms": [rec.get(phase, _NO_SHARE)["numerator"], rec.get(phase, _NO_SHARE)["denominator"]],
                      "transcript_ms": [a["numerator"], a["denominator"]], "ok": passed}
        ok = ok and passed
    return {"ok": ok, "phases": out}


# --- the record's task sets ---------------------------------------------------------------

def _task_rows(conn) -> list:
    return conn.execute("SELECT origin, task_id, epoch, status, synthetic FROM tasks "
                        "ORDER BY opened_at, task_id").fetchall()


def _windows(events, provenance=None) -> dict:
    """session -> (lo_ms, hi_ms) of the task's event rows there (of `provenance` when given)."""
    out: dict = {}
    for _, session, _, _, prov, moment, _ in events:
        ms = time_profile.epoch_or_iso_ms(moment)
        if ms is None or (provenance is not None and prov not in provenance) or session.startswith("telemetry:"):
            continue
        lo, hi = out.get(session, (ms, ms))
        out[session] = (min(lo, ms), max(hi, ms))
    return out


def _roles(conn, sessions) -> dict:
    return {s: (conn.execute("SELECT role FROM sessions WHERE session_id = ?", (s,)).fetchone() or [None])[0]
            for s in sessions}


def _has_rows(conn, session: str, provenance) -> bool:
    marks = ",".join("?" * len(provenance))
    return conn.execute(f"SELECT 1 FROM events WHERE session_id = ? AND provenance IN ({marks}) LIMIT 1",
                        (session, *provenance)).fetchone() is not None


def _transcript_derived(conn, session: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM events WHERE session_id = ? AND provenance IN (?, ?) AND kind NOT IN (?, ?) LIMIT 1",
        (session, *TRANSCRIPT_DERIVED, *LIVE_EXEMPT_KINDS)).fetchone() is not None


def _provenances(conn, session: str) -> set:
    return {row[0] for row in conn.execute("SELECT DISTINCT provenance FROM events WHERE session_id = ?",
                                           (session,))}


def _mixed_source(conn, session: str) -> bool:
    """The session is placed by the reconstruction and by the live record together: neither
    source alone says where its time went."""
    held = _provenances(conn, session)
    return bool(held & set(TRANSCRIPT_DERIVED)) and "live" in held


def _unresolved_provenance(conn, session: str) -> bool:
    """The session holds a row whose source is none a record names."""
    return bool(_provenances(conn, session) - set(RECORDED))


def _unreplayed(conn, sessions) -> bool:
    return any(sync.unreplayed_bytes(conn, s) for s in sessions)


def _partially_recorded(conn, sessions) -> bool:
    return any(conn.execute("SELECT 1 FROM losses WHERE session_id = ? AND loss_mode = ? AND count > 0 LIMIT 1",
                            (s, PARTIAL_LOSS)).fetchone() for s in sessions)


def _contours(conn, key, windows) -> list:
    return sorted(set(report.task_session_ids(conn, key)) | set(windows))


def epoch_windows(conn) -> dict:
    """key -> {session: (lo_ms, hi_ms)} of every task epoch: from its first to its last recorded
    act in each session, over every source. These are the windows the common mask reads, before
    any task is chosen and whatever the choice makes of their owners."""

    def windows_of(row):
        key = (row[0], row[1], row[2])
        return key, _windows(report.task_event_rows(conn, key))

    return {key: windows for key, windows in map(windows_of, _task_rows(conn)) if windows}


def session_windows(windows_of: dict) -> dict:
    """session -> [(key, window)] over every epoch that holds one there."""
    out: dict = {}
    for key, windows in windows_of.items():
        for session, window in windows.items():
            out.setdefault(session, []).append((key, window))
    return out


def masked_epoch(key, windows: dict, by_session: dict, paths: Paths) -> "tuple[dict, dict, dict, list]":
    """(record ms, call-time ms, result-time ms, removed) of one epoch over its windows, each cut
    by the common mask. `removed` lists every span no path shares, under the first reason that
    removed it."""
    sides, removed = ({}, {}, {}), []
    for session, window in sorted(windows.items()):
        view = paths.of(session)
        others = [w for other, w in by_session.get(session, ()) if other != key]
        spans, gone = common_mask(window, others, {name: view[name][0] for name in PATHS})
        for name, total in zip(PATHS, sides):
            _add(total, masked_phase_ms(spans, *view[name]))
        removed += [{"session": session, "reason": reason, "start": lo, "end": hi}
                    for reason, spans_gone in gone.items() for lo, hi in spans_gone]
    return *sides, removed


def _has_common_time(key, windows: dict, by_session: dict, paths: Paths) -> bool:
    return any(masked_epoch(key, windows, by_session, paths)[0].values())


def _corrupt(sessions, paths: Paths) -> bool:
    return any(paths.of(s)["corrupt"] for s in sessions)


def live_set(conn, transcripts: dict, paths: Paths, windows_of=None, chosen_synthetic=frozenset()) -> "tuple[list, dict]":
    """([(key, {session: window})], exclusion counts). A task that the common mask leaves no
    time leaves here, before the tasks are counted. `chosen_synthetic` are the synthetic task
    keys a --synthesize top-up added; they pass the synthetic test and every other one."""
    by_session = session_windows(windows_of if windows_of is not None else epoch_windows(conn))
    counts = dict.fromkeys(LIVE_KEYS, 0)
    chosen = []
    for origin, task_id, epoch, status, synthetic in _task_rows(conn):
        key = (origin, task_id, epoch)
        if synthetic and key not in chosen_synthetic:
            counts["live_tasks_synthetic"] += 1
            continue
        windows = _windows(report.task_event_rows(conn, key), ("live",))
        sessions = _contours(conn, key, windows)
        roles = _roles(conn, sessions)
        needs = [s for s in sessions if roles.get(s) != JUDGE_ROLE]
        if not windows:
            reason = "live_tasks_imported_only"
        elif any(_transcript_derived(conn, s) for s in sessions):
            reason = "live_tasks_mixed_provenance"
        elif any(s not in transcripts for s in needs):
            reason = "live_tasks_without_transcript"
        elif _corrupt(sessions, paths):
            reason = "live_tasks_transcript_corrupt"
        elif _partially_recorded(conn, sessions):
            reason = "live_tasks_partially_recorded"
        elif status not in ENDED:
            reason = "live_tasks_open"
        elif _unreplayed(conn, sessions):
            reason = "live_tasks_spool_uncommitted"
        elif not _has_common_time(key, windows, by_session, paths):
            reason = "live_tasks_without_common_time"
        else:
            chosen.append((key, windows))
            continue
        counts[reason] += 1
    return chosen, counts


def historical_set(conn, cutoff_ms: int, stems: set, paths: Paths, windows_of=None) -> "tuple[list, dict]":
    """([(key, {session: window})], exclusion counts) of the tasks ended by the cutoff. A task
    that the common mask leaves no time leaves here, before the tasks are counted."""
    by_session = session_windows(windows_of if windows_of is not None else epoch_windows(conn))
    counts = dict.fromkeys(HISTORICAL_KEYS, 0)
    chosen = []
    for origin, task_id, epoch, _, synthetic in _task_rows(conn):
        key = (origin, task_id, epoch)
        events = report.task_event_rows(conn, key)
        last = max((time_profile.epoch_or_iso_ms(e[5]) for e in events if time_profile.epoch_or_iso_ms(e[5]) is not None), default=None)
        windows = _windows(events, ("imported",))
        if synthetic or not windows or last is None or last > cutoff_ms:
            continue
        contours = _contours(conn, key, windows)
        roles = _roles(conn, contours)
        required = [s for s in contours if roles.get(s) != JUDGE_ROLE]
        if any(s not in stems for s in required):
            counts["historical_tasks_without_transcript"] += 1
        elif any(not _has_rows(conn, s, RECORDED) for s in required):
            counts["historical_tasks_transcript_not_imported"] += 1
        elif any(_mixed_source(conn, s) for s in required):
            counts["historical_tasks_mixed_source"] += 1
        elif any(_unresolved_provenance(conn, s) for s in required):
            counts["historical_tasks_unresolved_provenance"] += 1
        elif _partially_recorded(conn, windows):
            counts["historical_tasks_partially_recorded"] += 1
        elif _unreplayed(conn, required):
            counts["historical_tasks_spool_uncommitted"] += 1
        elif _corrupt(contours, paths):
            counts["historical_tasks_transcript_corrupt"] += 1
        elif not _has_common_time(key, windows, by_session, paths):
            counts["historical_tasks_without_common_time"] += 1
        else:
            chosen.append((key, windows))
    return chosen, counts


# --- the two sides ------------------------------------------------------------------------

def sides(chosen: list, paths: Paths, by_session: dict) -> "tuple[list, list, list, list]":
    """Per task, over the common time alone: record ms, transcript ms at call time and at result
    time; then, per task and session, the spans the common time removed, under their reasons."""
    record, early, late, removed = [], [], [], []
    for key, windows in chosen:
        rec, use, result, gone = paths.masked(key, windows, by_session)
        record.append(rec)
        early.append(use)
        late.append(result)
        removed += [{"task": list(key), **span} for span in gone]
    return record, early, late, removed


def excluded_ms(removed: list) -> dict:
    """Reason -> unique ms removed under it, a reason that belongs to one path's alone standing
    under that path. A span stands under the first reason that removed it, so the reasons never
    count one span twice."""
    out: dict = {}
    for span in removed:
        head, _, path = span["reason"].partition(":")
        ms = span["end"] - span["start"]
        if path:
            out.setdefault(head, {})
            out[head][path] = out[head].get(path, 0) + ms
        else:
            out[head] = out.get(head, 0) + ms
    return out


def _parse(raw: bytes):
    """The line's JSON object: `None` for a blank line, which carries nothing, and `_UNREADABLE`
    for any other line."""
    text = raw.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except ValueError:
        return _UNREADABLE
    return obj if isinstance(obj, dict) else _UNREADABLE


def snapshot_stems(snapshot: Path) -> set:
    return {PurePosixPath(n).stem for n in profile_check._member_names(snapshot) if n.endswith(".jsonl")}


def _parsed(handle):
    """The parsed lines of an open binary file, one at a time; a blank line is left out."""
    return (o for o in map(_parse, handle) if o is not None)


def snapshot_calls(snapshot: Path, wanted: set) -> dict:
    """stem -> (Bash calls, unreadable lines) of the snapshot members of `wanted`; each line is
    fed to its session's collector as it is read, so a call split across two members of one
    session is still paired."""
    collectors: dict = {}
    with tarfile.open(snapshot, "r|*") as tar:
        for member in tar:
            stem = PurePosixPath(member.name).stem
            if not member.isreg() or not member.name.endswith(".jsonl") or stem not in wanted:
                continue
            collector = collectors.setdefault(stem, _CallCollector())
            for obj in _parsed(tar.extractfile(member)):
                collector.feed(obj)
    return {stem: collector.finish() for stem, collector in collectors.items()}


def local_transcripts() -> dict:
    """stem -> path of every transcript under the harness projects roots."""
    out = {}
    for root in config_root.projects_roots():
        for path in Path(root).rglob("*.jsonl"):
            out.setdefault(path.stem, path)
    return out


def file_calls(path: Path) -> "tuple[list, int]":
    """A transcript file's Bash calls and the number of its lines no reader parses."""
    collector = _CallCollector()
    with open(path, "rb") as handle:
        for obj in _parsed(handle):
            collector.feed(obj)
    return collector.finish()


class UnreadableTranscript(Exception):
    """A transcript the live side cannot read at all: evidence is missing, not unfit."""


def _live_paths(conn) -> Paths:
    transcripts = local_transcripts()

    def calls_of(session):
        if session not in transcripts:
            return [], 0
        try:
            return file_calls(transcripts[session])
        except OSError as exc:
            raise UnreadableTranscript(f"{transcripts[session]}: {exc.strerror}") from None
    return Paths(conn, calls_of)


def _too_few(payload: dict, count: int, min_tasks: int, what: str) -> "tuple[int, dict]":
    """The exit of a side with fewer tasks than the minimum: nothing is compared on a sample
    that small, so the agreement is not computed."""
    return EXIT_PREMISE, {**payload, "ok": False, "error": f"{count} {what}, fewer than {min_tasks}"}


def historical(conn, premises: dict, snapshot: Path, min_tasks: int) -> "tuple[int, dict]":
    expected = premises.get("transcript_snapshot_sha256")
    actual = profile_check.sha256_of(snapshot)
    if actual != expected:
        return EXIT_PREMISE, {"error": f"snapshot sha256 {actual} is not the premises' {expected}"}
    cutoff = time_profile.epoch_or_iso_ms(premises["analysis_cutoff"])
    windows_of = epoch_windows(conn)
    stems = snapshot_stems(snapshot)
    calls = snapshot_calls(snapshot, stems & {s for by in windows_of.values() for s in by})
    paths = Paths(conn, lambda s: calls.get(s, ([], 0)))
    chosen, counts = historical_set(conn, cutoff, stems, paths, windows_of)
    payload = {"side": "historical", "tasks": len(chosen), **counts}
    if len(chosen) < min_tasks:
        return _too_few(payload, len(chosen), min_tasks, "task(s) join the snapshot")
    record, early, late, removed = sides(chosen, paths, session_windows(windows_of))
    result = agreement(record, early, late)
    return verdict(result), {**payload, **result, "excluded": removed, "excluded_ms": excluded_ms(removed)}


def load_driver():
    spec = importlib.util.spec_from_file_location("telemetry_synthetic_task", DRIVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _synthetic_keys(conn) -> set:
    return {(r[0], r[1], r[2]) for r in _task_rows(conn) if r[4]}


def live(min_tasks: int, synthesize: bool, max_synthetic: int) -> "tuple[int, dict]":
    conn = store.open_readonly()
    if conn is None:
        return EXIT_PREMISE, {"error": "no telemetry record"}
    added = set()
    try:
        paths = _live_paths(conn)
        chosen, counts = live_set(conn, local_transcripts(), paths)
        wanted = min(max(min_tasks - len(chosen), 0), max_synthetic)
        if synthesize and wanted:
            before = _synthetic_keys(conn)
            conn.close()
            load_driver().run(wanted)
            conn = store.open_readonly()
            added = _synthetic_keys(conn) - before
            paths = _live_paths(conn)
            chosen, _ = live_set(conn, local_transcripts(), paths, chosen_synthetic=frozenset(added))
        payload = {"side": "live", "tasks": len(chosen), "synthesized": len(added), **counts}
        if len(chosen) < min_tasks:
            return _too_few(payload, len(chosen), min_tasks, "live task(s)")
        record, early, late, removed = sides(chosen, paths, session_windows(epoch_windows(conn)))
        result = agreement(record, early, late)
    except UnreadableTranscript as exc:
        return EXIT_PREMISE, {"error": f"transcript cannot be read: {exc}"}
    finally:
        conn.close()
    return verdict(result), {**payload, **result, "excluded": removed, "excluded_ms": excluded_ms(removed)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--historical", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--premises", type=Path)
    parser.add_argument("--transcripts-snapshot", type=Path)
    parser.add_argument("--min-historical-tasks", type=int, default=1)
    parser.add_argument("--min-tasks", type=int, default=1)
    parser.add_argument("--synthesize", action="store_true")
    parser.add_argument("--max-synthetic", type=int, default=10)
    args = parser.parse_args(argv)
    if not (args.historical or args.live):
        parser.error("one of --historical and --live is required")
    if args.historical and (args.premises is None or args.transcripts_snapshot is None):
        parser.error("--historical needs --premises and --transcripts-snapshot")
    report.emit_usage("compare")
    sides = {}
    if args.historical:
        sides["historical"] = _historical_side(args)
    if args.live:
        sides["live"] = live(args.min_tasks, args.synthesize, args.max_synthetic)
    if len(sides) == 1:
        [(status, payload)] = sides.values()
    else:
        status = max(side_status for side_status, _ in sides.values())
        payload = {name: side_payload for name, (_, side_payload) in sides.items()}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return status


def _historical_side(args) -> "tuple[int, dict]":
    conn = store.open_readonly()
    if conn is None:
        return EXIT_PREMISE, {"error": "no telemetry record"}
    try:
        premises = json.loads(args.premises.read_text(encoding="utf-8"))
        return historical(conn, premises, args.transcripts_snapshot, args.min_historical_tasks)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
