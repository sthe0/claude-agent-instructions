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

import contextlib
import contextvars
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

# The events a family feeds a product writer on purpose, each as (kind, member, value): the row
# of a control that the export allowlist (lib/telemetry/allowlist.py) does not classify.
_FED_EVENTS: contextvars.ContextVar[tuple] = contextvars.ContextVar("fed_events", default=())


@contextlib.contextmanager
def fed_events(*shapes: tuple):
    """Inside the block a product writer may store, on purpose, an event of each shape given as
    (kind, member, value): a control writes a row the export allowlist classifies no member of.
    The suite's guard (scripts/tests/conftest.py) admits, inside the block alone, a row of that
    kind which holds that member explicitly with exactly that value and whose other members the
    allowlist classifies; every other row it refuses there as it refuses every row outside."""
    token = _FED_EVENTS.set(_FED_EVENTS.get() + tuple(shapes))
    try:
        yield
    finally:
        _FED_EVENTS.reset(token)


def fed_event_shapes() -> tuple:
    """The shapes declared for the context the caller runs in; none outside any block."""
    return _FED_EVENTS.get()


def load_script(name: str):
    """One of the product's command files (`telemetry-compare`), loaded once from `scripts/` so a
    family calls the command's real path instead of a copy of its rules."""
    if name not in _SCRIPTS:
        import importlib.util

        path = SCRIPTS / f"{name}.py"
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
        module = importlib.util.module_from_spec(spec)
        # Named before it runs: a class the file defines at import looks itself up here.
        sys.modules[spec.name] = module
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
    the pass condition of a negative mode; an empty list is an escaped fault. A mode the
    family declares before its path exists is ``None``: the run then reports the family as
    missing evidence, never as a proof.

    ``entries`` names the product's functions the verdict goes through (`module.function`, a
    command file of `scripts/` loaded as a family loads it). A verdict is the product's only
    when the product took part: a family that names none judges the harness alone, and the run
    reports it as missing evidence rather than a result.
    """

    name: str
    flags: tuple
    positive: "object | None"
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
    require_agreed_k1: bool = False
    # The substrate mode's own reading, which no other mode raises.
    substrate: bool = False
    expect_threshold: "float | None" = None
    min_calibration_findings: int = 3
    fault: "str | None" = None
    fault_matrix: bool = False
    root: "Path | None" = None  # the private fixture root, set by run_contracts
    # The switches of the automatic owner's control, which `contracts` cannot raise.
    isolate: bool = False
    require_singleton: bool = False
    preserve_meter: bool = False
    # The report mode's own reading of both populations, which no other mode raises.
    report: bool = False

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


def _working_telemetry_dir() -> str:
    """The working telemetry directory as the profile resolves it: record, spools, meter, locks."""
    sys.path.insert(0, str(SCRIPTS))
    from lib import config_root

    return str(config_root.telemetry_dir())


# The open flags that make an open a write. An appending open is a writing open as well, so the
# append flag need not be named here.
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
# The events of this process that would change something under the watched directory, by the
# paths each one names: one path, both paths of a move, or the link a link event creates.
ONE_PATH = ("open", "os.remove", "os.rmdir", "os.mkdir", "sqlite3.connect", "shutil.rmtree")
LINK = ("os.link", "os.symlink")
# The events at which a child process starts. The last argument of each is the environment the
# child starts with, or None to inherit this process's.
LAUNCH_EVENTS = ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.spawn")
_WATCHED: "dict | None" = None  # the working telemetry directory watched, and the attempts on it
_WATCH_INSTALLED = False


def _attempt(event, path) -> "str | None":
    """The attempt an event names under the watched directory, or None when it names another
    path. A name is taken as it stands when it already lies under the directory and is resolved
    by the system otherwise."""
    text = os.fsdecode(path)
    if event == "sqlite3.connect" and text.startswith("file:"):
        text = text[len("file:"):].split("?", 1)[0]
    root = _WATCHED["root"] + os.sep
    if not text.startswith(root):
        real = os.path.realpath(text)
        if real != _WATCHED["root"] and not real.startswith(root):
            return None
    return f"{event} {text}"


def _audit(event, args) -> None:
    """Refuses an attempt of this process on the working telemetry before it takes effect, and
    records it in `_WATCHED["hits"]`; the guard then fails the run naming every attempt, also
    when the run's own code caught the refusal and went on."""
    watched = _WATCHED
    if watched is None:
        return
    if event in LAUNCH_EVENTS:
        env = args[-1]  # a child started with this process's environment inherits the private paths
        if env is not None and any(env.get(name) != os.environ.get(name) for name in ISOLATION_ENV):
            attempt = f"{event}: a child would start without the run's private paths"
        else:
            return
    elif event == "open":
        path, mode, flags = args
        if isinstance(path, int) or not (isinstance(flags, int) and flags & WRITE_FLAGS):
            return
        attempt = _attempt(event, path)
    elif event == "os.rename":
        attempt = _attempt(event, args[0]) or _attempt(event, args[1])
    else:
        attempt = _attempt(event, args[1] if event in LINK else args[0]) if event in ONE_PATH + LINK else None
    if attempt is None:
        return
    if attempt not in watched["hits"]:
        watched["hits"].append(attempt)
    raise ContractError(f"{attempt}: refused, the working telemetry is not the run's to write")


