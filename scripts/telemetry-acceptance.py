#!/usr/bin/env python3
"""Local acceptance for the telemetry record (interface r49h).

  telemetry-acceptance.py contracts [--offline] [family flags] [--fault NAME | --fault-matrix]

`contracts` runs the contract families its flags enable over private disposable fixtures. Every
expected result is derived from the fixture, never read from the code under judgment. A family
runs its positive mode and, under `--all-modes`, `--require-positive-and-negative` or a named
`--fault`, its paired negative mode: the same decision path over the altered fixture, where the
rejection is the pass condition.

`--offline` runs with no external model or network service. The obligations that still need live
evidence are then reported under `live_evidence` and do not fail the run. Without `--offline`
each of them is missing input and the run cannot pass.

Exit codes are part of the interface:
  0  every enabled family proved its positive modes and its paired negative modes;
  1  one named substantive rejection (under `--fault`: the family owning the fault rejected the
     altered private input, and that fault is the sole cause);
  2  missing evidence, a harness defect, an unknown clause, or a subcommand this delivery
     does not provide.

`--fault-matrix` runs every fault of the enabled families alone, each through the same command,
and exits 0 only when each was rejected with exit 1.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry.acceptance_coverage import FAMILIES as COVERAGE_FAMILIES  # noqa: E402
from lib.telemetry.acceptance_history import FAMILIES as HISTORY_FAMILIES  # noqa: E402
from lib.telemetry.acceptance_safety import FAMILIES as SAFETY_FAMILIES  # noqa: E402

FAMILIES = (*SAFETY_FAMILIES, *COVERAGE_FAMILIES, *HISTORY_FAMILIES)

# Subcommands the order names for the stages that follow; each is delivered by its own stage.
PENDING_SUBCOMMANDS = ("automatic", "integration", "pilot-evidence", "report", "safety", "service")

FAMILY_FLAGS = {
    "all_modes": "--all-modes",
    "require_positive_and_negative": "--require-positive-and-negative",
    "task_epoch": "--task-epoch",
    "conserve_versions": "--conserve-versions",
    "require_class_coverage": "--require-class-coverage",
    "require_counter_deltas": "--require-counter-deltas",
    "verify_phase_weights": "--verify-phase-weights",
    "verify_projection": "--verify-projection",
    "verify_populations": "--verify-populations",
    "verify_common_mask": "--verify-common-mask",
    "verify_difficulty_scope": "--verify-difficulty-scope",
    "verify_fixture_identity": "--verify-fixture-identity",
    "verify_note_binding": "--verify-note-binding",
    "verify_source_merge": "--verify-source-merge",
    "verify_authorization_chain": "--verify-authorization-chain",
    "verify_suite_accounting": "--verify-suite-accounting",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="telemetry-acceptance.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version",
                        version=f"telemetry-acceptance {acceptance.ACCEPTANCE_VERSION}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    contracts = commands.add_parser("contracts", help="run the contract families")
    # Named by the order for the stages that follow; each is delivered by its own stage, so
    # the command reports the missing interface instead of refusing to know the name.
    for name in PENDING_SUBCOMMANDS:
        commands.add_parser(name, help="a later stage delivers this command; not available in this version")
    contracts.add_argument("--offline", action="store_true",
                           help="run with no external service; obligations that need live "
                                "evidence are reported, not required")
    for name, flag in FAMILY_FLAGS.items():
        contracts.add_argument(flag, action="store_true")
    contracts.add_argument("--deadline-scope", default="",
                          help="the waiters the meter deadline covers; the family judges the value")
    contracts.add_argument("--meter-deadline-s", type=int, default=600,
                          help="the meter deadline in seconds (default 600)")
    faults = sorted({fault for family in FAMILIES for fault in family.faults})
    choice = contracts.add_mutually_exclusive_group()
    choice.add_argument("--fault", metavar="NAME",
                        help="run one named fault alone; known faults: " + " ".join(faults))
    choice.add_argument("--fault-matrix", action="store_true",
                        help="run every fault of the enabled families alone")
    return parser


def _enabled(spec: acceptance.Spec) -> list:
    return [family for family in FAMILIES if spec.enabled(family)]


def _missing_live_inputs(spec: acceptance.Spec) -> list:
    return [{"family": family.name, "obligation": obligation}
            for family in _enabled(spec) if family.live for obligation in family.live]


def run(args: argparse.Namespace) -> "tuple[int, dict]":
    """The command's exit code and report. A subcommand this delivery does not provide is a
    missing interface, never a success."""
    base = {"acceptance": acceptance.ACCEPTANCE_VERSION, "command": args.command}
    if args.command != "contracts":
        pending = args.command in PENDING_SUBCOMMANDS
        return acceptance.MISSING_EVIDENCE, {
            **base, "ok": False,
            "diagnostic": (f"the {args.command!r} subcommand is not delivered in this version"
                           if pending else f"unknown subcommand {args.command!r}")}
    fields = {name: getattr(args, name) for name in ("offline", "deadline_scope", "meter_deadline_s",
                                                     *FAMILY_FLAGS)}
    spec = acceptance.Spec(**fields, fault=args.fault, fault_matrix=args.fault_matrix)
    if not spec.offline:
        owed = _missing_live_inputs(spec)
        if owed:
            return acceptance.MISSING_EVIDENCE, {
                **base, "ok": False, "missing_inputs": owed,
                "diagnostic": f"missing input: live evidence for {owed[0]['family']}: "
                              f"{owed[0]['obligation']}"}
    try:
        with acceptance.OfflineGuard():
            if spec.fault_matrix:
                code, report = acceptance.run_fault_matrix(spec, FAMILIES)
            else:
                code, report = acceptance.run_contracts(spec, FAMILIES)
    except acceptance.ContractError as error:
        return acceptance.MISSING_EVIDENCE, {**base, "ok": False, "diagnostic": str(error)}
    return code, {**base, **report}


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    code, report = run(args)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
