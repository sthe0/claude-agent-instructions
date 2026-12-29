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

The other modes the order names (`MODES` below) take the options of the approved plan's
invocations. A mode runs through the adapter this delivery provides for it; a mode without one
reports that it is not delivered in this version and exits 2, because a result it cannot reach
is not a result. An option outside its mode's table is refused by the command line, and so is
an abbreviation of one.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_modes  # noqa: E402
from lib.telemetry.acceptance_coverage import FAMILIES as COVERAGE_FAMILIES  # noqa: E402
from lib.telemetry.acceptance_history import FAMILIES as HISTORY_FAMILIES  # noqa: E402
from lib.telemetry.acceptance_safety import FAMILIES as SAFETY_FAMILIES  # noqa: E402
from lib.telemetry import acceptance_tokens  # noqa: E402

FAMILIES = (*SAFETY_FAMILIES, *COVERAGE_FAMILIES, *HISTORY_FAMILIES)

# The interface the order names: each mode and the options the approved plan's invocations carry.
# A switch takes no value, an option ending in `=` takes a text and one ending in `#` an integer.
# `contracts` is declared by `FAMILY_FLAGS` and two more options below and is listed here so
# that this table is the whole interface; every other mode is declared from this table.
MODES = {
    "automatic": "--conserve-versions --deadline-scope= --fault= --fault-matrix --isolate "
                 "--meter-deadline-s# --offline --preserve-meter --require-class-coverage "
                 "--require-counter-deltas --require-singleton --task-epoch --verify-difficulty-scope "
                 "--verify-fixture-identity --verify-phase-weights --verify-suite-accounting",
    "budget": "--command-cpu-ms# --hook-cpu-ms# --hook-runs# --lock-wait-ms# --offline --pairs#",
    "contracts": "--all-modes --conserve-versions --deadline-scope= --fault= --fault-matrix "
                  "--meter-deadline-s# --offline --require-class-coverage --require-counter-deltas "
                  "--require-positive-and-negative --task-epoch --verify-authorization-chain "
                  "--verify-common-mask --verify-difficulty-scope --verify-fixture-identity "
                  "--verify-note-binding --verify-phase-weights --verify-populations --verify-projection "
                  "--verify-source-merge --verify-suite-accounting",
    "cost": "--by-delivery --require-resource-coverage --task= --through-pr# "
            "--verify-suite-accounting",
    "deliveries": "--require-agreed-k1 --task= --through-pr#",
    "events": "--require-loss-evidence --sealed --task= --verify-stage-history",
    "history": "--cause-count# --full-once --max-rss-mib# --reconcile --repeat --require-slice "
               "--slice-after-pr# --timeout-s# --verify-fixture-identity",
    "hook-trace": "--offline --require-detection",
    "integration": "--import-receipts= --meter-deadline-s# --read-only --recheck-current-health "
                   "--require-counter-deltas --require-representative-demand --require-safety "
                   "--service-evidence= --terminal-state= --verify-authorization-chain --verify-rollback",
    "judge": "--authorization= --deadline-s# --deadline-scope= --fault= --hold-ms# --hours# "
             "--meter-deadline-s# --observation= --read-only --require-class-coverage "
             "--require-counter-deltas --require-representative-demand --safety= --sessions#",
    "pilot-evidence": "--authorization= --deadline-scope= --fault= --meter-deadline-s# --observation= "
                      "--read-only --require-class-coverage --require-continuity --require-counter-deltas "
                      "--require-representative-demand --safety=",
    "portability": "--all-tables --private --repeat --require-fallback --verify-note-binding "
                   "--verify-projection --verify-source-merge",
    "premerge": "--expect-failed-test= --offline --private-copy --source=",
    "privacy": "--directory-mode= --file-mode= --owner",
    "report": "--deadline-s# --deadline-scope= --historical --hold-ms# --hours# --live "
              "--min-historical-tasks# --min-tasks# --recheck-pilot --require-class-coverage "
              "--require-representative-demand --sessions# --verify-common-mask --verify-phase-weights "
              "--verify-populations",
    "safety": "--deadline-scope= --evidence= --fault= --meter-deadline-s# --read-only "
              "--require-baseline --require-class-coverage --require-counter-deltas "
              "--require-representative-demand --require-rollback --verify-admitted-load",
    "service": "--authorization-and-evidence= --deadline-s# --fault= --hold-ms# --meter-deadline-s# "
               "--observation= --read-only --require-active-profile --require-singleton --safety= "
               "--verify-authorization-chain",
    "signal-integrity": "--command-recorder --fault= --marker-only --offline",
    "substrate": "--above-max --boundary --calibration --expect-threshold= --fault= --independent "
                 "--min-calibration-findings# --require-exit-coverage --verify-difficulty-scope "
                 "--verify-fixture-identity",
    "suite": "--all-telemetry --deny-skip --offline --require-baseline --require-shared-root-controls "
             "--verify-executed-nodes",
    "tokens": "--bound-pr# --imported-coverage --require-compaction --require-spawn --task= "
              "--task-epoch-totals",
    "versions": "--conserve-versions --min-heads# --no-synthetic --registry --require-other --task-epoch",
    "writer-compatibility": "--historical-bound-pr# --min-original-deliveries# --offline --pinned-judge-count#",
}

# The adapter of each mode this delivery runs: a function of the parsed arguments returning the
# exit code and the report, behind the existing command that holds the check. A mode absent
# here is not delivered in this version.
ADAPTERS: dict = {"budget": acceptance_modes.budget, "privacy": acceptance_modes.privacy,
                  "tokens": acceptance_tokens.tokens}


def undelivered() -> tuple:
    """The modes the order names for which this delivery has no adapter, in alphabetical order;
    `contracts` is run by the command itself."""
    return tuple(sorted(mode for mode in MODES if mode != "contracts" and mode not in ADAPTERS))


def _declare(commands, mode: str, options: str) -> None:
    """The subparser of one mode declared by `MODES`."""
    delivered = mode == "contracts" or mode in ADAPTERS
    sub = commands.add_parser(mode, allow_abbrev=False,
                              help="run the contract families" if mode == "contracts" else
                              None if delivered else "not delivered in this version")
    for option in () if mode == "contracts" else options.split():
        name = option.rstrip("=#")
        kind = option[len(name):]
        if kind == "#":
            sub.add_argument(name, type=int)
        elif kind == "=":
            sub.add_argument(name)
        else:
            sub.add_argument(name, action="store_true")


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
                                     formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--version", action="version",
                        version=f"telemetry-acceptance {acceptance.ACCEPTANCE_VERSION}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for mode, options in MODES.items():
        _declare(commands, mode, options)
    # The flags of the contract families; `contracts` takes them beside the options of its row.
    contracts = commands.choices["contracts"]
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
        adapter = ADAPTERS.get(args.command)
        if adapter is None:
            return acceptance.MISSING_EVIDENCE, {
                **base, "ok": False,
                "diagnostic": f"the {args.command!r} subcommand is not delivered in this version"}
        try:
            return adapter(args)
        except acceptance.ContractError as error:
            return acceptance.MISSING_EVIDENCE, {**base, "ok": False, "diagnostic": str(error)}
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
