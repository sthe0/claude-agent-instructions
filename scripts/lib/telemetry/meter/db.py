"""Private counters and import positions. This database never opens the event archive."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sqlite3
from pathlib import Path

from lib import config_root
from lib.telemetry import emit

Error = sqlite3.Error
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS inputs (
    source TEXT PRIMARY KEY, kind TEXT NOT NULL, dev INTEGER, ino INTEGER,
    size INTEGER, mtime INTEGER, pos INTEGER, first TEXT, anchor TEXT,
    skipping INTEGER DEFAULT 0, pending REAL, visited REAL
);
CREATE TABLE IF NOT EXISTS usage (
    mid TEXT PRIMARY KEY, ts INTEGER, session TEXT, role TEXT, model TEXT,
    input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
    copy INTEGER, started INTEGER, source TEXT, offset INTEGER
);
CREATE INDEX IF NOT EXISTS usage_time ON usage(ts);
CREATE INDEX IF NOT EXISTS usage_session ON usage(session, ts);
CREATE TABLE IF NOT EXISTS spawns (
    id TEXT PRIMARY KEY, ts INTEGER, parent TEXT, child TEXT, task TEXT, role TEXT,
    cost REAL, duration_ms REAL, outcome TEXT
);
CREATE INDEX IF NOT EXISTS spawns_child ON spawns(child, ts);
CREATE INDEX IF NOT EXISTS spawns_time ON spawns(ts);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, ts INTEGER, session TEXT, engine TEXT, task TEXT, epoch TEXT,
    kind TEXT, name TEXT, node TEXT, outcome TEXT, duration_s REAL, cpu_s REAL,
    own_cpu_s REAL, rss_mib REAL, child_rss_mib REAL, wait_s REAL, slots INTEGER,
    disk_mib REAL, build_s REAL, ran INTEGER, reused INTEGER, saved_test_s REAL,
    predicted INTEGER, discrepancies INTEGER
);
CREATE INDEX IF NOT EXISTS jobs_session_time ON jobs(session, ts);
CREATE INDEX IF NOT EXISTS jobs_engine_time ON jobs(engine, ts);
CREATE INDEX IF NOT EXISTS jobs_time ON jobs(ts);
CREATE TABLE IF NOT EXISTS host_usage (
    id TEXT PRIMARY KEY, ts INTEGER, session TEXT, task TEXT, role TEXT, model TEXT,
    input INTEGER, output INTEGER, cache_read INTEGER, cache_write INTEGER,
    reasoning INTEGER, cost REAL
);
CREATE INDEX IF NOT EXISTS host_usage_time ON host_usage(ts);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, started REAL, summary TEXT
);
"""


def root() -> Path:
    return config_root.telemetry_dir() / "meter"


def file() -> Path:
    return root() / "meter.sqlite"


def private_dir() -> Path:
    path = root()
    emit.ensure_private_dir(path)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise PermissionError("meter directory must be private and owner-controlled")
    return path


@contextlib.contextmanager
def lock(path):
    """The owner is the open descriptor, so death releases the lock."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


@contextlib.contextmanager
def connect(*, write=False):
    path = file()
    if write:
        private_dir()
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise PermissionError("unsafe meter database")
    mode = "rw" if write else "ro"
    uri = path.absolute().as_uri() + "?mode=" + mode
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA cache_size=-3072")
        if write:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript(SCHEMA)
        else:
            db.execute("PRAGMA query_only=ON")
        yield db


def get(db, name, default=None):
    row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
    return json.loads(row[0]) if row else default


def put(db, name, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (name, json.dumps(value)))


def backlog(db):
    n, size, oldest = db.execute(
        "SELECT count(*),coalesce(sum(size-pos),0),min(pending) FROM inputs WHERE pending IS NOT NULL"
    ).fetchone()
    return {"sources": n, "bytes": size, "oldest": oldest}


def status():
    if not file().exists():
        return {"initialized": False}
    with connect() as db:
        recent = [json.loads(row[0]) for row in db.execute(
            "SELECT summary FROM attempts ORDER BY id DESC LIMIT 12")]
        return {"initialized": True, "since": get(db, "since"), "queue": backlog(db),
                "files": db.execute("SELECT count(*) FROM inputs").fetchone()[0],
                "recent": recent, "database_bytes": file().stat().st_size}
