"""Population, mask and class-coverage contract families for the r49h acceptance run.

Each family builds a private record in the product's own schema — a task epoch is opened by a
task event whose id is the epoch, its command events carry that epoch, as the recorder writes
them — and calls the product's own command path on it: the censuses and the sides of
`telemetry-compare.py`, the version view of `agent-report.py core-version`. The expected
results come from the order's text and are computed here, never read from the code judged.

`populations` — one census per R6 population: every exclusion is counted under its own
reason, every eligible epoch is used, each epoch the record opened stands in the census, and
each population needs five distinct epochs on its own. Four live epochs beside six historical
ones still leave the live side short: the two are never pooled. `common-mask` — one common
time mask: of two epochs' windows in one session each keeps only the span the other does not
cover ([0, 100) and [80, 140) leave 80 and 40), an excluded competitor still removes its
span, an epoch left with no time leaves the census, windows that only touch remove nothing,
and two sessions do not mask each other. `class-coverage` — the version view covers exactly
the weight classes whose epochs ended by the analysis cutoff, with their actual counts; an
epoch that ends later widens nothing at the cutoff. Its result names what it does not
exercise: R8's reconciliation of every required class of act against independent evidence.

A family whose positive mode names a product deviation is `rejected`: the check is kept as the
order states it, and the deviation is reported, never relaxed to make the run pass.

The fixtures are private, under the run's disposable root. The live side is the one place the
command reads outside the record: it looks for transcripts where the harness keeps them, so
the family hands it the private fixture files instead. No approval receipt is ever created.
Stdlib and `lib.telemetry` only.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance
from lib.telemetry.acceptance import ContractError, Family, load_script

ORIGIN = "fixture:origin"
ZERO = datetime(2026, 12, 1, tzinfo=timezone.utc)
CUTOFF_S = 1000.0
LATE_S = 5000.0
WEIGHTS = ("small", "medium", "large")
PARTIAL = "partial_session_before_first_live_event"
STEP_VERBS = {"ROUTED": "classify", "PLANNING": "plan", "APPROVED": "approve"}
LIVE_REASONS = ("live_tasks_synthetic", "live_tasks_imported_only", "live_tasks_mixed_provenance",
                "live_tasks_without_transcript", "live_tasks_partially_recorded", "live_tasks_open",
                "live_tasks_spool_uncommitted")
HISTORICAL_REASONS = ("historical_tasks_without_transcript", "historical_tasks_transcript_not_imported",
                      "historical_tasks_partially_recorded", "historical_tasks_mixed_source",
                      "historical_tasks_unresolved_provenance", "historical_tasks_spool_uncommitted")


def _at(seconds: float) -> str:
    return (ZERO + timedelta(seconds=seconds)).isoformat()


def _cutoff_ms() -> int:
    return int(ZERO.timestamp() * 1000 + CUTOFF_S * 1000)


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


def _open_epoch(conn, spec: dict) -> tuple:
    """Open one task epoch in the product's schema and return its full key. Its command events
    stand 100, 200 and 300 seconds after the opening, each in the node its transcript call
    names later; `step_provenance` makes them reconstructed rows, `live_row` adds one live row
    to a reconstructed session, `unresolved_row` one of an unnamed source, `unreplayed` a spool
    input the record has not replayed, `child` binds a second session that holds no row,
    `partial` records a partial-recording loss."""
    task = spec["task"]
    session = spec.get("session", f"s-{task}")
    provenance = spec.get("provenance", "live")
    epoch = f"epoch:{task}"
    start = spec.get("start", 0.0)
    key = (ORIGIN, task, epoch)
    conn.execute("INSERT OR IGNORE INTO sessions (session_id, core_head, started_at) VALUES (?, ?, ?)",
                 (session, spec.get("head", "h1"), _at(start)))
    _put(conn, "events", {"event_id": epoch, "session_id": session, "kind": "task", "source_key": "test:task",
                          "provenance": provenance, "time": _at(start),
                          "fields": json.dumps({"action": "open", "task_id": task, "task_epoch": epoch})})
    _put(conn, "tasks", {"origin": ORIGIN, "task_id": task, "epoch": epoch, "opened_at": _at(start),
                         "weight_class": spec.get("weight", "small"), "synthetic": int(spec.get("synthetic", False)),
                         "status": spec.get("status", "resolved")})
    steps = spec.get("steps", ((start + 100, "ROUTED"), (start + 200, "PLANNING"), (start + 300, "APPROVED")))
    for second, node in steps:
        _put(conn, "events", {"event_id": f"{epoch}:{second}", "session_id": session, "kind": "command",
                              "source_key": "test:command", "provenance": spec.get("step_provenance", provenance),
                              "time": _at(second), "fields": json.dumps({"node_after": node, "task_epoch": epoch})})
    if spec.get("live_row"):
        _put(conn, "events", {"event_id": f"{epoch}:live", "session_id": session, "kind": "command",
                              "source_key": "test:command", "provenance": "live", "time": _at(start + 4),
                              "fields": json.dumps({"node_after": "EXECUTING", "task_epoch": epoch})})
    if spec.get("unresolved_row"):
        _put(conn, "events", {"event_id": f"{epoch}:unresolved", "session_id": session, "kind": "command",
                              "source_key": "test:command", "provenance": "fixture:unresolved",
                              "time": _at(start + 5),
                              "fields": json.dumps({"node_after": "EXECUTING", "task_epoch": epoch})})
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
    return key


def _record(path: Path, epochs: list) -> None:
    from lib.telemetry import store

    conn = store.open_scratch(path)
    try:
        for spec in epochs:
            _open_epoch(conn, spec)
        conn.commit()
    finally:
        conn.close()


def _session_of(spec: dict) -> str:
    return spec.get("session", f"s-{spec['task']}")


def _sessions_of(spec: dict) -> list:
    """The epoch's opening session and the child session `child` binds to it."""
    return [_session_of(spec)] + ([f"{_session_of(spec)}-child"] if spec.get("child") else [])


