"""The `history` mode of the acceptance command behind the product's own snapshot, import and reconcile.

Difficulty removed: the order's full frozen import, its reconciliation by original identity, the
count of the fixture's causes and the two-pass slice could be read as passed from the product's
own exit alone, on a record the import itself had written. One path runs them on a private world
whose rows are counted here by hand from the lines the world holds, never from the code under
judgment, and reads what the product answers to each.

The world holds five ledgers, one engine state file and one transcript, timed from now so that
no row of it lies before the retention horizon: a row the world's record lacks is then a loss and
not maintenance. The product's own lookups are resolved to the world. Each reading runs only as
the command line asks it:

- `--full-once`: one frozen copy of every source imports completely, once, into a scratch record
  with the rows the world counts, within the bounds of memory (`--max-rss-mib`) and time
  (`--timeout-s`) the command line gives.
- `--slice-after-pr N`, or `--require-slice` naming no delivery for the slice since the landing of
  the first: the sources written since the landing record of delivery N are copied alone and import
  with a positive first pass into their own record, within the bounds given.
- `--repeat`: a second import of what was imported first adds no row and changes none but the run
  journal. The slice is read twice whatever else is asked, as the order's stage and its final check
  read it; a run that reads no slice repeats the import of the copy.
- `--reconcile`: the product's own import of the live sources builds the world's record, and its
  check-reconcile finds there, under its original id, every row of each frozen import of the run
  (the copy's, the slice's), each source kind checked.
- `--cause-count N`: the record of the import holds N fixture causes, each valid, and each is
  the fixture's own row under its own index.
- `--verify-fixture-identity`: the contract family of that name, as `contracts` runs it.

The landing record of the delivery is read where the order keeps it, in the plans directory, by the
product's own reader: the time the slice is counted from is proven there and not presumed.

These controls hold the readings to what they show. A copy is read as the sources only when it is
byte for byte the source of the world, and a source the world cuts between the product's measure of
it and its copy — after a whole line, inside one, and inside an engine state file — must come back
skipped with the cause and no exit 0: a copy presented as whole would import cleanly with lines
lost. The retention carve-out of the reconcile must be judged at the snapshot's own time: a row
young when the sources were measured and missing from the record is a loss after the check's clock
outlives its window. Bytes written to a live source after its copy are counted apart: neither
expected in the copy nor missed from the record, and a live source since gone or shorter than its
copy is named as unread, never summed as none. An idle repetition changes no row of any table but
the run journal, and the record's causes are read row by row: totals alone pass a changed field.

A reading that finds the product at fault is a rejection (1) naming it. A reading whose input the
stand cannot give is missing evidence (2): an import that did not complete, a copy the product
could not make whole, a landing record the plans directory does not hold, or a bound the stand's
own memory already passes, which leaves the import's own peak unreadable. The readings that need
what it lacks are not read: nothing is imported of a slice whose landing is not on record. The
working profile's own history is live evidence this version does not take, because a full import of
the working sources is a load the order authorizes apart: the mode names each obligation and
answers 2 also when every private reading proved.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import resource
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from lib.telemetry import acceptance
from lib.telemetry.acceptance import load_script
from lib.telemetry.acceptance_history import FAMILIES as HISTORY_FAMILIES

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "history"
# The options of the mode's row: each asks a reading or gives one its input.
OPTIONS = ("cause_count", "full_once", "max_rss_mib", "reconcile", "repeat", "require_slice",
           "slice_after_pr", "timeout_s", "verify_fixture_identity")
# The readings that read the record of the copy's import.
OF_IMPORT = ("full_once", "cause_count")
# The readings, by the name the report keeps them under. `cut_control` and `import` are asked by
# every reading that needs them; the others named apart are asked by an option of another name.
READINGS = ("full_once", "repeat", "reconcile", "cause_count", "slice", "fixture_identity", "cut_control",
            "import", "landing_record")
# The delivery whose landing the slice is counted from when a slice is required and none is named:
# the order's final check asks for the slice since the first delivery, and the order's landing
# records are held in the plans directory under the name of its task.
FIRST_DELIVERY = 1
TASK = "core-telemetry-db"
# Rows each source of the world yields, counted by hand from its lines. The token rows are the
# tokens mode's to count; here the reconcile reads them by message id.
ROWS = {"gate": 2, "decision": 2, "judge": 1, "spawn": 1, "quality": 1, "history": 2, "transcripts": 0}
# The sources written after the landing, by the names their files carry in the world.
LATE_SOURCES = ("T.jsonl", "gate.jsonl")
# Whole seconds by which the world stamps its late sources later than every other file it holds.
LATER_S = 1
# The cuts of the cut control: the source of the world each lands in, and where in its lines
# (whole lines, with their ends). An engine state file is one line.
CUTS = (("after_a_line", "gate", lambda lines: len(lines[0])),
        ("inside_a_line", "gate", lambda lines: len(lines[0]) + len(lines[1]) // 2),
        ("inside_the_state_file", "state", lambda lines: len(lines[0]) // 2))
# The run journal of a record: the `events` rows that tell an import ran, one per import. They
# are the only rows a second import of the same sources may add.
JOURNAL = ("events", "import.run")
# The fixture of the causes, by the stem of its file, and what the record must hold for each of
# its rows: a column of `causes` against the row's field, or against a field of its alignment (no
# row of this fixture has one, so the record holds no reference there).
FIXTURE = "replan_causes_2026_11_03"
KEPT = (("cause_category", ("category",)), ("machinery_induced", ("machinery_induced",)),
        ("mechanism", ("mechanism",)), ("functional_place", ("functional_place",)),
        ("mechanism_basis", ("mechanism_basis",)), ("place_basis", ("place_basis",)),
        ("alignment_session", ("alignment", "session")),
        ("alignment_difficulty_index", ("alignment", "difficulty_index")),
        ("interval_minutes", ("interval_minutes",)), ("interval_unknown", ("interval_unknown",)),
        ("imported", ("imported",)))
# The contract family `--verify-fixture-identity` runs, as `contracts` runs it.
FAMILY = next(family for family in HISTORY_FAMILIES if family.name == "fixture-identity")
# The live evidence of the mode, by the source that would hold it.
LIVE = {"record": "the working record reconciled by original identity with one full frozen import "
                  "of the working sources",
        "import": "that import complete within the bounds of memory and time, on a scratch record",
        "causes": "the causes of the shipped fixture counted in the working record",
        "landing": "the slice since the landing of a delivery, imported twice and reconciled with the "
                   "working record"}
LIVE_WHY = "a full import of the working sources is a load the order authorizes apart; no run of this version starts it"
_clock = time.monotonic


class Unreadable(Exception):
    """The stand cannot give a reading its input: no verdict of the product is read from it."""


def _line(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


def fixture_rows() -> int:
    """How many cause rows the shipped fixture holds, which is how many an import files."""
    from lib.telemetry import align
    path = align.fixture_path(".jsonl")
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


class World:
    """A private profile under `base`: the ledgers, the engine state and the transcript the import
    reads, a landing record and the directories its records go to."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.now = datetime.now(timezone.utc)
        ledgers = base / "ledgers"
        ledgers.mkdir(parents=True)
        self.ledgers = {name: ledgers / f"{name}.jsonl"
                        for name in ("gate", "decision", "judge", "spawn", "quality")}
        self.state_dir, self.projects = base / "engine" / "state", base / "projects"
        self.state = self.state_dir / "R.json"
        self.transcript = self.projects / "p" / "T.jsonl"
        self.landing = base / "landing.json"

    def _at(self, before: float) -> str:
        """An ISO time `before` seconds before the world was made."""
        moment = self.now - timedelta(seconds=before)
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _usage(self, message: str, before: float) -> dict:
        return {"type": "assistant", "timestamp": self._at(before), "sessionId": "T",
                "message": {"id": message, "model": "claude-test", "content": [{"type": "text", "text": "ok"}],
                            "usage": {"input_tokens": 5, "output_tokens": 2, "cache_creation_input_tokens": 0,
                                      "cache_read_input_tokens": 0}}}

    def write(self) -> None:
        at = self._at
        lines = {
            "gate": [{"ts": at(seconds), "session": "R", "gate": gate, "passed": True}
                     for gate, seconds in (("plan", 3600), ("exec", 3540))],
            "decision": [{"ts": at(seconds), "mechanism": "m", "session": "R", "event": event, "decision": "allow"}
                          for event, seconds in (("e", 3590), ("f", 3580))],
            "judge": [{"ts": at(3500), "kind": "call", "source": "R", "judge": "j", "duration": 1.0}],
            "spawn": [{"ts": at(3460), "event": "spawn", "child_session_id": "K", "spawner_session": "R",
                       "kind": "developer"}],
            "quality": [{"session": "Q", "instructions_head": "h1"}]}
        for name, rows in lines.items():
            self.ledgers[name].write_bytes(b"".join(_line(row) for row in rows))
        self.state_dir.mkdir(parents=True)
        self.state.write_text(json.dumps({"session_id": "R", "task_id": "R", "recursion_depth": 0,
                                          "history": [{"ts": at(3600), "event": "start"},
                                                      {"ts": at(3400), "event": "plan"}]}), encoding="utf-8")
        self.transcript.parent.mkdir(parents=True)
        self.transcript.write_bytes(_line(self._usage("m1", 3300)) + _line(self._usage("m2", 3200)))

    def write_late(self, delivery: int) -> None:
        """The sources written since the landing of `delivery`: one gate line and one message. Both
        files are stamped with one whole second later than the other sources and the landing record
        is dated at the earlier of the two writes: a copy taken since it holds exactly what was
        written after the other sources, whatever the clock of the filesystem, and a source written
        at the very moment of the landing. The product reads the time of a record to whole
        milliseconds. A time taken from the files as the filesystem stamped them ends within half a
        microsecond of a write and can name the next millisecond, and the copy then holds nothing
        written at the landing."""
        with open(self.ledgers["gate"], "ab") as handle:
            handle.write(_line({"ts": self._at(60), "session": "R", "gate": "late", "passed": True}))
        with open(self.transcript, "ab") as handle:
            handle.write(_line(self._usage("m3", 30)))
        landed = int(time.time()) + LATER_S
        for path in (self.ledgers["gate"], self.transcript):
            os.utime(path, (landed, landed))
        written = min(path.stat().st_mtime for path in (self.ledgers["gate"], self.transcript))
        self.landing.write_text(json.dumps({"pr": delivery, "head": "1" * 40, "landed_at": datetime.fromtimestamp(
            written, timezone.utc).isoformat()}), encoding="utf-8")

    def write_session(self, session: str, befores) -> None:
        """A transcript of one message for each number of `befores`, written that many seconds
        before the world was made, for the session the ledgers name: once the record holds
        that session's command events, a profile reads them from the record."""
        self.transcript.with_name(f"{session}.jsonl").write_bytes(
            b"".join(_line(self._usage(f"{session}-m{index}", before))
                     for index, before in enumerate(befores, 1)))

    def expected(self, name: str) -> dict:
        """The rows each source yields, as the world counts them, into a record that holds nothing
        yet: of a copy of every source (`copy`), of one taken since the landing (`slice`) and of
        the live sources once the late lines are written (`after_landing`)."""
        counted = dict.fromkeys((*ROWS, "fixture_causes"), 0)
        if name == "copy":
            counted.update(ROWS, fixture_causes=fixture_rows())
        elif name == "slice":
            counted.update(gate=ROWS["gate"] + 1, fixture_causes=fixture_rows())
        else:
            counted.update(ROWS, gate=ROWS["gate"] + 1, fixture_causes=fixture_rows())
        return counted


