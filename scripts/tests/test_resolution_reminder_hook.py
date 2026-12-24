"""hook-resolution-reminder.py: branch-hygiene line wired into the
resolution-gate nudge via land-branch.py --check.

Complements test_hook_resolution_state.py (which covers resolution_gate_open()
in isolation) by exercising main() end to end for the branch-hygiene wiring.
"""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = SCRIPTS_DIR / "hook-resolution-reminder.py"


def _git_repo(path: Path, branch: str, *, commit: bool = True) -> Path:
    """Init a throwaway git repo at `path` on `branch` with one commit."""
    path.mkdir(parents=True, exist_ok=True)
    run = lambda *a: subprocess.run(["git", "-C", str(path), *a], check=True,
                                    capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t@t.t")
    run("config", "user.name", "t")
    run("checkout", "-q", "-b", branch)
    if commit:
        run("commit", "-q", "--allow-empty", "-m", "x")
    return path


def _load_module():
    spec = importlib.util.spec_from_file_location("hook_resolution_reminder", HOOK_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_state(
    state_dir: Path,
    session_id: str,
    node: str,
    resolution_passed: bool,
    *,
    delivery_worktree: str | None = None,
    repo_root: str | None = None,
) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "node": node,
        "resolution": {"passed": resolution_passed},
    }
    if delivery_worktree is not None:
        data["delivery_worktree"] = delivery_worktree
    if repo_root is not None:
        data["repo_root"] = repo_root
    (state_dir / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _run(monkeypatch, capsys, mod, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    rc = mod.main()
    return rc, capsys.readouterr().out


def _point_roots_at(monkeypatch, tmp_path: Path) -> Path:
    """The hook resolves its state file via config_root at call time from env:
    CLAUDE_AGENT_HOME is the current root, HOME the legacy fallback — point
    both into tmp so no real machine state leaks in. Returns the current
    root's state dir."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(tmp_path / "root"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return tmp_path / "root" / "agentctl" / "state"


def _arm_gate(mod, monkeypatch, tmp_path, session_id="sess-res"):
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    _write_state(state_dir, session_id, "RESOLUTION", resolution_passed=False)
    return session_id


def test_gate_open_and_landable_appends_branch_line(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: mod.BRANCH_HYGIENE_HINT)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(tmp_path)})

    assert rc == 0
    assert "[resolution-reminder]" in out
    assert mod.BRANCH_HYGIENE_HINT in out


def test_gate_open_and_not_landable_no_branch_line(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: None)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(tmp_path)})

    assert rc == 0
    assert "[resolution-reminder]" in out
    assert mod.BRANCH_HYGIENE_HINT not in out


def test_gate_open_and_land_branch_check_raises_no_crash(monkeypatch, capsys, tmp_path):
    """landable_branch_hint() itself is the boundary that swallows failures
    (see next test for an end-to-end version); here we simulate a caller-side
    surprise by making it raise, and confirm main() still doesn't crash the
    hook's always-exit-0 contract if that boundary is ever weakened."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)

    def _boom(repo_dir):
        raise RuntimeError("subprocess exploded")

    monkeypatch.setattr(mod, "landable_branch_hint", _boom)
    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({"session_id": session_id, "cwd": str(tmp_path)}))
    )

    try:
        rc = mod.main()
    except RuntimeError:
        rc = None
    out = capsys.readouterr().out

    assert rc == 0, "main() must not let a landable_branch_hint failure propagate or skip exit 0"
    assert "[resolution-reminder]" in out
    assert mod.BRANCH_HYGIENE_HINT not in out


def test_land_branch_check_actually_failing_subprocess_no_branch_line(monkeypatch, capsys, tmp_path):
    """End-to-end (no stubbing of landable_branch_hint itself): point
    LAND_BRANCH_SCRIPT at a missing file so the real subprocess call fails,
    and confirm the hook degrades silently."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod, "LAND_BRANCH_SCRIPT", tmp_path / "does-not-exist.py")

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(tmp_path)})

    assert rc == 0
    assert "[resolution-reminder]" in out
    assert mod.BRANCH_HYGIENE_HINT not in out


def test_non_gate_gratitude_path_unchanged_no_branch_line(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    _point_roots_at(monkeypatch, tmp_path)
    # Even if the check would report LANDABLE, the gratitude fallback path
    # must never invoke it.
    monkeypatch.setattr(
        mod,
        "landable_branch_hint",
        lambda repo_dir: (_ for _ in ()).throw(AssertionError("must not be called")),
    )

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": "no-state", "prompt": "thanks"})

    assert rc == 0
    assert "[resolution-reminder]" in out
    assert mod.BRANCH_HYGIENE_HINT not in out


def test_gate_closed_ordinary_prompt_no_output(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    _point_roots_at(monkeypatch, tmp_path)

    rc, out = _run(
        monkeypatch, capsys, mod, {"session_id": "no-state", "prompt": "please add a test"}
    )

    assert rc == 0
    assert out == ""


# --- unpushed_branch_hint(): detect committed-but-unpushed personal branch ---

pytestmark_git = pytest.mark.skipif(
    subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
    reason="git not available",
)


@pytestmark_git
def test_unpushed_hint_fires_on_personal_branch_with_unpushed_commit(tmp_path):
    """No upstream + a local commit on a personal branch -> nudge push."""
    mod = _load_module()
    repo = _git_repo(tmp_path / "r", "users/the0/feature")
    assert mod.unpushed_branch_hint(str(repo)) == mod.UNPUSHED_BRANCH_HINT


@pytestmark_git
def test_unpushed_hint_silent_on_shared_branch(tmp_path):
    """A trunk/shared branch name is suppressed — trunk push needs explicit
    confirmation, so we must not recommend it as a default."""
    mod = _load_module()
    for shared in ("master", "main", "trunk", "release-25.3"):
        repo = _git_repo(tmp_path / shared.replace("/", "_"), shared)
        assert mod.unpushed_branch_hint(str(repo)) is None, shared


@pytestmark_git
def test_unpushed_hint_silent_when_upstream_up_to_date(tmp_path):
    """Upstream configured and HEAD == @{u} (nothing ahead) -> no nudge."""
    mod = _load_module()
    origin = _git_repo(tmp_path / "origin", "users/the0/feat")
    # bare clone acting as remote, then a working clone tracking it
    subprocess.run(["git", "clone", "-q", "--bare", str(origin), str(tmp_path / "bare")],
                   check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "bare"), str(work)],
                   check=True, capture_output=True)
    # default branch is checked out with an upstream and is up to date
    assert mod.unpushed_branch_hint(str(work)) is None


def test_unpushed_hint_silent_on_non_git_dir(tmp_path):
    mod = _load_module()
    assert mod.unpushed_branch_hint(str(tmp_path / "not-a-repo")) is None


@pytestmark_git
def test_main_prefers_landable_over_unpushed(monkeypatch, capsys, tmp_path):
    """When the branch is cleanly landable, the land hint fires and the plain
    push hint is suppressed (landable already covers delivery)."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    repo = _git_repo(tmp_path / "r", "users/the0/feature")
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: mod.BRANCH_HYGIENE_HINT)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(repo)})

    assert rc == 0
    assert mod.BRANCH_HYGIENE_HINT in out
    assert mod.UNPUSHED_BRANCH_HINT not in out


