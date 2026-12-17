"""The compact report and its guarded apply (`telemetry.py compact`).

`report` is what a dry run prints — the record's file size, per-kind row counts against the
retention map's cutoffs, the rows the map would delete, the projected post-compact size and
the disk verdict — changing nothing. `apply` is the guarded compaction: it refuses below the
free-disk floor, while a `telemetry.py sync` process is alive (a sync holds the write lock
the swap needs free), or when the projected post-compact free space would fall below the
floor; then, under an exclusive lock beside the record, it prunes, checkpoints the WAL,
VACUUMs into a copy verified against the source's own row counts and swaps it in by atomic
rename, keeping the original (with its WAL files) as `<record>.bak-<ts>`. A refusal or a
failure at any point before the swap leaves the original record valid; a successful apply
sweeps `.bak` files older than `BAK_KEEP_DAYS` — but never on a failure path, so an operator
can always reach the pre-compact bytes."""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from lib.telemetry import importer, store

FLOOR_GB = 10.0
BAK_KEEP_DAYS = 7
GB = 2 ** 30
SYNC_ARGS_RE = r"telemetry\.py.* sync"


class CompactRefused(Exception):
    """A guard or a mid-apply failure refused the apply; the message states what refused and
    that the original record is unchanged."""


def _floor_bytes(floor_gb: "float | None") -> int:
    return int((FLOOR_GB if floor_gb is None else floor_gb) * GB)


def _pgrep() -> "list[int] | None":
    """Pids whose full command line matches a telemetry.py sync invocation ([] when none),
    None when the check itself cannot run — the apply refuses rather than compact under a
    sync it cannot see."""
    try:
        proc = subprocess.run(["pgrep", "-f", SYNC_ARGS_RE], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):
        return None
    return [int(token) for token in proc.stdout.split() if token.isdigit()]


def sync_processes_alive() -> "list[int] | None":
    """The live telemetry.py sync pids ([] when none), None when they cannot be checked."""
    pids = _pgrep()
    return None if pids is None else [pid for pid in pids if pid != os.getpid()]


