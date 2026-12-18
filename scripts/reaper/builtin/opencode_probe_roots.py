"""Reaper `opencode-probe-roots`: isolated run roots the probe suite leaves behind.

Difficulty removed: the OpenCode probe suite (`scripts/opencode_probe/`) gives every case
a fresh isolated root ``R`` under ``<state>/runs/`` (``isolated.make_root``), and the runner
removes a case's roots only when the case passed — every other case's roots stay as
evidence, by design. Nothing ever reclaimed them: on a busy machine the suite ran daily
and left ~27 GiB of ``root.*`` directories by 2026-11-26, which no other reaper covers.

This reaper keeps the runner's contract intact (passing cases still have their roots
removed at once) and reclaims only the stale evidence: a ``root.*`` directory directly
under ``<state>/runs/`` (the state dir is the probe suite's own ``core.state_dir()``:
``AGENT_OPENCODE_PROBE_STATE`` overrides the default ``~/.local/state/opencode-probe``) is
removed when ALL hold:

* it carries the suite's own ``probe-run`` marker file (``isolated.MARKER``); a ``root.*``
  without it is not a probe root and is kept;
* it is proven dead by ``liveness.judge_residue`` (not held by any process, not owned by a
  live session, no mount or nested repository inside, not on another filesystem than its
  runs dir) and its newest mtime/ctime is older than the retention — RETENTION_FLOOR_DAYS
  days at least, from ``[params.opencode-probe-roots] retention_days`` of the opt-in file or
  ``--param opencode-probe-roots.retention_days=N``, never a shorter idle floor: evidence
  recent enough to debug a case must survive.

The runner resolves the state dir itself (a symlink in it is followed once, the same way
``os.path.realpath`` does), so the walk never enters a mount or another filesystem through a
symlinked state dir. Everything else under ``runs/`` — the suite's own record directories,
``negative/`` — is not a ``root.*`` name and gets no verdict.

Removal is opt-in: ``opencode-probe-roots = true`` in ``<agent home>/reaper/opt-in.toml``.
Without it a live pass keeps every candidate it would remove (``opt-in-off-would-remove``),
``remove()`` refuses, and a dry run still shows them as ``REMOVE``.

``remove()`` judges every clause again with a fresh ``/proc`` sweep before deleting through
the parent's directory fd (``liveness.remove_tree``), so a case root that turned live (a
re-run, a debugger) between scan and removal is kept.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path

from reaper import liveness, opt_in
from reaper.contract import KEEP, REMOVE, ReapContext, Verdict

NAME = "opencode-probe-roots"
THROTTLE_HOURS = 24.0
RETENTION_KEY = "retention_days"
RETENTION_FLOOR_DAYS = 3
MARKER = "probe-run"

RETENTION_UNSET = "retention-unset"
RETENTION_BELOW_FLOOR = "retention-below-floor"
NO_MARKER = "no-probe-marker"
SYMLINK = "symlink"
STATE_PROBLEM = "state-unreadable"
OPT_IN_OFF = "opt-in-off-would-remove"


def runs_dir() -> Path:
    """The probe suite's own ``<state>/runs`` (``AGENT_OPENCODE_PROBE_STATE`` decides)."""
    override = os.environ.get("AGENT_OPENCODE_PROBE_STATE")
    if override:
        base = Path(override)
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        state_root = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local" / "state"
        base = state_root / "opencode-probe"
    return (base / "runs").resolve()


def _retention(ctx: ReapContext) -> "tuple[float | None, str | None]":
    """``(days, None)`` or ``(None, slug)``: the retention of this pass, never below the floor."""
    value = ctx.params.get(NAME, {}).get(RETENTION_KEY)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None, RETENTION_UNSET
    if value < RETENTION_FLOOR_DAYS:
        return None, RETENTION_BELOW_FLOOR
    return float(value), None


def _keep(path: Path, slug: str, detail: str, size: int = 0) -> Verdict:
    return Verdict(str(path), KEEP, f"{slug}: {detail}", size=size)


def _snapshot(root: Path) -> tuple[int, frozenset[str], liveness.HolderSweep]:
    return os.lstat(root).st_dev, liveness.read_mount_points(), liveness.sweep_holders()


