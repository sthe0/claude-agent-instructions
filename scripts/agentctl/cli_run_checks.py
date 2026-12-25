"""`run-final-checks`: the final checks of a plan, run by the functions of the engine
that the final verification uses, before their record."""
from __future__ import annotations

import sys
import time

from . import check_cache
from .cli_common import (
    REPO_ROOT,
    _landing_record_check_result, _resolve_or_refuse, _run_check,
    _suite_record_check_result, _venue_tree_identity,
)
from .cli_final import _VenueSnapshot, shell_check_spec
from .directive import Directive
from .dispatch import Runner
from .plan import PlanError, load_plan_with_digest
from .state import CheckKind, Node, SessionState, is_skipped
from .store import StateStore

INSTALLED_NODES = (Node.APPROVED.value, Node.EXECUTING.value)
KINDS_READ = (CheckKind.SUITE_RECORD.value, CheckKind.LANDING_RECORD.value)
PASSED, FAILED, REFUSED, RAISED, NOT_RUN = "passed", "failed", "refused", "raised", "not run"


def register(sub, add):
    sp = add("run-final-checks")
    sp.add_argument("--session", required=True)
    sp.add_argument("--plan", default=None,
                    help="the plan file whose final checks run; without --installed it is required")
    sp.add_argument("--installed", action="store_true",
                    help="run the final checks installed on the session for its accepted plan")


def _refusal(state, reason: str) -> Directive:
    return _answer(state, 2, [f"run-final-checks: refused: {reason}"],
                   ok=False, action="inspect", checks=[])


def _answer(state, exit_code: int, lines: list[str], *, ok: bool, action: str, checks: list) -> Directive:
    for line in lines:
        print(line, file=sys.stderr)
    return Directive(
        ok, state.node if state is not None else "start", action, lines[-1],
        data={"exit_code": exit_code, "lines": lines, "checks": checks},
    )


def _load_checks(args, state: SessionState) -> tuple[str, str, list, str | None]:
    """(form, digest of the plan, its final checks, refusal of the command)."""
    session = args.session
    if state is None:
        return "", "", [], f"session '{session}' has no record"
    if state.node == Node.CLOSED.value:
        return "", "", [], (
            f"session '{session}' was closed by `agentctl close-child`; "
            "no command runs on a closed session"
        )
    if args.installed:
        if state.node not in INSTALLED_NODES:
            return "", "", [], (
                f"the checks installed on session '{session}' run with --installed only on a "
                f"session at {INSTALLED_NODES[0]} or {INSTALLED_NODES[1]}; node is {state.node}"
            )
        if not state.accepted_plan_digest:
            return "", "", [], f"session '{session}' accepted no plan"
        return "installed", state.accepted_plan_digest, list(state.final_check), None
    if not args.plan:
        return "", "", [], "without --installed, --plan names the file of the plan"
    try:
        doc, _, digest = load_plan_with_digest(args.plan)
    except (PlanError, OSError) as exc:
        return "", "", [], f"the plan file '{args.plan}' was refused by the loader: {exc}"
    if (state.node in INSTALLED_NODES and state.accepted_plan_digest
            and state.accepted_plan_digest != digest):
        return "", "", [], (
            f"the digest of the plan file '{args.plan}' is {digest}, and session '{session}' "
            f"accepted the plan with digest {state.accepted_plan_digest}"
        )
    return "file", digest, list(doc.meta.final_check), None


def _label(fc) -> str:
    if fc.kind == CheckKind.LANDED.value:
        return fc.label or fc.landed.target
    if fc.kind in KINDS_READ:
        spec = fc.suite_record if fc.kind == CheckKind.SUITE_RECORD.value else fc.landing_record
        return fc.label or f"stage {spec.delivered_stage}"
    return fc.label or fc.command


def _read(state: SessionState, fc, runner) -> tuple[str, str]:
    """(outcome, reason) of a check that the engine reads from its own records."""
    if fc.kind == CheckKind.LANDED.value:
        ok, refusal, result = _landed_check_result(state, fc.landed, runner)
        if refusal is not None:
            return REFUSED, refusal
        return (PASSED, "") if ok else (FAILED, f"exit code is {result.returncode}")
    if fc.kind == CheckKind.SUITE_RECORD.value:
        verdict, refusal = _suite_record_check_result(state, fc.suite_record)
        if refusal is not None:
            return REFUSED, refusal
        return PASSED, verdict
    verdict, failure, refusal = _landing_record_check_result(state, fc.landing_record)
    if refusal is not None:
        return REFUSED, refusal
    return (PASSED, "") if failure is None else (FAILED, failure)