class OfflineGuard:
    """Keeps a run away from the working telemetry: the run's own process cannot write it, and a
    child the run starts writes it by no path a profile resolves.

    Inside the guard the record and the spool resolve to a private directory of the run, so a
    product path that resolves them implicitly writes there. What the run's own process would
    still change under the working directory is refused as it is attempted, before anything
    changes: an open for writing (an append included), a move, a removal, a directory made or
    removed, a database connection, a link made. A child of the run inherits the private paths,
    and a launch that would give the child another environment starts only when that
    environment carries them as well. Each refused attempt fails the run and is named in its
    diagnostic, also when the run's own code caught the refusal and went on.

    What is not seen is not charged. The watch follows the paths an operation names, so an
    operation that names only a descriptor, or a name relative to an open directory, is not
    resolved. No operation of another process is watched, whether a session beside the run or
    a child that was given the working path by name. The directory's state before and after the
    run is not compared for them: the sessions beside a run write there as well, and such a
    state cannot tell their writes from the run's."""

    def __enter__(self) -> "OfflineGuard":
        self._private = tempfile.TemporaryDirectory(prefix="telemetry-acceptance-profile-")
        self._saved = {name: os.environ.get(name) for name in ISOLATION_ENV}
        os.environ["AGENTCTL_TELEMETRY_DB"] = os.path.join(self._private.name, "telemetry.sqlite")
        os.environ["AGENTCTL_TELEMETRY_SPOOL"] = os.path.join(self._private.name, "spool")
        global _WATCHED, _WATCH_INSTALLED
        if not _WATCH_INSTALLED:
            sys.addaudithook(_audit)
            _WATCH_INSTALLED = True
        root = os.path.realpath(_without_isolation(_working_telemetry_dir))
        self._outer, _WATCHED = _WATCHED, {"root": root, "hits": []}
        self._hits = _WATCHED["hits"]
        return self

    def __exit__(self, *exc) -> None:
        global _WATCHED
        hits, _WATCHED = self._hits, self._outer
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._private.cleanup()
        if hits:
            raise ContractError(f"production paths the run tried to write; each attempt was refused: {hits}")


def unreached(entry: str) -> "str | None":
    """Why an entry names no product path the run can reach, or None: the entry is neither
    importable nor an attribute of its module."""
    try:
        module, attribute = resolve(entry)
        if not hasattr(module, attribute):
            return f"entry {entry!r} names no attribute of its module"
    except Exception as err:  # an entry the run cannot import is evidence it cannot reach
        return f"entry {entry!r} cannot be resolved: {err!r}"
    return None


def _unentered(family: Family) -> "str | None":
    """Why the family's verdict goes through no product path it can reach, or None: it names no
    entry point, or one it names cannot be reached."""
    if not family.entries:
        return NO_ENTRY
    for entry in family.entries:
        reason = unreached(entry)
        if reason:
            return reason
    return None


def _positive_verdict(family: Family, spec: Spec) -> Verdict:
    verdict = _guarded(family.name, "positive", lambda: family.positive(spec))
    if verdict.kind == "proved" and not verdict.modes.get("ok"):
        return Verdict(family.name, "rejected", verdict.modes.get("diagnostic", "the positive mode failed"),
                       verdict.modes)
    return verdict


def _positive_or_pending(family: Family, spec: Spec) -> Verdict:
    """The family's positive mode. A family declared before its path exists is pending, never
    a proof."""
    if family.positive is None:
        return Verdict(family.name, "missing", f"family {family.name} names no positive path")
    return _positive_verdict(family, spec)


