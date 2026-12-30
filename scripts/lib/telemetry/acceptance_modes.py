"""The modes of the acceptance command behind the product's own code.

Difficulty removed: the order's final checks and its revised legacy commands each name one
mode of `telemetry-acceptance.py`, and a mode that ran nothing could be read as a check that
passed. An adapter runs its mode through the product's own code on the evidence the profile
resolves and answers with the exit codes of the interface: 0 for proved, 1 for one named
substantive rejection and 2 for missing evidence or a harness defect.

`privacy` (R11): the record is created owner-only and its directories private. The check
reads the directory where the profile resolves the record and, on a disposable copy, what
the product's own writers create; it changes no mode.

`budget` (R8): what recording costs, measured by the product's own bench on private data.
The figures are read against the bounds of the command line from the runs the bench itself
took, which are counted here, and from what each pair the bench really ran was, where one
field at a time is changed to a pair that must not be timed. Each hook emission the bench
made must have left one line of its own in the run's private spool and a finite time: a
percentile lets a failed emission disappear among the others. The commands the bench must
time are named here and not read from the bench's own sequence. The wait of an interactive
path for a lock another holder holds is measured on the run's private record apart from the
whole call that made it: when the product gives up on its own clock, what it asks SQLite to
wait for, and how long each wait lasted in elapsed time, whether it ended in giving up or in
getting the lock, with the moment a lock let go in time was let go at. A reading without one
of these is missing evidence, as is a lock let go only after the product gave up or let go by
then and still not taken by the call, which does not tell a lock let go too late for the call
to see it from a call which does not take one. What was measured and is outside the bound is
refused even where another reading is missing. The bound the command line names is not
widened.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import stat
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from lib import config_root
from lib.telemetry import acceptance, emit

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


# --- budget -------------------------------------------------------------------------------

MINIMUM_HOOK_RUNS = 1000  # the order's number of fresh hook invocations
MINIMUM_PAIRS = 20        # the order's least number of on/off pairs for each valid command
# What a recording child would inherit and what would then be measured is not the recording.
INHERITED = ("AGENTCTL_TELEMETRY_FAULT", "AGENTCTL_TELEMETRY_SYNTHETIC", "AGENT_TELEMETRY_TEST")
LIVE = ("what recording costs inside a session of the working profile while its own recording is on",)
# The ways a pair must not be timed, read from the bench's own rule on a pair it really ran with
# one field changed: (the case, the change of the pair, how the rule names its refusal).
UNTIMABLE = (
    ("a failed command", lambda on, off: ({**on, "cost": (*on["cost"][:2], 2)}, off),
     "exited 2 on the recording-on side: not timed"),
    ("a command that did not reach its node", lambda on, off: ({**on, "node": None}, off),
     "left the bench's session at None, not"),
    ("no positive emission", lambda on, off: ({**on, "rows": []}, off),
     "appended 0 command row(s) of its own"),
    ("a disabled control that recorded", lambda on, off: (on, {**off, "rows": on["rows"]}),
     "row(s) with recording off: not timed"),
)
# (the lock another holder holds, the session whose line waits for it, whether it is the spool's
# replay lock, which the product polls; otherwise it is the record's write lock, for which the
# product asks SQLite to wait)
LOCK_WAITS = (("spool lock", "fixture-budget-spool", True), ("record lock", "fixture-budget-record", False))
# How far the product's own clock has run when its call first attempts a lock, in the reading
# that keeps the machine's delay out of the wait: none, part of a polling step, nearly one and
# several of them.
FIRST_ATTEMPT_MS = (0.0, 0.5, 4.9, 17.0)
# A lock held elsewhere is let go after this time whatever happened, so that a wait which never
# gives up ends its control instead of the run.
LOCK_SAFETY_S = 10.0
# What two times added as floating point numbers may differ from their sum by.
ROUNDING_MS = 1e-6
# Holds the write lock of the record named on the command line from another process, as the
# import holds it, until a line reaches its standard input; then it ends its transaction and
# says on the clock of elapsed time when that ended, which is when its lock ended at the
# latest.
RECORD_HOLDER = ("import sqlite3, sys, time\n"
                 "conn = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)\n"
                 "conn.execute('BEGIN IMMEDIATE')\n"
                 "print('held', flush=True)\n"
                 "sys.stdin.readline()\n"
                 "conn.execute('ROLLBACK')\n"
                 "print(time.perf_counter(), flush=True)\n")
# The session the bench's hook emission is written under, who writes it and the mark its line
# carries, named here and not read from the bench: a bench that emitted under another name, or
# without the mark, would otherwise be read against itself alone.
HOOK_SESSION = "telemetry:bench"
HOOK_SOURCE = "telemetry:recorder"
# The commands the order asks the bench to time, named here and not read from the bench's own
# sequence: a bench that no longer runs one of them would otherwise be read against itself alone.
REQUIRED_COMMANDS = ("status --session telemetry-bench",
                     "classify --session telemetry-bench --title bench")


@contextmanager
def _recording(bench, value: str):
    """While the body runs the recording switch of this process reads `value`; it is put back
    afterwards, also when the body raises."""
    ambient = os.environ.get(bench.OFF_ENV)
    os.environ[bench.OFF_ENV] = value
    try:
        yield
    finally:
        if ambient is None:
            os.environ.pop(bench.OFF_ENV, None)
        else:
            os.environ[bench.OFF_ENV] = ambient


def _watched(bench, call, **arguments) -> "tuple[object, dict]":
    """What `call(**arguments)` on the bench answered and every run it read, counted here: the
    CPU and the elapsed time of each hook emission, the lines each one appended to the spool of
    the bench's hook session, each command run as the bench read it, the state root it ran in
    and what the bench judged of each pair. Nothing is replaced: each counted call is the
    bench's own, and what it returned is what is counted. The lines are read once the child has
    answered: none of what is counted here is inside the time a sample gives."""
    seen = {"hooks": [], "hook_lines": [], "runs": {}, "pairs": {}, "roots": []}
    kept = bench.hook_run, bench.timed_run, bench.pair_excess, bench.fresh
    stream = emit.spool_path(HOOK_SESSION)

    def hook(env):
        try:
            offset = stream.stat().st_size
        except OSError:
            offset = 0
        sample = kept[0](env)
        seen["hooks"].append(sample)
        seen["hook_lines"].append(_lines_after(stream, offset))
        return sample

    def timed(verb, env, registered, base):
        run = kept[1](verb, env, registered, base)
        seen["runs"].setdefault(verb, []).append(run)
        return run

    def pair(verb, on, off):
        excess, failure = kept[2](verb, on, off)
        judged = seen["pairs"].setdefault(verb, {"timed": 0, "refused": 0, "excesses": [], "walls": []})
        if failure:
            judged["refused"] += 1
        else:
            judged["timed"] += 1
            judged["excesses"].append(excess)
            judged["walls"].append(on["cost"][1] - off["cost"][1])
        return excess, failure

    def fresh(registered, base):
        root = kept[3](registered, base)
        seen["roots"].append((str(registered), root))
        return root

    bench.hook_run, bench.timed_run, bench.pair_excess, bench.fresh = hook, timed, pair, fresh
    try:
        return call(**arguments), seen
    finally:
        bench.hook_run, bench.timed_run, bench.pair_excess, bench.fresh = kept


def _nearest_rank(values: list) -> "float | None":
    """The 95th percentile by nearest rank: the least value that leaves at most a twentieth of
    the values above it. None over no value."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(0.95 * len(ordered)), 1) - 1]


