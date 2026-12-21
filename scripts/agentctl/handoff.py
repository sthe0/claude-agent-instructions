"""Read-only handoff inspection. An observation here can never grant a permission."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from lib import widening_targets

from . import grants, order_approvals, resources


def preflight_mode() -> str:
    """Observe ordinary launches until their predictions have been checked.

    Only an explicit opt-in can turn a prediction into a refusal. Existing
    launch prerequisites, grants and approval checks are independent.
    """
    value = os.getenv("AGENTCTL_DISPATCH_PREFLIGHT")
    return value if value in ("0", "1") else "report"


def _local(value: str, root: Path) -> Path | None:
    if (not isinstance(value, str) or not value.strip() or "://" in value
            or any(c in value for c in "*?$[]{}<>\n\0") or
            (value.startswith("~") and not value.startswith("~/"))):
        return None
    return root / Path(value).expanduser()


def protected_paths(repo_root, delivery):
    return resources.protected_permission_surfaces(
        repo_root=repo_root, delivery_worktree=delivery,
        ledger_dir=str(order_approvals._root(None)))


def protected_file(path: Path, protected) -> bool:
    file = resources.FileResource(str(path), "write")
    return not file.covers(file, protected=protected) or any(probe(name) for name in (str(path), os.path.realpath(path))
               for probe in (widening_targets.is_live_settings,
                             widening_targets.is_agentctl_state_path,
                             widening_targets.is_launch_surface))


def established_targets(state, stage):
    """A previous launch may already have returned the non-privileged work.

    Only an existing norm file explicitly assigned in this cycle and with no
    open obligation can be left with the coordinator as a warning. A plan
    edit, stage change, missing file or pending obligation closes that route.
    """
    if not stage.renorms:
        return set()
    for item in reversed(state.history):
        event = item.get("event")
        if event in ("next_stage", "submit_plan", "approve", "replan", "push_subplan", "pop_subplan"):
            break
        if event == "dispatch" and item.get("stage") == stage.index:
            pending = {e.get("target") for e in state.pending_renorms}
            return {p for p in stage.renorms if p not in pending and Path(p).is_file()}
    return set()


def requirements(stage, cwd, *, coverage=None, dropped=(), planning=False, protected=None, established=()):
    """Check declared edges at delivery. Products are pending during planning.

    Material names what a stage transforms. Knowledge is read-only. Neither
    promises that a supplier has already written a particular file.
    """
    info = {"inputs": [], "outputs": [], "blockers": [], "warnings": []}
    warn, stop = info["warnings"].append, info["blockers"].append
    root = Path(cwd or os.getcwd())
    if not planning and not root.is_dir():
        info["unavailable_venue"] = True
        stop(f"delivery directory {root} is unavailable")
        return info
    for edge in stage.supplies:
        if edge.delivery != "artifact" or not edge.artifact:
            continue
        path = _local(edge.artifact, root)
        status = "unknown"
        if path is None:
            warn(f"verify the location of the stage {edge.on} input {edge.artifact!r}")
        elif not planning:
            if not path.exists() or not os.access(path, os.R_OK):
                status = "missing"
                stop(f"stage {edge.on} must supply readable {edge.artifact!r} in {root} before dispatch")
            else:
                status = "readable"
        else:
            status = "pending"
        info["inputs"].append({"path": edge.artifact, "from": edge.on, "status": status})
    if protected is None:
        protected = protected_paths(str(root), None)
    for name in stage.subject.material_refs:
        path = _local(name, root)
        if path and protected_file(path, protected):
            (stop if stage.spawn_kind() in ("developer", "tech-writer") else warn)(
                f"protected material {name!r} cannot be delegated for editing. "
                "List a read-only dependency in knowledge_refs. Separate any privileged work")
    for name in stage.output_artifacts:
        path = _local(name, root)
        status = "unknown"
        if path is None:
            warn(f"check the actual destination of {name!r}")
        elif protected_file(path, protected):
            status = "protected"
            (warn if name in established else stop)(
                f"protected output {name!r} must stay with an authorized coordinator "
                "under the applicable approval. A child grant cannot authorize it")
        else:
            covered = bool(coverage and grants.grant_covers_call(
                coverage, "Edit", {"file_path": str(path)}))
            if covered:
                status = "stage-grant"
            elif stage.spawn_kind() == "code-reviewer":
                status = "read-only"
                (warn if planning else stop)(
                    f"code-reviewer has no write grant for {name!r}. Return the verdict and let "
                    "the authorized coordinator record it with code-review")
            elif os.path.realpath(path).startswith(os.path.realpath(root).rstrip("/") + "/"):
                status = "check-role"
            else:
                warn(f"verify an explicit write grant for out-of-tree output {name!r}")
        info["outputs"].append({"path": name, "status": status})
    if stage.branch:
        for item in dropped:
            if item.get("rule") == grants.DR_P_RULE:
                warn(f"no derived right for {item['entry']} ({item['reason']}). "
                     "Check the approved branch and venue before assigning publication")
    return info


def scope(state, doc, link):
    """Apply the approval gate without mutating state or showing command arguments."""
    from copy import copy
    from .cli_common import _autonomy_for

    if not link or not doc or not doc.meta.order or not doc.meta.order.parent_norm:
        return None
    proposal = copy(state)
    proposal.parent_link = link
    boundary = _autonomy_for(proposal, doc)
    return {
        "reasons": boundary["reasons"],
        "extra": [r["kind"] for r in boundary["extra_resources"]],
        "unresolved": [{"stage": x.get("stage"), "origin": x["origin"],
                        "id": _command(x["source"])["id"]}
                       for x in boundary["unresolved_changed_commands"]],
    }


def checkpoint(state, link, doc):
    """State hints for the session the launcher is actually going to resume."""
    if state is None or not link:
        return None
    info = {"node": state.node, "active": state.current_stage, "passed": [],
            "approved": bool(state.approval.passed)}
    old = state.parent_link or {}
    if not old or any(old.get(k) != link.get(k) for k in ("parent_session", "stage_index", "norm_digest")):
        info.update(approved=False, active=None, check="changed")
        return info
    info["passed"] = [s.index for s in state.stages if s.outcome.status == "PASSED"]
    info["check"] = "same-norm"
    try:
        info["scope"] = scope(state, doc, link)
    except (OSError, ValueError, KeyError, TypeError):
        info["check"] = "unavailable"
    return info


def checkpoint_text(info):
    if not info:
        return ""
    if info["check"] == "changed":
        return ("\n\nThe parent handoff changed. Check your own current status and reconcile the "
                "changed norm before continuing. Prior approval cannot cover the new norm.")
    reasons = (info.get("scope") or {}).get("reasons") or []
    return ("\n\nResume your existing engine session. Check its current status before editing. "
            f"Last node {info['node']}, active stage {info['active']}, "
            f"passed stages {info['passed'][-12:]}, approval recorded {info['approved']}. "
            "Preserve verified work. Check changed inputs and finish only outstanding work. "
            + (f"Check the existing plan against the new handoff ({', '.join(reasons)}). "
               "Return an exact permission request for real gaps." if reasons else ""))


def _command(text):
    # Project settings can contain credentials. Identify an allow rule
    # without reproducing arbitrary arguments or copying the settings.
    program = re.match(r"[a-zA-Z0-9._+-]+(?=[:\s]|$)", text)
    return {"program": program[0] if program else "?",
            "id": hashlib.sha256(text.encode()).hexdigest()[:12]}


def materialized(args, *, stage, model, workdir, permission_mode, settings, add_dirs,
                 linked, resumed, prompt_chars, ceiling_chars, under_opencode):
    """Select non-prompt fields only, after the launcher has merged all sources."""
    permissions = settings.get("permissions") or {}
    allow, deny = permissions.get("allow", []), permissions.get("deny", [])
    alias = None
    if not under_opencode and model in ("haiku", "sonnet", "opus"):
        alias = os.getenv(f"ANTHROPIC_DEFAULT_{model.upper()}_MODEL")
    command = stage.criterion.verify_command or ""
    summary = {
        "kind": args.kind, "model": model, "configured_alias": alias,
        "tier": args.budget, "effort": args.effort, "cwd": workdir,
        "continue_worktree": args.continue_worktree, "permission_mode": permission_mode,
        "linked": linked, "resume": resumed, "add_dirs": list(add_dirs),
        "prompt_chars": prompt_chars, "ceiling_chars": ceiling_chars,
        "commands": [_command(r[5:-1]) for r in allow if r.startswith("Bash(")],
        "denied_commands": [_command(r[5:-1]) for r in deny if r.startswith("Bash(")],
        "deny_count": len(deny),
        "verify_covered": grants.bash_command_covered_by_rules(allow, command) if command else None,
        "verify_deny_match": grants.bash_command_covered_by_rules(deny, command) if command else None,
        "writes": [],
    }
    # Report only positive matches on the literal file and directory forms
    # the engine generates. Absence of a match cannot prove a file writable.
    for name in stage.output_artifacts:
        path = _local(name, Path(workdir))
        if path is None:
            continue
        spelling = grants.rule_file_arg(str(path))
        names = {f"Edit({spelling})", "Edit"} | {
            f"Edit({grants.rule_file_arg(str(p))}/**)" for p in path.parents}
        summary["writes"].append({"path": name, "explicit_allow": bool(names.intersection(allow)),
                                  "explicit_deny": bool(names.intersection(deny))})
    return summary