def _lines(spec: dict, session: str) -> list:
    """The transcript lines of `session` as the harness writes them: one agentctl Bash call
    per step, its verb the one that leaves the session in the step's node, its result one
    second after the call. A bound child session holds no call."""
    if session != _session_of(spec):
        return []
    lines = []
    for index, (second, node) in enumerate(spec.get("steps", ()) or _steps(spec)):
        call = f"call-{spec['task']}-{index}"
        lines.append({"timestamp": _at(second), "message": {"content": [
            {"type": "tool_use", "id": call, "name": "Bash",
             "input": {"command": f"python3 /fixture/agentctl-cli.py {STEP_VERBS[node]} --title t"}}]}})
        lines.append({"timestamp": _at(second + 1), "message": {"content": [
            {"type": "tool_result", "tool_use_id": call, "content": "ok"}]}})
    return lines


def _steps(spec: dict) -> tuple:
    start = spec.get("start", 0.0)
    return spec.get("steps", ((start + 100, "ROUTED"), (start + 200, "PLANNING"), (start + 300, "APPROVED")))


def _transcript(path: Path, lines: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _live_transcripts(root: Path, epochs: list) -> dict:
    """stem -> private transcript path for every session that has a transcript. Two epochs of
    one session share its file and their calls stand in time order."""
    lines = {}
    for spec in epochs:
        if not spec.get("no_transcript"):
            lines.setdefault(_session_of(spec), []).extend(_lines(spec, _session_of(spec)))
    out = {}
    for session, own in lines.items():
        path = root / "transcripts" / f"{session}.jsonl"
        _transcript(path, sorted(own, key=lambda line: line["timestamp"]))
        out[path.stem] = path
    return out


@contextlib.contextmanager
def _record_at(path: Path, transcripts: dict):
    """The product's record-only commands read `path` as the record and find `transcripts` where
    they otherwise look for the harness's own transcript files."""
    saved = os.environ.get("AGENTCTL_TELEMETRY_DB")
    os.environ["AGENTCTL_TELEMETRY_DB"] = str(path)
    try:
        with mock.patch.object(load_script("telemetry-compare"), "local_transcripts", lambda: transcripts):
            yield
    finally:
        if saved is None:
            os.environ.pop("AGENTCTL_TELEMETRY_DB", None)
        else:
            os.environ["AGENTCTL_TELEMETRY_DB"] = saved


def _snapshot(root: Path, epochs: list) -> tuple:
    """A private transcript snapshot holding one member per session of `epochs`, with that
    session's transcript, except the sessions marked `no_transcript`; and the premises that
    pin the snapshot and the cutoff."""
    from lib.telemetry import profile_check

    path = root / "snapshot.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for spec in epochs:
            if spec.get("no_transcript"):
                continue
            for session in _sessions_of(spec):
                data = "".join(json.dumps(line) + "\n" for line in _lines(spec, session)).encode("utf-8")
                info = tarfile.TarInfo(f"projects/{session}.jsonl")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    premises = {"analysis_cutoff": _at(CUTOFF_S), "transcript_snapshot_sha256": profile_check.sha256_of(path)}
    return path, premises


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


# --- family: populations ---------------------------------------------------------------------

def _plain(prefix: str, count: int, provenance: str, step: float = 400.0) -> list:
    """`count` eligible epochs in sessions of their own, opened `step` seconds apart."""
    return [{"task": f"{prefix}-{index}", "provenance": provenance, "head": f"h{index + 1}",
             "weight": WEIGHTS[index % 3], "start": step * index} for index in range(count)]


def _live_epochs() -> tuple:
    """Six eligible live epochs and one epoch for each exclusion of the live census."""
    excluded = [{"task": "live-synthetic", "synthetic": True},
                {"task": "live-imported", "provenance": "imported"},
                {"task": "live-mixed", "step_provenance": "imported"},
                {"task": "live-no-transcript", "no_transcript": True},
                {"task": "live-partial", "partial": True},
                {"task": "live-open", "status": "open"},
                {"task": "live-unreplayed", "unreplayed": True}]
    return _plain("live", 6, "live"), excluded


def _historical_epochs() -> tuple:
    """Five eligible reconstructed epochs and six the census must leave out: a session whose
    transcript is not in the snapshot, a contour the record never imported, a partly recorded
    session, an epoch with a reconstructed and a live row in one session (mixed source), a
    session holding a row of an unnamed source, and an epoch whose recorded input the record
    has not replayed."""
    excluded = [{"task": "hist-no-transcript", "provenance": "imported", "no_transcript": True},
                {"task": "hist-unrecorded", "provenance": "imported", "child": True},
                {"task": "hist-partial", "provenance": "imported", "partial": True},
                {"task": "hist-mixed", "provenance": "imported", "live_row": True},
                {"task": "hist-unresolved", "provenance": "imported", "unresolved_row": True},
                {"task": "hist-unreplayed", "provenance": "imported", "unreplayed": True}]
    return _plain("hist", 5, "imported", 50.0), excluded


HISTORICAL_OUTSIDE = ({"task": "hist-late", "provenance": "imported", "start": LATE_S},
                      {"task": "hist-synthetic", "provenance": "imported", "synthetic": True})
NOT_EXERCISED = ("a transcript that matches no session",)


def populations_positive(spec) -> dict:
    """Both censuses of R6 through `telemetry-compare.py`: every eligible epoch chosen, every
    exclusion counted under its own reason, each epoch opened inside the frame standing in its
    census, and five needed in each population on its own. The two exclusions in `NOT_EXERCISED`
    have no fixture here and are named, not claimed."""
    root = Path(spec.root) / "populations"
    root.mkdir()
    with _spool_at(root / "spool"):
        return _populations(root)


def _populations(root: Path) -> dict:
    compare = load_script("telemetry-compare")
    modes, violations = {}, []

    plain, excluded = _live_epochs()
    path = root / "live.sqlite"
    _record(path, plain + excluded)
    conn = sqlite3.connect(str(path))
    try:
        chosen, counts = compare.live_set(conn, _live_transcripts(root, plain + excluded))
        gaps = _census_gaps(conn, chosen, counts)
    finally:
        conn.close()
    chosen_ids = sorted(key[0][1] for key in chosen)
    modes["live_census"] = {"chosen": chosen_ids, "excluded": counts, "gap": gaps[0] if gaps else None}
    if chosen_ids != sorted(item["task"] for item in plain):
        violations.append(f"the live census does not use every eligible epoch: {chosen_ids}")
    if {name: counts.get(name, 0) for name in LIVE_REASONS} != dict.fromkeys(LIVE_REASONS, 1):
        violations.append(f"the live census does not count each exclusion under its own reason: {counts}")
    if gaps:
        violations.append(f"the live census is not one census of its frame: {gaps[0]}")

    plain, excluded = _historical_epochs()
    outside = [dict(item, start=400.0 * index + 2400.0) for index, item in enumerate(HISTORICAL_OUTSIDE)]
    path = root / "historical.sqlite"
    _record(path, plain + excluded + outside)
    snapshot, _ = _snapshot(root, plain + excluded + outside)
    conn = sqlite3.connect(str(path))
    try:
        chosen, counts = compare.historical_set(conn, _cutoff_ms(), compare.snapshot_stems(snapshot))
        gaps = _census_gaps(conn, chosen, counts, outside=len(outside))
    finally:
        conn.close()
    chosen_ids = sorted(key[0][1] for key in chosen)
    modes["historical_census"] = {"chosen": chosen_ids, "excluded": counts,
                                  "outside": sorted(item["task"] for item in outside)}
    eligible = sorted(item["task"] for item in plain)
    if sorted(set(chosen_ids) - set(eligible)) != []:
        violations.append(f"the historical census holds as eligible an epoch of mixed source, with "
                          f"reconstructed and live rows in one session: {sorted(set(chosen_ids) - set(eligible))}")
    if sorted(set(eligible) - set(chosen_ids)):
        violations.append(f"the historical census leaves out eligible epochs: {sorted(set(eligible) - set(chosen_ids))}")
    if {name: counts.get(name, 0) for name in HISTORICAL_REASONS} != dict.fromkeys(HISTORICAL_REASONS, 1):
        violations.append(f"the historical census does not count each exclusion under its own reason: {counts}")
    if gaps:
        violations.append(f"the historical census is not one census of its frame: {gaps[0]}")

    modes["minimum"] = {}
    for label, live_count, historical_count in (("live_short", 4, 6), ("historical_short", 6, 4)):
        side = root / label
        side.mkdir()
        live_epochs = _plain(f"{label}-live", live_count, "live")
        historical_epochs = _plain(f"{label}-hist", historical_count, "imported", 50.0)
        path = side / "record.sqlite"
        _record(path, live_epochs + historical_epochs)
        with _record_at(path, _live_transcripts(side, live_epochs + historical_epochs)):
            live_status, live_payload = compare.live(5, False, 0)
        snapshot, premises = _snapshot(side, live_epochs + historical_epochs)
        conn = sqlite3.connect(str(path))
        try:
            historical_status, historical_payload = compare.historical(conn, premises, snapshot, 5)
        finally:
            conn.close()
        modes["minimum"][label] = {"live": live_payload["tasks"], "live_exit": live_status,
                                   "live_error": live_payload.get("error"),
                                   "historical": historical_payload["tasks"],
                                   "historical_exit": historical_status,
                                   "historical_error": historical_payload.get("error")}
        for side_name, count, other_count, status, payload in (
                ("live", live_count, historical_count, live_status, live_payload),
                ("historical", historical_count, live_count, historical_status, historical_payload)):
            if count < 5 and not (status == compare.EXIT_DIFFER and payload["tasks"] == count
                                  and "fewer than 5" in (payload.get("error") or "")):
                violations.append(f"{label}: {payload['tasks']} {side_name} epochs beside {other_count} "
                                  f"{('historical' if side_name == 'live' else 'live')} ones did not leave the "
                                  f"{side_name} side short by its own count (exit {status}, {payload.get('error')})")
            if count >= 5 and status != compare.EXIT_OK:
                violations.append(f"{label}: {payload['tasks']} {side_name} epochs meet the minimum on their own "
                                  f"yet the {side_name} side does not pass (exit {status}, {payload.get('error')})")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None,
            "not_exercised": list(NOT_EXERCISED), **modes}