def _lines_after(path: Path, offset: int) -> "list | None":
    """The complete lines appended to `path` beyond its first `offset` bytes, each read as the
    JSON it holds; None when the file cannot be read, when a line is no JSON or when the file
    ends in a line a writer has not finished."""
    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read()
    except OSError:
        return None
    if data and not data.endswith(b"\n"):
        return None
    rows = []
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            return None
    return rows


def _own_line(row) -> "str | None":
    """The event id of a spool line that is one live decision of the bench's hook session,
    written by its recorder and marked as the bench's; None for a line of any other kind."""
    if not isinstance(row, dict):
        return None
    fields = row.get("fields")
    if (row.get("session_id") != HOOK_SESSION or row.get("kind") != "decision"
            or row.get("provenance") != "live" or not isinstance(fields, dict)
            or fields.get("source_key") != HOOK_SOURCE or fields.get("bench") is not True):
        return None
    return row.get("event_id") if isinstance(row.get("event_id"), str) and row["event_id"] else None


def _timed(sample) -> bool:
    """Whether a hook emission gave a CPU time and an elapsed time that are both finite numbers."""
    return (isinstance(sample, (tuple, list)) and len(sample) == 2
            and all(type(value) in (int, float) and math.isfinite(value) for value in sample))


def _emissions(seen: dict) -> dict:
    """The hook emissions the bench made, counted call by call: which gave no finite time, which
    appended other than exactly one line of the bench's own and which appended a line whose
    event id an earlier line already carries."""
    untimed, other, repeated, first = [], [], [], set()
    for index, (sample, lines) in enumerate(zip(seen["hooks"], seen["hook_lines"]), 1):
        if not _timed(sample):
            untimed.append(index)
        ids = [_own_line(row) for row in lines or []]
        if len(ids) != 1 or ids[0] is None:
            other.append(index)
            continue
        if ids[0] in first:
            repeated.append(index)
        first.add(ids[0])
    return {"made": len(seen["hooks"]), "timed": len(seen["hooks"]) - len(untimed), "untimed": untimed,
            "own": len(seen["hooks"]) - len(other), "other": other, "distinct": len(first),
            "repeated": repeated}


def emission_refusals(counted: dict) -> list:
    """Why the hook emissions the bench made did not each leave one fresh line of their own in
    the run's private spool. One line names each kind of fault and the first emission that
    shows it. The count of emissions made is judged with the bench's figures, and the time each
    emission gave with its verdict (reading_refusals)."""
    made = counted["made"]
    refusals = []
    if counted["other"]:
        refusals.append(f"{len(counted['other'])} of the {made} hook emission(s) the bench made appended other "
                        f"than one line of its own to the run's private spool; the first is emission "
                        f"{counted['other'][0]}")
    if counted["repeated"]:
        refusals.append(f"{len(counted['repeated'])} line(s) the hook emissions appended carry the event id of an "
                        f"earlier line; the first is emission {counted['repeated'][0]}")
    return refusals


