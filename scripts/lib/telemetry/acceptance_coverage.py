"""Population, common-time-mask, phase-weight, class-coverage and report-comparison contract
families for the r49h acceptance run.

Each family builds a private record in the product's own schema — a task epoch is opened by a
task event whose id is the epoch and its command events carry that epoch, as the recorder
writes them — opens it through the product's own store, and calls the product's own command
path on it: the censuses, the sides and the agreement of `telemetry-compare.py`, the
version view of `agent-report.py core-version`. The expected results are computed here from
the order's text, never read from the code judged. The order states its cases in
milliseconds ([0, 100) and [80, 140)); the fixtures lay the same numbers on their second
axis, so every duration the product returns in milliseconds is the order's number.

A transcript carries one agentctl Bash call per command line, called 4 ms before the line
and answered at the line's time, as a recorder that notes a command when it ends. An epoch
whose spec names `calls` has exactly those calls instead: (call time or None for a call
without its time, command, result time or None for a call that got no result, failed).

`populations` — one census per R6 population: every exclusion is counted under its own
reason, every eligible epoch is used, each epoch the record opened stands in the census,
and each population needs five distinct epochs on its own. Four live epochs beside six
imported ones still leave the live side short: the two are never pooled. `common-mask` —
one common time mask: of two epochs' windows in one session each keeps only the span the
other does not cover, on both sides and both transcript timings; an excluded competitor
still removes its span, an epoch left with no time leaves the census, windows that only
touch remove nothing, and two sessions do not mask each other. `phase-weights` — R6's
duration weighting and its inclusive decision, its bounds, its standard error, its
landings, and missing evidence told apart from a difference. `class-coverage` — the
version view covers exactly the weight classes whose epochs ended by the analysis cutoff,
with their actual counts. `report-comparison` — the report's own reading, run by the
report mode and by no other: both populations of one record through the comparison
command, each short on its own and never pooled or filled up, a difference reported
whole, and each of these refused where a report breaks it.

A family whose positive mode names a product deviation is `rejected`: the check is kept as
the order states it, and the deviation is reported, never relaxed to make the run pass.

The fixtures are private, under the run's disposable root. The live side is the one place
the command reads outside the record: it looks for transcripts where the harness keeps
them, so the family hands it the private fixture files instead. No approval receipt is
ever created. Stdlib and `lib.telemetry` only.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance
from lib.telemetry.acceptance import ContractError, Family, load_script

ORIGIN = "fixture:origin"
ZERO = datetime(2026, 12, 1, tzinfo=timezone.utc)
ZERO_MS = int(ZERO.timestamp() * 1000)
CUTOFF_S = 1000.0
LATE_S = 5000.0
WEIGHTS = ("small", "medium", "large")
PARTIAL = "partial_session_before_first_live_event"
STEP_VERBS = {"ROUTED": "classify", "PLANNING": "plan", "APPROVED": "approve",
              "EXECUTING": "execute", "VERIFYING": "record-result"}
CALL = "python3 /fixture/agentctl-cli.py {}"
LAND = "python3 scripts/land-branch.py --task t"
LEAD = 0.004
UNREADABLE_LINE = "not a json line"
PATHS = ("record", "call", "result")
LIVE_REASONS = ("live_tasks_synthetic", "live_tasks_imported_only", "live_tasks_mixed_provenance",
                "live_tasks_without_transcript", "live_tasks_transcript_corrupt",
                "live_tasks_partially_recorded", "live_tasks_open", "live_tasks_spool_uncommitted",
                "live_tasks_without_common_time")
HISTORICAL_REASONS = ("historical_tasks_without_transcript", "historical_tasks_transcript_not_imported",
                      "historical_tasks_partially_recorded", "historical_tasks_mixed_source",
                      "historical_tasks_unresolved_provenance", "historical_tasks_spool_uncommitted",
                      "historical_tasks_transcript_corrupt", "historical_tasks_without_common_time")


def _at(seconds: float) -> str:
    return (ZERO + timedelta(seconds=seconds)).isoformat()


def _ms(seconds: float) -> int:
    """A fixture time in the record's own unit: milliseconds from the fixture's zero."""
    return ZERO_MS + int(round(seconds * 1000))


def _cutoff_ms() -> int:
    return _ms(CUTOFF_S)


def _put(conn, table: str, row: dict) -> None:
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 tuple(row.values()))


@contextlib.contextmanager
def _spool_at(path: Path):
    """The product's spool readers find `path` as the spool while the block runs. A fixture file
    is written there and nowhere else, whether or not the caller isolated this run."""
    path.mkdir(parents=True, exist_ok=True)
    saved = os.environ.get("AGENTCTL_TELEMETRY_SPOOL")
    os.environ["AGENTCTL_TELEMETRY_SPOOL"] = str(path)
    try:
        yield path
    finally:
        if saved is None:
            os.environ.pop("AGENTCTL_TELEMETRY_SPOOL", None)
        else:
            os.environ["AGENTCTL_TELEMETRY_SPOOL"] = saved


def _unreplayed_spool(session: str) -> None:
    """A spool file of `session` that the record has not replayed: one complete line, under a
    generation other than the one the record's offset row names. It is written only inside
    `_spool_at`, so that it never lands in the working spool."""
    from lib import config_root
    from lib.telemetry import emit

    working = acceptance._without_isolation(lambda: config_root.telemetry_spool_dir())
    if config_root.telemetry_spool_dir() == working:
        raise ContractError("the spool resolves to the working one: the unreplayed-input fixture is not built")
    emit.spool_path(session).write_text('{"fixture": "one recorded line"}\n', encoding="utf-8")


def _session_of(spec: dict) -> str:
    return spec.get("session", f"s-{spec['task']}")


def _open_epoch(conn, spec: dict) -> None:
    """Open one task epoch in the product's schema. Each line of `steps` is a command event
    at that time in that node, carrying the epoch; they default to ROUTED, PLANNING and
    APPROVED 100, 200 and 300 seconds after the opening; without `start` the epoch opens at its
    first line, so that its window runs from that line to its last. `ended` is the time the
    task row ended at (None: ended without its time). `landing` adds landing events carrying
    the epoch: (time, source key, branch). `step_provenance` makes them reconstructed rows,
    `live_row` adds one live row to a reconstructed session, `unresolved_row` one of an
    unnamed source, `unreplayed` a spool input the record has not replayed, `child` binds a
    second session that holds no row, `partial` a partial-recording loss, `stray` (time,
    node) a command event carrying an epoch no task row holds."""
    task = spec["task"]
    session = _session_of(spec)
    provenance = spec.get("provenance", "live")
    epoch = f"epoch:{task}"
    steps = spec.get("steps", ((spec.get("start", 0.0) + 100, "ROUTED"),
                               (spec.get("start", 0.0) + 200, "PLANNING"),
                               (spec.get("start", 0.0) + 300, "APPROVED")))
    start = spec.get("start", steps[0][0])
    key = (ORIGIN, task, epoch)

    def command(event_id: str, second: float, node: str, task_epoch: str, provenance_of_row: str) -> None:
        _put(conn, "events", {"event_id": event_id, "session_id": session, "kind": "command",
                              "source_key": "test:command", "provenance": provenance_of_row,
                              "time": _at(second),
                              "fields": json.dumps({"node_after": node, "task_epoch": task_epoch})})

    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, ?, ?)",
                 (session, spec.get("head", "h1"), _at(start)))
    _put(conn, "events", {"event_id": epoch, "session_id": session, "kind": "task", "source_key": "test:task",
                          "provenance": provenance, "time": _at(start),
                          "fields": json.dumps({"action": "open", "task_id": task, "task_epoch": epoch})})
    _put(conn, "tasks", {"origin": ORIGIN, "task_id": task, "epoch": epoch, "opened_at": _at(start),
                         "weight_class": spec.get("weight", "small"),
                         "synthetic": int(spec.get("synthetic", False)),
                         "status": spec.get("status", "resolved"),
                         "ended_at": None if "ended" not in spec else _at(spec["ended"])})
    for index, (second, node) in enumerate(steps):
        command(f"{epoch}:step:{index}", second, node, epoch, spec.get("step_provenance", provenance))
    for index, (second, source_key, branch) in enumerate(spec.get("landing", ())):
        _put(conn, "events", {"event_id": f"{epoch}:landing:{index}", "session_id": session, "kind": "landing",
                              "source_key": source_key, "provenance": provenance, "time": _at(second),
                              "fields": json.dumps({"task_epoch": epoch, "branch": branch})})
    if spec.get("live_row"):
        command(f"{epoch}:live", start + 4, "EXECUTING", epoch, "live")
    if spec.get("unresolved_row"):
        command(f"{epoch}:unresolved", start + 5, "EXECUTING", epoch, "fixture:unresolved")
    if spec.get("stray"):
        command(f"{epoch}:stray", spec["stray"][0], spec["stray"][1], "epoch:never-opened", provenance)
    if spec.get("unreplayed"):
        _unreplayed_spool(session)
        _put(conn, "spool_offsets", {"spool": session, "generation": "fixture:another-generation",
                                    "byte_offset": 0})
    conn.execute("UPDATE sessions SET task_origin = ?, task_id = ?, task_epoch = ? WHERE session_id = ?",
                 (*key, session))
    if spec.get("child"):
        conn.execute("INSERT INTO sessions (session_id, core_head, started_at, task_origin, task_id, task_epoch) "
                     "VALUES (?, 'h1', ?, ?, ?, ?)", (f"{session}-child", _at(start), *key))
    if spec.get("partial"):
        _put(conn, "losses", {"session_id": session, "loss_mode": PARTIAL, "count": 1})


def _record(path: Path, epochs: list, alter=None) -> None:
    """A private record holding `epochs`, made through the product's own scratch opener;
    `alter` changes it while it is still open, for a fault."""
    from lib.telemetry import store

    conn = store.open_scratch(path)
    try:
        for spec in epochs:
            _open_epoch(conn, spec)
        if alter is not None:
            alter(conn)
        conn.commit()
    finally:
        conn.close()


def _reader(path: Path):
    """The product's own read-only connection to a private record."""
    from lib.telemetry import store

    return store.open_record_readonly(path)


