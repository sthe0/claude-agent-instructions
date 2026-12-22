"""The suite's own loaders must not widen what the dependency tracer records for every test.

The tracer attributes a module body to the nearest repository frame on the stack. A repository
function that wraps module loading process-wide (a replaced `exec_module`) is that frame for every
module body, so every test inherits every module the suite loads, plus a `dynamic-import` reason from
the loader's own code, and no stored result is ever reused.

The check runs a child pytest on a copy of this repository's `scripts/` (the copy is made from the
checkout this file sits in, so a base checkout is judged by its own code), with the real
`scripts/tests/conftest.py` and the tracer switched on as the suite gate switches it on, over
the catalogue registry fixture and five tests. A and B are unrelated to the
scan. C loads a module that imports by a computed name. D imports the CLI.
E loads the spawner through the cached grant check before A and B run on the
same worker. Neither the command handlers nor the spawner belong to A or B.
"""
from __future__ import annotations

import importlib.util
import os
import py_compile
import shutil
import subprocess
import sys
from pathlib import Path

import dep_tracer
import pytest
import spawner_launcher

SENTINEL = "DEP-TRACE-WIDENED"
SCRIPTS = Path(__file__).resolve().parents[1]

DYN_MODULE = "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n"
TEST_A = "from lib import catalogue_key\n\ndef test_a():\n    assert 1 + 1 == 2\n"
TEST_B = "def test_b():\n    assert 'b'.upper() == 'B'\n"
TEST_C = "import hygiene_dyn\n\n\ndef test_c():\n    assert hygiene_dyn.load('json').dumps([]) == '[]'\n"
TEST_D = "from agentctl import cli\n\n\ndef test_d():\n    assert callable(cli.cmd_classify)\n"
TEST_E = """from agentctl import grant_shadow, plan


def test_e():
    doc = plan.PlanDoc(plan.PlanMeta(task_id="tracer"))
    assert grant_shadow.plan_grant_shadow_problems(doc) == []
"""


def _child_env(trace_dir: Path, root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_XDIST_", "CORE_DEP_TRACER")) and k not in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS")}
    env["PYTHONPATH"] = os.pathsep.join(p for p in env.get("PYTHONPATH", "").split(os.pathsep)
                                        if p and "dep_tracer_site" not in p)
    env.update({"CORE_DEP_TRACER": "1", "CORE_DEP_TRACER_DIR": str(trace_dir), "CORE_DEP_TRACER_ROOT": str(root)})
    return env


def _record_for(records: dict[str, dict], name: str) -> dict | None:
    return next((r for node, r in records.items() if node.endswith(f"::{name}")), None)


