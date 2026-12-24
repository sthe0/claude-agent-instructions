"""Reaper `scratch-residue`: stale entries of the shared scratch root and of session scratchpads.

Difficulty removed: the shared scratch root (``/tmp/cc-scratch``, the constant
``agentctl.workspace_cleanup`` already carries) and every session scratchpad
(``<temp root>/claude-*/<cwd-hash>/<session>/scratchpad``) accumulate the files and directories a
session parked there, and nothing but the machine-local sweep ever reclaimed them — and the
sweep's rule for them had no owner clause, so on 2026-11-04 it removed a *live* session's
scratchpad. That rule lives here now, as a reaper of the one runner, under the full proof of
death.

Candidates are the entries directly under the scratch root and directly under each session
scratchpad — depth one only, no recursive walk. The temp root is resolved once through
``os.path.realpath(tempfile.gettempdir())``; the scratchpad walk descends real directories only
(a symlink is never entered), stays on the temp root's filesystem, and is bounded by a scan
budget (``[params.scratch-residue] scan_budget_seconds``, default 120): a slow disk degrades to
a partial pass that judges what it listed and leaves the rest for the next run.

An entry is removed only when its judgment says dead, judged by its own entry type:

* a directory through ``liveness.judge_residue`` with the idle floor set to the retention
  (``[params.scratch-residue] retention_days``, an integer of at least 1, default 14) over the
  newest mtime/ctime of its whole tree — held, owned, mounted, nested-``.git`` and fresh trees
  are kept with their own slugs;
* a file through ``liveness.judge_file`` with the same floor over its own mtime/ctime — a
  symlink is refused there (``not-a-regular-file``), so a link parked in scratch is never
  followed and never removed.

A scratchpad whose owning session (its ``<session>`` path segment) has a live or
fresh-heartbeat session-scope record is kept entire, whatever its age: the ``owned`` clause of
both judgments answers for the session, which is the clause the sweep's rule lacked. Removal
re-judges with a fresh ``/proc`` sweep before deleting — a directory through
``liveness.remove_tree`` (the parent's directory fd, no symlink followed), a file through
``unlink`` of its parent's directory fd.

Removal is opt-in: ``scratch-residue = true`` in ``<agent home>/reaper/opt-in.toml``. Without
it a live pass keeps every candidate it would remove (``opt-in-off-would-remove``) and
``remove()`` refuses; a dry run still shows them as ``REMOVE``. The two roots are the pressure
paths: a pressure pass makes this reaper due before its throttle, under the same rules.
"""
from __future__ import annotations

import os
import stat
import tempfile
import time

from agentctl import workspace_cleanup
from reaper import liveness, opt_in
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused, Verdict

NAME = "scratch-residue"
THROTTLE_HOURS = 24.0
RETENTION_KEY = "retention_days"
RETENTION_DEFAULT_DAYS = 14
RETENTION_FLOOR_DAYS = 1
BUDGET_KEY = "scan_budget_seconds"
BUDGET_DEFAULT_S = 120
CLAUDE_PREFIX = "claude-"
SCRATCHPAD_NAME = "scratchpad"

KIND_CC = "cc-scratch"
KIND_PAD = "scratchpad"
RETENTION_UNSET = "retention-unset"
RETENTION_BELOW_FLOOR = "retention-below-floor"
NOT_A_CANDIDATE = "not-a-candidate"
OPT_IN_OFF = "opt-in-off-would-remove"


class Budget:
    """The scan budget of one pass: the walk stops once ``seconds`` of wall clock are spent."""

    def __init__(self, seconds: float):
        self.deadline = time.monotonic() + seconds
        self.exhausted = False

    def spent(self) -> bool:
        if not self.exhausted and time.monotonic() >= self.deadline:
            self.exhausted = True
        return self.exhausted


def _scratch_root() -> str:
    """The shared scratch root — the same constant workspace_cleanup carries."""
    return str(workspace_cleanup.DEFAULT_SCRATCH_ROOT)


def _temp_root() -> str:
    """The OS temp root, resolved once; never a machine's literal scratch path."""
    return os.path.realpath(tempfile.gettempdir())


def _retention(ctx: ReapContext) -> "tuple[float | None, str | None]":
    """``(days, None)`` or ``(None, slug)``: the retention of this pass, never below the floor."""
    value = ctx.params.get(NAME, {}).get(RETENTION_KEY)
    if value is None:
        return float(RETENTION_DEFAULT_DAYS), None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None, RETENTION_UNSET
    if value < RETENTION_FLOOR_DAYS:
        return None, RETENTION_BELOW_FLOOR
    return float(value), None


