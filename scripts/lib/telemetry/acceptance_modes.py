"""The modes of the acceptance command behind the product's own code.

Difficulty removed: the order's final checks and its revised legacy commands each name one
mode of `telemetry-acceptance.py`, and a mode that ran nothing could be read as a check that
passed. An adapter runs its mode through the product's own code on the evidence the profile
resolves and answers with the exit codes of the interface: 0 for proved, 1 for one named
substantive rejection and 2 for missing evidence or a harness defect.

`privacy` (R11): the record is created owner-only and its directories private. The check
reads the directory where the profile resolves the record and, on a disposable copy, what
the product's own writers create; it changes no mode.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from lib import config_root
from lib.telemetry import acceptance

PROVED, REJECTED, MISSING = 0, 1, acceptance.MISSING_EVIDENCE


def _mode(value: str) -> int:
    """A mode given on the command line as an octal number, as `chmod` reads one."""
    if not value or len(value) > 4 or set(value) - set("01234567"):
        raise ValueError(f"{value!r} is no mode of four octal digits")
    return int(value, 8)


def private_refusals(root: Path, uid: "int | None", file_mode: int, directory_mode: int) -> list:
    """Why the entries under `root` are not private as stated: one line per fault, each entry
    named by its path from `root` and the root itself by a dot. The entries are read with
    `lstat` alone, so that a link is judged as the link it is and nothing is followed. Every
    entry belongs to `uid` when one is given. A directory has `directory_mode` and a regular
    file `file_mode`. A link is refused, because what it names is not judged. An entry of
    another kind, such as the meter's pipe, is admitted only when its owner alone may use it."""
    refusals: list = []

    def judge(path: Path) -> None:
        name = path.relative_to(root).as_posix()
        try:
            state = os.lstat(path)
        except OSError as err:
            refusals.append(f"{name}: it cannot be read: {err.strerror}")
            return
        mode = stat.S_IMODE(state.st_mode)
        if uid is not None and state.st_uid != uid:
            refusals.append(f"{name}: it is owned by user {state.st_uid}, not by {uid}")
        if stat.S_ISLNK(state.st_mode):
            refusals.append(f"{name}: it is a link, and not a regular file or a directory")
            return
        directory = stat.S_ISDIR(state.st_mode)
        if not (directory or stat.S_ISREG(state.st_mode)):
            if mode & 0o077:
                refusals.append(f"{name}: it is neither a regular file nor a directory, and it is of "
                                f"mode {mode:04o}, not owner-only")
            return
        wanted, called = ((directory_mode, "the private directory mode") if directory
                          else (file_mode, "the owner-only file mode"))
        if mode != wanted:
            refusals.append(f"{name}: its mode is {mode:04o}, not {wanted:04o} ({called})")
        if directory:
            try:
                children = sorted(path.iterdir())
            except OSError as err:
                refusals.append(f"{name}: its entries cannot be read: {err.strerror}")
                return
            for child in children:
                judge(child)

    judge(root)
    return refusals


def _identity(state: os.stat_result) -> tuple:
    """What makes an entry the same at two readings: the file itself, its kind, mode and owner,
    its size and the times of its last write and of its last change."""
    return (state.st_ino, state.st_mode, state.st_uid, state.st_size, state.st_mtime_ns,
            state.st_ctime_ns)


def created_refusals(private: Path, file_mode: int, directory_mode: int) -> list:
    """Why a file the product's writers create under `private` is not owner-only: a spool line
    of the emitter, a scratch record with its side file and an export of it. The files are
    written here by the product's own code and are this process's own, so their owner is not
    read; their modes are judged by the rule the resolved directory is judged by."""
    from lib.telemetry import emit, portability, store

    # The emitter answers with the id of the event it appended, or with nothing when it could not.
    if emit.emit("fixture-privacy", "fixture", {"purpose": "privacy"}) is None:
        raise acceptance.ContractError("the emitter appended no spool line on the disposable copy")
    scratch = private / "scratch.sqlite"
    conn = store.open_scratch(scratch)
    try:
        portability.export(scratch, private / "export.jsonl.gz")
    finally:
        conn.close()
    made = sorted(path.relative_to(private).as_posix() for path in private.rglob("*"))
    spool = emit.spool_path(emit.session_file_stem("fixture-privacy")).name
    for name in (f"spool/{spool}", "scratch.sqlite", "export.jsonl.gz"):
        if name not in made:
            raise acceptance.ContractError(f"the product wrote no {name} on the disposable copy")
    return private_refusals(private, None, file_mode, directory_mode)


def privacy(args) -> "tuple[int, dict]":
    """(R11, j) Owner-only archive files and private directories, including sidecars and the
    spool, where the profile resolves the record. A record or a spool the environment redirects
    elsewhere is refused: the check would then read a copy and not the profile's own. A record
    or its directory that changed while it was read gives stale evidence and is refused as
    well. No mode is changed."""
    base = {"command": "privacy"}
    try:
        file_mode, directory_mode = _mode(args.file_mode), _mode(args.directory_mode)
    except ValueError as err:
        return MISSING, {**base, "ok": False, "diagnostic": f"unrecognized option value: {err}"}
    redirected = {name: os.environ[name] for name in acceptance.ISOLATION_ENV if os.environ.get(name)}
    if redirected:
        return REJECTED, {**base, "ok": False, "redirected": redirected, "diagnostic":
                          "the record or the spool is redirected from the profile's own: " + "; ".join(
                              f"{name} names {value}" for name, value in sorted(redirected.items()))}
    # Where the product itself resolves the record; nothing redirects it here.
    record = config_root.telemetry_db()
    home = record.parent
    report = {**base, "root": str(config_root.agent_home()), "directory": str(home),
              "file_mode": f"{file_mode:04o}", "directory_mode": f"{directory_mode:04o}", "refused": []}
    try:
        first = os.lstat(record)
    except FileNotFoundError as err:
        return MISSING, {**report, "ok": False, "diagnostic": f"missing input: the record cannot be read: "
                                                             f"{record}: {err.strerror}"}
    except OSError:
        first = None  # what lies in the way of the record is named below with the directory
    before = os.lstat(home)
    uid = os.geteuid() if args.owner else None
    with acceptance.OfflineGuard():
        refusals = private_refusals(home, uid, file_mode, directory_mode)
        # Inside the guard the record resolves to the run's private directory.
        private = Path(os.environ["AGENTCTL_TELEMETRY_DB"]).parent
        refusals += [f"created: {line}" for line in created_refusals(private, file_mode, directory_mode)]
    if not stat.S_ISDIR(before.st_mode):
        refusals.append(".: it is not a directory")
    if first is not None and not stat.S_ISREG(first.st_mode):
        refusals.append(f"{record.name}: it is not a regular file")
    try:
        last = os.lstat(record)
    except OSError as err:
        refusals.append(f"{record.name}: it cannot be read: {err.strerror}")
    else:
        if first is not None and _identity(first) != _identity(last):
            refusals.append(f"{record.name}: it changed while it was read; its evidence is stale")
    if _identity(before) != _identity(os.lstat(home)):
        refusals.append(".: it changed while it was read; its evidence is stale")
    if refusals:
        return REJECTED, {**report, "ok": False, "refused": refusals, "diagnostic": refusals[0]}
    return PROVED, {**report, "ok": True, "diagnostic": None}
