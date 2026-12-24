"""Difficulty declaration, investigation, critique and normalization subcommands.

Moved verbatim from cli.py; see cli.py for the command table."""
from __future__ import annotations

from . import gates, runtime_host, exempt_paths
from .directive import Directive
from .dispatch import Runner
from .state import (
    Critique,
    Declaration,
    canonical_failure_address,
    canonical_normalization_destination,
    FAILURE_ADDRESS_ALIASES,
    FAILURE_ADDRESS_VALUES,
    Investigation,
    Node,
    Normalization,
    NORMALIZATION_DESTINATION_ALIASES,
    NORMALIZATION_DESTINATIONS,
    NORMALIZATION_LEVELS,
    Difficulty,
    SessionState,
)
from .store import StateStore
import datetime as dt
import os
import subprocess
from dataclasses import asdict
from lib import config_root
from lib.telemetry import cause as cause_lib
from .cli_common import (
    REPO_ROOT,
    _utcnow,
    live,
    _open_difficulty,
    _difficulty_cap_directive,
    _plan_review_release_active,
    _sync_release_anchor,
    _log_gate,
    _attach_advisories,
    _require,
    _normalize_record_fields,
    _log_normalize_event,
)


NESTED_DIFFICULTY_ORIGINS = ("replan", "normalize", "stage")


def _escalation_link(difficulty, parent_link: dict | None) -> dict:
    """The typed `escalated_to` link of `difficulty` to its session's parent: the parent
    session, its stage and the norm digest the `parent` norm target was taken against;
    empty when the record names no such target or the session has no parent. Shared by
    `critique`, which routes the fault, and `difficulty-close`, which moves a nested
    record's routing onto the record that resumes."""
    parent_norm = next((t for t in difficulty.norm_targets
                        if t.get("kind") == gates.NORM_TARGET_KIND_PARENT), None)
    if parent_norm is None or not parent_link:
        return {}
    return {"parent_session": parent_link["parent_session"],
            "stage_index": parent_link["stage_index"],
            "norm_digest": parent_norm["baseline"]}


def _filing_time() -> str:
    return dt.datetime.fromtimestamp(_utcnow(), dt.timezone.utc).isoformat(timespec="seconds")


def _stamp_first_routing(difficulty, filed_at: str | None = None) -> None:
    """Date `difficulty` when it carries an escalation link and no date yet. The date is
    the first routing's and is never rewritten -- not by a later critique, not by a nested
    close, and not when a write empties the link (the date stays, the link goes)."""
    if difficulty.escalated_to and not difficulty.filed_at:
        difficulty.filed_at = filed_at or _filing_time()


def _earliest_filing(records) -> str | None:
    """The earliest `filed_at` among the dated `records` and everything filed under them."""
    dated = [(dt.datetime.fromisoformat(r.filed_at), r.filed_at)
             for r in gates.with_descendants(records) if r.filed_at]
    return min(dated)[1] if dated else None


def _release_reflection_open(state: SessionState) -> bool:
    """True while a plan-review or cross-axis release is active at a node other than
    DIAGNOSING and RESOLVED: the reflection exit's difficulty commands run there, without
    the node moving, because the release is where the budget runs out -- not a failure."""
    return (state.node not in (Node.DIAGNOSING.value, Node.RESOLVED.value)
            and _plan_review_release_active(state))


def _require_diagnosing(state: SessionState, *, admit_release: bool = False) -> Directive | None:
    """`admit_release` lets the reflection exit's commands (declare, investigate,
    critique, normalize) run outside DIAGNOSING while a plan-review release is active."""
    if state.node != Node.DIAGNOSING.value and not (admit_release and _release_reflection_open(state)):
        return Directive(
            False, state.node, "noop",
            f"difficulty commands run only in the DIAGNOSING cycle; node={state.node}",
        )
    if state.difficulty is None and _open_difficulty(state) is None:
        return _difficulty_cap_directive(state, "a difficulty record cannot be opened")
    return None


def _supersede_for_release(state: SessionState) -> None:
    """Under a plan-review release a re-declared difficulty is a fresh record, never the
    earlier one's investigation, critique and normalization under a new declaration (its
    id would change while its content did not). The replaced record is logged whole."""
    old = state.difficulty
    if old is None or (old.declaration is None and old.investigation is None
                       and old.critique is None and old.normalization is None):
        return
    state.log("difficulty_superseded", uid=old.uid, record=asdict(old))
    state.difficulty = Difficulty(level=old.level, parent_uid=old.parent_uid, origin=old.origin,
                                  met_in=old.met_in, host=old.host)


