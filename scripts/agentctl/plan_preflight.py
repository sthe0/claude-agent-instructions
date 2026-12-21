"""Read-only checks on a candidate before spending a review round.

Never run a plan command here. Bash parses the source in no-exec mode with
a fixed environment. Tool availability and future inputs are observations
only. A saved submit observation never authorizes or replaces acceptance.
"""
from __future__ import annotations

import functools
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from . import controls, gates, handoff, plan
from .state import SessionState, WeightClass


@functools.lru_cache(maxsize=256)
def _syntax(command: str) -> str | None:
    try:
        proc = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-n"], input=command,
            text=True, capture_output=True, timeout=1,
            env={"PATH": os.defpath, "LC_ALL": "C"}, errors="replace")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unavailable"
    if proc.returncode:
        # Keep the location but not the offending source line (may contain secrets).
        return proc.stderr.splitlines()[0][:160] if proc.stderr else "invalid shell syntax"
    return None


def _available(path: Path, *, directory=False):
    try:
        return path.is_dir() if directory else path.exists()
    except (OSError, ValueError):
        return False


def _finding(report, level, field, expected, message):
    # Keep the existing string list for driver output. Associate repairs by
    # position at the check site, without guessing fields from error prose.
    report[level].append(message)
    if level == "blockers":
        report["repairs"].append({"field": field, "expected": expected})


def _check_command(where, command, cwd, outputs, report):
    if not command:
        return
    reason = _syntax(command)
    if reason == "unavailable":
        report["warnings"].append(f"{where}: shell syntax check unavailable")
    elif reason:
        _finding(report, "blockers", where, "valid Bash syntax",
                 f"{where}: {reason}. Fix the shell syntax and repeat preflight.")
    # No interpolation, invocation or traversal of an author's script. Look up
    # literal names only. A later stage can supply a file or change PATH.
    try:
        tokens = shlex.split(command)
    except ValueError:
        return
    if not tokens:
        return
    first = tokens[0]
    if first.replace("-", "").replace("_", "").isalnum() and first not in (
        "cd", "echo", "exit", "export", "for", "if", "set", "source", "test", "until", "while"
    ) and not shutil.which(first):
        report["warnings"].append(f"{where}: check availability of {first!r} in the execution environment")
    if not cwd or not os.path.isabs(cwd) or not _available(Path(cwd), directory=True):
        report["pending"].append(f"{where}: verify the declared working directory when available")
        return
    for name in sorted(set(tokens).intersection(outputs)):
        if not _available(Path(cwd) / name):
            report["pending"].append(f"{where}: check {name} after stage {outputs[name]} produces it")


def _check_negative_input(stage, cwd, outputs, report):
    command = stage.criterion.negative_control
    if not command:
        return
    where = f"stage {stage.index} negative_control"
    if command.strip().rstrip(";") in {"true", "false", ":", "exit", "exit 0", "exit 1"}:
        report["warnings"].append(
            f"{where}: unconditional exit. Exercise the real check with a known-bad input.")
    if not cwd or not os.path.isabs(cwd) or not _available(Path(cwd), directory=True):
        return
    # A missing input can itself be the intended defect. In that case the
    # author needs to assert the specific diagnostic. Never infer a pass.
    for name in sorted(set(plan._reachability_path_tokens(command, cwd))):
        try:
            if plan._path_is_reachable(name, list(outputs), cwd):
                continue
        except (OSError, ValueError):
            pass
        report["warnings"].append(
            f"{where}: missing {name!r}. Check the fixture and assert the intended failure reason.")


def _last_observations(state, digest):
    for event in reversed(state.history):
        if event.get("event") == "submit_plan" and event.get("plan_sha256") == digest:
            return event.get("control_checks", [])
    return []