@pytestmark_git
def test_main_unpushed_hint_when_not_landable(monkeypatch, capsys, tmp_path):
    """Not landable but unpushed commits on a personal branch -> push hint."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    repo = _git_repo(tmp_path / "r", "users/the0/feature")
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: None)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(repo)})

    assert rc == 0
    assert "[resolution-reminder]" in out
    assert mod.UNPUSHED_BRANCH_HINT in out


def test_hints_cite_landing_discipline_leaf():
    """Both delivery nudges name the landing-discipline leaf so the agent can
    load the full rule at the gate (CLAUDE.md keeps only the short pointer)."""
    mod = _load_module()
    for hint in (mod.BRANCH_HYGIENE_HINT, mod.UNPUSHED_BRANCH_HINT,
                 mod.MERGED_LEFTOVER_HINT, mod.DIRECT_PUSH_NO_PR_HINT):
        assert "memory-global/leaves/landing-discipline.md" in hint


# --- _delivery_repo_dir(): landing-probes key off the session's declared -----
# --- delivery tree (delivery_worktree, else repo_root), not the ambient cwd --

def _capture_probe_repo_dir(mod, monkeypatch, capsys, session_id, cwd):
    """Run the resolution-gate branch of main() and return the repo_dir the
    landing-probes were handed — captured by monkeypatching landable_branch_hint
    (which, like the other three probes, receives repo_dir). This is what proves
    what the probes key off, independent of any probe's own logic."""
    seen = {}
    monkeypatch.setattr(
        mod, "landable_branch_hint",
        lambda repo_dir: seen.setdefault("d", repo_dir) or None,
    )
    _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": cwd})
    return seen.get("d")


