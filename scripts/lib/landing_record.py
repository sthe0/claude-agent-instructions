"""The record of one start of a landing: a file of JSON lines, one line per event.

The landing tool alone writes the record; a reader takes it whole once its last
line, ``end``, is written. Each line is one object that names its kind:

- ``start``: the time and the options the tool was given;
- ``attempt_start``: the number of the attempt, its time and the free bytes read before it;
- ``pushed``: the number of the attempt, the commit pushed, its parents and the tip of the trunk;
- ``attempt_end``: the number of the attempt, its time, its exit code and the lines it printed;
- ``end``: the time and the exit code of the process that ran the attempts.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

#: When it names a file, the free bytes are read from that file instead of the disk.
FREE_SPACE_FILE = "LAND_BRANCH_FREE_SPACE_FILE"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def directory_of_the_user() -> Path:
    """The directory of the state of the user: XDG_STATE_HOME when it is set."""
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


def new_path(branch: str) -> Path:
    """A path no earlier start used: the time and the process that ran the attempts name it."""
    return directory_of_the_user() / "land-branch" / "records" / branch / f"{time.time_ns()}-{os.getpid()}.jsonl"


def free_bytes(path) -> int:
    """Free bytes of the disk that holds ``path``, read now."""
    given = os.environ.get(FREE_SPACE_FILE)
    if given:
        return int(Path(given).read_text())
    return shutil.disk_usage(path).free


class Record:
    """One start's record, open for the process that appends to it."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, kind: str, **fields) -> None:
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"kind": kind, **fields}) + "\n")

    def attempts_started(self) -> int:
        """How many attempts of the start were started before now."""
        return sum(line["kind"] == "attempt_start" for line in read(self.path))

    def pushed(self) -> "dict | None":
        """The last push of the start, or None when no attempt pushed."""
        return last(read(self.path), "pushed")


def read(path: Path) -> "list[dict]":
    return decode(Path(path).read_bytes())


def decode(content: bytes) -> "list[dict]":
    """The lines of a record from its bytes, each an object that names its kind.
    Raises ValueError for a line that is not."""
    lines = [json.loads(line) for line in content.decode("utf-8").splitlines()
             if line.strip()]
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("kind"), str):
            raise ValueError("a line of the record is not an object that names its kind")
    return lines


class ReadingError(ValueError):
    """A reading of a record that names the landing it holds is missing or malformed."""


def landing(lines: "list[dict]") -> "dict":
    """What the lines of a record say of the landing they hold: ``attempts``, the free
    bytes read before each attempt, in order; ``pushed``, the commit of the last push,
    or None when no attempt pushed; ``complete``, whether the last line says that the
    process that ran the attempts ended. Raises ReadingError for a reading that is
    missing or malformed."""
    attempts = []
    for number, line in enumerate(lines, 1):
        if line["kind"] != "attempt_start":
            continue
        if "free_bytes" not in line:
            raise ReadingError(f"line {number}: an attempt starts with no free bytes read before it")
        if type(line["free_bytes"]) is not int:
            raise ReadingError(f"line {number}: the free bytes before an attempt are not a whole number")
        attempts.append(line["free_bytes"])
    pushed = last(lines, "pushed")
    commit = None
    if pushed is not None:
        commit = pushed.get("commit")
        if not isinstance(commit, str) or not commit:
            raise ReadingError("a pushed line names no commit")
    return {"attempts": attempts, "pushed": commit,
            "complete": bool(lines) and lines[-1]["kind"] == "end"}


def last(lines: "list[dict]", kind: str) -> "dict | None":
    """The last line of that kind, or None."""
    return next((line for line in reversed(lines) if line["kind"] == kind), None)
