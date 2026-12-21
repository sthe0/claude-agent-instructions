"""Atomic session writes shared by the engine and its stdlib-only prompt fallback."""
from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def replace_state(path: Path, text: str, mode: int, *, original: os.stat_result | None = None) -> None:
    """Keep the live copy intact until the entire replacement has reached disk."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        if original is not None:
            # A CLI save outside the prompt lock may have superseded the raw read.
            current = path.lstat()
            if not os.path.samestat(original, current) or current.st_ctime_ns != original.st_ctime_ns:
                raise RuntimeError("session changed during prompt stamp")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def edit_legacy_state(path: Path) -> Iterator[dict]:
    """Patch an existing object under the engine's <session>.lock. Skip a busy
    session via BlockingIOError so the best-effort hook never queues a second wait."""
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = path.lstat()
        if not stat.S_ISREG(original.st_mode):
            raise ValueError("expected a regular state file")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected a session object")
        yield data
        replace_state(path, json.dumps(data), original.st_mode & 0o777, original=original)