@contextlib.contextmanager
def _resolved(world: World):
    """The product's own lookups resolve to the world: its ledgers, engine state and projects tree.
    Its canon head is none, so the surface of the instructions is not read."""
    from lib import config_root
    from lib.telemetry import importer, tokens
    sources = {"AGENTCTL_GATE_LOG": str(world.ledgers["gate"]),
               "AGENTCTL_DECISION_LOG": str(world.ledgers["decision"]),
               "AGENTCTL_JUDGE_LEDGER": str(world.ledgers["judge"])}
    with mock.patch.dict(os.environ, sources), \
            mock.patch.object(config_root, "agentctl_state_dir", lambda: world.state_dir), \
            mock.patch.object(config_root, "projects_roots", lambda: [world.projects]), \
            mock.patch.object(config_root, "iter_transcripts",
                              lambda pattern="*/*.jsonl": sorted(world.projects.glob(pattern))), \
            mock.patch.object(importer, "quality_ledger", lambda: world.ledgers["quality"]), \
            mock.patch.object(importer, "spawn_ledger", lambda: world.ledgers["spawn"]), \
            mock.patch.object(importer, "_commit_index", lambda: []), \
            mock.patch.object(tokens, "canon_head", lambda: None):
        yield


@contextlib.contextmanager
def _record(world: World, name: str):
    """The profile's record and spool are `name`'s of the world for the duration of the block."""
    root = world.base / name
    root.mkdir(parents=True, exist_ok=True)
    with mock.patch.dict(os.environ, {"AGENTCTL_TELEMETRY_DB": str(root / "r.sqlite"),
                                      "AGENTCTL_TELEMETRY_SPOOL": str(root / "spool")}):
        yield root / "r.sqlite"