def scan(ctx: ReapContext) -> "list[Verdict]":
    root = runs_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError as exc:
        return [Verdict(str(root), KEEP, f"{STATE_PROBLEM}: {type(exc).__name__}")]
    verdicts: "list[Verdict]" = []
    # All candidates share one runs dir. Scope the cache to this scan, and
    # avoid reading /proc at all if no marked root reaches the liveness check.
    snapshot = functools.lru_cache(maxsize=1)(_snapshot)
    for name in names:
        if not name.startswith("root."):
            continue
        path = root / name
        real = os.path.realpath(path)
        if real != str(path):
            verdicts.append(_keep(path, SYMLINK, f"points at {real}"))
            continue
        if not (path / MARKER).is_file():
            verdicts.append(_keep(path, NO_MARKER, "no probe-run marker; not a probe root"))
            continue
        verdicts.append(_judge(path, ctx, snapshot, defer_kept_size=ctx.may_defer_kept_size))
    return verdicts


def _judge(path: Path, ctx: ReapContext, snapshot=_snapshot, *, defer_kept_size: bool = False) -> Verdict:
    """One candidate root; the first clause that fails decides the keep reason."""
    days, problem = _retention(ctx)
    if days is None:
        return _keep(path, problem, f"{RETENTION_KEY} must be an integer of at least {RETENTION_FLOOR_DAYS} days")
    try:
        root_dev, mounts, sweep = snapshot(path.parent)
    except OSError as exc:
        return _keep(path, liveness.OS_ERROR, f"{type(exc).__name__}: {exc}")
    judgment = liveness.judge_residue(
        str(path), root_dev=root_dev, now=ctx.now, floor_s=days * 86400.0,
        sweep=sweep, mounts=mounts, owned=ctx.owned_path,
        defer_kept_size=defer_kept_size,
    )
    if judgment.action == REMOVE:
        if not ctx.dry_run and not opt_in.enabled(NAME):
            reason = f"{OPT_IN_OFF}: {judgment.detail}; set {NAME} = true in the machine's reaper opt-in file to remove"
            return Verdict(str(path), KEEP, reason, tags=(f"reason={OPT_IN_OFF}",), size=judgment.size)
        return Verdict(str(path), REMOVE, judgment.detail, size=judgment.size)
    return Verdict(str(path), KEEP, judgment.detail, tags=(f"reason={judgment.slug}",), size=judgment.size)


def snapshot_extra(verdicts: "list[Verdict]") -> "dict[str, int]":
    return liveness.kept_size_fields(verdicts)


def pressure_paths(ctx: ReapContext) -> "list[str]":
    return [str(runs_dir())]


def summary(verdicts: "list[Verdict]") -> "str | None":
    """One ``root=<path>`` line per runs dir, one removable line, one reason line per keep slug."""
    roots = sorted({str(Path(v.path).parent) for v in verdicts if Path(v.path).name.startswith("root.")})
    lines = [f"{NAME} root={root}" for root in roots]
    removable = [v for v in verdicts if v.action == REMOVE]
    if removable:
        lines.append(f"{NAME} removable={len(removable)} removable_bytes={sum(v.size for v in removable)}")
    reasons: "dict[str, int]" = {}
    sizes: "dict[str, int]" = {}
    for v in verdicts:
        if v.action != KEEP:
            continue
        slug = next((tag[len("reason="):] for tag in v.tags if tag.startswith("reason=")), v.reason.split(":")[0])
        reasons[slug] = reasons.get(slug, 0) + 1
        sizes[slug] = sizes.get(slug, 0) + v.size
    for slug in sorted(reasons):
        lines.append(f"{NAME} reason={slug} count={reasons[slug]} bytes={sizes[slug]}")
    return "\n".join(lines) if lines else None


def remove(path: str, ctx: ReapContext) -> bool:
    target = Path(path)
    if not target.name.startswith("root."):
        return False
    real = os.path.realpath(target)
    if os.path.dirname(real) != str(runs_dir()) or os.path.basename(real) != target.name:
        return False
    if not os.path.lexists(target):
        return True
    verdict = _judge(target, ctx) if (target / MARKER).is_file() else _keep(target, NO_MARKER, "no probe-run marker")
    if verdict.action != REMOVE:
        return False
    liveness.remove_tree(os.path.dirname(real), os.path.basename(real))
    return True