def _kind_rows(conn, now: "dt.datetime | None") -> dict:
    """Per kind {rows, expired_rows, cutoff}: what the retention map would delete, read
    through the read-only connection with `importer.prune`'s own cutoffs (`importer.cutoff_for`
    computes them, so the projections here and the rows prune deletes are one expression)."""
    days = importer.retention_days()
    kind_days = importer.kind_days_map()
    now = now or dt.datetime.now(dt.timezone.utc)
    kinds = {}
    for (kind,) in conn.execute("SELECT DISTINCT kind FROM events ORDER BY kind"):
        cutoff = importer.cutoff_for(kind, kind_days, days, now)
        rows = conn.execute("SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)).fetchone()[0]
        expired = conn.execute("SELECT COUNT(*) FROM events WHERE kind = ? AND time < ?",
                               (kind, cutoff)).fetchone()[0]
        kinds[kind] = {"rows": rows, "expired_rows": expired, "cutoff": cutoff}
    return kinds


def _projection(record: Path, now: "dt.datetime | None") -> dict:
    """The shared projection of the dry-run report and the apply's guards: sizes, per-kind
    rows, the proportionally projected post-compact size and both free-space figures."""
    conn = store.open_readonly()
    if conn is None:
        raise CompactRefused(f"refuse: {record} cannot be opened read-only; the original record is unchanged")
    try:
        kinds = _kind_rows(conn, now)
    finally:
        conn.close()
    wal = record.with_name(record.name + "-wal")
    wal_bytes = _file_bytes(wal)
    bytes_now = _file_bytes(record) + wal_bytes
    rows = sum(entry["rows"] for entry in kinds.values())
    expired = sum(entry["expired_rows"] for entry in kinds.values())
    projected = round(bytes_now * (rows - expired) / rows) if rows else bytes_now
    free = shutil.disk_usage(record.parent).free
    return {"kinds": kinds, "rows": rows, "expired_rows": expired, "bytes": bytes_now,
            "wal_bytes": wal_bytes, "projected_bytes": projected, "free_bytes": free,
            "projected_free_bytes": free - projected}


def _file_bytes(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def report(floor_gb: "float | None" = None, now: "dt.datetime | None" = None) -> dict:
    """The dry-run report. A missing record is a report, not an error."""
    record = store.record_path()
    floor_bytes = _floor_bytes(floor_gb)
    if not record.exists():
        return {"record": str(record), "exists": False, "floor_bytes": floor_bytes,
                "verdict": "refuse: no record"}
    projection = _projection(record, now)
    if projection["free_bytes"] < floor_bytes:
        verdict = "refuse: free space below the floor"
    elif projection["projected_free_bytes"] < floor_bytes:
        verdict = "refuse: projected post-compact free space below the floor"
    else:
        verdict = "compact"
    return {"record": str(record), "exists": True, **projection, "floor_bytes": floor_bytes,
            "verdict": verdict}


@contextmanager
def _compact_lock(record: Path):
    """The exclusive lock that serializes compactions; the lock file itself is never removed,
    like a spool's. Readers and replays proceed beside it."""
    fd = os.open(record.with_name(record.name + ".compact.lock"), os.O_RDWR | os.O_CREAT, store.RECORD_MODE)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _counts(conn) -> dict:
    """Per data table the row count, over the post-prune source connection."""
    tables = [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in tables}


def _verify_compacted(tmp: Path, expected: dict) -> None:
    """The copy must open read-only, pass quick_check and hold every table's row count. It is
    opened immutable — it cannot change under the exclusive compact lock, and the open then
    creates no -wal/-shm pair beside a file about to be renamed into place."""
    conn = store.open_record_readonly(tmp, timeout_s=30.0, immutable=True)
    try:
        check = conn.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise CompactRefused(f"refuse: quick_check on the compacted copy said {check!r}; "
                                 "the original record is unchanged")
        for table, count in expected.items():
            actual = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            if actual != count:
                raise CompactRefused(f"refuse: {table} holds {actual} row(s), the original {count}; "
                                     "the original record is unchanged")
    finally:
        conn.close()


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _sweep_old_baks(record: Path) -> int:
    """Unlink `<record>.bak-*` files older than BAK_KEEP_DAYS; called only after this apply
    verified its own copy."""
    removed = 0
    for path in record.parent.glob(record.name + ".bak-*"):
        try:
            if dt.datetime.now().timestamp() - path.stat().st_mtime > BAK_KEEP_DAYS * 86400:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def apply(floor_gb: "float | None" = None, now: "dt.datetime | None" = None) -> dict:
    """The guarded compaction; every guard raises CompactRefused with a named message.

    Guards in order: the record exists; free disk covers the floor; no telemetry.py sync
    process is alive; the projected post-compact free space still covers the floor (the
    compacted copy lands on the same disk, and the .bak keeps the original bytes)."""
    record = store.record_path()
    if not record.exists():
        raise CompactRefused(f"refuse: no record at {record}; there is nothing to compact")
    floor_bytes = _floor_bytes(floor_gb)
    free = shutil.disk_usage(record.parent).free
    if free < floor_bytes:
        raise CompactRefused(f"refuse: {free} free byte(s) is below the {floor_bytes}-byte floor; "
                             "the original record is unchanged")
    alive = sync_processes_alive()
    if alive is None:
        raise CompactRefused("refuse: a live telemetry.py sync cannot be ruled out "
                             "(pgrep unavailable); the original record is unchanged")
    if alive:
        pids = ", ".join(str(pid) for pid in alive)
        raise CompactRefused(f"refuse: a telemetry.py sync process is alive (pid {pids}); "
                             "the original record is unchanged")
    projection = _projection(record, now)
    if projection["projected_free_bytes"] < floor_bytes:
        raise CompactRefused(f"refuse: {projection['projected_free_bytes']} projected free byte(s) is "
                             f"below the {floor_bytes}-byte floor; the original record is unchanged")
    bytes_before = projection["bytes"]
    with _compact_lock(record):
        tmp = record.with_name(f"{record.name}.compact-{os.getpid()}.tmp")
        try:
            prune_result = importer.prune(now=now)
            conn = store.open_for_merge(record)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                expected = _counts(conn)
                _unlink(tmp)
                conn.execute("VACUUM INTO ?", (str(tmp),))
            finally:
                conn.close()
            os.chmod(tmp, store.RECORD_MODE)
            _verify_compacted(tmp, expected)
            # The original inode stays reachable under the .bak name, so the record path is
            # never missing: os.link, the WAL files moved beside it, then one atomic rename.
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            bak = record.with_name(f"{record.name}.bak-{stamp}")
            os.link(record, bak)
            for suffix in ("-wal", "-shm"):
                side = record.with_name(record.name + suffix)
                if side.exists():
                    os.replace(side, bak.with_name(bak.name + suffix))
            os.replace(tmp, record)
        except CompactRefused:
            _unlink(tmp)
            raise
        except Exception as exc:
            _unlink(tmp)
            raise CompactRefused(f"refuse: {exc}; the original record is unchanged") from exc
        os.chmod(record, store.RECORD_MODE)
    # The run-record line is written only after the swap landed: a refused or failed apply
    # must not leave a completed-looking prune record behind (record_prune_run itself
    # swallows a write failure — the compact is not failed by it).
    importer.record_prune_run(prune_result)
    _sweep_old_baks(record)
    return {"applied": True, "record": str(record), "bak": str(bak),
            "bytes_before": bytes_before, "bytes_after": _file_bytes(record),
            "prune": prune_result}


def run(apply_mode: bool, floor_gb: "float | None" = None, now: "dt.datetime | None" = None) -> int:
    """The telemetry.py subcommand: the report (default) or the guarded apply; a refusal
    prints its named message to stderr and exits 2."""
    try:
        result = apply(floor_gb=floor_gb, now=now) if apply_mode else report(floor_gb, now=now)
    except CompactRefused as refusal:
        print(f"compact: {refusal}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, default=str))
    return 0