def _import(world: World, sources, live: bool = False) -> dict:
    """The product's own import, of a copy of the sources or (`live`) of the sources themselves,
    into the record the profile names: the stats it reports and the seconds it took."""
    from lib.telemetry import importer
    started = _clock()
    stats = importer.run_import(include_transcripts=True, replay_all_spools=live, sources=sources)
    return {**stats, "elapsed_s": round(_clock() - started, 3)}


def _rows(stats: dict) -> dict:
    return {name: entry["rows"] for name, entry in stats["per_source"].items()}


def _complete(stats: dict, what: str) -> None:
    if not stats["complete"]:
        raise Unreadable(f"{what} did not complete: {stats['errors']} failed and "
                          f"{stats['malformed_lines']} malformed; the product keeps no cause")


def _differ(what: str, stats: dict, expected: dict) -> list:
    """Why the rows the product reports for each source of `expected` are not the world's count.
    A source the product does not name in its report is read as no row."""
    read = _rows(stats)
    return [f"{what}: source {name} reads {read.get(name, 0)} rows where the world counts {count}"
            for name, count in sorted(expected.items()) if read.get(name, 0) != count]


def _read(record: Path, sql: str, args=()) -> list:
    """Rows of `record`, read by a reader of this module and not by the product's: SQLite refuses
    every write through it."""
    from lib.telemetry import store

    conn = store.open_record_readonly(record)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _logical(record: Path) -> dict:
    """Every row of every table of `record`, but the run journal: what the record holds, read after
    an import and again after its repetition. The rows of a table are held in one order whatever
    order the table yields them."""
    tables = [row[0] for row in _read(record, "SELECT name FROM sqlite_master WHERE type = 'table' "
                                             "AND name NOT LIKE 'sqlite_%'")]
    return {table: sorted(_read(record, f'SELECT * FROM "{table}"' + (
        f" WHERE kind != '{JOURNAL[1]}'" if table == JOURNAL[0] else "")), key=repr)
            for table in sorted(tables)}


def _journal(record: Path) -> int:
    return _read(record, f"SELECT COUNT(*) FROM {JOURNAL[0]} WHERE kind = '{JOURNAL[1]}'")[0][0]


