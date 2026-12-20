"""Coverage for the working directory of every plan reviewer (order engine-five-gaps, R3).

`scripts/plan-review-topological.py` passes `--workdir` to every reviewer it starts. The
directory is the project directory of the reviewed session when the engine knows it, it
exists and the spawner lets a specialist start there; otherwise the driver's own working
directory, which the spawner's rule decides too. When neither directory is accepted the
driver refuses before its first reviewer. The transcript of the reviewed session is
located by session id, never as the newest file of a directory.

Every test builds its session, its state, its bindings and its transcripts in temporary
stores and names no living session, and none starts a specialist: the spawner is replaced
by a function that records its arguments. The spawner's own rule is asked for real, with
the inputs the spawner's own run has: the working directory and the conversation that
`CLAUDE_CODE_SESSION_ID` names, never the reviewed session, which the arguments the driver
hands the spawner do not name. Only the places the rule reads (the engine store, the
transcripts under the login home, the scratch roots) are moved into the temporary tree.

The driver is hyphenated, so it is loaded by path inside a fixture, never at module scope.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_order_phase import _draft
from test_plan_review_topological import (
    FakeEngine, _load, canonical_stdout, flag, review_original, summary_line,
)
from test_spawn_project_settings import SESSION as SID
from test_spawn_project_settings import _checkout, _session_at_venue

from agentctl import exempt_paths
from agentctl.store import FileStateStore

SCRIPTS = Path(__file__).resolve().parent.parent
DRIVER = "driving-conversation"
OTHER = "other-conversation"
CHILD = "child-session"
LAUNCHER = "launching-conversation"
REFUSAL = "no working directory for a reviewer"
#: The spawner's reason for a directory that is no delivery venue of any session; its run
#: never names the session of a venue, so this is the reason it hands its rule.
NO_VENUE = "no --session names the engine session"
PROJECT_STATES = ("unknown", "gone", "unparsable", "refused")
PLAN_KINDS = ("plan", "draft")


def _dir_name(directory) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(directory))


def _transcript(world, session, directory, *, seconds=0, folder=None) -> Path:
    """A transcript whose conversation started in `directory`, lying in the project
    directory named after `folder` (by default `directory`)."""
    name = _dir_name(directory if folder is None else folder)
    path = world.home / ".claude-agent" / "projects" / name / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "user", "cwd": str(directory)}) + "\n", encoding="utf-8")
    stamp = world.stamp + seconds
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A temporary machine: the engine store, the transcripts under the login home and the
    scratch roots lie under `tmp_path`, and every spawner module the driver loads reads
    its transcripts from there."""
    world = SimpleNamespace(tmp=tmp_path, monkeypatch=monkeypatch, stamp=dt.datetime.now().timestamp())
    world.drv = _load("plan_review_topological_workdir", "plan-review-topological.py")
    world.home = tmp_path / "home"
    (world.home / ".claude-agent" / "projects").mkdir(parents=True)
    world.venue = _checkout(tmp_path / "venue")
    world.project = tmp_path / "project-of-the-session"
    world.project.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(world.home / ".claude-agent"))
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(world.home / ".claude-agent"))
    monkeypatch.setenv("AGENTCTL_TOPO_UNITS_DIR", str(tmp_path / "topo"))
    monkeypatch.setattr("agentctl.store.DEFAULT_ROOT", tmp_path / "state")
    monkeypatch.setattr(exempt_paths, "builtin_scratch_roots", lambda: [])
    load = world.drv._spawner_module

    def spawner_at_home():
        module = load()
        module._login_home = lambda: str(world.home)
        return module

    monkeypatch.setattr(world.drv, "_spawner_module", spawner_at_home)
    _session_at_venue(FileStateStore(), world.venue)
    _launching(world, world.project)
    return world


def _launching(world, directory: Path) -> None:
    """The conversation that starts the driver runs in `directory`. The spawner's rule
    asks whether a directory is the project directory of that conversation."""
    session = f"{LAUNCHER}-{_dir_name(directory)}"
    _transcript(world, session, directory)
    world.monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)