def inspect_candidate(store, state, doc, target, digest):
    from .cli_common import (
        _baseline_plan_for_tier, _conditions_securing_required, _frozen_edge_stages,
        _submission_problems,
    )

    report = {
        "plan_sha256": digest, "order_sha256": plan.understanding_digest(doc),
        "blockers": [], "repairs": [], "warnings": [], "pending": [],
        "submit_observations": _last_observations(state, digest),
    }
    meta = doc.meta
    baseline = _baseline_plan_for_tier(store, state)
    submission = _submission_problems(
        doc, None, state.weight_class, _frozen_edge_stages(state, baseline, doc),
        state=state, baseline=baseline, plan_path=target, deterministic_only=True,
        conditions_securing_required=_conditions_securing_required(state))
    # Legacy accepted plans can predate today's submission grade. Review of
    # those bytes can be required independently of making a new submission.
    accepted = state.accepted_plan_digest == digest or (
        not state.accepted_plan_digest and state.plan_verified and state.plan_path == target)
    for problem in submission:
        _finding(report, "warnings" if accepted else "blockers", "submission",
                 "satisfy the named submission requirement before the next review", problem)
    for problem in gates.order_agreement_blockers(state, doc):
        _finding(report, "blockers", "meta.order",
                 "match the agreed order or obtain a new decision", problem)
    if state.weight_class == WeightClass.SUBSTANTIVE.value:
        root = next((v for v in (meta.repo_root, meta.delivery_worktree) if v and os.path.isabs(v)), None)
        report["warnings"].extend(plan.verify_command_reachability_blockers(doc.stages, meta.final_check, root))
    report["warnings"].extend(plan.check_venue_warnings(
        doc.stages, meta.final_check, meta.repo_root, meta.delivery_worktree))
    if meta.order:
        for req, names in meta.order.coverage.items():
            for name in names:
                problem = controls.resolve_control(name, doc, grammars=controls.COVERAGE_GRAMMARS)
                if problem:
                    report["warnings"].append(f"order.coverage[{req}]: {problem}")
    venue = SessionState(session_id=state.session_id, task_id=state.task_id, repo_root=meta.repo_root,
                         delivery_worktree=meta.delivery_worktree)
    outputs = {name: s.index for s in doc.stages for name in (s.output_artifacts or ())}
    mode = os.getenv("AGENTCTL_DISPATCH_PREFLIGHT")
    inspect = mode != "0" and any(s.is_spawn() for s in doc.stages)
    protected = handoff.protected_paths(meta.repo_root, meta.delivery_worktree) if inspect else None
    entries = (plan.materialized_grant_entries(doc)
               if inspect and any(s.branch and s.is_spawn() for s in doc.stages) else {})
    if mode != "0" and state.parent_link:
        scope = handoff.scope(state, doc, state.parent_link)
        if scope and scope["reasons"]:
            report["child_scope"] = scope
            report["warnings"].append("check child self-approval before review: " + ", ".join(scope["reasons"]))
    for stage in doc.stages:
        for edge in stage.supplies:
            if edge.delivery == "artifact" and edge.artifact:
                report["pending"].append(
                    f"stage {stage.index}: check {edge.artifact!r} from stage {edge.on} with the real "
                    "consumer. Verify format, version and handling of empty or invalid input.")
        if stage.is_spawn() and inspect:
            info = handoff.requirements(
                stage, venue.resolve_check_venue("delivery"), coverage=stage.grants,
                dropped=entries.get(str(stage.index), {}).get("dropped", ()),
                protected=protected, planning=True)
            # Already approved legacy plans can still require review.
            level = "warnings" if accepted or mode == "report" else "blockers"
            for problem in info["blockers"]:
                _finding(report, level, f"stage {stage.index} handoff",
                         "delegate only authorized work in the child role", f"stage {stage.index} {problem}")
            report["warnings"].extend(f"stage {stage.index} {w}" for w in info["warnings"])
        c = stage.criterion
        if not plan.runs_verify_command(c):
            continue
        cwd = venue.resolve_check_venue(c.verify_venue)
        where = f"stage {stage.index}"
        _check_command(f"{where} verify_command", c.verify_command, cwd, outputs, report)
        _check_command(f"{where} negative_control", c.negative_control, cwd, outputs, report)
        _check_negative_input(stage, cwd, outputs, report)
        if c.negative_control and c.negative_control.strip() == (c.verify_command or "").strip():
            _finding(report, "blockers", f"{where} negative_control",
                     "a distinct check that detects the intended defect",
                     f"{where} negative_control repeats verify_command. Supply a known-bad input "
                     "that fails for the intended reason.")
    for i, check in enumerate(meta.final_check or (), 1):
        _check_command(f"final_check {i} command", check.command, venue.resolve_check_venue(check.venue), outputs, report)
    if report["blockers"]:
        report["recheck_argv"] = ["agentctl", "plan-review-walk", "--session", state.session_id,
                                  "--target", str(target), "--expect-sha256", digest,
                                  "--preflight", "--format", "json"]
    return report