def _budget_seconds(ctx: ReapContext) -> float:
    """The scan budget of this pass; the default when the param is absent or unusable."""
    value = ctx.params.get(NAME, {}).get(BUDGET_KEY)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return float(BUDGET_DEFAULT_S)
    return float(value)


def _subdirs(parent: str, dev: int, budget: Budget, prefix: str = "") -> "list[str]":
    """Real directories directly under ``parent``, on ``dev``; empty once the budget is spent."""
    if budget.spent():
        return []
    out = []
    try:
        with os.scandir(parent) as entries:
            for entry in entries:
                if prefix and not entry.name.startswith(prefix):
                    continue
                try:
                    # Most non-session entries can be rejected from d_type.
                    # Still check the device and mode of every directory.
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode) and st.st_dev == dev:
                    out.append(entry.path)
    except OSError:
        return []
    return sorted(out)


def _scratchpads(budget: Budget) -> "list[tuple[str, str]]":
    """``(scratchpad, owning session id)`` of every ``<temp root>/claude-*/<hash>/<session>/scratchpad``."""
    root = _temp_root()
    try:
        root_stat = os.lstat(root)
    except OSError:
        return []
    if not stat.S_ISDIR(root_stat.st_mode):
        return []
    dev = root_stat.st_dev
    pads: "list[tuple[str, str]]" = []
    for level1 in _subdirs(root, dev, budget, prefix=CLAUDE_PREFIX):
        for level2 in _subdirs(level1, dev, budget):
            for session_dir in _subdirs(level2, dev, budget):
                pad = os.path.join(session_dir, SCRATCHPAD_NAME)
                try:
                    st = os.lstat(pad)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode) and st.st_dev == dev:
                    pads.append((pad, os.path.basename(session_dir)))
    return pads


def _entries(parent: str, dev: int, budget: Budget) -> "list[str]":
    """The paths of the entries directly under ``parent`` (any type), as listed."""
    if budget.spent():
        return []
    try:
        root_stat = os.lstat(parent)
    except OSError:
        return []
    if root_stat.st_dev != dev:
        return []
    try:
        return [os.path.join(parent, name) for name in sorted(os.listdir(parent))]
    except OSError:
        return []


def _sources(budget: Budget) -> "list[tuple[str, str, str | None, int]]":
    """``(kind, parent dir, owning session or None, device)`` of every candidate source."""
    sources: "list[tuple[str, str, str | None, int]]" = []
    root = _scratch_root()
    try:
        st = os.lstat(root)
    except OSError:
        st = None
    if st is not None and stat.S_ISDIR(st.st_mode):
        sources.append((KIND_CC, root, None, st.st_dev))
    for pad, session in _scratchpads(budget):
        try:
            st = os.lstat(pad)
        except OSError:
            continue
        sources.append((KIND_PAD, pad, session, st.st_dev))
    return sources


def _judge(path: str, kind: str, session: "str | None", dev: int, ctx: ReapContext, floor_s: float,
           sweep: liveness.HolderSweep, mounts: "frozenset[str] | None", *,
           defer_kept_size: bool = False) -> liveness.Judgment:
    def owned(candidate: str) -> bool:
        return ctx.owned_path(candidate) or (session is not None and ctx.owned_session(session))

    try:
        st = os.lstat(path)
    except OSError as exc:
        return liveness.Judgment(KEEP, liveness.OS_ERROR, f"{type(exc).__name__}: {exc}")
    if stat.S_ISDIR(st.st_mode):
        return liveness.judge_residue(
            path, root_dev=dev, now=ctx.now, floor_s=floor_s, sweep=sweep, mounts=mounts, owned=owned,
            defer_kept_size=defer_kept_size,
        )
    return liveness.judge_file(path, now=ctx.now, floor_s=floor_s, sweep=sweep, owned=owned)