def test_probes_key_off_declared_delivery_worktree_not_cwd(monkeypatch, capsys, tmp_path):
    """A session that declares delivery_worktree makes the probes key off THAT
    tree, not the (different) session cwd — the cross-repo fix."""
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    _write_state(state_dir, "sess-dw", "RESOLUTION", resolution_passed=False,
                 delivery_worktree=str(delivery))

    assert _capture_probe_repo_dir(mod, monkeypatch, capsys, "sess-dw", str(other_cwd)) == str(delivery)


def test_probes_fall_back_to_cwd_when_no_declared_tree(monkeypatch, capsys, tmp_path):
    """No declared delivery tree (the common same-repo case) -> probes key off
    the session cwd, byte-identical to the pre-fix behavior."""
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _write_state(state_dir, "sess-none", "RESOLUTION", resolution_passed=False)

    assert _capture_probe_repo_dir(mod, monkeypatch, capsys, "sess-none", str(cwd)) == str(cwd)


def test_probes_fall_back_to_cwd_when_declared_path_missing(monkeypatch, capsys, tmp_path):
    """A declared delivery tree that does not exist on disk is ignored -> cwd."""
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _write_state(state_dir, "sess-gone", "RESOLUTION", resolution_passed=False,
                 delivery_worktree=str(tmp_path / "does-not-exist"))

    assert _capture_probe_repo_dir(mod, monkeypatch, capsys, "sess-gone", str(cwd)) == str(cwd)


def test_delivery_worktree_preferred_over_repo_root_when_both_set(monkeypatch, capsys, tmp_path):
    """Both fields set and both existing -> delivery_worktree wins (the branch
    physically lives in the worktree). Covers the plan's refutation criterion."""
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    root = tmp_path / "root_repo"
    root.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _write_state(state_dir, "sess-both", "RESOLUTION", resolution_passed=False,
                 delivery_worktree=str(delivery), repo_root=str(root))

    assert _capture_probe_repo_dir(mod, monkeypatch, capsys, "sess-both", str(cwd)) == str(delivery)


def test_repo_root_used_when_only_repo_root_set(monkeypatch, capsys, tmp_path):
    """Only repo_root declared (no delivery_worktree) and it exists -> repo_root
    is the probe target (the repo_root fallback branch)."""
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    root = tmp_path / "root_repo"
    root.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    _write_state(state_dir, "sess-root", "RESOLUTION", resolution_passed=False,
                 repo_root=str(root))

    assert _capture_probe_repo_dir(mod, monkeypatch, capsys, "sess-root", str(cwd)) == str(root)


# --- merged_leftover_hint(): merged-but-undeleted local branches ------------

def _clone_with_tracking(tmp_path: Path) -> Path:
    """A working clone whose origin/main tracking ref exists (bare origin +
    one seed commit + clone), returned ready for `merge-base` ancestry tests."""
    run = lambda *a, cwd: subprocess.run(["git", "-C", str(cwd), *a], check=True,
                                         capture_output=True)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)],
                   check=True, capture_output=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True,
                   capture_output=True)
    run("config", "user.email", "t@t.t", cwd=seed)
    run("config", "user.name", "t", cwd=seed)
    run("commit", "-q", "--allow-empty", "-m", "seed", cwd=seed)
    run("push", "-q", "origin", "main", cwd=seed)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True,
                   capture_output=True)
    run("config", "user.email", "t@t.t", cwd=clone)
    run("config", "user.name", "t", cwd=clone)
    return clone


@pytestmark_git
def test_merged_leftover_hint_names_merged_branch(tmp_path):
    """A local branch whose tip is reachable from origin/main (merged) but not
    deleted is named in the hint."""
    mod = _load_module()
    clone = _clone_with_tracking(tmp_path)
    subprocess.run(["git", "-C", str(clone), "branch", "landed-feature", "main"],
                   check=True, capture_output=True)
    hint = mod.merged_leftover_hint(str(clone))
    assert hint is not None
    assert "landed-feature" in hint
    assert "memory-global/leaves/landing-discipline.md" in hint