def populations_negative(spec, fault: str) -> dict:
    """`shortened-census`: the same census over a record whose task row of one eligible epoch is
    gone while its opening event stays. Five epochs remain and meet the minimum; the census
    must still be refused for the epoch it does not stand."""
    if fault != "shortened-census":
        raise ContractError(f"the populations family knows no fault {fault!r}")
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "populations-fault"
    root.mkdir()
    plain, excluded = _live_epochs()
    path = root / "record.sqlite"
    with _spool_at(root / "spool"):
        _record(path, plain + excluded)
        conn = sqlite3.connect(str(path))
        try:
            conn.execute("DELETE FROM tasks WHERE task_id = ?", (plain[0]["task"],))
            conn.commit()
            chosen, counts = compare.live_set(conn, _live_transcripts(root, plain + excluded))
            gaps = _census_gaps(conn, chosen, counts)
        finally:
            conn.close()
    return {"rejected": [f"shortened-census: {gap}" for gap in gaps], "fault": fault}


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


def _mask_epochs() -> list:
    """Epochs of the mask fixture, each window closed by its last command event."""
    def span(task, start, end, **extra):
        return dict({"task": task, "start": float(start), "steps": ((start, "ROUTED"), (end, "APPROVED"))},
                     **extra)

    return [span("mask-a", 0, 100, session="s-overlap"), span("mask-b", 80, 140, session="s-overlap"),
            span("mask-touch-a", 200, 300, session="s-touch"), span("mask-touch-b", 300, 320, session="s-touch"),
            span("mask-outer", 400, 500, session="s-contained"), span("mask-inner", 420, 440, session="s-contained"),
            span("mask-triple-a", 600, 700, session="s-triple"), span("mask-triple-b", 680, 740, session="s-triple"),
            span("mask-triple-c", 690, 710, session="s-triple"),
            span("mask-kept", 800, 900, session="s-excluded"),
            span("mask-excluded", 880, 940, session="s-excluded", synthetic=True)]


