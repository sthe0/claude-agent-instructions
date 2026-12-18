"""The narrowed result key of a registered mutation catalogue (stage 13 of the landing-speedup plan).

Difficulty removed: a catalogue test copies the whole ``scripts/`` tree into a scratch directory, so the
dependency tracer records every file there and any edit of the repository reruns the catalogue, though what
decides its verdict is far smaller: the files its mutants rewrite and the tests that must kill them.

``scripts/tests/mutation_catalogues.toml`` registers a catalogue: its module, and the in-suite tests that run it.
The result key of a registered test is taken over the declared set, never over what a run happened to read:

  - the files the module rewrites (its own ``rewritten_files()``),
  - the catalogue module and its static import closure,
  - the in-suite test files and the files of the tests the module names (``named_tests()``), with their
    static import closure,
  - pytest configuration and the static import closure of the shared conftest files,
  - the repository files any of those files names by a literal path (string constants of their syntax trees),
  - for child pytest, discovery listings and package and virtual environment markers.

``narrow`` is the one function ``ResultStore.put`` and ``ResultStore.lookup`` both use: digests from the
clean candidate tree at put, from the candidate's tree at lookup. A test the registry does not name, a catalogue
whose module cannot be resolved, one whose test files cannot be scanned and one whose named test is not
defined where its id says are not narrowed: they run whenever the full key differs.

A catalogue pass older than ``suite-gate-catalogue-max-age-h`` (config.md) is never reused: what the declared set
cannot see (what rewritten code calls at runtime) ages out within a day. A run that fails a catalogue deletes
its stored passes.

``CORE_CATALOGUE_KEY_EXCLUDE`` (a repository-relative path) removes one path from every set. It exists
for the negative control of the scenario that proves the set holds every rewritten file; the gate
refuses to start with it set unless its result store is a private copy (``control_refusal``).
"""
from __future__ import annotations

import ast
import dataclasses
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

REGISTRY_PATH = "scripts/tests/mutation_catalogues.toml"
EXCLUDE_ENV = "CORE_CATALOGUE_KEY_EXCLUDE"
MAX_AGE_KEY = "suite-gate-catalogue-max-age-h"
DEFAULT_MAX_AGE_H = 24
RESOLVE_TIMEOUT_S = 120
MAX_LITERAL_CHARS = 300
VCS_DIR = ".git"
SEARCH_DIRS = ("scripts/tests", "scripts/lib", "scripts")

FILE = "file"
LISTING = "listing"
PROBE = "probe"
PYTEST_DIRS = frozenset({".", "scripts", "scripts/tests", "scripts/tests/dep_tracer_site"})
PYTEST_CONFIGS = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "tox.ini", "setup.cfg", "setup.py",
                  "conftest.py", "__init__.py")
DISCOVERY_MARKERS = ("__init__.py", "pyvenv.cfg", "conda-meta/history")
IGNORED_NAMES = ("__pycache__", ".pytest_cache")  # excluded from dep_tracer.listing_digest
Dep = tuple[str, str, str]

_RESOLVE_CODE = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "module = __import__(sys.argv[2])\n"
    "print(json.dumps({'rewritten': list(module.rewritten_files()), 'named': list(module.named_tests())}))\n"
)


