"""Token accounting: the collector that files every transcript's per-message usage, context
births, compactions and judge-ledger usage into the record, the standing surface per Core HEAD,
and the checks behind `telemetry.py check-tokens`.

The collector reads each transcript (a session's own and its Agent-tool subagents') and the judge
ledger from its own offset per (file, generation, consumer `tokens`), up to the last complete
line, and commits each batch's rows with that offset in one transaction
(store.insert_rows_with_offset). A message id is one token row in the whole record; its winning
line ranks by timestamp, then original before copy (a copy being a line whose sessionId is not its
file's session), then the earlier session start, transcript path and byte offset. The row goes to
the task epoch open in its session at its timestamp, or to no task (gap `no_open_epoch`).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from lib import config_root, host_llm, judge_ledger
from lib.telemetry import phases, snapshot, store, sync
from lib.telemetry.importer import _first_line, _resume_point

CONSUMER = "tokens"
BATCH_LINES = 1000
BATCH_DEADLINE_S = 5.0
UNKNOWN_RANK = 1 << 62
USAGE_COLUMNS = (("input_tokens", "input_tokens"), ("cache_creation_input_tokens", "cache_write_tokens"),
                 ("cache_read_input_tokens", "cache_read_tokens"), ("output_tokens", "output_tokens"))
TOKEN_COLUMNS = tuple(column for _, column in USAGE_COLUMNS)
LINT_PROSE_LENGTH = Path(__file__).resolve().parents[2] / "lint-prose-length.py"
HOOK_SCAN_LINES = 200


# --- what the collector reads ---------------------------------------------------------------

def _owning_session(path: Path) -> tuple:
    """(owning session, is an Agent-tool subagent) of a transcript path: a `subagents/` child
    belongs to its grandparent session, every other transcript to its stem."""
    subagent = path.parent.name == "subagents"
    return (path.parent.parent.name if subagent else path.stem), subagent


def transcripts(sessions=None) -> "list[tuple[Path, str, bool]]":
    """(path, owning session, is an Agent-tool subagent) of every transcript, or of `sessions`'."""
    found = []
    frozen = snapshot.active()
    if frozen is not None:
        for path in frozen.live_paths(snapshot.TRANSCRIPT):
            session, subagent = _owning_session(path)
            if sessions is None or session in sessions:
                found.append((path, session, subagent))
        return found
    for root in config_root.projects_roots():
        for stem in ("*",) if sessions is None else sessions:
            own = [(p, *_owning_session(p)) for p in sorted(root.glob(f"*/{stem}.jsonl"))]
            subs = [(p, *_owning_session(p)) for p in sorted(root.glob(f"*/{stem}/subagents/*.jsonl"))]
            found.extend(own + subs)
    return found


def _parse(raw: bytes):
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _content_id(origin: str, kind: str, session: str, line_sha: str) -> str:
    """Identity-table row 8: UUIDv5 in the origin namespace over the kind, session and line content."""
    return str(uuid.uuid5(uuid.UUID(origin), f"{kind}\0{session}\0{line_sha}"))


def _iso(ms: "int | None") -> "str | None":
    return None if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def _usage(obj: dict):
    """(message id, model, token counts) of a line carrying usage, else None."""
    message = obj.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
        return None
    message_id = message.get("id")
    if not isinstance(message_id, str) or not message_id:
        return None
    usage = message["usage"]
    counts = {column: int(usage.get(key) or 0) for key, column in USAGE_COLUMNS}
    return message_id, message.get("model"), counts


def context_size(counts: dict) -> int:
    return counts["input_tokens"] + counts["cache_write_tokens"] + counts["cache_read_tokens"]


def _is_compaction(obj: dict) -> bool:
    return obj.get("type") == "system" and obj.get("subtype") == "compact_boundary"


def _line_rank(obj: dict, session: str, start_ms: int, source: str, start: int) -> tuple:
    ts_ms = phases._ms(obj.get("timestamp"))
    return (UNKNOWN_RANK if ts_ms is None else ts_ms, 0 if obj.get("sessionId") == session else 1,
            start_ms, source, start)


# --- attribution ----------------------------------------------------------------------------

