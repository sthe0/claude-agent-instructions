#!/usr/bin/env python3
"""Local acceptance for the telemetry record (interface r49h).

  telemetry-acceptance.py contracts [--offline] [family flags] [--fault NAME] [--fault-matrix]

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
  2  missing evidence, a harness defect, an unknown clause, a subcommand this delivery
     does not provide, or a run the machine did not start (the report says so under
     `not_started`).

`--fault-matrix` runs every fault of the enabled families alone, each through the same command,
and exits 0 only when each was rejected with exit 1. A `--fault NAME` beside the matrix holds the
run to that fault, which is how the order gives the negative control of a command line that runs
the matrix: the matrix still runs whole and is reported whole. The named fault decides the exit
only when every fault gave a verdict, no other fault escaped and the family that owns the fault
has proved its own positive mode; there its refusal exits 1 with its named diagnostic and its
escape 0. Anything else the stand lacks exits 2 and is named.

The other modes the order names (`MODES` below) take the options of the approved plan's
invocations. A mode runs through the adapter this delivery provides for it; a mode without one
reports that it is not delivered in this version and exits 2, because a result it cannot reach
is not a result. An option outside its mode's table is refused by the command line, and so is
an abbreviation of one.

Every mode but `portability` and `suite`, which take it inside themselves because they start
their own commands under it, is admitted as the machine's one heavy operation before it reads
anything: it waits in the common queue for a shared test slot for a bounded time and then takes
the heavy reservation of the machine without waiting. A run that the machine did not start, because
no slot came free, another heavy operation is in course, the directory of the slots is not this
user's own or a file of it could not be made or written, exits 2 and says so under `not_started`.
Such a report is no verdict on the tree: the run read nothing of the evidence. A work that started
and then failed is reported as its own failure, never as a run that was not started.

`--owed` prints what no run of this command can take in this version, one row per item, and
exits: a mode without an adapter, the live evidence a family or an adapter owes, and a product
function a family names that the delivery does not hold. The rows are read from the same modes,
families and adapters a run reports from.
"""
from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.telemetry import acceptance  # noqa: E402
from lib.telemetry import acceptance_automatic  # noqa: E402
from lib.telemetry import acceptance_deliveries  # noqa: E402
from lib.telemetry import acceptance_events  # noqa: E402
from lib.telemetry import acceptance_modes  # noqa: E402
from lib.telemetry import acceptance_portability  # noqa: E402
from lib.telemetry import acceptance_report  # noqa: E402
from lib.telemetry.acceptance_coverage import FAMILIES as COVERAGE_FAMILIES  # noqa: E402
from lib.telemetry.acceptance_history import FAMILIES as HISTORY_FAMILIES  # noqa: E402
from lib.telemetry import acceptance_sources  # noqa: E402
from lib.telemetry import acceptance_suite  # noqa: E402
from lib.telemetry import acceptance_substrate  # noqa: E402
from lib.telemetry.acceptance_safety import FAMILIES as SAFETY_FAMILIES  # noqa: E402
from lib.telemetry import acceptance_tokens  # noqa: E402

FAMILIES = (*SAFETY_FAMILIES, *COVERAGE_FAMILIES, *HISTORY_FAMILIES, *acceptance_deliveries.FAMILIES)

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
                  "--meter-deadline-s# --offline --require-agreed-k1 --require-class-coverage "
                  "--require-counter-deltas "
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
# here is not delivered in this version. The automatic mode runs the contract families beside
# the owner's control and the report mode beside its comparison, so each is given the families
# the command runs.
ADAPTERS: dict = {"automatic": partial(acceptance_automatic.automatic, families=FAMILIES),
                  "budget": acceptance_modes.budget, "deliveries": acceptance_deliveries.deliveries,
                  "events": acceptance_events.events, "history": acceptance_sources.history,
                  "privacy": acceptance_modes.privacy,
                  "portability": acceptance_portability.portability,
                  "report": partial(acceptance_report.report, families=FAMILIES),
                  "substrate": partial(acceptance_substrate.substrate, families=FAMILIES),
                  "suite": acceptance_suite.suite,
                  "tokens": acceptance_tokens.tokens}

# The modes that take the admission of a heavy operation inside themselves, because they start
# their own commands under it: admitted a second time by `run`, they would find themselves as
# another operation in course. Every other mode is admitted by `run` before it reads anything.
SELF_ADMITTED = ("portability", "suite")


def undelivered() -> tuple:
    """The modes the order names for which this delivery has no adapter, in alphabetical order;
    `contracts` is run by the command itself."""
    return tuple(sorted(mode for mode in MODES if mode != "contracts" and mode not in ADAPTERS))


def _live_rows(mode: str, live) -> list:
    """The live obligations of an adapter as rows: an adapter names each obligation by the source
    that would hold it, or holds them as one list when the working profile alone would."""
    items = live.items() if isinstance(live, dict) else (("the working profile", item) for item in live)
    return [{"mode": mode, "kind": "live evidence", "source": source, "obligation": obligation}
            for source, obligation in items]