@dataclasses.dataclass(frozen=True)
class Subject:
    """One registered catalogue: the in-suite tests that run it, the declared file set its verdict depends on,
    and the tests that kill its mutants. ``rewritten``, ``module_closure``, ``named_closure`` and ``literal``
    are the parts of ``paths`` by origin."""
    name: str
    tests: tuple[str, ...]
    paths: frozenset[str]
    named: tuple[str, ...]
    rewritten: frozenset[str] = frozenset()
    module_closure: frozenset[str] = frozenset()
    named_closure: frozenset[str] = frozenset()
    literal: frozenset[str] = frozenset()
    listings: frozenset[str] = frozenset()
    probes: frozenset[str] = frozenset()

    def _covered(self, path: str, digest: str, probe: bool) -> bool:
        if path in self.paths or path in self.probes or (digest == "dir" and path in self.listings):
            return True
        item = Path(path)
        if any(part in IGNORED_NAMES for part in item.parts):
            return False
        parent = item.parent.as_posix()
        if digest == "absent" and parent in self.listings:
            return True
        if probe:
            # Pytest stats each name in the collected directories. Actual file reads
            # still need individual keys. A new child directory adds its marker keys.
            if parent in PYTEST_DIRS:
                return True
            if digest == "absent":
                for marker in DISCOVERY_MARKERS:
                    child = path.removesuffix("/" + marker)
                    if child != path and Path(child).parent.as_posix() in self.listings:
                        return True
        return False

    def permits_trace(self, record: Mapping) -> bool:
        """Child pytest catalogues may narrow discovery, never an unexplained read or process."""
        if not self.listings:
            return True
        allowed = {"repo-wide-listing"}
        if self.name == "dashboard-model":
            allowed.add("dynamic-import")  # the plugin wraps each declared model target by name
        if set(record["always_rerun"]) - allowed or set(record["listings"]) - self.listings:
            return False
        return (all(self._covered(path, digest, False) for path, digest in record["files"].items())
                and all(self._covered(path, digest, True) for path, digest in record.get("probes", {}).items()))

    def uncovered(self, rewritten: Sequence[str]) -> list[str]:
        """The files of ``rewritten`` the set does not hold: an edit of one would not rerun the catalogue."""
        return sorted(set(rewritten) - self.paths)

    def covers(self, test_id: str) -> bool:
        """``tests`` entries are ``file::name`` ids (a parametrized test is covered by its bracketed ids)."""
        return any(test_id == entry or test_id.startswith(f"{entry}[") for entry in self.tests)


@dataclasses.dataclass(frozen=True)
class Registry:
    subjects: tuple[Subject, ...] = ()
    excluded: str = ""

    def find(self, test_id: str) -> Subject | None:
        return next((s for s in self.subjects if s.covers(test_id)), None)


def narrow(subject: Subject, resolve: Callable[[str, str], str]) -> list[Dep]:
    """The dependencies a catalogue's key is taken over: its declared set at the digests ``resolve`` gives, sorted."""
    return ([(FILE, path, resolve(FILE, path)) for path in sorted(subject.paths)]
            + [(LISTING, path, resolve(LISTING, path)) for path in sorted(subject.listings)]
            + [(PROBE, path, resolve(PROBE, path)) for path in sorted(subject.probes)])


def _discovery(core: Path, paths: Iterable[str]) -> tuple[frozenset[str], frozenset[str]]:
    """Track import search locations and markers inside their immediate subdirectories."""
    listings = PYTEST_DIRS.union(Path(p).parent.as_posix() for p in paths if p.endswith(".py"))
    probes = set()
    for directory in listings:
        root = core / directory
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if child.name not in IGNORED_NAMES and child.is_dir():
                probes.update((child.relative_to(core) / marker).as_posix() for marker in DISCOVERY_MARKERS)
    return listings, frozenset(probes)


def max_age_s(config_path: str | Path | None = None) -> float:
    """The reuse bound of a catalogue pass in seconds: the config.md row, else 24 hours."""
    hours = DEFAULT_MAX_AGE_H
    try:
        scripts = str(Path(__file__).resolve().parents[1])
        if scripts not in sys.path:
            sys.path.append(scripts)
        from agentctl.config import parse_config_md

        value = float(parse_config_md(Path(config_path) if config_path else None).get(MAX_AGE_KEY, ""))
        hours = value if value > 0 else hours
    except (ImportError, OSError, ValueError):
        pass
    return hours * 3600


def control_refusal(env: Mapping[str, str], private_store: bool) -> str:
    """Why the gate must not start: the control-only key exclusion is set and the store is not a private copy
    (``private_store``: ``CORE_RESULT_STORE`` is set and names a store other than the live one)."""
    if env.get(EXCLUDE_ENV) and not private_store:
        return (f"{EXCLUDE_ENV} is a control-only setting and the live result store would learn keys it "
                "narrowed on purpose; point CORE_RESULT_STORE at a private copy of the store")
    return ""