class _Attribution:
    """Role, phase and task epoch of a session's messages, read once per session from the record."""

    def __init__(self, conn):
        self.conn = conn
        self._opens, self._rows, self._points, self._child, self._binds = {}, {}, {}, {}, {}

    def _session_row(self, session: str):
        if session not in self._rows:
            self._rows[session] = self.conn.execute(
                "SELECT parent_session, role, task_origin, task_id, task_epoch FROM sessions WHERE session_id = ?",
                (session,)).fetchone()
        return self._rows[session]

    def opens(self, session: str) -> list:
        if session not in self._opens:
            # An opening whose time the record does not hold places nothing.
            self._opens[session] = sorted((sync.micros(t), e) for t, e in sync._task_opens(self.conn, session)
                                          if t is not None)
        return self._opens[session]

    def binds(self, session: str) -> list:
        """[(microsecond, epoch, valid)] of the events by which `session` bound itself to a task, by
        time: each task it opened, which is always valid, and each epoch it named as its explicit
        continuation, valid by the rule the sync binds by (sync._valid_continuations): it names the
        task of that epoch and came at or after the epoch's opening and before its end. A continuation
        dated before the opening or after the end binds the session to that epoch at no moment. An act
        whose time the record does not hold places nothing. The times are kept to the microsecond the
        record holds for them (sync.micros): cut to whole milliseconds, an opening or an end a
        microsecond inside a millisecond would take or give every message of that millisecond."""
        if session not in self._binds:
            points = [(moment, epoch, True) for moment, epoch in self.opens(session)]
            valid = set(sync._valid_continuations(self.conn, session))
            for moment, epoch, _ in sync._continuations(self.conn, session):
                at, row = sync.parse_time(moment), self.conn.execute(
                    "SELECT task_id FROM tasks WHERE epoch = ?", (epoch,)).fetchone()
                if at is not None and row is not None:
                    points.append((sync.micros(at), epoch, (at, epoch) in valid))
            self._binds[session] = sorted(points)
        return self._binds[session]

    def _attached(self, session: str, ts_ms: "int | None"):
        """(epoch, valid, end in microseconds or None) of the latest act by which `session` bound
        itself to a task at or before `ts_ms`; (None, False, None) when it had bound itself to none by
        then."""
        before = [(us, epoch, valid) for us, epoch, valid in self.binds(session)
                  if ts_ms is not None and us <= ts_ms * 1000]
        if not before:
            return None, False, None
        epoch, valid = before[-1][1:]
        row = self.conn.execute("SELECT ended_at FROM tasks WHERE epoch = ?", (epoch,)).fetchone()
        ended = sync.parse_time(row[0]) if row else None
        return epoch, valid and row is not None, sync.micros(ended)

    def epoch_at(self, session: str, ts_ms: "int | None"):
        """(origin, task_id, epoch) of the task `session` was bound to at `ts_ms`, else None. A session
        that bound itself to a task by its own acts (lib/telemetry/sync.py) is bound to the task of
        the latest of them at or before the moment while that binding held: the continuation of
        another open epoch moves it there, and the end of the bound epoch ends it, so a message
        after the end is no work of the task. A continuation that names another task binds the
        session to nothing. A session that bound itself by no act of its own keeps its own task key
        at every moment (a child's contour task, an imported session's history task)."""
        if not self.binds(session):
            row = self._session_row(session)
            return (row[2], row[3], row[4]) if row and row[3] is not None else None
        epoch, valid, ended = self._attached(session, ts_ms)
        if epoch is None or not valid or (ended is not None and ts_ms * 1000 > ended):
            return None
        row = self.conn.execute("SELECT origin, task_id, epoch FROM tasks WHERE epoch = ?", (epoch,)).fetchone()
        return tuple(row) if row else None

    def stale(self, session: str, ts_ms: "int | None") -> bool:
        """Whether `session` bound itself to a task whose binding no longer held at `ts_ms`: the epoch
        had ended, or the continuation bound it to nothing."""
        epoch, valid, ended = self._attached(session, ts_ms)
        return epoch is not None and (not valid or (ended is not None and ts_ms * 1000 > ended))

    def is_child(self, session: str) -> bool:
        if session not in self._child:
            row = self._session_row(session)
            self._child[session] = bool(row and row[0]) or self.conn.execute(
                "SELECT 1 FROM events WHERE kind = 'spawn' AND child_session_id = ? LIMIT 1", (session,)).fetchone() is not None
        return self._child[session]

    def role(self, session: str, subagent: bool) -> str:
        if subagent:
            return "agent-tool"
        row = self._session_row(session)
        if row and row[1]:
            return row[1]
        return "spawned-child" if self.is_child(session) else "root"

    def phase_at(self, session: str, ts_ms: "int | None") -> str:
        if session not in self._points:
            points, landing = phases.session_points(self.conn, session)
            self._points[session] = (phases.phase_intervals(points), landing)
        intervals, landing = self._points[session]
        if ts_ms is None:
            return phases.OTHER
        if phases._in(landing, ts_ms):
            return phases.LANDING
        for start, end, phase in intervals:
            if start <= ts_ms and (end is None or ts_ms < end):
                return phase
        return phases.OTHER


def _task_columns(key) -> dict:
    key = key or (None, None, None)
    return {"task_origin": key[0], "task_id": key[1], "task_epoch": key[2]}


# --- reading one source incrementally ------------------------------------------------------

def _stored(conn, source: str, generation: str):
    return conn.execute(
        "SELECT byte_offset, last_start, last_sha256, carry FROM import_offsets "
        "WHERE source = ? AND generation = ? AND consumer = ?", (source, generation, CONSUMER)).fetchone()


