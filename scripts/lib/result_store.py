"""Content-keyed store of passing test results, for the suite gate (R3 of the landing-speedup plan).

Difficulty removed: a gate run executes every test although most of them depend on files a change
does not touch. The dependency tracer (``scripts/tests/dep_tracer.py``) records what each test read;
this store keeps a PASS together with that list and the gate reuses it when nothing the test read, nor
anything in the environment, has changed.

Key of a stored result: sha256 over the test id; for each recorded dependency its kind, repository-relative
path and content hash (a listed directory by its name set, a probed path by its state); the interpreter
version (``sys.version_info``); the name and version of every distribution importable under the suite's
environment (pytest and pytest-xdist among them); and the git version. ``compute_key`` is pure.

What is stored. ``put`` takes the tracer records of a run in a clean sandbox clone of a committed
candidate; the gate gives it only tests the report shows passing in a full run, and never one the tracer
marked always-rerun (an incompletely traced test). A FAIL is therefore never stored. A test with no
stored pass, or whose recomputed key matches no stored row, always runs.

A row keeps its dependency list as ``[path id, digest id]`` pairs: a path and a digest are stored once
in their own tables, however many rows name them (stored inline, the lists of one full run were
~700 MB, over the store's bound, and the bound's trim then dropped two thirds of the passes).

Lookup. ``lookup`` recomputes, for each wanted test, the key of every stored row (at most
``ROWS_PER_TEST``, newest first) from the dependency list of that row and the *current* contents under
the candidate's sandbox, and reports a hit when it equals the stored key. Equal keys mean identical
inputs, so trying older rows too is sound.

Where it lives. ``<git common dir>/suite-gate/results/store/results.sqlite`` (sqlite3, WAL): the
directory ``results`` is registered with ``gate_retention`` and its one entry ``store`` is evicted as a
whole, least recently used first, within the 2048 MB bound shared with the other kept files. A run
that has the store open when it is evicted keeps writing to the unlinked file, which costs reuse and
never a verdict. ``CORE_RESULT_STORE`` names another database file; the controls use it so the live
store, which the real gate protecting main reads and writes, is never touched by an experiment.

Environment fingerprint. Distributions are listed by a child interpreter started under the suite's
own environment (``fingerprint``), so a distribution on the suite's ``PYTHONPATH`` or user site is
seen exactly as pytest sees it.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zlib
from array import array
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from . import catalogue_key
from . import gate_retention

STORE_ENV = "CORE_RESULT_STORE"
RESULTS_DIR = f"{gate_retention.STORE_DIR}/results"
STORE_ENTRY = "store"
DB_NAME = "results.sqlite"
ROWS_PER_TEST = 3
LOOKUP_CACHE_BYTES = 4 * 1024 * 1024
MAX_STORE_BYTES = 512 * 1024 * 1024
SCHEMA_VERSION = 4
BUSY_TIMEOUT_S = 60
FILE, LISTING, PROBE = "file", "listing", "probe"
KINDS = (FILE, LISTING, PROBE)
SOURCE_RAN, SOURCE_REUSED = "ran", "reused"
ALWAYS_RERUN_META, FAILED_META = "always_rerun", "failed"  # ids the last settled full run could not store, by reason

Dep = tuple[str, str, str]  # (kind, repository-relative path, digest)

FINGERPRINT_CODE = (
    "import importlib.metadata as m, json, subprocess\n"
    "dists = sorted({(str(d.metadata['Name']), str(d.version)) for d in m.distributions()\n"
    "                if d.metadata['Name']})\n"
    "try:\n"
    "    git = subprocess.run(['git', '--version'], capture_output=True, text=True).stdout.strip()\n"
    "except OSError:\n"
    "    git = ''\n"
    "print(json.dumps({'dists': dists, 'git': git}))\n"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS coord (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL, UNIQUE (kind, path));
CREATE TABLE IF NOT EXISTS digest (id INTEGER PRIMARY KEY, value TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS result (
    id INTEGER PRIMARY KEY,
    test_id TEXT NOT NULL,
    key TEXT NOT NULL,
    env TEXT NOT NULL,
    deps BLOB NOT NULL,
    candidate TEXT NOT NULL,
    stored_at REAL NOT NULL,
    last_used REAL NOT NULL,
    duration_s REAL NOT NULL DEFAULT 0,
    catalogue INTEGER NOT NULL DEFAULT 0,
    UNIQUE (test_id, key));
CREATE INDEX IF NOT EXISTS result_by_test ON result (test_id, stored_at);
CREATE INDEX IF NOT EXISTS result_by_env_test ON result (env, test_id, stored_at);
CREATE INDEX IF NOT EXISTS result_by_use ON result (last_used);
"""


