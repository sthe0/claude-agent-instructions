"""Small, fresh pytest children with a positive control and an exact failing call."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def check_report(report: Path, suite: Path, nodes: list[str], red: bool) -> None:
    cases = list(ET.parse(report).getroot().iter("testcase"))
    assert cases, "pytest collected no test cases"
    names = [case.get("name") for case in cases]
    if nodes:
        assert sorted(names) == sorted(nodes), (suite, names, nodes)
    for case in cases:
        assert case.get("classname", "").split(".")[-1] == suite.stem, case.attrib
        assert case.find("skipped") is None and case.find("error") is None, case.attrib
        assert (case.find("failure") is not None) == red, case.attrib


def run_cases(suite: Path, variable: str, mutation: str, nodes=(), *, plugin: str = "",
              expected: int | None = None) -> subprocess.CompletedProcess:
    """A red control proves one named call failed. Setup errors and skips never count."""
    tests, scripts = suite.parent, suite.parent.parent
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PY_COLORS="0")
    env.pop("PYTEST_ADDOPTS", None)
    env[variable] = mutation
    if plugin:
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(tests), str(scripts), env.get("PYTHONPATH"))))
    nodes = sorted(set(nodes))
    red = bool(mutation)
    if red and expected is None:
        assert len(nodes) == 1
    with tempfile.TemporaryDirectory(prefix="mutant-report-") as directory:
        report = Path(directory) / "report.xml"
        argv = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-rf", "-p", "no:cacheprovider",
                f"--junitxml={report}"]
        if plugin:
            argv += ["-p", plugin]
        argv += [f"{suite}::{node}" for node in nodes] or [str(suite)]
        run = subprocess.run(argv, cwd=scripts.parent, env=env, capture_output=True, text=True, timeout=300)
        detail = f"{mutation or 'control'}: exit {run.returncode}\n{run.stdout[-1600:]}\n{run.stderr[-600:]}"
        assert run.returncode == (int(red) if expected is None else expected), detail
        if expected is None:
            assert report.is_file(), detail
            check_report(report, suite, nodes, red)
        return run