# Test seam for `--norm-target` classification, mirroring exempt_paths.SCRATCH_ROOTS_ENV:
# os.pathsep-separated directories that, when set and non-empty, REPLACE the whole root
# set (the scratch exclusion included).
NORM_ROOTS_ENV = "AGENTCTL_NORM_ROOTS"


def _under_root(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _checkout_of(path: str) -> tuple[str, str, str] | None:
    """(top level, git dir, common dir), as realpaths, of the checkout holding `path`;
    None outside one."""
    start = path if os.path.isdir(path) else os.path.dirname(path)
    try:
        run = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel", "--absolute-git-dir",
             "--git-common-dir"],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = run.stdout.splitlines()
    if run.returncode != 0 or len(lines) != 3:
        return None
    top, git_dir, common = lines
    if not os.path.isabs(common):
        common = os.path.join(start, common)
    return os.path.realpath(top), os.path.realpath(git_dir), os.path.realpath(common)


def _is_memory_path(rp: str) -> bool:
    if "/memory-global/" in rp or "/agent-memory/" in rp:
        return True
    roots = {os.path.realpath(str(r)) for r in config_root.projects_roots()}
    roots.add(os.path.realpath(str(config_root.agent_home() / "projects")))
    for root in roots:
        if rp.startswith(root + os.sep):
            parts = rp[len(root) + 1:].split(os.sep)
            if len(parts) >= 3 and parts[0] and parts[1] == "memory":
                return True
    return False


def _session_plan_paths(state: SessionState) -> set[str]:
    """Every plan file this session has installed or submitted: a norm target must not be
    one, since its bytes move with the plan rather than with a norm edit."""
    paths = {state.plan_path, state.plan_snapshot_path,
             *(f.plan_path for f in state.plan_stack),
             *(e.get("plan") for e in state.history if isinstance(e, dict))}
    return {os.path.realpath(p) for p in paths if p and isinstance(p, str)}


def _norm_file_refusal(state: SessionState, target: str) -> str | None:
    """Why `target` cannot be a file norm target, or None when it can. Classified on the
    realpath, by the norm-bearing roots: a linked worktree of the instructions repo, a
    memory root, and the agent home's skills/ and plans/."""
    rp = os.path.realpath(target)
    if not os.path.isfile(rp):
        return f"--norm-target {target!r} is not an existing file"
    if rp in _session_plan_paths(state):
        return (f"--norm-target {target!r} is this session's own plan; name the stage "
                f"norm instead as stage:<n>")
    override = os.environ.get(NORM_ROOTS_ENV)
    if override:
        roots = [os.path.realpath(r) for r in override.split(os.pathsep) if r]
        if any(_under_root(rp, r) for r in roots):
            return None
        return f"--norm-target {target!r} is under none of the {NORM_ROOTS_ENV} roots"
    if any(_under_root(rp, os.path.realpath(r)) for r in exempt_paths._gate_scratch_roots()):
        return f"--norm-target {target!r} is scratch, not a norm-bearing file"
    own_repo = _checkout_of(str(REPO_ROOT))
    here = _checkout_of(rp)
    if own_repo is not None and here is not None and here[2] == own_repo[2]:
        if here[1] != here[2]:
            return None  # a linked worktree of the instructions repo
        if "/memory-global/" not in rp:
            return (f"--norm-target {target!r} is in the canonical instructions checkout, "
                    f"which is read-only to sessions; name the same file in a linked "
                    f"worktree")
    if _is_memory_path(rp):
        return None
    for root in (config_root.skills_dir(), config_root.plans_dir()):
        if _under_root(rp, os.path.realpath(str(root))):
            return None
    return (f"--norm-target {target!r} is not under a norm-bearing root (a linked worktree "
            f"of the instructions repo, a memory root, or the agent home's skills/ or "
            f"plans/)")


