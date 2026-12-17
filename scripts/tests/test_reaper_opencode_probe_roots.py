"""Tests for the `opencode-probe-roots` reaper (scripts/reaper/builtin/opencode_probe_roots.py).

Hermetic: the probe state dir is redirected through ``AGENT_OPENCODE_PROBE_STATE`` to a
throw-away under tmp_path, so no test reads or writes the real
``~/.local/state/opencode-probe``. The agent home (hence the opt-in file) is redirected
through ``CLAUDE_CONFIG_DIR``. The ``/proc`` sweep is replaced by an empty one except where
a test plants a holder. Time is ``ctx.now``; a directory's mtime is set forward with
``os.utime`` because a ctime cannot be set backwards.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reaper import liveness, registry, runner  # noqa: E402
from reaper.builtin import opencode_probe_roots as opr  # noqa: E402
from reaper.contract import KEEP, REMOVE, ReapContext  # noqa: E402
from session_scope.registry import ScopeRecord  # noqa: E402

NOW = 2_000_000_000.0
DAY = 86400.0
OLD = NOW - 10 * DAY
FRESH = NOW - 0.5 * DAY


@pytest.fixture
def state(tmp_path, monkeypatch) -> Path:
    base = tmp_path.resolve()
    probe_state = base / "probe-state"
    (probe_state / "runs").mkdir(parents=True)
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(probe_state))
    monkeypatch.setenv("HOME", str(base / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(base / "agent-home"))
    # an empty holder sweep: the real /proc sweep sees this machine's other
    # sessions and reports itself incomplete, which would keep every candidate
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())
    return probe_state / "runs"


def hold(monkeypatch, path) -> None:
    """One cwd holder at ``path`` through the real /proc sweep (fixture stub undone)."""
    monkeypatch.undo()
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(path.parent.parent))
    monkeypatch.setenv("HOME", str(path.parent.parent.parent / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(path.parent.parent.parent / "agent-home"))
    monkeypatch.setattr(
        liveness, "sweep_holders",
        lambda *a, **k: liveness.HolderSweep(held={"cwd": [str(path)], "exe": [], "fd": [], "maps": []}),
    )


def opt_in(state: Path, enabled: bool = True, retention: "int | None" = 3) -> None:
    path = state.parent.parent / "agent-home" / "reaper" / "opt-in.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"{opr.NAME} = {'true' if enabled else 'false'}\n"
    if retention is not None:
        text += f"[params.{opr.NAME}]\n{opr.RETENTION_KEY} = {retention}\n"
    path.write_text(text, encoding="utf-8")


def make_root(runs: Path, name: str, *, mtime: float = OLD, marker: bool = True,
              payload: int = 4096) -> Path:
    path = runs / name
    (path / "inner").mkdir(parents=True)
    (path / "inner" / "blob").write_bytes(b"x" * payload)
    if marker:
        (path / opr.MARKER).write_text("opencode probe run root\n", encoding="utf-8")
    os.utime(path / "inner" / "blob", (mtime, mtime))
    os.utime(path, (mtime, mtime))
    return path


def make_ctx(state: Path, *, dry_run: bool = False, retention: "object" = 3,
             records: "list[object] | None" = ()) -> ReapContext:
    return ReapContext(
        now=NOW, dry_run=dry_run, project_dir=state.parent / "project",
        deadletter_dir=state.parent / "deadletter", scope_records=list(records or []),
        params={opr.NAME: {opr.RETENTION_KEY: retention}},
    )


def judged(state: Path, ctx: "ReapContext | None" = None) -> "dict[str, tuple[str, str]]":
    return {Path(v.path).name: (v.action, v.reason) for v in opr.scan(ctx or make_ctx(state))}


def test_an_empty_runs_dir_judges_nothing(state):
    assert judged(state) == {}


def test_one_snapshot_per_scan_and_a_fresh_one_before_each_removal(state, monkeypatch):
    opt_in(state)
    a = make_root(state, "root.a")
    b = make_root(state, "root.b")
    calls = []

    def sweep():
        calls.append("sweep")
        if calls.count("sweep") > 1:
            return liveness.HolderSweep(held={"cwd": [str(a)], "exe": [], "fd": [], "maps": []})
        return liveness.HolderSweep()

    monkeypatch.setattr(liveness, "sweep_holders", sweep)
    monkeypatch.setattr(liveness, "read_mount_points", lambda: calls.append("mounts") or frozenset())
    assert [v.action for v in opr.scan(make_ctx(state))] == [REMOVE, REMOVE]
    assert calls == ["mounts", "sweep"]
    assert not opr.remove(str(a), make_ctx(state)) and a.exists()
    assert opr.remove(str(b), make_ctx(state)) and not b.exists()
    assert [v.action for v in opr.scan(make_ctx(state))] == [KEEP]
    assert calls == ["mounts", "sweep"] * 4


def test_a_stale_marked_root_is_removed(state):
    opt_in(state)
    make_root(state, "root.abc123")
    (action, _), = judged(state).values()
    assert action == REMOVE


def test_non_root_names_get_no_verdict(state):
    opt_in(state)
    make_root(state, "root.kept")
    (state / "20261128T120000Z").mkdir()
    (state / "negative").mkdir()
    assert set(judged(state)) == {"root.kept"}


def test_a_root_without_the_marker_is_kept(state):
    opt_in(state)
    stray = make_root(state, "root.stray", marker=False)
    (action, reason), = judged(state).values()
    assert action == KEEP
    assert "no-probe-marker" in reason
    assert stray.is_dir()


def test_a_fresh_root_is_kept_for_debugging(state):
    opt_in(state)
    make_root(state, "root.fresh", mtime=FRESH)
    (action, reason), = judged(state).values()
    assert action == KEEP
    assert "idle" in reason


def test_routine_pressure_skips_recent_probe_contents_but_checks_older_roots_and_removal(state, monkeypatch):
    opt_in(state)
    recent = make_root(state, "root.fresh", mtime=FRESH)
    old = make_root(state, "root.old")
    ctx = make_ctx(state)
    ctx.routine_pressure_free_percent = 4.0
    visited = []
    walk = liveness.walk_tree

    def trace(top, *args, **kwargs):
        visited.append(top)
        return walk(top, *args, **kwargs)

    monkeypatch.setattr(liveness, "walk_tree", trace)
    fresh, stale = opr.scan(ctx)
    assert (fresh.path, fresh.action, fresh.size) == (str(recent), KEEP, 0)
    assert stale.action == REMOVE and stale.size >= 4096
    assert opr.snapshot_extra([fresh, stale]) == {"kept_unmeasured": 1}
    assert visited == [str(old)]
    (old / "inner" / ".git").mkdir()
    assert not opr.remove(str(old), ctx) and old.is_dir()
    assert not opr.remove(str(recent), ctx) and recent.is_dir()
    assert visited == [str(old), str(old), str(recent)]
    ctx.routine_pressure_free_percent = None
    ctx.pressured = frozenset({opr.NAME})
    assert all(v.size >= 4096 for v in opr.scan(ctx))


def test_without_a_retention_nothing_is_removable(state):
    opt_in(state)
    make_root(state, "root.old")
    verdicts = judged(state, make_ctx(state, retention=None))
    (action, reason), = verdicts.values()
    assert action == KEEP
    assert "retention-unset" in reason


def test_a_retention_below_the_floor_keeps(state):
    opt_in(state)
    make_root(state, "root.old", mtime=NOW - 10 * DAY)
    (action, reason), = judged(state, make_ctx(state, retention=opr.RETENTION_FLOOR_DAYS - 1)).values()
    assert action == KEEP
    assert "retention-below-floor" in reason


def test_a_string_retention_from_the_table_is_accepted(state):
    opt_in(state)
    make_root(state, "root.old")
    (action, _), = judged(state, make_ctx(state, retention="5")).values()
    assert action == REMOVE


def test_without_the_opt_in_a_live_pass_keeps_and_a_dry_run_shows(state):
    opt_in(state, enabled=False)
    make_root(state, "root.old")
    (action, reason), = judged(state).values()
    assert action == KEEP
    assert "opt-in-off" in reason
    (action, _), = judged(state, make_ctx(state, dry_run=True)).values()
    assert action == REMOVE


def test_a_process_holding_the_root_keeps_it(state, monkeypatch):
    opt_in(state)
    path = make_root(state, "root.held")
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], cwd=path)
    try:
        hold(monkeypatch, path)
        (action, reason), = judged(state).values()
        assert action == KEEP
        assert "holds it" in reason
    finally:
        holder.terminate()
        holder.wait()


def test_a_live_session_scope_record_owns_keeps_the_root(state):
    opt_in(state)
    path = make_root(state, "root.owned")
    record = ScopeRecord(session_id="live-session", cwd=str(path), repo_root=str(path),
                         pid=os.getpid(), heartbeat_ts=NOW)
    ctx = make_ctx(state, records=[record])
    (action, reason), = judged(state, ctx).values()
    assert action == KEEP
    assert "owns it" in reason


def test_a_nested_git_repository_keeps_the_root(state):
    opt_in(state)
    path = make_root(state, "root.git")
    (path / "repo").mkdir()
    subprocess.run(["git", "init", "-q", str(path / "repo")], check=True)
    (action, reason), = judged(state).values()
    assert action == KEEP
    assert "nested-git" in reason or ".git" in reason


def test_a_symlinked_root_is_kept(state):
    opt_in(state)
    make_root(state, "root.real")
    (state / "root.link").symlink_to(state / "root.real", target_is_directory=True)
    verdicts = judged(state)
    action, reason = verdicts["root.link"]
    # the scan's own symlink clause decides, not liveness's not-a-directory fallback
    assert action == KEEP
    assert reason.startswith("symlink")
    assert verdicts["root.real"][0] == REMOVE


def test_the_state_dir_override_decides_where_to_scan(state, tmp_path, monkeypatch):
    opt_in(state)
    make_root(state, "root.here")
    other = tmp_path / "other-probe-state" / "runs"
    other.mkdir(parents=True)
    make_root(other, "root.there")
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(other.parent))
    assert set(judged(other)) == {"root.there"}


def test_the_pressure_paths_are_the_runs_dir(state):
    assert opr.pressure_paths(make_ctx(state)) == [str(state)]


def test_remove_rejudges_and_refuses_a_live_root(state, monkeypatch):
    opt_in(state)
    path = make_root(state, "root.held")
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], cwd=path)
    try:
        hold(monkeypatch, path)
        assert opr.remove(str(path), make_ctx(state)) is False
        assert path.is_dir()
    finally:
        holder.terminate()
        holder.wait()


def test_remove_removes_the_root_once_the_holder_is_gone(state, monkeypatch):
    opt_in(state)
    path = make_root(state, "root.hone")
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], cwd=path)
    try:
        hold(monkeypatch, path)
        assert opr.remove(str(path), make_ctx(state)) is False
        assert path.is_dir()
    finally:
        holder.terminate()
        holder.wait()
    monkeypatch.undo()
    state2 = state.parent.parent / "agent-home"
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(path.parent.parent))
    monkeypatch.setenv("HOME", str(state2.parent / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(state2))
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())
    assert opr.remove(str(path), make_ctx(state)) is True
    assert not path.exists()


def test_remove_refuses_a_path_outside_the_runs_dir(state, tmp_path):
    opt_in(state)
    outside = tmp_path / "elsewhere" / "root.abc"
    outside.mkdir(parents=True)
    (outside / opr.MARKER).write_text("opencode probe run root\n", encoding="utf-8")
    assert opr.remove(str(outside), make_ctx(state)) is False
    assert outside.is_dir()


def test_remove_refuses_a_root_without_the_marker(state):
    opt_in(state)
    stray = make_root(state, "root.stray", marker=False)
    assert opr.remove(str(stray), make_ctx(state)) is False
    assert stray.is_dir()


def test_summary_names_each_runs_dir_and_reason(state):
    opt_in(state)
    make_root(state, "root.old")
    make_root(state, "root.fresh", mtime=FRESH)
    text = opr.summary(opr.scan(make_ctx(state)))
    assert f"{opr.NAME} root={state}" in text
    assert f"{opr.NAME} removable=1" in text
    assert "reason=opt-in-off" not in text
    assert "reason=idle-floor" in text or "idle" in text


def test_the_reaper_is_discovered_by_name(state, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    found = registry.discover(project)
    assert (opr.NAME, "builtin") in [(r.name, r.layer) for r in found]


def test_a_full_live_pass_through_the_runner_removes_only_the_stale_root(state, tmp_path):
    opt_in(state)
    stale = make_root(state, "root.stale", payload=2048)
    fresh = make_root(state, "root.fresh", mtime=FRESH, payload=2048)
    reaper = registry.Reaper(opr.NAME, "builtin", opr.__file__, opr)
    stamps, log = tmp_path / "stamps", tmp_path / "removed.jsonl"
    out = io.StringIO()
    removed = runner.execute_pass(
        [reaper], make_ctx(state, dry_run=False), dry_run=False, force_run=True, only=opr.NAME,
        stamps=stamps, log_path=log, out=out, err=io.StringIO(),
    )
    assert removed == 1
    assert not stale.exists()
    assert fresh.is_dir()