def session_without_usable_project(world, state: str) -> "Path | None":
    """Leave `SID` with its project directory in the given state and return the directory
    the engine names for it, if any."""
    if state == "unknown":
        return None
    if state == "unparsable":
        _transcript(world, SID, world.project).write_text("not a transcript entry\n", encoding="utf-8")
        return None
    _transcript(world, SID, world.project)
    if state == "gone":
        shutil.rmtree(world.project)
        return world.project
    later = world.tmp / "project-of-a-later-conversation"
    later.mkdir()
    _transcript(world, DRIVER, later, seconds=100)
    from lib import engine_session_binding

    engine_session_binding.record_drive(DRIVER, SID, dt.datetime.now())
    return later


class DraftEngine(FakeEngine):
    """The scripted engine, answering also the record of an order draft's review."""

    def run(self, argv, env, script=None):
        if argv[0] == "plan-review" and flag(argv, "--scope") == "order":
            self.calls.append((list(argv), dict(env)))
            return {"ok": True, "data": {}}
        return super().run(argv, env, script)


def run(world, capsys, *, cwd: Path, plan: str = "plan", own: "str | None" = None,
        dry_run: bool = False):
    """Run the driver from `cwd` on a staged plan or an order draft, for `SID` or, under
    `--own`, for session `own`. The engine and the spawner are replaced: the spawner
    records its arguments and answers a passing review."""
    target = world.tmp / "plan.toml"
    if plan == "draft":
        _draft(world.tmp, name="plan.toml")
    else:
        target.write_text("plan bytes\n", encoding="utf-8")
    engine = DraftEngine([["a"] if plan == "plan" else ["unit:base"]])
    spawns: list[list[str]] = []
    sha = hashlib.sha256(target.read_bytes()).hexdigest()

    def spawn(argv):
        spawns.append(list(argv))
        return 0, canonical_stdout(review_original("pass", sha)), summary_line() + "\n"

    world.monkeypatch.setattr(world.drv, "spawn_pair", spawn)
    world.monkeypatch.setattr(world.drv, "run_agentctl", engine.run)
    world.monkeypatch.setattr(world.drv, "COST_LOG", world.tmp / "costs.jsonl")
    world.monkeypatch.chdir(cwd)
    argv = ["--plan", str(target)]
    if own is None:
        argv = ["--session", SID, *argv]
    else:
        world.monkeypatch.setenv(world.drv.OWN_SESSION_ENV, own)
        argv = ["--own", *argv]
    argv += ["--dry-run"] if dry_run else []
    rc = world.drv.main(argv)
    captured = capsys.readouterr()
    return SimpleNamespace(rc=rc, out=captured.out, err=captured.err, spawns=spawns, engine=engine)


def reviewer_dirs(result, cwd: Path) -> list[str]:
    """The directory each reviewer would run in: the one the spawner's arguments name,
    else the driver's own."""
    return [flag(argv, "--workdir") if "--workdir" in argv else str(cwd) for argv in result.spawns]


@pytest.mark.parametrize("plan", PLAN_KINDS)
def test_a_reviewer_starts_in_the_project_directory_of_the_reviewed_session(world, capsys, plan):
    _transcript(world, SID, world.project)
    result = run(world, capsys, cwd=world.venue, plan=plan)
    assert result.rc == 0
    assert reviewer_dirs(result, world.venue) == [str(world.project)]


def test_a_session_reviews_its_own_plan_from_its_own_project_directory(world, capsys):
    _transcript(world, CHILD, world.project)
    result = run(world, capsys, cwd=world.venue, own=CHILD)
    assert result.rc == 0
    assert reviewer_dirs(result, world.venue) == [str(world.project)]


@pytest.mark.parametrize("state", PROJECT_STATES)
def test_a_reviewer_of_a_session_without_a_usable_project_directory_runs_in_the_drivers_directory(
        world, capsys, state):
    """Passes before and after the change: a review started inside a project for a session
    whose project directory is unknown, gone, refused or named by no readable line of its
    transcript keeps starting its reviewers in the driver's own directory, which is the
    project of the conversation that started the driver."""
    session_without_usable_project(world, state)
    launching = _checkout(world.tmp / "project-of-the-launching-conversation")
    _launching(world, launching)
    result = run(world, capsys, cwd=launching)
    assert result.rc == 0
    assert reviewer_dirs(result, launching) == [str(launching)]


def test_a_review_started_inside_the_project_directory_of_the_session_keeps_its_reviewers_there(
        world, capsys):
    """Passes before and after the change."""
    _transcript(world, SID, world.project)
    _launching(world, world.project)
    result = run(world, capsys, cwd=world.project)
    assert result.rc == 0
    assert reviewer_dirs(result, world.project) == [str(world.project)]


