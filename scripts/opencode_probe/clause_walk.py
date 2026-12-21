#!/usr/bin/env python3
"""Rule (8)'s clause walker: mutation-tests ``clause_set.toml``'s entries against the pure functions
and discriminator they measure.

``scripts/opencode_probe/adapter/c_a8.py``'s ``PROPERTY_CLAUSES`` (plus its own ``D9_CLAUSE_ID``) is
the sole source of truth a clause set's ids must match (``--assert-coverage``): a clause declared in
code with no matching set entry, or a set entry naming no declared clause, fails coverage.

For each clause entry: read its own ``file``, replace its ``search`` text (must occur exactly once)
with ``replace``, rerun its ``nodes`` (bare pytest ids, cwd at the repo root) and revert the file --
always, even on an unexpected error, so a run never leaves the tree mutated. The unmutated tree is
run first as a baseline (a node already failing before mutation is a walker bug, not a passing
clause). The mutated run must then fail (discrimination); with ``--assertion-only``, the failure must
carry a line that is itself an assertion (begins ``assert`` or ``AssertionError``), not some other
exception a deleted guard happens to raise instead (a KeyError/TypeError/etc. from a mutation that
broke something structurally, rather than tripping the clause the test means to check).

Exit code is the real gate: 0 only when coverage (if asked) and every clause's discrimination (and,
if asked, its assertion-only grading) hold. ``--report`` writes a human-readable account -- evidence,
never the gate itself.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from opencode_probe import core  # noqa: E402
from opencode_probe.adapter import c_a8  # noqa: E402

DEFAULT_TIMEOUT_S = 120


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


def run_nodes(nodes: list[str], timeout_s: int) -> subprocess.CompletedProcess:
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:xdist", *nodes]
    return subprocess.run(argv, cwd=core.REPO_ROOT, capture_output=True, text=True, timeout=timeout_s)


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


def apply_mutation(entry: dict) -> tuple[Path, str]:
    path = core.REPO_ROOT / entry["file"]
    original = path.read_text(encoding="utf-8")
    count = original.count(entry["search"])
    if count != 1:
        raise SystemExit(f"clause {entry['id']}: search text occurs {count} time(s) in {entry['file']}, want 1")
    path.write_text(original.replace(entry["search"], entry["replace"], 1), encoding="utf-8")
    return path, original


def walk_clause(entry: dict, timeout_s: int, assertion_only: bool) -> dict:
    nodes = entry["nodes"]
    baseline = run_nodes(nodes, timeout_s)
    if baseline.returncode != 0:
        return {"id": entry["id"], "nodes": nodes, "ok": False,
                "reason": "baseline (unmutated tree) already fails -- not a passing clause",
                "output": baseline.stdout + baseline.stderr}
    path, original = apply_mutation(entry)
    try:
        mutated = run_nodes(nodes, timeout_s)
    finally:
        path.write_text(original, encoding="utf-8")
    output = mutated.stdout + mutated.stderr
    discriminated = mutated.returncode != 0
    assertion = is_assertion_failure(output) if discriminated else False
    ok = discriminated and (assertion if assertion_only else True)
    if not discriminated:
        reason = "did not discriminate: the node(s) still pass after the mutation"
    elif assertion_only and not assertion:
        reason = "discriminated but not by assertion (a bad failure, e.g. an incidental exception)"
    else:
        reason = "discriminates by assertion"
    return {"id": entry["id"], "nodes": nodes, "ok": ok, "reason": reason, "output": output}


def write_report(report_path: Path, coverage_ok: bool, missing: set[str], extra: set[str],
                  results: list[dict]) -> None:
    lines = ["# Stage 21 clause walk report", "",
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
        lines.append("")
        lines.append(f"### `{result['id']}`")
        lines.append("")
        lines.append("```")
        assertion_lines = [l for l in result["output"].splitlines() if l.strip().startswith("E ")]
        lines.extend(assertion_lines or ["(no assertion-shaped line -- see reason above)"])
        lines.append("```")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", required=True, help="path to clause_set.toml")
    parser.add_argument("--assert-coverage", action="store_true")
    parser.add_argument("--assertion-only", action="store_true")
    parser.add_argument("--report", required=True)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    args = parser.parse_args()

    clauses = load_clauses(Path(args.set))
    coverage_ok, missing, extra = check_coverage(clauses)
    results = [walk_clause(entry, args.timeout, args.assertion_only) for entry in clauses]
    write_report(Path(args.report), coverage_ok, missing, extra, results)

    ok = all(result["ok"] for result in results)
    if args.assert_coverage:
        ok = ok and coverage_ok
        if not coverage_ok:
            print(f"clause-walk: coverage mismatch -- missing={sorted(missing)} extra={sorted(extra)}",
                  file=sys.stderr)
    for result in results:
        if not result["ok"]:
            print(f"clause-walk: {result['id']}: {result['reason']}", file=sys.stderr)
    if not ok:
        return 1
    print(f"clause-walk: OK -- {len(results)} clause(s) discriminate" +
          (" (coverage OK)" if args.assert_coverage else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