def scan(ctx: ReapContext) -> "list[Verdict]":
    days, problem = _retention(ctx)
    floor_s = days * 86400.0 if days is not None else 0.0
    budget = Budget(_budget_seconds(ctx))
    enabled = opt_in.enabled(NAME)
    try:
        mounts = liveness.read_mount_points()
    except OSError:
        mounts = None
    sweep = liveness.sweep_holders()
    verdicts: "list[Verdict]" = []
    for kind, parent, session, dev in _sources(budget):
        for path in _entries(parent, dev, budget):
            tags = (f"kind={kind}",)
            if problem:
                verdicts.append(Verdict(
                    path, KEEP, f"{problem}: {RETENTION_KEY} must be an integer of at least {RETENTION_FLOOR_DAYS} days",
                    tags=tags + (f"reason={problem}",),
                ))
                continue
            judgment = _judge(path, kind, session, dev, ctx, floor_s, sweep, mounts,
                              defer_kept_size=ctx.may_defer_kept_size)
            if judgment.action == REMOVE:
                if not ctx.dry_run and not enabled:
                    reason = (f"{OPT_IN_OFF}: {judgment.detail}; set {NAME} = true in the machine's"
                              " reaper opt-in file to remove")
                    verdicts.append(Verdict(path, KEEP, reason, tags=tags + (f"reason={OPT_IN_OFF}",), size=judgment.size))
                else:
                    verdicts.append(Verdict(path, REMOVE, judgment.detail, tags=tags, size=judgment.size))
            else:
                verdicts.append(Verdict(
                    path, KEEP, f"{judgment.slug}: {judgment.detail}", tags=tags + (f"reason={judgment.slug}",),
                    size=judgment.size,
                ))
    return verdicts


def snapshot_extra(verdicts: "list[Verdict]") -> "dict[str, int]":
    return liveness.kept_size_fields(verdicts)


def _source_of(path: str) -> "tuple[str, str | None, int] | None":
    """``(kind, owning session or None, device)`` of the source ``path`` is an entry of, else None.

    Never budgeted: a removal re-checks one entry, so it owes no partial pass."""
    for kind, parent, session, dev in _sources(Budget(float(BUDGET_DEFAULT_S))):
        if os.path.dirname(path) == parent:
            return kind, session, dev
    return None


def remove(path: str, ctx: ReapContext) -> bool:
    if not opt_in.enabled(NAME):
        raise RemovalRefused(f"{OPT_IN_OFF}: {NAME} is not true in the machine's reaper opt-in file")
    days, problem = _retention(ctx)
    if days is None:
        raise RemovalRefused(f"{problem or RETENTION_UNSET}: {RETENTION_KEY} must be an integer of at least {RETENTION_FLOOR_DAYS} days")
    source = _source_of(path)
    if source is None:
        raise RemovalRefused(f"{NOT_A_CANDIDATE}: {path} is not an entry of the scratch root or of a session scratchpad")
    kind, session, dev = source
    try:
        mounts = liveness.read_mount_points()
    except OSError:
        mounts = None
    judgment = _judge(path, kind, session, dev, ctx, days * 86400.0, liveness.sweep_holders(), mounts)
    if judgment.action != REMOVE:
        raise RemovalRefused(f"{judgment.slug}: {judgment.detail}")
    parent = os.path.dirname(path)
    name = os.path.basename(path)
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):
        liveness.remove_tree(parent, name)
    else:
        parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.unlink(name, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
    return True


def summary(verdicts: "list[Verdict]") -> str:
    """One line per kind (removable and kept counts and bytes), one line per keep reason."""
    counts = {kind: {"removable": 0, "removable_bytes": 0, "kept": 0, "kept_bytes": 0}
              for kind in (KIND_CC, KIND_PAD)}
    reasons: "dict[str, list[int]]" = {}
    for verdict in verdicts:
        tags = dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag)
        kind = tags.get("kind")
        if kind not in counts:
            continue
        bucket = "removable" if verdict.action == REMOVE else "kept"
        counts[kind][bucket] += 1
        counts[kind][f"{bucket}_bytes"] += verdict.size
        slug = tags.get("reason")
        if verdict.action == KEEP and slug:
            reasons.setdefault(slug, [0, 0])
            reasons[slug][0] += 1
            reasons[slug][1] += verdict.size
    lines = [
        f"{NAME} kind={kind} removable={c['removable']} removable_bytes={c['removable_bytes']}"
        f" kept={c['kept']} kept_bytes={c['kept_bytes']}"
        for kind, c in counts.items()
    ]
    lines.extend(f"{NAME} reason={slug} count={n} bytes={b}" for slug, (n, b) in sorted(reasons.items()))
    return "\n".join(lines)


def pressure_paths(ctx: ReapContext) -> "list[str]":
    return list(dict.fromkeys([_scratch_root(), _temp_root()]))