def _idle(what: str, held: dict, journal: int, record: Path, second: dict) -> "tuple[list, dict]":
    """Why a second import of the same sources is not idle. No row added is not enough to read: a
    repetition that changes a field of a row already there adds none. So every row of every table
    is compared with what the record held before, the run journal apart, which is what an import
    may write of itself."""
    after = _logical(record)
    written = _journal(record) - journal
    found = []
    added = sorted(name for name, rows in _rows(second).items() if rows)
    if second["rows_added"] or added:
        found.append(f"{what} added {second['rows_added']} rows beyond its run journal: {added}")
    changed = sorted(table for table in set(held) | set(after) if held.get(table) != after.get(table))
    if changed:
        found.append(f"{what} changed the rows of tables {changed}: a record holds after a repetition "
                     "what it held before it")
    return found, {"rows_added": second["rows_added"], "journal_rows_added": written}


def _filed(record: Path) -> "tuple[list, dict]":
    """Why the causes the record holds are not the fixture's rows, read row by row against the
    fixture of this tree. The product's own count judges totals — as many rows, each valid, one
    digest — and passes a record whose rows carry another row's labels, one digest for all, or
    one index twice. Each row is read by the index it names, and must hold that row's fields, the
    digest of the fixture as the tree ships it, and an id of its own."""
    data = (Path(__file__).resolve().parent / "fixtures" / f"{FIXTURE}.jsonl").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    pinned = {row["i"]: row for row in map(json.loads, filter(str.strip, data.decode("utf-8").splitlines()))}
    columns = ", ".join(name for name, _ in KEPT)
    rows = _read(record, f"SELECT fixture_row, fixture_sha256, cause_id, {columns} FROM causes "
                         "WHERE provenance = ?", (f"fixture:{FIXTURE}",))
    filed: dict = {}
    for row in rows:
        filed.setdefault(row[0], []).append(row)
    found, right = [], set()
    once = sorted(index for index, held in filed.items() if len(held) == 1)
    if len(rows) != len(pinned) or once != sorted(pinned):
        found.append(f"the record files {len(rows)} rows of the fixture under {len(filed)} indexes where the "
                     f"fixture has {len(pinned)} rows, one under each of 0..{len(pinned) - 1}")
    for index in once:
        row, want = filed[index][0], pinned.get(index)
        if want is None:
            continue
        others = [name for n, (name, path) in enumerate(KEPT) if row[3 + n] != _at(want, path)]
        if row[1] != digest:
            others.append("fixture_sha256")
        if others:
            found.append(f"row {index} of the fixture is filed with another {', '.join(others)}: the record "
                         f"holds {[row[3 + n] for n, (name, _) in enumerate(KEPT) if name in others]} where the "
                         f"fixture holds {[_at(want, path) for name, path in KEPT if name in others]}")
        else:
            right.add(index)
    observed = {"count": len(rows), "fixture_rows": len(pinned), "digest": digest,
                "rows_at_fault": len(once) - len(right)}
    for name, flagged in (("overrides", lambda row: row["machinery_override"]),
                          ("without_place", lambda row: row["functional_place"] == "none")):
        wanted = [index for index, row in pinned.items() if flagged(row)]
        observed[name] = {"fixture": len(wanted), "record": sum(1 for index in wanted if index in right)}
    return found, observed


def _at(row: dict, path: tuple):
    """The fixture's own value along `path`: `None` where the row has no alignment to read it in."""
    for key in path:
        row = (row or {}).get(key) if isinstance(row, dict) else None
    return row


def _rss_mib() -> float:
    """The greatest resident size of this process so far, as the product's own measure reads it."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _files(directory: Path) -> list:
    """The entries of the product's manifest of a copy."""
    from lib.telemetry import snapshot
    return json.loads((directory / snapshot.MANIFEST).read_text(encoding="utf-8"))["files"]


def _take(world: World, directory: Path, since=None) -> "tuple[int, dict, str]":
    """The product's own `snapshot-sources` into `directory`, of every source or of those written
    since the landing record `since`: its exit code, what it printed and what it named on stderr."""
    argv = ["snapshot-sources", "--out", str(directory)] + (["--since-landing", str(since)] if since else [])
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = load_script("telemetry").main(argv)
    printed = out.getvalue().strip()
    try:
        result = json.loads(printed)
    except ValueError:
        result = {}
    return code, result if isinstance(result, dict) else {}, err.getvalue().strip()


def _snapshot(world: World, directory: Path, since=None) -> list:
    """A whole copy of the world's sources in `directory`, through the product. `Unreadable` when
    the product could not copy a source whole. What it returns is why a copy the product listed
    is not byte for byte the source of the world, which nothing writes during the copy."""
    code, result, why = _take(world, directory, since)
    if code != 0:
        named = ", ".join(entry["error"] for entry in result.get("skipped", []))
        raise Unreadable(f"the product's snapshot-sources exited {code} on the private world: "
                          f"{why or named or 'a source could not be copied'}")
    if result.get("vanished"):
        raise Unreadable(f"a transcript vanished before it was copied: {result['vanished'][0]}")
    found = []
    for entry in _files(directory):
        source, copy = Path(entry["live"]).read_bytes(), (directory / entry["copy"]).read_bytes()
        if copy != source:
            found.append(f"a copy the product listed is not the source of the world: "
                         f"{Path(entry['live']).name} is copied as {len(copy)} of {len(source)} bytes")
    return found


