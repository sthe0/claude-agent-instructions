"""Opt-in compatibility for Python controllers that take Core slots before pytest starts.

Loaded by a local installation only for scripts in one registered directory.
Keep the checkout's configuration, sandbox and tests intact. Adapt the queue
operation itself so an old controller can still check its pinned configuration.
"""
from __future__ import annotations

import dataclasses
import functools
import os
import sys
from importlib.machinery import PathFinder, SourceFileLoader
from pathlib import Path

from . import test_slots


def _adapt(module) -> None:
    if not hasattr(module, "DEFAULT_TOTAL") or hasattr(module, "available_cpus"):
        return
    fields = ("DEFAULT_DIR", "SLOT_PREFIX", "QUEUE_FILE", "HELD_ENV", "DIR_ENV", "ACQUIRED", "INHERITED")
    if any(getattr(module, key, None) != getattr(test_slots, key) for key in fields):
        return
    original = module.acquire

    @functools.wraps(original)
    def acquire(want, *, limits=None, **options):
        old = limits or module.configured()
        budget = test_slots.limits_from_rows({}, os.environ)
        if old.directory != budget.directory:
            return original(want, limits=old, **options)
        total = min(old.total, budget.total)
        current = dataclasses.replace(budget, total=total, per_run=min(old.per_run, budget.per_run, total),
                                      max_wait_s=old.max_wait_s)
        try:
            return test_slots.acquire(want, limits=current, **options)
        except test_slots.SlotWaitExpired as exc:
            raise module.SlotWaitExpired(exc.waited_s, exc.holders) from exc

    module.acquire = acquire


class _Loader(SourceFileLoader):
    def exec_module(self, module):
        super().exec_module(module)
        _adapt(module)


class _ControllerSlots:
    @staticmethod
    def find_spec(fullname, path, target=None):
        if fullname != "lib.test_slots" or path is None:
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if (spec and isinstance(spec.loader, SourceFileLoader) and spec.origin
                and Path(spec.origin).parts[-3:] == ("scripts", "lib", "test_slots.py")):
            spec.loader = _Loader(fullname, spec.origin)
            return spec
        return None


def enable(directory: str, identity: tuple[int, int]) -> None:
    """Recheck the script's real parent and original directory, including symlink aliases."""
    if os.environ.get("CORE_PYTEST_WORKTREE_LIMITS") == "off" or _ControllerSlots in sys.meta_path:
        return
    try:
        parent = Path(sys.argv[0]).resolve(strict=True).parent
        st = parent.stat()
    except (OSError, RuntimeError):
        return
    if str(parent) == directory and identity == (st.st_dev, st.st_ino) and st.st_uid == os.getuid():
        sys.meta_path.insert(0, _ControllerSlots)
