"""land-branch.py continues a landing during which the trunk moved after the branch last took it in.

Hermetic: every repository is a throwaway clone of a throwaway bare remote under tmp_path (the
`world` fixture of the smoke gate tests), and the sandbox runner is always a stub.
"""
import subprocess
from pathlib import Path

import pytest

from lib import instruction_smoke_gate as gate
from test_instruction_smoke_gate import (  # noqa: F401 — `world` is a fixture
    commit, git, stub_runner, world,
)
from test_land_branch_smoke_gate import Counting, feature, land, land_branch, remote_main, smoke_lines
from test_land_branch_supervise import _fake_spawn, _read_state

README = Path(__file__).resolve().parents[1] / "agentctl" / "README.md"
OLD_SENTENCES = (
    "A structural refusal (exit 2, e.g. a moved tip) or a SIGKILL stops the supervisor at once, "
    "never auto-retried",
    "refusal (exit 2, e.g. a moved tip) stops the supervisor at once for a human-judged rebase, "
    "never auto-retried",
)
GIT_COMMANDS_THAT_TOUCH_NO_WORKING_TREE = {
    "rev-parse", "symbolic-ref", "merge-base", "merge-tree", "show", "commit-tree", "push", "branch",
}


def _squeezed(text):
    return " ".join(text.split())


def _conflicting_tip(world):
    """A trunk commit that edits the file the branch edited, to another text."""
    other = world.root / "other-conflict"
    subprocess.run(["git", "clone", "-q", str(world.remote), str(other)], check=True, capture_output=True)
    commit(other, {"CLAUDE.md": "rules written on the trunk\n"}, "the trunk edits the same file")
    git(other, "push", "-q", "origin", "main")
    return git(other, "rev-parse", "HEAD")


def _spy_git(monkeypatch):
    """Every git invocation the landing tool itself makes during the test."""
    calls = []
    real = land_branch._git

    def spy(args, cwd, **kwargs):
        calls.append(list(args))
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(land_branch, "_git", spy)
    return calls


def _move_trunk_at_the_push(monkeypatch, world):
    """The trunk advances the moment the landing push is attempted, so git refuses that push."""
    calls = _spy_git(monkeypatch)
    real = land_branch._git

    def push_after_the_move(args, cwd, **kwargs):
        if args[0] == "push" and len(args) == 3:
            world.advance_remote()
        return real(args, cwd, **kwargs)

    monkeypatch.setattr(land_branch, "_git", push_after_the_move)
    return calls


def _worktree_state(world):
    """HEAD, the branch, the status, the index, the reflog of HEAD and one file of the working tree."""
    return (
        git(world.work, "rev-parse", "HEAD"),
        git(world.work, "rev-parse", "feature"),
        git(world.work, "status", "--porcelain"),
        git(world.work, "ls-files", "-s"),
        git(world.work, "reflog", "--format=%H"),
        (world.work / "CLAUDE.md").read_text(encoding="utf-8"),
    )


@pytest.fixture(autouse=True)
def _records_of_the_tool_in_the_test_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _parents(world, sha):
    return git(world.work, "rev-list", "--parents", "-n", "1", sha).split()[1:]


# ── the two moments are one event: the trunk is merged and the merge is pushed ──


def test_a_trunk_that_moved_before_the_fetch_is_merged_and_the_merge_is_pushed(world, capsys):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    runner = Counting(stub_runner())

    code, out, err = land(world, capsys, runner=runner)

    assert code == 0, err
    landed = remote_main(world)
    assert _parents(world, landed) == [sha, tip]
    assert gate.is_ancestor(world.work, sha, landed)
    assert git(world.work, "show", f"{landed}:CLAUDE.md") == "new rules"
    assert git(world.work, "show", f"{landed}:docs/new.md") == "n1"
    assert git(world.work, "rev-parse", "feature") == sha
    assert runner.calls == 1 and len(smoke_lines(out)) == 1
    assert smoke_lines(out)[0].startswith(f"SMOKE: admitted {gate.short(landed)} (PASS; ran)")
    stored = gate.load_record(gate.git_common_dir(world.work), landed)
    assert stored["candidate_sha"] == landed and stored["base_sha"] == tip