def _cut_control(stand) -> "tuple[list, dict]":
    """The control of the cut, on a world of its own for each cut of `CUTS`: the source is cut
    between the product's measure of it and its copy. A copy of such a source holds less than was
    measured, so the product must skip the source with the cause and exit nonzero, and never list
    it. The cut is placed where the product asks for the free space. That it landed after the
    measure is read from the order of the product's own calls on the source, and what the product
    made of the source from the manifest and the copy it left — never from where the cut was
    placed."""
    from lib.telemetry import snapshot
    world = stand.world
    found, observed = [], {}
    for name, which, place in CUTS:
        cut_world = World(world.base / f"cut-{name}")
        cut_world.write()
        source = cut_world.state if which == "state" else cut_world.ledgers[which]
        lines = source.read_bytes().splitlines(keepends=True)
        cut, held = place(lines), sum(map(len, lines))
        calls, real, real_stat = [], snapshot.shutil.disk_usage, Path.stat

        def ask_then_cut(path, source=source, cut=cut, real=real, calls=calls):
            calls.append("cut")
            with open(source, "r+b") as handle:
                handle.truncate(cut)
            return real(path)

        def noted_stat(path, *args, source=source, calls=calls, real_stat=real_stat, **keywords):
            stat = real_stat(path, *args, **keywords)
            if path == source:
                calls.append(("measure", stat.st_size))
            return stat

        directory = cut_world.base / "copy"
        with mock.patch.object(snapshot.shutil, "disk_usage", ask_then_cut), \
                mock.patch.object(Path, "stat", noted_stat), _resolved(cut_world):
            code, result, _ = _take(cut_world, directory)
        if calls[:1] != [("measure", held)] or calls.count("cut") != 1 or source.stat().st_size != cut:
            raise Unreadable("the stand could not cut a source after the product's measure of it and "
                              "before its copy")
        try:
            entries = _files(directory)
        except (OSError, ValueError):
            entries = []
        cut_source = f"a source cut between its measure and its copy ({cut} of {held} bytes)"
        entry = next((entry for entry in entries if entry["live"] == str(source)), None)
        if entry:
            if (directory / entry["copy"]).stat().st_size == held:
                raise Unreadable("the cut came after the product had copied the source: no copy was cut")
            found.append(f"{cut_source} is listed as copied, of {entry['size']} bytes: {name}")
            continue
        named = [entry["error"] for entry in result.get("skipped", []) if entry["live"] == str(source)]
        if named and code:
            observed[name] = {"cut": cut, "of": held, "exit": code, "named": named[0]}
        else:
            found.append(f"{cut_source} is {'named skipped while snapshot-sources exits 0' if named else 'neither listed as copied nor named skipped'}: {name}")
    return found, observed


def _first_import(stand) -> dict:
    """The product's import of the copy into the scratch record, with the stand's own peak memory
    read before it: the bounds of a full import are read beside that."""
    before = _rss_mib()
    stats = _import(stand.world, stand.copy)
    return {**stats, "stand_rss_mib": round(before, 1)}


def _apart(before: float, asked: dict, what: str) -> None:
    """Raise unless the import's own peak memory can be read apart: the memory the process held
    before the import is the peak the product measures after it, when that was already past the
    bound."""
    bound = asked["max_rss_mib"]
    if bound is not None and before > bound:
        raise Unreadable(f"the stand's own memory already passes the bound: {before:.1f} MiB of {bound} MiB "
                          f"before {what}, so the import's own peak cannot be read apart")


def _beyond(imported: dict, asked: dict, what: str) -> list:
    """Why an import passes the bounds of memory and time the command line gives. A bound no option
    gave is none."""
    found = []
    if asked["max_rss_mib"] is not None and imported["peak_rss_mib"] > asked["max_rss_mib"]:
        found.append(f"{what}: the import's peak RSS {imported['peak_rss_mib']} MiB passes the bound "
                     f"{asked['max_rss_mib']} MiB")
    if asked["timeout_s"] is not None and imported["elapsed_s"] > asked["timeout_s"]:
        found.append(f"{what}: the import took {imported['elapsed_s']} s where the bound is "
                     f"{asked['timeout_s']} s")
    return found


def _full_once(stand) -> "tuple[list, dict]":
    """The reading of `--full-once`: the one import of the copy lies within the bounds the command
    line gives. The order reads the full source once and shows a second pass on the slice."""
    first, asked = stand.first, stand.asked
    _apart(first["stand_rss_mib"], asked, "the import of the copy")
    found = _beyond(first, asked, "the import of the copy")
    return found, {"peak_rss_mib": first["peak_rss_mib"], "elapsed_s": first["elapsed_s"]}


def _repeat(stand) -> "tuple[list, dict]":
    """The reading of `--repeat`: a second import of what the run imported first adds no row and
    changes no row but the run journal. The slice is always read twice; a run that reads no slice
    repeats the import of the copy."""
    sliced = stand.delivery is not None
    name, what, sources = (("slice", "the second import of the slice", stand.directory) if sliced else
                           ("scratch", "the second import of the copy", stand.copy))
    with _record(stand.world, name) as record:
        held, journal = _logical(record), _journal(record)
        second = _import(stand.world, sources)
        _complete(second, what)
        found = _idle(what, held, journal, record, second)[0]
    return found, {"rows_added": second["rows_added"]}


