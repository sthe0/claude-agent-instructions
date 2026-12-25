"""Tests for the runner's disk-pressure mode (`--on-pressure`).

Hermetic: free space is injected through percentage or filesystem probes, reapers are in-memory
fakes, and HOME, the config root and config.md are redirected to tmp_path, so no test reads
the real disk's free space, the real config.md, ~/.claude-agent or ~/.local/state.
"""
from __future__ import annotations

import fcntl
import io
import json
import re
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentctl import config as agentctl_config  # noqa: E402
from reaper import runner  # noqa: E402
from reaper.builtin import pytest_basetemp  # noqa: E402
from reaper.contract import ReapContext  # noqa: E402
from test_reaper_runner import NOW, Fake, keep, rm  # noqa: E402

THRESHOLD = 10.0
MINUTE = 60.0


def pressured_fake(name, verdicts, *paths, **kw):
    fake = Fake(name, verdicts, **kw)
    fake.reaper.module.pressure_paths = lambda ctx: [str(p) for p in paths]
    return fake


class PressureEnv:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        self.stamps = tmp / "stamps"
        self.log = tmp / "removed.jsonl"
        self.pressure_log = tmp / "pressure.jsonl"
        self.item = tmp / "item"
        self.item.mkdir()
        self.free: "dict[str, float | None]" = {}
        monkeypatch.setattr(runner, "free_percent", lambda path: self.free[path])

    def ctx(self, **kw):
        return ReapContext(
            now=kw.pop("now", NOW), dry_run=kw.pop("dry_run", False), project_dir=self.tmp,
            deadletter_dir=self.tmp / "deadletter", **kw,
        )

    def run(self, fakes, *, dry_run=False, now=NOW, threshold=THRESHOLD, duration=0):
        out, err = io.StringIO(), io.StringIO()
        runner.execute_pressure(
            [f.reaper for f in fakes], self.ctx(dry_run=dry_run, now=now),
            threshold=threshold, stamps=self.stamps, log_path=self.log,
            pressure_log=self.pressure_log, out=out, err=err, clock=lambda: now + duration,
        )
        return out.getvalue(), err.getvalue()

    def readings(self, fakes, *, now=NOW, threshold=THRESHOLD, free_fn=None):
        return runner.pressure_readings(
            [f.reaper for f in fakes], self.ctx(now=now), threshold, self.stamps,
            free_fn or (lambda path: self.free[path]),
        )

    def log_records(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def attempt_records(self):
        return [r for r in self.log_records() if "outcome" not in r]

    def pressure_records(self):
        if not self.pressure_log.exists():
            return []
        return [json.loads(line) for line in self.pressure_log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def env(tmp_path, monkeypatch) -> PressureEnv:
    return PressureEnv(tmp_path.resolve(), monkeypatch)


@pytest.fixture
def hermetic(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    for sub in ("home", "config", "project"):
        (root / sub).mkdir()
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root / "config"))
    monkeypatch.setenv("CLAUDE_REAPER_PLUGIN_DIR", str(root / "plugins"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root / "project"))
    return root


def write_config(path: Path, value: str) -> Path:
    path.write_text(f"| Key | Value |\n|---|---|\n| `reaper-pressure-free-percent` | `{value}` | basis |\n", encoding="utf-8")
    return path


@pytest.fixture
def armed(hermetic, monkeypatch):
    monkeypatch.setattr(agentctl_config, "CONFIG_MD", write_config(hermetic / "config.md", "10"))
    return hermetic


def state_dir(root: Path) -> Path:
    return root / "home" / ".local" / "state" / "claude-reaper"


# ── when is a reaper due ──────────────────────────────────────────────────

def test_below_the_threshold_with_no_cooldown_stamp_is_due(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 9.9
    [reading] = env.readings([a])
    assert (reading.name, reading.free, reading.status) == ("a", 9.9, "due")


def test_equal_to_threshold_is_not_due(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = THRESHOLD
    assert [r.status for r in env.readings([a])] == ["ok"]


def test_above_the_threshold_is_ok(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 55.0
    assert [r.status for r in env.readings([a])] == ["ok"]


def test_cooldown_not_elapsed_is_not_due(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 1.0
    runner._write_stamp(env.stamps, "a.pressure", NOW - (runner.PRESSURE_COOLDOWN_MIN - 1) * MINUTE)
    assert [r.status for r in env.readings([a])] == ["cooldown"]


def test_cooldown_elapsed_is_due_again(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 1.0
    runner._write_stamp(env.stamps, "a.pressure", NOW - runner.PRESSURE_COOLDOWN_MIN * MINUTE)
    assert [r.status for r in env.readings([a])] == ["due"]


def test_the_throttle_stamp_does_not_start_the_cooldown(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 1.0
    env.stamps.mkdir()
    runner._write_stamp(env.stamps, "a", NOW)
    assert [r.status for r in env.readings([a])] == ["due"]


def test_the_lowest_free_percentage_among_the_paths_decides(env):
    roomy, tight = env.tmp / "roomy", env.tmp / "tight"
    a = pressured_fake("a", [], roomy, tight)
    env.free.update({str(roomy): 80.0, str(tight): 4.0})
    [reading] = env.readings([a])
    assert (reading.free, reading.status) == (4.0, "due")


def test_a_reaper_without_pressure_paths_gets_no_reading(env):
    plain = Fake("plain", [])
    env.free[str(env.tmp)] = 1.0
    assert env.readings([plain]) == []


def test_unreadable_free_space_gives_no_reading_so_never_due(env):
    a = pressured_fake("a", [], env.tmp)
    assert env.readings([a], free_fn=lambda path: None) == []


def test_pressure_paths_that_raise_give_no_reading(env):
    a = Fake("a", [])

    def boom(ctx):
        raise RuntimeError("no paths")

    a.reaper.module.pressure_paths = boom
    assert env.readings([a]) == []


# ── reading the disk and the config row ───────────────────────────────────

def test_free_percent_counts_blocks_available_to_the_user_not_free_blocks(monkeypatch, tmp_path):
    monkeypatch.setattr(runner.os, "statvfs", lambda path: types.SimpleNamespace(f_bavail=1, f_bfree=3, f_blocks=4))
    assert runner.free_percent(str(tmp_path)) == 25.0


def test_free_percent_of_a_missing_path_measures_its_nearest_existing_ancestor(monkeypatch, tmp_path):
    probed = []

    def fake_statvfs(path):
        probed.append(path)
        return types.SimpleNamespace(f_bavail=1, f_bfree=1, f_blocks=2)

    monkeypatch.setattr(runner.os, "statvfs", fake_statvfs)
    assert runner.free_percent(str(tmp_path / "not" / "there")) == 50.0
    assert probed == [str(tmp_path)]


def test_free_percent_is_unreadable_for_a_filesystem_with_no_blocks(monkeypatch, tmp_path):
    monkeypatch.setattr(runner.os, "statvfs", lambda path: types.SimpleNamespace(f_bavail=0, f_bfree=0, f_blocks=0))
    assert runner.free_percent(str(tmp_path)) is None


def test_the_threshold_is_read_from_the_config_row(tmp_path):
    assert runner.read_pressure_threshold(write_config(tmp_path / "config.md", "12.5")) == 12.5


def test_a_row_that_is_missing_or_not_a_percentage_disarms(tmp_path):
    bad = tmp_path / "config.md"
    for value in ("abc", "0", "100", "150", "-5", "nan", "inf"):
        assert runner.read_pressure_threshold(write_config(bad, value)) is None, value
    bad.write_text("| `other-key` | `10` | x |\n", encoding="utf-8")
    assert runner.read_pressure_threshold(bad) is None
    assert runner.read_pressure_threshold(tmp_path / "absent.md") is None


def test_the_shipped_config_row_arms_the_mode():
    assert runner.read_pressure_threshold(agentctl_config.REPO_ROOT / "config.md") is not None


GIB = 1024 ** 3


def filesystem(available, total, block=4096):
    return types.SimpleNamespace(f_bavail=available // block, f_bfree=total // block,
                                 f_frsize=block, f_bsize=8192, f_blocks=total // block)


@pytest.mark.parametrize("capacity", [100, 2000])
@pytest.mark.parametrize("delta, status", [(-4096, "due"), (0, "ok"), (4096, "ok")])
def test_gib_threshold_is_independent_of_capacity(env, monkeypatch, capacity, delta, status):
    available = 50 * GIB + delta
    usage = filesystem(available, capacity * GIB)
    monkeypatch.setattr(runner.os, "statvfs", lambda path: usage)
    a = pressured_fake("a", [], env.tmp / "not-created")
    [reading] = env.readings([a], threshold=runner.ByteLimit(50 * GIB))
    assert (reading.free, reading.status) == (available, status)
    assert reading.percent == 100 * available / (capacity * GIB)


def test_least_available_bytes_decide_and_the_hint_uses_that_filesystem(env, monkeypatch):
    sizes = {"small": filesystem(40 * GIB, 100 * GIB), "large": filesystem(60 * GIB, 2000 * GIB)}
    monkeypatch.setattr(runner, "_usage", sizes.get)
    a = pressured_fake("a", [], "large", "small")
    seen = []

    def scan(ctx):
        seen.append((ctx.automatic_pressure_scan, ctx.routine_pressure_free_percent))
        return []

    a.reaper.module.scan = scan
    env.run([a], threshold=runner.ByteLimit(50 * GIB))
    assert seen == [(True, 40.0)]
    [row] = env.pressure_records()
    assert row["free"] == {"a": 40 * GIB}
    assert row["free_percent"] == {"a": 40.0}
    [reading] = env.readings([a], now=NOW + 11 * MINUTE, threshold=runner.ByteLimit(50 * GIB))
    assert reading.status == "cooldown"
    sizes["small"] = filesystem(39 * GIB, 100 * GIB)
    [reading] = env.readings([a], now=NOW + 11 * MINUTE, threshold=runner.ByteLimit(50 * GIB))
    assert reading.status == "due"
    del sizes["large"]
    assert env.readings([a], threshold=runner.ByteLimit(50 * GIB)) == []


def test_byte_limit_remeasured_before_last_resort(env, monkeypatch):
    pair = LastResortPair(env, freed_by_b=50)
    monkeypatch.setattr(runner, "_usage", lambda path: filesystem(int(env.free[path] * GIB), 2000 * GIB))
    limit = runner.ByteLimit(50 * GIB)
    out, _ = env.run(pair.fakes, threshold=limit, dry_run=True)
    assert "still below 50.00 GiB" in out
    assert not pair.order
    env.run(pair.fakes, threshold=limit)
    assert pair.order == ["b"]
    [record] = env.pressure_records()
    assert record["free_after"] == {"a": 50 * GIB}
    assert record["last_resort_skipped"] == ["a"]


def test_pytest_basetemp_names_its_root_as_its_pressure_path():
    assert pytest_basetemp.pressure_paths(None) == [str(pytest_basetemp.pytest_root())]


# ── what a pressured pass may do ──────────────────────────────────────────

def test_non_due_keep_vetoes_pressured_removal(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    b = Fake("b", [keep(env.item)])
    env.free[str(env.tmp)] = 3.0
    env.run([a, b])
    assert a.removed == []
    assert env.log_records() == []


def test_a_pressured_reaper_removes_what_nothing_vetoes(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    assert a.removed == [str(env.item)]
    assert [r["path"] for r in env.attempt_records()] == [str(env.item)]


def test_a_reaper_that_is_not_pressured_cannot_remove_even_what_it_proposes(env):
    a = pressured_fake("a", [], env.tmp)
    b = Fake("b", [rm(env.item)])
    env.free[str(env.tmp)] = 3.0
    env.run([a, b])
    assert b.removed == []


def test_every_reaper_scans_in_a_pressure_pass_but_only_the_pressured_one_is_due(env):
    a = pressured_fake("a", [], env.tmp)
    b = Fake("b", [])
    env.free[str(env.tmp)] = 3.0
    env.run([a, b])
    assert (a.scans, a.dues) == (1, [True])
    assert (b.scans, b.dues) == (1, [False])


def test_the_pressured_set_is_visible_to_scan_and_empty_in_a_normal_pass(env):
    seen = []
    a = pressured_fake("a", [], env.tmp)
    inner = a.reaper.module.scan
    a.reaper.module.scan = lambda ctx: (seen.append(ctx.pressured), inner(ctx))[1]
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    runner.execute_pass(
        [a.reaper], env.ctx(), dry_run=False, force_run=True, only=None,
        stamps=env.stamps, log_path=env.log, out=io.StringIO(), err=io.StringIO(),
    )
    assert seen == [frozenset({"a"}), frozenset()]


def test_a_failed_scan_cancels_a_pressured_removal(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    broken = Fake("broken", [], scan_exc=RuntimeError("exploded"))
    env.free[str(env.tmp)] = 3.0
    env.run([a, broken])
    assert a.removed == []
    assert env.readings([a], now=NOW + 10 * MINUTE)[0].status == "due"


def test_a_pressure_pass_writes_no_throttle_stamp(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    assert not (env.stamps / "a.stamp").exists()


def test_a_pressure_pass_starts_the_cooldown(env):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    assert float((env.stamps / "a.pressure.stamp").read_text(encoding="utf-8")) == NOW


def test_a_second_pass_inside_the_cooldown_does_not_run(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a], now=NOW)
    env.run([a], now=NOW + MINUTE)
    assert (a.scans, a.removed) == (1, [str(env.item)])


def test_a_pass_after_the_cooldown_runs_again(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a], now=NOW)
    env.run([a], now=NOW + runner.PRESSURE_COOLDOWN_MIN * MINUTE)
    assert a.scans == 2


def test_cooldown_starts_when_the_pass_finishes(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 5.0
    env.run([a], duration=25 * MINUTE)
    assert env.readings([a], now=NOW + 34 * MINUTE)[0].status == "cooldown"
    assert env.readings([a], now=NOW + 35 * MINUTE)[0].status == "due"


def test_empty_passes_back_off_from_completion_then_a_removal_resets_the_delay(env):
    env.free[str(env.tmp)] = 5.0
    a = pressured_fake("a", [], env.tmp)
    start = NOW
    for delay in (30, 60, 120, 120):
        env.run([a], now=start, duration=15 * MINUTE)
        start += (15 + delay) * MINUTE
        assert env.readings([a], now=start - 1)[0].status == "cooldown"
        assert env.readings([a], now=start)[0].status == "due"
    assert a.scans == 4
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.run([a], now=start)
    assert env.readings([a], now=start + 10 * MINUTE)[0].status == "due"


@pytest.mark.parametrize("before,after", [(5.0, 4.0), (2.1, 2.0), (1.0, 1.0)])
def test_a_drop_or_critical_free_space_restores_the_minimum_delay(env, before, after):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = before
    env.run([a])
    env.free[str(env.tmp)] = after
    assert env.readings([a], now=NOW + 9 * MINUTE)[0].status == "cooldown"
    assert env.readings([a], now=NOW + 10 * MINUTE)[0].status == "due"


@pytest.mark.parametrize("data", ["{", "null", "[]", '{"finished":0,"free":6,"empty_passes":3}'])
def test_incomplete_or_stale_backoff_falls_back_to_the_numeric_cooldown(env, data):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = 5.0
    env.run([a])
    (env.stamps / "a.pressure.json").write_text(data)
    assert env.readings([a], now=NOW + 9 * MINUTE)[0].status == "cooldown"
    assert env.readings([a], now=NOW + 10 * MINUTE)[0].status == "due"


def test_an_ok_reading_runs_nothing_and_writes_nothing(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 50.0
    out, err = env.run([a])
    assert (a.scans, out, err) == (0, "", "")
    assert not env.stamps.exists() and env.pressure_records() == []


def test_the_pass_is_recorded_with_the_free_percent_and_the_removed_count(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    [record] = env.pressure_records()
    assert (record["free"], record["due"], record["removed"], record["threshold"]) == ({"a": 3.0}, ["a"], 1, THRESHOLD)


# ── last resort ───────────────────────────────────────────────────────────

class LastResortPair:
    """A last-resort reaper ``a`` and an ordinary reaper ``b`` on the same short path; each
    proposes its own item, and every removal is appended to ``order``."""

    def __init__(self, env: PressureEnv, *, freed_by_b: "float | None" = None):
        self.order: "list[str]" = []
        self.a_item, self.b_item = env.tmp / "a-item", env.tmp / "b-item"
        self.a_item.mkdir()
        self.b_item.mkdir()
        self.a = pressured_fake("a", [rm(self.a_item)], env.tmp)
        self.a.reaper.module.LAST_RESORT = True
        self.b = pressured_fake("b", [rm(self.b_item)], env.tmp)
        self.a.remove_hook = lambda path: self.order.append("a")

        def b_removes(path):
            self.order.append("b")
            if freed_by_b is not None:
                env.free[str(env.tmp)] = freed_by_b

        self.b.remove_hook = b_removes
        env.free[str(env.tmp)] = 3.0

    @property
    def fakes(self):
        return [self.a, self.b]


@pytest.mark.parametrize("free, options, cli, automatic, expected", [
    (3.0, {}, False, True, 3.0),
    (2.0, {}, False, True, None),
    (1.0, {}, False, True, None),
    (0.0, {}, False, True, None),
    (3.0, {"force": True}, False, False, None),
    (3.0, {"only": "a"}, False, False, None),
    (3.0, {"threshold_source": "flag"}, False, False, None),
    (3.0, {}, True, False, None),
])
def test_only_routine_noncritical_scans_can_defer_a_measurement(env, free, options, cli, automatic, expected):
    a = pressured_fake("a", [], env.tmp)
    env.free[str(env.tmp)] = free
    seen = []

    def scan(ctx):
        seen.append(("scan", ctx.automatic_pressure_scan, ctx.routine_pressure_free_percent, ctx.may_defer_kept_size))
        return [rm(env.item)]

    def remove(path, ctx):
        seen.append(("remove", ctx.automatic_pressure_scan, ctx.routine_pressure_free_percent))

    a.reaper.module.scan = scan
    a.reaper.module.remove = remove
    runner.execute_pressure(
        [a.reaper], env.ctx(param_sources={"a": {"key": "cli" if cli else "table"}}),
        threshold=THRESHOLD, stamps=env.stamps, log_path=env.log, pressure_log=env.pressure_log,
        out=io.StringIO(), err=io.StringIO(), **options,
    )
    assert seen == [("scan", automatic, expected, expected is not None), ("remove", False, None)]
    timing = env.pressure_records()[0]["timings"]["a"]
    assert timing["scan_s"] >= 0 and timing["remove_s"] >= 0


@pytest.mark.parametrize("after, expected", [(2.5, 2.5), (1.9, None)])
def test_last_resort_uses_the_second_reading_and_veto_scans_get_no_hint(env, after, expected):
    pair = LastResortPair(env, freed_by_b=after)
    seen = []

    def scan(ctx):
        seen.append((ctx.automatic_pressure_scan, ctx.routine_pressure_free_percent))
        return []

    pair.a.reaper.module.scan = scan
    env.run(pair.fakes)
    assert seen == [(False, None), (True, expected)]
    env.run(pair.fakes, dry_run=True, now=NOW + 24 * 3600)
    assert seen[-1] == (False, None)


def test_a_last_resort_reaper_runs_after_the_ordinary_ones(env):
    pair = LastResortPair(env)
    env.run(pair.fakes)
    assert pair.order == ["b", "a"]


def test_a_last_resort_reaper_is_skipped_when_the_others_freed_enough(env):
    pair = LastResortPair(env, freed_by_b=50.0)
    env.run(pair.fakes)
    assert (pair.a.removed, pair.b.removed) == ([], [str(pair.b_item)])


def test_a_last_resort_reaper_runs_when_free_space_is_still_short(env):
    pair = LastResortPair(env, freed_by_b=5.0)
    env.run(pair.fakes)
    assert pair.a.removed == [str(pair.a_item)]


def test_a_last_resort_reaper_alone_runs_without_a_second_reading(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    a.reaper.module.LAST_RESORT = True
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    assert a.removed == [str(env.item)]


def test_a_skipped_last_resort_is_recorded_with_the_free_space_after_the_others(env):
    pair = LastResortPair(env, freed_by_b=50.0)
    env.run(pair.fakes)
    [record] = env.pressure_records()
    assert (record["last_resort_skipped"], record["free_after"]) == (["a"], {"a": 50.0})


def test_a_skipped_last_resort_gets_no_cooldown_stamp(env):
    pair = LastResortPair(env, freed_by_b=50.0)
    env.run(pair.fakes)
    assert not (env.stamps / "a.pressure.stamp").exists()
    assert (env.stamps / "b.pressure.stamp").exists()


def test_a_last_resort_that_ran_starts_its_cooldown(env):
    pair = LastResortPair(env)
    env.run(pair.fakes)
    assert float((env.stamps / "a.pressure.stamp").read_text(encoding="utf-8")) == NOW


def test_a_reaper_with_last_resort_false_runs_and_its_record_is_unchanged(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    a.reaper.module.LAST_RESORT = False
    env.free[str(env.tmp)] = 3.0
    env.run([a])
    [record] = env.pressure_records()
    assert a.removed == [str(env.item)]
    assert "last_resort_skipped" not in record and "free_after" not in record


def test_dry_run_prints_the_run_order_with_the_last_resort_marked_conditional(env):
    pair = LastResortPair(env)
    out, _ = env.run(pair.fakes, dry_run=True)
    order = [line for line in out.splitlines() if line.startswith("order: ")]
    assert order == ["order: b", "order: a (last resort: only if free space is still below 10.0% after the others)"]
    assert pair.order == []


def test_a_scheduled_pass_runs_a_last_resort_reaper_like_any_other(env):
    a = Fake("a", [rm(env.item)])
    a.reaper.module.LAST_RESORT = True
    runner.execute_pass(
        [a.reaper], env.ctx(), dry_run=False, force_run=False, only=None,
        stamps=env.stamps, log_path=env.log, out=io.StringIO(), err=io.StringIO(),
    )
    assert a.removed == [str(env.item)]


# ── dry run ───────────────────────────────────────────────────────────────

def test_dry_run_prints_the_status_line_and_the_verdicts_and_changes_nothing(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    env.free[str(env.tmp)] = 3.0
    out, _ = env.run([a], dry_run=True)
    lines = out.splitlines()
    assert lines[0] == "a free 3.0% threshold 10.0% -> due"
    assert lines[1] == f"a REMOVE {env.item} (stale)"
    assert (a.removed, env.log_records(), env.pressure_records()) == ([], [], [])
    assert not env.stamps.exists()


def test_dry_run_status_line_has_the_documented_shape_for_every_status(env):
    a = pressured_fake("a", [], env.tmp)
    shape = re.compile(r"^a free [0-9.]+% threshold [0-9.]+% -> (due|ok|cooldown)$")
    for free, stamp in ((50.0, None), (3.0, None), (3.0, NOW)):
        env.free[str(env.tmp)] = free
        if stamp:
            runner._write_stamp(env.stamps, "a.pressure", stamp)
        out, _ = env.run([a], dry_run=True)
        assert shape.match(out.splitlines()[0]), out


def test_dry_run_prints_a_veto_as_keep(env):
    a = pressured_fake("a", [rm(env.item)], env.tmp)
    b = Fake("b", [keep(env.item)])
    env.free[str(env.tmp)] = 3.0
    out, _ = env.run([a, b], dry_run=True)
    assert f"a KEEP {env.item} (kept by b)" in out.splitlines()


# ── main ──────────────────────────────────────────────────────────────────

def discover_of(*fakes):
    return lambda project, warn: [f.reaper for f in fakes]


def machine_config(root, value):
    machine = root / "config" / "reaper"
    machine.mkdir()
    (machine / "opt-in.toml").write_text(f"pressure-free-gib = {value}\ndisk-watch = true\n")
    return machine


def test_machine_limit_overrides_percentage_and_drives_the_watch(armed, monkeypatch, capsys):
    machine = machine_config(armed, "50")
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "_usage", lambda path: filesystem(49 * GIB, 100 * GIB))
    assert runner.main(["--on-pressure", "--dry-run"], discover=discover_of(a)) == 0
    assert "a free 49.00 GiB threshold 50.00 GiB -> due" in capsys.readouterr().out
    assert sorted(p.name for p in machine.iterdir()) == ["opt-in.toml"]
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    row = json.loads((machine / "pressure.jsonl").read_text())
    assert (row["threshold_source"], row["threshold_unit"], row["threshold"]) == ("machine", "bytes", 50 * GIB)
    assert row["free"] == {"a": 49 * GIB}
    state = json.loads((machine / "disk-watch.json").read_text())
    assert (state["threshold_bytes"], state["free_bytes"]) == (50 * GIB, 49 * GIB)
    assert "below_since" in state and state["hour_readings"][-1][1] == 49.0
    monkeypatch.setattr(runner, "_usage", lambda path: filesystem(50 * GIB, 2000 * GIB))
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    assert "below_since" not in json.loads((machine / "disk-watch.json").read_text())


@pytest.mark.parametrize("value", ["0", "-1", "true", "1.5", '"50"', "nan", "["])
def test_invalid_machine_limit_disarms_instead_of_falling_back(armed, monkeypatch, capsys, value):
    machine = machine_config(armed, value)
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0)
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    assert "disarmed" in capsys.readouterr().err
    assert a.scans == 0 and not (machine / "pressure.jsonl").exists()


def test_explicit_threshold_stays_percentage_on_a_machine_with_a_byte_limit(armed, monkeypatch):
    machine = machine_config(armed, "50")
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "_usage", lambda path: filesystem(60 * GIB, 200 * GIB))
    assert runner.main(["--on-pressure", "--pressure-threshold", "40"], discover=discover_of(a)) == 0
    row = json.loads((machine / "pressure.jsonl").read_text())
    assert (row["threshold_source"], row["threshold"], row["free"]) == ("flag", 40.0, {"a": 30.0})
    assert "threshold_unit" not in row and not (machine / "disk-watch.json").exists()


def test_main_runs_the_pressured_reaper_and_stamps_only_the_cooldown(armed, monkeypatch):
    victim = armed / "victim"
    victim.mkdir()
    a = pressured_fake("a", [rm(victim)], armed)
    monkeypatch.setattr(runner, "free_percent", lambda path: 4.0)
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    assert a.removed == [str(victim)]
    assert (state_dir(armed) / "a.pressure.stamp").is_file()
    assert not (state_dir(armed) / "a.stamp").exists()
    assert (armed / "config" / "reaper" / "pressure.jsonl").is_file()


def test_main_disarms_on_a_bad_row_and_runs_nothing(hermetic, monkeypatch, capsys):
    monkeypatch.setattr(agentctl_config, "CONFIG_MD", write_config(hermetic / "config.md", "0"))
    a = pressured_fake("a", [], hermetic)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0)
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    assert "disarmed" in capsys.readouterr().err
    assert a.scans == 0


def test_main_disarms_when_config_md_cannot_be_read(hermetic, monkeypatch, capsys):
    monkeypatch.setattr(agentctl_config, "CONFIG_MD", hermetic / "absent.md")
    a = pressured_fake("a", [], hermetic)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0)
    assert runner.main(["--on-pressure", "--dry-run"], discover=discover_of(a)) == 0
    assert "disarmed" in capsys.readouterr().err


def test_main_with_the_lock_held_exits_zero_without_running(armed, monkeypatch):
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0)
    path = runner.pressure_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    assert a.scans == 0


def test_main_dry_run_takes_no_lock_and_prints_its_line_while_a_run_holds_it(armed, monkeypatch, capsys):
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "free_percent", lambda path: 4.0)
    path = runner.pressure_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert runner.main(["--on-pressure", "--dry-run"], discover=discover_of(a)) == 0
    assert capsys.readouterr().out.splitlines()[0] == "a free 4.0% threshold 10.0% -> due"


def test_main_releases_the_lock_after_the_run(armed, monkeypatch):
    a = pressured_fake("a", [], armed)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0)
    assert runner.main(["--on-pressure"], discover=discover_of(a)) == 0
    with runner.pressure_lock_path().open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_on_pressure_does_not_combine_with_upkeep_only(hermetic):
    with pytest.raises(SystemExit) as raised:
        runner.main(["--on-pressure", "--upkeep-only"], discover=discover_of())
    assert raised.value.code == 2


def test_a_live_pressure_run_exits_zero_even_if_discovery_fails(armed, capsys):
    def explode(project, warn):
        raise RuntimeError("no discovery")

    assert runner.main(["--on-pressure"], discover=explode) == 0
    assert "runner error" in capsys.readouterr().err


def test_a_normal_pass_ignores_the_pressure_paths(hermetic, monkeypatch):
    a = pressured_fake("a", [], hermetic)
    monkeypatch.setattr(runner, "free_percent", lambda path: 1.0 / 0.0)
    assert runner.main([], discover=discover_of(a)) == 0
    assert (state_dir(hermetic) / "a.stamp").is_file()
    assert not (state_dir(hermetic) / "a.pressure.stamp").exists()