def _snapshot_norm_targets(state: SessionState, targets: list[str]) -> tuple[list[dict], str | None]:
    """The `norm_targets` entries for a normative critique's --norm-target values, or
    the first refusal. A stage target is snapshotted from the live state's stage -- the
    stage that actually ran, which refinement replans rebuild and `--renormalize` patches
    -- never from a plan file, which is editable while DIAGNOSING. A stage the state does
    not hold is refused, not read from the approved snapshot, which `--renormalize`
    leaves on the approved bytes.

    `parent` names the norm of the stage that spawned this session: it is snapshotted from
    the adopted handoff (`parent_link.norm_digest`), needs a linked session, and stands
    alone -- the child cannot edit that norm, it hands the fault back with REPLAN."""
    entries: list[dict] = []
    for raw in targets:
        raw = (raw or "").strip()
        if raw == gates.NORM_TARGET_PARENT:
            if len(targets) != 1:
                return [], (f"--norm-target {gates.NORM_TARGET_PARENT} stands alone: the norm of "
                            f"the parent stage is not this session's to edit, so a fault "
                            f"routed to it is handed back with REPLAN, not mixed with "
                            f"targets this session's own replan would change")
            link = state.parent_link
            if link is None or not link.get("norm_digest"):
                return [], (f"--norm-target {gates.NORM_TARGET_PARENT} names the norm of the "
                            f"stage that spawned this session; this session holds no "
                            f"norm handoff (it is not linked to a parent stage)")
            entries.append({"target": gates.NORM_TARGET_PARENT,
                            "kind": gates.NORM_TARGET_KIND_PARENT,
                            "baseline": link["norm_digest"], "source": "critique"})
            continue
        if raw.startswith("stage:"):
            try:
                index = int(raw[len("stage:"):])
            except ValueError:
                return [], f"--norm-target {raw!r}: stage:<n> needs an integer stage index"
            try:
                stage = state.stage(index)
            except KeyError:
                return [], f"--norm-target {raw!r}: the current plan has no stage {index}"
            entries.append({"target": f"stage:{index}", "kind": "stage",
                            "baseline": gates.stage_norm_digest(stage), "source": "critique"})
            continue
        if not raw:
            return [], "--norm-target must not be empty"
        path = os.path.normpath(raw if os.path.isabs(raw) else os.path.abspath(raw))
        refusal = _norm_file_refusal(state, path)
        if refusal:
            return [], refusal
        entry = {"target": path, "kind": "file",
                 "baseline": gates.file_norm_digest(path), "source": "critique"}
        prescription = gates.prescription_snapshot(path)
        if prescription is not None:
            entry["prescription"] = prescription
        entries.append(entry)
    return entries, None


def _record_normalization_waiver(args, state: SessionState, store: StateStore,
                                 waiver: str) -> Directive:
    """`normalize --normalization-waiver <reason>` at DIAGNOSING: the open record is
    declared to expose a genuinely one-off factor, so it carries the reason instead of a
    Normalization. It is the only way a NESTED record closes (`difficulty-close`) without
    a factor; the root record closes through `replan`'s own waiver, which `replan` itself
    files on the record. Refused for the root record (the stored field would be inert
    there: `replan` never reads it), for an empty reason, alongside a `--factor`, and for
    a record that names norm targets -- those must be delivered by the closing plan, not
    waived."""
    d = state.difficulty
    refusal = None
    if not state.difficulty_stack:
        refusal = ("the open record is the root difficulty, which closes through replan: "
                   "pass --normalization-waiver to `replan`, not to normalize")
    elif not waiver.strip():
        refusal = "normalization waiver reason must not be empty"
    elif (getattr(args, "factor", None) or "").strip():
        refusal = ("normalize takes either --factor (the re-norming record) or "
                   "--normalization-waiver (a one-off factor), not both")
    elif d.norm_targets:
        refusal = ("the difficulty record names norm target(s) the closing plan must "
                   "change; a --normalization-waiver is not accepted for it")
    if refusal:
        _log_gate(state, "normalization_waiver", [refusal], passed=False)
        return Directive(False, state.node, "normalize", refusal, data={"blockers": [refusal]})
    d.normalization_waiver = waiver.strip()
    state.log("normalization_waived", reason=d.normalization_waiver, uid=d.uid)
    _log_gate(state, "normalization_waiver", [], passed=True)
    store.save(state)
    return Directive(True, state.node, "replan",
                     "one-off factor recorded on the nested record as a normalization "
                     "waiver; it may now difficulty-close")