def _negative_verdict(family: Family, spec: Spec, fault: str) -> Verdict:
    """The faulted family's verdict: rejection passes, an escaped fault proves (and thereby
    fails the external negative control), a validator that cannot run is missing evidence."""
    if family.negative is None:
        return Verdict(family.name, "missing", f"family {family.name} declares fault {fault!r} but no path")
    verdict = _guarded(family.name, f"fault:{fault}", lambda: family.negative(spec, fault))
    if verdict.kind != "proved":
        return verdict
    rejected, admitted = verdict.modes.get("rejected", []), verdict.modes.get("escaped")
    # A path the product admitted is the finding. The fault is refused only when no path admitted
    # it; refusals on the other paths do not make it so.
    if rejected and not admitted:
        return Verdict(family.name, "rejected", rejected[0], verdict.modes)
    escaped = f"fault {fault!r} was not detected"
    return Verdict(family.name, "proved", None,
                   {**verdict.modes, "escaped": f"{escaped}: {admitted}" if admitted else escaped})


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
                unentered = _unentered(family)
                if unentered:
                    # a verdict that goes through no product path judges the harness alone
                    verdicts.append(Verdict(family.name, "missing", f"family {family.name} {unentered}"))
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
                    # a family declared before its path exists is pending, never a proof
                    verdicts.append(_positive_or_pending(family, spec))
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
    The matrix exits 0 only when every fault was caught by its own family. A fault whose run
    gave no verdict, as one whose negative mode cannot run, was not detected and was not
    admitted: it is missing evidence. A matrix with no fault in it proves nothing: an enabled
    family that declares no fault is a harness defect, and so is one whose verdict goes through
    no product entry point."""
    rows, escaped, unarmed, unentered, not_run = {}, [], [], [], []
    for family in families:
        if not spec.enabled(family):
            continue
        if not family.faults:
            unarmed.append(family.name)
        if _unentered(family):
            unentered.append(family.name)
        for fault in family.faults:
            single = replace(spec, fault=fault, fault_matrix=False, root=None)
            code, report = run_contracts(single, families)
            rows[fault] = {"exit": code, "family": family.name, "diagnostic": report.get("diagnostic")}
            if code == MISSING_EVIDENCE:
                not_run.append(fault)
            elif code != REJECTED:
                escaped.append(fault)
    report = {"acceptance": ACCEPTANCE_VERSION, "faults": rows, "faultless_families": unarmed,
              "families_without_entry": unentered, "escaped": escaped, "not_run": not_run}
    if not rows or unarmed or unentered:
        diagnostic = ("the fault matrix ran no fault" if not rows else
                      "enabled families that name no product entry point or no fault: "
                      f"{sorted(unentered + unarmed)}")
        return EXIT_HARNESS_DEFECT, {**report, "ok": False, "diagnostic": diagnostic}
    if not_run:
        return EXIT_HARNESS_DEFECT, {**report, "ok": False,
                                      "diagnostic": f"faults that gave no verdict: {not_run}"}
    return (PROVED if not escaped else REJECTED), {
        **report, "ok": not escaped, "diagnostic": None if not escaped else
        f"faults escaped detection: {escaped}"}


def _held_to(spec: Spec, families: list, report: dict) -> "tuple[int, dict]":
    """The exit of a fault matrix the command line holds to one fault (`--fault-matrix` with
    `--fault NAME`), which is how a negative control asks for one fault of a command line that
    runs the matrix. The matrix runs whole and is reported whole. The named fault decides the
    exit only on a completed stand, where every fault gave a verdict, no other fault escaped
    and the family that owns the fault has just proved its own positive mode: there its row
    decides as its run alone would, 1 with its named diagnostic when its family refused it and 0
    when it escaped. A fault that could not run, a faultless family or one without a product
    path, another fault that escaped (an unrelated failure, as a family whose positive mode
    fails in another row), a positive mode of the owning family that did not prove (the row of
    its own fault runs that family's negative mode alone, so on a stand of that one family a
    broken positive mode would otherwise read as a refusal) or a fault no enabled family owns
    answers 2: that is no answer about the named fault."""
    fault, rows = spec.fault, report["faults"]
    if fault not in rows:
        return EXIT_HARNESS_DEFECT, {**report, "ok": False, "held_to": fault, "diagnostic":
                                     f"unknown fault {fault!r}; known: {sorted(rows)}"}
    unfinished = (report["faultless_families"] or report["families_without_entry"]
                  or report["not_run"])
    others = [escaped for escaped in report["escaped"] if escaped != fault]
    if unfinished or others:
        why = (report["diagnostic"] if unfinished else
               f"faults escaped detection beside the fault held to: {others}")
        return EXIT_HARNESS_DEFECT, {**report, "ok": False, "held_to": fault, "diagnostic": why}
    # The family whose negative mode decided the row is the one named in it; where two name one
    # fault, the later run decides both alike.
    owner = next(family for family in families if family.name == rows[fault]["family"])
    with tempfile.TemporaryDirectory(prefix="telemetry-acceptance-") as root:
        spec.root = Path(root)
        control = _positive_or_pending(owner, spec)
    if control.kind != "proved":
        return EXIT_HARNESS_DEFECT, {**report, "ok": False, "held_to": fault, "diagnostic":
                                     f"the positive control of {owner.name} did not prove: "
                                     f"{control.diagnostic}"}
    return (rows[fault]["exit"],
            {**report, "ok": rows[fault]["exit"] == PROVED, "held_to": fault,
             "diagnostic": rows[fault]["diagnostic"]})


def run_guarded(spec: Spec, families: list) -> "tuple[int, dict]":
    """One contract run, the fault matrix or a matrix held to one fault, each inside the offline
    guard: the exit code and the report. An attempt on the working telemetry that the guard
    refused is missing evidence whatever the families had proved by then."""
    try:
        with OfflineGuard():
            if spec.fault_matrix:
                code, report = run_fault_matrix(spec, families)
                return (code, report) if spec.fault is None else _held_to(spec, families, report)
            return run_contracts(spec, families)
    except ContractError as err:
        return EXIT_HARNESS_DEFECT, {"ok": False, "acceptance": ACCEPTANCE_VERSION, "diagnostic": str(err)}