def test_a_trunk_that_moves_after_the_fetch_ends_the_start_and_the_next_start_merges_it(
    world, capsys, monkeypatch,
):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    _move_trunk_at_the_push(monkeypatch, world)
    runner = Counting(stub_runner())

    code, out, err = land(world, capsys, runner=runner)

    moved_tip = remote_main(world)
    assert code == 2
    assert f"[land-branch] {land_branch.MOVED_TRUNK}" in err
    assert "nothing was pushed" in err and smoke_lines(out) != []
    assert moved_tip != sha and runner.calls == 1
    assert git(world.work, "rev-parse", "feature") == sha

    monkeypatch.undo()
    code, out, err = land(world, capsys, runner=Counting(stub_runner()))

    assert code == 0, err
    landed = remote_main(world)
    assert _parents(world, landed) == [sha, moved_tip]
    assert gate.load_record(gate.git_common_dir(world.work), landed)["base_sha"] == moved_tip


def test_a_failed_fetch_of_the_tip_is_refused_by_its_own_reason(world, capsys, monkeypatch):
    """A fetch of the tip that fails is not a trunk that moved, even when the next fetch
    would succeed: the landing says what failed, makes no second fetch, runs no gate and
    pushes nothing, as before the continuation."""
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    tip = remote_main(world)
    calls = []
    real = gate.fetch_remote_tip

    def fails_once(repo, remote, trunk):
        calls.append(trunk)
        if len(calls) == 1:
            raise gate.GateError("git fetch failed: Could not resolve host: github.com")
        return real(repo, remote, trunk)

    monkeypatch.setattr(gate, "fetch_remote_tip", fails_once)
    runner = Counting(stub_runner())

    code, out, err = land(world, capsys, runner=runner)

    assert code == 2
    assert "NOT-LANDABLE: cannot fetch the remote tip: git fetch failed: Could not resolve host" in err
    assert f"[land-branch] {land_branch.MOVED_TRUNK}" not in err
    assert calls == ["main"] and runner.calls == 0
    assert remote_main(world) == tip and git(world.work, "rev-parse", "feature") == sha


def test_a_continued_landing_is_recorded_with_the_pushed_merge_as_head_and_the_fetched_tip_as_base(
    world, capsys, monkeypatch,
):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    handed = []
    monkeypatch.setattr(land_branch, "_run_engine",
                        lambda argv: handed.append(argv) or subprocess.CompletedProcess(argv, 0))

    code, _, err = land(world, capsys, "--session", "sid", "--stage", "3", "--stage", "5",
                        runner=Counting(stub_runner()))

    assert code == 0, err
    assert [(a[a.index("--stage") + 1], a[a.index("--head") + 1], a[a.index("--base") + 1])
            for a in handed] == [("3", remote_main(world), tip), ("5", remote_main(world), tip)]


def test_the_merge_is_written_by_objects_alone_and_no_working_tree_is_touched(world, capsys, monkeypatch):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    before = _worktree_state(world)
    tip = world.advance_remote()
    calls = _spy_git(monkeypatch)

    code, out, err = land(world, capsys, runner=Counting(stub_runner()))

    assert code == 0, err
    assert ["merge-tree", "--write-tree", sha, tip] in calls
    commit_tree = next(args for args in calls if args[0] == "commit-tree")
    assert commit_tree[:2] == ["commit-tree", "--no-gpg-sign"] and commit_tree.count("-p") == 2
    assert sha in commit_tree and tip in commit_tree
    names = {args[0] for args in calls}
    assert {"merge-tree", "commit-tree"} <= names
    assert names <= GIT_COMMANDS_THAT_TOUCH_NO_WORKING_TREE
    assert _worktree_state(world) == before
    merge_line = (f"[land-branch] merged origin/main {gate.short(tip)} into 'feature' by references "
                  f"({gate.short(remote_main(world))}); the branch stays at {gate.short(sha)}")
    assert merge_line in out