def _read_source(run, path: Path, handler) -> None:
    """Read `path` from the tokens offset in batches of complete lines, each committed with its
    offset; stop at the first batch not committed, leaving the offset where it was."""
    source = str(path)
    try:
        handle = snapshot.open_source(path)
    except FileNotFoundError:
        return
    except OSError:
        run.counts["failed"] += 1
        return
    with handle:
        first = _first_line(handle)
        if first is None:
            return
        generation = _sha(first)
        size = os.fstat(handle.fileno()).st_size
        stored = _stored(run.conn, source, generation)
        offset, reread, _ = _resume_point(handle, stored[:3] if stored else None, size)
        carry = json.loads(stored[3]) if stored and stored[3] and not reread else {}
        handle.seek(offset)
        run.counts["files"] += 1
        while True:
            position, lines = offset, []
            while len(lines) < BATCH_LINES:
                raw = handle.readline()
                if not raw.endswith(b"\n") or position + len(raw) > size:
                    break
                lines.append((position, raw))
                position += len(raw)
            if not lines:
                return
            rows, updates = handler(lines, carry)
            if not store.record_read_attempt(source, generation, CONSUMER, size, "pending", run.deadline_s):
                run.counts["deferred"] += 1
                return
            last_start, last_raw = lines[-1]
            outcome = store.insert_rows_with_offset(rows, {
                "source": source, "generation": generation, "consumer": CONSUMER, "byte_offset": position,
                "last_start": last_start, "last_sha256": _sha(last_raw), "read_size": size,
                "carry": json.dumps(carry, sort_keys=True)}, run.deadline_s, updates)
            if not outcome["committed"]:
                store.record_read_attempt(source, generation, CONSUMER, size,
                                          "deferred" if outcome["deferred"] else "failed", run.deadline_s)
                run.counts["deferred" if outcome["deferred"] else "failed"] += 1
                return
            run.counts["rows"] += outcome["inserted"]
            offset = position
            if len(lines) < BATCH_LINES:
                return


def _transcript_handler(run, path: Path, session: str, subagent: bool):
    source = str(path)
    who = run.who

    def handle(lines, carry):
        rows, updates = [], []
        for start, raw in lines:
            obj = _parse(raw)
            if obj is None:
                continue
            ts_ms = phases._ms(obj.get("timestamp"))
            if ts_ms is not None and "start_ms" not in carry:
                carry["start_ms"] = ts_ms
            line_session = obj.get("sessionId")
            original = line_session == session
            if isinstance(line_session, str) and not original:
                carry["copies"] = True
            sha = _sha(raw)
            if original and not carry.get("born"):
                carry["born"] = True
                kind = "resume" if carry.get("copies") else "spawn" if subagent or who.is_child(session) else None
                if kind:
                    rows.append(("context_births", {
                        "birth_id": _content_id(run.origin, kind, session, sha), "session_id": session, "kind": kind,
                        "born_at": _iso(ts_ms), "transcript": source, **_task_columns(who.epoch_at(session, ts_ms))}))
            if _is_compaction(obj):
                cid = _content_id(run.origin, "compaction", session, sha)
                rows.append(("context_births", {
                    "birth_id": cid, "session_id": session, "kind": "compaction", "born_at": _iso(ts_ms),
                    "transcript": source, **_task_columns(who.epoch_at(session, ts_ms))}))
                rows.append(("compactions", {"compaction_id": cid, "session_id": session, "compacted_at": _iso(ts_ms),
                                             "pre_tokens": carry.get("last_size"), "post_tokens": None,
                                             "transcript": source}))
                carry["open_compaction"] = cid
                continue
            usage = _usage(obj)
            if usage is None:
                continue
            message_id, model, counts = usage
            if carry.get("open_compaction"):
                updates.append(("compactions", "compaction_id", carry.pop("open_compaction"), "post_tokens",
                                context_size(counts)))
            carry["last_size"] = context_size(counts)
            ts_rank, copy_rank, start_ms, _, _ = _line_rank(obj, session, carry.get("start_ms", UNKNOWN_RANK),
                                                           source, start)
            rows.append(("token_usage", {
                "message_id": message_id, "session_id": session, "role": who.role(session, subagent),
                "phase": who.phase_at(session, ts_ms), "model": model, **counts, "ts": _iso(ts_ms),
                "ts_ms": ts_rank, "copy_rank": copy_rank, "session_start_ms": start_ms, "transcript": source,
                "byte_offset": start, **_task_columns(who.epoch_at(session, ts_ms))}))
        return rows, updates
    return handle


def _ledger_handler(run, path: Path):
    source = str(path)

    def handle(lines, carry):
        rows = []
        for start, raw in lines:
            obj = _parse(raw)
            session, judge = (obj or {}).get("source"), (obj or {}).get("judge")
            if obj is None or obj.get("kind") != "call" or not isinstance(session, str) or not isinstance(judge, str):
                continue
            sha = _sha(raw)
            ts_ms = phases._ms(obj.get("ts"))
            usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else None
            counts = {column: int((usage or {}).get(key) or 0) for key, column in USAGE_COLUMNS}
            rows.append(("judge_usage", {
                "usage_id": _content_id(run.origin, "judge_usage", session, sha),
                "ledger_row_id": store.imported_row_id(source, start, sha, run.origin), "session_id": session,
                "judge": judge, "ts": _iso(ts_ms), "has_usage": 1 if usage else 0, **counts,
                "phase": run.who.phase_at(session, ts_ms), **_task_columns(run.who.epoch_at(session, ts_ms))}))
        return rows, []
    return handle


