"""Tests for the `git-worktrees` reaper (scripts/reaper/builtin/git_worktrees.py).

Hermetic: every scenario runs against throw-away git repositories under tmp_path (a bare
origin, a main checkout, linked worktrees), with the git config, identity, TMPDIR, the
agent home and the reaper's own repository redirected there. Nothing touches the real
repository, the real scope registry or ~/.claude-agent.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import config_root  # noqa: E402
from reaper import liveness  # noqa: E402
from reaper.builtin import git_worktrees as gw  # noqa: E402
from reaper.contract import (  # noqa: E402
    KEEP, REMOVE, ReapContext, RemovalRefused, path_owned,
)
from session_scope.registry import ScopeRecord  # noqa: E402

HOUR = 3600.0


class Repo:
    def __init__(self, root: Path):
        self.root = root
        self.origin = root / "origin.git"
        self.main = root / "main-checkout"
        self.worktrees = root / "wts"
        self.worktrees.mkdir()
        self.git(root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(root, "init", "-q", "-b", "main", str(self.main))
        self.git(self.main, "remote", "add", "origin", str(self.origin))
        self.commit(self.main, "base.txt", "base\n", "base")
        self.git(self.main, "push", "-q", "origin", "main")

    def git(self, cwd: Path, *args: str) -> str:
        out = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True,
        )
        return out.stdout

    def commit(self, cwd: Path, name: str, content: str, message: str) -> str:
        (Path(cwd) / name).write_text(content, encoding="utf-8")
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", message)
        return self.git(cwd, "rev-parse", "HEAD").strip()

    def add_worktree(self, name: str, branch: "str | None" = None, base: str = "main") -> Path:
        path = self.worktrees / name
        if branch:
            self.git(self.main, "worktree", "add", "-q", "-b", branch, str(path), base)
        else:
            self.git(self.main, "worktree", "add", "-q", "--detach", str(path), base)
        return path.resolve()

    def land_fast_forward(self, branch: str) -> None:
        self.git(self.main, "merge", "-q", "--ff-only", branch)
        self.git(self.main, "push", "-q", "origin", "main")

    def land_by_cherry_pick(self, sha: str) -> None:
        self.git(self.main, "cherry-pick", sha)
        self.git(self.main, "push", "-q", "origin", "main")


def age(path: Path, hours: float) -> None:
    stamp = time.time() - hours * HOUR
    os.utime(path, (stamp, stamp))


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Repo:
    root = tmp_path.resolve() / "world"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Reaper Test")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "reaper-test@example.invalid")
    monkeypatch.setenv("TMPDIR", str(root / "tmp"))
    monkeypatch.setenv("HOME", str(root / "home"))
    # Pin the agent home into the throw-away world: agent_home() resolves the
    # CLAUDE_CONFIG_DIR/CLAUDE_AGENT_HOME overrides before HOME, so a HOME-only
    # patch isolates nothing on a machine whose launcher exports them.
    agent_home = root / "agent-home"
    agent_home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(agent_home))
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(agent_home))
    made = Repo(root)
    monkeypatch.setattr(gw, "REPO_ROOT", str(made.main))
    monkeypatch.setattr(gw, "_RUNNER_CHECKOUT", str(made.main))
    return made


def make_ctx(repo: Repo, *, records=None, dry_run=False, due=True) -> ReapContext:
    return ReapContext(
        now=time.time(),
        dry_run=dry_run,
        project_dir=repo.main,
        deadletter_dir=repo.root / "deadletter",
        scope_records=list(records or []),
        due=due,
    )


def verdicts_by_path(repo: Repo, **kwargs):
    return {v.path: v for v in gw.scan(make_ctx(repo, **kwargs))}


def branch_exists(repo: Repo, branch: str) -> bool:
    return bool(repo.git(repo.main, "branch", "--list", branch).strip())


# ── landed branch worktrees are removed ───────────────────────────────────

def test_fast_forward_landed_branch_worktree_is_removed_with_its_branch(repo):
    wt = repo.add_worktree("ff", branch="feat-ff")
    sha = repo.commit(wt, "ff.txt", "ff\n", "ff work")
    repo.land_fast_forward("feat-ff")
    age(wt, 48)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert (verdict.action, verdict.report) == (REMOVE, False)

    gw.remove(str(wt), ctx)

    assert not wt.exists()
    assert not branch_exists(repo, "feat-ff")
    line = (ctx.deadletter_dir / gw.REAPED_BRANCHES_LOG).read_text(encoding="utf-8").strip()
    assert line.split(" ", 1)[1] == f"feat-ff {sha} {wt}"


def test_rebase_landed_branch_worktree_is_removed(repo):
    wt = repo.add_worktree("rb", branch="feat-rb")
    sha = repo.commit(wt, "rb.txt", "rb\n", "rb work")
    repo.commit(repo.main, "elsewhere.txt", "elsewhere\n", "unrelated trunk work")
    repo.land_by_cherry_pick(sha)
    age(wt, 48)
    assert repo.git(repo.main, "cherry", "origin/main", "feat-rb").startswith("- ")
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_branch_without_commits_of_its_own_is_removed(repo):
    wt = repo.add_worktree("empty", branch="feat-empty")
    age(wt, 48)
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_reaped_branch_is_logged_before_branch_delete_runs(repo, monkeypatch):
    wt = repo.add_worktree("order", branch="feat-order")
    age(wt, 48)
    ctx = make_ctx(repo)
    real = gw._git_checked

    def fail_on_branch_delete(cwd, *args):
        if args[:1] == ("branch",):
            raise RuntimeError("branch -D failed")
        return real(cwd, *args)

    monkeypatch.setattr(gw, "_git_checked", fail_on_branch_delete)
    with pytest.raises(RuntimeError):
        gw.remove(str(wt), ctx)
    log = (ctx.deadletter_dir / gw.REAPED_BRANCHES_LOG).read_text(encoding="utf-8")
    assert "feat-order" in log
    assert not wt.exists()


def test_reaped_branch_is_logged_before_the_worktree_is_removed(repo, monkeypatch):
    wt = repo.add_worktree("first", branch="feat-first")
    sha = repo.git(wt, "rev-parse", "HEAD").strip()
    age(wt, 48)
    ctx = make_ctx(repo)
    real = gw._git_checked
    log_at_worktree_remove = []

    def watch(cwd, *args):
        if args[:2] == ("worktree", "remove"):
            log = ctx.deadletter_dir / gw.REAPED_BRANCHES_LOG
            log_at_worktree_remove.append(log.read_text(encoding="utf-8") if log.exists() else "")
        return real(cwd, *args)

    monkeypatch.setattr(gw, "_git_checked", watch)
    gw.remove(str(wt), ctx)
    assert len(log_at_worktree_remove) == 1
    assert f"feat-first {sha} {wt}" in log_at_worktree_remove[0]


def test_remove_refuses_a_worktree_that_turned_dirty_after_the_scan(repo):
    wt = repo.add_worktree("late", branch="feat-late")
    age(wt, 48)
    ctx = make_ctx(repo)
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE
    (wt / "late.txt").write_text("new work\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        gw.remove(str(wt), ctx)
    assert wt.exists()
    assert branch_exists(repo, "feat-late")


# ── kept branch worktrees ─────────────────────────────────────────────────

def test_unlanded_branch_worktree_is_kept_with_the_commit_count(repo):
    wt = repo.add_worktree("ahead", branch="feat-ahead")
    repo.commit(wt, "a.txt", "a\n", "a")
    repo.commit(wt, "b.txt", "b\n", "b")
    age(wt, 48)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "unlanded 2")


def test_dirty_tracked_change_keeps_the_branch_worktree(repo):
    wt = repo.add_worktree("dt", branch="feat-dt")
    (wt / "base.txt").write_text("edited\n", encoding="utf-8")
    age(wt, 48)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "dirty")


def test_untracked_file_keeps_the_branch_worktree(repo):
    wt = repo.add_worktree("du", branch="feat-du")
    (wt / "scratch.txt").write_text("x\n", encoding="utf-8")
    age(wt, 48)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "dirty")


def test_fresh_branch_worktree_is_kept(repo):
    wt = repo.add_worktree("fresh", branch="feat-fresh")
    age(wt, 2)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP and verdict.reason.startswith("fresh")


def test_owned_branch_worktree_is_kept(repo):
    wt = repo.add_worktree("owned", branch="feat-owned")
    age(wt, 48)
    record = ScopeRecord(session_id="s1", cwd=str(wt), pid=os.getpid(), heartbeat_ts=0.0)
    verdict = verdicts_by_path(repo, records=[record])[str(wt)]
    assert verdict.action == KEEP and verdict.reason.startswith("owned")


def test_owner_record_spelled_through_a_symlink_still_owns_the_worktree(repo):
    wt = repo.add_worktree("viasym", branch="feat-viasym")
    age(wt, 48)
    link = repo.root / "link-to-wt"
    link.symlink_to(wt)
    record = ScopeRecord(session_id="s1", cwd=str(link), pid=os.getpid(), heartbeat_ts=0.0)
    assert verdicts_by_path(repo, records=[record])[str(wt)].reason.startswith("owned")


def test_missing_trunk_ref_keeps_the_branch_worktree_instead_of_failing_the_scan(repo):
    wt = repo.add_worktree("notrunk", branch="feat-notrunk")
    age(wt, 48)
    repo.git(repo.main, "update-ref", "-d", "refs/remotes/origin/main")
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP and verdict.reason.startswith("error")


def test_main_checkout_is_never_listed_and_a_second_main_worktree_is_kept(repo):
    second = repo.worktrees / "second-main"
    repo.git(repo.main, "worktree", "add", "-q", "--force", str(second), "main")
    second = second.resolve()
    age(second, 48)
    found = verdicts_by_path(repo)
    assert str(repo.main) not in found
    assert (found[str(second)].action, found[str(second)].reason) == (KEEP, "main branch")


def test_locked_worktree_is_kept(repo):
    wt = repo.add_worktree("locked", branch="feat-locked")
    age(wt, 48)
    repo.git(repo.main, "worktree", "lock", str(wt))
    assert verdicts_by_path(repo)[str(wt)].reason == "locked"


def test_missing_directory_is_kept(repo):
    wt = repo.add_worktree("gone", branch="feat-gone")
    shutil.rmtree(wt)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "missing directory")


# ── summary ───────────────────────────────────────────────────────────────

def test_summary_names_a_stale_unlanded_worktree_older_than_a_week(repo):
    wt = repo.add_worktree("old", branch="feat-old")
    repo.commit(wt, "o.txt", "o\n", "o")
    age(wt, 8 * 24)
    verdicts = gw.scan(make_ctx(repo))
    line = gw.summary(verdicts)
    assert line is not None and "1 branch worktree" in line


def test_summary_has_no_stale_notice_within_a_week(repo):
    wt = repo.add_worktree("recent", branch="feat-recent")
    repo.commit(wt, "r.txt", "r\n", "r")
    age(wt, 3 * 24)
    assert "older than" not in (gw.summary(gw.scan(make_ctx(repo))) or "")


# ── scan coverage ─────────────────────────────────────────────────────────

def test_scan_returns_one_verdict_per_porcelain_entry_except_the_first(repo):
    branch_wt = repo.add_worktree("b", branch="feat-b")
    detached_in_temp = repo.add_worktree("d1")
    prunable = repo.add_worktree("d2")
    shutil.rmtree(prunable)
    second_main = repo.worktrees / "m2"
    repo.git(repo.main, "worktree", "add", "-q", "--force", str(second_main), "main")
    entries = gw.parse_worktree_porcelain(repo.git(repo.main, "worktree", "list", "--porcelain"))
    verdicts = gw.scan(make_ctx(repo, dry_run=True))
    assert [v.path for v in verdicts] == [e.path for e in entries[1:]]
    assert len(verdicts) == 4
    assert {str(branch_wt), str(detached_in_temp), str(prunable)} <= {v.path for v in verdicts}


def test_detached_worktree_outside_the_temp_root_is_kept(repo):
    wt = repo.add_worktree("outside")
    age(wt, 48)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "not under temp root")


# ── detached worktrees under the temp root ────────────────────────────────

def detached_under_temp(repo: Repo, name: str) -> Path:
    temp = Path(os.environ["TMPDIR"])
    temp.mkdir(parents=True, exist_ok=True)
    path = temp / name
    repo.git(repo.main, "worktree", "add", "-q", "--detach", str(path), "main")
    return path.resolve()


def test_stale_clean_detached_worktree_under_temp_root_is_removed(repo):
    wt = detached_under_temp(repo, "scratch")
    age(wt, 48)
    ctx = make_ctx(repo)
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE
    gw.remove(str(wt), ctx)
    assert not wt.exists()


def test_symlinked_temp_root_matches_the_resolved_worktree_path(repo, monkeypatch):
    real_dir = repo.root / "real-tmp"
    real_dir.mkdir()
    link = repo.root / "tmp-link"
    link.symlink_to(real_dir)
    monkeypatch.setenv("TMPDIR", str(link))
    path = real_dir / "viasym"
    repo.git(repo.main, "worktree", "add", "-q", "--detach", str(path), "main")
    age(path.resolve(), 48)
    assert verdicts_by_path(repo)[str(path.resolve())].action == REMOVE


def test_detached_worktree_with_a_commit_not_in_trunk_is_kept(repo):
    wt = detached_under_temp(repo, "unlanded")
    repo.commit(wt, "scratch.txt", "scratch\n", "scratch work")
    age(wt, 48)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, f"detached HEAD not in {gw.TRUNK_REF}")


def test_detached_worktree_that_turned_dirty_after_the_scan_survives_the_pass(repo):
    import io
    import types

    from reaper import registry, runner

    wt = detached_under_temp(repo, "latedetached")
    age(wt, 48)
    ctx = make_ctx(repo)

    def scan_then_dirty(scan_ctx):
        verdicts = gw.scan(scan_ctx)
        (wt / "base.txt").write_text("edited after scan\n", encoding="utf-8")
        return verdicts

    module = types.SimpleNamespace(NAME=gw.NAME, scan=scan_then_dirty, remove=gw.remove)
    reaper = registry.Reaper(gw.NAME, "builtin", gw.__file__, module)
    err = io.StringIO()
    runner.execute_pass(
        [reaper], ctx, dry_run=False, force_run=True, only=None,
        stamps=repo.root / "stamps", log_path=repo.root / "removed.jsonl", out=io.StringIO(), err=err,
    )
    assert "FAILED to remove" in err.getvalue()
    assert (wt / "base.txt").read_text(encoding="utf-8") == "edited after scan\n"


def test_dirty_detached_worktree_is_kept_and_dead_lettered(repo):
    wt = detached_under_temp(repo, "dirty")
    (wt / "base.txt").write_text("edited\n", encoding="utf-8")
    age(wt, 48)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert verdict.action == KEEP and "dirty" in verdict.reason
    snapshots = list(ctx.deadletter_dir.glob("dirty-*.diff"))
    assert len(snapshots) == 1 and "edited" in snapshots[0].read_text(encoding="utf-8")


def test_dry_run_scan_writes_no_dead_letter(repo):
    wt = detached_under_temp(repo, "dirtydry")
    (wt / "base.txt").write_text("edited\n", encoding="utf-8")
    age(wt, 48)
    ctx = make_ctx(repo, dry_run=True)
    gw.scan(ctx)
    assert not ctx.deadletter_dir.exists()


def test_scan_that_is_not_due_writes_no_dead_letter(repo):
    wt = detached_under_temp(repo, "dirtyidle")
    (wt / "base.txt").write_text("edited\n", encoding="utf-8")
    age(wt, 48)
    ctx = make_ctx(repo, due=False)
    gw.scan(ctx)
    assert not ctx.deadletter_dir.exists()


def test_veto_scan_protects_disjoint_worktrees_without_checking_status_or_backups(repo, monkeypatch):
    a = repo.add_worktree("a", branch="feat-a")
    b = repo.add_worktree("ab", branch="feat-ab")
    for path in (a, b):
        age(path, 48)
    calls = []
    real_evaluate = gw._evaluate

    def evaluate(wt, *args):
        calls.append(wt.path)
        return real_evaluate(wt, *args)

    monkeypatch.setattr(gw, "_evaluate", evaluate)
    monkeypatch.setattr(gw, "_tag_unbacked", lambda *args: pytest.fail("unused backup report"))
    ctx = make_ctx(repo, due=False)
    ctx.veto_paths = ()
    assert {v.path: v.action for v in gw.scan(ctx)} == {str(a): KEEP, str(b): KEEP}
    assert calls == []
    for proposed in (a, a / "child"):
        calls.clear()
        ctx.veto_paths = (str(proposed),)
        assert {v.path: v.action for v in gw.scan(ctx)} == {str(a): REMOVE, str(b): KEEP}
        assert calls == [str(a)]
    calls.clear()
    ctx.veto_paths = (str(repo.worktrees),)
    assert {v.path: v.action for v in gw.scan(ctx)} == {str(a): REMOVE, str(b): REMOVE}
    assert set(calls) == {str(a), str(b)}


def test_due_or_dry_worktree_scan_never_uses_a_veto_shortcut(repo):
    wt = repo.add_worktree("landed", branch="feat-landed")
    age(wt, 48)
    for ctx in (make_ctx(repo), make_ctx(repo, due=False, dry_run=True)):
        ctx.veto_paths = ()
        assert {v.path: v.action for v in gw.scan(ctx)} == {str(wt): REMOVE}


# ── remove guards ─────────────────────────────────────────────────────────

def test_remove_refuses_a_path_that_is_not_a_linked_worktree(repo):
    with pytest.raises(RuntimeError):
        gw.remove(str(repo.main), make_ctx(repo))


def test_remove_refuses_a_worktree_on_branch_main(repo):
    second = repo.worktrees / "second-main"
    repo.git(repo.main, "worktree", "add", "-q", "--force", str(second), "main")
    with pytest.raises(RuntimeError):
        gw.remove(str(second), make_ctx(repo))
    assert second.exists()


# ── pure helpers ported from the earlier sweep ────────────────────────────

def test_parse_branch_worktree():
    wts = gw.parse_worktree_porcelain("worktree /home/the0/cai-main\nHEAD abc123\nbranch refs/heads/main\n")
    assert len(wts) == 1
    assert (wts[0].path, wts[0].branch, wts[0].detached, wts[0].bare) == (
        "/home/the0/cai-main", "refs/heads/main", False, False,
    )


def test_parse_detached_and_locked_worktree():
    wts = gw.parse_worktree_porcelain("worktree /tmp/cc-scratch/x\nHEAD deadbeef\ndetached\nlocked reason\n")
    assert (wts[0].detached, wts[0].branch, wts[0].locked) == (True, None, True)


def test_parse_multiple_blocks_blank_separated():
    wts = gw.parse_worktree_porcelain(
        "worktree /a\nHEAD 111\nbranch refs/heads/main\n\nworktree /b\nHEAD 222\ndetached\n"
    )
    assert [w.path for w in wts] == ["/a", "/b"]
    assert [w.detached for w in wts] == [False, True]


def test_parse_bare_and_empty():
    assert gw.parse_worktree_porcelain("worktree /repo.git\nbare\n")[0].bare is True
    assert gw.parse_worktree_porcelain("") == []


def test_is_temp_root_matches_root_and_descendant_but_not_a_sibling_prefix():
    roots = ["/tmp/cc-scratch"]
    assert gw.is_temp_root("/tmp/cc-scratch", roots)
    assert gw.is_temp_root("/tmp/cc-scratch/foo", roots)
    assert not gw.is_temp_root("/tmp/cc-scratch-evil", roots)
    assert not gw.is_temp_root("/home/the0/cai-main", roots)


def test_path_owned_live_pid_regardless_of_heartbeat_age():
    rec = ScopeRecord(session_id="s1", cwd="/tmp/cc-scratch/wt", pid=os.getpid(), heartbeat_ts=0.0)
    assert path_owned("/tmp/cc-scratch/wt", [rec], 10_000_000.0) is True


def test_path_owned_fresh_heartbeat_without_pid():
    now = 1_000_000.0
    rec = ScopeRecord(session_id="s1", cwd="/tmp/cc-scratch/wt", pid=None, heartbeat_ts=now - 60)
    assert path_owned("/tmp/cc-scratch/wt", [rec], now) is True


def test_path_owned_false_for_dead_pid_and_stale_heartbeat():
    now = 1_000_000.0
    rec = ScopeRecord(session_id="s1", cwd="/tmp/cc-scratch/wt", pid=999_999_999, heartbeat_ts=now - 999_999)
    assert path_owned("/tmp/cc-scratch/wt", [rec], now) is False


def test_path_owned_matches_subdirectory_cwd_and_repo_root():
    inside = ScopeRecord(session_id="s1", cwd="/tmp/cc-scratch/wt/sub", pid=os.getpid(), heartbeat_ts=0.0)
    root = ScopeRecord(session_id="s2", cwd=None, repo_root="/tmp/cc-scratch/wt", pid=os.getpid(), heartbeat_ts=0.0)
    other = ScopeRecord(session_id="s3", cwd="/tmp/cc-scratch/other", pid=os.getpid(), heartbeat_ts=0.0)
    assert path_owned("/tmp/cc-scratch/wt", [inside], 1.0) is True
    assert path_owned("/tmp/cc-scratch/wt", [root], 1.0) is True
    assert path_owned("/tmp/cc-scratch/wt", [other], 1.0) is False


@pytest.mark.parametrize(
    "age_h,dirty,owned,verdict,word",
    [
        (48, False, False, REMOVE, "detached"),
        (1.0, False, False, KEEP, "fresh"),
        (48, False, True, KEEP, "owned"),
        (48, True, False, KEEP, "dirty"),
        (48, True, True, KEEP, "owned"),
    ],
)
def test_classify_detached_verdict_table(age_h, dirty, owned, verdict, word):
    got, reason = gw.classify_detached(age_h, dirty, owned)
    assert got == verdict and word in reason


# ── backup push (upkeep) ──────────────────────────────────────────────────

def checker_exiting(code: int) -> str:
    return f"import sys\nsys.stdin.read()\nsys.exit({code})\n"


def checker_blocking_on(marker: str) -> str:
    return (
        "import sys\n"
        f"sys.exit(1 if {marker!r} in sys.stdin.read() else 0)\n"
    )


def install_checker(repo: Repo, body: str) -> None:
    path = repo.main / "scripts" / "check-org-neutral.py"
    path.parent.mkdir(exist_ok=True)
    path.write_text(body, encoding="utf-8")


@pytest.fixture
def backup_repo(repo, monkeypatch) -> Repo:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(repo.root / "agent-home"))
    install_checker(repo, checker_exiting(0))
    return repo


def unpushed_branch(repo: Repo, branch: str, filename: str = "f.txt", content: str = "f\n") -> "tuple[Path, str]":
    wt = repo.add_worktree(branch, branch=branch)
    return wt, repo.commit(wt, filename, content, f"work on {branch}")


def remote_sha(repo: Repo, branch: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo.origin), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
        capture_output=True, text=True,
    )
    return out.stdout.strip()


def log_records(repo: Repo) -> "list[dict]":
    path = repo.root / "agent-home" / "reaper" / gw.BACKUP_LOG
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def run_upkeep(repo: Repo, **kwargs) -> "list[str]":
    return gw.upkeep(make_ctx(repo, **kwargs))


def forbid_push(monkeypatch) -> "list[list[str]]":
    calls: "list[list[str]]" = []

    def spy(argv, env, timeout):
        calls.append(list(argv))
        raise AssertionError(f"unexpected push: {argv}")

    monkeypatch.setattr(gw, "_run_bounded", spy)
    return calls


def test_unpushed_branch_is_pushed(backup_repo):
    repo = backup_repo
    wt, first = unpushed_branch(repo, "feat-a")
    assert run_upkeep(repo) == [f"git-worktrees PUSHED feat-a {first}"]
    second = repo.commit(wt, "g.txt", "g\n", "more")
    assert run_upkeep(repo) == [f"git-worktrees PUSHED feat-a {second}"]
    assert remote_sha(repo, "feat-a") == second


def test_new_branch_gets_a_remote_ref(backup_repo):
    repo = backup_repo
    _, sha = unpushed_branch(repo, "feat-new")
    assert remote_sha(repo, "feat-new") == ""
    run_upkeep(repo)
    assert remote_sha(repo, "feat-new") == sha
    assert repo.git(repo.main, "rev-parse", "refs/remotes/origin/feat-new").strip() == sha


def test_backed_up_branch_is_not_pushed_again(backup_repo, monkeypatch):
    repo = backup_repo
    unpushed_branch(repo, "feat-done")
    run_upkeep(repo)
    calls = forbid_push(monkeypatch)
    assert run_upkeep(repo) == []
    assert calls == []


def test_trunk_named_branches_are_never_pushed(backup_repo):
    repo = backup_repo
    repo.git(repo.main, "checkout", "-q", "-b", "parking")
    main_wt = repo.worktrees / "trunk-main"
    repo.git(repo.main, "worktree", "add", "-q", str(main_wt), "main")
    repo.commit(main_wt, "m.txt", "m\n", "local work on main")
    for name in ("master", "release-1", "release/2"):
        unpushed_branch(repo, name, filename=name.replace("/", "_") + ".txt")
    origin_main = remote_sha(repo, "main")
    assert run_upkeep(repo) == []
    assert remote_sha(repo, "main") == origin_main
    for name in ("master", "release-1", "release/2"):
        assert remote_sha(repo, name) == ""


def test_detached_worktree_is_never_pushed(backup_repo):
    repo = backup_repo
    wt = repo.add_worktree("detached")
    repo.commit(wt, "d.txt", "d\n", "detached work")
    assert run_upkeep(repo) == []
    heads = repo.git(repo.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
    assert heads == ["main"]


def test_branch_landed_by_rebase_is_not_resurrected(backup_repo):
    repo = backup_repo
    _, sha = unpushed_branch(repo, "feat-landed")
    repo.land_by_cherry_pick(sha)
    assert run_upkeep(repo) == []
    assert remote_sha(repo, "feat-landed") == ""


def test_branch_with_no_commits_of_its_own_is_not_pushed(backup_repo):
    repo = backup_repo
    repo.add_worktree("feat-empty", branch="feat-empty")
    assert run_upkeep(repo) == []
    assert remote_sha(repo, "feat-empty") == ""


def test_uncommitted_and_untracked_files_stay_off_the_remote(backup_repo):
    repo = backup_repo
    wt, sha = unpushed_branch(repo, "feat-dirty", filename="t.txt", content="committed\n")
    (wt / "t.txt").write_text("edited\n", encoding="utf-8")
    (wt / "u.txt").write_text("untracked\n", encoding="utf-8")
    before = repo.git(wt, "status", "--porcelain")
    run_upkeep(repo)
    assert repo.git(wt, "status", "--porcelain") == before != ""
    assert remote_sha(repo, "feat-dirty") == sha
    assert repo.git(repo.origin, "show", "refs/heads/feat-dirty:t.txt") == "committed\n"
    assert "u.txt" not in repo.git(repo.origin, "ls-tree", "-r", "--name-only", "refs/heads/feat-dirty")


def test_diverged_branch_is_reported_and_left_alone(backup_repo):
    repo = backup_repo
    wt, first = unpushed_branch(repo, "feat-div")
    run_upkeep(repo)
    repo.git(wt, "commit", "-q", "--amend", "-m", "rewritten")
    assert run_upkeep(repo) == ["git-worktrees DIVERGED feat-div"]
    assert remote_sha(repo, "feat-div") == first
    last = log_records(repo)[-1]
    assert (last["outcome"], last["detail"]) == ("diverged", "diverged, not force-pushed")


def test_remote_that_moved_on_is_rejected_not_overwritten(backup_repo):
    repo = backup_repo
    wt, first = unpushed_branch(repo, "feat-race")
    run_upkeep(repo)
    other = repo.root / "other-clone"
    repo.git(repo.root, "clone", "-q", str(repo.origin), str(other))
    repo.git(other, "checkout", "-q", "feat-race")
    elsewhere = repo.commit(other, "e.txt", "e\n", "pushed from another machine")
    repo.git(other, "push", "-q", "origin", "feat-race")
    repo.commit(wt, "g.txt", "g\n", "local follow-up")
    lines = run_upkeep(repo)
    assert len(lines) == 1 and lines[0].startswith("git-worktrees REJECTED feat-race ")
    assert remote_sha(repo, "feat-race") == elsewhere
    assert log_records(repo)[-1]["outcome"] == "rejected"


def test_push_argv_is_the_plain_refspec_form(backup_repo, monkeypatch):
    repo = backup_repo
    unpushed_branch(repo, "feat-argv")
    seen: "list[list[str]]" = []

    def fake(argv, env, timeout):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(gw, "_run_bounded", fake)
    run_upkeep(repo)
    assert seen == [["git", "-C", str(repo.main), "push", "origin", "refs/heads/feat-argv:refs/heads/feat-argv"]]


def test_remote_rejection_is_reported_logged_and_skipped(backup_repo):
    repo = backup_repo
    hook = repo.origin / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    unpushed_branch(repo, "feat-refused")
    unpushed_branch(repo, "feat-other")
    lines = run_upkeep(repo)
    assert [line.split()[1] for line in lines] == ["REJECTED", "REJECTED"]
    assert {r["outcome"] for r in log_records(repo)} == {"rejected"}
    assert remote_sha(repo, "feat-refused") == ""


def test_unreachable_remote_is_logged_as_an_error(backup_repo):
    repo = backup_repo
    unpushed_branch(repo, "feat-offline")
    repo.git(repo.main, "remote", "set-url", "origin", str(repo.root / "nonexistent.git"))
    lines = run_upkeep(repo)
    assert len(lines) == 1 and lines[0].startswith("git-worktrees ERROR feat-offline ")
    assert [r["outcome"] for r in log_records(repo)] == ["error"]


def test_push_timeout_is_logged_and_the_run_goes_on(backup_repo, monkeypatch):
    repo = backup_repo
    unpushed_branch(repo, "feat-slow")

    def hang(argv, env, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(gw, "_run_bounded", hang)
    lines = run_upkeep(repo)
    assert len(lines) == 1 and lines[0].startswith("git-worktrees TIMEOUT feat-slow ")
    record = log_records(repo)[-1]
    assert record["outcome"] == "timeout" and str(gw.PUSH_TIMEOUT_S) in record["detail"]


@pytest.mark.parametrize("code, detail", [(1, "org-neutral"), (2, "checker error")])
def test_checker_failure_skips_the_push_and_logs_blocked(backup_repo, code, detail):
    repo = backup_repo
    install_checker(repo, checker_exiting(code))
    _, sha = unpushed_branch(repo, "feat-held")
    assert run_upkeep(repo) == [f"git-worktrees BLOCKED feat-held {sha} {detail}"]
    assert remote_sha(repo, "feat-held") == ""
    record = log_records(repo)[-1]
    assert (record["outcome"], record["detail"]) == ("blocked", detail)


def test_missing_checker_blocks_instead_of_pushing_unchecked(backup_repo):
    repo = backup_repo
    (repo.main / "scripts" / "check-org-neutral.py").unlink()
    unpushed_branch(repo, "feat-unchecked")
    lines = run_upkeep(repo)
    assert lines and "BLOCKED" in lines[0] and remote_sha(repo, "feat-unchecked") == ""


def test_checker_receives_the_outgoing_patch_of_a_new_branch(backup_repo):
    repo = backup_repo
    install_checker(repo, checker_blocking_on("OWN-MARKER"))
    unpushed_branch(repo, "feat-marked", content="OWN-MARKER\n")
    lines = run_upkeep(repo)
    assert len(lines) == 1 and "BLOCKED" in lines[0]
    assert remote_sha(repo, "feat-marked") == ""


def test_checker_sees_only_the_commits_origin_lacks(backup_repo):
    repo = backup_repo
    wt, _ = unpushed_branch(repo, "feat-two", content="ALREADY-PUSHED\n")
    run_upkeep(repo)
    install_checker(repo, checker_blocking_on("ALREADY-PUSHED"))
    second = repo.commit(wt, "g.txt", "fresh\n", "second")
    assert run_upkeep(repo) == [f"git-worktrees PUSHED feat-two {second}"]
    install_checker(repo, checker_blocking_on("FRESH-MARKER"))
    third = repo.commit(wt, "h.txt", "FRESH-MARKER\n", "third")
    assert run_upkeep(repo) == [f"git-worktrees BLOCKED feat-two {third} org-neutral"]
    assert remote_sha(repo, "feat-two") == second


def capture_push(monkeypatch) -> "list[dict]":
    seen: "list[dict]" = []

    def fake(argv, env, timeout):
        seen.append({"argv": list(argv), "env": dict(env), "timeout": timeout})
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(gw, "_run_bounded", fake)
    return seen


def test_push_is_bounded_and_non_interactive(backup_repo, monkeypatch):
    repo = backup_repo
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    unpushed_branch(repo, "feat-env")
    seen = capture_push(monkeypatch)
    run_upkeep(repo)
    assert seen[0]["timeout"] == gw.PUSH_TIMEOUT_S == 60
    assert seen[0]["env"]["GIT_TERMINAL_PROMPT"] == "0"
    ssh = seen[0]["env"]["GIT_SSH_COMMAND"]
    assert "BatchMode=yes" in ssh and f"ConnectTimeout={gw.SSH_CONNECT_TIMEOUT_S}" in ssh


def test_an_existing_ssh_command_is_extended_not_replaced(backup_repo, monkeypatch):
    repo = backup_repo
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /keys/backup")
    unpushed_branch(repo, "feat-ssh")
    seen = capture_push(monkeypatch)
    run_upkeep(repo)
    ssh = seen[0]["env"]["GIT_SSH_COMMAND"]
    assert ssh.startswith("ssh -i /keys/backup") and "BatchMode=yes" in ssh and "ConnectTimeout=10" in ssh


def test_core_ssh_command_is_kept_when_the_environment_has_none(backup_repo, monkeypatch):
    repo = backup_repo
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    repo.git(repo.main, "config", "core.sshCommand", "ssh -F /etc/backup-ssh-config")
    unpushed_branch(repo, "feat-core-ssh")
    seen = capture_push(monkeypatch)
    run_upkeep(repo)
    ssh = seen[0]["env"]["GIT_SSH_COMMAND"]
    assert ssh.startswith("ssh -F /etc/backup-ssh-config") and "BatchMode=yes" in ssh and "ConnectTimeout=10" in ssh


def test_one_branch_failing_does_not_stop_the_others(backup_repo, monkeypatch):
    repo = backup_repo
    _, a = unpushed_branch(repo, "feat-boom")
    _, b = unpushed_branch(repo, "feat-fine")
    real_push = gw._push

    def flaky(repo_path, branch):
        if branch == "feat-boom":
            raise RuntimeError("boom")
        return real_push(repo_path, branch)

    monkeypatch.setattr(gw, "_push", flaky)
    lines = run_upkeep(repo)
    assert lines == [f"git-worktrees ERROR feat-boom {a} RuntimeError: boom", f"git-worktrees PUSHED feat-fine {b}"]
    assert remote_sha(repo, "feat-fine") == b and remote_sha(repo, "feat-boom") == ""


def test_each_live_outcome_is_one_json_line_with_the_documented_keys(backup_repo):
    repo = backup_repo
    _, pushed = unpushed_branch(repo, "feat-ok")
    install_checker(repo, checker_blocking_on("BLOCK-ME"))
    _, blocked = unpushed_branch(repo, "feat-blocked", content="BLOCK-ME\n")
    run_upkeep(repo)
    records = log_records(repo)
    assert len(records) == 2
    assert all(set(r) == {"ts", "branch", "sha", "outcome", "detail"} for r in records)
    by_branch = {r["branch"]: r for r in records}
    assert by_branch["feat-ok"]["sha"] == pushed and by_branch["feat-ok"]["outcome"] == "pushed"
    assert by_branch["feat-blocked"]["sha"] == blocked and by_branch["feat-blocked"]["outcome"] == "blocked"


def test_dry_run_pushes_nothing_logs_nothing_and_reports_the_partition(backup_repo):
    repo = backup_repo
    _, clean = unpushed_branch(repo, "feat-clean")
    _, held = unpushed_branch(repo, "feat-held", content="BLOCK-ME\n")
    wt, _ = unpushed_branch(repo, "feat-div")
    run_upkeep(repo)
    repo.git(wt, "commit", "-q", "--amend", "-m", "rewritten")
    repo.git(repo.main, "push", "-q", "origin", "--delete", "feat-clean")
    repo.git(repo.main, "update-ref", "-d", "refs/remotes/origin/feat-held")
    install_checker(repo, checker_blocking_on("BLOCK-ME"))
    log_before = log_records(repo)
    lines = run_upkeep(repo, dry_run=True)
    assert sorted(lines) == sorted([
        f"git-worktrees WOULD-PUSH feat-clean {clean}",
        f"git-worktrees BLOCKED feat-held {held} org-neutral",
        "git-worktrees DIVERGED feat-div",
    ])
    assert remote_sha(repo, "feat-clean") == ""
    assert log_records(repo) == log_before


def test_summary_names_how_many_branches_origin_lacks(backup_repo):
    repo = backup_repo
    unpushed_branch(repo, "feat-x")
    unpushed_branch(repo, "feat-y")
    line = gw.summary(gw.scan(make_ctx(repo)))
    assert line is not None and "2 worktree branch(es) hold commits origin lacks" in line
    run_upkeep(repo)
    assert gw.summary(gw.scan(make_ctx(repo))) is None


def test_scan_leaves_the_remote_alone(backup_repo, monkeypatch):
    repo = backup_repo
    unpushed_branch(repo, "feat-scan")
    forbid_push(monkeypatch)
    gw.scan(make_ctx(repo))
    assert remote_sha(repo, "feat-scan") == ""


# ── the unlanded kind (opt-in `git-worktrees-unlanded`) ─────────────────────

PASS_CLI = Path(gw.__file__).resolve().parents[2] / "worktree-pass.py"

SEAM_CMD = f"{sys.executable} -c 'import sys; sys.stdin.read()'"


def age_tree(path: Path, hours: float) -> None:
    # Back-date every entry (the unlanded idle clock is the newest mtime of the tree,
    # so a whole-tree stamp is what makes a worktree "idle past the floor" in a test).
    stamp = time.time() - hours * HOUR
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))
        os.utime(dirpath, (stamp, stamp))


def write_overrides(home: Path, text: str) -> None:
    (home / "reaper" / "worktree-overrides.toml").write_text(text, encoding="utf-8")


def free_sweep(monkeypatch) -> None:
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: liveness.HolderSweep())


@pytest.fixture
def unlanded_repo(repo, monkeypatch) -> Repo:
    # The unlanded kind armed: opt-in true, floor 60 days, the agent home (and with it
    # the opt-in file, the overrides file and the engine/scopes stores) redirected to
    # the throw-away world, and an empty process sweep (no /proc walk in tests).
    home = repo.root / "agent-home"
    (home / "reaper").mkdir(parents=True)
    (home / "reaper" / "opt-in.toml").write_text(
        "git-worktrees-unlanded = true\n\n[params.git-worktrees-unlanded]\nfloor_days = 60\n",
        encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    free_sweep(monkeypatch)
    return repo


def test_opt_in_absent_unlanded_worktree_is_kept_and_remove_refuses(repo, monkeypatch):
    home = repo.root / "agent-home"
    (home / "reaper").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    free_sweep(monkeypatch)
    wt = repo.add_worktree("dark", branch="feat-dark")
    repo.commit(wt, "d.txt", "d\n", "d")
    age_tree(wt, 90 * 24)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "unlanded 1")
    with pytest.raises(RemovalRefused):
        gw.remove(str(wt), ctx)
    assert wt.exists()
    assert branch_exists(repo, "feat-dark")


def test_base_fixture_pins_the_agent_home_into_the_throwaway_world(repo):
    # The base world must own its agent home: agent_home() resolves the env
    # overrides before HOME, so a HOME-only patch isolates nothing on a machine
    # whose launcher exports them — with the pins present this is green on any
    # machine, and removing them turns it red on any machine (the live agent
    # home, or the on-disk default root — neither is under the fixture world).
    assert config_root.agent_home() == repo.root / "agent-home"


def test_opt_in_on_all_conditions_met_unlanded_worktree_is_removed_with_branch_intact(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("clean", branch="feat-unl")
    sha = repo.commit(wt, "u.txt", "u\n", "unlanded work")
    age_tree(wt, 90 * 24)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert verdict.action == REMOVE
    assert "branch preserved" in verdict.reason
    gw.remove(str(wt), ctx)
    assert not wt.exists()
    assert branch_exists(repo, "feat-unl")
    assert repo.git(repo.main, "rev-parse", "refs/heads/feat-unl").strip() == sha


def test_floor_not_met_keeps_and_allow_below_floor_removes(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    wt = repo.add_worktree("young", branch="feat-young")
    repo.commit(wt, "y.txt", "y\n", "y")
    age_tree(wt, 30 * 24)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert "under the 60d floor" in verdict.reason
    write_overrides(home, f'[[override]]\npath = "{wt}"\nallow_below_floor = true\n')
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_dirty_unlanded_worktree_is_kept_with_the_contents_in_the_reason(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("mod", branch="feat-mod")
    repo.commit(wt, "m.txt", "m\n", "m")
    (wt / "m.txt").write_text("edited\n", encoding="utf-8")
    (wt / "new.txt").write_text("x\n", encoding="utf-8")
    age_tree(wt, 90 * 24)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert "uncommitted [m.txt]" in verdict.reason
    assert "untracked [new.txt]" in verdict.reason


def test_untracked_only_unlanded_worktree_is_kept(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("untr", branch="feat-untr")
    repo.commit(wt, "u.txt", "u\n", "u")
    (wt / "loose.txt").write_text("x\n", encoding="utf-8")
    age_tree(wt, 90 * 24)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert "untracked [loose.txt]" in verdict.reason


def test_non_cache_ignored_file_keeps_and_allow_ignored_removes(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    wt = repo.add_worktree("ign", branch="feat-ign")
    (wt / ".gitignore").write_text("*.secret\n__pycache__/\n*.pyc\n", encoding="utf-8")
    repo.git(wt, "add", ".gitignore")
    repo.git(wt, "commit", "-q", "-m", "gitignore")
    repo.commit(wt, "i.txt", "i\n", "i")
    (wt / "key.secret").write_text("hunter2\n", encoding="utf-8")
    age_tree(wt, 90 * 24)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert "ignored non-cache [key.secret]" in verdict.reason
    write_overrides(home, f'[[override]]\npath = "{wt}"\nallow_ignored = true\n')
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_cache_only_ignored_unlanded_worktree_is_removable(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("cache", branch="feat-cache")
    (wt / ".gitignore").write_text("*.secret\n__pycache__/\n*.pyc\n", encoding="utf-8")
    repo.git(wt, "add", ".gitignore")
    repo.git(wt, "commit", "-q", "-m", "gitignore")
    repo.commit(wt, "i.txt", "i\n", "i")
    (wt / "__pycache__").mkdir()
    (wt / "__pycache__" / "m.pyc").write_bytes(b"\x00\x01")
    age_tree(wt, 90 * 24)
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_mount_inside_keeps_and_is_never_sized(unlanded_repo, monkeypatch):
    repo = unlanded_repo
    wt = repo.add_worktree("mnt", branch="feat-mnt")
    repo.commit(wt, "u.txt", "u\n", "u")
    (wt / "under").mkdir()
    (wt / "under" / "f.txt").write_text("f\n", encoding="utf-8")
    repo.git(wt, "add", "-A")
    repo.git(wt, "commit", "-q", "-m", "mount fixture")
    age_tree(wt, 90 * 24)
    real_st_dev = gw._st_dev
    planted = str(wt / "under")

    def fake_dev(path: str):
        dev = real_st_dev(path)
        if dev is not None and os.path.normpath(path).startswith(planted + os.sep):
            return dev + 1
        return dev

    monkeypatch.setattr(gw, "_st_dev", fake_dev)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert verdict.action == KEEP
    assert "mount inside" in verdict.reason
    row = gw.worktree_detail(str(wt), ctx)
    assert row["size_bytes"] is None
    assert "mount inside" in str(row["reason"])


def test_held_unlanded_worktree_is_kept(unlanded_repo, monkeypatch):
    repo = unlanded_repo
    wt = repo.add_worktree("heldwt", branch="feat-heldwt")
    repo.commit(wt, "h.txt", "h\n", "h")
    age_tree(wt, 90 * 24)
    sweep = liveness.HolderSweep(held={"cwd": [str(wt)]})
    monkeypatch.setattr(liveness, "sweep_holders", lambda *a, **k: sweep)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert "held" in verdict.reason


def test_probe_error_keeps_the_unlanded_worktree(unlanded_repo, monkeypatch):
    repo = unlanded_repo
    wt = repo.add_worktree("err", branch="feat-err")
    repo.commit(wt, "e.txt", "e\n", "e")
    age_tree(wt, 90 * 24)

    def boom(root: str) -> None:
        raise OSError("unreadable tree")

    monkeypatch.setattr(gw, "walk_facts", boom)
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP
    assert verdict.reason.startswith("unlanded 1, error")


def test_idle_clock_ignores_the_git_pointer(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("gitfresh", branch="feat-gitfresh")
    repo.commit(wt, "u.txt", "u\n", "u")
    age_tree(wt, 90 * 24)
    os.utime(wt / ".git", (time.time(), time.time()))  # a fresh pointer must not tick the clock
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_landed_rule_unchanged_under_opt_in(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("ld", branch="feat-ld")
    repo.commit(wt, "l.txt", "l\n", "l")
    repo.land_fast_forward("feat-ld")
    age(wt, 48)
    ctx = make_ctx(repo)
    verdict = {v.path: v for v in gw.scan(ctx)}[str(wt)]
    assert (verdict.action, verdict.reason) == (
        REMOVE, "landed branch worktree, stale, unowned, clean")
    gw.remove(str(wt), ctx)
    assert not wt.exists()
    assert not branch_exists(repo, "feat-ld")


# ── overrides and publication (the supervised pass) ────────────────────────

def test_keep_override_is_honoured(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    wt, _ = unpushed_branch(repo, "feat-mark")
    age_tree(wt, 90 * 24)
    write_overrides(home, f'[[override]]\npath = "{wt}"\nkeep = true\nkeep_reason = "user mark"\n')
    verdict = verdicts_by_path(repo)[str(wt)]
    assert (verdict.action, verdict.reason) == (KEEP, "user mark")


def test_allowances_widen_exactly_the_named_checks(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    wt = repo.add_worktree("narrow", branch="feat-narrow")
    (wt / ".gitignore").write_text("*.secret\n", encoding="utf-8")
    repo.git(wt, "add", ".gitignore")
    repo.git(wt, "commit", "-q", "-m", "gitignore")
    repo.commit(wt, "i.txt", "i\n", "i")
    (wt / "key.secret").write_text("s\n", encoding="utf-8")
    age_tree(wt, 30 * 24)  # under the floor, and holding a non-cache ignored file
    assert verdicts_by_path(repo)[str(wt)].action == KEEP
    write_overrides(home, f'[[override]]\npath = "{wt}"\nallow_ignored = true\n')
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP  # the floor is not waived by the ignored allowance
    assert "under the 60d floor" in verdict.reason
    write_overrides(home, f'[[override]]\npath = "{wt}"\nallow_below_floor = true\n')
    verdict = verdicts_by_path(repo)[str(wt)]
    assert verdict.action == KEEP  # the ignored clause is not waived by the floor allowance
    assert "ignored non-cache" in verdict.reason
    write_overrides(
        home, f'[[override]]\npath = "{wt}"\nallow_below_floor = true\nallow_ignored = true\n')
    assert verdicts_by_path(repo)[str(wt)].action == REMOVE


def test_publication_seam_unset_is_refused(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(0))
    wt, _ = unpushed_branch(repo, "feat-pub")
    age_tree(wt, 90 * 24)
    write_overrides(home, f'[[override]]\npath = "{wt}"\nallow_publish = true\n')
    ctx = make_ctx(repo)
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "secrets" in str(caught.value)
    assert remote_sha(repo, "feat-pub") == ""


def test_publication_refused_without_allow_publish(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(0))
    wt, _ = unpushed_branch(repo, "feat-noseam")
    age_tree(wt, 90 * 24)
    write_overrides(home, f"secrets_check_command = \"{SEAM_CMD}\"\n")
    ctx = make_ctx(repo)
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "not allowed" in str(caught.value)


def test_publication_without_read_back_is_refused(unlanded_repo, monkeypatch):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(0))
    wt, _ = unpushed_branch(repo, "feat-readback")
    age_tree(wt, 90 * 24)
    write_overrides(
        home,
        f"secrets_check_command = \"{SEAM_CMD}\"\n\n"
        f"[[override]]\npath = \"{wt}\"\nallow_publish = true\n",
    )
    ctx = make_ctx(repo)
    monkeypatch.setattr(gw, "_ls_remote", lambda repo_, ref: "")
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "read-back" in str(caught.value)
    monkeypatch.setattr(gw, "_ls_remote", lambda repo_, ref: "0" * 40)
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "read-back" in str(caught.value)


def test_publication_with_a_failing_seams_gate_is_refused(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(0))
    wt, _ = unpushed_branch(repo, "feat-badseam")
    age_tree(wt, 90 * 24)
    write_overrides(
        home,
        f'secrets_check_command = "{sys.executable} -c '
        f'\'import sys; sys.stdin.read(); sys.exit(1)\'"\n\n'
        f'[[override]]\npath = "{wt}"\nallow_publish = true\n',
    )
    ctx = make_ctx(repo)
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "secrets gate failed" in str(caught.value)
    assert remote_sha(repo, "backup/feat-badseam") == ""


def test_publication_with_a_failing_org_gate_is_refused(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(1))
    wt, _ = unpushed_branch(repo, "feat-badorg")
    age_tree(wt, 90 * 24)
    write_overrides(
        home,
        f"secrets_check_command = \"{SEAM_CMD}\"\n\n"
        f"[[override]]\npath = \"{wt}\"\nallow_publish = true\n",
    )
    ctx = make_ctx(repo)
    with pytest.raises(RemovalRefused) as caught:
        gw.publish(str(wt), ctx)
    assert "org-neutral gate failed" in str(caught.value)
    assert remote_sha(repo, "backup/feat-badorg") == ""


def test_publication_pushes_backup_ref_reads_back_and_commits_the_edits(unlanded_repo):
    repo = unlanded_repo
    home = repo.root / "agent-home"
    install_checker(repo, checker_exiting(0))
    wt, _ = unpushed_branch(repo, "feat-pub2")
    (wt / ".gitignore").write_text("*.secret\n", encoding="utf-8")
    repo.git(wt, "add", ".gitignore")
    repo.git(wt, "commit", "-q", "-m", "gitignore")
    (wt / "base.txt").write_text("edited\n", encoding="utf-8")  # uncommitted
    (wt / "extra.txt").write_text("new\n", encoding="utf-8")  # untracked
    (wt / "key.secret").write_text("hunter2\n", encoding="utf-8")  # ignored, never published
    age_tree(wt, 90 * 24)
    write_overrides(
        home,
        f"secrets_check_command = \"{SEAM_CMD}\"\n\n[[override]]\npath = \"{wt}\"\nallow_publish = true\n",
    )
    ctx = make_ctx(repo)
    out = gw.publish(str(wt), ctx)
    head = repo.git(wt, "rev-parse", "HEAD").strip()
    assert out["push_sha"] == head and out["read_back_sha"] == head
    assert out["checks"] == ["org-neutral", "secrets"]
    assert remote_sha(repo, "backup/feat-pub2") == head
    names = repo.git(repo.origin, "ls-tree", "-r", "--name-only", "backup/feat-pub2").split()
    assert "key.secret" not in names  # ignored files never travel
    assert "extra.txt" in names  # uncommitted edits were committed before the push
    assert repo.git(wt, "status", "--porcelain").strip() == ""  # clean after the commit


# ── the detail listing and the recorded answers ────────────────────────────

def test_detail_row_names_size_branch_head_and_inventories(unlanded_repo):
    repo = unlanded_repo
    wt, sha = unpushed_branch(repo, "feat-det")
    (wt / "untracked.txt").write_text("x\n", encoding="utf-8")
    age_tree(wt, 90 * 24)
    ctx = make_ctx(repo)
    row = gw.worktree_detail(str(wt), ctx)
    assert row["present"] is True
    assert row["branch"] == "feat-det"
    assert row["head"] == sha
    assert isinstance(row["size_bytes"], int) and row["size_bytes"] > 0
    assert row["untracked"] == ["untracked.txt"]
    assert row["uncommitted"] == []
    assert row["ignored"] == []
    assert row["unlanded"][0]["sha"] == sha
    assert row["unlanded"][0]["message"] == "work on feat-det"


def test_detail_of_absent_path_is_already_gone_with_branch_state(unlanded_repo):
    repo = unlanded_repo
    wt, sha = unpushed_branch(repo, "feat-abs")
    shutil.rmtree(wt)
    row = gw.worktree_detail(str(wt), make_ctx(repo))
    assert (row["present"], row["verdict"]) == (False, "already-gone")
    assert row["branch"] == "feat-abs"
    assert row["head"] == sha
    assert row["branch_still_points"] is True


def test_apply_drives_exactly_the_recorded_outcomes(unlanded_repo):
    repo = unlanded_repo
    keep_wt, _ = unpushed_branch(repo, "feat-keepans")
    rm_wt, sha = unpushed_branch(repo, "feat-rmans")
    age_tree(keep_wt, 90 * 24)
    age_tree(rm_wt, 90 * 24)
    ctx = make_ctx(repo)
    keep_row = gw.apply_answer(str(keep_wt), {"action": "keep", "reason": "still needed"}, ctx)
    rm_row = gw.apply_answer(str(rm_wt), {"action": "remove"}, ctx)
    assert (keep_row["action"], keep_row["refusal"]) == ("keep", "still needed")
    assert keep_wt.exists()
    assert (rm_row["action"], rm_row["refusal"]) == ("removed", None)
    assert rm_row["branch"] == "feat-rmans"
    assert rm_row["head"] == sha
    assert rm_row["branch_intact"] is True
    assert not rm_wt.exists()
    assert branch_exists(repo, "feat-rmans")
    assert repo.git(repo.main, "rev-parse", "refs/heads/feat-rmans").strip() == sha


def test_apply_already_gone_path_is_recorded_with_branch_state(unlanded_repo):
    repo = unlanded_repo
    wt, sha = unpushed_branch(repo, "feat-gone")
    age_tree(wt, 90 * 24)
    shutil.rmtree(wt)
    row = gw.apply_answer(str(wt), {"action": "remove"}, make_ctx(repo))
    assert row["action"] == "already-gone"
    assert row["head"] == sha
    assert row["branch_intact"] is True


def test_apply_keep_answer_on_a_landed_worktree_uses_the_landed_rule(unlanded_repo):
    repo = unlanded_repo
    wt = repo.add_worktree("ldapply", branch="feat-ldapply")
    repo.commit(wt, "l.txt", "l\n", "l")
    repo.land_fast_forward("feat-ldapply")
    age(wt, 48)
    row = gw.apply_answer(str(wt), {"action": "remove"}, make_ctx(repo))
    assert row["action"] == "removed"
    assert not wt.exists()
    assert not branch_exists(repo, "feat-ldapply")  # the landed rule still deletes the branch


# ── the thin CLI (scripts/worktree-pass.py) ────────────────────────────────

def run_cli(*args: str) -> "subprocess.CompletedProcess":
    return subprocess.run([sys.executable, str(PASS_CLI), *args],
                          capture_output=True, text=True, timeout=120)


def load_pass_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("worktree_pass_cli", PASS_CLI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_help_exits_zero(repo):
    done = run_cli("--help")
    assert done.returncode == 0
    assert "list" in done.stdout and "apply" in done.stdout


def test_cli_record_keep_and_allow_write_override_rows(unlanded_repo, tmp_path):
    marked = tmp_path / "marked"
    marked.mkdir()
    done = run_cli("record-keep", "--path", str(marked), "--reason", "mine")
    assert done.returncode == 0, done.stderr
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    done = run_cli("record-allow", "--path", str(allowed), "--publish", "--below-floor")
    assert done.returncode == 0, done.stderr
    overrides = gw.load_overrides()
    assert overrides[str(marked)].keep is True
    assert overrides[str(marked)].keep_reason == "mine"
    assert overrides[str(allowed)].allow_publish is True
    assert overrides[str(allowed)].allow_below_floor is True
    assert overrides[str(allowed)].allow_ignored is False
    assert gw.secrets_check_command() is None


def test_cli_list_and_apply_write_json_rows(unlanded_repo, tmp_path):
    repo = unlanded_repo
    wt, _ = unpushed_branch(repo, "feat-cli")
    age_tree(wt, 90 * 24)
    paths_file = tmp_path / "paths.txt"
    paths_file.write_text(f"{wt}\n", encoding="utf-8")
    answers_file = tmp_path / "answers.json"
    answers_file.write_text(json.dumps([{"path": str(wt), "action": "remove"}]) + "\n",
                            encoding="utf-8")
    listed = tmp_path / "listed.json"
    cli = load_pass_module()
    assert cli.main(["list", "--paths-file", str(paths_file), "--out", str(listed)]) == 0
    rows = json.loads(listed.read_text(encoding="utf-8"))
    assert rows[0]["present"] is True
    assert rows[0]["branch"] == "feat-cli"
    assert isinstance(rows[0]["size_bytes"], int)
    out = tmp_path / "out.json"
    assert cli.main(["apply", "--paths-file", str(paths_file),
                     "--answers-file", str(answers_file), "--out", str(out)]) == 0
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert rows[0]["action"] == "removed"
    assert rows[0]["branch_intact"] is True
    assert not wt.exists()
