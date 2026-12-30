"""The `report` mode of the acceptance command (R2, R6, R8): the order's report on one record.

The flags the mode shares with `contracts` enable the same contract families, which run here as
there against the product's own paths on private disposable fixtures, each reading with its
paired controls. Beside them run two readings of the product's own report on a private record:
the comparison of both populations, which refuses a pooled population, a floor under one
version, a hidden exclusion, a synthesized epoch and a hidden difference and keeps the two
populations apart, each short on its own; and the pinned judge rows, which the report excuses as
a counted loss while they are the rows the user's decision pinned, compared as a set against
their spool lines and an independent list of them.

This version of the mode reads no working record, no frozen transcript snapshot and no sealed
pilot or safety evidence. A run in which every private reading holds therefore answers 2 and
names each live obligation its options ask: a report of private fixtures is no report of the
record. A reading that finds a defect answers 1 and names it first.

A number of the command line may ask more than the order does and never less. The hours and the
sessions are the least the order asks: the pilot's admission is read over at least that many
continuous hours and holds at least that many distinct endings, so a shorter span or a smaller
cohort is refused and a longer pilot is read from its first admitted end. The deadline and the
write hold are the most the order allows. A reading asked for is given each number it is bounded
by and a population its minimum: none of them has a default.
"""
from __future__ import annotations

import dataclasses

from lib.telemetry import acceptance
from lib.telemetry.acceptance_coverage import REPORT_FAMILY, REPORT_POPULATIONS, REPORT_ROLE
from lib.telemetry.acceptance_pinned import PINNED_FAMILY

PROVED, MISSING = acceptance.PROVED, acceptance.MISSING_EVIDENCE
COMMAND = "report"
# The options of the mode's row that the mode reads itself; the contract families read the rest.
OPTIONS = ("deadline_s", "historical", "hold_ms", "hours", "live", "min_historical_tasks",
           "min_tasks", "recheck_pilot", "require_representative_demand", "sessions")
# The fields of the contract specification among the options of the mode's row, each enabling a
# contract family: four switches, and `deadline_scope`, whose value enables the metering family.
FAMILY_FLAGS = ("deadline_scope", "require_class_coverage", "verify_common_mask",
                "verify_phase_weights", "verify_populations")
# Each population of the comparison: the switch that asks for it and the option naming the least
# number of real epochs it must hold.
POPULATIONS = {"live": ("--live", "min_tasks"), "historical": ("--historical", "min_historical_tasks")}

PILOT = "the sealed pilot and safety evidence"
COVERAGE = "the coverage of the pilot's cohort"
SESSIONS = "the working record's explicit task terminations"
DEMAND = "the working record's resumed ends"
LATENCY = "the working record's latency and incidents"
UNRESOLVED = "the working record's unresolved rows"
# What no run of this version reads, each obligation named by the source that would hold it.
LIVE = {
    PILOT: "each eligible end of the working record read again against the sealed, authorized "
           "automatic pilot and safety evidence: a missing trigger, whether the report shows the "
           "end within the stated deadline, and every write hold within the stated bound",
    COVERAGE: "the admission of the pilot's cohort read from the working record and from an "
              "independent list of its sessions: continuous over at least the stated hours from "
              "the first admitted end, a longer pilot read from that end and cut by none of it, "
              "and at least the stated number of distinct real endings, a session counted once "
              "per origin however often it ended",
    SESSIONS: "each explicit task termination of the working record's sessions, ended within the "
              "stated deadline on its own clock even where its session stays open",
    DEMAND: "every resumed end of the working record and the envelope of the demand its sessions "
            "made, read from the record and from the transcripts of its sessions",
    LATENCY: "the whole distribution of the historical latency of the working record and each "
             "earlier incident, published apart from the two populations",
    UNRESOLVED: "every source row of the working record that no registry entry holds, classified "
                "by the report from the record alone under the rules of the landed deliveries: a "
                "test run, a marked row and a foreign layer",
}
# What the options ask beyond the families: each option names the source that would hold it.
ASKS = {"recheck_pilot": PILOT, "hold_ms": PILOT, "hours": COVERAGE, "sessions": COVERAGE,
        "deadline_s": SESSIONS, "require_representative_demand": DEMAND}
# The numbers each asked reading is bounded by. A run asking for the reading gives each of them.
NEEDS = {PILOT: ("hours", "sessions", "deadline_s", "hold_ms"), COVERAGE: ("hours", "sessions")}
# What the report holds whatever the options ask.
ALWAYS = (LATENCY, UNRESOLVED)
# The numbers of the order. A minimum may not fall below its floor and a bound may not rise above
# its ceiling: each would ask less than the order does.
MINIMA = {"min_tasks": 5, "min_historical_tasks": 5, "sessions": 50, "hours": 24}
BOUNDS = {"deadline_s": 600, "hold_ms": 5000}


def _option(name: str) -> str:
    return "--" + name.replace("_", "-")


def asked_of(args) -> dict:
    """The options of the mode's row as the parsed command line gives them, an absent one as None."""
    return {name: getattr(args, name, None) for name in OPTIONS}


