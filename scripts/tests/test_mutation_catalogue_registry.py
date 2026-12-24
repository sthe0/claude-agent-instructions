"""The registry of mutation catalogues the gate reuses by a narrowed key (``mutation_catalogues.toml``).

Difficulty removed: a registered catalogue is reused across edits its narrowed set cannot see, so the set must
hold every file the catalogue's mutants rewrite and every test that must kill them, and a catalogue that offers
that information must not be left unregistered by accident. Each entry is tied to the catalogue module itself,
never to a list kept beside it.
"""
from __future__ import annotations

import ast
import fnmatch
import importlib
import multiprocessing
import os
import subprocess
import sys
import tomllib
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

import pytest

from lib import catalogue_key as ck

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
ENTRIES = tomllib.loads((REPO / ck.REGISTRY_PATH).read_text(encoding="utf-8"))["catalogue"]


def module_of(entry: dict):
    tests_dir = str(REPO / Path(entry["module"]).parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    return importlib.import_module(Path(entry["module"]).stem)


@pytest.mark.parametrize("name", ["reaper", "mandate", "rx", "smoke_gate", "suite_gate"])
def test_serial_mutation_children_use_builtin_pytest_plugins_and_keep_the_selected_ids(name, tmp_path, monkeypatch):
    module = importlib.import_module(name + "_mutation_control")
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n auto")
    selected = ("tests/test_sample.py::test_a", "tests/test_sample.py::test_b")
    report = tmp_path / "report.xml"

    def run(argv, *, cwd, env, **kwargs):
        assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1" and "PYTEST_ADDOPTS" not in env
        assert env[name.upper() + "_MUTATION_CHILD"] == "1"
        assert "no:xdist" in argv and cwd == tmp_path
        assert argv[-3:] == [f"--junitxml={report}", *selected]
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(module.subprocess, "run", run)
    assert module._run_child(tmp_path, selected, report) == 1
    assert "PYTEST_DISABLE_PLUGIN_AUTOLOAD" not in os.environ and os.environ["PYTEST_ADDOPTS"] == "-n auto"


@lru_cache(maxsize=128)
def _definitions(source: str) -> frozenset[str]:
    return frozenset(n.name for n in ast.walk(ast.parse(source))
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))