MASKED_MS = {"mask-a": 80000.0, "mask-b": 40000.0, "mask-touch-a": 100000.0, "mask-touch-b": 20000.0,
             "mask-outer": 80000.0, "mask-inner": 0.0, "mask-triple-a": 80000.0, "mask-triple-b": 30000.0,
             "mask-triple-c": 0.0, "mask-kept": 80000.0, "mask-excluded": 40000.0}


def _mask_windows(conn, compare) -> dict:
    """Every epoch's window per session through the command's own readers, before any selection."""
    from lib.telemetry import report

    windows = {}
    for origin, task_id, epoch, *_ in compare._task_rows(conn):
        rows = report.task_event_rows(conn, (origin, task_id, epoch))
        for session, window in compare._windows(rows, ("live",)).items():
            windows[((origin, task_id, epoch), session)] = window
    return windows


def _mask_rejections(windows: dict, counted: dict) -> list:
    """Why per-epoch time does not follow the common time mask: `counted` maps (epoch, session)
    to the time the product gave it. A span another epoch covers is kept, or an epoch the mask
    leaves no time stays in the census."""
    rejections = []
    for name, expected in sorted(masked_widths(windows).items()):
        width = windows[name][1] - windows[name][0]
        if expected <= 0 and name in counted:
            rejections.append(f"{name[0][1]} keeps no time under the mask yet stays in the census")
        elif name in counted and abs(counted[name] - expected) > 0.5:
            rejections.append(f"{name[0][1]} is given {counted[name]:.0f} ms where the mask leaves {expected:.0f} ms "
                              f"of its {width:.0f} ms")
    return rejections