def option_refusals(asked: dict) -> list:
    """Why the options as given are no report the order asks for. A population is asked with its
    minimum and a reading with each number it is bounded by: both are inputs of the reading and
    are given no default. A number left out is named once, by the first reading that needs it. A
    minimum below the order's and a bound above it ask less than the order does, and a bound that
    is not above zero is no bound."""
    sides = [side for side in POPULATIONS if asked[side]]
    refused = [] if sides else ["unrecognized options: one of --live and --historical is required"]
    for side in sides:
        switch, minimum = POPULATIONS[side]
        if asked[minimum] is None:
            refused.append(f"missing input: {_option(minimum)} is not given where {switch} is asked")
    missing = {}
    for source in LIVE:
        asking = [_option(name) for name, holder in ASKS.items() if holder == source and asked[name]]
        for name in NEEDS.get(source, ()):
            if asking and asked[name] is None:
                missing.setdefault(name, asking[0])
    refused += [f"missing input: {_option(name)} is not given where {switch} is asked"
                for name, switch in missing.items()]
    for name, floor in MINIMA.items():
        if asked[name] is not None and asked[name] < floor:
            refused.append(f"unrecognized option value: {_option(name)} {asked[name]} is below the "
                           f"order's {floor}")
    for name, ceiling in BOUNDS.items():
        if asked[name] is None:
            continue
        if not asked[name] > 0:
            refused.append(f"unrecognized option value: {_option(name)} {asked[name]} is no bound "
                           "above zero")
        elif asked[name] > ceiling:
            refused.append(f"unrecognized option value: {_option(name)} {asked[name]} is above the "
                           f"order's {ceiling}")
    return refused


def spec_of(args) -> acceptance.Spec:
    """The contract run the options ask for: every field of the contract specification the parsed
    command line carries, the comparison beside the families and each reading with its controls.
    The mode's row names no fault of its own: a reading is asked with its paired controls."""
    fields = {field.name: getattr(args, field.name) for field in dataclasses.fields(acceptance.Spec)
              if hasattr(args, field.name)}
    return acceptance.Spec(**{**fields, "report": True, "require_positive_and_negative": True})


def _asked(source: str, asked: dict) -> bool:
    """Whether a run asks for the evidence `source` would hold: the report always holds it, or one
    of its options asks for it."""
    return source in ALWAYS or any(asked[name] for name, holder in ASKS.items() if holder == source)


def owing(spec: acceptance.Spec, families: list, asked: dict) -> list:
    """The live evidence a run cannot take, one row per obligation and each once: of each contract
    family its flags enable, of each population asked, of the role of their sessions, and of each
    reading the options ask or the report always holds."""
    rows = [{"source": family.name, "obligation": obligation}
            for family in families if spec.enabled(family) for obligation in family.live]
    rows += [{"source": REPORT_FAMILY.name, "obligation": obligation}
             for side, obligation in REPORT_POPULATIONS.items() if asked[side]]
    rows += [{"source": REPORT_FAMILY.name, "obligation": REPORT_ROLE}]
    rows += [{"source": PINNED_FAMILY.name, "obligation": obligation} for obligation in PINNED_FAMILY.live]
    return rows + [{"source": source, "obligation": LIVE[source]} for source in LIVE if _asked(source, asked)]


def enableable(families: list) -> list:
    """The contract families the options of the mode's row can enable, the comparison and the
    pinned judge rows."""
    return [family for family in families if set(family.flags) & set(FAMILY_FLAGS)] + [REPORT_FAMILY,
                                                                                       PINNED_FAMILY]


def unreached_rows(families: list) -> list:
    """Each product function a family names that the delivery does not hold, as rows."""
    return [{"mode": COMMAND, "kind": "product entry", "source": family.name, "obligation": reason}
            for family in families for entry in family.entries
            for reason in (acceptance.unreached(entry),) if reason]


def owed(families: list) -> list:
    """What no run of this version of the mode can take, one row per item: the live evidence each
    family the row can enable owes, of both populations and of every reading of the mode, and
    each product function a family names that the delivery does not hold."""
    families = enableable(families)
    rows = [{"mode": COMMAND, "kind": "live evidence", "source": family.name, "obligation": obligation}
            for family in families for obligation in family.live]
    rows += [{"mode": COMMAND, "kind": "live evidence", "source": source, "obligation": LIVE[source]}
             for source in LIVE]
    return rows + unreached_rows(families)


def report(args, families: list) -> "tuple[int, dict]":
    """The mode's exit code and report. The private readings run first: a reading that finds a
    defect, a control that escapes and a reading that cannot be taken are its answers. Where
    every private reading holds, the live evidence the options ask for is still not taken, and the
    run answers 2 naming it: no reading of a private fixture stands in for the record."""
    asked = asked_of(args)
    base = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked}
    refused = option_refusals(asked)
    if refused:
        return MISSING, {**base, "ok": False, "refused": refused, "diagnostic": refused[0]}
    spec = spec_of(args)
    owed = owing(spec, families, asked)
    code, run = acceptance.run_guarded(spec, (*families, REPORT_FAMILY, PINNED_FAMILY))
    report = {**base, **run, "missing_inputs": owed}
    if code == PROVED:
        return MISSING, {**report, "ok": False,
                         "diagnostic": f"missing input: live evidence for {owed[0]['source']}: "
                                       f"{owed[0]['obligation']}"}
    return code, report