@pytestmark_git
def test_merged_leftover_hint_silent_when_no_leftovers(tmp_path):
    """An unmerged branch (a commit ahead of origin/main) is not flagged, and
    with no leftover branches the hint is None."""
    mod = _load_module()
    clone = _clone_with_tracking(tmp_path)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-b", "ahead"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(clone), "commit", "-q", "--allow-empty",
                    "-m", "ahead"], check=True, capture_output=True)
    assert mod.merged_leftover_hint(str(clone)) is None


@pytestmark_git
def test_merged_leftover_hint_excludes_shared_branch_names(tmp_path):
    """`main` (== origin/main tip, technically an ancestor of itself) and other
    shared names are never listed."""
    mod = _load_module()
    clone = _clone_with_tracking(tmp_path)
    # main itself is present and reachable from origin/main but must be excluded.
    assert mod.merged_leftover_hint(str(clone)) is None


def test_merged_leftover_hint_silent_on_non_git_dir(tmp_path):
    mod = _load_module()
    assert mod.merged_leftover_hint(str(tmp_path / "not-a-repo")) is None


@pytestmark_git
def test_main_emits_merged_leftover_hint_at_open_gate(tmp_path, monkeypatch, capsys):
    """End to end: at the open resolution gate, a merged leftover branch is
    surfaced independently of the landable/unpushed nudges."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    clone = _clone_with_tracking(tmp_path)
    subprocess.run(["git", "-C", str(clone), "branch", "landed-feature", "main"],
                   check=True, capture_output=True)
    # Suppress the other two nudges so we isolate the leftover hint.
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: None)
    monkeypatch.setattr(mod, "unpushed_branch_hint", lambda repo_dir: None)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(clone)})

    assert rc == 0
    assert "landed-feature" in out


# --- direct_push_no_pr_hint(): direct-push-rights -> no-PR nudge -------------

def _suppress_other_hints(mod, monkeypatch) -> None:
    monkeypatch.setattr(mod, "landable_branch_hint", lambda repo_dir: None)
    monkeypatch.setattr(mod, "unpushed_branch_hint", lambda repo_dir: None)
    monkeypatch.setattr(mod, "merged_leftover_hint", lambda repo_dir: None)


def test_direct_push_no_pr_hint_fires_for_core_repo_author(monkeypatch, capsys, tmp_path):
    """repo_dir is the Core instructions repo AND is_author() is true -> the
    anti-PR line is in stdout at the open resolution gate."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": core_repo})

    assert rc == 0
    assert mod.DIRECT_PUSH_NO_PR_HINT in out


def test_direct_push_no_pr_hint_absent_when_not_author(monkeypatch, capsys, tmp_path):
    """Core repo but is_author() is false (no direct push rights) -> no hint."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: False)
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": core_repo})

    assert rc == 0
    assert mod.DIRECT_PUSH_NO_PR_HINT not in out


def test_direct_push_no_pr_hint_fires_from_core_repo_subdirectory(monkeypatch, capsys, tmp_path):
    """cwd is a subdirectory of the Core repo (e.g. scripts/, the common case
    for a session opened there) rather than the exact repo root -> the hint
    still fires, matching how `git -C repo_dir` resolves from any subdir."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    subdir = str(mod.authority.REPO_ROOT / "scripts")

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": subdir})

    assert rc == 0
    assert mod.DIRECT_PUSH_NO_PR_HINT in out


def test_direct_push_no_pr_hint_absent_for_non_core_repo(monkeypatch, capsys, tmp_path):
    """is_author() true but repo_dir is some other path (not the Core repo)
    -> no hint, even though push rights would otherwise qualify."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    other_repo = tmp_path / "elsewhere"
    other_repo.mkdir()

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": str(other_repo)})

    assert rc == 0
    assert mod.DIRECT_PUSH_NO_PR_HINT not in out


def test_direct_push_no_pr_hint_absent_when_probe_times_out(monkeypatch, capsys, tmp_path):
    """Real is_author path (not stubbed): the git push --dry-run probe stalls
    and its subprocess raises TimeoutExpired. probe_push_capability's default
    runner must catch it and return non-zero (no direct-push rights) so the
    helper degrades to no hint and the turn is not hung — exit 0, line absent."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)

    def _stall(*a, **k):
        raise subprocess.TimeoutExpired(cmd=["git", "push", "--dry-run"], timeout=mod.GIT_TIMEOUT_SEC)

    monkeypatch.setattr(mod.subprocess, "run", _stall)
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": session_id, "cwd": core_repo})

    assert rc == 0
    assert mod.DIRECT_PUSH_NO_PR_HINT not in out


