"""Tests for hook-guard-canon-readonly.py — deny edits/commits anywhere in canon:
the serving/PRIMARY Core checkout (on ANY branch) plus any machine-local
canon-roots entry (scripts/lib/config_root.canon_roots_file()).

Hermetic: every repo is a local `git init` in tmp_path; the hook is invoked as a
subprocess with a JSON payload on stdin (mirrors test_hook_instructions_refresh.py).
CLAUDE_INSTRUCTIONS_REPO points the hook at the fixture "core" repo; CLAUDE_CANON_ROOTS_FILE
seeds the extra canon-roots source for the tests that exercise it.

Covers: primary-canon deny on main AND off-main, deny for git-commit, deny for
memory-global/ writes (the dropped exemption), canon-roots-file deny + sibling-
path allow, symlink realpath-normalization both directions, and the fail-open
ALLOW cases — linked worktree, path outside canon, non-git path, /tmp, personal
auto-memory, ref-only/pull git commands, a missing canon-roots file, and
malformed stdin.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = SCRIPTS_DIR / "hook-guard-canon-readonly.py"

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(*args, cwd, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env={**os.environ, **GIT_ENV},
        check=check,
        capture_output=True,
        text=True,
    )


def make_core(tmp_path: Path) -> Path:
    """A fresh git repo on `main` with a scripts/ dir and a memory-global/ leaf."""
    core = tmp_path / "core"
    core.mkdir()
    git("init", "--quiet", "-b", "main", ".", cwd=core)
    (core / "README.md").write_text("seed\n")
    (core / "scripts").mkdir()
    (core / "scripts" / "existing.py").write_text("x = 1\n")
    leaves = core / "memory-global" / "leaves"
    leaves.mkdir(parents=True)
    (leaves / "note.md").write_text("leaf\n")
    git("add", "-A", cwd=core)
    git("commit", "--quiet", "-m", "seed", cwd=core)
    return core


def off_branch(core: Path, name: str = "feat/x") -> None:
    git("switch", "--quiet", "-c", name, cwd=core)


def run_hook(core: "Path | str", payload: dict, extra_env: "dict | None" = None) -> subprocess.CompletedProcess:
    env = {**os.environ, **GIT_ENV, "CLAUDE_INSTRUCTIONS_REPO": str(core)}
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(payload),
        env=env,
        capture_output=True,
        text=True,
    )


def _denied(proc: subprocess.CompletedProcess) -> bool:
    return proc.returncode == 0 and '"permissionDecision": "deny"' in proc.stdout


def _allowed(proc: subprocess.CompletedProcess) -> bool:
    return proc.returncode == 0 and proc.stdout.strip() == ""


# --- primary Core checkout: deny on ANY branch (no more off-main-only check) ---

def test_primary_offmain_edit_denies(tmp_path):
    core = make_core(tmp_path)
    off_branch(core)
    proc = run_hook(core, {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(core / "scripts" / "existing.py")},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert "session-isolate.sh" in proc.stdout


def test_primary_on_main_edit_denies(tmp_path):
    core = make_core(tmp_path)  # stays on main
    proc = run_hook(core, {
        "tool_name": "Write",
        "tool_input": {"file_path": str(core / "scripts" / "new_file.py")},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_bash_git_commit_on_main_denies(tmp_path):
    core = make_core(tmp_path)  # stays on main
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_bash_git_commit_offmain_denies(tmp_path):
    core = make_core(tmp_path)
    off_branch(core)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_detached_head_denies(tmp_path):
    core = make_core(tmp_path)
    git("checkout", "--quiet", "--detach", "HEAD", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(core / "scripts" / "existing.py")},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


# --- the dropped memory-global/ exemption: now denied like everything else ---

def test_memory_global_write_denies(tmp_path):
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Write",
        "tool_input": {"file_path": str(core / "memory-global" / "leaves" / "new-leaf.md")},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


# --- fail-open ALLOW cases around the primary-Core check ---

def test_linked_worktree_edit_allows(tmp_path):
    core = make_core(tmp_path)
    off_branch(core)
    wt = tmp_path / "wt"
    git("worktree", "add", "-b", "wt-branch", str(wt), "main", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(wt / "scripts" / "existing.py")},
        "cwd": str(wt),
    })
    assert _allowed(proc), proc.stdout


def test_bash_git_commit_cd_redirect_into_worktree_allows(tmp_path):
    """cwd-reset case: the harness reports payload cwd = primary core, but the
    command itself `cd`s into a linked worktree before committing — the commit's
    real target is the worktree, which must be ALLOWED."""
    core = make_core(tmp_path)
    wt = tmp_path / "wt"
    git("worktree", "add", "-b", "wt-branch", str(wt), "main", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": f"cd {wt} && git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_bash_git_commit_dash_c_into_worktree_allows(tmp_path):
    """Same cwd-reset case via `git -C <worktree> commit` instead of a leading cd."""
    core = make_core(tmp_path)
    wt = tmp_path / "wt"
    git("worktree", "add", "-b", "wt-branch", str(wt), "main", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": f"git -C {wt} commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_bash_bare_git_commit_no_redirect_still_denies(tmp_path):
    """No redirect at all — payload cwd = primary core is the real target, so the
    deny must survive the new redirect-resolution logic unchanged."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_bash_non_commit_git_command_with_cd_redirect_allows(tmp_path):
    """A cd-redirected non-commit git command was already allowed (not a `git
    commit`) and must stay allowed after the redirect-resolution change."""
    core = make_core(tmp_path)
    wt = tmp_path / "wt"
    git("worktree", "add", "-b", "wt-branch", str(wt), "main", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": f"cd {wt} && git status"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_bash_unrelated_dash_c_before_bare_commit_still_denies(tmp_path):
    """A `-C <dir>` earlier in the chain that belongs to a DIFFERENT git
    invocation must not be misattributed to the later, unredirected `git
    commit` — that commit still targets payload cwd (primary core) and must
    still be denied."""
    core = make_core(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    git("init", "--quiet", "-b", "main", ".", cwd=other)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": f"git -C {other} status && git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_file_outside_core_repo_allows(tmp_path):
    core = make_core(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    git("init", "--quiet", "-b", "main", ".", cwd=other)
    (other / "f.py").write_text("y\n")
    git("add", "-A", cwd=other)
    git("commit", "--quiet", "-m", "s", cwd=other)
    proc = run_hook(core, {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(other / "f.py")},
        "cwd": str(other),
    })
    assert _allowed(proc), proc.stdout


def test_non_git_path_allows(tmp_path):
    core = make_core(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    proc = run_hook(core, {
        "tool_name": "Write",
        "tool_input": {"file_path": str(plain / "z.txt")},
        "cwd": str(plain),
    })
    assert _allowed(proc), proc.stdout


def test_bash_unrelated_mentioning_git_commit_allows(tmp_path):
    core = make_core(tmp_path)
    for cmd in ('echo "run git commit later"', 'git log --grep="git commit"'):
        proc = run_hook(core, {
            "tool_name": "Bash",
            "tool_input": {"command": cmd},
            "cwd": str(core),
        })
        assert _allowed(proc), f"{cmd!r}: {proc.stdout}"


def test_bash_heredoc_body_mentioning_git_commit_allows(tmp_path):
    """A here-document BODY is data. `_is_git_commit` tokenizes the raw command,
    so before the body stripper a commit message being written to /tmp read as a
    commit in canon — the second consumer of the same `shlex` defect, and the
    reason the strip happens at the Bash entry point rather than inside the
    write-verb scanner alone."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "cat > /tmp/msg.txt <<'EOF'\nthen run git commit -m fix\nEOF"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_bash_heredoc_body_with_real_commit_after_still_denies(tmp_path):
    """Non-widening on the commit consumer: a genuine `git commit` outside the
    body is command-line text and survives body removal."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "cat <<'EOF' > /tmp/m.txt\nbody\nEOF\ngit commit -m x"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout


def test_git_pull_allows(tmp_path):
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git pull --ff-only"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_sync_instructions_repo_pull_allows(tmp_path):
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "scripts/sync-instructions-repo.sh pull"},
        "cwd": str(core),
    })
    assert _allowed(proc), proc.stdout


