"""Compatibility for old worktrees is scoped to the Git common directory."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

from lib import pytest_worktree_limits as bridge, test_slots


def test_linked_worktree_requires_a_matching_backlink(tmp_path):
    common = tmp_path / "main/.git"
    ref = common / "worktrees/topic"
    ref.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    (work / ".git").write_text(f"gitdir: {ref}\n")
    (ref / "gitdir").write_text(str(work / ".git"))
    assert bridge.checkout(work / "scripts/tests", common) == work
    assert bridge.checkout(common.parent / "scripts", common) == common.parent
    assert bridge.checkout(work, tmp_path / "different/.git") is None
    (ref / "gitdir").write_text(str(tmp_path / "wrong/.git"))
    assert bridge.checkout(work, common) is None
    (work / "nested/.git").mkdir(parents=True)
    assert bridge.checkout(work / "nested", common) is None


@pytest.mark.parametrize("workers,held,nested,expected", [
    (12, None, False, 2), (6, "4", True, 1), (12, "1", False, 1), (0, None, False, 0),
])
def test_legacy_requests_restore_the_environment_and_release_slots(
    tmp_path, monkeypatch, workers, held, nested, expected,
):
    monkeypatch.delitem(sys.modules, "_xdist_auto", raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 6)
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "slots"))
    for key, value in ((test_slots.HELD_ENV, held), ("PYTEST_XDIST_WORKER", "gw0" if nested else None)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    cleanups = []
    option = SimpleNamespace(numprocesses=workers, tx=["popen"] * workers)
    config = SimpleNamespace(option=option, getoption=lambda k, d: getattr(option, k, d), add_cleanup=cleanups.append)
    bridge.limit(config, tmp_path)
    assert len(option.tx) == option.numprocesses == expected
    if expected:
        assert os.environ[test_slots.HELD_ENV] == str(expected)
        cleanups.pop()()
    assert os.environ.get(test_slots.HELD_ENV) == held
    assert not cleanups
    with test_slots.acquire(2, limits=test_slots.configured()) as holder:
        assert holder.count == (int(held) if held else 2)