def _run_with_command(state: SessionState, checks, runner, data_rules) -> dict:
    """Outcome of each check with a command, keyed by its place in the plan. Equal checks
    run once, and no cache is read or written."""
    stage_commands = {
        s.criterion.verify_command for s in state.stages
        if not is_skipped(s) and s.criterion.verify_command
    }
    snapshots: dict[str, _VenueSnapshot] = {}
    tree_ids: dict[str, str | None] = {}
    specs, refused = {}, {}
    try:
        for number, fc in checks:
            check_id = f"final_check:{number}"
            cwd, why = _resolve_or_refuse(state, fc.venue)
            venue = cwd or str(REPO_ROOT)
            if why is None:
                if venue not in tree_ids:
                    snapshots[venue] = _VenueSnapshot(keep_objects=True)
                    tree_ids[venue] = _venue_tree_identity(cwd, runner, snapshots[venue])
                specs[check_id] = shell_check_spec(
                    check_id, fc, cwd, tree_ids[venue], snapshots[venue].tree,
                    stage_commands, data_rules)
            else:
                refused[check_id] = why
    finally:
        for snapshot in snapshots.values():
            snapshot.close()
    decisions = {d.spec.id: d for d in check_cache.decide(list(specs.values()), {})}
    outcomes = {check_id: (REFUSED, why) for check_id, why in refused.items()}
    ran: dict[str, tuple[str, str]] = {}
    for check_id, spec in specs.items():
        decision = decisions[check_id]
        if decision.decision == check_cache.DEDUP:
            outcomes[check_id] = ran[decision.same_as]
            continue
        try:
            ok, result = _run_check(spec.command, spec.expected_exit, runner, cwd=spec.venue)
            ran[check_id] = ((PASSED, "") if ok
                             else (FAILED, f"exit code is {result.returncode}, "
                                           f"not {spec.expected_exit}"))
        except Exception as exc:
            ran[check_id] = (RAISED, f"{type(exc).__name__}: {exc}")
        outcomes[check_id] = ran[check_id]
    return outcomes


def cmd_run_final_checks(args, *, store: StateStore, runner: Runner | None = None) -> Directive:
    state = store.load(args.session)
    form, digest, checks, refusal = _load_checks(args, state)
    if refusal is not None:
        return _refusal(state, refusal)
    started = time.time()
    numbered = list(enumerate(checks, 1))
    outcomes = {f"final_check:{number}": (NOT_RUN, "a check with a command runs only with --installed")
                for number, fc in numbered if fc.kind not in KINDS_READ}
    if args.installed:
        shell = [(n, fc) for n, fc in numbered if fc.kind == CheckKind.SHELL.value]
        outcomes.update(_run_with_command(
            state, shell, runner, check_cache.verified_data_rules(state.history)))
        for number, fc in numbered:
            if fc.kind == CheckKind.LANDED.value:
                outcomes[f"final_check:{number}"] = _read(state, fc, runner)
    for number, fc in numbered:
        if fc.kind in KINDS_READ:
            outcomes[f"final_check:{number}"] = _read(state, fc, runner)
    lines, recorded = [], []
    for number, fc in numbered:
        check_id = f"final_check:{number}"
        outcome, reason = outcomes[check_id]
        label = _label(fc)
        lines.append(f"{check_id} '{label}' {outcome.upper()}" + (f": {reason}" if reason else ""))
        recorded.append({"check": check_id, "label": label, "outcome": outcome, "reason": reason})
    red = (FAILED, REFUSED, RAISED)
    exit_code = 1 if any(outcome in red for outcome, _ in outcomes.values()) else 0
    not_run = sum(1 for outcome, _ in outcomes.values() if outcome == NOT_RUN)
    state.log("final_checks_run", form=form, plan_digest=digest, started_at=started,
              exit_code=exit_code, checks=recorded)
    store.save(state)
    lines.append(
        f"run-final-checks: form={form} plan={digest} started={started} exit={exit_code} "
        f"not_run={not_run}")
    return _answer(state, exit_code, lines, ok=exit_code == 0,
                   action="continue" if exit_code == 0 else "inspect", checks=recorded)