def _landing_record(stand) -> "tuple[list, dict]":
    """The landing record of the delivery the slice is counted since, as the plans directory of the
    order holds it and as the product's own reader reads the time of it. Which delivery bounds the
    slice is the order's; that a record of its landing exists is read here and not presumed."""
    from lib import config_root
    from lib.telemetry import phases
    record = config_root.plans_dir() / f"{TASK}.landed-pr{stand.delivery}.json"
    try:
        landed = phases._ms(load_script("telemetry")._read_json_file(str(record), "landed_at"))
    except FileNotFoundError:
        raise Unreadable(f"the plans directory holds no landing record of delivery {stand.delivery}: "
                          f"{record.name} is not there") from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Unreadable(f"{record.name} is no landing record the product reads: "
                          f"{type(error).__name__}: {error}") from error
    if landed is None:
        raise Unreadable(f"{record.name} names no time of landing the product reads")
    return [], {"record": record.name, "landed_ms": landed}


def _reconciled(scratch: Path, sources: Path, what: str) -> "tuple[list, dict]":
    """What the product's own check-reconcile of `scratch`, an import of `sources`, finds against
    the record the profile names: why it is no reconciliation, and the product's report."""
    from lib.telemetry import reconcile, snapshot
    try:
        code, result = reconcile.check(scratch, sources)
    except (reconcile.ReconcileInputError, OSError, ValueError) as error:
        raise Unreadable(f"the product's check-reconcile could not read {what}: {error}") from error
    kinds = result["kinds"]
    found = [f"{what}: {detail['missing']} rows of the scratch import of source kind {kind} are missing "
             f"from the record" for kind, detail in sorted(kinds.items()) if detail["missing"]]
    unchecked = sorted(kind for kind, detail in kinds.items() if not detail["checked"])
    if unchecked:
        found.append(f"{what}: source kinds {unchecked} had no row checked")
    started = json.loads((sources / snapshot.MANIFEST).read_text(encoding="utf-8"))
    if result["retention_now"] != (started.get("started_at") or started.get("taken_at")):
        found.append(f"{what}: the retention horizon is judged at {result['retention_now']}, not at the "
                     "snapshot's time")
    if code and not found:
        found.append(f"{what}: the product's check-reconcile exited {code}")
    return found, result


def _reconcile(stand) -> "tuple[list, dict]":
    """The live sources build the world's record and each frozen import of the run is reconciled
    with it: the copy's, the slice's, each row under the id its source gave it. One gate line is
    written to a live source after the copies, as a session would: it is later data, which the
    check counts apart and neither expects in a copy nor misses in the record, and no live source
    is named as of a size the check cannot take. The line is taken off again, so the readings that
    follow count the world as they wrote it."""
    world = stand.world
    frozen = [entry for entry in (("copy", "import", stand.scratch, stand.copy, "the import of the copy"),
                                  ("slice", "slice", stand.directory / "r.sqlite", stand.directory,
                                   "the import of the slice")) if stand.readings[entry[1]]["asked"]]
    with _record(world, "record"):
        live = _import(world, None, live=True)
        _complete(live, "the import of the live sources")
        found = _differ("the import of the live sources", live,
                        world.expected("after_landing" if stand.delivery is not None else "copy"))
        later = _append_gate_line(world)
        try:
            read = [(_reconciled(scratch, sources, what), _later(sources))
                    for _, _, scratch, sources, what in frozen]
        finally:
            with open(world.ledgers["gate"], "r+b") as handle:
                handle.truncate(handle.seek(0, os.SEEK_END) - later)
    observed = {}
    for (name, _, _, _, what), ((lost, result), (written, unread)) in zip(frozen, read):
        if (result["later_bytes"], sorted(result["later_unknown"])) != (written, sorted(unread)):
            found.append(f"check-reconcile reads {result['later_bytes']} bytes written after the snapshot of "
                         f"{what} and {len(result['later_unknown'])} live sources of a size it cannot take, "
                         f"where the sources show {written} and {unread or 'none'}")
        found += lost
        observed[name] = {"later_bytes": result["later_bytes"], "later_unknown": len(result["later_unknown"]),
                          "kinds": {kind: detail["checked"] for kind, detail in result["kinds"].items()}}
    return found, {"live_rows": _rows(live), "reconciled": observed}


def _later(directory: Path) -> "tuple[int, list]":
    """What the live sources themselves show past their copies in `directory`, read here and not
    through the product: the bytes written since the copy, and the sources gone or shorter than
    their copy, of a later size no reading can take."""
    later, unread = 0, []
    for entry in _files(directory):
        try:
            size = Path(entry["live"]).stat().st_size
        except OSError:
            unread.append(entry["live"])
            continue
        if size < entry["size"]:
            unread.append(entry["live"])
        else:
            later += size - entry["size"]
    return later, unread


def _append_gate_line(world: World) -> int:
    line = _line({"ts": world._at(1), "session": "R", "gate": "later", "passed": True})
    with open(world.ledgers["gate"], "ab") as handle:
        handle.write(line)
    return len(line)