def test_ref_only_git_commands_allow(tmp_path):
    core = make_core(tmp_path)
    for cmd in ("git merge --ff-only origin/main", "git update-ref refs/heads/main HEAD"):
        proc = run_hook(core, {
            "tool_name": "Bash",
            "tool_input": {"command": cmd},
            "cwd": str(core),
        })
        assert _allowed(proc), f"{cmd!r}: {proc.stdout}"


def test_tmp_path_allows(tmp_path):
    core = make_core(tmp_path)
    target = Path("/tmp") / "claude-canon-readonly-test.txt"
    try:
        proc = run_hook(core, {
            "tool_name": "Write",
            "tool_input": {"file_path": str(target)},
            "cwd": "/tmp",
        })
        assert _allowed(proc), proc.stdout
    finally:
        target.unlink(missing_ok=True)


def test_personal_automemory_path_allows(tmp_path):
    core = make_core(tmp_path)
    mem = tmp_path / "home" / ".claude-agent" / "projects" / "somehash" / "memory" / "MEMORY.md"
    mem.parent.mkdir(parents=True)
    mem.write_text("note\n")
    proc = run_hook(core, {
        "tool_name": "Write",
        "tool_input": {"file_path": str(mem)},
        "cwd": str(mem.parent),
    })
    assert _allowed(proc), proc.stdout