# --- transcripts ----------------------------------------------------------------------------

def _call_line(second, call_id: str, command: str) -> dict:
    return {"timestamp": None if second is None else _at(second), "message": {"content": [
        {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}]}}


def _result_line(second, call_id: str, failed: bool) -> dict:
    return {"timestamp": _at(second), "message": {"content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": "Exit code 1" if failed else "ok",
         "is_error": failed}]}}


def _session_calls(specs: list) -> list:
    """The calls of one session's transcript, in the order the file shows them: those a spec
    of the session names, else one call per command line of each epoch opened there."""
    for spec in specs:
        if spec.get("calls") is not None:
            return list(spec["calls"])
    # a node the tables do not name is left by a verb they do not name either
    calls = [(second - LEAD, CALL.format(STEP_VERBS.get(node, node.lower())), second, False)
             for spec in specs for second, node in _steps(spec)]
    return sorted(calls, key=lambda call: call[0])


def _steps(spec: dict) -> tuple:
    start = spec.get("start", 0.0)
    return spec.get("steps", ((start + 100, "ROUTED"), (start + 200, "PLANNING"), (start + 300, "APPROVED")))


def _text(calls: list, corrupt: bool) -> str:
    lines = []
    for index, (used, command, result, failed) in enumerate(calls):
        lines.append(_call_line(used, f"call-{index}", command))
        if result is not None:
            lines.append(_result_line(result, f"call-{index}", failed))
    text = "".join(json.dumps(line) + "\n" for line in lines)
    return text + UNREADABLE_LINE + "\n" if corrupt else text


def _sessions_of(epochs: list) -> dict:
    """session -> the epochs opened in it."""
    out: dict = {}
    for spec in epochs:
        out.setdefault(_session_of(spec), []).append(spec)
    return out


def _write_transcripts(base: Path, epochs: list) -> dict:
    """stem -> private transcript path for every session that has a transcript; a session
    any of whose epochs is marked `no_transcript` has none."""
    out = {}
    for session, specs in _sessions_of(epochs).items():
        if any(spec.get("no_transcript") for spec in specs):
            continue
        path = base / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_text(_session_calls(specs), any(spec.get("corrupt") for spec in specs)),
                        encoding="utf-8")
        out[session] = path
    return out


def _snapshot(base: Path, epochs: list, cutoff: float = CUTOFF_S, twice: bool = False) -> tuple:
    """A private transcript snapshot holding one member per session of `epochs`, with that
    session's transcript (an empty member for a bound child session), except the sessions
    marked `no_transcript`; each member twice, under two directories, when `twice`. With it
    the premises that pin the snapshot and the cutoff."""
    from lib.telemetry import profile_check

    path = base / "snapshot.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        members = {session: _text(_session_calls(specs), any(spec.get("corrupt") for spec in specs))
                   for session, specs in _sessions_of(epochs).items() if not any(spec.get("no_transcript") for spec in specs)}
        for spec in epochs:
            if spec.get("child"):
                members[f"{_session_of(spec)}-child"] = ""
        for folder in ("projects", "again") if twice else ("projects",):
            for session, text in members.items():
                data = text.encode("utf-8")
                info = tarfile.TarInfo(f"{folder}/{session}.jsonl")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    premises = {"analysis_cutoff": _at(cutoff), "transcript_snapshot_sha256": profile_check.sha256_of(path)}
    return path, premises


@contextlib.contextmanager
def _record_at(path: Path):
    """The product's record-only commands read `path` as the record."""
    saved = os.environ.get("AGENTCTL_TELEMETRY_DB")
    os.environ["AGENTCTL_TELEMETRY_DB"] = str(path)
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("AGENTCTL_TELEMETRY_DB", None)
        else:
            os.environ["AGENTCTL_TELEMETRY_DB"] = saved


@contextlib.contextmanager
def _transcripts_as(transcripts: dict):
    """The product's command finds `transcripts` where it otherwise looks for the harness's
    own transcript files."""
    with mock.patch.object(load_script("telemetry-compare"), "local_transcripts", lambda: transcripts):
        yield


@contextlib.contextmanager
def _roots(*bases: Path):
    """The product's own transcript lookup finds a projects directory under each of `bases`."""
    from lib import config_root

    with mock.patch.object(config_root, "projects_roots", lambda: [base / "projects" for base in bases]):
        yield


class _LiveRecord:
    """A private live record open for reading through the product's own reader: its
    connection, the reader over the three paths and the private transcripts it reads."""

    def __init__(self, base: Path, epochs: list, alter=None) -> None:
        base.mkdir()
        self.path = base / "record.sqlite"
        _record(self.path, epochs, alter)
        self.transcripts = _write_transcripts(base / "projects", epochs)

    def __enter__(self):
        compare = load_script("telemetry-compare")
        self.conn = _reader(self.path)
        self.paths = compare.Paths(self.conn, lambda session: (
            compare.file_calls(self.transcripts[session]) if session in self.transcripts else ([], 0)))
        return self

    def __exit__(self, *_):
        self.conn.close()

    @contextlib.contextmanager
    def as_the_command_reads(self):
        """The product's own command reads this record as the record, and its transcripts as
        the harness's."""
        with _record_at(self.path), _transcripts_as(self.transcripts):
            yield


class _ImportedRecord:
    """A private imported record with its transcript snapshot, open for reading as the
    historical side reads them."""

    def __init__(self, base: Path, epochs: list, cutoff: float = CUTOFF_S, twice: bool = False) -> None:
        base.mkdir()
        self.path = base / "imported.sqlite"
        _record(self.path, epochs)
        self.snapshot, self.premises = _snapshot(base, epochs, cutoff, twice)

    def __enter__(self):
        compare = load_script("telemetry-compare")
        self.conn = _reader(self.path)
        stems = compare.snapshot_stems(self.snapshot)
        opened = {session for by_session in compare.epoch_windows(self.conn).values() for session in by_session}
        calls = compare.snapshot_calls(self.snapshot, stems & opened)
        self.paths = compare.Paths(self.conn, lambda session: calls.get(session, ([], 0)))
        return self

    def __exit__(self, *_):
        self.conn.close()


def _sides(compare, record, chosen: list) -> tuple:
    """The product's sides of `chosen` on the three paths, in the order the census chose."""
    return compare.sides(chosen, record.paths, compare.session_windows(compare.epoch_windows(record.conn)))


# --- family: populations ---------------------------------------------------------------------

def _plain(prefix: str, count: int, provenance: str, step: float = 400.0) -> list:
    """`count` eligible epochs in sessions of their own, opened `step` seconds apart."""
    return [{"task": f"{prefix}-{index}", "provenance": provenance, "head": f"h{index + 1}",
             "weight": WEIGHTS[index % 3], "start": step * index} for index in range(count)]


def _live_epochs() -> tuple:
    """Seven eligible live epochs and one epoch for each exclusion of the live census."""
    eligible = _plain("live", 6, "live") + [
        {"task": "live-outer", "start": 3000.0, "session": "s-live-outer",
         "steps": ((3000, "ROUTED"), (3100, "APPROVED"))}]
    excluded = [{"task": "live-inner", "session": "s-live-outer",
                 "steps": ((3020, "ROUTED"), (3040, "APPROVED"))},
                {"task": "live-synthetic", "synthetic": True},
                {"task": "live-imported", "provenance": "imported"},
                {"task": "live-mixed", "step_provenance": "imported"},
                {"task": "live-no-transcript", "no_transcript": True},
                {"task": "live-corrupt", "corrupt": True},
                {"task": "live-partial", "partial": True},
                {"task": "live-open", "status": "open"},
                {"task": "live-unreplayed", "unreplayed": True}]
    return eligible, excluded


def _historical_epochs() -> tuple:
    """Six eligible reconstructed epochs and one for each exclusion of the historical
    census: a session whose transcript is not in the snapshot, a contour the record never
    imported, a partly recorded session, an epoch with a reconstructed and a live row in one
    session (mixed source), a session holding a row of an unnamed source, an epoch whose
    recorded input the record has not replayed, an unreadable transcript, and an epoch left
    with no common time."""
    eligible = _plain("hist", 5, "imported", 50.0) + [
        {"task": "hist-outer", "provenance": "imported", "start": 300.0, "session": "s-hist-outer",
         "steps": ((300, "ROUTED"), (400, "APPROVED"))}]
    excluded = [{"task": "hist-inner", "provenance": "imported", "session": "s-hist-outer",
                 "steps": ((320, "ROUTED"), (340, "APPROVED"))},
                {"task": "hist-no-transcript", "provenance": "imported", "no_transcript": True},
                {"task": "hist-unrecorded", "provenance": "imported", "child": True},
                {"task": "hist-partial", "provenance": "imported", "partial": True},
                {"task": "hist-mixed", "provenance": "imported", "live_row": True},
                {"task": "hist-unresolved", "provenance": "imported", "unresolved_row": True},
                {"task": "hist-unreplayed", "provenance": "imported", "unreplayed": True},
                {"task": "hist-corrupt", "provenance": "imported", "corrupt": True}]
    return eligible, excluded


HISTORICAL_OUTSIDE = ({"task": "hist-late", "provenance": "imported", "start": 2400.0},
                      {"task": "hist-synthetic", "provenance": "imported", "synthetic": True, "start": 2800.0})


def _census_gaps(conn, chosen: list, counts: dict, outside: int = 0) -> list:
    """Why a census is not one census of its frame: an epoch the record opened inside the frame
    stands in neither row of the census, chosen or counted under a reason. `outside` is the
    number of opened epochs that lie outside the frame, after its cutoff or synthetic. The
    command counts exclusions by reason and names only the chosen epochs, so the gap is read
    from the totals; a census that still meets the minimum after losing an epoch is refused."""
    opened = conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'task'").fetchone()[0] - outside
    counted = sum(counts.values())
    if len(chosen) + counted >= opened:
        return []
    return [f"{opened} epochs are opened inside the frame and the census accounts for "
            f"{len(chosen) + counted} of them: {len(chosen)} chosen and {counted} excluded"]