def _causes(stand) -> "tuple[list, dict]":
    from lib.telemetry import importer
    with _record(stand.world, "scratch") as record:
        result = importer.check_fixture_causes(stand.asked["cause_count"])
        found, observed = _filed(record)
    if not result["ok"]:
        found.insert(0, f"the product's own count of the fixture's causes in the record of the import is not met: "
                        f"{result['count']} of {result['expected']}, {result['invalid']} invalid, "
                        f"{result['fixtures']} fixtures")
    return found, {**observed, "product": result}


def _slice(stand) -> "tuple[list, dict]":
    """The first pass of the slice: the sources the world wrote since the landing record of the
    delivery are copied alone through the product and import, into a record of their own, with
    the rows the world counts and within the bounds given. That record is what the second pass
    repeats and the reconcile reads."""
    world, directory = stand.world, stand.directory
    world.write_late(stand.delivery)
    found = _snapshot(world, directory, since=world.landing)
    held = sorted(Path(entry["live"]).name for entry in _files(directory))
    if held != sorted(LATE_SOURCES):
        found.append(f"the copy taken since the landing holds {held} where the world wrote "
                     f"{sorted(LATE_SOURCES)} after it")
    before = _rss_mib()
    with _record(world, "slice"):
        first = _import(world, directory)
    _complete(first, "the first import of the slice")
    _apart(before, stand.asked, "the first import of the slice")
    found += _differ("the first import of the slice", first, world.expected("slice"))
    found += _beyond(first, stand.asked, "the first import of the slice")
    return found, {"files": held, "first_import_rows_added": first["rows_added"],
                   "peak_rss_mib": first["peak_rss_mib"], "elapsed_s": first["elapsed_s"]}


def _import_the_copy(stand) -> "tuple[list, dict]":
    """The reading the others of a record start from: the product's copy of every source is the
    world's sources byte for byte, and its import of the copy into a scratch record is complete
    and yields the rows the world counts."""
    found = _snapshot(stand.world, stand.copy)
    with _record(stand.world, "scratch"):
        stand.first = _first_import(stand)
    _complete(stand.first, "the import of the copy")
    return found + _differ("the import of the copy", stand.first, stand.world.expected("copy")), {
        "rows": _rows(stand.first), "stats": {name: value for name, value in stand.first.items()
                                             if name != "per_source"}}


class _Stand:
    """The private world while its readings are taken: what they found, what the stand could not
    give, and the import of the copy that the readings of a record start from."""

    def __init__(self, world: World, asked: dict, readings: dict) -> None:
        self.world, self.asked, self.readings = world, asked, readings
        self.delivery = _delivery(asked)
        self.found: "list[str]" = []
        self.unreadable: "list[str]" = []
        self.copy = world.base / "copy"
        self.scratch = world.base / "scratch" / "r.sqlite"
        self.directory = world.base / "slice"
        self.first: dict = {}

    def read(self) -> None:
        self.reading("landing_record", _landing_record)
        self.reading("cut_control", _cut_control)
        self.reading("import", _import_the_copy)
        self.reading("full_once", _full_once, needs=("import",))
        self.reading("slice", _slice, needs=("landing_record",))
        self.reading("repeat", _repeat, needs=("slice",) if self.delivery is not None else ("import",))
        self.reading("reconcile", _reconcile, needs=self.frozen())
        self.reading("cause_count", _causes, needs=("import",))

    def frozen(self) -> "tuple[str, ...]":
        """The readings whose frozen import the reconcile reads: each asked one."""
        return tuple(name for name in ("import", "slice") if self.readings[name]["asked"])

    def reading(self, name: str, work, needs: "tuple[str, ...]" = ()) -> None:
        read_one(self, name, work, needs)


def read_one(stand, name: str, work, needs: "tuple[str, ...]" = ()) -> None:
    """One asked reading of a stand, through the product's own path. A reading reads what other
    readings proved — the record of an import, a copy, a merged record — and is not read until
    they are. The stand holds `readings` by name, and collects what was found and what it could
    not read."""
    entry = stand.readings[name]
    if not entry["asked"]:
        return
    unproved = [f"{needed} was not proved: {stand.readings[needed].get('why') or '; '.join(stand.readings[needed]['found'])}"
                for needed in needs if stand.readings[needed]["status"] != "proved"]
    if unproved:
        entry.update(status="not read", why=f"it reads what an earlier reading did not prove: {unproved}")
        return
    try:
        found, observed = work(stand)
    except Unreadable as error:
        stand.unreadable.append(f"{name}: {error}")
        entry.update(status="unreadable", why=str(error))
        return
    except Exception as error:  # a path that raised gave no reading
        stand.unreadable.append(f"{name}: {_raised(error)}")
        entry.update(status="unreadable", why=_raised(error))
        return
    stand.found += found
    entry.update(status="rejected" if found else "proved", found=found, observed=observed)


# The modules whose raise is a stand's own and not the product's: this mode's stand and the
# stand of the portability mode, which reads its world by the same step.
STAND_FILES = frozenset({"acceptance_sources.py", "acceptance_portability.py"})


def _raised(error: BaseException) -> str:
    """What a reading raised and whose path raised it — the product's, or a stand's own — so
    that a fault of the stand is not laid to the product."""
    frames = traceback.extract_tb(error.__traceback__)
    own = frames and Path(frames[-1].filename).name in STAND_FILES
    return f"{'the stand' if own else 'the product'} raised {type(error).__name__}: {error}"