@dataclasses.dataclass(frozen=True)
class Environment:
    """What outside the repository decides whether a stored pass still holds."""
    interpreter: str
    distributions: tuple[tuple[str, str], ...]
    git: str

    @functools.cached_property
    def digest(self) -> str:
        return _sha(["environment", self.interpreter, [list(d) for d in self.distributions], self.git])


@dataclasses.dataclass(frozen=True)
class Hit:
    candidate_sha: str
    key: str
    duration_s: float = 0.0


def _sha(parts) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def current_interpreter() -> str:
    """The interpreter component of the key, read from ``sys.version_info`` at call time."""
    return f"{sys.implementation.name} {'.'.join(str(part) for part in tuple(sys.version_info))}"


def suite_python() -> str:
    """Run isolated pytest and its fingerprint with the same venv-local Python."""
    exe = Path(sys.executable)
    if sys.prefix != sys.base_prefix and exe.name == "python" and exe.parent == Path(sys.prefix) / "bin":
        sibling = exe.with_name("python3")
        try:
            if sibling.samefile(exe):
                return str(sibling)
        except OSError:
            pass
    return sys.executable


def _activate_suite_python(entries: list[str]) -> None:
    """Handle a venv launcher in an unactivated shell with only the base Python on PATH."""
    binary = Path(suite_python())
    directory = binary.parent
    if (sys.prefix == sys.base_prefix or binary.name != "python3" or directory != Path(sys.prefix) / "bin"
            or str(directory) in entries or not entries or not all(os.path.isabs(p) for p in entries)):
        return
    path = os.pathsep.join(entries)
    base = Path(sys.base_prefix) / "bin/python3"
    if (shutil.which("python3", path=path) != str(base)
            or any(shutil.which(name, path=path) for name in ("python", "pytest"))):
        return
    try:
        if binary.samefile(base) and os.access(directory / "pytest", os.X_OK):
            entries.insert(0, str(directory))
    except OSError:
        pass


def fingerprint(env: Mapping[str, str] | None = None, timeout_s: int = 120) -> dict:
    """``{"dists": [[name, version], ...], "git": "git version ..."}`` as a child under ``env`` sees them."""
    proc = subprocess.run([suite_python(), "-P", "-c", FINGERPRINT_CODE], capture_output=True, text=True,
                          env=dict(os.environ if env is None else env), timeout=timeout_s)
    if proc.returncode != 0:
        raise RuntimeError(f"cannot fingerprint the environment: {proc.stderr.strip()[-300:]}")
    return json.loads(proc.stdout)


def process_inputs(env: Mapping[str, str]) -> dict[str, str]:
    """Caller-supplied variables inherited by isolated tests, also part of their key."""
    return {k: v for k, v in env.items() if k in {"PATH", "USER", "LOGNAME", "TZ", "LANG"} or k.startswith("LC_")}


def _bundled_rg_dir(p: Path) -> bool:
    release = p.parts[-6:-2] == (".codex", "packages", "app-server-daemon", "releases")
    package = (len(p.parts) >= 5 and p.parts[-5] == "@openai"
               and p.parts[-4].startswith("codex-") and p.parts[-3] == "vendor")
    return p.is_absolute() and p.name == "codex-path" and (release or package)


