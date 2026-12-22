"""Tests for the `session-evidence-unfinished` reaper (scripts/reaper/builtin/session_evidence_unfinished.py).

Hermetic: the agent home (engine state dir, scopes dir, projects roots), the evidence store and
HOME are built under tmp_path and reached through CLAUDE_CONFIG_DIR, AGENTCTL_EVIDENCE_ROOT and
XDG_STATE_HOME. The /proc sweep is empty except where a test plants a holder. Time is ``ctx.now``;
mtimes are planted with ``os.utime``. One test per proof the rule protects a session with.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agentctl.state import SessionState  # noqa: E402
from agentctl.store import FileStateStore  # noqa: E402
from reaper import liveness  # noqa: E402
from reaper.builtin import core_session_state as css  # noqa: E402
from reaper.builtin import session_evidence_unfinished as seu  # noqa: E402
from reaper.contract import KEEP, REMOVE, ReapContext, RemovalRefused  # noqa: E402

DAY = 86400.0


def outcome(verdict) -> str:
    if verdict.action == REMOVE:
        return "remove"
    return dict(tag.split("=", 1) for tag in verdict.tags if "=" in tag)["reason"]


class World:
    def __init__(self, root: Path):
        self.root = root
        self.home = root / "home"
        self.state_dir = self.home / "agentctl" / "state"
        self.scopes_dir = self.home / "agentctl" / "scopes"
        self.evidence = root / "evidence"
        self.reviews = root / "xdg" / "agent-reviews"
        self.projects = self.home / "projects" / "proj"
        for path in (self.state_dir, self.scopes_dir, self.evidence, self.reviews, self.projects):
            path.mkdir(parents=True)
        self.store = FileStateStore(self.state_dir)
        self.opt_in()

    def opt_in(self, enabled: bool = True, retention: "int | None" = 90, keep: "tuple[str, ...] | None" = ()) -> None:
        path = self.home / "reaper" / "opt-in.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = f"{seu.NAME} = {'true' if enabled else 'false'}\n"
        if keep is not None:
            text += f"keep_sessions = {list(keep)!r}\n".replace("'", '"')
        if retention is not None:
            text += f"[params.{seu.NAME}]\n{seu.RETENTION_KEY} = {retention}\n"
        path.write_text(text, encoding="utf-8")

    def session(self, sid: str, *, node: str = "EXECUTING", parent: "str | None" = None, runs=()) -> str:
        state = SessionState(session_id=sid, task_id=f"task-{sid}")
        state.node = node
        state.resolution.passed = node == "RESOLVED"
        state.approval.passed = node == "EXECUTING"
        if parent is not None:
            state.parent_link = {"parent_session": parent}
        state.effort_child_runs = [dict(run) for run in runs]
        self.store.save(state)
        return sid

    def dir(self, base: Path, name: str, payload: int = 3000) -> Path:
        path = base / name
        (path / "inner").mkdir(parents=True)
        (path / "inner" / "blob").write_bytes(b"x" * payload)
        return path

    def entry(self, sid: str, **kw) -> str:
        self.session(sid, **kw)
        self.dir(self.evidence, sid)
        return sid

    def transcript(self, sid: str, at: float) -> Path:
        path = self.projects / f"{sid}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (at, at))
        return path

    def ctx(self, *, days: float = 95.0, retention: "int | None" = 90, dry_run: bool = False, **kw) -> ReapContext:
        params = {seu.NAME: {seu.RETENTION_KEY: retention}} if retention is not None else {}
        return ReapContext(
            now=time.time() + days * DAY, dry_run=dry_run, project_dir=self.root / "project",
            deadletter_dir=self.root / "deadletter", params=params, **kw,
        )

    def judged(self, ctx: "ReapContext | None" = None) -> "dict[str, str]":
        return {Path(v.path).name: outcome(v) for v in seu.scan(ctx or self.ctx())}


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    built = World(tmp_path.resolve())
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(built.home))
    monkeypatch.setenv("HOME", str(built.root / "userhome"))
    monkeypatch.setenv("AGENTCTL_EVIDENCE_ROOT", str(built.evidence))
    monkeypatch.setenv("XDG_STATE_HOME", str(built.root / "xdg"))
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())
    return built


def hold(monkeypatch, path: Path) -> None:
    monkeypatch.setattr(
        liveness, "sweep_holders",
        lambda *a, **k: liveness.HolderSweep(held={"cwd": [str(path)], "exe": [], "fd": [], "maps": []}),
    )


# ── one test per proof that protects a session ─────────────────────────────


def test_planted_session_in_the_keep_list_is_kept_whatever_its_age(world):
    sid = world.entry("sid-kept")
    world.opt_in(keep=(sid,))
    assert world.judged() == {sid: seu.KEEP_LISTED}


def test_an_unreadable_keep_list_keeps_every_session(world):
    sid = world.entry("sid-kept")
    world.opt_in(enabled=False, keep=None)
    (world.home / "reaper" / "opt-in.toml").write_bytes(b"keep_sessions = [not]\n\x00")
    assert world.judged() == {sid: seu.KEEP_LIST_UNREADABLE}


def test_a_non_id_keep_list_keeps_every_session(world):
    sid = world.entry("sid-kept")
    world.opt_in(keep=("sid.kept",))
    assert world.judged() == {sid: seu.KEEP_LIST_UNREADABLE}


def test_a_resolved_session_entry_is_kept_and_left_to_core_session_state(world):
    sid = world.entry("sid-resolved", node="RESOLVED")
    assert world.judged() == {sid: seu.RESOLVED_SESSION}


def test_a_session_with_no_record_is_kept_whatever_the_entry_files_say(world):
    sid = "sid-ghost"
    world.dir(world.evidence, sid)
    assert world.judged() == {sid: seu.NO_RECORD}


def test_recent_activity_is_kept(world):
    ctx = world.ctx()
    sid = world.entry("sid-active")
    world.transcript(sid, ctx.now - 1 * DAY)
    assert world.judged(ctx) == {sid: seu.RECENT_ACTIVITY}


def test_the_entrys_own_newest_file_time_is_part_of_the_activity(world):
    ctx = world.ctx()
    sid = world.entry("sid-tree")
    os.utime(world.evidence / sid / "inner" / "blob", (ctx.now - 1 * DAY, ctx.now - 1 * DAY))
    assert world.judged(ctx) == {sid: liveness.IDLE_FLOOR}


def test_an_unreadable_record_is_kept_with_its_own_reason(world):
    sid = world.entry("sid-unreadable")
    (world.state_dir / f"{sid}.json").write_text("{not json", encoding="utf-8")
    assert world.judged() == {sid: seu.UNREADABLE_RECORD}


def test_remove_judges_again_and_refuses_on_a_change(monkeypatch, world):
    sid = world.entry("sid-returned")
    ctx = world.ctx()
    assert world.judged(ctx) == {sid: "remove"}
    hold(monkeypatch, world.evidence / sid)
    with pytest.raises(RemovalRefused) as refused:
        seu.remove(str(world.evidence / sid), ctx)
    assert seu.NAME not in str(refused.value)


def test_a_held_entry_is_kept(monkeypatch, world):
    sid = world.entry("sid-held")
    entry = world.evidence / sid
    hold(monkeypatch, entry)
    assert world.judged() == {sid: liveness.HELD}


def test_a_retention_below_the_floor_keeps_and_the_floor_itself_is_accepted(world):
    sid = world.entry("sid-floor")
    assert world.judged(world.ctx(retention=2)) == {sid: seu.RETENTION_BELOW_FLOOR}
    assert world.judged(world.ctx(retention="3")) == {sid: "remove"}


def test_opt_in_off_removes_nothing_and_a_dry_run_still_shows_the_remove(world):
    sid = world.entry("sid-off")
    world.opt_in(enabled=False)
    assert world.judged(world.ctx(dry_run=False)) == {sid: seu.OPT_IN_OFF}
    assert world.judged(world.ctx(dry_run=True)) == {sid: "remove"}


def test_the_removal_reason_begins_with_the_rules_name(world):
    sid = world.entry("sid-named")
    world.opt_in(enabled=False)
    [verdict] = [v for v in seu.scan(world.ctx(dry_run=True)) if Path(v.path).name == sid]
    assert verdict.action == REMOVE and verdict.reason.startswith(seu.NAME)
    keep_verdicts = [v for v in seu.scan(world.ctx(retention=None)) if v.action == KEEP]
    assert keep_verdicts and all(v.reason.startswith(seu.NAME) for v in keep_verdicts)


def test_the_review_store_is_never_a_candidate(world):
    sid = world.entry("sid-removable")
    world.dir(world.reviews, "aged-session")
    assert world.judged() == {sid: "remove"}
    assert not any(Path(v.path).parent.name == css.REVIEWS_DIR for v in seu.scan(world.ctx()))


def test_an_unfinished_entry_past_the_retention_is_removed(world):
    sid = world.entry("sid-done")
    path = world.evidence / sid
    ctx = world.ctx()
    assert world.judged(ctx) == {sid: "remove"}
    assert seu.remove(str(path), ctx) is True
    assert not path.exists()
    assert (world.store.load(sid) or SessionState(session_id="x", task_id="t")).node is not None