#!/usr/bin/env python3
"""Rule (8)'s clause walker: mutation-tests ``clause_set.toml``'s entries against the pure functions
and discriminator they measure.

``scripts/opencode_probe/adapter/c_a8.py``'s ``PROPERTY_CLAUSES`` (plus its own ``D9_CLAUSE_ID``) is
the sole source of truth a clause set's ids must match (``--assert-coverage``): a clause declared in
code with no matching set entry, or a set entry naming no declared clause, fails coverage.

The walk runs in a disposable copy of the tracked working files, so the tree it checks is never
edited. For each clause entry: read its own ``file``, replace its ``search`` text (must occur exactly
once) with ``replace``, rerun its ``nodes`` (bare pytest ids, cwd at the copy's root) and revert the
file. The unmutated copy is run first as a baseline (a node already failing before mutation is a
walker bug, not a passing clause). The mutated run must then fail (discrimination); with
``--assertion-only``, the failure must carry a line that is itself an assertion (begins ``assert`` or
``AssertionError``), not some other exception a deleted guard happens to raise instead (a
KeyError/TypeError/etc. from a mutation that broke something structurally, rather than tripping the
clause the test means to check).

The report names each fired assertion by its function and source text and carries nothing that
differs between runs. An assertion whose text appears twice in that function cannot be named that way
and fails its clause, as does an assertion outside the files of the clause's own ``nodes``.

``--report`` names the committed account, which the fresh one must equal; only ``--write-report``
writes it. Exit code is the real gate: 0 only when that holds, every clause discriminates (and, if
asked, by assertion) and coverage holds (if asked).
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from opencode_probe import core  # noqa: E402
from opencode_probe.adapter import c_a8  # noqa: E402

DEFAULT_TIMEOUT_S = 120

# The line that closes a long-style pytest traceback of a failed assertion.
CRASH_LOCATION = re.compile(r"^(?P<path>\S+\.py):(?P<line>\d+): AssertionError\b", re.MULTILINE)


class UnnamedAssertion(Exception):
    """The assertion that fired cannot be named by its function and source text."""


def declared_clause_ids() -> set[str]:
    """The walker's own coverage target: every clause ``c_a8.PROPERTY_CLAUSES`` names, plus the one
    clause ``c_a8.D9_CLAUSE_ID`` names for the root-vs-child discriminator it depends on but does not
    itself declare a property clause for."""
    ids = {cid for clauses in c_a8.PROPERTY_CLAUSES.values() for cid in clauses}
    ids.add(c_a8.D9_CLAUSE_ID)
    return ids


def load_clauses(set_path: Path) -> list[dict]:
    data = tomllib.loads(set_path.read_text(encoding="utf-8"))
    return data.get("clause", [])


def check_coverage(clauses: list[dict]) -> tuple[bool, set[str], set[str]]:
    set_ids = {entry["id"] for entry in clauses}
    declared = declared_clause_ids()
    return set_ids == declared, declared - set_ids, set_ids - declared


@contextlib.contextmanager
def disposable_copy(root: Path):
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    with tempfile.TemporaryDirectory(prefix="clause-walk-") as scratch:
        tree = Path(scratch)
        for name in filter(None, listed.split(b"\0")):
            source = root / os.fsdecode(name)
            if source.is_file() or source.is_symlink():
                target = tree / os.fsdecode(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target, follow_symlinks=False)
        yield tree


def run_nodes(tree: Path, nodes: list[str], timeout_s: int) -> subprocess.CompletedProcess:
    argv = [sys.executable, "-m", "pytest", "-q", "--tb=long", "-p", "no:xdist", *nodes]
    # A same-size edit within one second would otherwise run the unmutated source's cached bytecode.
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(argv, cwd=tree, env=env, capture_output=True, text=True, timeout=timeout_s)


def is_assertion_failure(output: str) -> bool:
    """A traceback or short-summary line whose own content begins ``assert`` or ``AssertionError`` --
    pytest's own markers for an evaluated assertion, never a lexical read of the failure's free-text
    message."""
    for line in output.splitlines():
        text = line.strip()
        if text.startswith("E "):
            body = text[2:].strip()
        elif text.startswith("FAILED ") and " - " in text:
            body = text.split(" - ", 1)[1].strip()
        else:
            continue
        if body.startswith("assert ") or body.startswith("assert(") or body.startswith("AssertionError"):
            return True
    return False


def assertion_at(tree: Path, relative: str, line: int) -> str:
    """``<file>::<function>`` and the text of the assert statement covering ``line``."""
    module = ast.parse((tree / relative).read_text(encoding="utf-8"))
    enclosing = [node for node in ast.walk(module)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and node.lineno <= line <= node.end_lineno]
    asserts = [node for node in ast.walk(enclosing[-1]) if isinstance(node, ast.Assert)] if enclosing else []
    fired = [ast.unparse(node.test) for node in asserts if node.lineno <= line <= node.end_lineno]
    if not fired:
        raise UnnamedAssertion(f"no assert statement inside a function at {relative}:{line}")
    name = f"{relative}::{enclosing[-1].name}"
    if sum(ast.unparse(node.test) == fired[0] for node in asserts) > 1:
        raise UnnamedAssertion(f"the assertion that fired matches more than one place: {name}: assert {fired[0]}")
    return f"{name}\nassert {fired[0]}"


def fired_assertions(tree: Path, output: str, nodes: list[str]) -> list[str]:
    test_files = {node.split("::", 1)[0] for node in nodes}
    locations = [(found["path"], int(found["line"])) for found in CRASH_LOCATION.finditer(output)]
    if not locations:
        raise UnnamedAssertion("the failure names no source line of its assertion")
    for path, _ in locations:
        if path not in test_files:
            raise UnnamedAssertion(f"the assertion that fired is not in the named test's file: {path}")
    return [assertion_at(tree, path, line) for path, line in locations]


def apply_mutation(entry: dict, tree: Path) -> tuple[Path, str]:
    path = tree / entry["file"]
    original = path.read_text(encoding="utf-8")
    count = original.count(entry["search"])
    if count != 1:
        raise SystemExit(f"clause {entry['id']}: search text occurs {count} time(s) in {entry['file']}, want 1")
    path.write_text(original.replace(entry["search"], entry["replace"], 1), encoding="utf-8")
    return path, original


def walk_clause(entry: dict, tree: Path, timeout_s: int, assertion_only: bool) -> dict:
    result = {"id": entry["id"], "nodes": entry["nodes"], "ok": False, "fired": []}
    baseline = run_nodes(tree, entry["nodes"], timeout_s)
    if baseline.returncode != 0:
        return {**result, "reason": "baseline (unmutated tree) already fails -- not a passing clause",
                "output": baseline.stdout + baseline.stderr}
    path, original = apply_mutation(entry, tree)
    try:
        mutated = run_nodes(tree, entry["nodes"], timeout_s)
    finally:
        path.write_text(original, encoding="utf-8")
    result["output"] = mutated.stdout + mutated.stderr
    if mutated.returncode == 0:
        return {**result, "reason": "did not discriminate: the node(s) still pass after the mutation"}
    if not is_assertion_failure(result["output"]):
        if assertion_only:
            return {**result, "reason": "discriminated but not by assertion (a bad failure, e.g. an "
                                        "incidental exception)"}
        return {**result, "ok": True, "reason": "discriminates"}
    try:
        fired = fired_assertions(tree, result["output"], entry["nodes"])
    except UnnamedAssertion as unnamed:
        return {**result, "reason": str(unnamed)}
    return {**result, "ok": True, "reason": "discriminates by assertion", "fired": fired}


def render_report(coverage_ok: bool, missing: set[str], extra: set[str], results: list[dict]) -> str:
    lines = ["# Clause walk report", "",
             "Generated by `clause_walk.py`; evidence only -- the walker's own exit code is the real gate.", ""]
    lines.append("## Coverage")
    lines.append(f"- clause_set.toml ids == PROPERTY_CLAUSES + D9_CLAUSE_ID: {'OK' if coverage_ok else 'MISMATCH'}")
    if missing:
        lines.append(f"- declared but missing from the set: {sorted(missing)}")
    if extra:
        lines.append(f"- in the set but not declared anywhere: {sorted(extra)}")
    lines.append("")
    lines.append("## Discrimination")
    lines.append("")
    lines.append("| clause id | nodes | result |")
    lines.append("|---|---|---|")
    for result in results:
        lines.append(f"| `{result['id']}` | {', '.join(result['nodes'])} | "
                     f"{'PASS' if result['ok'] else 'FAIL'} -- {result['reason']} |")
    lines.append("")
    lines.append("## Reddening assertion, per clause")
    for result in results:
        lines.extend(["", f"### `{result['id']}`", "", "```",
                      *(result["fired"] or ["(no assertion named -- see the result above)"]), "```"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", required=True, help="path to clause_set.toml")
    parser.add_argument("--assert-coverage", action="store_true")
    parser.add_argument("--assertion-only", action="store_true")
    parser.add_argument("--report", required=True, help="the committed report the fresh one must equal")
    parser.add_argument("--write-report", action="store_true", help="write the fresh report to --report instead")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    args = parser.parse_args()

    clauses = load_clauses(Path(args.set))
    coverage_ok, missing, extra = check_coverage(clauses)
    with disposable_copy(core.REPO_ROOT) as tree:
        results = [walk_clause(entry, tree, args.timeout, args.assertion_only) for entry in clauses]

    report_path = Path(args.report)
    fresh = render_report(coverage_ok, missing, extra, results)
    ok = all(result["ok"] for result in results)
    if args.write_report:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(fresh, encoding="utf-8")
    else:
        committed = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
        if fresh != committed:
            ok = False
            sys.stderr.writelines(difflib.unified_diff(
                committed.splitlines(keepends=True), fresh.splitlines(keepends=True), str(report_path), "fresh walk"))
            print(f"clause-walk: the fresh report differs from {report_path}", file=sys.stderr)
    if args.assert_coverage:
        ok = ok and coverage_ok
        if not coverage_ok:
            print(f"clause-walk: coverage mismatch -- missing={sorted(missing)} extra={sorted(extra)}",
                  file=sys.stderr)
    for result in results:
        if not result["ok"]:
            print(f"clause-walk: {result['id']}: {result['reason']}", file=sys.stderr)
            for line in result["output"].splitlines():
                if line.startswith("E "):
                    print(line, file=sys.stderr)
    if not ok:
        return 1
    print(f"clause-walk: OK -- {len(results)} clause(s) discriminate" +
          (" (coverage OK)" if args.assert_coverage else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