def owed() -> list:
    """What no run of this command can take in this version, one row per item, sorted: a mode
    without an adapter, the live evidence a family or an adapter owes, and a product function
    a family names that the delivery does not hold. The rows are read from the modes, the
    families and the adapters, the sources a run reports from, so the list cannot be greener
    than a run."""
    rows = [{"mode": mode, "kind": "adapter", "source": mode,
             "obligation": "the mode is not delivered in this version"} for mode in undelivered()]
    rows += [{"mode": "contracts", "kind": "live evidence", "source": family.name,
              "obligation": obligation} for family in FAMILIES for obligation in family.live]
    rows += acceptance_automatic.owed(FAMILIES) + acceptance_report.owed(FAMILIES)
    rows += acceptance_deliveries.owed()
    rows += _live_rows("budget", acceptance_modes.LIVE) + _live_rows("tokens", acceptance_tokens.LIVE)
    rows += acceptance_substrate.owed(FAMILIES)
    rows += _live_rows("history", acceptance_sources.LIVE) + _live_rows("events", acceptance_events.LIVE)
    return sorted(rows, key=lambda row: (row["mode"], row["kind"], row["source"], row["obligation"]))


class _Owed(argparse.Action):
    """`--owed`: print what no run can take in this version and exit."""

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        print(json.dumps({"acceptance": acceptance.ACCEPTANCE_VERSION, "rows": owed()},
                         indent=2, sort_keys=True))
        parser.exit()


def _declare(commands, mode: str, options: str) -> None:
    """The subparser of one mode declared by `MODES`, the parser of `contracts` aside: that one
    is declared by hand below. A parser takes each option of its mode's row."""
    delivered = mode == "contracts" or mode in ADAPTERS
    sub = commands.add_parser(mode, allow_abbrev=False,
                              help="run the contract families" if mode == "contracts" else
                              None if delivered else "not delivered in this version")
    words = () if mode == "contracts" else options.split()
    for option in words:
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
    "require_agreed_k1": "--require-agreed-k1",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="telemetry-acceptance.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--version", action="version",
                        version=f"telemetry-acceptance {acceptance.ACCEPTANCE_VERSION}")
    parser.add_argument("--owed", action=_Owed, help="print what no run can take in this version "
                                                     "and exit")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for mode, options in MODES.items():
        _declare(commands, mode, options)
    # The flags of the contract families; `contracts` takes them beside the options of its row.
    contracts = commands.choices["contracts"]
    contracts.add_argument("--offline", action="store_true",
                           help="run with no external service; obligations that need live "
                                "evidence are reported, not required")
    for flag in FAMILY_FLAGS.values():
        contracts.add_argument(flag, action="store_true")
    contracts.add_argument("--deadline-scope", default="",
                          help="the waiters the meter deadline covers; the family judges the value")
    contracts.add_argument("--meter-deadline-s", type=int, default=600,
                          help="the meter deadline in seconds (default 600)")
    faults = sorted({fault for family in FAMILIES for fault in family.faults})
    contracts.add_argument("--fault", metavar="NAME",
                           help="run one named fault alone; known faults: " + " ".join(faults))
    contracts.add_argument("--fault-matrix", action="store_true",
                          help="run every fault of the enabled families alone")
    return parser


def _enabled(spec: acceptance.Spec) -> list:
    return [family for family in FAMILIES if spec.enabled(family)]


def _missing_live_inputs(spec: acceptance.Spec) -> list:
    return [{"family": family.name, "obligation": obligation}
            for family in _enabled(spec) if family.live for obligation in family.live]


def _admitted(base: dict, work) -> "tuple[int, dict]":
    """The exit code and the report of `work`, which starts only when the machine has admitted the
    command as its one heavy operation in course. The admission is taken before the first read, so
    two final checks that go side by side never run as two such operations, and a run that the
    machine could not take reads nothing of the evidence and says so. A work that started and
    failed is the work's own failure: it is never read as a run that was not started, so it is run
    no second time, and it ends with the code of no rejection."""
    started = False
    try:
        with acceptance_suite.heavy_operation():
            started = True
            return work()
    except (*acceptance_suite.UNAVAILABLE, OSError) as error:
        return acceptance_suite.unfinished(base, started, error)


def run(args: argparse.Namespace) -> "tuple[int, dict]":
    """The command's exit code and report. A subcommand this delivery does not provide is a
    missing interface, never a success. Each mode is admitted as the machine's one heavy operation
    before it reads anything, by `run` or, for the two that start their own commands under the
    admission, by itself (`SELF_ADMITTED`)."""
    base = {"acceptance": acceptance.ACCEPTANCE_VERSION, "command": args.command}
    if args.command != "contracts":
        adapter = ADAPTERS.get(args.command)
        if adapter is None:
            return acceptance.MISSING_EVIDENCE, {
                **base, "ok": False,
                "diagnostic": f"the {args.command!r} subcommand is not delivered in this version"}
        try:
            if args.command in SELF_ADMITTED:
                return adapter(args)
            return _admitted(base, lambda: adapter(args))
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
    def contracts() -> "tuple[int, dict]":
        code, report = acceptance.run_guarded(spec, FAMILIES)
        return code, {**base, **report}

    return _admitted(base, contracts)


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    code, report = run(args)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