def common_mask_positive(spec) -> dict:
    """The record side of `telemetry-compare.py` under the common time mask: the overlap of two
    epochs' windows in one session is dropped from both, an excluded competitor still removes
    its span, a zero-time epoch leaves the census, touching windows and separate sessions
    remove nothing."""
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "common-mask"
    root.mkdir()
    epochs = _mask_epochs()
    path = root / "record.sqlite"
    _record(path, epochs)
    conn = sqlite3.connect(str(path))
    try:
        windows = _mask_windows(conn, compare)
        chosen, counts = compare.live_set(conn, _live_transcripts(root, epochs))
        counted = {(key, session): sum(compare.record_phase_ms(conn, session, window).values())
                   for key, session_windows in chosen for session, window in session_windows.items()}
    finally:
        conn.close()
    masked = {name[0][1]: value for name, value in masked_widths(windows).items()}
    violations = _mask_rejections(windows, counted)
    if masked != MASKED_MS:
        violations.insert(0, f"the mask computed here does not give the order's cases: {masked}")
    return {"ok": not violations, "diagnostic": violations[0] if violations else None,
            "given_ms": {key[0][1]: value for key, value in sorted(counted.items())}, "masked_ms": masked,
            "census": sorted(key[1] for key, _ in chosen), "excluded": counts}


def common_mask_negative(spec, fault: str) -> dict:
    """`overlap-kept`: the same width contract over sides that kept, in each epoch, the span the
    mask removes — the kept span must be refused."""
    if fault != "overlap-kept":
        raise ContractError(f"the common-mask family knows no fault {fault!r}")
    compare = load_script("telemetry-compare")

    root = Path(spec.root) / "common-mask-fault"
    root.mkdir()
    epochs = _mask_epochs()
    path = root / "record.sqlite"
    _record(path, epochs)
    conn = sqlite3.connect(str(path))
    try:
        windows = _mask_windows(conn, compare)
        chosen, _ = compare.live_set(conn, _live_transcripts(root, epochs))
        kept = {}
        for key, session_windows in chosen:
            for session, window in session_windows.items():
                others = [other for name, other in windows.items() if name[1] == session and name != (key, session)]
                kept[(key, session)] = sum(compare.record_phase_ms(conn, session, window).values()) \
                    + (window[1] - window[0]) - mask_width(window, others)
    finally:
        conn.close()
    return {"rejected": [f"overlap-kept: {reason}" for reason in _mask_rejections(windows, kept)], "fault": fault}


