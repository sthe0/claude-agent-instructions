"""The `automatic` mode of the acceptance command (R1, R2, R5, R7, R8).

The mode is the order's contract run of the automatic archive delivery in two parts. The
flags it shares with `contracts` enable the same contract families, which run here as there
against the product's own paths, in the private profile the offline guard makes; the meter
deadline is given to it as an input and has no default here. Its own
three switches ask one more control of the product, that of the profile's one automatic
archive owner: the owner delivers in an isolated profile and writes nowhere else
(`--isolate`), a profile has no second owner while one holds it (`--require-singleton`), and
the lightweight meter keeps its progress through the owner's work (`--preserve-meter`). A
second owner started on the private input while the first holds it is the fault
`overlapping-writers`. The order's negative control is the positive command line, which runs
the fault matrix, with that fault named: the matrix is run and reported whole, and on a
completed stand, where every fault gave a verdict, no other escaped and the owner has just
proved its own positive check, the exit is that of the named fault's row (`held_to` in the
report). Anything else the stand lacks answers 2.

The owner's control names the functions the delivery must hold in `lib.telemetry.automatic`,
the module the order names for the automatic delivery. A delivery without them answers 2 and
names each function it lacks: a control that reaches no product path has no verdict to give,
and one that names no path of its own is pending, never a proof. The paths of the control are
written with that module.

The report names the candidate a run judges: the commit the delivery tree stands at and the
tree that commit holds, read before and after the run. A tracked path that differs from the
commit, a tracked path git is told not to report changes of (assume-unchanged, skip-worktree),
an untracked path under `scripts/` that a run would load beside the committed files, or a
tree that moved while the run read it leaves the candidate unidentified. A proof, or a refusal
of the named fault, read on such a tree is no statement about the candidate: the run answers
2, keeps what it read under `found` and names the first way the tree differs.
"""
from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

from lib.telemetry import acceptance

PROVED, REJECTED, MISSING = acceptance.PROVED, acceptance.REJECTED, acceptance.MISSING_EVIDENCE
COMMAND = "automatic"
GIT_TIMEOUT_S = 30
# What a run of git in the delivery tree must not inherit: anything Git reads of the run's
# environment, which could point it at another tree, another index, another configuration or
# another history.
GIT_INHERITED = "GIT_"
# The options of the mode's row that no contract family reads.
OPTIONS = ("deadline_scope", "meter_deadline_s", "fault", "fault_matrix")
# Each switch of the owner's control asks one thing of the product.
OWNER_ASKS = {
    "isolate": "the owner delivers in an isolated profile and writes nowhere else",
    "require_singleton": "a profile has no second archive owner while one holds it",
    "preserve_meter": "the lightweight meter keeps its progress through the owner's work",
}
# The fault and the switch whose control finds it.
OWNER_FAULTS = {"overlapping-writers": "require_singleton"}
# The functions of the automatic delivery the owner's control goes through: one bounded delivery
# on the profile the environment resolves, and what the owner reports of that profile.
ENTRIES = ("lib.telemetry.automatic.deliver", "lib.telemetry.automatic.status")
# What an offline run does not take of the owner's control.
LIVE = ("the working profile's archive delivered by its own automatic owner: no run starts it, "
        "so it is the separately authorized pilot's and service's evidence",)
OWNER = acceptance.Family("archive-owner", tuple(OWNER_ASKS), None, None, tuple(OWNER_FAULTS),
                          live=LIVE, entries=ENTRIES)
# What `ls-files -v` prints before a tracked path it is told not to report changes of: a
# lowercase tag is assume-unchanged whatever its letter, `S` is skip-worktree, and `s` is both.
MARKED = "a tracked path is marked so git reports no change of it"
# What a read keeps from Git's own side: it takes no optional lock of the repository, so it writes
# nothing, not even a refreshed index, and no replacement ref or graft file stands in for a commit.
GIT_OWN = {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}


def _git(root: Path, *words: str) -> "tuple[int | None, str, str]":
    """(the exit code, what the command printed, what it could not do) of one read-only command
    of git in `root`, run with nothing of the environment that Git reads: no repository, index,
    configuration or history the run's environment names. A git that cannot be run or read in
    time answers no code."""
    try:
        done = subprocess.run(["git", "-C", str(root), *words], capture_output=True, text=True,
                              check=False, timeout=GIT_TIMEOUT_S,
                              env={name: value for name, value in os.environ.items()
                                   if not name.startswith(GIT_INHERITED)} | GIT_OWN)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, "", type(error).__name__
    return done.returncode, done.stdout, done.stderr


def candidate_tree(tree: "Path | None" = None) -> dict:
    """The candidate a run of the command judges: the commit the delivery tree stands at and
    the tree that commit holds, identified when nothing a run can load differs from the
    commit. Each way it differs is named. A tracked path git is told not to report changes
    of is named as well: the status does not show whether that path differs."""
    root = Path(tree) if tree is not None else acceptance.SCRIPTS.parent
    candidate = {"head": None, "tree": None, "identified": False, "changes": []}
    changes = candidate["changes"]
    # one commit read names both: the commit it stands at and the tree that commit holds
    code, ids, _ = _git(root, "log", "-1", "--format=%H%n%T")
    if code is None:
        changes.append("git could not be run")
        return candidate
    if code != 0 or len(ids.split()) != 2:
        changes.append("git names no commit and tree for this directory")
        return candidate
    candidate["head"], candidate["tree"] = ids.split()
    for difference, words, changes_of in (("a tracked path differs from the commit",
                                          ("status", "--porcelain", "--untracked-files=no"),
                                          list),
                                         ("an untracked path under scripts/",
                                          ("ls-files", "--others", "--exclude-standard", "--",
                                           "scripts"), list),
                                         (MARKED, ("ls-files", "-v"), _marked)):
        code, lines, _ = _git(root, *words)
        if code != 0:
            changes.append(f"git could not read whether {difference}")
        changes += [f"{difference}: {change}" for change in changes_of(lines.splitlines())]
    candidate["identified"] = not changes
    return candidate


