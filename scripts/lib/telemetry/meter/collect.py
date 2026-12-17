"""One bounded import. Commit each page of counters and its validated position together."""
from __future__ import annotations

import collections
import hashlib
import json
import os
import resource
import sys
import time

from . import db, ingest, sources

MIB = 1024 * 1024
PAGE = MIB
MAX_LINE = 8 * MIB
MAX_BYTES = 16 * MIB
CPU_S = 3.0
WALL_S = 30.0
PERIOD = 300
ANCHOR = 256


class Limit(Exception):
    """Stop at a recoverable boundary."""


def peak_mib():
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (MIB if sys.platform == "darwin" else 1024)


def _disk_read():
    # Linux accounts actual storage I/O separately from bytes served by the page cache.
    try:
        with open("/proc/self/io") as handle:
            for line in handle:
                if line.startswith("read_bytes:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


class Budget:
    def __init__(self, *, cpu_s=CPU_S, wall_s=WALL_S, max_bytes=MAX_BYTES):
        self.started = time.time()
        self.start_cpu = time.process_time()
        self.start_wall = time.monotonic()
        self.start_disk = _disk_read()
        self.cpu_s = cpu_s
        self.wall_s = wall_s
        self.max_bytes = max_bytes
        self.read = 0
        self.active = {}

    def check(self):
        if time.process_time() - self.start_cpu >= self.cpu_s:
            raise Limit("cpu")
        if time.monotonic() - self.start_wall >= self.wall_s:
            raise Limit("wall")

    @property
    def remaining(self):
        return self.max_bytes - self.read

    def pread(self, fd, length, offset):
        self.check()
        if length > self.remaining:
            raise Limit("bytes")
        data = os.pread(fd, length, offset)
        self.read += len(data)
        return data

    def summary(self):
        disk = _disk_read()
        return {"started": self.started, "cpu_s": round(time.process_time() - self.start_cpu, 5),
                "wall_s": round(time.monotonic() - self.start_wall, 4), "bytes": self.read,
                "disk_read_bytes": disk - self.start_disk if None not in (disk, self.start_disk) else None,
                "peak_mib": round(peak_mib(), 2)}


def _discover(conn, budget, stats):
    """Mark work before reading it. Known pending sources keep their age across restarts."""
    now = budget.started
    bootstrap = not db.get(conn, "primed")
    since = db.get(conn, "since")
    first_quality = not db.get(conn, "quality_ready")
    shard = db.get(conn, "shard", 0)
    budget.active = {owner: seen for owner, seen in db.get(conn, "active", {}).items()
                     if seen >= now - sources.HOT_SECONDS}
    known = {row["source"]: row for row in conn.execute("SELECT * FROM inputs")}
    work = []

    def queue(src, visited, pending, length):
        # Save small fresh deltas before walking cold directories. Cap this
        # preference so a single active ledger cannot starve the other sources.
        allowance = min(2 * MIB, budget.max_bytes // 4)
        if length <= PAGE and budget.read + length + 8192 <= allowance:
            conn.commit()
            if not _consume_page(conn, src, budget, stats):
                return
        work.append((visited, pending, src))

    for src in sources.candidates(known, now, shard, budget):
        budget.check()
        try:
            info = sources.metadata(src)
        except OSError:
            stats["unreadable"] += 1
            continue
        if info is None:
            continue
        key = src.key
        old = known.get(key)
        stats["checked"] += 1
        size, modified = info.st_size, info.st_mtime_ns
        if old is not None and (info.st_dev, info.st_ino, size, modified) == (
                old["dev"], old["ino"], old["size"], old["mtime"]):
            if old["pending"] is not None:
                queue(src, old["visited"], old["pending"], size - old["pos"])
            continue
        if src.kind == "suite":
            # A gate record is a replaced snapshot, never an append-only log.
            pos = size if bootstrap or modified < since * 1e9 else 0
            first, anchor, skipping, pending, visited = None, None, 0, (now if pos < size else None), 0
        elif old is not None and (old["dev"], old["ino"]) == (info.st_dev, info.st_ino) and size >= old["pos"]:
            pos, first, anchor, skipping = old["pos"], old["first"], old["anchor"], old["skipping"]
            pending, visited = old["pending"] or now, old["visited"]
        else:
            # At activation only metadata is required, even for a multi-GB archive.
            baseline = old is None and (bootstrap or (first_quality and src.kind == "quality"))
            pos, first, anchor, skipping = (size if baseline else 0), None, None, 0
            pending, visited = (None if baseline or not size else now), 0
            if old is not None:
                stats["rotated"] += 1
        conn.execute("INSERT OR REPLACE INTO inputs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (key, src.kind, info.st_dev, info.st_ino, size, modified,
                      pos, first, anchor, skipping, pending, visited))
        if pending is not None:
            queue(src, visited, pending, size - pos)
        if stats["checked"] % 256 == 0:
            conn.commit()
    if bootstrap:
        db.put(conn, "primed", True)
    if first_quality:
        db.put(conn, "quality_ready", True)
    db.put(conn, "shard", (shard + 1) % sources.SHARDS)
    conn.commit()
    return collections.deque(v[2] for v in sorted(work, key=lambda x: (x[0], x[1])))


def _signature(budget, fd, pos):
    n = min(pos, ANCHOR)
    first = budget.pread(fd, n, 0)
    last = first if pos == n else budget.pread(fd, n, pos - n)
    if len(last) != n or len(first) != n:
        raise OSError("source changed while reading")
    return hashlib.sha256(first).hexdigest(), hashlib.sha256(last).hexdigest()


def _resume(budget, fd, row, stats):
    pos = row["pos"]
    if not pos:
        return 0
    if row["anchor"] is not None:
        if _signature(budget, fd, pos) != (row["first"], row["anchor"]):
            stats["rewritten"] += 1
            return 0
        return pos
    # The activation snapshot may end midway through a line. Walk back lazily
    # only when that file grows, keeping reads of dormant files at zero.
    here = pos
    while here and pos - here < MAX_LINE:
        n = min(4096, here)
        block = budget.pread(fd, n, here - n)
        if b"\n" in block:
            return here - n + block.rindex(b"\n") + 1
        here -= n
    return here


def _page(conn, src, budget, stats):
    row = conn.execute("SELECT * FROM inputs WHERE source=?", (src.key,)).fetchone()
    fd = os.open(src.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (row["dev"], row["ino"]) or info.st_size < row["size"]:
            raise OSError("source rotated")
        if src.kind == "suite":
            from . import jobs
            batch = collections.Counter()
            if row["size"] > MAX_LINE:
                batch["oversize"] += 1
            else:
                jobs.suite(conn, budget.pread(fd, row["size"], 0), batch)
            conn.execute("UPDATE inputs SET pos=size,pending=NULL,visited=? WHERE source=?",
                         (budget.started, src.key))
            return False, batch
        pos = _resume(budget, fd, row, stats)
        skipping = bool(pos and row["skipping"])
        initial = pos
        size = row["size"]
        handle.seek(pos)
        batch = collections.Counter()
        while pos < size and pos - initial < PAGE and batch["lines"] < 1000:
            budget.check()
            # Leave room for the commit anchors. Never accept a cut line.
            room = budget.remaining - 2 * ANCHOR
            if room <= 0:
                if pos > initial:
                    break
                raise Limit("bytes")
            raw = handle.readline(min(size - pos, room, MAX_LINE))
            budget.read += len(raw)
            if not raw:
                raise OSError("source shortened")
            if not raw.endswith(b"\n"):
                if len(raw) >= MAX_LINE or skipping:
                    batch["oversize"] += int(not skipping)
                    skipping = True
                    pos += len(raw)
                    continue
                if pos + len(raw) < size:
                    if pos == initial:
                        raise Limit("bytes")
                    break
                size = pos  # partial tail, revisit only when the file changes
                break
            if not skipping:
                ingest.consume(conn, src, raw, pos, int(budget.started * 1000), batch, budget.active)
            skipping = False
            pos += len(raw)
            batch["lines"] += 1
        first, anchor = _signature(budget, fd, pos)
        more = pos < size
        conn.execute("UPDATE inputs SET pos=?,first=?,anchor=?,skipping=?,pending=?,visited=? WHERE source=?",
                     (pos, first, anchor, skipping, row["pending"] if more else None, budget.started, src.key))
    return more, batch


def _consume_page(conn, src, budget, stats):
    try:
        with conn:
            more, batch = _page(conn, src, budget, stats)
    except OSError:
        stats["unreadable"] += 1
        return False
    stats.update(batch)
    stats["pages"] += 1
    return more


def collect(*, initialize=False, budget=None):
    """Establish the forward-only boundary exactly once. Repeating init never skips data."""
    budget = budget or Budget()
    if not initialize and not db.file().exists():
        raise ValueError("run meter init first")
    with db.lock(db.private_dir() / "collect.lock") as acquired:
        if not acquired:
            return {"busy": True}
        with db.connect(write=True) as conn:
            if db.get(conn, "since") is None:
                with conn:
                    db.put(conn, "since", budget.started)
            stats = collections.Counter()
            reason = None
            try:
                work = _discover(conn, budget, stats)
                while work:
                    budget.check()
                    src = work.popleft()
                    if _consume_page(conn, src, budget, stats):
                        work.append(src)
            except Limit as stop:
                reason = str(stop)
            result = {**budget.summary(), "limit": reason, "counts": dict(stats), "queue": db.backlog(conn)}
            with conn:
                db.put(conn, "active", budget.active)
                conn.execute("INSERT INTO attempts(started,summary) VALUES(?,?)",
                             (budget.started, json.dumps(result)))
                conn.execute("DELETE FROM attempts WHERE id <= (SELECT max(id) FROM attempts)-2880")
            return result
