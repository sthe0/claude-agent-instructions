#!/usr/bin/env python3
"""Run all instruction-repo verifiers.

Each verifier is a sibling script `verify-<name>.py` exposing a `main(argv)`
that returns an exit code. Add new checks to CHECKS.

Modes:
  --staged   only files staged for commit (pre-commit hook uses this)
  default    all tracked files
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

CHECKS: list[str] = [
    "verify-language",
    "lint-permissions",
    "lint-settings-base",
    "verify-cross-refs",
    "lint-cursor-mirror",
    "lint-cursor-mirror-cochange",
    "lint-prose-length",
    "verify-experience-leaf",
    "verify-leaf-structure",
    "verify-agentctl",
    "verify-readme",
    "verify-memory-index",
    "verify-memory-guidance",
    "verify-principle-provenance",
    "lint-hooks-executable",
    "verify-doc-concepts",
    "verify-onboarding-entrypoint",
    "verify-no-conflict-markers",
    "verify-config-root-refs",
    "verify-judge-prose-numbers",
    "rule-salience-report",
    "verify-terms",
    "verify-semantic-gates",
    "verify-canon-writers",
    "check-live-run-evidence",
    "check-in-harness-observation",
]

# Checks whose main() takes its own flags instead of the shared --staged.
# rule-salience-report's default mode prints a report and never gates; only
# --check-registry runs the drift gate, so the aggregator must pass it.
# check-live-run-evidence's main(argv) requires exactly two positional
# elements (script name, artifact path) rather than following the shared
# mod.main(sub_argv) convention -- reproduces its one existing caller
# (scripts/tests/test_check_live_run_evidence.py) verbatim rather than
# changing the checker's own argv handling.
CHECK_ARGS: dict[str, list[str]] = {
    "rule-salience-report": ["--check-registry"],
    "check-live-run-evidence": ["check-live-run-evidence.py", "live-run-evidence.md"],
}


def load_check(name: str, scripts_dir: Path):
    if name.startswith("lint-cursor-mirror"):
        path = scripts_dir.parent / "cursor" / "scripts" / f"{name}.py"
    else:
        path = scripts_dir / f"{name}.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    assert spec and spec.loader, f"cannot load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--staged", action="store_true")
    args = parser.parse_args(argv)

    scripts_dir = Path(__file__).resolve().parent
    sub_argv = ["--staged"] if args.staged else []

    failed: list[str] = []
    for name in CHECKS:
        mod = load_check(name, scripts_dir)
        if mod is None:
            print(f"verify-all: skip {name} (missing)")
            continue
        print(f"=== {name} ===")
        rc = mod.main(CHECK_ARGS.get(name, sub_argv))
        if rc != 0:
            failed.append(name)
        print()

    if failed:
        print(f"verify-all: FAIL — {len(failed)}/{len(CHECKS)} check(s) failed: {', '.join(failed)}")
        return 1
    print(f"verify-all: OK — all {len(CHECKS)} check(s) passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