def _module_name(path: str) -> str:
    return Path(path).stem


def _import_targets(core: Path, importer: str, tree: ast.AST) -> set[str]:
    """Repository-relative files the imports of ``tree`` can resolve to, within the repository."""
    here = Path(importer).parent
    roots = [here.as_posix(), *SEARCH_DIRS]
    names: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [(alias.name, 0) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            names.append((base, node.level))
            names += [(f"{base}.{alias.name}" if base else alias.name, node.level) for alias in node.names]
    found: set[str] = set()
    for dotted, level in names:
        parts = [p for p in dotted.split(".") if p]
        if level:
            anchor = here
            for _ in range(level - 1):
                anchor = anchor.parent
            search = [anchor.as_posix()]
        else:
            search = roots
        for root in search:
            for depth in range(1, len(parts) + 1):
                prefix = Path(root, *parts[:depth])
                for candidate in (prefix.with_suffix(".py"), prefix / "__init__.py"):
                    if (core / candidate).is_file():
                        found.add(candidate.as_posix())
    return found


def import_closure(core: str | Path, start: str) -> frozenset[str]:
    """``start`` and every repository file reachable from it by a static ``import`` (dynamic imports are not followed)."""
    return _SourceGraph(Path(core)).closure(start)


def _declared(core: Path, module: str) -> tuple[list[str], list[str]] | None:
    """(rewritten files, named test ids) the catalogue module reports, read in a child interpreter."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop(EXCLUDE_ENV, None)
    try:
        proc = subprocess.run(
            [sys.executable, "-P", "-c", _RESOLVE_CODE, str(core / Path(module).parent), _module_name(module)],
            cwd=core, capture_output=True, text=True, env=env, timeout=RESOLVE_TIMEOUT_S)
        if proc.returncode != 0:
            return None
        found = json.loads(proc.stdout)
        return [str(p) for p in found["rewritten"]], [str(i) for i in found["named"]]
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
        return None


def _tree_of(core: Path, rel: str) -> ast.AST | None:
    try:
        return ast.parse((core / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None


@dataclasses.dataclass
class _Source:
    imports: set[str]
    functions: set[str]
    strings: set[str]


class _SourceGraph:
    """One immutable candidate per load. Keep small summaries, release each AST immediately."""

    def __init__(self, core: Path):
        self.core = core
        self.sources: dict[str, _Source | None] = {}
        self.closures: dict[str, frozenset[str]] = {}
        self.literals: dict[str, set[str]] = {}
        self.files: dict[str, bool] = {}

    def source(self, rel: str) -> _Source | None:
        if rel not in self.sources:
            tree = _tree_of(self.core, rel)
            facts = None
            if tree is not None:
                facts = _Source(_import_targets(self.core, rel, tree), set(), set())
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        facts.functions.add(node.name)
                    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                        text = node.value.strip()
                        if text and "\n" not in text and len(text) <= MAX_LITERAL_CHARS and not text.startswith("/"):
                            facts.strings.add(text)
            self.sources[rel] = facts
        return self.sources[rel]

    def closure(self, start: str) -> frozenset[str]:
        if start not in self.closures:
            seen: set[str] = set()
            queue = [start]
            while queue:
                rel = queue.pop()
                if rel in seen:
                    continue
                if rel in self.closures:
                    seen.update(self.closures[rel])
                    continue
                seen.add(rel)
                facts = self.source(rel)
                if facts is not None:
                    queue.extend(facts.imports - seen)
            self.closures[start] = frozenset(seen)
        return self.closures[start]

    def _literal_paths(self, rel: str) -> set[str]:
        found: set[str] = set()
        facts = self.source(rel)
        if facts is None:
            return found
        bases = ("", Path(rel).parent.as_posix())
        for text in facts.strings:
            for base in bases:
                candidate = os.path.normpath(os.path.join(base, text))
                if candidate.startswith("..") or Path(candidate).parts[:1] == (VCS_DIR,):
                    continue
                if candidate not in self.files:
                    try:
                        self.files[candidate] = (self.core / candidate).is_file()
                    except (OSError, ValueError):
                        self.files[candidate] = False
                if self.files[candidate]:
                    found.add(Path(candidate).as_posix())
        return found

    def literal_files(self, sources: Iterable[str]) -> frozenset[str]:
        found: set[str] = set()
        for rel in sources:
            if rel not in self.literals:
                self.literals[rel] = self._literal_paths(rel)
            found.update(self.literals[rel])
        for rel in [f for f in found if f.endswith(".py")]:
            found.update(self.closure(rel))
        return frozenset(found)

    def named_scannable(self, named: Sequence[str]) -> bool:
        for test_id in named:
            file, _, rest = test_id.partition("::")
            facts = self.source(file)
            if facts is None or not rest or rest.split("::")[-1].split("[")[0] not in facts.functions:
                return False
        return True


def literal_files(core: Path, sources: Iterable[str]) -> frozenset[str]:
    """Literal repository files relative to the source or root, plus Python import closures."""
    return _SourceGraph(core).literal_files(sources)


def load(core_root: str | Path, env: Mapping[str, str] | None = None,
         declared: Callable[[Path, str], tuple[list[str], list[str]] | None] = _declared) -> Registry:
    """The registry of the tree at ``core_root``; a catalogue that cannot be resolved or scanned is left out (it always runs)."""
    core = Path(core_root)
    excluded = (os.environ if env is None else env).get(EXCLUDE_ENV, "")
    try:
        entries = tomllib.loads((core / REGISTRY_PATH).read_text(encoding="utf-8")).get("catalogue", [])
    except (OSError, tomllib.TOMLDecodeError):
        return Registry((), excluded)
    subjects = []
    graph = _SourceGraph(core)
    # Pytest loads these even when a test never imports them. Recompute the set
    # per tree so adding or removing a configuration file also changes the key.
    pytest_files = {(Path(d) / f).as_posix() for d in PYTEST_DIRS for f in PYTEST_CONFIGS
                    if (core / d / f).is_file()}
    fixtures = {p for p in pytest_files if Path(p).name == "conftest.py"}
    if any(graph.source(p) is None for p in fixtures):
        return Registry((), excluded)
    for entry in entries:
        try:
            module, tests = str(entry["module"]), tuple(str(t) for t in entry["tests"])
            name = str(entry["name"])
        except (KeyError, TypeError):
            continue
        reported = declared(core, module)
        if reported is None:
            continue
        rewritten, named = reported
        inputs = entry.get("inputs", [])
        if not isinstance(inputs, list) or not all(
            isinstance(p, str) and p and not Path(p).is_absolute() and ".." not in Path(p).parts
            and (core / p).is_file() and (not p.endswith(".py") or graph.source(p) is not None)
            for p in inputs
        ):
            continue
        test_files = {t.partition("::")[0] for t in tests}
        named_files = {t.partition("::")[0] for t in named}
        if not named or not graph.named_scannable(named) or any(graph.source(f) is None for f in test_files):
            continue
        module_closure = graph.closure(module)
        named_closure = frozenset().union(*(graph.closure(f) for f in test_files | named_files | fixtures))
        if inputs:
            # Child pytest plugins, scripts loaded by filename and their imports.
            extra = {p for p in [*inputs, *rewritten] if p.endswith(".py")}
            if any(graph.source(p) is None for p in extra):
                continue
            named_closure = named_closure.union(*(graph.closure(f) for f in extra))
        literal = graph.literal_files(module_closure | named_closure).union(inputs, pytest_files)
        paths = ({module, *rewritten} | module_closure | named_closure | literal) - {excluded}
        try:
            listings, probes = _discovery(core, paths) if inputs else (frozenset(), frozenset())
        except OSError:
            continue
        subjects.append(Subject(name, tests, frozenset(paths), tuple(sorted(named)),
                                frozenset(rewritten) - {excluded}, module_closure - {excluded},
                                named_closure - {excluded}, literal - {excluded},
                                listings, probes))
    return Registry(tuple(subjects), excluded)