def _delivery(asked: dict):
    """The delivery whose landing the slice is counted from, or `None` where no slice is asked."""
    if asked["slice_after_pr"] is not None:
        return asked["slice_after_pr"]
    return FIRST_DELIVERY if asked["require_slice"] else None


def option_refusals(asked: dict) -> list:
    """Why the options as given are no ask the mode can run. The bounds of a full import are inputs
    the command line gives and the mode puts no default in their place. A required slice that names
    no delivery is the slice since the first: the order's own boundary, and no missing input."""
    refused = []
    for name, what in (("max_rss_mib", "memory"), ("timeout_s", "time")):
        option = "--" + name.replace("_", "-")
        if asked[name] is None:
            if asked["full_once"]:
                refused.append(f"missing input: --full-once bounds no {what}: {option} is not given")
        elif asked[name] <= 0:
            refused.append(f"unrecognized option value: {option} {asked[name]} is no positive number")
    if asked["cause_count"] is not None and asked["cause_count"] <= 0:
        refused.append(f"unrecognized option value: --cause-count {asked['cause_count']} is no count of causes")
    if asked["slice_after_pr"] is not None and asked["slice_after_pr"] <= 0:
        refused.append(f"unrecognized option value: --slice-after-pr {asked['slice_after_pr']} is no delivery")
    return refused


def owed_rows() -> list:
    """The live evidence this version of the mode cannot take, one row per obligation."""
    return [{"source": source, "obligation": obligation, "status": "unavailable", "why": LIVE_WHY}
            for source, obligation in LIVE.items()]


def _asked(asked: dict) -> dict:
    """The readings of one run: each is asked by its own option or by every reading that needs it.
    The slice asks for the landing record and for the second pass; the readings of a record, and
    where no slice is read the reconcile and the second pass, ask for the import of the copy; each
    reading of a copy asks for the cut control."""
    world = {"full_once": asked["full_once"], "reconcile": asked["reconcile"],
             "cause_count": bool(asked["cause_count"]), "slice": _delivery(asked) is not None,
             "repeat": asked["repeat"] or _delivery(asked) is not None}
    copy = any(asked[name] for name in OF_IMPORT) or (not world["slice"] and (asked["reconcile"] or asked["repeat"]))
    asked_names = {**world, "import": copy, "cut_control": copy or any(world.values()),
                   "landing_record": world["slice"], "fixture_identity": asked["verify_fixture_identity"]}
    return {name: {"asked": asked_names[name], "status": "not asked", "found": []} for name in READINGS}


def history(args) -> "tuple[int, dict]":
    """The mode's exit code and report. Every asked reading runs through the product's own path on
    the private world: one that finds the product at fault exits 1 naming it, one the stand cannot
    give exits 2. The working profile's history is not read in this version, so a run in which
    nothing was found exits 2 and names the live evidence it owes."""
    asked = {name: getattr(args, name) for name in OPTIONS}
    owed = owed_rows()
    report = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked,
              "live_evidence": owed, "readings": _asked(asked)}
    refused = option_refusals(asked)
    if refused:
        return MISSING, {**report, "ok": False, "refused": refused, "diagnostic": refused[0]}
    found, unreadable = read_family(report["readings"]["fixture_identity"], FAMILY, "fixture_identity") \
        if asked["verify_fixture_identity"] else ([], [])
    world_read = any(entry["asked"] for name, entry in report["readings"].items()
                     if name not in ("fixture_identity", "landing_record"))
    if world_read:
        with acceptance.OfflineGuard(), tempfile.TemporaryDirectory(prefix="telemetry-history-") as base:
            world = World(Path(base))
            world.write()
            with _resolved(world):
                stand = _Stand(world, asked, report["readings"])
                stand.read()
            found += stand.found
            unreadable += stand.unreadable
    if found:
        return REJECTED, {**report, "ok": False, "refused": found, "diagnostic": found[0]}
    if unreadable:
        return MISSING, {**report, "ok": False, "unreadable": unreadable, "diagnostic": unreadable[0]}
    return MISSING, {**report, "ok": False, "missing_inputs": owed,
                      "diagnostic": f"missing input: live evidence for history: {owed[0]['obligation']}"}


def read_family(entry: dict, family, name: str) -> "tuple[list, list]":
    """One contract family, as `contracts` runs it, alone under its own flag: what it found
    and what could not be read. The history mode reads the fixture identity so; the portability
    mode its three families."""
    entry["asked"] = True
    try:
        code, run = acceptance.run_guarded(acceptance.Spec(**{family.flags[0]: True}), (family,))
    except Exception as error:  # the harness itself gave no verdict
        entry.update(status="unreadable", why=str(error))
        return [], [f"{name}: the harness raised {type(error).__name__}: {error}"]
    if code == REJECTED:
        entry.update(status="rejected", found=[run["diagnostic"]])
        return [run["diagnostic"]], []
    if code != PROVED:
        entry.update(status="unreadable", why=run["diagnostic"])
        return [], [f"{name}: {run['diagnostic']}"]
    entry.update(status="proved", families=run["families"])
    return [], []