# --- canon-roots file: an org-neutral, machine-local extra canon source ---

def _no_primary_core(tmp_path: Path) -> Path:
    """A CLAUDE_INSTRUCTIONS_REPO value that will never match any target_dir in
    these canon-roots tests, isolating them to _under_registered_canon alone."""
    return tmp_path / "no-such-core"


def test_canon_roots_file_edit_denies(tmp_path):
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    (anchor / "doc.md").write_text("x\n")
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")
    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(anchor / "doc.md")},
        "cwd": str(anchor),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _denied(proc), proc.stdout
    assert "session-isolate.sh" in proc.stdout


def test_canon_roots_sibling_path_allows(tmp_path):
    """A path that shares anchor's string prefix but is NOT a path-part
    descendant (e.g. a second mount named similarly) must not be caught by a
    naive startswith without a separator check."""
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    sibling = tmp_path / "canon-mirror-sibling"
    sibling.mkdir()
    (sibling / "f.py").write_text("y\n")
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")
    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(sibling / "f.py")},
        "cwd": str(sibling),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _allowed(proc), proc.stdout


def test_missing_canon_roots_file_does_not_raise(tmp_path):
    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(tmp_path / "somewhere" / "f.py")},
        "cwd": str(tmp_path),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(tmp_path / "does-not-exist.local")})
    assert _allowed(proc), proc.stdout


# --- `~`-spelled Bash writes: the lexer's `expanduser` fix makes this guard STRICTER
# too (measured in test_bash_write_targets.py's closing comment), but none of the 34 rows
# above notice -- every one of them still passes with `expanduser` removed from `_abs`.
# These two pin the behaviour so a regression to the pre-fix lexer fails HERE, in the
# language of the consumer whose deny is what actually keeps a `~`-spelled write out of a
# registered canon root.

def test_bash_tilde_spelled_write_into_canon_roots_file_denies(tmp_path, monkeypatch):
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    (anchor / "doc.md").write_text("x\n")
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")

    monkeypatch.setenv("HOME", str(tmp_path))
    outside = tmp_path / "outside"
    outside.mkdir()

    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Bash",
        "tool_input": {"command": "cp evil.md ~/canon-mirror/doc.md"},
        "cwd": str(outside),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _denied(proc), proc.stdout