@pytest.mark.parametrize("precompiled", [False, True])
def test_guarded_spawner_never_shares_bytecode_with_production(tmp_path, monkeypatch, precompiled):
    source = tmp_path / "spawn-specialist.py"
    source.write_text("def config_root_refusal(): return 'refuse'\n")
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    cached = Path(importlib.util.cache_from_source(str(source)))
    if precompiled:
        py_compile.compile(str(source), doraise=True)
        original = cached.read_bytes()

    spec = importlib.util.spec_from_file_location("test_spawner", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.config_root_refusal() is None
    monkeypatch.setattr(spawner_launcher, "ARMED", True)
    assert module.config_root_refusal() == "refuse"
    if precompiled:
        assert cached.read_bytes() == original
    else:
        assert not cached.exists()


def test_loaders_do_not_widen_unrelated_tests(tmp_path):
    root = tmp_path / "core"
    scripts = root / "scripts"
    def ignore(directory, names):
        # lib/test_slots.py is a production import of the final-check scheduler.
        omit = {"__pycache__", ".pytest_cache"}
        if Path(directory) == SCRIPTS / "tests":
            omit.update(n for n in names if n.startswith("test_") and n.endswith(".py"))
        return omit

    shutil.copytree(SCRIPTS, scripts, ignore=ignore)
    tests = scripts / "tests"
    # A missing import is a real dependency of the registry's source scan.
    # Merely importing the scanner later must not add that probe to A.
    registry = "test_mutation_catalogue_registry.py"
    shutil.copyfile(SCRIPTS / "tests" / registry, tests / registry)
    (tests / "mutation_catalogues.toml").write_text(
        '[[catalogue]]\nname = "hygiene"\nmodule = "scripts/tests/hygiene_catalogue.py"\ntests = []\n')
    (tests / "hygiene_catalogue.py").write_text(
        "def rewritten_files(): return ['scripts/tests/hygiene_named.py']\n"
        "def named_tests(): return ['scripts/tests/hygiene_named.py::test_marker']\n")
    (tests / "hygiene_named.py").write_text("import registry_only_missing\ndef test_marker(): pass\n")
    (tests / "hygiene_dyn.py").write_text(DYN_MODULE)
    cases = {"d": TEST_D, "e": TEST_E, "a": TEST_A, "b": TEST_B, "c": TEST_C}
    for label, body in cases.items():
        (tests / f"test_hygiene_{label}.py").write_text(body)
    trace_dir = tmp_path / "trace"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist", "-q",
         f"tests/{registry}::test_every_entry_is_resolved_by_the_gate",
         *(f"tests/test_hygiene_{label}.py" for label in cases)],
        cwd=scripts, env=_child_env(trace_dir, root), capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, f"the child pytest failed:\n{proc.stdout[-2000:]}\n{proc.stderr[-1000:]}"

    records = dep_tracer.load_records(trace_dir)
    scan = _record_for(records, "test_every_entry_is_resolved_by_the_gate")
    marker = "scripts/tests/registry_only_missing.py"
    assert scan and scan["probes"].get(marker) == "absent"
    a, b, c, d, e = (_record_for(records, f"test_{n}") for n in "abcde")
    assert a and b and c and d and e, f"no record for every test: {sorted(records)}"
    own = {"scripts/tests/test_hygiene_a.py", "scripts/tests/conftest.py", "scripts/tests/spawner_launcher.py"}
    assert own <= set(a["files"]), f"the record of A is not a real trace: {sorted(a['files'])[:20]}"
    shared = {"scripts/agentctl/state.py", "scripts/agentctl/log_paths.py"}
    assert shared <= set(a["files"]) & set(b["files"]), "changes to shared fixture inputs must invalidate both tests"
    assert "dynamic-import" in c["always_rerun"], f"the record of C lacks its dynamic-import: {c['always_rerun']}"
    commands = {
        "scripts/agentctl/cli.py", "scripts/agentctl/cli_plan.py", "scripts/agentctl/pane_title.py",
        "scripts/agentctl/cli_final.py", "scripts/agentctl/cli_common.py",
    }
    assert commands <= set(d["files"]), "changes to command handlers must invalidate the CLI test"
    grants = {"scripts/agentctl/grant_shadow.py", "scripts/spawn-specialist.py"}
    assert grants <= set(e["files"]), "changes to the spawner must invalidate the grant test"

    widened = {
        "A or B inherits CLI commands": sorted(commands.intersection(set(a["files"]) | set(b["files"]))),
        "A or B inherits grant checks": sorted(grants.intersection(set(a["files"]) | set(b["files"]))),
        "A inherits unrelated registry probes": [marker] if marker in a["probes"] else [],
        "A lists a module of B or C": sorted(set(a["files"]) & {
            "scripts/tests/test_hygiene_b.py", "scripts/tests/test_hygiene_c.py", "scripts/tests/hygiene_dyn.py"}),
        "A carries dynamic-import": [r for r in a["always_rerun"] if r == "dynamic-import"],
        "B carries dynamic-import": [r for r in b["always_rerun"] if r == "dynamic-import"],
    }
    widened = {why: found for why, found in widened.items() if found}
    if widened:
        print(SENTINEL, widened)
    assert not widened, f"{SENTINEL}: {widened}"
