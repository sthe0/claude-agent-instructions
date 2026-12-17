"""Tests for the `scratch-residue` reaper (scripts/reaper/builtin/scratch_residue.py).

Hermetic: the scratch root (through workspace_cleanup's own constant), the temp root (through
tempfile.tempdir) and the agent home (its opt-in file) are built under tmp_path; no test reads
the real /tmp/cc-scratch, the real session scratchpads or the real agent home. Time is
``ctx.now`` (a future now ages a freshly built tree past the retention); the /proc sweep is an
empty stub except where a test plants a hold.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentctl import workspace_cleanup  # noqa: E402
from reaper import liveness  # noqa: E402
from reaper.builtin import scratch_residue as sr  # noqa: E402
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused  # noqa: E402

DAY = 86400.0


def refusal(path: str, ctx: ReapContext) -> str:
    """The reason ``remove`` gave for refusing ``path`` (the test fails if it did not refuse)."""
    with pytest.raises(RemovalRefused) as refused:
        sr.remove(path, ctx)
    return str(refused.value)


def by_path(verdicts) -> dict:
    return {v.path: v for v in verdicts}


def reason_of(verdict) -> str:
    return dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag).get("reason", "")


def kind_of(verdict) -> str:
    return dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag).get("kind", "")


class World:
    def __init__(self, root: Path):
        self.root = root
        self.scratch = root / "cc-scratch"
        self.tmp = root / "tmp"
        self.home = root / "home"
        self.scratch.mkdir()
        self.tmp.mkdir()
        self.home.mkdir()
        self.t0 = time.time()

    def pad(self, session: str = "sess-1", prefix: str = "claude-t1", cwd_hash: str = "h1") -> Path:
        pad = self.tmp / prefix / cwd_hash / session / sr.SCRATCHPAD_NAME
        pad.mkdir(parents=True, exist_ok=True)
        return pad

    def stale_dir(self, parent: Path, name: str = "tmp.old") -> Path:
        path = parent / name
        (path / "inner").mkdir(parents=True)
        (path / "inner" / "blob").write_bytes(b"x" * 3000)
        return path

    def file(self, parent: Path, name: str = "f.bin") -> Path:
        path = parent / name
        path.write_bytes(b"x" * 3000)
        return path

    def record(self, session_id: str, *, cwd: str = "", repo: str = "", heartbeat: "float | None" = None) -> SimpleNamespace:
        return SimpleNamespace(
            session_id=session_id, cwd=cwd, repo_root=repo, pid=None,
            heartbeat_ts=self.t0 + 20 * DAY if heartbeat is None else heartbeat,
        )

    def opt_in(self, value: str = "true") -> None:
        path = self.home / "reaper" / "opt-in.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{sr.NAME} = {value}\n", encoding="utf-8")

    def ctx(self, *, dry_run: bool = False, records=(), params=None, now: "float | None" = None) -> ReapContext:
        return ReapContext(
            now=self.t0 + 20 * DAY if now is None else now, dry_run=dry_run,
            project_dir=self.root / "project", deadletter_dir=self.root / "dead",
            scope_records=list(records), params=params or {},
        )


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    built = World(tmp_path.resolve())
    monkeypatch.setattr(workspace_cleanup, "DEFAULT_SCRATCH_ROOT", str(built.scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(built.tmp))
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(built.home))
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    return built


# ── which entries are candidates ───────────────────────────────────────────


def test_the_entries_directly_under_each_root_are_candidates(world):
    pad_entry = world.stale_dir(world.pad())
    cc_dir = world.stale_dir(world.scratch, name="tmp.a")
    cc_file = world.file(world.scratch, "f.bin")
    verdicts = by_path(sr.scan(world.ctx()))
    assert set(verdicts) == {str(pad_entry), str(cc_dir), str(cc_file)}
    assert kind_of(verdicts[str(pad_entry)]) == sr.KIND_PAD
    assert kind_of(verdicts[str(cc_dir)]) == sr.KIND_CC


def test_only_the_entries_directly_under_a_source_are_candidates(world):
    pad = world.pad()
    world.stale_dir(pad / "sub")  # pad/sub is depth-1; nothing deeper is a candidate
    world.file(world.tmp, name="loose.bin")  # directly under the temp root
    world.stale_dir(world.tmp / "claude-t1" / "h1")  # a scratchpad level too high
    stray_pad = world.tmp / "other" / "sess" / sr.SCRATCHPAD_NAME
    stray_pad.mkdir(parents=True)
    world.file(stray_pad, "deep.bin")  # no claude-* prefix
    verdicts = by_path(sr.scan(world.ctx()))
    assert set(verdicts) == {str(pad / "sub")}


def test_a_scratchpad_shape_under_a_prefix_less_dir_is_not_scanned(world):
    stray = world.tmp / "other" / "h2" / "sess-2" / sr.SCRATCHPAD_NAME
    stray.mkdir(parents=True)
    world.stale_dir(stray)
    assert set(sr.scan(world.ctx())) == set()


def test_a_symlinked_scratchpad_component_is_not_entered(world):
    real = world.tmp / "real-session"
    real.mkdir()
    world.stale_dir(real)
    (world.tmp / "claude-t1" / "h1").mkdir(parents=True)
    (world.tmp / "claude-t1" / "h1" / "sess-1").symlink_to(real)
    assert sr.scan(world.ctx()) == []


# ── the judgment, by entry type ─────────────────────────────────────────────


def test_a_stale_directory_and_file_of_each_root_are_removed_in_a_dry_run(world):
    pad_dir = world.stale_dir(world.pad())
    cc_dir = world.stale_dir(world.scratch, name="tmp.a")
    cc_file = world.file(world.scratch, "f.bin")
    verdicts = by_path(sr.scan(world.ctx(dry_run=True)))
    assert {p: v.action for p, v in verdicts.items()} == {str(pad_dir): REMOVE, str(cc_dir): REMOVE, str(cc_file): REMOVE}


def test_a_fresh_entry_of_each_type_is_kept_at_the_idle_floor(world):
    pad_entry = world.stale_dir(world.pad())
    cc_file = world.file(world.scratch, "f.bin")
    verdicts = by_path(sr.scan(world.ctx(now=world.t0 + 10 * DAY)))
    assert {reason_of(v) for v in verdicts.values()} == {liveness.IDLE_FLOOR}
    assert set(verdicts) == {str(pad_entry), str(cc_file)}


@pytest.mark.parametrize("owned", [True, False])
def test_scheduled_scratch_scan_skips_protected_trees_and_explicit_measurement_still_works(world, monkeypatch, owned):
    entry = world.stale_dir(world.pad(session="active"))
    ctx = world.ctx(records=[world.record("active")]) if owned else world.ctx(now=world.t0 + 60)
    ctx.scheduled_scan = True
    with monkeypatch.context() as patch:
        patch.setattr(liveness, "walk_tree", lambda *a, **k: pytest.fail("walked protected scratch tree"))
        [v] = sr.scan(ctx)
    slug = liveness.SESSION_OWNED if owned else liveness.IDLE_FLOOR
    assert (v.path, v.action, reason_of(v), v.size) == (str(entry), KEEP, slug, 0)
    assert sr.snapshot_extra([v]) == {"kept_unmeasured": 1}
    ctx.dry_run = True
    [measured] = sr.scan(ctx)
    assert measured.size >= 3000 and sr.snapshot_extra([measured]) == {}


def test_a_nested_git_directory_keeps_the_entry(world):
    entry = world.stale_dir(world.scratch)
    (entry / ".git").mkdir()
    verdict = by_path(sr.scan(world.ctx(dry_run=True)))[str(entry)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.NESTED_GIT)


def test_a_symlink_entry_is_refused_and_never_followed(world):
    target = world.stale_dir(world.tmp / "elsewhere", name="real")
    (world.scratch / "link").symlink_to(target)
    verdict = by_path(sr.scan(world.ctx(dry_run=True)))[str(world.scratch / "link")]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.NOT_A_REGULAR_FILE)
    assert target.exists()


def test_a_scratchpad_of_a_live_session_is_kept_whole_whatever_its_age(world):
    pad = world.pad(session="sess-live")
    entry = world.stale_dir(pad)
    cc_entry = world.stale_dir(world.scratch, name="tmp.a")
    verdicts = by_path(sr.scan(world.ctx(dry_run=True, records=[world.record("sess-live", cwd=str(pad))])))
    assert (verdicts[str(entry)].action, reason_of(verdicts[str(entry)])) == (KEEP, liveness.SESSION_OWNED)
    assert verdicts[str(cc_entry)].action == REMOVE


def test_a_file_a_process_holds_is_kept(world, monkeypatch):
    held = world.file(world.scratch, "held.bin")
    sweep = liveness.HolderSweep()
    sweep.held["fd"] = [str(held)]
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: sweep)
    verdict = by_path(sr.scan(world.ctx(dry_run=True)))[str(held)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.HELD)


def test_an_incomplete_sweep_keeps_every_entry(world, monkeypatch):
    entry = world.file(world.scratch, "f.bin")
    sweep = liveness.HolderSweep(incomplete="/proc/9/fd: PermissionError")
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: sweep)
    verdict = by_path(sr.scan(world.ctx(dry_run=True)))[str(entry)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.HOLDER_SWEEP_INCOMPLETE)


def test_an_unreadable_mountinfo_keeps_the_entries(world, monkeypatch):
    entry = world.stale_dir(world.scratch)

    def unreadable(path=liveness.MOUNTINFO):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(liveness, "read_mount_points", unreadable)
    verdict = by_path(sr.scan(world.ctx(dry_run=True)))[str(entry)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.OS_ERROR)


# ── the retention parameter ─────────────────────────────────────────────────


def test_the_default_retention_is_fourteen_days_and_only_the_param_moves_it(world):
    world.opt_in()
    entry = world.stale_dir(world.scratch)
    assert by_path(sr.scan(world.ctx()))[str(entry)].action == REMOVE
    twenty_one = {sr.NAME: {sr.RETENTION_KEY: 21}}
    verdict = by_path(sr.scan(world.ctx(params=twenty_one)))[str(entry)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, liveness.IDLE_FLOOR)


@pytest.mark.parametrize("value", [0, -14, "x", True, 1.5])
def test_a_retention_that_is_not_an_integer_of_at_least_one_keeps_everything(world, value):
    world.opt_in()
    entry = world.stale_dir(world.scratch)
    verdict = by_path(sr.scan(world.ctx(params={sr.NAME: {sr.RETENTION_KEY: value}})))[str(entry)]
    assert verdict.action == KEEP
    assert reason_of(verdict) in (sr.RETENTION_UNSET, sr.RETENTION_BELOW_FLOOR)


def test_scratch_discovery_skips_files_links_and_foreign_devices(world):
    for name in ("z", "a"):
        (world.tmp / name).mkdir()
    (world.tmp / "file").write_text("data")
    (world.tmp / "link").symlink_to(world.tmp / "z")
    dev = world.tmp.stat().st_dev
    assert sr._subdirs(str(world.tmp), dev, sr.Budget(10)) == [str(world.tmp / x) for x in ("a", "z")]
    assert sr._subdirs(str(world.tmp), dev + 1, sr.Budget(10)) == []


def test_a_spent_budget_stops_the_walk_and_leaves_the_rest_for_the_next_run(world):
    world.stale_dir(world.scratch)
    world.pad()
    budget = sr.Budget(0)
    assert budget.spent() is True
    assert sr._scratchpads(budget) == []
    assert sr._entries(str(world.scratch), os.stat(world.scratch).st_dev, budget) == []


# ── the opt-in gate ─────────────────────────────────────────────────────────


def test_without_opt_in_a_live_pass_keeps_what_it_would_remove(world):
    entry = world.stale_dir(world.scratch)
    verdict = by_path(sr.scan(world.ctx()))[str(entry)]
    assert (verdict.action, reason_of(verdict)) == (KEEP, sr.OPT_IN_OFF)


def test_a_dry_run_still_shows_remove_without_opt_in(world):
    entry = world.stale_dir(world.scratch)
    assert by_path(sr.scan(world.ctx(dry_run=True)))[str(entry)].action == REMOVE


def test_remove_refuses_without_opt_in(world):
    entry = world.stale_dir(world.scratch)
    assert sr.OPT_IN_OFF in refusal(str(entry), world.ctx())


@pytest.mark.parametrize("content", [f"{sr.NAME} = false\n", f'{sr.NAME} = "true"\n', f"{sr.NAME} = 1\n",
                                     "other = true\n", "= broken ["])
def test_only_the_boolean_true_enables(world, content):
    path = world.home / "reaper" / "opt-in.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    entry = world.stale_dir(world.scratch)
    assert by_path(sr.scan(world.ctx()))[str(entry)].action == KEEP


# ── removal re-judges ──────────────────────────────────────────────────────


def test_remove_deletes_a_stale_directory_and_file_of_each_kind(world):
    world.opt_in()
    pad_entry = world.stale_dir(world.pad())
    cc_file = world.file(world.scratch, "f.bin")
    assert sr.remove(str(pad_entry), world.ctx()) is True
    assert sr.remove(str(cc_file), world.ctx()) is True
    assert not pad_entry.exists() and not cc_file.exists()


def test_remove_re_judges_the_entry_before_deleting(world, monkeypatch):
    world.opt_in()
    entry = world.stale_dir(world.scratch)
    cc_file = world.file(world.scratch, "f.bin")
    assert by_path(sr.scan(world.ctx()))[str(entry)].action == REMOVE
    # a symlink takes the directory's place between scan and remove
    target = world.stale_dir(world.tmp / "elsewhere", name="real")
    shutil.rmtree(entry)
    entry.symlink_to(target)
    assert liveness.NOT_A_REGULAR_FILE in refusal(str(entry), world.ctx())
    assert entry.is_symlink() and target.exists()
    # a fresh entry is under the idle floor again
    fresh = world.file(world.scratch, name="tmp.fresh")
    assert liveness.IDLE_FLOOR in refusal(str(fresh), world.ctx(now=world.t0))
    # the file is held between scan and remove
    sweep = liveness.HolderSweep()
    sweep.held["fd"] = [str(cc_file)]
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: sweep)
    assert liveness.HELD in refusal(str(cc_file), world.ctx())


def test_remove_refuses_a_path_that_is_not_a_candidate(world):
    world.opt_in()
    loose = world.file(world.tmp, name="loose.bin")
    deep = world.stale_dir(world.pad()) / "inner2"
    deep.mkdir()
    assert sr.NOT_A_CANDIDATE in refusal(str(loose), world.ctx())
    assert sr.NOT_A_CANDIDATE in refusal(str(deep), world.ctx())


def test_remove_refuses_a_broken_retention_param(world):
    world.opt_in()
    entry = world.stale_dir(world.scratch)
    assert sr.RETENTION_UNSET in refusal(str(entry), world.ctx(params={sr.NAME: {sr.RETENTION_KEY: "x"}}))


# ── the summary and the pressure paths ─────────────────────────────────────


def test_the_summary_counts_kinds_and_reasons(world):
    world.opt_in()
    world.stale_dir(world.scratch)
    world.file(world.pad(), "pad.bin")
    text = sr.summary(sr.scan(world.ctx(now=world.t0)))
    assert f"{sr.NAME} kind={sr.KIND_CC} removable=0" in text
    assert f"{sr.NAME} reason={liveness.IDLE_FLOOR} count=2" in text


def test_the_pressure_paths_are_the_two_roots(world, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(world.tmp / "deeper"))
    (world.tmp / "deeper").mkdir()
    assert sr.pressure_paths(world.ctx()) == [str(world.scratch), str(world.tmp / "deeper")]
