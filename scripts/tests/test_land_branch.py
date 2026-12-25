"""Tests for land-branch.py — the guarded, ref-only branch-landing primitive.

Exercises both the pure landability logic (assess()) and the CLI end to end
against throwaway local repos (a bare "origin" + a clone), the same fixture
shape used by test_sync_instructions_repo.py and test-land-on-main.sh. No
real network: "origin" is a bare repo on local disk.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_process  # noqa: E402

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS_DIR / "land-branch.py"

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _load():
    spec = importlib.util.spec_from_file_location("land_branch", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclass() needs the module registered
    spec.loader.exec_module(mod)
    return mod


land_branch = _load()


def git(*args, cwd, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env={**os.environ, **GIT_ENV},
        check=check,
        capture_output=True,
        text=True,
    )


def run_cli(*args, cwd, env=None):
    netns_process.require()
    return netns_process.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        env={**os.environ, **GIT_ENV, **(env or {})},
        capture_output=True,
        text=True,
    )


@pytest.fixture(autouse=True)
def _records_of_the_tool_in_the_test_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def snapshot(repo: Path) -> str:
    return "branch={} head={} status={}".format(
        git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo).stdout.strip(),
        git("rev-parse", "HEAD", cwd=repo).stdout.strip(),
        git("status", "--porcelain", cwd=repo).stdout.strip(),
    )


def make_bare_and_clone(tmp_path: Path):
    """Bare 'origin' repo seeded with one commit on main, plus a clone of it."""
    origin = tmp_path / "origin.git"
    git("init", "--quiet", "--bare", "-b", "main", str(origin), cwd=tmp_path)

    seed = tmp_path / "seed"
    git("clone", "--quiet", str(origin), str(seed), cwd=tmp_path)
    (seed / "README.md").write_text("seed\n")
    git("add", "README.md", cwd=seed)
    git("commit", "--quiet", "-m", "seed: initial content", cwd=seed)
    git("push", "--quiet", "origin", "main", cwd=seed)

    clone = tmp_path / "clone"
    git("clone", "--quiet", str(origin), str(clone), cwd=tmp_path)
    return origin, clone


def make_feature_branch(clone: Path, name: str = "feature") -> str:
    """Branches off main and adds one commit; returns the branch's tip sha."""
    git("checkout", "--quiet", "-b", name, cwd=clone)
    (clone / "feature.txt").write_text(f"{name} work\n")
    git("add", "feature.txt", cwd=clone)
    git("commit", "--quiet", "-m", f"{name}: work", cwd=clone)
    return git("rev-parse", "HEAD", cwd=clone).stdout.strip()


def diverge_main(clone: Path) -> None:
    """Adds a commit on main (in the clone) unrelated to the feature branch,
    so main is no longer an ancestor of the feature branch tip."""
    cur = git("rev-parse", "--abbrev-ref", "HEAD", cwd=clone).stdout.strip()
    git("checkout", "--quiet", "main", cwd=clone)
    (clone / "main-only.txt").write_text("main-only work\n")
    git("add", "main-only.txt", cwd=clone)
    git("commit", "--quiet", "-m", "main: diverged work", cwd=clone)
    git("checkout", "--quiet", cur, cwd=clone)


# ── assess() — pure landability logic ─────────────────────────────────────

def test_assess_clean_ff_is_landable(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)

    a = land_branch.assess(clone, "feature", "main", "origin")

    assert a.ok, a.reason
    assert a.branch_sha == sha
    # Deletion (remote branch, worktree, local branch) is part of landing, so
    # the default command list carries the cleanup steps after the ff.
    assert a.commands() == [
        "git push origin feature:main",
        "git push origin --delete feature",
        f"git branch -f main {sha}",
        "git worktree remove <worktree-on-feature>",
        "git branch -D feature",
    ]


def test_assess_remote_only_omits_local_trunk_ff(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)

    a = land_branch.assess(clone, "feature", "main", "origin", remote_only=True)

    assert a.ok, a.reason
    # --remote-only drops ONLY the `git branch -f <trunk>` step; deletion stays.
    assert a.commands() == [
        "git push origin feature:main",
        "git push origin --delete feature",
        "git worktree remove <worktree-on-feature>",
        "git branch -D feature",
    ]


def test_assess_keep_branch_omits_all_deletion(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)

    a = land_branch.assess(clone, "feature", "main", "origin", keep_branch=True)

    assert a.ok, a.reason
    # --keep-branch skips every deletion (remote branch, worktree, local branch).
    assert a.commands() == [
        "git push origin feature:main",
        f"git branch -f main {sha}",
    ]