def test_bash_tilde_spelled_write_outside_canon_allows(tmp_path, monkeypatch):
    """Control for the row above: same fake HOME, same `~` spelling, but the expanded
    target does not land under any registered canon root."""
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")

    monkeypatch.setenv("HOME", str(tmp_path))
    outside = tmp_path / "outside"
    outside.mkdir()

    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Bash",
        "tool_input": {"command": "cp evil.md ~/outside-of-canon.md"},
        "cwd": str(outside),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _allowed(proc), proc.stdout


# --- symlinks: realpath both sides, so resolution decides, not the literal path ---

def test_symlink_into_canon_denies(tmp_path):
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    (anchor / "real.md").write_text("x\n")
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")

    outside = tmp_path / "outside"
    outside.mkdir()
    link = outside / "link.md"
    link.symlink_to(anchor / "real.md")

    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(link)},
        "cwd": str(outside),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _denied(proc), proc.stdout


def test_symlink_outside_canon_allows(tmp_path):
    anchor = tmp_path / "canon-mirror"
    anchor.mkdir()
    roots_file = tmp_path / "canon-roots.local"
    roots_file.write_text(f"{anchor}\n")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "real.md").write_text("y\n")
    link = anchor / "link.md"  # literal location is inside the anchor...
    link.symlink_to(outside / "real.md")  # ...but resolves outside it

    proc = run_hook(_no_primary_core(tmp_path), {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(link)},
        "cwd": str(anchor),
    }, extra_env={"CLAUDE_CANON_ROOTS_FILE": str(roots_file)})
    assert _allowed(proc), proc.stdout


def test_malformed_stdin_allows(tmp_path):
    core = make_core(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input="not json",
        env={**os.environ, **GIT_ENV, "CLAUDE_INSTRUCTIONS_REPO": str(core)},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


def test_missing_command_denies_from_a_deleted_directory(tmp_path):
    core = make_core(tmp_path)
    gone = tmp_path / "gone"
    gone.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", "import os, sys; os.rmdir(os.getcwd()); os.execv(sys.executable, sys.argv[1:])",
         sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {}}),
        cwd=gone,
        env={**os.environ, **GIT_ENV, "CLAUDE_INSTRUCTIONS_REPO": str(core)},
        capture_output=True,
        text=True,
    )
    assert _denied(proc), proc.stdout + proc.stderr


@pytest.mark.parametrize("command", ["git commit -m x", "echo hi > a.py"])
def test_relative_cwd_allows(tmp_path, command):
    core = make_core(tmp_path)
    proc = run_hook(core, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "work"})
    assert _allowed(proc), proc.stdout + proc.stderr


# --- #44 residual: the bare-`git commit`-under-cwd-reset deny is CORRECT -------
#
# Verdict, procedure and the falsified alternative:
# docs/decisions/canon-guard-bare-commit-verdict.md.


