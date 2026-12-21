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


def test_a_continued_landing_is_recorded_with_the_pushed_merge_as_head_and_the_fetched_tip_as_base(
    world, capsys, monkeypatch,
):
    feature(world, {"CLAUDE.md": "new rules\n"})
    tip = world.advance_remote()
    recorded = []
    monkeypatch.setattr(
        land_branch, "_record_landing",
        lambda session, stages, head, base: recorded.append((session, tuple(stages), head, base)) or True,
    )

    code, _, err = land(world, capsys, "--session", "sid", "--stage", "3", "--stage", "5",
                         runner=Counting(stub_runner()))

    assert code == 0, err
    assert recorded == [("sid", (3, 5), remote_main(world), tip)]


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