def reading_refusals(result: dict, seen: dict, hook_runs: int, pairs: int, bounds: dict) -> list:
    """Where the bench's figures differ from what the runs it took say, counted here, and where
    a figure is above the bound of the command line. Each percentile is counted again from the
    samples the bench read; each elapsed figure from the elapsed samples, apart from the CPU
    ones. An emission that gave no finite time is a breach whatever the percentile says. The
    bench's own verdict is read against the breaches counted here."""
    refusals, breaches = [], []
    untimed = [index for index, sample in enumerate(seen["hooks"], 1) if not _timed(sample)]
    if untimed:
        breaches.append(f"{len(untimed)} of the {len(seen['hooks'])} hook emission(s) the bench made gave no time; "
                        f"the first is emission {untimed[0]}")
    for field, side, kind in (("hook_p95_ms", 0, "CPU"), ("hook_wall_p95_ms", 1, "elapsed")):
        read = _nearest_rank([sample[side] for sample in seen["hooks"]])
        if result[field] != read:
            refusals.append(f"the bench's {field} is {result[field]}, and the nearest rank of the "
                            f"{kind} time of its {len(seen['hooks'])} hook emission(s) is {read}")
    if result["hook_runs"] != hook_runs or len(seen["hooks"]) != hook_runs:
        refusals.append(f"the bench reports {result['hook_runs']} hook emission(s) and made {len(seen['hooks'])}, "
                        f"where the command line asks for {hook_runs}")
    if not (result["hook_p95_ms"] <= bounds["hook-cpu-ms"]):
        breaches.append(f"the hook emission's p95 is {result['hook_p95_ms']} ms of CPU, above the "
                        f"{bounds['hook-cpu-ms']} ms bound")
    if result["pairs"] != pairs:
        refusals.append(f"the bench reports {result['pairs']} pair(s), where the command line asks for {pairs}")
    names = {" ".join(verb) for verb in seen["pairs"]}
    for name in REQUIRED_COMMANDS:
        if name not in names:
            refusals.append(f"the bench did not run '{name}', which the order asks it to time")
    for verb, runs in seen["runs"].items():
        if len(runs) != 2 * pairs:
            refusals.append(f"the bench ran '{' '.join(verb)}' {len(runs)} time(s), where each of {pairs} pairs "
                            "takes two")
    for verb, judged in seen["pairs"].items():
        name = " ".join(verb)
        if judged["timed"] + judged["refused"] != pairs:
            refusals.append(f"the bench judged {judged['timed'] + judged['refused']} pair(s) of '{name}', "
                            f"where the command line asks for {pairs}")
        if result["refused_pairs"].get(name) != judged["refused"]:
            refusals.append(f"the bench reports {result['refused_pairs'].get(name)} pair(s) of '{name}' it could "
                            f"not time, where it refused {judged['refused']}")
        for field, samples, kind in (("command_excess_p95_ms", judged["excesses"], "CPU"),
                                     ("command_excess_wall_p95_ms", judged["walls"], "elapsed")):
            read = _nearest_rank(samples)
            if result[field].get(name) != read:
                refusals.append(f"the bench's {field} of '{name}' is {result[field].get(name)}, and the nearest "
                                f"rank of the {kind} excess of its {len(samples)} timed pair(s) is {read}")
        if judged["timed"] and judged["timed"] < MINIMUM_PAIRS:
            breaches.append(f"'{name}' has {judged['timed']} timed pair(s), where the order asks for at least "
                            f"{MINIMUM_PAIRS}")
    for name, excess in result["command_excess_p95_ms"].items():
        if not (excess <= bounds["command-cpu-ms"]):
            breaches.append(f"'{name}' adds a p95 of {excess} ms of CPU over its disabled control, above the "
                            f"{bounds['command-cpu-ms']} ms bound")
    for name in set(result["refused_pairs"]) | set(result["command_excess_p95_ms"]) | set(
            result["command_excess_wall_p95_ms"]):
        if name not in names:
            refusals.append(f"the bench reports pairs of '{name}', which it did not run")
    for name, count in result["refused_pairs"].items():
        breaches += [f"'{name}' has a pair the bench could not time"] * count
    runs = sum(len(each) for each in seen["runs"].values())
    roots = seen["roots"]
    if len(roots) != runs:
        refusals.append(f"the bench made {len(roots)} private state root(s) for {runs} command run(s)")
    if len({root for _, root in roots}) != len(roots):
        refusals.append("two command runs of the bench share a private state root")
    if len({registered for registered, _ in roots}) > 1:
        refusals.append("the command runs of the bench are copies of more than one registered state")
    if len(result["failures"]) != len(breaches):
        refusals.append(f"the bench names {len(result['failures'])} failure(s), and {len(breaches)} breach(es) "
                        "are counted here")
    if result["ok"] is not (not breaches):
        refusals.append(f"the bench's verdict ok is {result['ok']} over {len(breaches)} breach(es) counted here")
    return breaches + refusals


