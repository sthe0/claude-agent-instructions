"""Offline acceptance contracts for the telemetry record (interface r49h).

Each contract family derives its expected results from fixtures it builds itself in a
private disposable root, never from the output of the code it judges, and then drives the
same decision path over an altered copy when a fault is named. The exit protocol is fixed:

- 0: every enabled family proved its positive modes and, where required, its paired
     negative modes behaved (the validators rejected the bad fixtures, naming why).
- 1: one named substantive rejection. Under ``--fault NAME`` the family owning the fault
     ran on the altered private input and rejected it; the fault is the sole cause (every
     other family still proved). A fault that escapes detection returns 0 and thereby
     fails the external negative control.
- 2: missing evidence or a harness defect (an unknown fault name, a prerequisite the
     harness could not provide, more than one rejecting family under a fault).

No family writes the production record, launches a worker, calls a model or creates an
approval receipt. Inputs are read-only copies; every alteration lands under a private
``tempfile`` root. Stdlib and ``lib.telemetry`` only.
"""
from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

ACCEPTANCE_VERSION = "r49h"
PROVED, REJECTED, MISSING_EVIDENCE = 0, 1, 2
EXIT_HARNESS_DEFECT = 2

SCRIPTS = Path(__file__).resolve().parents[2]


_SCRIPTS: dict = {}


def load_script(name: str):
    """One of the product's command files (`telemetry-compare`), loaded once from `scripts/` so a
    family calls the command's real path instead of a copy of its rules."""
    if name not in _SCRIPTS:
        import importlib.util

        path = SCRIPTS / f"{name}.py"
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _SCRIPTS[name] = module
    return _SCRIPTS[name]


@dataclass
class Verdict:
    """What one contract family observed: `kind` is proved / rejected / missing."""

    name: str
    kind: str
    diagnostic: "str | None" = None
    modes: dict = field(default_factory=dict)


class ContractError(Exception):
    """A harness defect: the family cannot run at all (bad prerequisite, missing tool)."""


@dataclass
class Family:
    """One contract family: the flags that enable it, its decision path and its faults.

    ``positive(spec) -> {ok, diagnostic?, ...evidence}`` runs the family's validators over
    its private fixture. ``negative(spec, fault)`` drives the *same* validators over the
    fixture altered for ``fault`` and must return ``{rejected: [...]}`` — the rejection is
    the pass condition of a negative mode; an empty list is an escaped fault.

    ``entries`` names the product's functions the verdict goes through (`module.function`, a
    command file of `scripts/` loaded as a family loads it). A verdict is the product's only
    when the product took part: a family that names none judges the harness alone, and the run
    reports it as missing evidence rather than a result.
    """

    name: str
    flags: tuple
    positive: object
    negative: "object | None" = None
    faults: tuple = ()
    live: tuple = ()  # obligations that need live evidence this run cannot provide
    entries: tuple = ()  # the product's functions the verdict goes through


NO_ENTRY = "names no product entry point: its verdict is the harness's own, not a statement about the product"


def resolve(entry: str) -> "tuple[object, str]":
    """The module and the attribute a family's entry names. A command file of `scripts/`
    (`telemetry-compare`) is the module a family loads; anything else is imported by name."""
    module_name, _, attribute = entry.rpartition(".")
    if (SCRIPTS / f"{module_name}.py").exists():
        return load_script(module_name), attribute
    import importlib

    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module(module_name), attribute


@dataclass
class Spec:
    """The parsed command line of `telemetry-acceptance.py contracts`."""

    offline: bool = True
    all_modes: bool = False
    require_positive_and_negative: bool = False
    task_epoch: bool = False
    conserve_versions: bool = False
    require_class_coverage: bool = False
    deadline_scope: str = ""
    meter_deadline_s: int = 600
    require_counter_deltas: bool = False
    verify_phase_weights: bool = False
    verify_projection: bool = False
    verify_populations: bool = False
    verify_common_mask: bool = False
    verify_difficulty_scope: bool = False
    verify_fixture_identity: bool = False
    verify_note_binding: bool = False
    verify_source_merge: bool = False
    verify_authorization_chain: bool = False
    verify_suite_accounting: bool = False
    fault: "str | None" = None
    fault_matrix: bool = False
    root: "Path | None" = None  # the private fixture root, set by run_contracts

    def enabled(self, family: Family) -> bool:
        return any(getattr(self, flag, False) for flag in family.flags)


def _guarded(name: str, label: str, work) -> Verdict:
    """One family mode through the common exit mapping. `work` returns the mode's dict."""
    try:
        modes = work()
    except ContractError as err:
        return Verdict(name, "missing", f"{label}: {err}", {label: "unavailable"})
    except Exception as err:  # a check that crashes cannot judge anything
        return Verdict(name, "missing", f"{label}: harness defect: {err!r}", {label: "defect"})
    if modes.get("unavailable"):
        return Verdict(name, "missing", f"{label}: {modes.get('diagnostic', 'unavailable')}", modes)
    if modes.get("defect"):
        return Verdict(name, "missing", f"{label}: harness defect: {modes.get('diagnostic')!r}", modes)
    return Verdict(name, "proved", None, modes)