def test_without_a_launching_conversation_no_directory_is_its_project(world, capsys, monkeypatch):
    """`CLAUDE_CODE_SESSION_ID` unset: the project directory of the reviewed session exists
    and is known, and still no directory counts as the project of the launching
    conversation, so the driver refuses and says that the conversation is not named."""
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    _transcript(world, SID, world.project)

    result = run(world, capsys, cwd=world.project)

    assert (result.rc, result.spawns) == (2, [])
    assert str(world.project) in result.err and "CLAUDE_CODE_SESSION_ID is unset" in result.err


@pytest.mark.parametrize("plan", PLAN_KINDS)
@pytest.mark.parametrize("state", PROJECT_STATES)
def test_the_driver_refuses_before_its_first_reviewer_when_no_directory_is_available(
        world, capsys, state, plan):
    named = session_without_usable_project(world, state)
    plain = world.tmp / "not-a-project"
    plain.mkdir()
    result = run(world, capsys, cwd=plain, plan=plan)
    assert result.rc == 2
    assert result.spawns == []
    assert result.engine.calls == []
    assert REFUSAL in result.err
    assert SID in result.err
    assert str(plain) in result.err
    if named is None:
        assert "project directory" in result.err and "unknown" in result.err
    elif state == "gone":
        assert str(named) in result.err and "does not exist" in result.err
    else:
        assert str(named) in result.err and NO_VENUE in result.err
    assert str(plain) in result.err and result.err.count(NO_VENUE) >= 1


def test_the_directory_comes_from_the_transcript_of_the_session_not_the_newest_of_its_directory(
        world, capsys):
    """A newer transcript of another session lies in the project directory of `SID`."""
    _transcript(world, SID, world.project)
    later_project = world.tmp / "project-of-another-session"
    later_project.mkdir()
    _transcript(world, OTHER, later_project, seconds=100, folder=world.project)
    result = run(world, capsys, cwd=world.venue)
    assert result.rc == 0
    assert reviewer_dirs(result, world.venue) == [str(world.project)]


def test_a_directory_the_spawner_would_load_with_the_users_settings_only_is_not_given(
        world, capsys):
    """The project directory of the reviewed session is not the project directory of the
    conversation that starts the driver: there the spawner would load the user's settings
    only, so the driver offers no other directory and refuses."""
    _transcript(world, SID, world.project)
    _launching(world, world.venue)
    plain = world.tmp / "not-a-project"
    plain.mkdir()
    result = run(world, capsys, cwd=plain)
    assert (result.rc, result.spawns) == (2, [])
    assert str(world.project) in result.err and NO_VENUE in result.err


def test_a_directory_refused_as_both_candidates_is_named_once(world, capsys):
    """The project directory of the reviewed session is the driver's own directory and the
    spawner refuses it: the refusal names it once."""
    _transcript(world, SID, world.project)
    _launching(world, world.venue)
    result = run(world, capsys, cwd=world.project)
    assert (result.rc, result.spawns) == (2, [])
    assert result.err.count(str(world.project)) == 1


@pytest.mark.parametrize("state", PROJECT_STATES)
def test_a_dry_run_is_never_refused_for_want_of_a_directory(world, capsys, state):
    session_without_usable_project(world, state)
    plain = world.tmp / "not-a-project"
    plain.mkdir()
    result = run(world, capsys, cwd=plain, dry_run=True)
    assert result.rc == 0
    assert [line for line in (result.out + result.err).splitlines() if line.startswith("error:")] == []


def test_a_dry_run_names_the_working_directory_of_every_reviewer(world, capsys):
    _transcript(world, SID, world.project)
    result = run(world, capsys, cwd=world.venue, dry_run=True)
    assert result.rc == 0
    spawns = [shlex.split(line) for line in result.out.splitlines() if "  spawn: " in line]
    assert spawns
    assert [flag(spawn, "--workdir") for spawn in spawns] == [str(world.project)] * len(spawns)


def test_the_manual_names_the_working_directory_the_reviewers_receive():
    text = (SCRIPTS / "agentctl" / "README.md").read_text(encoding="utf-8")
    paragraph = next(line for line in text.splitlines() if line.startswith("**The driver.**"))
    assert "--workdir" in paragraph
    assert REFUSAL in paragraph
    assert "working directory" in paragraph