def _pair_controls(bench, seen: dict) -> dict:
    """The bench's own rule, asked for each command to time the first pair it timed as that pair
    was and then with one field changed for each way a pair must not be timed. Each answer is
    (the excess, why the pair was not timed) as the rule gives it; None where no timed pair
    stands for the case."""
    controls = {}
    for verb, runs in seen["runs"].items():
        pairs = [(runs[i], runs[i + 1]) for i in range(0, len(runs) - 1, 2)]
        valid = next((pair for pair in pairs if bench.pair_excess(verb, *pair)[1] is None), None)
        cases = {"as it ran": valid}
        cases.update((case, change(*valid) if valid else None) for case, change, _ in UNTIMABLE)
        controls[" ".join(verb)] = {case: bench.pair_excess(verb, *pair) if pair else None
                                    for case, pair in cases.items()}
    return controls


def _control_refusals(controls: dict) -> list:
    """Why the bench's rule timed a pair it must not time, refused a pair it timed in the run,
    or named another reason than the one the changed field stands for."""
    refusals, words = [], {case: reason for case, _, reason in UNTIMABLE}
    for name, cases in controls.items():
        for case, answer in cases.items():
            if answer is None:
                refusals.append(f"'{name}': {case} has no pair the bench timed to stand for it")
            elif case == "as it ran":
                if answer[1] is not None or answer[0] is None:
                    refusals.append(f"'{name}': the pair the bench timed is refused as {answer[1]!r}")
            elif answer[1] is None or answer[0] is not None:
                refusals.append(f"'{name}': {case} is timed at {answer[0]} ms, and not refused")
            elif words[case] not in answer[1]:
                refusals.append(f"'{name}': {case} is refused as {answer[1]!r}, which does not name "
                                f"{words[case]!r}")
    return refusals


def _switch_refusal(switch: dict) -> "str | None":
    """Why the bench's answer to recording switched off around it is not a refusal before its
    first run that names the switch; None where it is."""
    if switch["runs"]:
        return (f"with recording switched off around it the bench made {switch['runs']} run(s)"
                + ("" if switch["refused"] else " and refused nothing"))
    if not switch["refused"]:
        return "with recording switched off around it the bench refused nothing and did not refuse the run"
    if switch["switch"] not in switch["diagnostic"]:
        return (f"the bench refused an environment with recording off as {switch['diagnostic']!r}, and did not "
                "name the switch")
    return None


def _inherited_switch(bench, **arguments) -> dict:
    """The bench's own answer to an environment with recording switched off around it. Each
    source the bench would read a run from is replaced by a count, so nothing is timed and
    nothing records; whether the bench refuses before its first run is what the count says."""
    seen = []
    kept = bench.hook_run, bench.timed_run, bench.command_run

    def hook(env):
        seen.append("hook")
        return 1.0, 1.0

    def timed(verb, env, registered, base):
        seen.append("run")
        return {"cost": (1.0, 1.0, 0), "node": bench.REACHED[verb[0]], "rows": []}

    def command(verb, env, state_root):
        seen.append("command")
        return 1.0, 1.0, 0

    bench.hook_run, bench.timed_run, bench.command_run = hook, timed, command
    try:
        with _recording(bench, "off"):
            try:
                bench.bench(**arguments)
            except ValueError as error:
                switch = {"refused": True, "diagnostic": str(error)}
            else:
                switch = {"refused": False, "diagnostic": None}
    finally:
        bench.hook_run, bench.timed_run, bench.command_run = kept
    switch.update(runs=len(seen), switch=bench.OFF_ENV)
    return switch


def _lock_waits(lock_wait_ms: float) -> list:
    """The waits of the interactive path for a lock another holder holds, each measured on the
    run's private record: the spool's replay lock and the record's write lock, each with one
    line of its own session waiting in the run's private spool."""
    return [_lock_wait(name, session, spool, lock_wait_ms) for name, session, spool in LOCK_WAITS]


def _ended_at(holder: "subprocess.Popen") -> "float | None":
    """When the holder of the record's write lock ended its transaction, as it read that moment
    on the clock of elapsed time once its transaction had ended; None where it did not say."""
    try:
        return float(holder.stdout.readline())
    except ValueError:
        return None