def _cmd_normalize_outside_diagnosing(args, state: SessionState, store: StateStore) -> Directive:
    """The record-only sibling of cmd_normalize's DIAGNOSING branch -- runs at any
    node from CLASSIFIED up to, but not including, RESOLVED (a RESOLVED session has
    no further quality row or scorecard pass for the record to land on), touches no gate,
    and logs the same `normalize` event shape with `in_diagnosis=False` so a reader
    scanning history for the event still finds it. The one difficulty state it touches:
    while a plan-review release is active and the open record is declared, investigated
    and critiqued, the re-norming lands on that record (the reflection exit's record)."""
    if state.node == Node.RESOLVED.value:
        return Directive(False, state.node, "continue",
                         "normalize outside a difficulty cannot record against a "
                         "RESOLVED session")
    if getattr(args, "normalization_waiver", None) is not None:
        return Directive(False, state.node, "normalize",
                         "--normalization-waiver applies to a difficulty being closed; "
                         "outside a difficulty cycle there is nothing to waive")
    error, factor = _normalize_record_fields(
        getattr(args, "factor", None), getattr(args, "level", None), getattr(args, "destination", None))
    if error:
        return Directive(False, state.node, "normalize", error)
    level = getattr(args, "level", None)
    destination = canonical_normalization_destination(getattr(args, "destination", None))
    record = state.difficulty
    if (_release_reflection_open(state) and record is not None and record.declaration is not None
            and record.investigation is not None and record.critique is not None):
        record.normalization = Normalization(factor=factor, level=level, destination=destination)
        _log_normalize_event(state, factor=factor, level=level, destination=destination,
                             in_diagnosis=False)
        store.save(state)
        return Directive(True, state.node, "continue",
                         "renorming recorded on the reflection record; an agent-authored "
                         "plan-review override is now admitted with it")
    _log_normalize_event(state, factor=factor, level=level, destination=destination, in_diagnosis=False)
    store.save(state)
    return Directive(True, state.node, "continue",
                     "renorming recorded outside a difficulty cycle")


def _resume_action(d: Difficulty) -> str:
    if d.declaration is None:
        return "declare"
    if d.investigation is None:
        return "investigate"
    if d.critique is None:
        return "critique"
    return "replan"