def test_bare_commit_from_canon_cwd_cannot_reach_worktree_index(tmp_path):
    """The premise the #44 verdict rests on, pinned so it breaks loudly if git's
    worktree-index behaviour ever changes: a linked worktree keeps a SEPARATE
    index, so a bare commit whose process cwd is the primary checkout cannot
    commit the worktree's staged content. It commits canon's index, or nothing."""
    core = make_core(tmp_path)
    wt = tmp_path / "wt"
    git("worktree", "add", "--quiet", "-b", "wt-branch", str(wt), "main", cwd=core)

    (wt / "README.md").write_text("worktree edit\n")
    git("add", "README.md", cwd=wt)

    core_index = git("rev-parse", "--git-path", "index", cwd=core).stdout.strip()
    wt_index = git("rev-parse", "--git-path", "index", cwd=wt).stdout.strip()
    assert core_index != wt_index, (core_index, wt_index)

    # The worktree's staged path is invisible from canon's cwd...
    assert git("diff", "--cached", "--name-only", cwd=wt).stdout.split() == ["README.md"]
    assert git("diff", "--cached", "--name-only", cwd=core).stdout.strip() == ""

    # ...so a bare commit there commits nothing, and leaves the worktree pending.
    head_before = git("rev-parse", "HEAD", cwd=core).stdout.strip()
    proc = git("commit", "-m", "bare", cwd=core, check=False)
    assert proc.returncode != 0, proc.stdout
    assert "nothing to commit" in proc.stdout
    assert git("rev-parse", "HEAD", cwd=core).stdout.strip() == head_before
    assert git("diff", "--cached", "--name-only", cwd=wt).stdout.split() == ["README.md"]

    # With canon's OWN index non-empty the same command lands a real canon commit —
    # which is exactly what the guard's deny prevents.
    (core / "g.txt").write_text("canon edit\n")
    git("add", "g.txt", cwd=core)
    git("commit", "--quiet", "-m", "canon", cwd=core)
    assert git("rev-parse", "HEAD", cwd=core).stdout.strip() != head_before
    assert git("rev-parse", "HEAD", cwd=wt).stdout.strip() == head_before

    # And the signal #44's "Proposed" section wanted to key on points at canon.
    assert git("rev-parse", "--show-toplevel", cwd=core).stdout.strip() == str(core.resolve())


def test_bash_bare_git_commit_deny_names_the_addressed_command(tmp_path):
    """The deny stays (it is correct); what changed is that it now states the cause
    and names the command that works, instead of offering isolation advice to a
    session that is already isolated."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert "git -C " in proc.stdout
    assert "SEPARATE index" in proc.stdout
    assert "does not persist between tool calls" in proc.stdout


def test_bash_git_commit_deny_names_the_repos_linked_worktree(tmp_path):
    """When the repo has exactly one linked worktree, the message spells out the
    corrective command with its real path — the whole point of the fix."""
    core = make_core(tmp_path)
    wt = tmp_path / "wt"
    git("worktree", "add", "--quiet", "-b", "wt-branch", str(wt), "main", cwd=core)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert f"git -C {wt} commit" in proc.stdout


def test_bash_git_commit_deny_truncates_a_long_worktree_list(tmp_path):
    """With more linked worktrees than the message shows, the list is truncated and
    SAYS SO. A silently-cut list reads as exhaustive, so a reader whose worktree fell
    off the end concludes it does not exist — the exact wrong-conclusion this deny
    message exists to prevent."""
    core = make_core(tmp_path)
    made = []
    for i in range(7):
        wt = tmp_path / f"wt{i}"
        git("worktree", "add", "--quiet", "-b", f"wt-branch-{i}", str(wt), "main", cwd=core)
        made.append(wt)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert "+2 more" in proc.stdout
    # Which five are shown is git's listing order, not ours; that exactly five are is ours.
    assert sum(str(wt) in proc.stdout for wt in made) == 5, proc.stdout


def test_bash_git_commit_deny_without_worktree_points_at_isolation(tmp_path):
    """No linked worktree to name — the message falls back to making one, and still
    carries the addressed form so the reader knows what shape the fix takes."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m 'wip'"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert "session-isolate.sh" in proc.stdout
    assert "git -C <worktree> commit" in proc.stdout


def test_non_commit_canon_write_keeps_the_generic_deny(tmp_path):
    """Non-widening on the message split: only the commit path got the new text.
    An in-place write into canon still gets the isolation message, unchanged."""
    core = make_core(tmp_path)
    proc = run_hook(core, {
        "tool_name": "Bash",
        "tool_input": {"command": f"tee {core / 'scripts' / 'existing.py'}"},
        "cwd": str(core),
    })
    assert _denied(proc), proc.stdout
    assert "session-isolate.sh" in proc.stdout
    assert "SEPARATE index" not in proc.stdout