# --- PreToolUse/AskUserQuestion branch: landing-discipline judge consult -----

def _ask_payload(session_id: str, cwd: str, text: str = "Push and land now?") -> dict:
    return {
        "session_id": session_id,
        "cwd": cwd,
        "tool_name": "AskUserQuestion",
        "tool_input": {"questions": [{"question": text, "options": [{"label": text}]}]},
    }


def _deny_reason(out: str):
    if not out.strip():
        return None
    data = json.loads(out)
    return data["hookSpecificOutput"]["permissionDecisionReason"]


def test_pretooluse_decide_allows_when_tool_is_not_askuserquestion(monkeypatch, tmp_path):
    """decide()'s first early-out: a payload for some other tool must never
    reach the judge or even the resolution-gate check. This is decide()'s own
    contract -- main() only reaches decide() for a PreToolUse/AskUserQuestion
    event at all, since the hook is registered on that matcher; a Bash-shaped
    payload run through the FULL main() would instead fall into the untouched
    UserPromptSubmit body below (which keys only on session_id, not tool_name)
    and is exercised by that body's own tests elsewhere in this file."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (True, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    decision, reason = mod.decide({
        "session_id": session_id, "cwd": core_repo, "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    })

    assert (decision, reason) == ("allow", "")
    assert not called


def test_pretooluse_allows_when_resolution_gate_is_closed(monkeypatch, capsys, tmp_path):
    """No agentctl state at all -> resolution_gate_open() is False -> allow,
    judge never consulted."""
    mod = _load_module()
    _point_roots_at(monkeypatch, tmp_path)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (True, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload("no-such-session", core_repo))

    assert rc == 0
    assert out == ""
    assert not called


def test_pretooluse_allows_when_direct_push_hint_is_inactive(monkeypatch, capsys, tmp_path):
    """Gate open, but direct_push_no_pr_hint returns None (not the Core repo,
    or no push rights) -> allow, judge never consulted."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (True, ""))
    other_repo = tmp_path / "elsewhere"
    other_repo.mkdir()

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload(session_id, str(other_repo)))

    assert rc == 0
    assert out == ""
    assert not called


def test_pretooluse_denies_when_judge_confirms_pr_proposing_menu(monkeypatch, capsys, tmp_path):
    """Gate open + hint active + judge verdict True -> a PreToolUse deny JSON,
    for a menu that explicitly proposes a PR -- proving the judge's verdict
    (not a keyword prefilter) is what the deny is keyed on, since a bland ask
    text is proven to reach the SAME judge call by the sibling test just below
    (test_pretooluse_calls_judge_even_when_ask_text_carries_no_pr_vocabulary)."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: (True, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod,
                    _ask_payload(session_id, core_repo, text="Open a PR for review?"))

    assert rc == 0
    reason = _deny_reason(out)
    assert reason is not None
    assert reason == mod._LANDING_DISCIPLINE_DENY_REASON


def test_pretooluse_calls_judge_even_when_ask_text_carries_no_pr_vocabulary(monkeypatch, capsys, tmp_path):
    """Case (4) / principle.refutation: the judge is invoked even for an ask
    whose text carries NO PR/merge/review vocabulary at all -- proving no
    content-based prefilter ever short-circuits consultation. A call-tracking
    fake records the ask text it actually received and returns a compliant
    ("does not propose a PR") verdict; the result must be allow AND the judge
    must have been called with the bland text flowing all the way through."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []

    def _tracking_judge(ask_text, *a, **k):
        called.append(ask_text)
        return False, ""

    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask", _tracking_judge)
    core_repo = str(mod.authority.REPO_ROOT)
    bland_text = "Which logging level should we default to in staging?"

    rc, out = _run(monkeypatch, capsys, mod,
                    _ask_payload(session_id, core_repo, text=bland_text))

    assert rc == 0
    assert _deny_reason(out) is None
    assert called
    assert bland_text in called[0]