# --- family: class coverage -----------------------------------------------------------------

def _coverage_rejections(rows: dict, arrived: dict, late: set) -> list:
    """Why the version view is not the coverage at the cutoff: `rows` maps (head, weight class)
    to its task count. A class must stand covered by an epoch that ended by the cutoff, with
    that epoch counted; a class whose only epoch ended later must not stand covered."""
    rejections = []
    for pair in sorted(set(rows) | set(arrived)):
        if pair in late and pair not in arrived and rows.get(pair):
            rejections.append(f"{pair[1]} under {pair[0]} stands covered only by an epoch that ended after the cutoff")
        elif pair in arrived and rows.get(pair) != arrived[pair]:
            rejections.append(f"{pair[1]} under {pair[0]} counts {rows.get(pair) or 0} epochs "
                              f"where {arrived[pair]} ended by the cutoff")
    return rejections


COVERAGE_EPOCHS = ({"task": "coverage-small", "head": "h1", "weight": "small"},
                   {"task": "coverage-medium", "head": "h1", "weight": "medium", "start": 100.0},
                   {"task": "coverage-large-late", "head": "h1", "weight": "large", "start": LATE_S})
ARRIVED, LATE = {("h1", "small"): 1, ("h1", "medium"): 1}, {("h1", "large")}
CLASS_CASES_NOT_BUILT = ("a missing pre-emission act with a drained queue", "a misattributed record",
                         "an incomplete inventory", "a proved empty set", "an omitted class")


def class_coverage_positive(spec) -> dict:
    """The record-only version view grouped by Core HEAD and weight class, read through the
    analysis cutoff: it covers exactly the classes whose epochs ended by the cutoff, each with
    its actual count. R8's reconciliation of every required class of act against independent
    evidence is not built in this family and is named in its result, not claimed."""
    from lib.telemetry import report

    root = Path(spec.root) / "class-coverage"
    root.mkdir()
    path = root / "record.sqlite"
    _record(path, COVERAGE_EPOCHS + ({"task": "coverage-other", "head": "h2", "weight": "small", "start": 200.0},))
    conn = sqlite3.connect(str(path))
    try:
        view = report.core_version(conn)
    finally:
        conn.close()
    rows = {(head["head"], weight): row["tasks"] for head in view["heads"]
            for weight, row in head["rows"].items()}
    arrived = {**ARRIVED, ("h2", "small"): 1}
    violations = _coverage_rejections(rows, arrived, LATE)
    return {"ok": not violations, "diagnostic": violations[0] if violations else None,
            "rows": {f"{head}/{weight}": count for (head, weight), count in sorted(rows.items())},
            "ended_by_the_cutoff": sorted(f"{head}/{weight}" for head, weight in sorted(arrived)),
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
    conn = sqlite3.connect(str(path))
    try:
        rows = {}
        for task in report.tasks(conn):
            pair = (report._head(conn, task["task"]), task["weight_class"])
            rows[pair] = rows.get(pair, 0) + 1
    finally:
        conn.close()
    return {"rejected": [f"late-class: {reason}" for reason in _coverage_rejections(rows, ARRIVED, LATE)],
            "fault": fault}


FAMILIES = (
    Family("populations", ("verify_populations",), populations_positive, populations_negative,
           ("shortened-census",),
           entries=("telemetry-compare.live_set", "telemetry-compare.historical_set",
                    "telemetry-compare.snapshot_stems", "telemetry-compare.live",
                    "telemetry-compare.historical")),
    Family("common-mask", ("verify_common_mask",), common_mask_positive, common_mask_negative,
           ("overlap-kept",),
           entries=("telemetry-compare.live_set", "telemetry-compare.record_phase_ms",
                    "telemetry-compare._task_rows", "telemetry-compare._windows",
                    "lib.telemetry.report.task_event_rows")),
    Family("class-coverage", ("require_class_coverage",), class_coverage_positive,
           class_coverage_negative, ("late-class",),
           entries=("lib.telemetry.report.core_version", "lib.telemetry.report.tasks",
                    "lib.telemetry.report._head")),
)