def test_a_still_trunk_lands_the_branch_tip_without_a_merge(world, capsys, monkeypatch):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    calls = _spy_git(monkeypatch)

    code, _, err = land(world, capsys, runner=Counting(stub_runner()))

    assert code == 0, err
    assert remote_main(world) == sha
    assert "merge-tree" not in {args[0] for args in calls}


def test_a_local_trunk_the_branch_lacks_is_still_refused_before_any_merge(world, capsys, monkeypatch):
    feature(world, {"CLAUDE.md": "new rules\n"})
    git(world.work, "checkout", "-q", "main")
    commit(world.work, {"README.md": "the trunk moves locally\n"})
    git(world.work, "checkout", "-q", "feature")
    calls = _spy_git(monkeypatch)

    code, _, err = land(world, capsys, runner=Counting())

    assert code == 2 and "non-fast-forward" in err and "is not an ancestor of 'feature'" in err
    assert "merge-tree" not in {args[0] for args in calls}
    assert remote_main(world) == world.base


# ── the landing moves the local trunk ref only from a commit the pushed one contains ──


def _move_the_local_trunk_while_the_smoke_runs(monkeypatch, world, to=None):
    """The local trunk ref changes while the landing's gates run: to a new commit
    made on it, or, with `to`, to that commit. Returns the list that receives the
    new commit."""
    real = land_branch._smoke_gate
    made = []

    def smoke_after_the_move(*args, **kwargs):
        if to is None:
            base = git(world.work, "rev-parse", "main")
            tree = git(world.work, "rev-parse", f"{base}^{{tree}}")
            made.append(git(world.work, "commit-tree", tree, "-p", base, "-m", "a local commit on the trunk"))
            git(world.work, "update-ref", "refs/heads/main", made[0])
        else:
            git(world.work, "update-ref", "refs/heads/main", to)
        return real(*args, **kwargs)

    monkeypatch.setattr(land_branch, "_smoke_gate", smoke_after_the_move)
    return made


def test_the_local_trunk_ref_is_not_moved_away_from_a_commit_made_during_the_landing(
    world, capsys, monkeypatch,
):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    made = _move_the_local_trunk_while_the_smoke_runs(monkeypatch, world)

    code, out, err = land(world, capsys, runner=Counting(stub_runner()))

    assert remote_main(world) == sha
    assert code == 3
    assert git(world.work, "rev-parse", "main") == made[0]
    assert f"local main was not moved to {gate.short(sha)}" in err
    assert f"it is at {gate.short(made[0])} now" in err
    assert "landed" not in out


def test_the_local_trunk_ref_is_moved_when_its_new_commit_is_in_the_pushed_one(
    world, capsys, monkeypatch,
):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    _move_the_local_trunk_while_the_smoke_runs(monkeypatch, world, to=tip)

    code, out, err = land(world, capsys, runner=Counting(stub_runner()))

    assert code == 0, err
    landed = remote_main(world)
    assert _parents(world, landed) == [sha, tip]
    assert git(world.work, "rev-parse", "main") == landed


# ── the three stops ──