def _marked(lines: list) -> list:
    """Of what `ls-files -v` prints, the paths git is told not to report changes of, each with
    the marks that tell it so. A lowercase tag is assume-unchanged, whatever its letter: a path
    that carries skip-worktree as well is printed with `s`, and its tag is no `S` then."""
    marked = []
    for line in lines:
        tag = line[:1]
        marks = ((["assume-unchanged"] if tag.islower() else [])
                 + (["skip-worktree"] if tag in "Ss" else []))
        if marks:
            marked.append(f"{', '.join(marks)}: {line[2:]}")
    return marked


def option_refusals(args) -> list:
    """Why the options as given are no ask the mode can run. The meter deadline is an input of
    the contract families here and is given no default: a number the command line does not
    name is not put in its place."""
    deadline = getattr(args, "meter_deadline_s", None)
    if deadline is None:
        return ["missing input: --meter-deadline-s is not given"]
    if deadline <= 0:
        return [f"unrecognized option value: --meter-deadline-s {deadline} is no positive number "
                "of seconds"]
    return []


def spec_of(args) -> acceptance.Spec:
    """The contract run the options ask for: every field of the contract specification the
    parsed command line carries, the flags of the contract families and the owner's switches
    alike."""
    return acceptance.Spec(**{field.name: getattr(args, field.name)
                               for field in dataclasses.fields(acceptance.Spec)
                               if hasattr(args, field.name)})


def unreached() -> list:
    """The owner's functions this delivery does not hold, each with why."""
    return [reason for reason in (acceptance.unreached(entry) for entry in ENTRIES) if reason]


def owed(families: list) -> list:
    """The evidence this version of the mode cannot take, one row per item: the live evidence
    the contract families and the owner's control owe, and each product function the control
    names that the delivery does not hold."""
    rows = [{"mode": COMMAND, "kind": "live evidence", "source": family.name, "obligation": obligation}
            for family in (*families, OWNER) for obligation in family.live]
    return rows + [{"mode": COMMAND, "kind": "product entry", "source": OWNER.name, "obligation": obligation}
                   for obligation in unreached()]


def unread_candidate(before: dict, after: dict, code: int, fault: "str | None") -> "str | None":
    """Why the verdict a run gave is no statement about the candidate, or None when it is one.
    A refusal of the named fault is told from a proof or a refusal of another run, so that the
    order's negative control cannot pass on files that are not the candidate's."""
    moved = _moved(before, after)
    if moved:
        return f"the delivery tree changed during the run: {moved}"
    if after["identified"]:
        return None
    if code == REJECTED and fault is not None:
        return (f"the fault {fault!r} was refused on a tree that is not the candidate's, so the "
                f"refusal is no evidence about the candidate: {after['changes'][0]}")
    return f"the candidate is not identified by its tree: {after['changes'][0]}"


def _moved(before: dict, after: dict) -> "str | None":
    """How two readings of the delivery tree differ, in one line, or None when they do not. The
    ways the tree differs are compared as one set: the order they were read in is no change."""
    for name in ("head", "tree"):
        if before[name] != after[name]:
            return f"its {name} read {before[name]} before the run and {after[name]} after it"
    went = [change for change in before["changes"] if change not in after["changes"]]
    if went:
        return f"a difference was read before the run and not after it: {went[0]}"
    came = [change for change in after["changes"] if change not in before["changes"]]
    if came:
        return f"a difference was read after the run and not before it: {came[0]}"
    return None


def automatic(args, families: list) -> "tuple[int, dict]":
    """The mode's exit code and report. A delivery that holds no path of the owner's control
    answers 2 and names what it lacks. A proof, and a refusal of the named fault, are statements
    about the candidate alone: they are given as such only when the delivery tree is identified
    by its commit and reads the same before and after the run."""
    asked = {name: getattr(args, name, None) for name in OPTIONS}
    report = {"command": COMMAND, "acceptance": acceptance.ACCEPTANCE_VERSION, "asked": asked,
              "owner": {"switches": {name: getattr(args, name, False) for name in OWNER_ASKS},
                        "unreached": unreached()}}
    refused = option_refusals(args)
    if refused:
        return MISSING, {**report, "ok": False, "refused": refused, "diagnostic": refused[0]}
    spec = spec_of(args)
    enabled = [family for family in (*families, OWNER) if spec.enabled(family)]
    owed_live = [{"family": family.name, "obligation": obligation}
                 for family in enabled for obligation in family.live]
    if not spec.offline and owed_live:
        return MISSING, {**report, "ok": False, "missing_inputs": owed_live,
                         "diagnostic": f"missing input: live evidence for {owed_live[0]['family']}: "
                                       f"{owed_live[0]['obligation']}"}
    before = candidate_tree()
    code, run = acceptance.run_guarded(spec, (*families, OWNER))
    after = candidate_tree()
    report = {**report, **run, "live_evidence": sorted({item["obligation"] for item in owed_live}) or None,
              "candidate": after}
    if code in (PROVED, REJECTED):
        not_about = unread_candidate(before, after, code, spec.fault)
        if not_about:
            found = {"exit": code, "diagnostic": run.get("diagnostic")}
            return MISSING, {**report, "ok": False, "found": found, "diagnostic": not_about}
    return code, report