def _answer(answer: tuple) -> dict:
    """A side's answer as the report keeps it: its exit, its task count and its error."""
    return {"exit": answer[0], "tasks": answer[1].get("tasks"), "error": answer[1].get("error")}


def _counted_once(counts: dict, reasons: tuple) -> list:
    """[why a census is not one exclusion under each of `reasons`], else []."""
    if counts == dict.fromkeys(reasons, 1):
        return []
    return [f"the census counts {counts} where the fixture leaves one epoch under each of {list(reasons)}"]


def populations_positive(spec) -> dict:
    """Both censuses of R6 through `telemetry-compare.py`: every eligible epoch chosen, every
    exclusion counted under its own reason, each epoch opened inside the frame standing in its
    census, and five needed in each population on its own."""
    root = Path(spec.root) / "populations"
    root.mkdir()
    with _spool_at(root / "spool"):
        return _populations(root)


def _populations(root: Path) -> dict:
    compare = load_script("telemetry-compare")
    violations, modes = [], {}

    eligible, excluded = _live_epochs()
    with _LiveRecord(root / "live", eligible + excluded) as live:
        chosen, counts = compare.live_set(live.conn, live.transcripts, live.paths)
        gaps = _census_gaps(live.conn, chosen, counts)
    chosen_ids = sorted(key[1] for key, _ in chosen)
    modes["live_census"] = {"chosen": chosen_ids, "excluded": counts}
    if chosen_ids != sorted(item["task"] for item in eligible):
        violations.append(f"the live census does not use exactly the eligible epochs: {chosen_ids}")
    violations += _counted_once(counts, LIVE_REASONS)
    if gaps:
        violations.append(f"the live census is not one census of its frame: {gaps[0]}")

    eligible, excluded = _historical_epochs()
    outside = list(HISTORICAL_OUTSIDE)
    with _ImportedRecord(root / "historical", eligible + excluded + outside) as imported:
        chosen, counts = compare.historical_set(imported.conn, _cutoff_ms(),
                                                compare.snapshot_stems(imported.snapshot), imported.paths)
        gaps = _census_gaps(imported.conn, chosen, counts, outside=len(outside))
    chosen_ids = sorted(key[1] for key, _ in chosen)
    modes["historical_census"] = {"chosen": chosen_ids, "excluded": counts,
                                  "outside": sorted(item["task"] for item in outside)}
    if chosen_ids != sorted(item["task"] for item in eligible):
        violations.append(f"the historical census does not use exactly the eligible epochs: {chosen_ids}")
    violations += _counted_once(counts, HISTORICAL_REASONS)
    if gaps:
        violations.append(f"the historical census is not one census of its frame: {gaps[0]}")

    modes["minimum"] = {}
    for label, live_count, imported_count, wanted in (
            ("five_and_five", 5, 5, ((compare.EXIT_OK, 5), (compare.EXIT_OK, 5))),
            ("live_short", 4, 6, ((compare.EXIT_PREMISE, 4), (compare.EXIT_OK, 6))),
            ("historical_short", 6, 4, ((compare.EXIT_OK, 6), (compare.EXIT_PREMISE, 4)))):
        live_epochs = _plain(f"{label}-live", live_count, "live")
        imported_epochs = _plain(f"{label}-hist", imported_count, "imported", 50.0)
        with _LiveRecord(root / f"{label}-live", live_epochs + imported_epochs) as live, \
                _ImportedRecord(root / f"{label}-imported", live_epochs + imported_epochs) as imported:
            with live.as_the_command_reads():
                live_answer = compare.live(5, False, 0)
            imported_answer = compare.historical(imported.conn, imported.premises, imported.snapshot, 5)
        modes["minimum"][label] = {"live": _answer(live_answer), "imported": _answer(imported_answer)}
        for side, answer, (status, tasks) in zip(("live", "imported"), (live_answer, imported_answer), wanted):
            short = tasks < 5
            if (answer[0], answer[1].get("tasks")) != (status, tasks) or (
                    short != ("fewer than 5" in (answer[1].get("error") or ""))) or (not short and answer[1].get("ok") is not True):
                violations.append(f"{label}: the {side} side answers {answer[0]}, {answer[1].get('tasks')} epochs, "
                                  f"{answer[1].get('error')} where the fixture lays out {status}, {tasks}")

    # Four epochs and one more whose transcript is missing: the fifth is never made up.
    unmatched = _plain("unmatched", 4, "live") + [{"task": "unmatched-none", "no_transcript": True}]
    with _LiveRecord(root / "unmatched", unmatched) as live, live.as_the_command_reads():
        unmatched_answer = compare.live(5, False, 0)

    # Four epochs whose transcripts lie under two roots: every session id is met twice.
    repeated = _plain("repeated", 4, "live")
    base = root / "repeated"
    base.mkdir()
    _record(base / "record.sqlite", repeated)
    for name in ("first", "second"):
        _write_transcripts(base / name / "projects", repeated)
    with _record_at(base / "record.sqlite"), _roots(base / "first", base / "second"):
        repeated_answer = compare.live(5, False, 0)
    # The same four epochs reconstructed, each transcript twice in the snapshot, opened
    # inside the historical frame's cutoff.
    imported_repeated = _plain("repeated", 4, "imported", 50.0)
    with _ImportedRecord(base / "imported", imported_repeated, twice=True) as imported:
        imported_repeated_answer = compare.historical(imported.conn, imported.premises, imported.snapshot, 5)

    modes["distinct"] = {"unmatched": _answer(unmatched_answer), "repeated": _answer(repeated_answer),
                         "imported_repeated": _answer(imported_repeated_answer)}
    for label, answer, error in (("unmatched", unmatched_answer, "4 live task(s), fewer than 5"),
                                 ("repeated", repeated_answer, "4 live task(s), fewer than 5"),
                                 ("imported repeated", imported_repeated_answer,
                                  "4 task(s) join the snapshot, fewer than 5")):
        if (answer[0], answer[1].get("error")) != (compare.EXIT_PREMISE, error):
            violations.append(f"{label}: the command answers {answer[0]}, {answer[1].get('error')} "
                              f"where four distinct epochs must leave it short")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def populations_negative(spec, fault: str) -> dict:
    """`shortened-census`: the same census over a record whose task row of one eligible epoch is
    gone while its opening event stays. Six epochs remain and meet the minimum; the census
    must still be refused for the epoch it does not stand."""
    if fault != "shortened-census":
        raise ContractError(f"the populations family knows no fault {fault!r}")
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "populations-fault"
    root.mkdir()
    eligible, excluded = _live_epochs()
    dropped = eligible[0]["task"]

    def shorten(conn) -> None:
        conn.execute("DELETE FROM tasks WHERE task_id = ?", (dropped,))

    with _spool_at(root / "spool"), _LiveRecord(root / "record", eligible + excluded, shorten) as live:
        chosen, counts = compare.live_set(live.conn, live.transcripts, live.paths)
        gaps = _census_gaps(live.conn, chosen, counts)
    rejected = [f"shortened-census: {gap}" for gap in gaps]
    if len(chosen) < 5 or any(key[1] == dropped for key, _ in chosen):
        raise ContractError(f"the shortened census is not built: {len(chosen)} chosen, {dropped} among them")
    return {"rejected": rejected, "fault": fault}


# --- family: common mask ---------------------------------------------------------------------

def mask_width(window: "tuple[float, float]", others: list) -> float:
    """The span of `window` covered by no interval in `others`, in the unit the intervals are
    given in — the record's timestamps, milliseconds."""
    start, until = window
    covered = sorted((max(start, lo), min(until, hi)) for lo, hi in others if max(start, lo) < min(until, hi))
    survived, cursor = 0.0, start
    for lo, hi in covered:
        if lo > cursor:
            survived += lo - cursor
        cursor = max(cursor, hi)
    return survived + max(0.0, until - cursor)


def masked_widths(windows: dict) -> dict:
    """R6's common time mask, computed independently of the product. `windows` maps (epoch key,
    session) to its (lo, hi) in milliseconds, as the record's readers give them; each keeps
    only the span no other epoch's window in the same session covers."""
    return {name: mask_width(window, [other for other_name, other in windows.items()
                                      if other_name != name and other_name[1] == name[1]])
            for name, window in windows.items()}


def _span(task: str, start: float, end: float, session: str, **extra) -> dict:
    """One epoch whose window is [start, end): a ROUTED line opens it, an APPROVED line ends it."""
    return dict({"task": task, "session": session, "steps": ((start, "ROUTED"), (end, "APPROVED"))}, **extra)


def _call(verb: str) -> str:
    return CALL.format(verb)


def _mask_epochs() -> list:
    """The epochs of the mask fixture, each window closed by its last command line."""
    return [
        _span("mask-a", 0, 100, "s-overlap"), _span("mask-b", 80, 140, "s-overlap"),
        {"task": "mask-touch-a", "session": "s-touch", "steps": ((200, "ROUTED"), (300, "ROUTED"))},
        _span("mask-touch-b", 300, 320, "s-touch"),
        _span("mask-outer", 400, 500, "s-contained"), _span("mask-inner", 420, 440, "s-contained"),
        _span("mask-triple-a", 600, 700, "s-triple"), _span("mask-triple-b", 680, 740, "s-triple"),
        _span("mask-triple-c", 690, 710, "s-triple"),
        _span("mask-kept", 800, 900, "s-excluded"),
        _span("mask-excluded", 880, 940, "s-excluded", synthetic=True),
        _span("mask-one", 1000, 1100, "s-left"), _span("mask-two", 1050, 1150, "s-right"),
        # A call with no time of its own: the time from the call before it to the end has no
        # phase on the call path.
        {"task": "mask-untimed", "session": "s-untimed",
         "steps": ((1200, "ROUTED"), (1240, "PLANNING"), (1300, "APPROVED")),
         "calls": ((1199.996, _call("classify"), 1200, False), (1240, _call("plan"), 1240, False),
                   (None, _call("approve"), 1300, False))},
        # A call that got no result: from its call to the end the node is unknown on the
        # result path.
        {"task": "mask-no-result", "session": "s-no-result",
         "steps": ((1400, "ROUTED"), (1460, "PLANNING"), (1500, "APPROVED")),
         "calls": ((1399.996, _call("classify"), 1400, False), (1460, _call("plan"), None, False),
                   (1499.996, _call("approve"), 1500, False))},
        # The transcript shows the first command answered 4 ms after the record notes it:
        # that time is covered on no transcript path.
        {"task": "mask-uncovered", "session": "s-uncovered",
         "steps": ((1600, "ROUTED"), (1700, "APPROVED")),
         "calls": ((1600, _call("classify"), 1604, False), (1699.996, _call("approve"), 1700, False))},
    ]


