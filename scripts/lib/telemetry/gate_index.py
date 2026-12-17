"""Disposable byte ranges for an append-only gate log, independent of the event archive.

The index contains hashed session names and line boundaries only. Read the actual gates
from the source even on a hit. Unfinished lines are always rechecked. A busy, missing or
unwritable cache may cost a streaming scan, never a skipped audit.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import struct
import tempfile
from pathlib import Path

from . import emit, store
from .locks import lock

BLOCK = 32 * 1024
MIN_SIZE = 4 * BLOCK
MAX_INDEX = 16 * 1024 * 1024
ANCHOR = 4096
_BLOCK = struct.Struct("<QI")
_SESSION = re.compile(rb'"session"[ \t\r]*:[ \t\r]*"([^"\\\n]*)"')


def _tag(session):
    # A collision only selects an extra source block. rows() does the exact match.
    return hashlib.sha256(session.encode("utf-8", "surrogatepass")).digest()[:4]


def _decode(raw):
    try:
        row = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if isinstance(row, dict) and isinstance(row.get("session"), str):
        return row
    return None


def _signature(fd, size):
    length = min(size, ANCHOR)
    return hashlib.sha256(os.pread(fd, length, 0) + os.pread(fd, length, size - length)).hexdigest()


def _load(path, handle, info):
    try:
        with path.open("rb") as src:
            data = src.read(MAX_INDEX + 1)
        if len(data) > MAX_INDEX:
            return b"", 0
        checksum, header, body = data.split(b"\n", 2)
        if hashlib.sha256(header + b"\n" + body).hexdigest().encode() != checksum:
            return b"", 0
        dev, ino, size, mtime, ctime, pos, signature = json.loads(header)
        if ((dev, ino) != (info.st_dev, info.st_ino) or not 0 <= pos <= size <= info.st_size
                or (size == info.st_size and (mtime, ctime) != (info.st_mtime_ns, info.st_ctime_ns))
                or signature != _signature(handle.fileno(), pos)):
            return b"", 0
        return body, pos
    except (OSError, ValueError, TypeError):
        return b"", 0


def _save(path, handle, info, body, pos):
    header = json.dumps([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                         pos, _signature(handle.fileno(), pos)]).encode() + b"\n"
    if len(body) + len(header) + 65 > MAX_INDEX:
        raise ValueError("gate index too large")
    digest = hashlib.sha256(header)
    digest.update(body)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".gate-offsets-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(digest.hexdigest().encode() + b"\n" + header)
            out.write(body)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _sessions(block):
    # This is a conservative filter. Nested keys may add candidates. The audit
    # always decodes matched rows and tests the actual top-level session again.
    found = {value.decode("utf-8", "replace") for value in set(_SESSION.findall(block))}
    if b"\\" in block or b"\0" in block:
        for line in block.split(b"\n"):
            if b"\\" in line or b"\0" in line:
                row = _decode(line)
                if row:
                    found.add(row["session"])
    return b"".join(sorted(map(_tag, found)))


def _extend(handle, info, pos, previous):
    body = bytearray(previous)
    handle.seek(pos)
    while pos < info.st_size:
        block = handle.read(min(BLOCK, info.st_size - pos))
        if not block.endswith(b"\n"):
            block += handle.readline(info.st_size - pos - len(block))
        end = block.rfind(b"\n") + 1
        if not end:
            break
        pos += end
        tags = _sessions(block[:end])
        body.extend(_BLOCK.pack(pos, len(tags)))
        body.extend(tags)
        if len(body) > MAX_INDEX:
            raise ValueError("gate index too large")
        if end < len(block):
            break
    return body, pos


def _ranges(handle, info, targets):
    if info.st_size < MIN_SIZE:
        return [(0, info.st_size)]
    try:
        root = store.record_path().parent
        emit.ensure_private_dir(root)
        path = root / "gate-offsets-v1"
        with lock(root / "gate-offsets.lock") as held:
            if not held:
                return [(0, info.st_size)]
            body, pos = _load(path, handle, info)
            if pos < info.st_size:
                body, pos = _extend(handle, info, pos, body)
                _save(path, handle, info, body, pos)
        wanted = {_tag(session) for session in targets}
        ranges = []
        start = 0
        stream = io.BytesIO(body)
        while header := stream.read(_BLOCK.size):
            end, length = _BLOCK.unpack(header)
            keys = stream.read(length)
            if not start < end <= pos or length != len(keys) or length % 4:
                raise ValueError("non-monotonic gate offsets")
            if any(key in keys for key in wanted):
                ranges.append((start, end))
            start = end
        if start != pos:
            raise ValueError("incomplete gate offsets")
        if pos < info.st_size:
            ranges.append((pos, info.st_size))
        return ranges
    except (OSError, ValueError, TypeError, struct.error):
        return [(0, info.st_size)]


def rows(path, targets):
    if not targets:
        return
    try:
        handle = path.open("rb")
    except FileNotFoundError:
        return
    with handle:
        info = os.fstat(handle.fileno())
        for begin, end in _ranges(handle, info, targets):
            handle.seek(begin)
            while begin < end:
                raw = handle.readline(end - begin)
                if not raw:
                    raise OSError("gate log truncated during audit")
                begin += len(raw)
                row = _decode(raw)
                if row and row["session"] in targets:
                    yield row