def defined_in(file: Path, name: str) -> bool:
    return name in _definitions(file.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def registry():
    # The registry scans tens of thousands of paths. Run that scan in its own
    # interpreter so the worker's later imports of catalogue_key do not inherit
    # its filesystem probes. The tracer still follows the child for this test.
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        return pool.submit(ck.load, REPO, {}).result()


def test_every_entry_is_resolved_by_the_gate(registry):
    assert {s.name for s in registry.subjects} == {e["name"] for e in ENTRIES}


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_narrowed_set_holds_every_file_the_catalogue_rewrites(entry, registry):
    module = module_of(entry)
    subject = next(s for s in registry.subjects if s.name == entry["name"])
    rewritten = module.rewritten_files()
    assert rewritten and subject.uncovered(rewritten) == []
    assert all((REPO / path).is_file() for path in rewritten)
    assert entry["module"] in subject.paths


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_named_tests_exist(entry):
    named = module_of(entry).named_tests()
    assert named
    for test_id in named:
        file, _, rest = test_id.partition("::")
        assert (REPO / file).is_file(), test_id
        assert defined_in(REPO / file, rest.split("[")[0]), test_id


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_in_suite_tests_exist(entry):
    for test in entry["tests"]:
        file, _, name = test.partition("::")
        assert (REPO / file).is_file(), test
        assert not name or defined_in(REPO / file, name), test


NAMING_GLOBS = ("*_mutation_control.py", "*_mutants.py", "*_mutations.py")
EXEMPT = {
    "ag_mutation_control.py": "runs its own mutants and does not report rewritten files or killing tests",
    "gc_mutation_control.py": "runs its own mutants and does not report rewritten files or killing tests",
    "order_two_sides_mutants.py": "runs its own mutants and does not report rewritten files or killing tests",
    "resource_grant_mutation_control.py": "runs its own mutants and does not report rewritten files or killing tests",
    "telemetry_mutation_control.py": "runs its own mutants and does not report rewritten files or killing tests",
    "claude_recover_mutants.py": "a mutant list read by its test, not a catalogue module with a control",
    "presentation_mutants.py": "a mutant list read by its control module (presentation_mutation_control.py), not a catalogue module with a control",
    "time_profile_mutants.py": "a mutant list read by its test, not a catalogue module with a control",
    "test_claude_recover_mutants.py": "an in-suite test file",
    "test_close_child_mutants.py": "an in-suite test file",
    "test_final_check_suite_record_mutants.py": "an in-suite test file",
    "test_shell_tokens_mutations.py": "an in-suite test file",
    "test_text_rule_judge_mutations.py": "an in-suite test file",
    "test_time_profile_mutants.py": "an in-suite test file",
}


def test_every_module_with_a_catalogue_name_is_registered_or_exempt_with_a_reason():
    matching = {path.name for path in (SCRIPTS / "tests").iterdir()
                if any(fnmatch.fnmatch(path.name, glob) for glob in NAMING_GLOBS)}
    registered = {Path(e["module"]).name for e in ENTRIES}
    assert matching == registered | set(EXEMPT)
    assert not registered & set(EXEMPT) and all(EXEMPT.values())


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_every_entry_names_one_test_by_id(entry):
    assert all("::" in test for test in entry["tests"])


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_set_is_the_declared_files_and_no_more(entry, registry):
    subject = next(s for s in registry.subjects if s.name == entry["name"])
    module = module_of(entry)
    assert subject.rewritten == set(module.rewritten_files())
    assert set(entry.get("inputs", [])) <= subject.paths
    assert {"scripts/tests/conftest.py", "scripts/tests/_xdist_auto.py"} <= subject.paths
    assert subject.paths == (subject.rewritten | subject.module_closure | subject.named_closure | subject.literal)
    assert {entry["module"], *(t.partition("::")[0] for t in entry["tests"]),
            *(t.partition("::")[0] for t in module.named_tests())} <= subject.paths
    assert all((REPO / path).is_file() for path in subject.literal)


def test_reaper_catalogue_tracks_evidence_resolution_without_cli_handlers(registry):
    subject = next(s for s in registry.subjects if s.name == "reaper")
    assert not {"scripts/agentctl/cli_common.py", "scripts/agentctl/pane_title.py"} & subject.paths
    assert {
        "scripts/agentctl/evidence_paths.py", "scripts/agentctl/exempt_paths.py",
        "scripts/agentctl/grants.py", "scripts/agentctl/store.py",
    } <= subject.paths


def test_presentation_catalogue_tracks_the_measured_cap(registry):
    subject = next(s for s in registry.subjects if s.name == "presentation")
    assert "scripts/tests/fixtures/presentation-cap-basis.json" in subject.paths


def test_agreement_catalogue_covers_the_sample_source_and_refuses_opaque_children(registry):
    from order_agreement_mutation_control import KILLERS
    from plan_site_fixture import GROUNDED_SOURCE

    subject = registry.find("scripts/tests/test_order_agreement.py::test_agreement_mutant_is_killed[explicit_host_arms]")
    assert subject.name == "order-agreement"
    assert {node.partition("::")[2] for node in subject.named} == set(KILLERS.values())
    source = "memory-global/leaves/regularities/" + GROUNDED_SOURCE.split(":")[1] + ".md"
    hook = "scripts/hook-ask-answer-record.py"
    assert {source, hook, "scripts/tests/order_agreement_mutants.py", "scripts/tests/plan_site_fixture.py"} <= subject.paths
    trace = dict(files={source: "digest", hook: "digest"}, listings={"scripts/tests": "digest"},
                 always_rerun=["repo-wide-listing"])
    assert subject.permits_trace(trace)
    assert not subject.permits_trace(dict(trace, files={"memory-global/leaves/unrelated.md": "digest"}))
    assert not subject.permits_trace(dict(trace, always_rerun=["repo-wide-listing", "non-python-subprocess"]))


def test_a_file_named_by_literal_path_joins_the_set_and_a_directory_does_not(tmp_path):
    (tmp_path / "scripts/tests").mkdir(parents=True)
    (tmp_path / "scripts/tests/data.txt").write_text("x")
    (tmp_path / "scripts/tests/sub").mkdir()
    (tmp_path / "scripts/tests/t.py").write_text(
        'A = "scripts/tests/data.txt"\nB = "data.txt"\nC = "scripts/tests/sub"\nD = "/etc/hostname"\nE = "../../../x"\n')
    assert ck.literal_files(tmp_path, ["scripts/tests/t.py"]) == {"scripts/tests/data.txt"}