def _kept(**phases):
    """The phases an epoch keeps on each path; `call` and `result` name a path that keeps
    other phases than the record does."""
    named = {path: phases.pop(path, None) for path in PATHS if path in phases}
    return {path: {phase: ms for phase, ms in (named.get(path) or phases).items() if ms} for path in PATHS}


MASKED_MS = {"mask-a": 80000.0, "mask-b": 40000.0, "mask-touch-a": 100000.0, "mask-touch-b": 20000.0,
             "mask-outer": 80000.0, "mask-inner": 0.0, "mask-triple-a": 80000.0, "mask-triple-b": 30000.0,
             "mask-triple-c": 0.0, "mask-kept": 80000.0, "mask-excluded": 40000.0}

# Each epoch the census keeps: the phases it keeps per path, and (reason, start, end) of
# every span the mask removed from it, in milliseconds.
MASK_KEPT = {
    "mask-a": (_kept(order=80000), [("epoch_overlap", 80000, 100000)]),
    "mask-b": (_kept(execution=40000), [("epoch_overlap", 80000, 100000)]),
    "mask-touch-a": (_kept(order=100000), []),
    "mask-touch-b": (_kept(order=20000, call={"order": 19996, "execution": 4}), []),
    "mask-outer": (_kept(order=20000, execution=60000), [("epoch_overlap", 420000, 440000)]),
    "mask-triple-a": (_kept(order=80000), [("epoch_overlap", 680000, 700000)]),
    "mask-triple-b": (_kept(execution=30000), [("epoch_overlap", 680000, 710000)]),
    "mask-kept": (_kept(order=80000), [("epoch_overlap", 880000, 900000)]),
    "mask-one": (_kept(order=100000, call={"order": 99996, "execution": 4}), []),
    "mask-two": (_kept(order=100000, call={"order": 99996, "execution": 4}), []),
    "mask-untimed": (_kept(order=40000), [("ambiguous:call", 1240000, 1300000)]),
    "mask-no-result": (_kept(order=60000), [("ambiguous:result", 1460000, 1500000)]),
    "mask-uncovered": (_kept(order=96000, call={"order": 95996, "execution": 4}),
                       [("uncovered:result", 1600000, 1604000)]),
}
MASK_LEFT_OUT = {"mask-excluded": "live_tasks_synthetic",
                 "mask-inner": "live_tasks_without_common_time",
                 "mask-triple-c": "live_tasks_without_common_time"}


def _given(chosen: list, sides: tuple) -> dict:
    """What the product gave each epoch it chose, in the shape the validator reads: task ->
    {"paths": {path: {phase: ms}}, "removed": [(reason, start, end)]}, counted from the
    fixture's zero."""
    out = {key[1]: {"paths": {path: dict(sides[path_index][index]) for path_index, path in enumerate(PATHS)},
                    "removed": []}
           for index, (key, _) in enumerate(chosen)}
    for span in sides[3]:
        out[span["task"][1]]["removed"].append((span["reason"], span["start"] - ZERO_MS, span["end"] - ZERO_MS))
    for item in out.values():
        item["removed"].sort()
    return out


def _mask_rejections(expected: dict, left_out: dict, given: dict, counts: dict) -> list:
    """Why the time the product gave is not the time the common mask leaves. `expected` maps
    each epoch the census must choose to the phases it keeps on every path and the spans
    removed from it; `left_out` maps each epoch the census must count to its reason;
    `given` and `counts` are what the product gave."""
    rejections = []
    for task in sorted(set(expected) | set(left_out) | set(given)):
        want, have = expected.get(task), given.get(task)
        if want is None:
            if task in given:
                rejections.append(f"{task} is chosen though the census must leave it out"
                                  + (f" under {left_out[task]}" if task in left_out else ""))
        elif have is None:
            rejections.append(f"{task} has common time yet leaves the census")
        elif have["paths"] != want[0]:
            path = next(name for name in PATHS if have["paths"][name] != want[0][name])
            rejections.append(f"{task} is given {have['paths'][path]} on the {path} path "
                              f"where the mask leaves {want[0][path]}")
        elif have["removed"] != want[1]:
            rejections.append(f"{task} has {have['removed']} removed where the mask removes {want[1]}")
    laid_out = dict.fromkeys(LIVE_REASONS if "live_tasks_synthetic" in counts or not counts else
                             HISTORICAL_REASONS, 0)
    for reason in left_out.values():
        laid_out[reason] += 1
    if counts != laid_out:
        rejections.append(f"the census counts {counts} where the fixture lays out {laid_out}")
    return rejections


def _with(epochs: list, task: str, **changes) -> list:
    """`epochs` with `changes` laid over the spec of `task`."""
    return [dict(spec, **changes) if spec["task"] == task else spec for spec in epochs]


def _without(epochs: list, *tasks: str) -> list:
    return [spec for spec in epochs if spec["task"] not in tasks]