def test_assess_non_ff_refuses(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    diverge_main(clone)

    a = land_branch.assess(clone, "feature", "main", "origin")

    assert not a.ok
    assert "non-fast-forward" in a.reason
    assert a.commands() == []


def test_assess_branch_equals_trunk_refuses(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)

    a = land_branch.assess(clone, "main", "main", "origin")

    assert not a.ok
    assert "equals trunk" in a.reason


def test_assess_detached_head_refuses(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    git("checkout", "--quiet", "--detach", "HEAD", cwd=clone)

    a = land_branch.assess(clone, None, "main", "origin")

    assert not a.ok
    assert "detached" in a.reason


def test_assess_already_up_to_date_refuses(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    git("branch", "--quiet", "feature", "main", cwd=clone)

    a = land_branch.assess(clone, "feature", "main", "origin")

    assert not a.ok
    assert "nothing to land" in a.reason


# ── CLI: --check (zero side effects) ──────────────────────────────────────

def test_check_reports_landable_and_commands(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    before = snapshot(clone)

    result = run_cli("--check", "--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert "LANDABLE" in result.stdout
    assert f"git branch -f main {sha}" in result.stdout
    assert snapshot(clone) == before


def test_check_reports_not_landable_on_non_ff(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    diverge_main(clone)
    before = snapshot(clone)

    result = run_cli("--check", "--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 2
    assert "NOT-LANDABLE" in result.stdout
    assert "non-fast-forward" in result.stdout
    assert snapshot(clone) == before


def test_check_detached_head_not_landable(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    git("checkout", "--quiet", "--detach", "HEAD", cwd=clone)
    before = snapshot(clone)

    result = run_cli("--check", "--trunk", "main", cwd=clone)

    assert result.returncode == 2
    assert "detached" in result.stdout
    assert snapshot(clone) == before


# ── CLI: land mode ─────────────────────────────────────────────────────────

def test_land_advances_trunk_and_cleans_up(tmp_path):
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    before = snapshot(clone)

    result = run_cli("--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr

    # Remote trunk advanced to the branch tip.
    assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == sha
    # Remote branch is gone.
    remote_branches = git("branch", "-a", cwd=origin).stdout
    assert "feature" not in remote_branches
    # Local trunk fast-forwarded.
    assert git("rev-parse", "main", cwd=clone).stdout.strip() == sha

    # Caller's checked-out branch, HEAD, and working tree are untouched
    # except for the local trunk ref, which is not what's checked out here.
    after = snapshot(clone)
    assert after == before


def test_land_refuses_non_ff_without_side_effects(tmp_path):
    origin, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    diverge_main(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    origin_main_before = git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip()
    before = snapshot(clone)

    result = run_cli("--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 2
    assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == origin_main_before
    remote_branches = git("branch", "-a", cwd=origin).stdout
    assert "feature" in remote_branches
    assert snapshot(clone) == before


def test_land_refuses_branch_equals_trunk(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)

    result = run_cli("--branch", "main", "--trunk", "main", cwd=clone)

    assert result.returncode == 2
    assert "NOT-LANDABLE" in result.stderr


def test_land_never_checks_out_or_resets(tmp_path):
    """Landing from the feature branch itself must not switch HEAD or touch
    the working tree — only refs move."""
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    (clone / "untracked.txt").write_text("scratch\n")

    result = run_cli("--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=clone).stdout.strip() == "feature"
    assert git("rev-parse", "HEAD", cwd=clone).stdout.strip() == sha
    assert (clone / "untracked.txt").exists()


# ── CLI: cleanup-by-default (delete the landed branch) ─────────────────────

def test_check_remote_only_omits_local_trunk_ff(tmp_path):
    _, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    before = snapshot(clone)

    result = run_cli("--check", "--remote-only", "--branch", "feature",
                     "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert "LANDABLE" in result.stdout
    assert "git branch -f main" not in result.stdout
    assert "git branch -D feature" in result.stdout
    assert snapshot(clone) == before


def test_land_deletes_local_branch_when_not_checked_out(tmp_path):
    """When the landed branch is not checked out anywhere, cleanup deletes the
    local ref (and the remote branch). --remote-only keeps local trunk (main)
    checked out here without a refused `git branch -f main`."""
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    git("checkout", "--quiet", "main", cwd=clone)

    result = run_cli("--remote-only", "--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    # Local branch deleted.
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone, check=False).returncode != 0
    # Remote branch gone; remote trunk advanced.
    assert "feature" not in git("branch", "-a", cwd=origin).stdout
    assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == sha


def test_land_removes_clean_linked_worktree_then_deletes_branch(tmp_path):
    """A clean linked worktree checked out on the landed branch is removed
    (non-force), after which the local branch is deleted."""
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    git("checkout", "--quiet", "main", cwd=clone)
    wt = tmp_path / "linked-wt"
    git("worktree", "add", str(wt), "feature", cwd=clone)
    assert wt.exists()

    result = run_cli("--remote-only", "--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert not wt.exists()
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone, check=False).returncode != 0


def test_land_keep_branch_skips_all_deletion(tmp_path):
    """--keep-branch lands the tip but leaves the remote branch and local
    branch intact."""
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    git("checkout", "--quiet", "main", cwd=clone)

    result = run_cli("--remote-only", "--keep-branch", "--branch", "feature",
                     "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    # Local + remote branch survive; trunk still advanced.
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone).stdout.strip() == sha
    assert "feature" in git("branch", "-a", cwd=origin).stdout
    assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == sha


def test_land_skips_local_delete_when_branch_checked_out_here(tmp_path):
    """Landing from the checked-out feature branch (main-worktree case): the
    local branch is NOT deleted (git would refuse a checked-out branch); the
    landing succeeds (exit 0) with a warning, leaving the ref for the
    resolution-reminder probe to flag."""
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)

    result = run_cli("--branch", "feature", "--trunk", "main", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert "checked out in this repo" in result.stderr
    # Feature is still checked out and its ref survives.
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=clone).stdout.strip() == "feature"
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone).stdout.strip() == sha
    # But the remote branch was still deleted and local trunk advanced.
    assert "feature" not in git("branch", "-a", cwd=origin).stdout
    assert git("rev-parse", "main", cwd=clone).stdout.strip() == sha


# ── CLI: recording the landing on the engine session ───────────────────────

def _seed_landed_session(home: Path, sid: str, repo_root: Path) -> None:
    from agentctl.state import (
        Actor, CheckKind, Criterion, CriterionType, FinalCheck, LandedSpec, Means, Outcome,
        SessionState, Stage, StageStatus, Subject,
    )
    from agentctl.store import FileStateStore
    stage = Stage(
        index=1, title="s1", subject=Subject(material="m", result="img"),
        means=Means(means="Edit", method="do"), actor=Actor(executor="in_thread"),
        criterion=Criterion(criterion_type=CriterionType.MEASURABLE.value, done_criterion="c",
                            verify_command="true", verify_venue="delivery"),
        outcome=Outcome(status=StageStatus.PASSED.value),
    )
    final_check = [FinalCheck(command="", kind=CheckKind.LANDED.value,
                              landed=LandedSpec(target="main", delivered_stage=1))]
    FileStateStore(home / "agentctl" / "state").save(SessionState(
        session_id=sid, task_id="t", stages=[stage], repo_root=str(repo_root),
        final_check=final_check))


def _isolated_home(tmp_path: Path) -> dict:
    home = tmp_path / "home"
    home.mkdir(parents=True)
    return {"CLAUDE_CONFIG_DIR": str(home), "CLAUDE_AGENT_HOME": str(home)}


def test_land_session_and_stage_go_together(tmp_path):
    origin, clone = make_bare_and_clone(tmp_path)
    make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    before = git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip()

    for extra in (["--session", "s"], ["--stage", "1"]):
        result = run_cli("--branch", "feature", "--trunk", "main", *extra, cwd=clone,
                         env=_isolated_home(tmp_path / extra[0].strip("-")))
        assert result.returncode == 2
        assert "--session and --stage go together" in result.stderr
        assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == before


def test_a_stage_whose_engine_refuses_the_record_gets_the_command_with_the_record_and_keeps_the_branch(tmp_path):
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    base = git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip()
    engine = tmp_path / "refusing-engine.py"
    engine.write_text("import sys\nsys.exit(1)\n")

    result = run_cli("--branch", "feature", "--trunk", "main",
                     "--session", "land-sid", "--stage", "1", cwd=clone,
                     env={**_isolated_home(tmp_path), "LAND_BRANCH_ENGINE_CLI": str(engine)})

    assert result.returncode == 0, result.stderr
    printed = next(line for line in result.stderr.splitlines() if "record-landing" in line)
    command = shlex.split(printed[:printed.rindex("):")])
    record = Path(command[command.index("--landing-record") + 1])
    assert command[command.index("record-landing"):] == [
        "record-landing", "--session", "land-sid", "--stage", "1",
        "--head", sha, "--base", base, "--landing-record", str(record)]
    assert json.loads(record.read_text(encoding="utf-8").splitlines()[-1])["kind"] == "end"
    assert "feature" in git("branch", "-a", cwd=origin).stdout
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone).stdout.strip() == sha


def test_the_manual_command_falls_back_to_this_cli_outside_the_reported_toplevel(monkeypatch, tmp_path):
    reported = subprocess.CompletedProcess([], 0, stdout=f"{tmp_path / 'elsewhere'}\n{tmp_path / '.git'}\n")
    monkeypatch.setattr(land_branch, "_git", lambda args, cwd: reported)
    assert land_branch._canonical_agentctl_cli() == land_branch.AGENTCTL_CLI


def test_a_record_the_engine_does_not_take_keeps_the_branch_and_ends_on_the_attempt_code(tmp_path):
    origin, clone = make_bare_and_clone(tmp_path)
    sha = make_feature_branch(clone)
    git("push", "--quiet", "-u", "origin", "feature", cwd=clone)

    result = run_cli("--branch", "feature", "--trunk", "main",
                     "--session", "no-such-session", "--stage", "1", cwd=clone,
                     env=_isolated_home(tmp_path))

    assert result.returncode == 0, result.stderr
    assert git("rev-parse", "refs/heads/main", cwd=origin).stdout.strip() == sha
    assert "the engine did not take the landing record of stage 1 in session no-such-session" in result.stderr
    assert "record-landing --session no-such-session --stage 1" in result.stderr
    assert git("rev-parse", "--verify", "--quiet", "feature", cwd=clone).stdout.strip() == sha
    assert "feature" in git("branch", "-a", cwd=origin).stdout