def cmd_declare(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    bad = _require_diagnosing(state, admit_release=True)
    if bad:
        return bad
    if _plan_review_release_active(state):
        _sync_release_anchor(state)
        _supersede_for_release(state)
    state.difficulty.declaration = Declaration(
        expected=args.expected, actual=args.actual, mismatch=args.mismatch
    )
    state.log("declare", expected=args.expected, actual=args.actual, mismatch=args.mismatch)
    store.save(state)
    return Directive(True, state.node, "investigate",
                     "declaration recorded; localize the divergence next (investigate)")


def cmd_investigate(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    bad = _require_diagnosing(state, admit_release=True)
    if bad:
        return bad
    if state.difficulty.declaration is None:
        return Directive(False, state.node, "declare",
                         "investigate is out of order: declare the divergence first")
    state.difficulty.investigation = Investigation(
        localized_expectation=args.localized_expectation,
        localized_actual=args.localized_actual,
        hypotheses=list(getattr(args, "hypotheses", None) or []),
    )
    state.log("investigate")
    store.save(state)
    return Directive(True, state.node, "critique",
                     "investigation recorded; state the functional ground + replanning task (critique)")


def _structured_cause(args) -> "tuple[dict, list[str]]":
    """(the cause to record, violated rules) of the four cause flags of `critique`. A flag left
    out is a violation by name; getattr defaults keep an in-process caller's Namespace working."""
    given = {
        "cause_category": getattr(args, "cause_category", None),
        "machinery_induced": cause_lib.parse_machinery_flag(getattr(args, "machinery_induced", None)),
        "mechanism": getattr(args, "mechanism", None),
        "functional_place": getattr(args, "functional_place", None),
        cause_lib.NOTE_FIELD: getattr(args, "cause_note", None),
    }
    absent = [n for n in cause_lib.CAUSE_FIELDS if given[n] is None and not (
        n == "functional_place" and given["machinery_induced"] is True)]
    if absent:
        return {}, [f"{n}: required (--{n.replace('_', '-')})" for n in absent]
    complete, violated = cause_lib.complete_cause(given)
    return complete or {}, violated


def cmd_critique(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = _require(store, args.session)
    bad = _require_diagnosing(state, admit_release=True)
    if bad:
        return bad
    if state.difficulty.declaration is None or state.difficulty.investigation is None:
        return Directive(False, state.node, "declare",
                         "critique is out of order: declaration and investigation must come first")
    # getattr-with-default: in-process Namespace callers (test_replan.py builds one by
    # hand with only the two required fields) must keep working — an absent field is None.
    failure_address = canonical_failure_address(getattr(args, "failure_address", None))
    # Reject a bogus value HERE (mirroring cmd_normalize's --level check) so an in-process
    # caller bypassing the argparse `choices` is caught before the Critique is built — this
    # (with argparse) is the ONLY validation of the value set. The closure gate
    # (failure_address_blockers) checks only non-None, so a bogus value must never reach a
    # persisted record; that also grandfathers a legacy OLD-value record on load. None is
    # allowed at critique time — the routing may be recorded now or left for a later replan,
    # where the closure gate demands it be present.
    if failure_address is not None and failure_address not in FAILURE_ADDRESS_VALUES:
        return Directive(False, state.node, "critique",
                         f"--failure-address must be one of {list(FAILURE_ADDRESS_VALUES)} "
                         f"or omitted, got {failure_address!r}")
    norm_targets = list(getattr(args, "norm_targets", None) or [])
    if failure_address == "normative" and not norm_targets:
        return Directive(False, state.node, "critique",
                         "a normative critique must name the norm that failed: pass "
                         "--norm-target stage:<n> or the path of the norm file "
                         "(repeatable), the edit the closing replan has to make")
    if norm_targets and failure_address != "normative":
        return Directive(False, state.node, "critique",
                         "--norm-target names the norm of a normative fault; it is "
                         f"refused with --failure-address {failure_address!r}")
    cause, violated = _structured_cause(args)
    if violated:
        return Directive(False, state.node, "critique",
                         "the critique needs a valid structured cause: " + "; ".join(violated),
                         data={"cause_violations": violated})
    snapshots, refusal = _snapshot_norm_targets(state, norm_targets)
    if refusal:
        return Directive(False, state.node, "critique", refusal)
    inherited = [t for t in state.difficulty.norm_targets if t.get("source", "critique") != "critique"]
    held = {t.get("target") for t in inherited}
    # A re-critique naming a stage again keeps the baseline of the first snapshot: the
    # bar is the norm as it stood when the fault was first routed to it.
    first_baselines = {t.get("target"): t.get("baseline")
                       for t in state.difficulty.norm_targets
                       if t.get("kind") == "stage" and t.get("source", "critique") == "critique"}
    for t in snapshots:
        if t["kind"] == "stage" and t["target"] in first_baselines:
            t["baseline"] = first_baselines[t["target"]]
    state.difficulty.norm_targets = (
        [t for t in snapshots if t["target"] not in held] + inherited)
    state.difficulty.escalated_to = _escalation_link(state.difficulty, state.parent_link)
    _stamp_first_routing(state.difficulty)
    state.difficulty.critique = Critique(
        functional_ground=args.functional_ground,
        replanning_task=args.replanning_task,
        invariants_to_preserve=list(getattr(args, "invariants_to_preserve", None) or []),
        differences_to_remove=list(getattr(args, "differences_to_remove", None) or []),
        failure_address=failure_address,
    )
    state.difficulty.cause = cause
    state.log(
        "critique",
        functional_ground=state.difficulty.critique.functional_ground,
        replanning_task=state.difficulty.critique.replanning_task,
        invariants_to_preserve=state.difficulty.critique.invariants_to_preserve,
        differences_to_remove=state.difficulty.critique.differences_to_remove,
        failure_address=state.difficulty.critique.failure_address,
        **cause,
    )
    store.save(state)
    if live is not None:
        live.emit_event(state.session_id, "critique", "cli:critique",
                        {**cause, "difficulty_index": len(state.closed_difficulties),
                         "difficulty_uid": state.difficulty.uid})
    # Consult (never fire) the same gate cmd_replan enforces: the record now has all
    # three sections, but the gate also shape-checks them (>=2 distinct hypotheses,
    # non-placeholder declaration fields). Announcing "replan unblocked" without
    # reading the gate drifts the moment either side changes shape.
    blockers = gates.difficulty_blockers(state)
    if blockers:
        action = "investigate" if any("investigation" in b for b in blockers) else "declare"
        return Directive(False, state.node, action, "; ".join(blockers), data={"blockers": blockers})
    if any(t.get("kind") == gates.NORM_TARGET_KIND_PARENT
           for t in state.difficulty.norm_targets):
        return Directive(
            True, state.node, "return_replan",
            "the fault is in the norm of the parent stage this session serves, which this "
            "session cannot edit: end the session with `REPLAN:` naming the mismatch -- the "
            "parent's dispatch verifies this record and opens its own difficulty; do not "
            "replan or normalize here",
            marker="REPLAN",
            data={"norm_target": gates.NORM_TARGET_PARENT,
                  "parent_session": (state.parent_link or {}).get("parent_session"),
                  "stage_index": (state.parent_link or {}).get("stage_index")},
        )
    if state.node != Node.DIAGNOSING.value:
        d = Directive(True, state.node, "normalize",
                      "reflection record complete; record the re-norming (normalize --factor) "
                      "-- an agent-authored review override is then admitted once, with "
                      "this record")
    else:
        d = Directive(True, state.node, "replan",
                      "difficulty cycle complete; replan is now unblocked")
    inv = state.difficulty.investigation
    decl = state.difficulty.declaration
    _attach_advisories(d, "hypothesis_distinctness", {
        "hypotheses": inv.hypotheses if inv else [],
        "declaration": {"expected": decl.expected, "actual": decl.actual, "mismatch": decl.mismatch}
        if decl else {},
    }, runner, weight_class=state.weight_class,
       runtime_host_=state.runtime_host or runtime_host.HOST_CLAUDE)
    return d


def cmd_normalize(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Phase 4 (closure): record the renorming act. Mandatory at DIAGNOSING closure —
    a reproducible factor left un-normed re-fails, so replan is blocked (see
    gates.normalization_blockers) until this records the factor, or the user takes the
    explicit --normalization-waiver escape for a genuinely one-off factor. The LEVEL
    (note/leaf/principle) is payoff-gated and may be omitted, and so may the DESTINATION —
    the functional place the act lands on. The two are ORTHOGONAL: `--level` says how
    generally the record is written down, `--destination` says what is being repaired, and
    every destination is recordable at every level.

    Also callable OUTSIDE DIAGNOSING (any node from CLASSIFIED up to, but not
    including, RESOLVED) as a plain record-only act -- a normalization worth writing
    down does not always arrive framed as a difficulty closure. That branch touches no
    gate and `state.difficulty` only under a plan-review release (the reflection exit's
    record takes the re-norming), and logs the SAME `normalize` event shape
    with `in_diagnosis=False` so every reader of the DIAGNOSING event still recognizes
    it. Dispatch happens FIRST, before any of this function's own validation, so a
    DIAGNOSING call reaches byte-identical code below."""
    state = _require(store, args.session)
    if state.node != Node.DIAGNOSING.value:
        return _cmd_normalize_outside_diagnosing(args, state, store)
    bad = _require_diagnosing(state)
    if bad:
        return bad
    d = state.difficulty
    if d.declaration is None or d.investigation is None or d.critique is None:
        return Directive(False, state.node, "declare",
                         "normalize is out of order: declaration, investigation, and "
                         "critique must come first")
    waiver = getattr(args, "normalization_waiver", None)
    if waiver is not None:
        return _record_normalization_waiver(args, state, store, waiver)
    error, factor = _normalize_record_fields(
        getattr(args, "factor", None), getattr(args, "level", None), getattr(args, "destination", None))
    if error:
        return Directive(False, state.node, "normalize", error)
    level = getattr(args, "level", None)
    destination = canonical_normalization_destination(getattr(args, "destination", None))
    d.normalization = Normalization(factor=factor, level=level, destination=destination)
    _log_normalize_event(state, factor=factor, level=level, destination=destination, in_diagnosis=True)
    store.save(state)
    return Directive(True, state.node, "replan",
                     "renorming recorded; replan is now unblocked")


def cmd_difficulty_open(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Open a NESTED difficulty under the one being worked: the current record is
    suspended on `state.difficulty_stack` (never overwritten, never discarded) and a fresh
    one, one level deeper, becomes the open record the declare/investigate/critique/
    normalize commands act on. At the depth cap (`max-recursion-depth`) nothing is
    recorded and the user decides -- the state is left exactly as it was."""
    state = _require(store, args.session)
    origin = getattr(args, "origin", None) or "stage"
    if origin not in NESTED_DIFFICULTY_ORIGINS:
        return Directive(False, state.node, "noop",
                         f"difficulty-open --origin must be one of "
                         f"{list(NESTED_DIFFICULTY_ORIGINS)}, got {origin!r}")
    bad = _require_diagnosing(state)
    if bad:
        return bad
    parent = state.difficulty
    opened = _open_difficulty(state, origin, nested=True)
    if opened is None:
        return _difficulty_cap_directive(state, "a nested difficulty cannot be opened")
    state.log("difficulty_open", uid=opened.uid, parent_uid=opened.parent_uid,
              level=opened.level, origin=origin, suspended=parent.uid)
    store.save(state)
    return Directive(
        True, state.node, "declare",
        f"nested difficulty {opened.uid} opened at level {opened.level} under "
        f"{parent.uid}; work it through declare -> investigate -> critique -> normalize, "
        f"then difficulty-close",
        data={"uid": opened.uid, "parent_uid": opened.parent_uid, "level": opened.level,
              "origin": origin},
    )


def cmd_difficulty_close(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    """Close the open NESTED difficulty and resume its parent. The record must be as
    complete as one closing through `replan` (`gates.difficulty_close_blockers`). The
    norm targets it named -- including ones whose file or stage was already edited -- move
    to the parent, tagged with the closed record's uid, so the parent's closing replan
    still has to deliver every norm edit; the closed record joins the parent's `children`.
    The root difficulty has no parent to resume and closes with `replan`."""
    state = _require(store, args.session)
    blockers = gates.difficulty_close_blockers(state)
    _log_gate(state, "difficulty_close", blockers, passed=not blockers)
    if blockers:
        d = state.difficulty
        if state.node != Node.DIAGNOSING.value:
            action = "noop"
        elif not state.difficulty_stack:
            action = "replan"
        elif d is None or not d.complete():
            action = _resume_action(d) if d else "declare"
        elif d.critique.failure_address is None:
            action = "critique"
        else:
            action = "normalize"
        return Directive(False, state.node, action,
                         "difficulty-close refused: " + "; ".join(blockers),
                         data={"blockers": blockers})
    closed = state.difficulty
    parent = state.difficulty_stack.pop()
    held = {t.get("target"): t for t in parent.norm_targets}
    moved: list[str] = []
    for t in closed.norm_targets:
        entry = dict(t)
        entry["source"] = closed.uid
        if entry.get("target") in held:
            # Both records named the target: the closing child's entry (baseline
            # included) replaces the parent's -- the child's is the later snapshot, and
            # keeping the parent's stale digest would hold the file to an edit the
            # child's own cycle has already accounted for.
            held[entry["target"]].update(entry)
        else:
            parent.norm_targets.append(entry)
        moved.append(entry.get("target", ""))
    # A parent-kind target moved onto `parent` is the child's escalation, now carried by
    # the record the child session will return REPLAN from: it needs the typed link too.
    parent.escalated_to = _escalation_link(parent, state.parent_link)
    _stamp_first_routing(parent, _earliest_filing([closed, *parent.children]))
    parent.children.append(closed)
    state.difficulty = parent
    state.log("difficulty_close", uid=closed.uid, parent_uid=parent.uid, level=closed.level,
              moved_norm_targets=moved)
    store.save(state)
    return Directive(
        True, state.node, _resume_action(parent),
        f"nested difficulty {closed.uid} closed; {parent.uid} (level {parent.level}) is the "
        f"open difficulty again" + (f"; norm targets moved to it: {moved}" if moved else ""),
        data={"closed_uid": closed.uid, "parent_uid": parent.uid, "level": parent.level,
              "moved_norm_targets": moved},
    )


def register(sub, add):
    sp = add("declare"); sp.add_argument("--session", required=True)
    sp.add_argument("--expected", required=True); sp.add_argument("--actual", required=True)
    sp.add_argument("--mismatch", required=True)
    sp = add("investigate"); sp.add_argument("--session", required=True)
    sp.add_argument("--localized-expectation", dest="localized_expectation", required=True)
    sp.add_argument("--localized-actual", dest="localized_actual", required=True)
    sp.add_argument("--hypothesis", dest="hypotheses", action="append", default=None,
                    help="a candidate hypothesis (repeatable; >=2 required for a complete record)")
    sp = add("critique"); sp.add_argument("--session", required=True)
    sp.add_argument("--functional-ground", dest="functional_ground", required=True)
    sp.add_argument("--replanning-task", dest="replanning_task", required=True)
    sp.add_argument("--invariant-to-preserve", dest="invariants_to_preserve",
                    action="append", default=None,
                    help="a similarity the corrected plan must PRESERVE as a condition/"
                         "invariant (repeatable); the engine verifies coverage on replan")
    sp.add_argument("--difference-to-remove", dest="differences_to_remove",
                    action="append", default=None,
                    help="a difference whose removal requires a CHANGED means/method "
                         "(repeatable); the engine verifies a means/method changed on replan")
    sp.add_argument("--failure-address", dest="failure_address", default=None,
                    choices=list(FAILURE_ADDRESS_VALUES) + list(FAILURE_ADDRESS_ALIASES),
                    metavar="{" + ",".join(FAILURE_ADDRESS_VALUES) + "}",
                    help="route the fault to the inadequate provision (R2): resource "
                         "(resource provision — material/tool) | normative "
                         "(normative provision — norm/method) | not_applicable (routing "
                         "does not apply); the original Russian spellings are accepted as aliases; "
                         "the closure gate demands it on a difficulty-closing replan")
    sp.add_argument("--norm-target", dest="norm_targets", action="append", default=None,
                    help="the norm a normative fault names, repeatable and required with "
                         "--failure-address normative: `stage:<n>` (a stage of the current "
                         "plan) or the absolute path of an existing norm file (a linked "
                         "worktree of the instructions repo, a memory leaf, or a file under "
                         "the agent home's skills/ or plans/); the closing replan must "
                         "change it. `parent` (alone, in a session linked to a parent "
                         "stage) names that stage's norm instead: the session hands the "
                         "fault back with REPLAN and the parent's dispatch verifies the "
                         "record")
    sp.add_argument("--cause-category", dest="cause_category", default=None,
                    help="what kind of cause the difficulty had: a member of the categories "
                         "table (`other` needs --cause-note)")
    sp.add_argument("--machinery-induced", dest="machinery_induced", default=None,
                    choices=["true", "false"],
                    help="true when the agent system's own process caused the rework")
    sp.add_argument("--mechanism", default=None,
                    help="the registry mechanism that caused it when --machinery-induced is "
                         "true; `none` otherwise")
    sp.add_argument("--functional-place", dest="functional_place", default=None,
                    help="the place whose filling should have caught it (a member of the "
                         "places table; `none` when no place is implicated); derived from the "
                         "registry entry of a machinery-induced --mechanism when omitted")
    sp.add_argument("--cause-note", dest="cause_note", default=None,
                    help="free-text note on the cause (required with --cause-category other)")
    sp = add("normalize"); sp.add_argument("--session", required=True)
    sp.add_argument("--factor", default=None,
                    help="the reproducible cause the difficulty exposed, being re-normed "
                         "(the ACT is mandatory at closure); required unless "
                         "--normalization-waiver is given")
    sp.add_argument("--normalization-waiver", dest="normalization_waiver", default=None,
                    help="record the open difficulty as exposing a genuinely one-off factor "
                         "instead of a re-norming; a reason, stored on the record and what "
                         "lets a nested difficulty close without a factor (refused if empty, "
                         "alongside --factor, and for a record that names norm targets)")
    sp.add_argument("--level", dest="level", default=None, choices=list(NORMALIZATION_LEVELS),
                    help="recording level (payoff-gated by rediscovery-threshold-min); omit "
                         "for an in-head note below the leaf threshold")
    sp.add_argument("--destination", dest="destination", default=None,
                    choices=list(NORMALIZATION_DESTINATIONS) + list(NORMALIZATION_DESTINATION_ALIASES),
                    metavar="{" + ",".join(NORMALIZATION_DESTINATIONS) + "}",
                    help="the functional place the renorming lands on — material | tool "
                         "| norm | method | knowledge (the original Russian spellings are "
                         "accepted as aliases); ORTHOGONAL to --level (any destination "
                         "at any level), omit when the place is not being recorded")
    sp = add("difficulty-open"); sp.add_argument("--session", required=True)
    sp.add_argument("--origin", dest="origin", default="stage",
                    choices=list(NESTED_DIFFICULTY_ORIGINS),
                    help="why the nested difficulty exists: it arose while replanning "
                         "(replan), while re-norming (normalize), or from the stage's "
                         "own work (stage)")
    sp = add("difficulty-close"); sp.add_argument("--session", required=True)
