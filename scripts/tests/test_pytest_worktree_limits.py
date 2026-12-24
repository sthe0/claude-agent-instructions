"""Compatibility for old worktrees is scoped to the Git common directory."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib import pytest_worktree_limits as bridge, test_slots
from lib import install_worktree_limits, legacy_controller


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


@pytest.mark.parametrize("explicit", [None, 4])
def test_legacy_auto_parallel_can_start_two_short_but_explicit_workers_must_wait(
    tmp_path, monkeypatch, explicit,
):
    auto = SimpleNamespace(__file__=tmp_path / "scripts/tests/_xdist_auto.py", wants_auto_parallel=lambda c: True)
    monkeypatch.setitem(sys.modules, "_xdist_auto", auto)
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    budget = test_slots.Limits(8, 4, tmp_path / "locks", 0)
    monkeypatch.setattr(test_slots, "limits_from_rows", lambda *args: budget)
    monkeypatch.setattr(test_slots, "AUTO_REDUCE_TWO_AFTER_S", 0)
    cleanups = []
    option = SimpleNamespace(numprocesses=explicit)
    config = SimpleNamespace(option=option, getoption=lambda k, d: getattr(option, k, d), add_cleanup=cleanups.append,
                             hook=SimpleNamespace(pytest_xdist_auto_num_workers=lambda config: 12))
    with test_slots.acquire(4, limits=budget), test_slots.acquire(2, limits=budget):
        if explicit is None:
            bridge.limit(config, tmp_path)
            assert option.maxprocesses == config._core_worktree_workers == 2
            assert os.environ[test_slots.HELD_ENV] == "2"
            cleanups.pop()()
        else:
            with pytest.raises(pytest.UsageError):
                bridge.limit(config, tmp_path)
        assert test_slots._available(budget.directory, 8) == 2
        assert not cleanups and test_slots.HELD_ENV not in os.environ


def test_bridge_defers_only_when_checkout_has_fair_scheduling(tmp_path, monkeypatch):
    auto = SimpleNamespace(__file__=tmp_path / "scripts/tests/_xdist_auto.py", ADAPTIVE_SLOTS=True)
    (tmp_path / "config.md").write_text("| `test-slots-per-run` | `3` |\n")
    monkeypatch.setitem(sys.modules, "_xdist_auto", auto)
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "slots"))
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 12)
    option = SimpleNamespace(numprocesses=9)
    cleanups = []
    config = SimpleNamespace(option=option, getoption=lambda k, d: getattr(option, k, d), add_cleanup=cleanups.append)
    bridge.limit(config, tmp_path)
    assert option.numprocesses == 3 and os.environ[test_slots.HELD_ENV] == "3"
    cleanups.pop()()
    auto.FAIR_SLOTS = True
    option.numprocesses = 9
    bridge.limit(config, tmp_path)
    assert option.numprocesses == 9 and not cleanups and test_slots.HELD_ENV not in os.environ


def _legacy_api():
    fields = ("DEFAULT_DIR", "SLOT_PREFIX", "QUEUE_FILE", "HELD_ENV", "DIR_ENV", "ACQUIRED", "INHERITED")
    return SimpleNamespace(**{key: getattr(test_slots, key) for key in fields}, DEFAULT_TOTAL=12,
                           acquire=lambda *a, **kw: "original", SlotWaitExpired=type("Expired", (Exception,), {}))


def test_controller_clips_only_the_shared_queue_and_retains_legacy_errors(tmp_path, monkeypatch):
    module = _legacy_api()
    legacy_controller._adapt(module)
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path / "slots"))
    private = test_slots.Limits(12, 12, tmp_path / "other", 0)
    assert module.acquire(12, limits=private) == "original"
    old = test_slots.Limits(12, 12, tmp_path / "slots", 0)
    for cpus, grant in ((12, 4), (6, 2), (1, 1)):
        monkeypatch.setattr(test_slots, "available_cpus", lambda: cpus)
        with module.acquire(12, limits=old) as holder:
            assert holder.count == grant and holder.source == module.ACQUIRED
            assert len(holder.fds) == grant
        assert test_slots._available(old.directory, 1) == 1
    with module.acquire(1, limits=old):
        with pytest.raises(module.SlotWaitExpired):
            module.acquire(1, limits=old)
    assert old.total == 12


def test_controller_preserves_narrower_request_and_ignores_other_protocols(tmp_path, monkeypatch):
    module = _legacy_api()
    monkeypatch.setenv(test_slots.DIR_ENV, str(tmp_path))
    monkeypatch.delenv(test_slots.HELD_ENV, raising=False)
    monkeypatch.setattr(test_slots, "available_cpus", lambda: 12)
    module.configured = lambda: test_slots.Limits(2, 1, tmp_path)
    legacy_controller._adapt(module)
    with module.acquire(12) as holder:
        assert holder.count == 1
    for attr in ("available_cpus", "QUEUE_FILE"):
        module = _legacy_api()
        setattr(module, attr, "other")
        legacy_controller._adapt(module)
        assert module.acquire(1) == "original"


def test_opt_in_matches_real_script_parent_and_only_legacy_slot_imports(tmp_path):
    # Run a real import after processing the same .pth file as the optional wheel.
    # The driver launches before pytest. Do not rely on pytest plugin autoload.
    site = tmp_path / "site"
    (site / "core_worktree_limits").mkdir(parents=True)
    (site / "core_worktree_limits/__init__.py").touch()
    for name in ("test_slots.py", "legacy_controller.py"):
        source = Path(test_slots.__file__).with_name(name)
        (site / "core_worktree_limits" / name).write_bytes(source.read_bytes())
    driver = tmp_path / "controllers"
    driver.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    marker = site / "core_worktree_limits.pth"
    marker.write_text(install_worktree_limits.controller_hook(driver), encoding="ascii")
    old = tmp_path / "scripts/lib"
    old.mkdir(parents=True)
    (old / "__init__.py").touch()
    (old / "test_slots.py").write_text(textwrap.dedent("""
        DEFAULT_TOTAL = 12
        DEFAULT_DIR, SLOT_PREFIX, QUEUE_FILE = "/tmp/core-test-slots-<uid>", "slot-", "queue"
        HELD_ENV, DIR_ENV = "CORE_TEST_SLOTS_HELD", "CORE_TEST_SLOTS_DIR"
        ACQUIRED, INHERITED = "acquired", "inherited"
        def acquire(want): return want
    """))
    code = textwrap.dedent("""
        import site, sys
        site.addsitedir(sys.argv[1])
        site.addsitedir(sys.argv[1])
        sys.path.insert(0, sys.argv[2])
        from lib import test_slots as old
        print(hasattr(old.acquire, "__wrapped__"),
              sum(getattr(x, "__name__", "") == "_ControllerSlots" for x in sys.meta_path))
    """)
    (driver / "check.py").write_text(code)
    (other / "check.py").write_text(code)
    (driver / "link.py").symlink_to(other / "check.py")

    def run(script, **env):
        return subprocess.check_output(
            [sys.executable, "-S", script.name, str(site), str(old.parent)], cwd=script.parent,
            env={"PATH": os.environ["PATH"], "CORE_PYTEST_WORKTREE_LIMITS": "on", **env},
            text=True, timeout=30).strip()

    assert run(driver / "check.py") == "True 1"
    assert run(driver / "check.py", CORE_PYTEST_WORKTREE_LIMITS="off") == "False 0"
    assert run(other / "check.py") == "False 0"
    assert run(driver / "link.py") == "False 0"
    driver.rename(tmp_path / "former")
    driver.mkdir()
    (driver / "check.py").write_text(code)
    assert run(driver / "check.py") == "False 0"