def _rg_bytes(directory: Path) -> bytes | None:
    """Only snapshot a standalone executable. Leave wrappers and unknown layouts alone."""
    tool = directory / "rg"
    limit = 32 << 20
    try:
        if directory.is_symlink() or os.listdir(directory) != ["rg"] or not os.access(tool, os.X_OK):
            return None
        info = tool.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with os.fdopen(os.open(tool, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            if not os.path.samestat(info, os.fstat(handle.fileno())):
                return None
            data = handle.read(info.st_size + 1)
        end = tool.lstat()
        if (data.startswith(b"\x7fELF") and len(data) == info.st_size
                and os.path.samestat(info, end) and info.st_mtime_ns == end.st_mtime_ns
                and info.st_ctime_ns == end.st_ctime_ns):
            return data
    except OSError:
        pass
    return None


def _stage_rg(source: Path, root: Path) -> str:
    """Freeze the actual PATH entry for the lifetime of this isolated run."""
    contents = _rg_bytes(source)
    if contents is not None:
        directory = root / "suite-rg"
        try:
            directory.mkdir(mode=0o700)
            tool = directory / "rg"
            with tool.open("xb") as handle:
                handle.write(contents)
            tool.chmod(0o500)
            if os.access(tool, os.X_OK):
                return str(directory)
        except OSError:
            pass
    return str(source)


def stabilize_suite_inputs(env: dict[str, str], *, sandbox: Path | None = None) -> None:
    """Prepare a child environment, or its shadow prediction, before fingerprinting.

    Long-running shells accumulate a temporary launcher directory per Codex
    process and stale releases of the bundled rg. Keep the first available
    rg in its original search position. Other tool and stub priorities stand.
    """
    env.pop("LC_TERMINAL", None)
    env.pop("LC_TERMINAL_VERSION", None)
    if env.get("LC_ALL"):
        # A login shell can reset LANG without changing the effective locale.
        env["LANG"] = env["LC_ALL"]
    if "PATH" not in env:
        return
    entries, bundled_rg = [], False
    for raw in dict.fromkeys(env["PATH"].split(os.pathsep)):
        p = Path(raw)
        if (p.is_absolute() and p.parts[-4:-2] == (".codex", "tmp")
                and p.parent.name in ("arg0", "arg0-linux") and p.name.startswith("codex-arg0")):
            continue
        if _bundled_rg_dir(p):
            if bundled_rg or not os.path.isfile(p / "rg") or not os.access(p / "rg", os.X_OK):
                continue
            bundled_rg = True
            if sandbox is not None:
                raw = _stage_rg(p, sandbox)
        entries.append(raw)
    _activate_suite_python(entries)
    if entries:
        env["PATH"] = os.pathsep.join(entries)


def _key_rg(scope: dict[str, str], env: Mapping[str, str] | None) -> None:
    """Key the frozen tool by bytes and position, independent of the random sandbox name."""
    if env is None:
        stabilize_suite_inputs(scope)
    entries = scope.get("PATH", "").split(os.pathsep)
    for i, raw in enumerate(entries):
        path = Path(raw)
        if env is None:
            if not _bundled_rg_dir(path):
                continue
        elif (path.name != "suite-rg" or str(path.parent / "home") != env.get("HOME")
              or str(path.parent / "core") != env.get("CLAUDE_INSTRUCTIONS_REPO")):
            continue
        contents = _rg_bytes(path)
        if contents is not None:
            entries[i] = "<suite-rg>"
            scope["PATH"] = os.pathsep.join(entries)
            scope["suite-rg"] = f"{i}:{hashlib.sha256(contents).hexdigest()}"
        break


def current_environment(fingerprint_: Mapping | None = None, env: Mapping[str, str] | None = None) -> Environment:
    found = fingerprint_ if fingerprint_ is not None else fingerprint(env)
    dists = tuple((str(n), str(v)) for n, v in found["dists"])
    if fingerprint_ is None or env is not None:
        scope = process_inputs(os.environ if env is None else env)
        _key_rg(scope, env)
        dists += (("isolated-inputs-v1", _sha([suite_python(), scope])),)
    return Environment(current_interpreter(), dists, str(found["git"]))


def compute_key(test_id: str, deps: Iterable[Dep], environment: Environment) -> str:
    ordered = sorted((kind, path, digest) for kind, path, digest in deps)
    return _key_from_json(test_id, _encode(ordered), environment)


def _encode(value) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def _key_from_json(test_id: str, ordered_json: bytes, environment: Environment) -> str:
    """Same canonical JSON as _sha(["result", test_id, ordered, environment.digest])."""
    digest = hashlib.sha256(b'["result",' + _encode(test_id) + b',')
    digest.update(ordered_json)
    digest.update(b',"' + environment.digest.encode("ascii") + b'"]')
    return digest.hexdigest()


def deps_of(record: Mapping) -> list[Dep]:
    """The dependency list of one tracer record (``dep_tracer.load_records`` shape), sorted."""
    deps = [(FILE, path, digest) for path, digest in record["files"].items()]
    deps += [(LISTING, path, digest) for path, digest in record["listings"].items()]
    deps += [(PROBE, path, digest) for path, digest in record["probes"].items()]
    return sorted(deps)


class _StagedPasses(Mapping[str, list[Dep]]):
    """Keep each distinct dependency once and spool per-test references before taking the DB lock."""

    def __init__(self, stream):
        self._stream = stream
        self._ids: dict[Dep, int] = {}
        self._deps: list[Dep] = []
        self._rows: dict[str, tuple[int, int]] = {}

    def add(self, test_id: str, deps: Iterable[Dep]) -> None:
        refs = array("I")
        for dep in deps:
            index = self._ids.setdefault(dep, len(self._deps))
            if index == len(self._deps):
                self._deps.append(dep)
            refs.append(index)
        offset = self._stream.seek(0, os.SEEK_END)
        refs.tofile(self._stream)
        self._rows[test_id] = (offset, len(refs))

    def discard(self, test_id: str) -> None:
        self._rows.pop(test_id, None)

    def __getitem__(self, test_id: str) -> list[Dep]:
        offset, count = self._rows[test_id]
        self._stream.seek(offset)
        refs = array("I")
        refs.fromfile(self._stream, count)
        return [self._deps[index] for index in refs]

    def __iter__(self):
        return iter(self._rows)

    def __len__(self) -> int:
        return len(self._rows)


@contextlib.contextmanager
def staged_passes(directory: Path, *, memory_bytes: int = 8 * 1024 * 1024):
    """Spill large batches to a private scratch file, closed even on a broken trace."""
    with tempfile.SpooledTemporaryFile(max_size=memory_bytes, dir=directory) as stream:
        yield _StagedPasses(stream)


def _tracer():
    """scripts/tests/dep_tracer.py, whose digest functions define what a recorded digest means."""
    cached = sys.modules.get("result_store_dep_tracer")
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parents[1] / "tests" / "dep_tracer.py"
    spec = importlib.util.spec_from_file_location("result_store_dep_tracer", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["result_store_dep_tracer"] = module
    spec.loader.exec_module(module)
    return module


def tree_resolver(core_root: str | Path) -> Callable[[str, str], str]:
    """``resolve(kind, path)``: the digest ``path`` (repository-relative) has now under ``core_root``."""
    tracer = _tracer()
    functions = {FILE: tracer.file_digest, LISTING: tracer.listing_digest, PROBE: tracer.probe_digest}
    root = os.fspath(core_root)

    def resolve(kind: str, path: str) -> str:
        return functions[kind](os.path.join(root, path))
    return resolve


def results_dir(common_dir: Path) -> Path:
    return Path(common_dir) / RESULTS_DIR


def store_path(common_dir: Path) -> Path:
    """The database of the gate: ``CORE_RESULT_STORE`` when set, else the live store."""
    override = os.environ.get(STORE_ENV)
    return Path(override) if override else results_dir(common_dir) / STORE_ENTRY / DB_NAME


def check_store_path(common_dir: Path) -> Path:
    """Selected checks share a separate store. They can never populate a landing gate."""
    path = store_path(common_dir)
    if os.environ.get(STORE_ENV):
        return path.with_name(path.name + ".checks")
    return results_dir(common_dir) / "checks" / DB_NAME


class ResultStore:
    def __init__(self, path: str | Path, *, readonly: bool = False):
        self.path = Path(path)
        self.readonly = readonly
        if readonly:
            self._db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
            try:
                if self.get_meta("schema") != str(SCHEMA_VERSION):
                    raise ValueError("unsupported result schema")
            except BaseException:
                self._db.close()
                raise
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, isolation_level=None)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._drop_other_schema()
            self._db.executescript(_SCHEMA)
            self._db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
        self._coord_by_pair: dict[tuple[str, str], int] = {}
        self._pair_by_coord: dict[int, tuple[str, str]] = {}
        self._digest_by_value: dict[str, int] = {}
        self._value_by_digest: dict[int, str] = {}

    def _drop_other_schema(self) -> None:
        """A database of another schema version holds results in a layout this code cannot read: it starts empty."""
        if self._db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() is None:
            return
        row = self._db.execute("SELECT value FROM meta WHERE name='schema'").fetchone()
        if row is not None and row[0] == str(SCHEMA_VERSION):
            return
        for table in ("result", "coord", "digest", "meta"):
            self._db.execute(f"DROP TABLE IF EXISTS {table}")
        self._db.execute("VACUUM")

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "ResultStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _interned(self, deps: Sequence[Dep]) -> list[list[int]]:
        """Each dependency as ``[coordinate id, digest id]``: a path and a digest are kept once, however many rows name them."""
        ids = []
        for kind, path, digest in deps:
            coord = self._coord_by_pair.get((kind, path))
            if coord is None:
                self._db.execute("INSERT OR IGNORE INTO coord (kind, path) VALUES (?, ?)", (kind, path))
                coord = self._db.execute("SELECT id FROM coord WHERE kind=? AND path=?", (kind, path)).fetchone()[0]
                self._coord_by_pair[(kind, path)] = coord
            value = self._digest_by_value.get(digest)
            if value is None:
                self._db.execute("INSERT OR IGNORE INTO digest (value) VALUES (?)", (digest,))
                value = self._db.execute("SELECT id FROM digest WHERE value=?", (digest,)).fetchone()[0]
                self._digest_by_value[digest] = value
            ids.append([coord, value])
        return ids

    def put(self, candidate_sha: str, environment: Environment,
            results: Mapping[str, Sequence[Dep]], now: float | None = None,
            registry: catalogue_key.Registry | None = None,
            durations: Mapping[str, float] | None = None,
            clean_tree: Callable[[str, str], str] | None = None) -> int:
        """Store the passes of one run; returns how many rows were written. The caller filters (PASS only).

        A test of a registered catalogue is keyed and stored on its declared set (``catalogue_key.narrow``)
        at the digests ``clean_tree`` gives: the caller passes the digests it took before the run (the writable tree
        may have changed during it) and leaves out a catalogue whose set changed; without ``clean_tree`` no
        catalogue row is written."""
        stamp = time.time() if now is None else now
        written = 0
        subjects = {i: registry.find(i) for i in results} if registry is not None else {}
        # Adjacent tests from the same file often have identical inputs. Keep
        # only the last encoding, local to this transaction and its interned IDs.
        previous: tuple[list[Dep], bytes, bytes] | None = None
        self._db.execute("BEGIN IMMEDIATE")
        try:
            for test_id in results:
                subject = subjects.get(test_id)
                if subject is not None:
                    if clean_tree is None:
                        continue
                    deps = catalogue_key.narrow(subject, clean_tree)
                else:
                    deps = results[test_id]
                stored_deps = sorted(tuple(dep) for dep in deps)
                if previous is None or previous[0] != stored_deps:
                    previous = (stored_deps, _encode(stored_deps),
                                zlib.compress(_encode(self._interned(stored_deps))))
                _, encoded, blob = previous
                key = _key_from_json(test_id, encoded, environment)
                self._db.execute(
                    "INSERT INTO result (test_id, key, env, deps, candidate, stored_at, last_used, duration_s, catalogue) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (test_id, key) DO UPDATE SET "
                    "candidate=excluded.candidate, stored_at=excluded.stored_at, last_used=excluded.last_used, "
                    "duration_s=excluded.duration_s",
                    (test_id, key, environment.digest, blob, candidate_sha, stamp, stamp,
                     float((durations or {}).get(test_id, 0.0)), int(subject is not None)))
                written += 1
                self._db.execute(
                    "DELETE FROM result WHERE test_id=? AND id NOT IN "
                    "(SELECT id FROM result WHERE test_id=? ORDER BY stored_at DESC, id DESC LIMIT ?)",
                    (test_id, test_id, ROWS_PER_TEST))
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        return written

    def _rows(self, test_id: str, env: str | None = None) -> list[tuple[str, str, bytes, float, float, int]]:
        # A nullable OR predicate prevents SQLite from restricting the seek
        # to this environment before it visits the pages holding dependency blobs.
        where = "test_id=?" if env is None else "test_id=? AND env=?"
        args = (test_id,) if env is None else (test_id, env)
        return self._db.execute(
            "SELECT key, candidate, deps, stored_at, duration_s, catalogue FROM result "
            f"WHERE {where} ORDER BY stored_at DESC, id DESC LIMIT ?",
            (*args, ROWS_PER_TEST)).fetchall()

    def stored_deps(self, blob: bytes) -> list[Dep]:
        """The dependency list stored in one row: each ``[coord id, digest id]`` pair back to (kind, path, digest).

        A missing id is read from its table on demand and only for the ids the row names — the
        coord and digest tables of a long-lived store hold every path and content digest ever
        interned, and loading either whole (the old lazy load) spiked the reading process by the
        table's full size on the first row that named a new id.
        """
        found = []
        for coord, digest in json.loads(zlib.decompress(blob)):
            kind, path = self._coord_pair(coord)
            found.append((kind, path, self._digest_value(digest)))
        return found

    def _coord_pair(self, coord: int) -> tuple[str, str]:
        hit = self._pair_by_coord.get(coord)
        if hit is None:
            row = self._db.execute("SELECT kind, path FROM coord WHERE id=?", (coord,)).fetchone()
            if row is None:
                raise KeyError(coord)
            hit = self._pair_by_coord[coord] = (row[0], row[1])
        return hit

    def _digest_value(self, value: int) -> str:
        hit = self._value_by_digest.get(value)
        if hit is None:
            row = self._db.execute("SELECT value FROM digest WHERE id=?", (value,)).fetchone()
            if row is None:
                raise KeyError(value)
            hit = self._value_by_digest[value] = row[0]
        return hit

    def lookup(self, test_ids: Iterable[str], environment: Environment,
               resolve: Callable[[str, str], str], registry: catalogue_key.Registry | None = None,
               max_catalogue_age_s: float | None = None, now: float | None = None) -> dict[str, Hit]:
        """The tests whose stored row still has its key: the stored dependencies at their current digests.

        A registered catalogue is looked up by its narrowed key, and only from a row stored at most
        ``max_catalogue_age_s`` ago; a hit changes ``last_used`` and never the pass time.
        A narrowed row is never matched without its subject (the registry lost it since the put): the catalogue runs."""
        hits: dict[str, Hit] = {}
        current: dict[tuple[str, str], str] = {}
        asked = time.time() if now is None else now
        # A common conftest yields thousands of byte-identical dependency lists.
        # Share validation only within this lookup. Each row still proves its own key.
        matched: OrderedDict[bytes, bytes] = OrderedDict()
        rejected: set[bytes] = set()
        cache_size = 0

        def cached(kind: str, path: str) -> str:
            if (kind, path) not in current:
                current[(kind, path)] = resolve(kind, path)
            return current[(kind, path)]

        def checked(blob: bytes) -> bytes | None:
            nonlocal cache_size
            fingerprint = hashlib.sha256(blob).digest()
            if fingerprint in rejected:
                return None
            if fingerprint in matched:
                matched.move_to_end(fingerprint)
                return matched[fingerprint]
            verified = []
            for coord, value in json.loads(zlib.decompress(blob)):
                kind, path = self._coord_pair(coord)
                digest = cached(kind, path)
                if digest != self._digest_value(value):
                    rejected.add(fingerprint)
                    return None
                verified.append((kind, path, digest))
            encoded = _encode(sorted(verified))
            if len(encoded) <= LOOKUP_CACHE_BYTES:
                while matched and cache_size + len(encoded) > LOOKUP_CACHE_BYTES:
                    cache_size -= len(matched.popitem(last=False)[1])
                matched[fingerprint] = encoded
                cache_size += len(encoded)
            return encoded

        for test_id in test_ids:
            subject = registry.find(test_id) if registry is not None else None
            declared = compute_key(test_id, catalogue_key.narrow(subject, cached), environment) if subject else None
            for key, candidate, blob, stored_at, duration, catalogue in self._rows(test_id, environment.digest):
                if catalogue and max_catalogue_age_s is not None and asked - stored_at > max_catalogue_age_s:
                    continue
                if declared is not None:
                    if declared == key:
                        hits[test_id] = Hit(candidate, key, duration)
                        break
                    continue
                if catalogue:
                    continue
                nowdeps = checked(blob)
                if nowdeps is not None and _key_from_json(test_id, nowdeps, environment) == key:
                    hits[test_id] = Hit(candidate, key, duration)
                    break
        if hits and not self.readonly:
            self._db.execute("BEGIN IMMEDIATE")
            self._db.executemany("UPDATE result SET last_used=? WHERE test_id=? AND key=?",
                                 [(time.time(), t, h.key) for t, h in hits.items()])
            self._db.execute("COMMIT")
            gate_retention.touch(self.path)
        return hits

    def set_meta(self, name: str, value: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (name, value))

    def get_meta(self, name: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
        return row[0] if row else None

    def count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM result").fetchone()[0]

    def test_ids(self, environment: Environment | None = None) -> list[str]:
        """Candidates only. The test runner still collects every test and validates each hit."""
        if environment is not None:
            return [row[0] for row in self._db.execute(
                "SELECT DISTINCT test_id FROM result WHERE env=? ORDER BY test_id", (environment.digest,))]
        return [row[0] for row in self._db.execute("SELECT DISTINCT test_id FROM result ORDER BY test_id")]

    def in_files(self, files: Iterable[str]) -> list[str]:
        """Only candidate ids. The actual pytest selection determines which ones apply."""
        ids = []
        for path in sorted(set(files)):
            ids.extend(row[0] for row in self._db.execute(
                "SELECT DISTINCT test_id FROM result WHERE test_id>=? AND test_id<? ORDER BY test_id",
                (path + "::", path + ":;")))
        return ids

    def rows_of(self, test_id: str) -> list[dict]:
        return [{"key": key, "candidate": candidate, "deps": self.stored_deps(blob),
                 "stored_at": stored_at, "duration_s": duration}
                for key, candidate, blob, stored_at, duration, _catalogue in self._rows(test_id)]

    def forget(self, test_ids: Iterable[str]) -> int:
        """Delete every stored row of ``test_ids`` (a run that failed them contradicts their stored passes); the count."""
        count = 0
        for test_id in test_ids:
            count += self._db.execute("DELETE FROM result WHERE test_id=?", (test_id,)).rowcount
        return count

    def drop_stale_catalogue_rows(self, max_age_s: float, now: float | None = None) -> int:
        """Delete the catalogue rows stored more than ``max_age_s`` ago (lookup would never reuse them); the count."""
        cutoff = (time.time() if now is None else now) - max_age_s
        cursor = self._db.execute("DELETE FROM result WHERE catalogue=1 AND stored_at < ?", (cutoff,))
        if cursor.rowcount:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._db.execute("VACUUM")
        return cursor.rowcount

    def replace_deps(self, test_id: str, deps: Sequence[Dep], environment: Environment) -> None:
        """Rewrite the newest row of ``test_id`` to stand for ``deps`` (a control forges what a blind tracer stored)."""
        row = self._db.execute(
            "SELECT id, candidate, stored_at FROM result WHERE test_id=? ORDER BY stored_at DESC, id DESC LIMIT 1",
            (test_id,)).fetchone()
        if row is None:
            raise KeyError(test_id)
        self._db.execute("DELETE FROM result WHERE id=?", (row[0],))
        self.put(row[1], environment, {test_id: deps}, now=row[2])

    def trim(self, max_bytes: int = MAX_STORE_BYTES) -> int:
        """Drop the least recently used rows until the database is at most ``max_bytes``; returns rows dropped."""
        dropped = 0
        while self.size_bytes() > max_bytes and self.count():
            cut = max(1, self.count() // 10)
            self._db.execute("DELETE FROM result WHERE id IN (SELECT id FROM result ORDER BY last_used LIMIT ?)",
                             (cut,))
            dropped += cut
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._db.execute("VACUUM")
        return dropped

    def size_bytes(self) -> int:
        return sum(candidate.stat().st_size for suffix in ("", "-wal", "-shm")
                   if (candidate := Path(f"{self.path}{suffix}")).exists())


def copy_store(source: str | Path, target: str | Path) -> None:
    """Copy a database file with its content flushed (a private store for a control)."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not Path(source).is_file():
        return
    with contextlib.closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_S)) as src, \
            contextlib.closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def evict(child: Path) -> None:
    """``gate_retention`` eviction of the one entry of the registered directory: the whole store."""
    shutil.rmtree(child, ignore_errors=True)


def drop_stale(directory: Path) -> None:
    """``gate_retention`` hook, called before any whole entry is evicted: the catalogue passes too old to reuse go first."""
    database = Path(directory) / STORE_ENTRY / DB_NAME
    if database.is_file():
        with ResultStore(database) as store:
            store.drop_stale_catalogue_rows(catalogue_key.max_age_s())


def register() -> None:
    gate_retention.register_store("results", results_dir, evict, stale=drop_stale)


register()