class _LockHeld:
    """A lock of the run's private record held in the role of another holder until `let_go`.
    The spool's replay lock is held by a second descriptor of this process: a lock of a file
    belongs to the descriptor, so the product's own descriptor cannot take it. The record's
    write lock is held by another process, as the import holds it. `let_go` may be called more
    than once and from another thread. Both pipes to the other process are closed once it has
    ended, whether it held the lock and let it go or could not take it. `let_go_at` is when the
    lock was let go at the latest, read on the clock of elapsed time, which reads alike in
    every process of the machine: for the record, as the other process read the moment after
    its transaction ended."""

    def __init__(self, session: str, spool: bool):
        from lib.telemetry import live

        self._mutex, self._let, self._descriptor, self._holder = threading.Lock(), False, None, None
        self._let_go_at = None
        if spool:
            self._descriptor = os.open(live.spool_dir() / f"{session}.lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(self._descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                os.close(self._descriptor)
                self._descriptor = None
                raise
            return
        self._holder = subprocess.Popen([sys.executable, "-c", RECORD_HOLDER, str(config_root.telemetry_db())],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        if self._holder.stdout.readline() != "held\n":
            self._holder.kill()
            self._holder.wait()
            self._close_pipes()
            raise acceptance.ContractError("another holder could not take the write lock of the run's private "
                                           "record")

    def _close_pipes(self) -> None:
        """Close both pipes to the holder. Nothing reads or writes them once it has ended; left
        open, they are closed when the holder is dropped, wherever that is."""
        self._holder.stdin.close()
        self._holder.stdout.close()

    def let_go(self) -> None:
        with self._mutex:
            if self._let:
                return
            self._let = True
            if self._descriptor is not None:
                fcntl.flock(self._descriptor, fcntl.LOCK_UN)
                self._let_go_at = time.perf_counter()
                os.close(self._descriptor)
            elif self._holder is not None:
                try:
                    self._holder.stdin.write("\n")
                    self._holder.stdin.flush()
                except OSError:
                    pass  # the holder has ended, and its lock with it
                try:
                    self._holder.wait(timeout=LOCK_SAFETY_S)
                    # None where the holder ended without saying when its transaction ended: the
                    # lock is let go, and when is not read.
                    self._let_go_at = _ended_at(self._holder)
                finally:
                    # Closed whether the holder ended or not: with its pipe closed it reads an
                    # end and ends.
                    self._close_pipes()

    @property
    def let_go_at(self) -> "float | None":
        """When the lock was let go on the clock of elapsed time; None while it is not let go.
        A second call to `let_go` answers at once, or once the release another call began is
        complete, so that this reads the release which let the lock go."""
        return self._let_go_at


@contextmanager
def _held_elsewhere(session: str, spool: bool, let_go_after_s: "float | None" = None):
    """A lock of the run's private record held elsewhere around the block, which is given the
    holder, and let go when the block ends or, given `let_go_after_s`, that long after the block
    began. It is also let go after LOCK_SAFETY_S whatever happened, so that a wait which never
    gives up ends the block."""
    holder = _LockHeld(session, spool)
    timers = [threading.Timer(LOCK_SAFETY_S, holder.let_go)]
    if let_go_after_s is not None:
        timers.append(threading.Timer(let_go_after_s, holder.let_go))
    for timer in timers:
        timer.start()
    try:
        yield holder
    finally:
        for timer in timers:
            timer.cancel()
        holder.let_go()
        for timer in timers:
            timer.join()


@contextmanager
def _lock_read(first_attempt_delay_s: "float | None" = None):
    """The waits of one call of the interactive path for its locks, read from outside the
    product while the block runs, and written to the dictionary the block is given: how long
    each acquisition of a spool lock and each BEGIN IMMEDIATE took from its entry to its exit,
    on the clock the product reads, and how far into the call the product's own clock then
    stood; and each wait the product asks SQLite for, with how far into the call it was asked,
    on the product's own clock, and how far into the call the product was when it worked that
    wait out, read before the product's own reading of the clock, so that the wait is never
    read as ending later than the deadline it was worked out from. Given `first_attempt_delay_s`,
    the product reads a clock which
    only its sleeps move and which each moves by exactly what it asked, and that much time has
    passed when the call first attempts a lock: the arithmetic of its wait apart from the
    machine's delay. Also written are the moments the call began and ended on the clock of
    elapsed time. What the product is patched with is taken away when the block ends."""
    from lib.telemetry import store

    kept = (store._Deadline, store._acquire_lock, store._begin, store._set_busy, store._clock, store._sleep)
    waits = {"deadline_ms": None, "began": None, "spool": [], "record": [], "busy": [], "worked_out": [],
             "call_began": None, "call_ended": None}
    clock = [0.0]

    class Deadline(kept[0]):
        def __init__(self, seconds=None):
            # The deadline is read from what the product set, not worked out from its constant.
            began = store._clock()
            super().__init__(seconds)
            waits.update(deadline_ms=(self.end - began) * 1000, began=began)
            for name in ("spool", "record", "busy", "worked_out"):
                waits[name].clear()

        def busy_ms(self) -> int:
            # The product reads the clock a moment from now and works the wait out from what it
            # reads. The call's moment is read here, before that, so that the wait it asks for
            # is not read as ending later than the deadline it was worked out from.
            waits["worked_out"].append((store._clock() - waits["began"]) * 1000)
            try:
                return super().busy_ms()
            except BaseException:
                waits["worked_out"].pop()
                raise

    def timed(into: str, function, *arguments):
        began = store._clock()
        try:
            return function(*arguments)
        finally:
            into.append(((store._clock() - began) * 1000, (store._clock() - waits["began"]) * 1000))

    def acquire_lock(spool, deadline):
        if first_attempt_delay_s is not None:
            clock[0] += first_attempt_delay_s
        return timed(waits["spool"], kept[1], spool, deadline)

    def set_busy(conn, ms):
        waits["busy"].append(((store._clock() - waits["began"]) * 1000, ms))
        return kept[3](conn, ms)

    def sleep(seconds: float) -> None:
        # A wait which goes on long after its deadline ends here: the product's boundary answers
        # the call as failed, which the reading refuses, where a wait without an end would
        # turn for ever on a clock that no real time moves.
        clock[0] += seconds
        if clock[0] > waits["deadline_ms"] / 1000 + LOCK_SAFETY_S:
            raise RuntimeError("the interactive path still waits for a lock long after its deadline")

    store._Deadline, store._acquire_lock, store._begin, store._set_busy = (
        Deadline, acquire_lock, lambda conn, deadline: timed(waits["record"], kept[2], conn, deadline), set_busy)
    if first_attempt_delay_s is not None:
        store._clock, store._sleep = (lambda: clock[0]), sleep
    try:
        waits["call_began"] = time.perf_counter()
        yield waits
    finally:
        waits["call_ended"] = time.perf_counter()
        store._Deadline, store._acquire_lock, store._begin, store._set_busy, store._clock, store._sleep = kept


def _lock_call(session: str, first_attempt_delay_s: "float | None" = None, times: "dict | None" = None) -> dict:
    """One call of the interactive path with its waits read: what it answered; how long it
    waited for its locks, from entering each wait to leaving it; how far into the call, on the
    product's own clock, it stood when it left its last wait; each wait it asked SQLite for,
    with how far into the call the product was when it worked that wait out; and, in real
    time, the length of the whole call. The wait is kept apart from the call,
    which is longer by the call's other work. Given `times`, the moments the call began and
    ended on the clock of elapsed time are written to it."""
    from lib.telemetry import store

    with _lock_read(first_attempt_delay_s) as waits:
        answer = store.replay(session)
    left = waits["spool"] + waits["record"]
    if times is not None:
        times.update(began=waits["call_began"], ended=waits["call_ended"])
    return {"answer": answer, "deadline_ms": waits["deadline_ms"],
            "wait_ms": sum(length for length, _ in left),
            "left_waits_at_ms": max((into_call for _, into_call in left), default=0.0),
            "busy": waits["busy"], "worked_out_ms": list(waits["worked_out"]),
            "call_ms": None if first_attempt_delay_s is not None
            else (waits["call_ended"] - waits["call_began"]) * 1000}


def _left_for_later(answer: dict) -> bool:
    """Whether a call answered as it must with the lock held elsewhere: nothing applied, nothing
    failed, nothing torn and the line left for later."""
    return not (answer["failed"] or not answer["deferred"] or answer["inserted"] or answer["superseded"]
                or answer["torn"] or answer["drained"])


def _applied_in_full(answer: dict) -> bool:
    """Whether a call answered as it must with the lock free and one line waiting: that line
    applied, the spool drained and nothing failed or left for later."""
    return (not answer["failed"] and not answer["deferred"] and answer["inserted"] == 1
            and not answer["superseded"] and not answer["torn"] and answer["drained"])


def _lock_wait(name: str, session: str, spool: bool, lock_wait_ms: float) -> dict:
    """The waits of the interactive path for one lock, measured on the run's private record
    with one line of the run's private spool waiting to be applied. The spool's replay lock,
    which the product polls, is read first on the product's own clock with any time passing
    before the first attempt. Each lock is then read in real time: held elsewhere until the
    call gives up; free on the next call, when the line left for later must be applied; and let
    go while a new line's call waits, which must then get the lock and apply the line within the
    bound. Let go in time is let go halfway through the time the product gives up after, as
    read from its call, and no later than halfway through the bound: a process that lets go is
    itself late on a loaded machine, and a lock let go once the call has given up is no control
    of a lock let go in time. The moment the lock is let go is read in elapsed time, so that a
    control which let go too late is told from a call which did not take the lock. A call which
    waits as SQLite is asked to does not look again at every moment, so a lock let go in time
    and still not taken is no proof against the product: it is missing evidence."""
    from lib.telemetry import live, store

    def emit() -> None:
        if live.emit_event(session, "note", "telemetry:acceptance", {"purpose": "lock wait"}) is None:
            raise acceptance.ContractError(f"the emitter appended no line for the {name} control to the run's "
                                           "private spool")

    emit()
    reading = {"lock": name, "session": session, "own_clock": []}
    for delay_ms in FIRST_ATTEMPT_MS if spool else ():
        with _held_elsewhere(session, spool):
            reading["own_clock"].append({"delay_ms": delay_ms, **_lock_call(session, delay_ms / 1000)})
    with _held_elsewhere(session, spool):
        reading["held"] = _lock_call(session)
    reading["after"] = {"answer": store.replay(session)}
    emit()
    gives_up_after_ms = reading["held"]["deadline_ms"]
    let_go_after_ms = min(lock_wait_ms, gives_up_after_ms if _measured(gives_up_after_ms) else lock_wait_ms) / 2
    times = {}
    with _held_elsewhere(session, spool, let_go_after_s=let_go_after_ms / 1000) as holder:
        call = _lock_call(session, times=times)
        holder.let_go()
    reading["released"] = {"let_go_after_ms": let_go_after_ms,
                           "let_go_at_ms": None if holder.let_go_at is None
                           else (holder.let_go_at - times["began"]) * 1000, **call}
    return reading


def _measured(value) -> bool:
    """Whether a reading is a finite number and so the length of something. A reading which is
    not a number, or not finite, is no reading: a wait of NaN is longer than no bound."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _lock_wait_gaps(waits: list) -> list:
    """What the readings of the lock waits leave unmeasured, one line for each: a lock not
    read, a call whose deadline or wait was not read, a call in real time whose length was not
    read, a lock whose moment of being let go was not read, and a lock which was let go while
    a call waited without that being a lock let go in time and taken. That is a lock let go
    only after the time the product gives up after, or one let go by then and still not taken
    by the call, which does not tell a lock let go too late for the call to see it from a call
    which does not take one."""
    gaps = []
    for name, _, spool in LOCK_WAITS:
        wait = next((wait for wait in waits if wait["lock"] == name), None)
        if wait is None:
            gaps.append(f"the {name} was not measured")
            continue
        if spool and not wait["own_clock"]:
            gaps.append(f"the {name} was not measured on the product's own clock")
        for call in (*wait["own_clock"], wait["held"], wait["released"]):
            if not _measured(call["deadline_ms"]):
                gaps.append(f"the deadline of a call waiting for the {name} was not read")
            if not _measured(call["wait_ms"]):
                gaps.append(f"a wait for the {name} has no length")
        for case, held in (("held elsewhere", "held"), ("let go in time", "released")):
            if not _measured(wait[held]["call_ms"]):
                gaps.append(f"the call with the {name} {case} has no length in elapsed time")
        released = wait["released"]
        let_go_at_ms, deadline_ms = released["let_go_at_ms"], released["deadline_ms"]
        if not _measured(let_go_at_ms):
            gaps.append(f"the moment the {name} was let go was not read")
        elif _measured(deadline_ms) and let_go_at_ms > deadline_ms:
            gaps.append(f"the {name} was let go {let_go_at_ms:.3f} ms into the call at the latest, later than the "
                        f"{deadline_ms:g} ms the interactive path gives up after: a lock let go in time was not "
                        "measured")
        elif _measured(deadline_ms) and not _applied_in_full(released["answer"]):
            gaps.append(f"the {name} was let go by {let_go_at_ms:.3f} ms into the call, before the {deadline_ms:g} "
                        "ms the interactive path gives up after, and the call still did not take it: a lock let go "
                        "early enough for the call to take it was not measured")
    return gaps


def _lock_wait_refusals(waits: list, lock_wait_ms: float) -> list:
    """Why the wait of the interactive path for a lock is not within the bound the command
    line names, which is not widened. Read are: the deadline the product gives a call; how
    far into a call, on the product's own clock, it gives up on a lock held elsewhere,
    whatever time passed before its first attempt; each wait it asks SQLite for, which must
    end by the deadline however far into the call it is asked; each wait in elapsed time from
    entering it to leaving it, whether it ends in giving up or in getting the lock; and what
    the call answered with the lock held elsewhere and once it is free, and what it answered
    with its lock let go while it waited, where the line is applied in full or left for later
    and nothing fails. A reading which was not taken is no reading to refuse. The product's own
    clock is read apart from elapsed time: on it a wait is the arithmetic of the product,
    while a process wakes from a sleep later than it asked, and the product keeps room for
    that within the bound."""
    refusals = []
    bound = f"{lock_wait_ms:g} ms bound"
    deadlines = [call["deadline_ms"] for wait in waits
                 for call in (*wait["own_clock"], wait["held"], wait["released"])
                 if _measured(call["deadline_ms"])]
    if deadlines and max(deadlines) > lock_wait_ms:
        refusals.append(f"the interactive path gives up waiting for a lock after {max(deadlines):g} ms, above "
                        f"the {bound}")
    for wait in waits:
        name = wait["lock"]
        for own in wait["own_clock"]:
            if own["left_waits_at_ms"] > lock_wait_ms:
                refusals.append(f"the {name} held elsewhere with {own['delay_ms']:g} ms passing before the "
                                f"first attempt: the interactive path gave up {own['left_waits_at_ms']:.3f} ms "
                                f"into the call on its own clock, above the {bound}")
            if not _left_for_later(own["answer"]):
                refusals.append(f"the {name} held elsewhere on the product's own clock: the interactive path "
                                f"answered {own['answer']}, where nothing is applied and nothing fails")
        held, after, released = wait["held"], wait["after"], wait["released"]
        if not _left_for_later(held["answer"]):
            refusals.append(f"the {name} held elsewhere: the interactive path answered {held['answer']}, where "
                            "nothing is applied and nothing fails")
        if not _applied_in_full(after["answer"]):
            refusals.append(f"the {name} let go after the call gave up: the interactive path answered "
                            f"{after['answer']} on the next call, where the one line left for later is applied "
                            "in full")
        if not (_applied_in_full(released["answer"]) or _left_for_later(released["answer"])):
            refusals.append(f"the {name} let go: the interactive path answered {released['answer']}, where the one "
                            "waiting line is applied in full or left for later and nothing fails")
        for case, call in (("held elsewhere", held), ("let go in time", released)):
            if call["wait_ms"] > lock_wait_ms:
                refusals.append(f"the {name} {case}: the interactive path waited {call['wait_ms']:g} ms for the "
                                f"lock, above the {bound}")
            for into_call_ms, busy_ms in call["busy"]:
                if into_call_ms + busy_ms > lock_wait_ms + ROUNDING_MS:
                    refusals.append(f"the {name} {case}: the interactive path asked SQLite to wait {busy_ms} ms "
                                    f"{into_call_ms:.3f} ms into the call, which ends after the {bound}")
    return refusals


def budget(args) -> "tuple[int, dict]":
    """(R8, k) What recording costs on this machine, measured by the product's own bench on
    private data: 1,000 fresh hook emissions and 20 on/off pairs for each command of the bench's
    sequence, each run on a fresh copy of one registered state. The figures are read against
    the bounds of the command line from the runs the bench itself took. Each way a pair must not
    be timed and a recording switched off around the bench are read from the bench's own rule
    on a pair it really ran. Each hook emission must have left one line of its own in the run's
    private spool and a finite time, read here after each child answered and never inside the
    time it gave. The waits of an interactive path for a lock another holder holds are measured
    on the run's private record. What recording costs inside a session of the working profile is
    live evidence an offline run does not take."""
    options = {"hook_runs": "--hook-runs", "hook_cpu_ms": "--hook-cpu-ms", "pairs": "--pairs",
              "command_cpu_ms": "--command-cpu-ms", "lock_wait_ms": "--lock-wait-ms"}
    asked = {name: getattr(args, name) for name in options}
    report = {"command": "budget", "asked": asked,
              "live_evidence": [{"obligation": obligation, "status": "unavailable"} for obligation in LIVE]}
    # No number of the command line is defaulted: one not given is a missing input.
    problems = [f"{option} is not given" for name, option in options.items() if asked[name] is None]
    problems += [f"{options[name]} {asked[name]} is below the order's {floor}"
                 for name, floor in (("hook_runs", MINIMUM_HOOK_RUNS), ("pairs", MINIMUM_PAIRS))
                 if asked[name] is not None and asked[name] < floor]
    problems += [f"{options[name]} {asked[name]} is no bound above zero"
                 for name in ("hook_cpu_ms", "command_cpu_ms", "lock_wait_ms")
                 if asked[name] is not None and not asked[name] > 0]
    if problems:
        return MISSING, {**report, "ok": False, "refused": problems,
                         "diagnostic": f"unrecognized option value: {problems[0]}"}
    owed = [{"obligation": obligation} for obligation in LIVE]
    if not args.offline:
        return MISSING, {**report, "ok": False, "missing_inputs": owed,
                         "diagnostic": f"missing input: live evidence for budget: {owed[0]['obligation']}"}
    inherited = {name: os.environ[name] for name in INHERITED if os.environ.get(name)}
    if inherited:
        return REJECTED, {**report, "ok": False, "inherited": inherited, "diagnostic":
                          "the bench would inherit " + "; ".join(f"{name}={value!r}" for name, value in
                                                                 sorted(inherited.items()))}
    bench = acceptance.load_script("telemetry-bench")
    arguments = {"hook_runs": args.hook_runs, "pairs": args.pairs, "hook_bound_ms": args.hook_cpu_ms,
                 "command_bound_ms": args.command_cpu_ms}
    with acceptance.OfflineGuard(), _recording(bench, "on"):
        switch = _inherited_switch(bench, **arguments)
        try:
            result, seen = _watched(bench, bench.bench, **arguments)
        except ValueError as error:
            return MISSING, {**report, "ok": False, "switch": switch,
                             "diagnostic": f"the bench refused to run: {error}"}
        except Exception as error:
            return MISSING, {**report, "ok": False, "switch": switch,
                             "diagnostic": f"the bench could not be measured: {type(error).__name__}: {error}"}
        controls = _pair_controls(bench, seen)
        try:
            waits, unmeasured = _lock_waits(args.lock_wait_ms), None
        except acceptance.ContractError:
            raise
        except Exception as error:
            # What the bench measured is still read against its bounds.
            waits, unmeasured = [], f"{type(error).__name__}: {error}"
    bounds = {"hook-cpu-ms": args.hook_cpu_ms, "command-cpu-ms": args.command_cpu_ms}
    emissions = _emissions(seen)
    refusals = (reading_refusals(result, seen, args.hook_runs, args.pairs, bounds)
                + emission_refusals(emissions) + _control_refusals(controls)
                + _lock_wait_refusals(waits, args.lock_wait_ms))
    switch_refusal = _switch_refusal(switch)
    if switch_refusal:
        refusals.append(switch_refusal)
    # A reading which is outside the bound is refused even where another reading is missing;
    # only where nothing measured was refused does a missing reading leave the evidence short.
    gaps = _lock_wait_gaps(waits)
    if gaps or unmeasured:
        if refusals:
            report["unmeasured"] = gaps
        else:
            return MISSING, {**report, "ok": False, "measured": result, "switch": switch, "lock_waits": waits,
                             "diagnostic": f"the lock waits could not be measured: {unmeasured or gaps[0]}"}
    return (REJECTED if refusals else PROVED), {
        **report, "measured": result, "switch": switch, "controls": controls, "lock_waits": waits,
        "emissions": {name: emissions[name] for name in ("made", "timed", "own", "distinct")},
        "refused": refusals, "ok": not refusals, "diagnostic": refusals[0] if refusals else None}