def test_pretooluse_allows_when_judge_says_menu_already_proposes_direct_push(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: (False, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload(session_id, core_repo))

    assert rc == 0
    assert _deny_reason(out) is None


def test_pretooluse_gate_is_escapable_not_a_wedge(monkeypatch, capsys, tmp_path):
    """Case (6) / principle.refutation: the gate denies a PR-proposing menu and
    then allows once the menu is corrected to propose a direct push instead --
    proving the gate is escapable by construction (a corrected ask converges to
    allow), not a wedge that denies every AskUserQuestion once armed."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    core_repo = str(mod.authority.REPO_ROOT)

    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: (True, ""))
    rc, out = _run(monkeypatch, capsys, mod,
                    _ask_payload(session_id, core_repo, text="Open a PR for review?"))
    assert rc == 0
    assert _deny_reason(out) == mod._LANDING_DISCIPLINE_DENY_REASON

    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: (False, ""))
    rc, out = _run(monkeypatch, capsys, mod,
                    _ask_payload(session_id, core_repo, text="Push the commit directly to main now?"))
    assert rc == 0
    assert _deny_reason(out) is None


def test_pretooluse_allows_when_judge_raises(monkeypatch, capsys, tmp_path):
    """The judge call blows up (e.g. a subprocess/runner exception) -> decide()
    propagates, main()'s outer try/except catches it, logs to the ledger as
    discarded, and still returns 0 with no deny emitted -- fail-open."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)

    def _boom(*a, **k):
        raise RuntimeError("subprocess exploded")

    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask", _boom)
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload(session_id, core_repo))

    assert rc == 0
    assert _deny_reason(out) is None


def test_pretooluse_child_env_guard_short_circuits_before_any_judge_call(monkeypatch, capsys, tmp_path):
    """AGENTCTL_JUDGE_CHILD set (this hook invocation is itself a judge
    subprocess's own sandboxed child) -> main() returns 0 immediately, before
    even parsing stdin, so the judge is never re-entered from its own call."""
    mod = _load_module()
    session_id = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (True, ""))
    monkeypatch.setenv(mod.JUDGE_CHILD_ENV_VAR, "1")
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload(session_id, core_repo))

    assert rc == 0
    assert out == ""
    assert not called


# --- landing moment: VERIFYING with every stage PASSED, before verify-final --
# Assertions run on the imported module's joined constants and on captured
# printed output, never on source lines (a string split across adjacent
# literals is invisible to a line grep).

def _write_stages_state(state_dir: Path, session_id: str, node: str, statuses: list[str]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "node": node,
        "resolution": {"passed": False},
        "stages": [{"outcome": {"status": st}} for st in statuses],
    }
    (state_dir / f"{session_id}.json").write_text(json.dumps(data), encoding="utf-8")


def _arm_landing(mod, monkeypatch, tmp_path, session_id="sess-land", statuses=("PASSED", "PASSED")):
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    _write_stages_state(state_dir, session_id, "VERIFYING", list(statuses))
    return session_id


def test_landing_pending_true_at_verifying_all_passed(monkeypatch, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path)
    assert mod.landing_pending(sid) is True


def test_waived_landing_still_verifies_without_vcs_hints_or_pr_menu_judge(monkeypatch, tmp_path, capsys):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path, statuses=("PASSED", "SKIPPED"))
    assert mod.landing_pending(sid)
    state = mod.config_root.resolve_agentctl_state_file(sid)
    data = json.loads(state.read_text())
    data["landing_waiver"] = "local analysis only"
    probes = []
    monkeypatch.setattr(mod, "direct_push_no_pr_hint", lambda repo: probes.append(repo))
    for node in ("VERIFYING", "RESOLUTION"):
        data["node"] = node
        state.write_text(json.dumps(data))
        rc, out = _run(monkeypatch, capsys, mod, {"session_id": sid, "cwd": str(tmp_path)})
        assert rc == 0 and "[resolution-reminder]" in out
        assert ("verify-final" if node == "VERIFYING" else mod.RESOLUTION_ASK_MARKER) in out
        assert mod.decide(_ask_payload(sid, str(tmp_path))) == ("allow", "")
        assert not probes


def test_landing_pending_false_with_a_pending_stage(monkeypatch, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path, statuses=("PASSED", "PENDING"))
    assert mod.landing_pending(sid) is False


def test_landing_pending_false_at_resolution_and_executing(monkeypatch, tmp_path):
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    _write_stages_state(state_dir, "s-res", "RESOLUTION", ["PASSED"])
    _write_stages_state(state_dir, "s-exe", "EXECUTING", ["PASSED"])
    assert mod.landing_pending("s-res") is False
    assert mod.landing_pending("s-exe") is False