# Environment variables that redirect a run's record and spool away from the working ones.
ISOLATION_ENV = ("AGENTCTL_TELEMETRY_SPOOL", "AGENTCTL_TELEMETRY_DB")


def _without_isolation(work):
    """Call `work` with the record and spool resolved as the working profile resolves them,
    whatever an isolation override points this run's own writes to."""
    saved = {name: os.environ.pop(name, None) for name in ISOLATION_ENV}
    try:
        return work()
    finally:
        os.environ.update({name: value for name, value in saved.items() if value is not None})


def _stated(paths) -> dict:
    """Each path's size and modification time, None where nothing exists there."""
    out = {}
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            out[str(path)] = None
        else:
            out[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return out


def _production_writers() -> dict:
    """The working record and spool as they stand: the paths a production write would touch."""
    sys.path.insert(0, str(SCRIPTS))
    from lib import config_root

    def paths():
        return [config_root.telemetry_db(), config_root.telemetry_spool_dir()]

    return _without_isolation(lambda: _stated(paths()))


class OfflineGuard:
    """Keeps a run away from the working record and spool, and fails it when either changed.

    Inside the guard the record and spool resolve to a private directory of the run, so a
    product path that resolves them implicitly writes there. The working paths are stated
    before and after; a difference between the two states ends the run."""

    def __enter__(self) -> "OfflineGuard":
        self.before = _production_writers()
        self._private = tempfile.TemporaryDirectory(prefix="telemetry-acceptance-profile-")
        self._saved = {name: os.environ.get(name) for name in ISOLATION_ENV}
        os.environ["AGENTCTL_TELEMETRY_DB"] = os.path.join(self._private.name, "telemetry.sqlite")
        os.environ["AGENTCTL_TELEMETRY_SPOOL"] = os.path.join(self._private.name, "spool")
        return self

    def __exit__(self, *exc) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._private.cleanup()
        after = _production_writers()
        changed = [name for name in self.before if self.before[name] != after.get(name)]
        if changed:
            raise ContractError(f"production paths changed during the run: {sorted(changed)}")


def _positive_verdict(family: Family, spec: Spec) -> Verdict:
    verdict = _guarded(family.name, "positive", lambda: family.positive(spec))
    if verdict.kind == "proved" and not verdict.modes.get("ok"):
        return Verdict(family.name, "rejected", verdict.modes.get("diagnostic", "the positive mode failed"),
                       verdict.modes)
    return verdict


def _negative_verdict(family: Family, spec: Spec, fault: str) -> Verdict:
    """The faulted family's verdict: rejection passes, an escaped fault proves (and thereby
    fails the external negative control), a validator that cannot run is missing evidence."""
    if family.negative is None:
        return Verdict(family.name, "missing", f"family {family.name} declares fault {fault!r} but no path")
    verdict = _guarded(family.name, f"fault:{fault}", lambda: family.negative(spec, fault))
    if verdict.kind != "proved":
        return verdict
    rejected = verdict.modes.get("rejected", [])
    if rejected:
        return Verdict(family.name, "rejected", rejected[0], verdict.modes)
    return Verdict(family.name, "proved", None,
                   {**verdict.modes, "escaped": f"fault {fault!r} was not detected"})


def run_contracts(spec: Spec, families: list) -> "tuple[int, dict]":
    """Run every enabled family. Returns (exit code, report). Under `spec.fault` the family
    owning the fault runs on the altered private input; the named rejection must be that
    family's alone, or the run is a harness defect, not a rejection. With
    `--all-modes` or `--require-positive-and-negative` every fault of an enabled family also
    runs as a paired negative assertion: the validator must reject the altered fixture."""
    enabled = [f for f in families if spec.enabled(f)]
    if not enabled:
        return EXIT_HARNESS_DEFECT, {"ok": False, "acceptance": ACCEPTANCE_VERSION,
                                    "diagnostic": "no contract family is enabled"}
    faults = {fault: family for family in enabled for fault in family.faults}
    if spec.fault is not None and spec.fault not in faults:
        return EXIT_HARNESS_DEFECT, {"ok": False, "acceptance": ACCEPTANCE_VERSION,
                                    "diagnostic": f"unknown fault {spec.fault!r}; known: {sorted(faults)}"}
    paired = spec.all_modes or spec.require_positive_and_negative or spec.fault is not None
    verdicts: list = []
    try:
        with tempfile.TemporaryDirectory(prefix="telemetry-acceptance-") as root:
            spec.root = Path(root)
            for family in enabled:
                if not family.entries:
                    # a verdict that goes through no product path judges the harness alone
                    verdicts.append(Verdict(family.name, "missing", f"family {family.name} {NO_ENTRY}"))
                    continue
                if spec.fault is None and paired and not family.faults:
                    # a result required in both modes owes its paired negative: skipping the
                    # assertion for want of a fault is a defect of this harness, not a proof
                    verdicts.append(Verdict(family.name, "missing",
                                            f"family {family.name} declares no fault for its paired negative"))
                    continue
                if spec.fault is not None and spec.fault in family.faults:
                    verdicts.append(_negative_verdict(family, spec, spec.fault))
                else:
                    verdicts.append(_positive_verdict(family, spec))
                if spec.fault is None and paired:
                    for fault in family.faults:
                        negative = _negative_verdict(family, spec, fault)
                        if negative.kind == "rejected":
                            # the paired negative caught its fault: that is its pass condition
                            verdicts.append(Verdict(family.name, "proved",
                                                    f"fault {fault!r} rejected: {negative.diagnostic}",
                                                    negative.modes))
                        else:
                            verdicts.append(negative)
    except ContractError as err:
        return EXIT_HARNESS_DEFECT, {"ok": False, "acceptance": ACCEPTANCE_VERSION, "diagnostic": str(err)}
    report = {"acceptance": ACCEPTANCE_VERSION, "fault": spec.fault, "ok": True,
              "live_evidence": sorted({o for f in enabled for o in f.live}) or None,
              "families": [{"family": v.name, "kind": v.kind, "diagnostic": v.diagnostic, "modes": v.modes}
                           for v in verdicts]}
    missing = [v for v in verdicts if v.kind == "missing"]
    if missing:
        return EXIT_HARNESS_DEFECT, {**report, "ok": False,
                                     "diagnostic": f"missing evidence: {missing[0].name}: {missing[0].diagnostic}"}
    if spec.fault is not None:
        faulted = faults[spec.fault]
        verdict = next(v for v in verdicts if v.name == faulted.name)
        if verdict.kind == "rejected":
            others = [v for v in verdicts if v.name != faulted.name]
            if all(v.kind == "proved" for v in others):
                return REJECTED, {**report, "ok": False, "diagnostic": verdict.diagnostic}
            return EXIT_HARNESS_DEFECT, {**report, "ok": False,
                                         "diagnostic": f"the fault {spec.fault!r} is not the sole cause"}
        return PROVED, {**report, "diagnostic": f"fault {spec.fault!r} escaped detection in {faulted.name}"}
    escaped = [v for v in verdicts if v.modes.get("escaped")]
    if escaped:
        return REJECTED, {**report, "ok": False,
                          "diagnostic": f"the paired negative control failed: fault escaped detection in {escaped[0].name}"}
    rejected = [v for v in verdicts if v.kind == "rejected"]
    if rejected:
        return REJECTED, {**report, "ok": False, "diagnostic": rejected[0].diagnostic}
    return PROVED, report


def run_fault_matrix(spec: Spec, families: list) -> "tuple[int, dict]":
    """`--fault-matrix`: every registered fault must be detected (exit 1) when run alone.
    The matrix exits 0 only when every fault was caught by its own family. A matrix with no
    fault in it proves nothing: an enabled family that declares no fault is a harness defect,
    and so is one whose verdict goes through no product entry point."""
    rows, escaped, unarmed, unentered = {}, [], [], []
    for family in families:
        if not spec.enabled(family):
            continue
        if not family.faults:
            unarmed.append(family.name)
        if not family.entries:
            unentered.append(family.name)
        for fault in family.faults:
            single = replace(spec, fault=fault, fault_matrix=False, root=None)
            code, report = run_contracts(single, families)
            rows[fault] = {"exit": code, "family": family.name, "diagnostic": report.get("diagnostic")}
            if code != REJECTED:
                escaped.append(fault)
    if not rows or unarmed or unentered:
        if not rows:
            diagnostic = "the fault matrix ran no fault"
        else:
            silent = [name for name in unentered + unarmed]
            diagnostic = f"enabled families that name no product entry point or no fault: {sorted(silent)}"
        return EXIT_HARNESS_DEFECT, {"acceptance": ACCEPTANCE_VERSION, "ok": False, "faults": rows,
                                     "faultless_families": unarmed, "families_without_entry": unentered,
                                     "escaped": [], "diagnostic": diagnostic}
    return (PROVED if not escaped else REJECTED), {"acceptance": ACCEPTANCE_VERSION, "ok": not escaped,
                                                   "faults": rows, "escaped": escaped,
                                                   "diagnostic": None if not escaped else
                                                   f"faults escaped detection: {escaped}"}