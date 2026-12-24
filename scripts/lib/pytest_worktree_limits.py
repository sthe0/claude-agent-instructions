"""Compatibility for direct pytest in older linked worktrees of one repository."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


def checkout(root: Path, common: Path) -> Path | None:
    """Use only the closest Git marker. Require both links of a registered worktree."""
    root = root.resolve()
    for parent in (root, *root.parents):
        git = parent / ".git"
        if git == common:
            return parent
        if not git.exists():
            continue
        if git.is_symlink() or not git.is_file() or git.stat().st_size > 8192:
            return None
        line = git.read_text().strip()
        if not line.startswith("gitdir: "):
            return None
        ref = (parent / line[8:]).resolve()
        if ref.parent != common / "worktrees":
            return None
        back = (ref / "gitdir").read_text().strip()
        return parent if (ref / back).resolve() == git else None
    return None


def limit(config, root: Path) -> None:
    auto = sys.modules.get("_xdist_auto")
    if auto is not None and Path(auto.__file__).resolve() != root / "scripts/tests/_xdist_auto.py":
        auto = None
    if getattr(auto, "FAIR_SLOTS", False):
        return
    from . import test_slots as slots

    if hasattr(config, "workerinput"):
        if os.environ.get(slots.HELD_ENV):
            os.environ[slots.HELD_ENV] = "1"
        return
    explicit = config.getoption("numprocesses", None)
    if explicit is None:
        if not auto or not auto.wants_auto_parallel(config):
            return
        requested = config.hook.pytest_xdist_auto_num_workers(config=config)
    else:
        requested = explicit
    if not isinstance(requested, int) or requested <= 1:
        return
    # A previous adaptive hook would have used this checkout's own config,
    # including a private directory or a smaller explicit share.
    limits = (slots.configured(root / "config.md") if getattr(auto, "ADAPTIVE_SLOTS", False)
              else slots.limits_from_rows({}, os.environ))
    cap = min(requested, config.getoption("maxprocesses", None) or requested)
    want = 1 if os.environ.get("PYTEST_XDIST_WORKER") else slots.share(cap, limits)
    args = getattr(getattr(config, "invocation_params", None), "args", ())
    adaptive = slots.pytest_auto(args, default=explicit is None)
    try:
        holder = slots.acquire(want, limits=limits, adaptive=adaptive, on_wait=lambda held: print(
            slots.describe_wait(want, limits, held), file=sys.stderr, flush=True))
    except slots.SlotWaitExpired as exc:
        raise pytest.UsageError(str(exc)) from exc
    count = min(want, holder.count)
    old = os.environ.get(slots.HELD_ENV)

    def restore():
        if old is None:
            os.environ.pop(slots.HELD_ENV, None)
        else:
            os.environ[slots.HELD_ENV] = old
        holder.release()

    config.add_cleanup(restore)
    # Older hooks see the inherited reservation. xdist reads tx at trylast.
    os.environ[slots.HELD_ENV] = str(count)
    config.option.maxprocesses = count
    if explicit is not None:
        config.option.numprocesses = count
        config.option.tx = ["popen"] * count
    config._core_worktree_workers = count


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if os.environ.get("CORE_PYTEST_WORKTREE_LIMITS") == "off" or config.getoption("collectonly", False):
        return
    if not any(config.pluginmanager.hasplugin(p) for p in ("xdist", "xdist.plugin")):
        return
    try:
        from ._scope import COMMON
        root = checkout(Path(config.rootpath), Path(COMMON))
    except (ImportError, OSError, UnicodeError, RuntimeError):
        return
    if root is not None:
        limit(config, root)


def pytest_report_header(config):
    count = getattr(config, "_core_worktree_workers", None)
    if count:
        return f"Core worktree worker limit {count}"