def test_landing_pending_false_on_missing_state_or_empty_session(monkeypatch, tmp_path):
    mod = _load_module()
    _point_roots_at(monkeypatch, tmp_path)
    assert mod.landing_pending("no-such-session") is False
    assert mod.landing_pending("") is False


def test_hint_constants_say_before_the_resolution_ask_not_same():
    mod = _load_module()
    for hint in (mod.BRANCH_HYGIENE_HINT, mod.UNPUSHED_BRANCH_HINT,
                 mod.LANDING_PENDING_MESSAGE, mod.PARKED_GATE_MESSAGE):
        assert "before the resolution AskUserQuestion" in hint
        assert "SAME resolution AskUserQuestion" not in hint


def test_parked_message_names_rating_leaf_and_marker():
    mod = _load_module()
    assert "quality rating" in mod.PARKED_GATE_MESSAGE
    assert "quality-regression-investigation" in mod.PARKED_GATE_MESSAGE
    assert mod.RESOLUTION_ASK_MARKER in mod.PARKED_GATE_MESSAGE
    assert mod.RESOLUTION_ASK_MARKER in mod.LANDING_PENDING_MESSAGE


def test_marker_is_the_engine_constant():
    from agentctl.state import RESOLUTION_ASK_MARKER
    assert _load_module().RESOLUTION_ASK_MARKER == RESOLUTION_ASK_MARKER


def test_main_prints_landing_message_at_landing_moment(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod, "direct_push_no_pr_hint", lambda repo_dir: None)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": sid, "cwd": str(tmp_path)})

    assert rc == 0
    assert mod.LANDING_PENDING_MESSAGE in out
    assert mod.PARKED_GATE_MESSAGE not in out
    assert "SAME resolution AskUserQuestion" not in out


def test_main_prints_parked_message_at_resolution_gate(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    sid = _arm_gate(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod, "direct_push_no_pr_hint", lambda repo_dir: None)

    rc, out = _run(monkeypatch, capsys, mod, {"session_id": sid, "cwd": str(tmp_path)})

    assert rc == 0
    assert mod.PARKED_GATE_MESSAGE in out
    assert mod.LANDING_PENDING_MESSAGE not in out


def test_main_hints_follow_landing_message(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path)
    _suppress_other_hints(mod, monkeypatch)
    monkeypatch.setattr(mod, "direct_push_no_pr_hint", lambda repo_dir: None)
    monkeypatch.setattr(mod, "unpushed_branch_hint", lambda repo_dir: mod.UNPUSHED_BRANCH_HINT)

    _, out = _run(monkeypatch, capsys, mod, {"session_id": sid, "cwd": str(tmp_path)})

    assert out.index(mod.LANDING_PENDING_MESSAGE) < out.index(mod.UNPUSHED_BRANCH_HINT)


def test_judge_consulted_at_verifying_all_passed(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (False, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload(sid, core_repo))

    assert rc == 0
    assert called == [1]


def test_judge_denies_pr_menu_at_landing_moment(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    sid = _arm_landing(mod, monkeypatch, tmp_path)
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: (True, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    _, out = _run(monkeypatch, capsys, mod, _ask_payload(sid, core_repo, text="Open a PR?"))

    assert _deny_reason(out) == mod._LANDING_DISCIPLINE_DENY_REASON


def test_judge_not_consulted_mid_execution(monkeypatch, capsys, tmp_path):
    mod = _load_module()
    state_dir = _point_roots_at(monkeypatch, tmp_path)
    _write_stages_state(state_dir, "s-exe", "EXECUTING", ["PASSED", "PENDING"])
    monkeypatch.setattr(mod.authority, "is_author", lambda *a, **k: True)
    called = []
    monkeypatch.setattr(mod._advisor, "judge_landing_discipline_ask",
                         lambda *a, **k: called.append(1) or (True, ""))
    core_repo = str(mod.authority.REPO_ROOT)

    rc, out = _run(monkeypatch, capsys, mod, _ask_payload("s-exe", core_repo))

    assert rc == 0
    assert out == ""
    assert not called


def test_hook_wiring_description_covers_landing_moment():
    from lib import hook_wiring
    note = dict(hook_wiring.GATE_BEARING_HOOKS)["hook-resolution-reminder.py"]
    assert "while the resolution gate is open" not in note
    assert "landing is pending" in note