def test_a_trunk_that_cannot_be_merged_stops_the_landing_by_its_name(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = _conflicting_tip(world)
    runner = Counting()

    code, out, err = land(world, capsys, runner=runner)

    assert code == 2 and runner.calls == 0 and smoke_lines(out) == []
    assert f"[land-branch] STOP ({land_branch.STOP_CONFLICT}):" in err
    assert f"origin/main {gate.short(tip)}" in err and "CLAUDE.md" in err
    assert "nothing was merged or pushed" in err
    assert remote_main(world) == tip


def test_a_smoke_gate_failing_on_the_merged_tree_stops_the_landing_by_its_name(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    judged = []

    def runner(repo, candidate, root, *args, **kwargs):
        judged.append(candidate)
        return stub_runner({"canon:unchanged": gate.FAIL})(repo, candidate, root, *args, **kwargs)

    code, out, err = land(world, capsys, runner=Counting(runner))

    assert code == 2 and len(judged) == 1
    merged = judged[0]
    assert _parents(world, merged) == [git(world.work, "rev-parse", "feature"), tip]
    assert f"[land-branch] STOP ({land_branch.STOP_GATE}): {gate.short(merged)}" in err
    assert "canon:unchanged" in err and "nothing was pushed" in err
    stored = gate.load_record(gate.git_common_dir(world.work), merged)
    assert stored["result"] == gate.FAIL and stored["base_sha"] == tip
    assert remote_main(world) == tip


@pytest.mark.parametrize("attempts, starts", [(3, 3), (2, 2), (5, 5)])
def test_a_trunk_that_moves_at_every_start_stops_after_the_starts_the_option_allows(tmp_path, attempts, starts):
    moved = f"[land-branch] {land_branch.MOVED_TRUNK}: nothing was pushed"
    spawn, calls = _fake_spawn([(2, moved)] * starts)
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=attempts, retry_sleep_s=300, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 2 and len(calls) == starts
    assert "status=GAVE_UP" in _read_state(tmp_path)
    log = (tmp_path / "log").read_text(encoding="utf-8")
    assert f"[land-branch] STOP ({land_branch.STOP_MOVES}):" in log
    assert f"{starts} starts" in log and "nothing was pushed" in log


def test_the_supervisor_starts_the_landing_again_after_the_trunk_moved(tmp_path):
    spawn, calls = _fake_spawn([
        (2, f"[land-branch] {land_branch.MOVED_TRUNK}: nothing was pushed"),
        (0, "[land-branch] landed feature onto main"),
    ])
    sleeps = []

    rc = land_branch._run_supervised(
        ["--trunk", "main"], tmp_path / "state", tmp_path / "log",
        attempts=3, retry_sleep_s=300, spawn=spawn, sleep=sleeps.append,
    )

    assert rc == 0 and len(calls) == 2 and sleeps == [300]
    assert "status=LANDED" in _read_state(tmp_path)


def test_a_start_that_ends_because_the_trunk_moved_is_not_a_transient_refusal(tmp_path):
    moved = f"[land-branch] {land_branch.MOVED_TRUNK}"
    assert not land_branch._is_transient_refusal(moved)
    assert land_branch._is_moved_trunk_refusal(moved)
    assert not land_branch._is_moved_trunk_refusal("NOT-LANDABLE: non-fast-forward: main is not an ancestor")
    assert not land_branch._is_moved_trunk_refusal("")


# ── the description names the continuation and its stops ──

def _named():
    """The names the description gives to the event and to its three stops."""
    return (
        land_branch.MOVED_TRUNK,
        land_branch.STOP_CONFLICT,
        land_branch.STOP_GATE,
        land_branch.STOP_MOVES,
    )


def _help_text(capsys):
    with pytest.raises(SystemExit) as exit:
        land_branch.main(["--help"])
    assert exit.value.code == 0
    return capsys.readouterr().out


def test_the_docstring_and_the_help_name_the_continuation_and_its_three_stops(capsys):
    docstring = land_branch.__doc__
    for text in (docstring, _help_text(capsys)):
        for phrase in _named():
            assert phrase in _squeezed(text)
        for old in OLD_SENTENCES:
            assert old not in _squeezed(text)
        assert "human-judged rebase" not in text
    assert docstring.count(land_branch.MOVED_TRUNK) == 1


def test_the_manuals_landing_section_names_the_continuation_and_its_three_stops():
    section = README.read_text(encoding="utf-8").split("### Landed checks", 1)[1].split("\n## ", 1)[0]
    squeezed = _squeezed(section)
    for phrase in _named():
        assert phrase in squeezed
    for old in OLD_SENTENCES:
        assert old not in squeezed
    assert "human-judged rebase" not in section


# ── the third place: the local reference of the trunk, read before any fetch ──


def _check(world, capsys, *extra):
    code = land_branch.main(["-C", str(world.work), "--check", "--branch", "feature", *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _take_the_moved_trunk_in(world, keep_the_known_tip_current):
    """Advance the local trunk ref to the moved remote tip, with the remote-tracking
    ref either taken along (as a pull does) or held at the base (an older known tip)."""
    tip = world.advance_remote()
    git(world.work, "fetch", "-q", "origin", "main:main")
    if not keep_the_known_tip_current:
        git(world.work, "update-ref", "refs/remotes/origin/main", world.base)
    return tip


def test_the_local_trunk_ref_that_moved_is_merged_and_both_refs_read_the_pushed_merge(
    world, capsys,
):
    sha = feature(world, {"CLAUDE.md": "new rules\n"})
    tip = _take_the_moved_trunk_in(world, keep_the_known_tip_current=True)
    runner = Counting(stub_runner())

    code, out, err = land(world, capsys, runner=runner)

    assert code == 0, err
    landed = remote_main(world)
    assert _parents(world, landed) == [sha, tip]
    assert gate.is_ancestor(world.work, sha, landed)
    assert git(world.work, "rev-parse", "feature") == sha
    assert git(world.work, "rev-parse", "main") == landed
    assert git(world.work, "rev-parse", "refs/remotes/origin/main") == landed
    assert runner.calls == 1 and len(smoke_lines(out)) == 1
    assert smoke_lines(out)[0].startswith(f"SMOKE: admitted {gate.short(landed)} (PASS; ran)")
    assert f"merged origin/main {gate.short(tip)} into 'feature'" in out


def test_a_landing_decides_the_moved_local_trunk_by_the_fetched_tip_not_an_older_known_one(
    world, capsys,
):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = _take_the_moved_trunk_in(world, keep_the_known_tip_current=False)
    assert git(world.work, "rev-parse", "main") == tip
    assert git(world.work, "rev-parse", "refs/remotes/origin/main") == world.base

    code, out, err = land(world, capsys, runner=Counting(stub_runner()))

    assert code == 0, err
    landed = remote_main(world)
    assert _parents(world, landed) == [git(world.work, "rev-parse", "feature"), tip]


def test_check_names_the_merge_a_moved_local_trunk_ref_needs(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    _take_the_moved_trunk_in(world, keep_the_known_tip_current=True)

    code, out, _ = _check(world, capsys)

    assert code == 0
    assert "LANDABLE" in out and "the trunk moved" in out
    assert "merges origin/main into 'feature'" in out


def test_check_names_the_merge_of_a_tip_the_local_trunk_ref_still_lacks(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    git(world.work, "fetch", "-q", "origin")
    assert git(world.work, "rev-parse", "refs/remotes/origin/main") == tip

    code, out, _ = _check(world, capsys)

    assert code == 0
    assert "the trunk moved" in out and "merges origin/main into 'feature'" in out


def test_check_prints_the_commands_of_the_merge_it_names(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    _take_the_moved_trunk_in(world, keep_the_known_tip_current=True)

    code, out, _ = _check(world, capsys)

    assert code == 0
    merge = "<merge of origin/main into feature>"
    assert f"git push origin {merge}:main" in out
    assert f"git branch -f main {merge}" in out
    assert "git push origin feature:main" not in out

    code, out, _ = _check(world, capsys, "--remote-only")

    assert code == 0
    assert f"git push origin {merge}:main" in out
    assert "git branch -f main" not in out


def test_check_says_no_fetch_was_made_on_the_refusal_it_decides_by_the_known_tip(
    world, capsys,
):
    feature(world, {"CLAUDE.md": "new rules\n"})
    git(world.work, "fetch", "-q", "origin")
    git(world.work, "checkout", "-q", "main")
    commit(world.work, {"README.md": "the trunk moves locally\n"})
    git(world.work, "checkout", "-q", "feature")

    code, out, _ = _check(world, capsys)

    assert code == 2 and "NOT-LANDABLE" in out
    assert "non-fast-forward" in out and "is not an ancestor of 'feature'" in out
    assert "made no fetch" in out and "fetches the tip and decides again" in out
    assert remote_main(world) == world.base


def test_check_answers_a_repo_without_a_known_tip_by_the_local_trunk_ref_alone(world, capsys):
    feature(world, {"CLAUDE.md": "new rules\n"})
    git(world.work, "checkout", "-q", "main")
    commit(world.work, {"README.md": "the trunk moves locally\n"})
    git(world.work, "checkout", "-q", "feature")

    code, out, _ = _check(world, capsys)

    assert code == 2 and "NOT-LANDABLE" in out and "non-fast-forward" in out
    assert remote_main(world) == world.base


def test_a_branch_tip_the_trunk_already_contains_is_nothing_to_land(world, capsys, monkeypatch):
    feature(world, {"CLAUDE.md": "new rules\n"})
    git(world.work, "checkout", "-q", "main")
    git(world.work, "merge", "--ff-only", "-q", "feature")
    commit(world.work, {"README.md": "the trunk moves on\n"})
    git(world.work, "checkout", "-q", "feature")
    calls = _spy_git(monkeypatch)

    code, _, err = land(world, capsys, runner=Counting())

    assert code == 2 and "nothing to land" in err
    assert "non-fast-forward" not in err
    assert "merge-tree" not in {args[0] for args in calls}
    assert remote_main(world) == world.base
    code, out, _ = _check(world, capsys)
    assert code == 2 and "nothing to land" in out


def test_a_branch_with_its_own_history_is_still_refused(world, capsys, monkeypatch):
    git(world.work, "checkout", "-q", "--orphan", "feature")
    commit(world.work, {"CLAUDE.md": "own history\n"}, "own history")
    calls = _spy_git(monkeypatch)

    code, _, err = land(world, capsys, runner=Counting())

    assert code == 2 and "non-fast-forward" in err
    assert "merge-tree" not in {args[0] for args in calls}
    assert remote_main(world) == world.base


# ── the descriptions follow the continuation ──


def test_the_descriptions_no_longer_call_the_tool_fast_forward_only():
    root = Path(land_branch.__file__).resolve().parents[1]
    state = (root / "scripts" / "agentctl" / "state.py").read_text(encoding="utf-8")
    assert "land-branch.py is fast-forward only" not in state
    assert "land-branch.py merges the trunk into the branch" in state

    hook = (root / "scripts" / "hook-resolution-reminder.py").read_text(encoding="utf-8")
    assert "ref-only ff" not in hook
    assert "push/fast-forward" not in hook
    assert "DIRECT push / fast-forward" not in hook
    assert "landing-discipline.md" in hook

    leaf = (root / "memory-global" / "leaves" / "landing-discipline.md").read_text(encoding="utf-8")
    assert "fast-forward land for a repo with no distinct reviewer" not in leaf
    assert "refusing non-ff" not in leaf
    assert "(rebase / PR)" not in leaf

    row = next(line for line in (root / "scripts" / "README.md").read_text(encoding="utf-8")
               .splitlines() if line.startswith("| [land-branch.py]"))
    assert "fast-forward-only" not in row and "refuses non-fast-forward" not in row
    assert "a trunk that moved is merged" in row


def test_the_manual_names_the_three_refusals_that_remain():
    section = README.read_text(encoding="utf-8").split("### Landed checks", 1)[1].split("\n## ", 1)[0]
    squeezed = _squeezed(section)
    assert "shares no commit with the trunk" in squeezed
    assert "no reference would then hold" in squeezed
    assert "nothing to land" in squeezed
    assert "the local reference of the trunk" in squeezed
    assert "fast-forward-only" not in squeezed