# --- the standing surface -------------------------------------------------------------------

_lint_module = None


def _lint():
    """lint-prose-length.py, the measure behind always-loaded-surface-advisory-chars (hyphenated, so
    loaded by path)."""
    global _lint_module
    if _lint_module is None:
        spec = importlib.util.spec_from_file_location("lint_prose_length", LINT_PROSE_LENGTH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _lint_module = module
    return _lint_module


def static_surface_bytes() -> int:
    lint = _lint()
    total = sum(len(p.read_text(encoding="utf-8").encode("utf-8")) for _, p in lint._surface_files() if p.is_file())
    return total + sum(len(text.encode("utf-8")) for _, text in lint._iter_skill_descriptions())


def session_start_hook_bytes(path: Path) -> int:
    """UTF-8 bytes of the SessionStart hook outputs injected into one transcript's context."""
    total = 0
    with snapshot.open_source(path) as handle:
        for _ in range(HOOK_SCAN_LINES):
            obj = _parse(handle.readline() or b"null")
            if obj is None:
                continue
            attachment = obj.get("attachment")
            if isinstance(attachment, dict) and attachment.get("hookEvent") == "SessionStart":
                text = attachment.get("content")
                total += len(text.encode("utf-8")) if isinstance(text, str) else 0
    return total


def canon_head() -> "str | None":
    return sync._canon_state()[0]


def _surface_row(conn, origin: str, head: str) -> "dict | None":
    """The standing surface at `head`, measured on the latest session started there; None until one has."""
    for (session,) in conn.execute("SELECT session_id FROM sessions WHERE core_head = ? "
                                   "ORDER BY started_at DESC", (head,)).fetchall():
        own = [p for p, _, subagent in transcripts([session]) if not subagent]
        if not own:
            continue
        static, hooks = static_surface_bytes(), session_start_hook_bytes(own[0])
        return {"origin": origin, "core_head": head, "bytes": static + hooks, "static_bytes": static,
                "hook_bytes": hooks, "session_id": session,
                "measured_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}
    return None


# --- the collector --------------------------------------------------------------------------

class _Run:
    def __init__(self, conn, origin: str, deadline_s):
        self.conn, self.origin, self.deadline_s = conn, origin, deadline_s
        self.who = _Attribution(conn)
        self.counts = {"rows": 0, "files": 0, "deferred": 0, "failed": 0}


def collect(sessions=None, deadline_s: "float | None" = None) -> dict:
    """Read every transcript (or `sessions`' transcripts), the judge ledger and the standing
    surface into the record. Returns {rows, files, deferred, failed}; never raises on a store
    or file failure."""
    deadline_s = BATCH_DEADLINE_S if deadline_s is None else deadline_s
    boot = store.open_record(deadline_s)
    conn = store.open_readonly() if boot is not None else None
    if boot is not None:
        boot.close()
    origin = store.origin_id() if conn is not None else None
    if conn is None or origin is None:
        return {"rows": 0, "files": 0, "deferred": 0, "failed": 1}
    run = _Run(conn, origin, deadline_s)
    try:
        for path, session, subagent in transcripts(sessions):
            _read_source(run, path, _transcript_handler(run, path, session, subagent))
        _read_source(run, judge_ledger.ledger_path(), _ledger_handler(run, judge_ledger.ledger_path()))
        head = canon_head()
        row = _surface_row(conn, origin, head) if head else None
        if row is not None:
            outcome = store.insert_rows("standing_surface", [row], run.deadline_s)
            run.counts["deferred"] += outcome["deferred"]
            run.counts["failed"] += outcome["failed"]
    finally:
        conn.close()
    return run.counts


# --- check-tokens ---------------------------------------------------------------------------

def _offset_row(conn, path: Path):
    """The tokens offset row of `path`'s current generation, None when never read."""
    try:
        with open(path, "rb") as handle:
            first = _first_line(handle)
    except OSError:
        return None
    if first is None:
        return None
    row = conn.execute("SELECT byte_offset, read_size, read_outcome FROM import_offsets "
                       "WHERE source = ? AND generation = ? AND consumer = ?",
                       (str(path), _sha(first), CONSUMER)).fetchone()
    return None if row is None else {"byte_offset": row[0], "read_size": row[1], "read_outcome": row[2]}


def _usage_lines(path: Path, session: str, limit: int):
    """(message id, rank, counts, timestamp ms) of every usage line of `path` before byte `limit`."""
    source, start_ms, position = str(path), None, 0
    with open(path, "rb") as handle:
        while position < limit:
            raw = handle.readline()
            if not raw.endswith(b"\n") or position + len(raw) > limit:
                break
            start, position = position, position + len(raw)
            obj = _parse(raw)
            if obj is None:
                continue
            ts_ms = phases._ms(obj.get("timestamp"))
            if start_ms is None and ts_ms is not None:
                start_ms = ts_ms
            usage = _usage(obj)
            if usage is not None:
                rank = _line_rank(obj, session, UNKNOWN_RANK if start_ms is None else start_ms, source, start)
                yield usage[0], rank, usage[2], ts_ms


def _last_line_end(path: Path, size: int) -> int:
    """End of the last complete line within the first `size` bytes of `path`."""
    with open(path, "rb") as handle:
        end = size
        while end > 0:
            begin = max(0, end - (1 << 16))
            handle.seek(begin)
            chunk = handle.read(end - begin)
            newline = chunk.rfind(b"\n")
            if newline >= 0:
                return begin + newline + 1
            end = begin
    return 0


def _task_sessions(conn, epochs: set) -> set:
    """The sessions whose acts may be the work of `epochs`: those whose row names one of them (the
    key a launch or an import gave them), those that opened one of them, and those that attached
    themselves to one of them by a valid explicit continuation (sync._valid_continuations). Which
    act of such a session was the work of an epoch is judged per act by its time (_Attribution)."""
    marks = ",".join("?" for _ in epochs)
    sessions = {r[0] for r in conn.execute(f"SELECT session_id FROM sessions WHERE task_epoch IN ({marks})", list(epochs))}
    sessions |= {r[0] for r in conn.execute(f"SELECT session_id FROM events WHERE event_id IN ({marks})", list(epochs))}
    for continued in sync.continued_by(conn, epochs).values():
        sessions |= continued
    return sessions


DELETED_SOURCE_LOSS = "source_deleted_after_read"


def _deleted_source_losses(conn, epochs: set, sessions: set, vanished: list, best: dict) -> list:
    """Per-session rows of the task's transcript sources deleted after their last committed read,
    counted under the named loss: the record is the only memory of them, so their token_usage rows
    - those the re-read loop's winners do not already represent - are added to the comparison's
    expected side instead of falling silently out of it. Bounded to absent sources of listed
    sessions with a committed offset (a record synced without its projects tree counts its
    absent sources as lost - a known limitation, machine scoping is its own stage); a source
    that still exists keeps the strict comparison, and one deleted mid-scan stays under
    `vanished`. Only the deleted sources' own rows count: a present sibling of the same session
    keeps the strict comparison for its rows."""
    groups = {}
    marks = ",".join("?" for _ in epochs)
    for (source,) in conn.execute("SELECT DISTINCT source FROM import_offsets WHERE consumer = ? "
                                   "ORDER BY source", (CONSUMER,)):
        if Path(source).exists() or source in vanished:
            continue
        if conn.execute("SELECT 1 FROM import_offsets WHERE source = ? AND consumer = ? "
                        "AND read_outcome = 'committed' LIMIT 1", (source, CONSUMER)).fetchone() is None:
            continue
        session = _owning_session(Path(source))[0]
        if session in sessions:
            groups.setdefault(session, []).append(source)
    out = []
    for session, sources in groups.items():
        loss = {"session": session, "sources": sources, "rows": 0, **dict.fromkeys(TOKEN_COLUMNS, 0)}
        source_marks = ",".join("?" for _ in sources)
        for row in conn.execute(f"SELECT message_id, {', '.join(TOKEN_COLUMNS)} FROM token_usage "
                                 f"WHERE session_id = ? AND task_epoch IN ({marks}) "
                                 f"AND transcript IN ({source_marks})", (session, *epochs, *sources)):
            message_id, *values = row
            if message_id in best:
                continue
            loss["rows"] += 1
            for column, value in zip(TOKEN_COLUMNS, values):
                loss[column] += value
        out.append(loss)
    return out


def _judge_events(conn, keys: list) -> list:
    ids = set()
    continued = sync.continued_by(conn, {key[2] for key in keys})
    for key in keys:
        ids.update(sync.events_of_task(conn, *key, continued))
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return [tuple(r) for r in conn.execute(
        f"SELECT event_id, backref_id, child_session_id, source_key FROM events "
        f"WHERE kind = 'judge' AND event_id IN ({marks}) ORDER BY time, event_id", sorted(ids))]


def _add(total: dict, counts: dict) -> None:
    for column in TOKEN_COLUMNS:
        total[column] += counts[column]


def check_task(conn, task_id: str, require_spawn: bool = False, require_compaction: bool = False) -> dict:
    """Conservation of one task's tokens: the (role, phase) cells of its token rows against the
    message ids whose winning line, read up to each transcript's tokens offset, falls in its epochs
    (a source deleted after its last committed read contributes its rows to expected under the
    named loss source_deleted_after_read, listed per session in deleted_sources). The judge sum is
    the ledger-only subtotal: a call whose ledger line and a child session's transcript both
    report usage is counted once, from the transcript, and listed under judge_rows_in_both_sources;
    usage the two report differently is listed under the gap judge_usage_conflict and fails. The
    transcript's usage of an attempt is what the child session its event names holds, so a session
    two attempts name proves neither: both are listed under the gap judge_session_shared and
    fail."""
    keys = [tuple(r) for r in conn.execute("SELECT origin, task_id, epoch FROM tasks WHERE task_id = ?", (task_id,))]
    if not keys:
        return {"ok": False, "usage_error": f"no task {task_id!r} in the record"}
    epochs = {key[2] for key in keys}
    who = _Attribution(conn)
    gaps = {"no_open_epoch": [], "stale_binding": [], "owned_by_another_task": [], "grown_since_read": [],
            "missing_judge_call": [], "unexpected_judge_rows": [], "judge_rows_without_usage": 0,
            "judge_usage_conflict": [],
            "judge_session_shared": [], DELETED_SOURCE_LOSS: []}
    best, vanished = {}, []
    task_sessions = sorted(_task_sessions(conn, epochs))
    for path, session, _ in transcripts(task_sessions):
        offset = _offset_row(conn, path)
        limit = offset["byte_offset"] if offset else 0
        try:
            size = path.stat().st_size
            lines = list(_usage_lines(path, session, limit))
        except FileNotFoundError:
            vanished.append(str(path))
            continue
        if size > limit:
            gaps["grown_since_read"].append({"transcript": str(path), "bytes": size - limit})
        for message_id, rank, counts, ts_ms in lines:
            if message_id not in best or rank < best[message_id][0]:
                best[message_id] = (rank, counts, session, ts_ms)
    expected = dict.fromkeys(TOKEN_COLUMNS, 0)
    for message_id, (rank, counts, session, ts_ms) in sorted(best.items()):
        stored = conn.execute("SELECT ts_ms, copy_rank, session_start_ms, transcript, byte_offset, task_epoch "
                              "FROM token_usage WHERE message_id = ?", (message_id,)).fetchone()
        if stored is not None and tuple(stored[:5]) < rank:
            if stored[5] not in epochs:
                gaps["owned_by_another_task"].append({"message_id": message_id, "owner_epoch": stored[5]})
            else:
                _add(expected, counts)
            continue
        key = who.epoch_at(session, ts_ms)
        if key is None:
            # A message after the end of the epoch the session was bound to is lost to a stale
            # binding, not to the want of a task.
            reason = "stale_binding" if who.stale(session, ts_ms) else "no_open_epoch"
            gaps[reason].append({"message_id": message_id, "session_id": session})
        elif key[2] in epochs:
            _add(expected, counts)
    deleted_sources = _deleted_source_losses(conn, epochs, set(task_sessions), vanished, best)
    for loss in deleted_sources:
        _add(expected, loss)
    gaps[DELETED_SOURCE_LOSS] = [loss["session"] for loss in deleted_sources]
    marks = ",".join("?" for _ in epochs)
    cells = {f"{r[0]}/{r[1]}": dict(zip(TOKEN_COLUMNS, r[2:])) for r in conn.execute(
        f"SELECT role, phase, {', '.join(f'SUM({c})' for c in TOKEN_COLUMNS)} FROM token_usage "
        f"WHERE task_epoch IN ({marks}) GROUP BY role, phase ORDER BY role, phase", list(epochs))}
    actual = dict.fromkeys(TOKEN_COLUMNS, 0)
    for counts in cells.values():
        _add(actual, counts)
    ledger_rows = {r[0]: (r[1], dict(zip(TOKEN_COLUMNS, r[2:]))) for r in conn.execute(
        f"SELECT ledger_row_id, has_usage, {', '.join(TOKEN_COLUMNS)} FROM judge_usage "
        f"WHERE task_epoch IN ({marks})", list(epochs))}
    all_ledger_ids = {r[0] for r in conn.execute("SELECT ledger_row_id FROM judge_usage")}
    judge_events = _judge_events(conn, keys)
    attempts_naming = {}
    for _, _, named_session, _ in judge_events:
        attempts_naming[named_session] = attempts_naming.get(named_session, 0) + 1
    named, in_both = set(), {}
    for event_id, backref_id, child, source_key in judge_events:
        ledger_id = backref_id or event_id
        named.add(ledger_id)
        has_transcript = child is not None and conn.execute(
            "SELECT 1 FROM token_usage WHERE session_id = ? LIMIT 1", (child,)).fetchone() is not None
        if ledger_id not in all_ledger_ids and not has_transcript:
            gaps["missing_judge_call"].append({"event_id": event_id, "source_key": source_key})
        if child is None or ledger_id not in ledger_rows or not ledger_rows[ledger_id][0]:
            continue
        found = {"event_id": event_id, "ledger_row_id": ledger_id, "child_session_id": child}
        # A session two attempts name holds their usage together, of neither alone.
        if attempts_naming[child] > 1:
            gaps["judge_session_shared"].append(found)
            continue
        # Rows count, not their sum: a transcript's explicit zeros disagree with a ledger's usage.
        rows = conn.execute(
            f"SELECT COUNT(*), {', '.join(f'COALESCE(SUM({c}), 0)' for c in TOKEN_COLUMNS)} FROM token_usage "
            f"WHERE session_id = ? AND task_epoch IN ({marks})", (child, *epochs)).fetchone()
        if rows[0]:
            in_both[ledger_id] = {**found, "ledger": ledger_rows[ledger_id][1],
                                  "transcript": dict(zip(TOKEN_COLUMNS, rows[1:]))}
    for found in in_both.values():
        if found["ledger"] != found["transcript"]:
            gaps["judge_usage_conflict"].append(found)
    # A call its ledger line and a transcript both report is counted once, from the transcript's
    # rows already in the cells; the judge sum is the ledger-only subtotal.
    judge = dict.fromkeys(TOKEN_COLUMNS, 0)
    for ledger_id, (has, counts) in ledger_rows.items():
        if has and ledger_id not in in_both:
            _add(judge, counts)
    _add(expected, judge)
    _add(actual, judge)

    gaps["unexpected_judge_rows"] = sorted(r for r in ledger_rows if r not in named)
    gaps["judge_rows_without_usage"] = sum(1 for has, _ in ledger_rows.values() if not has)

    births = {r[0]: r[1] for r in conn.execute(
        f"SELECT kind, COUNT(*) FROM context_births WHERE task_epoch IN ({marks}) GROUP BY kind", list(epochs))}
    missing_births = [kind for kind, wanted in (("spawn", require_spawn), ("compaction", require_compaction))
                      if wanted and not births.get(kind)]
    conserved = expected == actual
    ok = (conserved and not gaps["missing_judge_call"] and not gaps["judge_usage_conflict"]
          and not gaps["judge_session_shared"] and not missing_births)
    return {"ok": ok, "task_id": task_id, "epochs": sorted(epochs), "conserved": conserved, "expected": expected,
            "actual": actual, "cells": cells, "judge_usage": judge, "judge_calls": len(judge_events),
            "judge_rows_in_both_sources": list(in_both.values()),
            "unexpected_judge_count": len(gaps["unexpected_judge_rows"]), "births": births,
            "missing_births": missing_births, "gaps": gaps, "vanished": vanished, "deleted_sources": deleted_sources}


def _attempt_problem(path: Path, offset) -> "str | None":
    if offset is None:
        return "never_read"
    attempt_beyond_offset = offset["read_size"] > offset["byte_offset"]
    if offset["read_outcome"] != "committed" and attempt_beyond_offset:
        return f"last_read_{offset['read_outcome']}"
    if offset["byte_offset"] != _last_line_end(path, offset["read_size"]):
        return "offset_short_of_last_line"
    return None


def _transcript_coverage(conn, path: Path, session: str):
    """None when `path` has no usage lines; else (reason, None) when it is uncovered, or
    (None, bytes appended since the last read) when it is covered."""
    offset = _offset_row(conn, path)
    size = path.stat().st_size
    reach = offset["read_size"] if offset and offset["read_size"] is not None else size
    ids = {message_id for message_id, _, _, _ in _usage_lines(path, session, reach)}
    if not ids:
        return None
    problem = _attempt_problem(path, offset)
    if problem is None:
        read = {m for m, _, _, _ in _usage_lines(path, session, offset["byte_offset"])}
        marks = ",".join("?" for _ in read)
        present = {r[0] for r in conn.execute(
            f"SELECT message_id FROM token_usage WHERE message_id IN ({marks})", sorted(read))} if read else set()
        if read - present:
            problem = "missing_token_rows"
    if problem is not None:
        return problem, None
    return None, size - offset["read_size"]


def check_imported_coverage(conn, bound=None, known=frozenset()) -> dict:
    """Every transcript with usage fields has token rows and a last collector read that committed
    up to the last complete line it attempted (an attempt left open within the committed range
    attempted nothing new); bytes appended since are listed, not counted. A transcript deleted
    after it was listed is listed under `vanished`, neither covered nor uncovered. A token row
    that names no task counts under `no_open_epoch`; the rows among them whose session had bound
    itself to a task whose binding no longer held at their time (sync._Attribution.stale) are
    counted apart under `stale_binding`. A row whose time the record does not hold is counted
    under `no_open_epoch` alone: nothing places it on either side of an end."""
    uncovered, grown, covered, no_open_epoch, stale_binding, vanished = [], [], 0, 0, 0, []
    who = _Attribution(conn)
    for path, session, _ in transcripts():
        try:
            verdict = _transcript_coverage(conn, path, session)
        except FileNotFoundError:
            vanished.append(str(path))
            continue
        if verdict is None:
            continue
        problem, appended = verdict
        if problem is not None:
            uncovered.append({"transcript": str(path), "reason": problem})
            continue
        covered += 1
        if appended > 0:
            grown.append({"transcript": str(path), "bytes": appended})
        no_open_epoch += conn.execute("SELECT COUNT(*) FROM token_usage WHERE transcript = ? AND task_id IS NULL",
                                      (str(path),)).fetchone()[0]
        stale_binding += sum(who.stale(row[0], row[1]) for row in conn.execute(
            "SELECT session_id, ts_ms FROM token_usage WHERE transcript = ? AND task_id IS NULL AND ts_ms < ?",
            (str(path), UNKNOWN_RANK)).fetchall())
    judge = judge_ledger_coverage(conn, bound, known)
    return {"ok": not uncovered and not judge["failures"], "covered": covered, "uncovered": uncovered,
            "judge": judge, "failures": judge["failures"], "excused": judge["excused"],
            "gaps": {"grown_since_read": grown, "no_open_epoch": no_open_epoch, "stale_binding": stale_binding},
            "vanished": vanished}


def _judge_call_lines(path: Path, limit: int):
    """(offset, sha, line) of every judge `call` line of the ledger before byte `limit` that the
    collector turns into a judge_usage row."""
    position = 0
    with open(path, "rb") as handle:
        while position < limit:
            raw = handle.readline()
            if not raw.endswith(b"\n") or position + len(raw) > limit:
                break
            start, position = position, position + len(raw)
            obj = _parse(raw)
            if (obj is not None and obj.get("kind") == "call" and isinstance(obj.get("source"), str)
                    and isinstance(obj.get("judge"), str)):
                yield start, _sha(raw), obj


NOT_REQUESTED_BEFORE_FIX = "usage_not_requested_before_fix"
PRE_FIX_WRITER_NOT_REQUESTED = "pre_fix_writer:not_requested"
PINNED_NOT_REQUESTED = "pinned_not_requested"


def _not_requested_class(obj: dict, bound) -> str:
    """How a not_requested line is read against the fix bound: a line its fixed writer marked
    fails whatever its time; an unmarked line before the bound is the named loss of the writer the
    fix replaced; an unmarked line at or after it was written by a process still running the
    pre-fix code, and is listed under that writer."""
    if obj.get(judge_ledger.WRITER_MARKER) or bound is None:
        return "fail"
    when = _line_time(obj.get("ts"))
    if when is not None and when < bound:
        return NOT_REQUESTED_BEFORE_FIX
    return PRE_FIX_WRITER_NOT_REQUESTED


def _line_time(ts) -> "datetime | None":
    """A ledger line's ts, written as epoch seconds or as an ISO time."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return datetime.fromtimestamp(ts, timezone.utc)
    if isinstance(ts, str):
        try:
            moment = datetime.fromisoformat(ts)
        except ValueError:
            return None
        return moment if moment.tzinfo else None
    return None


def judge_ledger_coverage(conn, bound=None, known=frozenset()) -> dict:
    """The judge ledger's call lines read so far, against their judge_usage rows. A line with usage
    and no row fails; a line written since usage is recorded (it carries usage_schema) with neither
    usage nor a reason fails, and so does one whose Claude call never asked for usage, unless the
    fix `bound` (an aware datetime) excuses it (_not_requested_class); every other reason is
    counted under its name (`usage_unavailable:<host id>`, `no_usage`, `unparsed`, …); an older
    line without usage is listed, never counted as a failure. Excused lines whose invocation_id is
    in `known` are counted apart."""
    path = judge_ledger.ledger_path()
    out = {"failures": [], "lines": 0, "with_usage": 0, "without_usage_before_schema": 0,
           "without_usage_by_reason": {},
           "excused": {NOT_REQUESTED_BEFORE_FIX: [], PRE_FIX_WRITER_NOT_REQUESTED: [], PINNED_NOT_REQUESTED: 0}}
    offset = _offset_row(conn, path) if path.exists() else None
    if offset is None:
        return out
    origin = store._read_origin(conn)
    rows = {r[0] for r in conn.execute("SELECT ledger_row_id FROM judge_usage")}
    for start, sha, obj in _judge_call_lines(path, offset["byte_offset"]):
        out["lines"] += 1
        where = {"offset": start, "judge": obj["judge"], "invocation_id": obj.get("invocation_id"),
                 "epoch": obj.get("ts"), "test_run": False,
                 "writer_attribute": bool(obj.get(judge_ledger.WRITER_MARKER))}
        if isinstance(obj.get("usage"), dict):
            out["with_usage"] += 1
            if store.imported_row_id(str(path), start, sha, origin) not in rows:
                out["failures"].append({**where, "class": "judge_line_without_row", "reason": "judge_line_without_row"})
        elif "usage_schema" not in obj:
            out["without_usage_before_schema"] += 1
        elif obj.get("usage_reason"):
            reasons = out["without_usage_by_reason"]
            reasons[obj["usage_reason"]] = reasons.get(obj["usage_reason"], 0) + 1
            if obj["usage_reason"] != host_llm.USAGE_NOT_REQUESTED:
                continue
            verdict = _not_requested_class(obj, bound)
            if verdict == "fail":
                out["failures"].append({**where, "class": "judge_line_usage_not_requested",
                                        "reason": "judge_line_usage_not_requested"})
                continue
            out["excused"][verdict].append(where)
            out["excused"][PINNED_NOT_REQUESTED] += obj.get("invocation_id") in known
        else:
            out["failures"].append({**where, "class": "judge_line_without_usage", "reason": "judge_line_without_usage"})
    return out