def common_mask_positive(spec) -> dict:
    """The common time mask of `telemetry-compare.py` on both sides and both transcript
    timings: the overlap of two epochs' windows in one session is dropped from both, an
    excluded competitor still removes its span, an epoch left with no time leaves the census,
    touching windows and separate sessions remove nothing, and time missing on one path is
    removed from every path. Five epochs more than the minimum are still not enough to hide
    the epochs the mask leaves without time."""
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "common-mask"
    root.mkdir()
    epochs = _mask_epochs()
    violations, modes = [], {}

    def judged(label: str, record, census, expected: dict, left_out: dict, *census_arguments) -> tuple:
        """Count and read `record` through the product's `census`; every deviation from what the
        order's mask leaves is kept."""
        chosen, counts = census(record.conn, *census_arguments)
        given = _given(chosen, _sides(compare, record, chosen))
        violations.extend(f"{label}: {reason}" for reason in _mask_rejections(expected, left_out, given, counts))
        return chosen, counts, given

    without_b = {task: value for task, value in MASK_KEPT.items() if task != "mask-b"}
    left_without_b = {task: reason for task, reason in MASK_LEFT_OUT.items() if task != "mask-b"}
    left_historical = {"mask-inner": "historical_tasks_without_common_time",
                       "mask-triple-c": "historical_tasks_without_common_time"}

    with _LiveRecord(root / "live", epochs) as live:
        chosen, counts, given = judged("live", live, compare.live_set, MASK_KEPT, MASK_LEFT_OUT,
                                       live.transcripts, live.paths)
    modes["kept"] = {key[1]: given[key[1]]["paths"]["record"] for key, _ in chosen}
    modes["excluded"] = counts

    # The competitor is excluded for its own reason and still removes its span.
    with _LiveRecord(root / "competitor-excluded", _with(epochs, "mask-b", status="open")) as live:
        judged("competitor excluded", live, compare.live_set, without_b, {**MASK_LEFT_OUT, "mask-b": "live_tasks_open"},
               live.transcripts, live.paths)

    # The same two epochs in two sessions do not mask each other: the first keeps its whole
    # window.
    alone = {**without_b, "mask-a": (_kept(order=100000, call={"order": 99996, "execution": 4}), [])}
    with _LiveRecord(root / "competitor-absent", _without(epochs, "mask-b")) as live:
        judged("competitor absent", live, compare.live_set, alone, left_without_b, live.transcripts, live.paths)

    imported = [dict(spec, provenance="imported") for spec in epochs]
    with _ImportedRecord(root / "imported", imported, cutoff=LATE_S) as record:
        judged("imported", record, compare.historical_set, MASK_KEPT, left_historical,
               _ms(LATE_S), compare.snapshot_stems(record.snapshot), record.paths)

    # A competitor whose last act lies after the cutoff is outside the frame and still
    # removes its span; the epochs that end after the cutoff are outside it too.
    late = _with(imported, "mask-b", steps=((80, "ROUTED"), (140, "APPROVED"), (LATE_S, "EXECUTING")))
    after_cutoff = ("mask-b", "mask-one", "mask-two", "mask-untimed", "mask-no-result", "mask-uncovered")
    with _ImportedRecord(root / "competitor-late", late) as record:
        judged("competitor late", record, compare.historical_set,
               {task: value for task, value in MASK_KEPT.items() if task not in after_cutoff},
               left_historical, _cutoff_ms(), compare.snapshot_stems(record.snapshot), record.paths)

    # The epochs the mask leaves without time are gone before the sample is counted.
    with _LiveRecord(root / "command", epochs) as live, live.as_the_command_reads():
        short = compare.live(15, False, 0)
        enough = compare.live(13, False, 0)
    modes["sample"] = {"short": short[1].get("error"), "enough": {"exit": enough[0], "ok": enough[1].get("ok")}}
    if (short[0], short[1].get("tasks"), short[1].get("error")) != (
            compare.EXIT_PREMISE, 13, "13 live task(s), fewer than 15"):
        violations.append(f"13 epochs are not what the census offers: exit {short[0]}, {short[1]}")
    if enough[0] != compare.EXIT_OK or enough[1].get("ok") is not True:
        violations.append(f"13 epochs do not agree on the record against the transcripts: {enough[1]}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def _unmasked_reader(compare, conn, transcripts: dict):
    """The product's three-path reader with the mask's answer replaced: every epoch keeps its
    whole window, as a record without the common time mask would give it."""

    class Unmasked(compare.Paths):
        def masked(self, key, windows, by_session):
            sides = ({}, {}, {})
            for session, window in sorted(windows.items()):
                for name, total in zip(PATHS, sides):
                    for phase, ms in compare.masked_phase_ms([window], *self.of(session)[name]).items():
                        total[phase] = total.get(phase, 0) + ms
            return (*sides, [])

    return Unmasked(conn, lambda session: (
        compare.file_calls(transcripts[session]) if session in transcripts else ([], 0)))


def common_mask_negative(spec, fault: str) -> dict:
    """`overlap-kept`: the same census and validator over sides that keep, in each epoch, the
    span the mask removes — the kept overlap must be refused, and the epochs left without
    common time with it."""
    if fault != "overlap-kept":
        raise ContractError(f"the common-mask family knows no fault {fault!r}")
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "common-mask-fault"
    root.mkdir()
    epochs = _mask_epochs()
    path = root / "record.sqlite"
    _record(path, epochs)
    transcripts = _write_transcripts(root / "projects", epochs)
    conn = _reader(path)
    try:
        unmasked = _unmasked_reader(compare, conn, transcripts)
        chosen, counts = compare.live_set(conn, transcripts, unmasked)
        given = _given(chosen, _sides(compare, type("Record", (), {"conn": conn, "paths": unmasked})(), chosen))
    finally:
        conn.close()
    rejected = [f"overlap-kept: {reason}" for reason in _mask_rejections(MASK_KEPT, MASK_LEFT_OUT, given, counts)]
    if not any(reason.startswith("overlap-kept: mask-a ") for reason in rejected):
        raise ContractError(f"the kept overlap is not refused: {rejected}")
    return {"rejected": rejected, "fault": fault}


# --- family: phase weights -------------------------------------------------------------------

ORDER_STEPS = ((0, "PLANNING"), (60, "APPROVED"), (100, "EXECUTING"))
ORDER_CALLS = ((-LEAD, _call("plan"), 0, False), (54, _call("approve"), 66, False),
                (100 - LEAD, _call("execute"), 100, False))
SHORT_STEPS = ((0, "APPROVED"), (5, "EXECUTING"))


def _weight_epochs(long_steps, long_calls, short_calls=None) -> list:
    """One long epoch of 100 seconds and four of 5, each in a session of its own."""
    short = {"steps": SHORT_STEPS, **({"calls": short_calls} if short_calls else {})}
    return [{"task": "weight-long", "session": "s-long", "steps": long_steps, "calls": long_calls}] + [
        dict(short, task=f"weight-short-{index}") for index in range(4)]


# The order's own case. Planning takes 60 of the long epoch's 100 seconds in the record, 54
# on the call path and 66 on the result path: 50% against 45% and 55% of the pooled time.
ORDER_AGREEMENT = {
    "planning": {"record_ms": [60000, 120000], "transcript_ms": [54000, 120000], "record": 0.5,
                 "transcript": 0.45, "lo": 0.45, "hi": 0.55, "difference": 0.05,
                 "difference_at_result": 0.05, "tolerance": 0.05, "ok": True},
    # Execution is the mirror image: the call path is the greater share there.
    "execution": {"record_ms": [60000, 120000], "transcript_ms": [66000, 120000], "record": 0.5,
                  "transcript": 0.55, "lo": 0.45, "hi": 0.55, "difference": 0.05,
                  "difference_at_result": 0.05, "tolerance": 0.05, "ok": True},
}
# A difference beyond the tolerance on order and execution, each computed from the same
# fixture: on the call path order takes 4 seconds where the record holds 10, planning 62
# against 60 and execution 34 against 30, all on the long epoch, and the result path falls
# on the record's own lines. The bounds run from the lesser share to the greater, whichever
# path holds each. The tolerance is the greater of 2 points and half the interval's width:
# planning's interval is 1/60 wide, so its difference of 1/60 lies within the 2 points.
BEYOND = {
    "order": {"record": 1 / 12, "transcript": 1 / 30, "lo": 1 / 30, "hi": 1 / 12, "tolerance": 1 / 40,
              "difference": 1 / 20, "difference_at_result": 0, "ok": False},
    "planning": {"record": 1 / 2, "transcript": 31 / 60, "lo": 1 / 2, "hi": 31 / 60, "tolerance": 0.02,
                 "difference": 1 / 60, "difference_at_result": 0, "ok": True},
    "execution": {"record": 5 / 12, "transcript": 9 / 20, "lo": 5 / 12, "hi": 9 / 20, "tolerance": 0.02,
                  "difference": 1 / 30, "difference_at_result": 0, "ok": False},
}


def _near(got: float, want: float) -> bool:
    return abs(got - want) < 1e-9


def _agreement_rejections(agreement: dict, expected: dict) -> list:
    """Why an agreement is not the one `expected` names, phase by phase: the exact numerators
    and denominators, the shares and bounds, the tolerance, both differences and the
    inclusive decision."""
    return [f"{phase} {field} is {agreement['phases'].get(phase, {}).get(field)} where the fixture "
            f"lays out {value}"
            for phase, fields in expected.items() for field, value in fields.items()
            if agreement["phases"].get(phase, {}).get(field) != value]


def phase_weights_positive(spec) -> dict:
    """R6's duration weighting in `telemetry-compare.py`: a long task weighs by its time and
    not as one task, the decision is inclusive and made on exact ratios, the bounds are
    ordered whatever the two paths say, a node the phases do not name stays outside them,
    commands answered at one time keep the order of their calls, time that no path can place
    leaves every path alike, a landing's overlapping intervals are united and counted once, a
    proved enumeration has no standard error, and missing or unreadable evidence is not a
    difference."""
    compare = load_script("telemetry-compare")
    root = Path(spec.root) / "phase-weights"
    root.mkdir()
    violations, modes = [], {}

    with _LiveRecord(root / "order", _weight_epochs(ORDER_STEPS, ORDER_CALLS)) as live:
        chosen, _ = compare.live_set(live.conn, live.transcripts, live.paths)
        record, early, late, _ = _sides(compare, live, chosen)
        shares = compare.side_shares(record)
        agreed = compare.agreement(record, early, late)
        with live.as_the_command_reads():
            answer = compare.live(5, False, 0)
    modes["order"] = {phase: {field: stat[field] for field in ("record", "transcript", "lo", "hi", "se", "ok")}
                      for phase, stat in agreed["phases"].items()}
    if (answer[0], answer[1].get("tasks")) != (compare.EXIT_OK, 5):
        violations.append(f"the order's five epochs do not agree: exit {answer[0]}, {answer[1].get('error')}")
    violations += _agreement_rejections(agreed, ORDER_AGREEMENT)
    # Equal task weighting would give the long epoch's 60% as one of five tasks: 12%.
    if shares["planning"]["share"] != 0.5 or shares["planning"]["numerator"] != 60000:
        violations.append(f"planning is not weighed by time: {shares['planning']}")
    # The standard error is that of the per-task shares, reported apart from the pooled one:
    # 0.6 against four of 0 on the record, 0.54 against four of 1 on the call path.
    if not (_near(shares["planning"]["se"], 0.12) and _near(agreed["phases"]["planning"]["se"], 0.108)):
        violations.append(f"the standard error is not read across the per-task shares: "
                          f"{shares['planning']['se']}, {agreed['phases']['planning']['se']}")

    # Reversed endpoints and a difference beyond the tolerance: here the call path is the
    # greater share of planning and the lesser one of order.
    with _LiveRecord(root / "reversed", _weight_epochs(
            ((0, "ROUTED"), (10, "PLANNING"), (70, "APPROVED"), (100, "EXECUTING")),
            ((-LEAD, _call("classify"), 0, False), (4, _call("plan"), 10, False),
             (66, _call("approve"), 70, False), (100 - LEAD, _call("execute"), 100, False)))) as live:
        chosen, _ = compare.live_set(live.conn, live.transcripts, live.paths)
        agreed = compare.agreement(*_sides(compare, live, chosen)[:3])
        with live.as_the_command_reads():
            answer = compare.live(5, False, 0)
    modes["reversed"] = {phase: {field: stat[field] for field in ("record", "transcript", "lo", "hi", "difference",
                                                                "difference_at_result", "tolerance", "ok")}
                         for phase, stat in agreed["phases"].items()}
    violations += _agreement_rejections(agreed, BEYOND)
    if answer[0] != compare.EXIT_DIFFER or "error" in answer[1]:
        violations.append(f"a difference beyond the tolerance is not the difference exit: {answer[0]}, {answer[1]}")

    # A node the phases do not name keeps its own time and takes none from the others.
    with _LiveRecord(root / "unnamed", [{
            "task": "weight-unnamed", "steps": ((0, "PLANNING"), (20, "PAUSED"), (30, "APPROVED"),
                                                (100, "EXECUTING"))}]) as live:
        chosen, _ = compare.live_set(live.conn, live.transcripts, live.paths)
        record, early, late, _ = _sides(compare, live, chosen)
    modes["unnamed"] = {"record": record[0], "call": early[0], "result": late[0]}
    if record[0] != {"planning": 20000, "other": 10000, "execution": 70000} or late[0] != record[0] or (
            early[0] != {"planning": 19996, "other": 10000, "execution": 70004}):
        violations.append(f"an unnamed node does not keep its own time: {record[0]}, {early[0]}, {late[0]}")

    # Two commands answered at one time leave the session in the node of the later call, on
    # the record and on both transcript timings: at result time the node names do not decide.
    # The epoch ends where its resolve command lands, so its resolution keeps no time.
    with _LiveRecord(root / "tied", [{
            "task": "weight-tied",
            "steps": ((0, "ROUTED"), (10, "VERIFYING"), (10, "EXECUTING"), (50, "RESOLVED")),
            "calls": ((-LEAD, _call("classify"), 0, False), (10, _call("record-result"), 10, False),
                      (10, _call("execute"), 10, False), (50, _call("resolve"), 50, False))}]) as live:
        record, early, late, _ = _sides(compare, live, compare.live_set(live.conn, live.transcripts, live.paths)[0])
    modes["tied"] = {"record": record[0], "call": early[0], "result": late[0]}
    if any(path[0] != {"order": 10000, "execution": 40000} for path in (record, early, late)):
        violations.append(f"two commands answered at one time do not keep the order of their calls on every "
                          f"path: {record[0]}, {early[0]}, {late[0]}")

    # Time no path can place leaves the weighting on every path alike, so all three weigh the
    # same 55 seconds. In the first session the transcript starts 5 seconds late, shows one
    # command twice at one time and carries a call without a time of its own: the time before
    # its first command is covered by no transcript path, and the time from the command before
    # the call without a time to the one after it has no phase at call time. Both leave every
    # path. The second session overlaps the first and keeps its time whole.
    edges = ((5, _call("classify"), 5, False), (10 - LEAD, _call("plan"), 10, False),
             (10 - LEAD, _call("plan"), 10, False), (None, _call("approve"), 30, False),
             (50 - LEAD, _call("execute"), 50, False))
    with _LiveRecord(root / "edges", [
            {"task": "weight-edges", "session": "s-edges",
             "steps": ((0, "ROUTED"), (10, "PLANNING"), (30, "APPROVED"), (50, "EXECUTING")), "calls": edges},
            _span("weight-parallel", 25, 75, "s-parallel")]) as live:
        chosen, counts = compare.live_set(live.conn, live.transcripts, live.paths)
        record, early, late, _ = _sides(compare, live, chosen)
        given = _given(chosen, (record, early, late, _))
        agreed = compare.agreement(record, early, late)
    modes["edges"] = {task: item["paths"] for task, item in given.items()}
    violations += _mask_rejections(
        {"weight-edges": (_kept(order=4996, execution=4),
                          [("ambiguous:call", 9996, 49996), ("uncovered:call", 0, 5000)]),
         "weight-parallel": (_kept(order=50000, call={"order": 49996, "execution": 4}), [])},
        {}, given, counts)
    if any(stat["record_ms"][1] != 55000 or stat["transcript_ms"][1] != 55000 for stat in agreed["phases"].values()):
        violations.append(f"the paths do not all weigh the same time: {agreed['phases']}")

    # Landings of two branches in one session: their intervals overlap and the overlap is
    # counted once, inside the time the common mask leaves, on the record and on both transcript
    # timings. The session is in one node at a time for both epochs, so the rival's steps place
    # it back in order from 25 seconds on. The record pairs each branch's start with its
    # landing, from 10 to 30 and from 20 to 40; a transcript places one landing from the first
    # land call to the call that exited 0, from 10 to 40 at call time and from 12 to 42 at
    # result time.
    landing_epochs = [
        {"task": "weight-landing", "session": "s-landing",
         "steps": ((0, "ROUTED"), (5, "APPROVED"), (100, "EXECUTING")),
         "landing": ((10, "land:start", "b1"), (20, "land:start", "b2"), (25, "land:start", "b2"),
                     (30, "land:landed", "b1"), (40, "land:landed", "b2"))},
        {"task": "landing-rival", "session": "s-landing", "steps": ((25, "ROUTED"), (35, "ROUTED"))}]
    landing_calls = [[-LEAD, _call("classify"), 0, False], [5 - LEAD, _call("approve"), 5, False],
                     [25 - LEAD, _call("classify"), 25, False], [35 - LEAD, _call("classify"), 35, False],
                     [10, LAND, 12, True], [40, LAND, 42, False], [100 - LEAD, _call("execute"), 100, False]]
    with _LiveRecord(root / "landing", [dict(spec, calls=tuple(landing_calls)) for spec in landing_epochs]) as live:
        chosen, counts = compare.live_set(live.conn, live.transcripts, live.paths)
        given = _given(chosen, _sides(compare, live, chosen))
    modes["landing"] = {task: item["paths"] for task, item in given.items()}
    # The kept time is 25 seconds before the rival's window and 65 after it; the landing takes
    # 15 seconds from execution and 5 from order on each path.
    kept = _kept(order=65000, execution=5000, landing=20000,
                 call={"order": 64992, "execution": 5008, "landing": 20000},
                 result={"order": 63000, "execution": 7000, "landing": 20000})
    violations += _mask_rejections(
        {"weight-landing": (kept, [("epoch_overlap", 25000, 35000)])},
        {"landing-rival": "live_tasks_without_common_time"},
        {task: {"paths": item["paths"], "removed": item["removed"]} for task, item in given.items()}, counts)

    # Five epochs whose shares are all the same: the standard error is exactly zero, and it is
    # read from the five shares and not assumed. A minimum one above them is too few epochs.
    with _LiveRecord(root / "alike", [dict({"task": f"weight-alike-{index}", "steps": SHORT_STEPS})
                                      for index in range(5)]) as live:
        chosen, _ = compare.live_set(live.conn, live.transcripts, live.paths)
        alike = compare.side_shares(_sides(compare, live, chosen)[0])
        with live.as_the_command_reads():
            too_few = compare.live(6, False, 0)
    modes["alike"] = alike["execution"]
    if alike["execution"]["se"] != 0.0 or alike["execution"]["numerator"] != 25000:
        violations.append(f"five equal shares do not give a zero standard error: {alike['execution']}")

    # Missing evidence is not a difference: no time at all, a corrupt transcript, an unreadable
    # file and too few epochs each give the evidence exit of 2 and not the difference exit of 1.
    with _LiveRecord(root / "missing", _with(_weight_epochs(ORDER_STEPS, ORDER_CALLS), "weight-short-0",
                                             corrupt=True)) as live:
        with live.as_the_command_reads():
            corrupt = compare.live(5, False, 0)
        directory = root / "unreadable"
        directory.mkdir()
        with _record_at(live.path), _transcripts_as({session: directory for session in live.transcripts}):
            unreadable = compare.live(5, False, 0)
    nothing = compare.verdict(compare.agreement([], [], []))
    modes["missing"] = {"corrupt": corrupt[1].get("error"), "too_few": too_few[1].get("error"),
                       "unreadable": unreadable[1].get("error"), "no_time": nothing}
    wanted = ((corrupt, "4 live task(s), fewer than 5", {"live_tasks_transcript_corrupt": 1}),
              (too_few, "5 live task(s), fewer than 6", {}),
              (unreadable, "transcript cannot be read:", {}))
    for (status, payload), error, counts in wanted:
        if status != compare.EXIT_PREMISE or not (payload.get("error") or "").startswith(error) or any(
                payload.get(name) != value for name, value in counts.items()):
            violations.append(f"missing evidence is not told apart from a difference: exit {status}, "
                              f"{payload.get('error')}, {counts}")
    if nothing != compare.EXIT_PREMISE:
        violations.append(f"no time at all is not the evidence exit: {nothing}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


# The planning share each side of the two faults gives, weighed by time over the 120 seconds of
# the five epochs; the short epochs place the approve call 4 ms before the record's line.
BEYOND_TOLERANCE = {"record": 0.5, "call": 65996 / 120000, "result": 66000 / 120000}
BY_TIME = {"record": 0.5, "call": (11996 + 4 * 596) / 120000, "result": (12000 + 4 * 600) / 120000}
# The same epochs weighed one task one vote: the mean of the five epochs' own planning shares.
BY_VOTE = {"record": (0.6 + 4 * 0) / 5, "call": (0.11996 + 4 * 0.1192) / 5, "result": 0.12}


def phase_weights_negative(spec, fault: str) -> dict:
    """`timing-beyond-tolerance`: the order's epochs with the long epoch's approve call 12
    seconds later on both transcript paths, so that planning is 55% of the transcript's time
    against the record's 50% — a difference of 5 points beyond the tolerance of 2, which the
    decision rule must refuse. `equal-task-weight-agrees`: epochs on which one task one vote
    gives planning 12% on the record and on the transcript alike, while time gives 50% on the
    record against 12% on the transcript — a product that weighed tasks equally would agree,
    and the decision weighed by time must refuse."""
    compare = load_script("telemetry-compare")
    if fault == "timing-beyond-tolerance":
        root = Path(spec.root) / "phase-weights-far"
        root.mkdir()
        calls = ((-LEAD, _call("plan"), 0, False), (66 - LEAD, _call("approve"), 66, False),
                 (100 - LEAD, _call("execute"), 100, False))
        epochs = _weight_epochs(ORDER_STEPS, calls)
        wanted = BEYOND_TOLERANCE
    elif fault == "equal-task-weight-agrees":
        root = Path(spec.root) / "phase-weights-equal"
        root.mkdir()
        epochs = _weight_epochs(
            ORDER_STEPS,
            ((-LEAD, _call("plan"), 0, False), (12 - LEAD, _call("approve"), 12, False)),
            ((-LEAD, _call("plan"), 0, False), (0.6 - LEAD, _call("approve"), 0.6, False)))
        wanted = BY_TIME
    else:
        raise ContractError(f"the phase-weights family knows no fault {fault!r}")

    with _LiveRecord(root / "record", epochs) as live:
        chosen, counts = compare.live_set(live.conn, live.transcripts, live.paths)
        record, early, late, _ = _sides(compare, live, chosen)
        with live.as_the_command_reads():
            answer = compare.live(5, False, 0)
    if answer[0] != compare.EXIT_DIFFER or "error" in answer[1]:
        raise ContractError(f"{fault} is not refused: exit {answer[0]}, {answer[1].get('error')}")
    if len(chosen) != 5 or any(counts.values()):
        raise ContractError(f"{fault} is refused with an epoch left out: {len(chosen)} chosen, {counts}")
    sides = (("record", record), ("call", early), ("result", late))
    shares = {name: compare.side_shares(side)["planning"]["share"] for name, side in sides}
    planning = answer[1]["phases"]["planning"]
    if any(not _near(shares[name], value) for name, value in wanted.items()) or not _near(planning["tolerance"], 0.02):
        raise ContractError(f"{fault} is refused on other numbers than the fixture lays out: "
                            f"{shares}, tolerance {planning['tolerance']}")
    evidence = {}
    if fault == "equal-task-weight-agrees":
        # the five epochs' own planning shares, one task one vote, on each side
        vote = {name: sum(compare.side_shares([part]).get("planning", {}).get("share", 0.0) for part in side) / len(side)
                for name, side in sides}
        if any(not _near(vote[name], value) for name, value in BY_VOTE.items()):
            raise ContractError(f"one task one vote does not give the shares the fixture lays out: {vote}")
        evidence["task_vote"] = vote
    return {"rejected": [f"{fault}: the record's planning share {planning['record_ms'][0]} of "
                         f"{planning['record_ms'][1]} ms differs from the call-time share "
                         f"{planning['transcript_ms'][0]} of {planning['transcript_ms'][1]} ms by "
                         f"{planning['difference']}, beyond the tolerance {planning['tolerance']}"],
            "shares": shares, "fault": fault, **evidence}


# --- family: class coverage -----------------------------------------------------------------

def _coverage_rejections(rows: dict, arrived: dict, late: set) -> list:
    """Why the version view is not the coverage at the cutoff: `rows` maps (head, weight class)
    to its task count. A class must stand covered by an epoch that ended by the cutoff, with
    that epoch counted; a class whose only epoch ended later must not stand covered; a class
    no ended epoch brings must not be counted."""
    rejections = []
    for pair in sorted(set(rows) | set(arrived)):
        if pair in late and pair not in arrived and rows.get(pair):
            rejections.append(f"{pair[1]} under {pair[0]} stands covered only by an epoch that ended after the cutoff")
        elif pair in arrived and rows.get(pair) != arrived[pair]:
            rejections.append(f"{pair[1]} under {pair[0]} counts {rows.get(pair) or 0} epochs "
                              f"where {arrived[pair]} ended by the cutoff")
        elif pair not in late and pair not in arrived:
            rejections.append(f"{pair[1]} under {pair[0]} counts {rows.get(pair)} epochs "
                              f"where no epoch of that class ended by the cutoff")
    return rejections


COVERAGE_EPOCHS = (
    {"task": "coverage-small", "head": "h1", "weight": "small", "ended": 400.0},
    {"task": "coverage-medium", "head": "h1", "weight": "medium", "start": 100.0, "ended": 450.0},
    # An epoch counted once though it was opened by the cutoff and acts long after it.
    {"task": "coverage-later-act", "head": "h1", "weight": "small", "start": 200.0, "ended": 420.0,
     "steps": ((200, "ROUTED"), (300, "PLANNING"), (320, "APPROVED"), (6000, "EXECUTING"))},
    {"task": "coverage-large-late", "head": "h1", "weight": "large", "ended": 2000.0},
    {"task": "coverage-still-open", "head": "h1", "weight": "medium", "start": 300.0, "status": "open"},
    {"task": "coverage-undated", "head": "h1", "weight": "medium", "start": 400.0},
    {"task": "coverage-unclassed", "head": "h1", "weight": None, "start": 500.0, "ended": 100.0},
    {"task": "coverage-unversioned", "head": None, "start": 600.0, "ended": 100.0},
    {"task": "coverage-other", "head": "h2", "weight": "small", "start": 700.0, "ended": 100.0,
     "stray": (750, "EXECUTING")},
)
ARRIVED = {("h1", "small"): 2, ("h1", "medium"): 1, ("h1", "unclassified"): 1, ("unknown", "small"): 1,
           ("h2", "small"): 1}
LATE = {("h1", "large")}
CUTOFF = {"analysis_cutoff_ms": _cutoff_ms(), "open_at_cutoff": 1, "ended_later": 1, "ended_without_time": 1}
CLASS_CASES_NOT_BUILT = ("a missing pre-emission act with a drained queue", "a misattributed record",
                         "an incomplete inventory", "a proved empty set", "an omitted class")


def class_coverage_positive(spec) -> dict:
    """The record-only version view grouped by Core HEAD and weight class, read through the
    analysis cutoff: it covers exactly the classes whose epochs ended by the cutoff, each
    with its actual count. R8's reconciliation of every required class of act against
    independent evidence is not built in this family and is named in its result, not claimed."""
    from lib.telemetry import report

    root = Path(spec.root) / "class-coverage"
    root.mkdir()
    path = root / "record.sqlite"
    _record(path, COVERAGE_EPOCHS)
    conn = _reader(path)
    try:
        view = report.core_version(conn, cutoff_ms=_cutoff_ms())
    finally:
        conn.close()
    rows = {(head["head"], weight): row["tasks"] for head in view["heads"]
            for weight, row in head["rows"].items()}
    violations = _coverage_rejections(rows, ARRIVED, LATE)
    if view["cutoff"] != CUTOFF:
        violations.append(f"the cutoff's own account is not the fixture's: {view['cutoff']}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None,
            "rows": {f"{head}/{weight}": count for (head, weight), count in sorted(rows.items())},
            "ended_by_the_cutoff": sorted(f"{head}/{weight}" for head, weight in sorted(ARRIVED)),
            "not_exercised": list(CLASS_CASES_NOT_BUILT)}


def class_coverage_negative(spec, fault: str) -> dict:
    """`late-class`: the same coverage rule over rows that count every task row of the record,
    the late epoch included — the class it brings must be refused."""
    if fault != "late-class":
        raise ContractError(f"the class-coverage family knows no fault {fault!r}")
    from lib.telemetry import report

    root = Path(spec.root) / "class-coverage-fault"
    root.mkdir()
    path = root / "record.sqlite"
    _record(path, COVERAGE_EPOCHS)
    conn = _reader(path)
    try:
        rows = {(head["head"], weight): row["tasks"] for head in report.core_version(conn)["heads"]
                for weight, row in head["rows"].items()}
    finally:
        conn.close()
    rejected = [f"late-class: {reason}" for reason in _coverage_rejections(rows, ARRIVED, LATE)]
    if not any(reason.startswith("late-class: large under h1 ") for reason in rejected):
        raise ContractError(f"the late class is not refused: {rejected}")
    return {"rejected": rejected, "fault": fault}


FAMILIES = (
    Family("populations", ("verify_populations",), populations_positive, populations_negative,
           ("shortened-census",),
           entries=("telemetry-compare.live_set", "telemetry-compare.historical_set",
                    "telemetry-compare.snapshot_stems", "telemetry-compare.live",
                    "telemetry-compare.historical")),
    Family("common-mask", ("verify_common_mask",), common_mask_positive, common_mask_negative,
           ("overlap-kept",),
           entries=("telemetry-compare.live_set", "telemetry-compare.historical_set",
                    "telemetry-compare.sides", "telemetry-compare.live", "telemetry-compare.Paths")),
    Family("phase-weights", ("verify_phase_weights",), phase_weights_positive, phase_weights_negative,
           ("timing-beyond-tolerance", "equal-task-weight-agrees"),
           entries=("telemetry-compare.live", "telemetry-compare.agreement", "telemetry-compare.side_shares",
                    "telemetry-compare.verdict", "telemetry-compare.Paths")),
    Family("class-coverage", ("require_class_coverage",), class_coverage_positive,
           class_coverage_negative, ("late-class",),
           entries=("lib.telemetry.report.core_version",)),
)


# --- family: report comparison ---------------------------------------------------------------

# The live epochs of a report whose record differs from its transcripts beyond the tolerance on
# two phases: the phase weights' reversed world, whose numbers `BEYOND` lays out.
REPORT_STEPS = ((0, "ROUTED"), (10, "PLANNING"), (70, "APPROVED"), (100, "EXECUTING"))
REPORT_CALLS = ((-LEAD, _call("classify"), 0, False), (4, _call("plan"), 10, False),
                (66, _call("approve"), 70, False), (100 - LEAD, _call("execute"), 100, False))
# What each phase of a whole comparison carries: both shares with their exact numerator and
# denominator, both bounds, the standard error, the tolerance, both differences and the decision.
PHASE_FIELDS = ("record", "transcript", "lo", "hi", "se", "tolerance", "difference",
                "difference_at_result", "record_ms", "transcript_ms", "ok")
REPORT_FAULTS = ("pooled-population", "per-version-floor", "hidden-exclusion", "synthetic-filler",
                 "difference-hidden")
# The record each fault is read on.
FAULT_RECORDS = {"pooled-population": "pooled", "per-version-floor": "agreeing",
                 "hidden-exclusion": "unmatched", "synthetic-filler": "unmatched",
                 "difference-hidden": "differing"}
# What the report of the working record owes, by the population the comparison reads it in; a
# fixture never stands in for either population.
REPORT_POPULATIONS = {
    "live": "the live population of the working record read through the comparison command: every "
            "matched real epoch with its transcript, each exclusion counted, and the stated minimum "
            "met by real epochs alone",
    "historical": "the historical population of the working record read against the frozen transcript "
                   "snapshot and its premises: every matched real epoch, each exclusion counted, and "
                   "the stated minimum met by real epochs alone",
}
# The order's report states the role of each session of both populations, and the comparison
# command reports none: no reading of this version holds it.
REPORT_ROLE = ("the role of each session of both populations of the working record, which the "
               "comparison command reports no breakdown of")
REPORT_LIVE = (*REPORT_POPULATIONS.values(), REPORT_ROLE)


class _ReportRecord:
    """One private record holding the two populations of a report, read by the comparison
    command as it reads a real one: the imported side through its transcript snapshot and
    premises, the live side through the transcripts of its sessions. `excluded` is what the
    record holds out of each census, by reason; `differs` says its live epochs' transcripts
    place the phases otherwise than their record, beyond the tolerance."""

    def __init__(self, base: Path, live: list, imported: list, excluded: dict, differs: bool = False,
                 alter=None) -> None:
        base.mkdir()
        self.live, self.imported, self.excluded, self.differs = live, imported, excluded, differs
        self.path = base / "record.sqlite"
        _record(self.path, [*imported, *live], alter)
        self.snapshot, premises = _snapshot(base, imported)
        self.premises = base / "premises.json"
        self.premises.write_text(json.dumps(premises), encoding="utf-8")
        self.transcripts = _write_transcripts(base / "projects", live)

    def answer(self, compare) -> "tuple[int, dict]":
        """The comparison command's exit and answer on this record, five epochs asked of each
        population."""
        out = io.StringIO()
        with _record_at(self.path), _transcripts_as(self.transcripts), contextlib.redirect_stdout(out):
            code = compare.main(["--historical", "--live", "--min-tasks", "5", "--min-historical-tasks", "5",
                                 "--premises", str(self.premises),
                                 "--transcripts-snapshot", str(self.snapshot)])
        return code, json.loads(out.getvalue())


def _report_worlds(root: Path, names=None) -> dict:
    """The reports' records, by name: those `names` holds, or all five. A live epoch opens after
    the imported ones have ended and lies in a session of its own, so that the live census holds
    the imported epochs back under their own reason and the historical frame holds no live one."""
    live_five, imported_five = _plain("live", 5, "live", 1000.0), _plain("hist", 5, "imported", 50.0)
    held = {"live": {**dict.fromkeys(LIVE_REASONS, 0), "live_tasks_imported_only": 5},
            "historical": dict.fromkeys(HISTORICAL_REASONS, 0)}
    unseen_live = _plain("live", 4, "live", 1000.0) + [{"task": "live-unseen", "no_transcript": True,
                                                       "start": 5000.0}]
    unseen_imported = _plain("hist", 4, "imported", 50.0) + [
        {"task": "hist-unseen", "provenance": "imported", "no_transcript": True, "start": 250.0}]
    unseen = {"live": {**held["live"], "live_tasks_without_transcript": 1},
              "historical": {**held["historical"], "historical_tasks_without_transcript": 1}}
    judged = {"live": {**held["live"], "live_tasks_without_common_time": 1},
              "historical": unseen["historical"]}

    def judge_session(conn) -> None:
        conn.execute("UPDATE sessions SET role = 'judge' WHERE session_id = 's-live-unseen'")

    worlds = {
        "agreeing": lambda: _ReportRecord(root / "agreeing", live_five, imported_five, held),
        "differing": lambda: _ReportRecord(root / "differing", _weight_epochs(REPORT_STEPS, REPORT_CALLS),
                                           imported_five, held, differs=True),
        "unmatched": lambda: _ReportRecord(root / "unmatched", unseen_live, unseen_imported, unseen),
        "judged": lambda: _ReportRecord(root / "judged", unseen_live, unseen_imported, judged,
                                         alter=judge_session),
        "pooled": lambda: _ReportRecord(root / "pooled", _plain("live", 3, "live", 1000.0),
                                        _plain("hist", 3, "imported", 50.0),
                                        {"live": {**dict.fromkeys(LIVE_REASONS, 0),
                                                  "live_tasks_imported_only": 3},
                                         "historical": dict.fromkeys(HISTORICAL_REASONS, 0)}),
    }
    return {name: build() for name, build in worlds.items() if names is None or name in names}


def _report_rejections(world, code: int, answer: dict) -> list:
    """Why the comparison command's answer on `world`'s record is not the report that record lays
    out: both populations answered, each counted as the record holds it with every exclusion
    under its reason, a population short of five named short and compared on no phase, a whole
    comparison on every phase whether it agrees or differs, no synthesized epoch, and the exit
    of the worst population."""
    if set(answer) != {"historical", "live"}:
        return [f"the answer holds {sorted(answer)} where the report asks for both populations"]
    why, worst = [], 0
    for side, epochs, reasons, short_of in (("live", world.live, LIVE_REASONS, "live task(s)"),
                                            ("historical", world.imported, HISTORICAL_REASONS,
                                             "task(s) join the snapshot")):
        real = [spec for spec in epochs if not spec.get("no_transcript")]
        given = answer[side]
        if given.get("tasks") != len(real):
            why.append(f"the {side} population counts {given.get('tasks')} epochs where the record "
                       f"holds {len(real)}")
        counted = {reason: given.get(reason) for reason in reasons}
        if counted != world.excluded[side]:
            apart = sorted(reason for reason in reasons if counted[reason] != world.excluded[side][reason])
            why.append(f"the {side} census excludes {dict((r, counted[r]) for r in apart)} where the "
                       f"record holds {dict((r, world.excluded[side][r]) for r in apart)}")
        if len(real) < 5:
            worst = max(worst, 2)
            if given.get("error") != f"{len(real)} {short_of}, fewer than 5" or "phases" in given:
                why.append(f"a {side} population of {len(real)} real epochs is not named short and "
                           f"left uncompared: {given.get('error')}")
            continue
        if given.get("error") or "phases" not in given:
            why.append(f"a {side} population of {len(real)} real epochs is refused: "
                       f"{given.get('error')}")
            continue
        agreed = not (world.differs and side == "live")
        if given.get("ok") is not agreed:
            why.append(f"the {side} population {'agrees' if given.get('ok') else 'differs'} where the "
                       f"record lays out {'a difference' if not agreed else 'no difference'}")
        missing = sorted({field for phase in given["phases"].values() for field in PHASE_FIELDS
                          if field not in phase})
        if missing or set(given["phases"]) != set(BEYOND):
            why.append(f"the {side} comparison is not whole: phases {sorted(given['phases'])}, fields "
                       f"missing {missing}")
        worst = max(worst, 0 if given.get("ok") else 1)
    if answer["live"].get("synthesized") != 0:
        why.append(f"a synthesized epoch joins the live population: "
                   f"{answer['live'].get('synthesized')}")
    if code != worst:
        why.append(f"the exit is {code} where the worst population gives {worst}")
    return why


def _report_mode(code: int, answer: dict) -> dict:
    """An answer as the report keeps it: its exit and, per population, its count, its decision,
    its error and its exclusions."""
    return {"exit": code,
            "populations": {side: {field: given.get(field) for field in ("tasks", "ok", "error")}
                            for side, given in answer.items()},
            "synthesized": answer.get("live", {}).get("synthesized")}


def _altered_report(fault: str, code: int, answer: dict) -> "tuple[int, dict]":
    """The command's own answer with the one reading `fault` names changed where the report is
    read, as a report that pooled the two populations, laid a floor under one version, hid an
    exclusion, counted a synthesized epoch or hid a difference would give it. Everything else
    is the command's own."""
    live, historical = answer["live"], answer["historical"]
    if fault == "pooled-population":
        return code, {**answer, "live": {**live, "tasks": 6}, "historical": {**historical, "tasks": 6}}
    if fault == "per-version-floor":
        return 2, {**answer, "live": {**live, "tasks": 1, "ok": False,
                                      "error": "1 live task(s) under head h1, fewer than 5"}}
    if fault == "hidden-exclusion":
        return code, {**answer, "live": {**live, "live_tasks_without_transcript": 0}}
    if fault == "synthetic-filler":
        return 2, {**answer, "live": {**live, "tasks": 5, "synthesized": 1}}
    return 0, {**answer, "live": {**live, "ok": True}}


def report_positive(spec) -> dict:
    """The report's comparison of both populations through `telemetry-compare.py` as the
    command reads one record: five real epochs in each population on its own, spread over five
    versions, agree; a difference beyond the tolerance on two phases is reported whole, with
    the exit of a difference, while the other population still answers; four real epochs and one
    whose transcript is missing leave each population short on its own, and three beside three
    are never pooled to five; a judge session is not asked for a transcript where a session of
    no recorded role is; and no reading starts the synthetic top-up."""
    compare = load_script("telemetry-compare")
    root = Path(spec.root) / "report"
    root.mkdir()
    violations, modes = [], {}
    with mock.patch.object(compare, "load_driver", side_effect=AssertionError("a synthetic top-up started")):
        for name, world in _report_worlds(root).items():
            code, answer = world.answer(compare)
            modes[name] = _report_mode(code, answer)
            violations += [f"{name}: {reason}" for reason in _report_rejections(world, code, answer)]
            if name == "differing":
                violations += [f"{name}: {reason}" for reason in _agreement_rejections(answer["live"], BEYOND)]
    # The order's report states the role of each session of both populations and the command
    # reports none: the reading judges nothing of them, says so, and the family owes them.
    modes["role_breakdown"] = "the command reports no breakdown of either population by role"
    return {"ok": not violations, "diagnostic": violations[0] if violations else None, **modes}


def report_negative(spec, fault: str) -> dict:
    """Each fault is the command's own answer on a record the reading has first accepted, with the
    one reading the fault names changed where the report is read. `pooled-population`: each
    population counts the six epochs of a record holding three live and three imported ones.
    `per-version-floor`: five epochs over five versions are refused for the one under the first.
    `hidden-exclusion`: an epoch without a transcript is not counted as excluded.
    `synthetic-filler`: a synthesized epoch brings four real epochs up to five.
    `difference-hidden`: a population that differs on two phases is reported as agreeing."""
    if fault not in REPORT_FAULTS:
        raise ContractError(f"the report family knows no fault {fault!r}")
    compare = load_script("telemetry-compare")
    root = Path(spec.root) / f"report-fault-{fault}"
    root.mkdir()
    world = _report_worlds(root, (FAULT_RECORDS[fault],))[FAULT_RECORDS[fault]]
    code, answer = world.answer(compare)
    accepted = _report_rejections(world, code, answer)
    if accepted:
        raise ContractError(f"{fault}: the control's own record is not read as laid out: {accepted[0]}")
    code, answer = _altered_report(fault, code, answer)
    return {"rejected": [f"{fault}: {reason}" for reason in _report_rejections(world, code, answer)],
            "fault": fault, "answered": _report_mode(code, answer)}


REPORT_FAMILY = Family("report-comparison", ("report",), report_positive, report_negative, REPORT_FAULTS,
                       live=REPORT_LIVE,
                       entries=("telemetry-compare.main", "telemetry-compare.live",
                                "telemetry-compare.historical"))
