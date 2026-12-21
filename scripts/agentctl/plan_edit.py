"""Preview or commit one literal edit batch to an existing coordinator plan.

The file is the only output. Submission, review, approval and execution keep
their own gates. A changed plan cannot inherit a receipt for its old bytes.
"""
from __future__ import annotations

import difflib
import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import stat
import time
import uuid
from pathlib import Path

from lib import config_root, engine_session_binding
from . import edit_ledger, gates, plan
from .cli_common import _state_lock
from .directive import Directive
from .store import safe_session_id


def _unique(obj):
    out = dict(obj)
    if len(out) != len(obj):
        raise ValueError("duplicate key in edit")
    return out


def edited(source: bytes, edits) -> bytes:
    """Apply in order. Even overlapping occurrences must be unambiguous."""
    if not isinstance(edits, list) or not edits:
        raise ValueError("expected a nonempty JSON array of replacements")
    text = source.decode("utf-8")
    for pos, entry in enumerate(edits, 1):
        if (not isinstance(entry, dict) or set(entry) != {"old_string", "new_string"}
                or not all(isinstance(v, str) for v in entry.values())):
            raise ValueError(f"edit {pos} requires only old_string and new_string")
        old, new = entry["old_string"], entry["new_string"]
        if not old or old == new:
            raise ValueError(f"edit {pos} needs a nonempty match and a change")
        start = text.find(old)
        if start < 0 or text.find(old, start + 1) >= 0:
            raise ValueError(f"edit {pos} needs exactly one literal match")
        text = text[:start] + new + text[start + len(old):]
    data = text.encode("utf-8")
    if data == source:
        raise ValueError("edits cancel each other")
    return data


@functools.lru_cache(maxsize=2)
def _hook(name):
    script = Path(__file__).resolve().parent.parent / (name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _authority(store, session):
    gate = _hook("hook-state-gate")
    if store.root.resolve() != config_root.agentctl_state_dir().resolve():
        raise ValueError("plan-edit requires the current profile's state store")
    harness = engine_session_binding.harness_session_id()
    if harness and gate.driven_engine_session(harness) != session:
        raise ValueError("the harness is driving another engine session")
    state = store.load(session)
    if not state or state.session_id != session:
        raise ValueError("no matching session")
    if state.parent_link is not None or gate.recursion_depth() or gate.has_own_contour_signal():
        raise ValueError("only a root coordinator can batch plan edits")
    decision, reason = gate.gate_decision(
        state.weight_class, state.node, is_plan=True,
        diagnosing_plan_ok=state.node == "DIAGNOSING" and not gates.difficulty_blockers(state))
    if decision != "allow":
        raise ValueError(reason)
    return state


def _guard(path, store, session):
    gate = _hook("hook-state-gate")
    owner = gate.foreign_plan_owner(str(path), store.path(session))
    if owner:
        raise ValueError(f"plan belongs to another live session ({owner[0].stem})")
    scope = _hook("hook-scope-conflict")
    lineage = set(scope.registry.parse_lineage(os.environ.get("AGENT_LINEAGE_IDS")))
    decision, reason = scope.evaluate(
        {"tool_name": "Edit", "tool_input": {"file_path": str(path)},
         "session_id": engine_session_binding.harness_session_id() or session},
        time.time(), writer_lineage=lineage)
    if decision == "block":
        raise ValueError(reason)
    return [reason] if decision == "warn" else []


def _read(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or not info.st_mode & stat.S_IWUSR
                or info.st_mode & (stat.S_ISUID | stat.S_ISGID)):
            raise ValueError("plan must be an owned writable regular file without aliases")
        return stream.read(), info


def _replace(directory, path, old, info, new, store, session, warnings):
    """Serialize plan-edit writers only around the final check and rename."""
    tmp = ".plan-edit-" + uuid.uuid4().hex + ".partial"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(new)
            stream.flush()
            os.fchmod(fd, stat.S_IMODE(info.st_mode))
            os.fsync(fd)
        with _state_lock(store, safe_session_id(session)) as held:
            if not held:
                raise ValueError("session busy, retry when idle")
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _authority(store, session)
            current, last = _read(directory, path.name)
            if (not os.path.samestat(os.fstat(directory), path.parent.stat(follow_symlinks=False))
                    or not os.path.samestat(info, last) or last.st_ctime_ns != info.st_ctime_ns
                    or current != old):
                raise ValueError("plan version changed during edit, read the current file")
            os.replace(tmp, path.name, src_dir_fd=directory, dst_dir_fd=directory)
            tmp = None
            try:
                os.fsync(directory)
            except OSError as exc:
                warnings.append(f"plan replaced but directory sync failed: {exc}")
    finally:
        if tmp is not None:
            os.unlink(tmp, dir_fd=directory)


def _batch(args, store, state, path, directory):
    old, info = _read(directory, path.name)
    before = hashlib.sha256(old).hexdigest()
    if args.expect_sha256 != before:
        raise ValueError(f"plan version mismatch, current sha256 {before}")
    edits = json.loads(args.edits, object_pairs_hook=_unique)
    new = edited(old, edits)
    after = hashlib.sha256(new).hexdigest()
    baseline = plan.parse_plan_bytes(old, path, strict=False)
    doc = plan.parse_plan_bytes(new, path)
    warnings = _guard(path, store, args.session)
    data = {"before_sha256": before, "after_sha256": after, "edits": len(edits),
            "change": plan.diff_plans(baseline, doc), "warnings": warnings,
            "applied": args.apply, "diff": "".join(difflib.unified_diff(
                old.decode().splitlines(True), new.decode().splitlines(True),
                fromfile=path.name, tofile=path.name))}
    if args.preflight:
        from .plan_preflight import inspect_candidate
        data["preflight"] = inspect_candidate(store, state, doc, str(path), after)
    if args.apply:
        _replace(directory, path, old, info, new, store, args.session, warnings)
        edit_ledger.stamp(str(path), "agentctl:plan-edit", session=args.session)
    return Directive(True, state.node, "inspect_plan" if args.apply else "preview",
                     "Plan file updated. Submission and review are separate." if args.apply
                     else "Preview only. Use --apply with the same base digest and edits.", data=data)


def cmd_plan_edit(args, *, store, runner=None):
    state = None
    try:
        if args.apply and os.environ.get("AGENTCTL_PLAN_EDIT") == "0":
            raise ValueError("batch writes are disabled")
        state = _authority(store, args.session)
        path = Path(args.plan).expanduser().absolute()
        if (path.parent != config_root.plans_dir().absolute() or path.suffix != ".toml"
                or path.name.startswith(".") or path != path.resolve(strict=True)):
            raise ValueError("expected an existing .toml index directly in this profile's plans directory")
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return _batch(args, store, state, path, directory)
        finally:
            os.close(directory)
    except (OSError, ValueError, plan.PlanError) as exc:
        return Directive(False, state.node if state else "", "inspect_plan", str(exc))


def register(sub, add):
    sp = add("plan-edit", help="preview literal batch edits to a coordinator plan")
    sp.add_argument("--session", required=True)
    sp.add_argument("--plan", required=True)
    sp.add_argument("--expect-sha256", required=True, help="exact source file digest")
    sp.add_argument("--edits", required=True, help="JSON array of old_string/new_string pairs or @file")
    sp.add_argument("--preflight", action="store_true", help="include advisory checks of the edited plan")
    sp.add_argument("--apply", action="store_true", help="write the validated version atomically")
