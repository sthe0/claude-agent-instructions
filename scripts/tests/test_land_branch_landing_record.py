"""The landing tool writes one record for each start of a landing and hands the complete record
to the engine.

The real tool runs in both of its forms, started through ``netns_process`` into the namespace,
on a temporary repository with a bare remote on local disk. Nothing is stubbed inside the tool:
what happens between two attempts and at the moment of the push is made to happen by a pre-push
hook of the repository. The engine is a stand-in that the tool runs in place of the engine's
command; one test runs the real engine.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import netns_process  # noqa: E402
from test_land_branch import _isolated_home, _seed_landed_session  # noqa: E402

TOOL = Path(__file__).resolve().parent.parent / "land-branch.py"
STATE = "XDG_STATE_HOME"
ENGINE_SEAM = "LAND_BRANCH_ENGINE_CLI"
FREE_SPACE_SEAM = "LAND_BRANCH_FREE_SPACE_FILE"
RECORD_LINE = re.compile(r"\[land-branch\] landing record (\S+)")
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
}

STAND_IN = '''import hashlib, json, os, sys
from pathlib import Path
args = sys.argv[1:]
path = Path(args[args.index("--landing-record") + 1])
with open(os.environ["STAND_IN_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps([args, hashlib.sha256(path.read_bytes()).hexdigest()]) + "\\n")
sys.exit(1 if args[args.index("--stage") + 1] in os.environ["REFUSED_STAGES"].split() else 0)
'''


def _git(*args, cwd, check=True):
    return subprocess.run(["git", *args], cwd=str(cwd), check=check,
                          env={**os.environ, **GIT_ENV}, capture_output=True, text=True)


@pytest.fixture
def world(tmp_path):
    """A clone with a branch pushed to a bare origin, and a state directory of its own."""
    netns_process.require()
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    _git("init", "--quiet", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    _git("clone", "--quiet", str(origin), str(clone), cwd=tmp_path)
    (clone / "README.md").write_text("seed\n")
    _git("add", "README.md", cwd=clone)
    _git("commit", "--quiet", "-m", "seed", cwd=clone)
    _git("push", "--quiet", "origin", "main", cwd=clone)
    _git("pull", "--quiet", "origin", "main", cwd=clone)
    _git("checkout", "--quiet", "-b", "feature", cwd=clone)
    (clone / "feature.txt").write_text("work\n")
    _git("add", "feature.txt", cwd=clone)
    _git("commit", "--quiet", "-m", "feature", cwd=clone)
    sha = _git("rev-parse", "HEAD", cwd=clone).stdout.strip()
    _git("push", "--quiet", "-u", "origin", "feature", cwd=clone)
    return SimpleNamespace(root=tmp_path, origin=origin, clone=clone, sha=sha, state=tmp_path / "state")


def start(world, *arguments, env=None):
    """One start of the landing in the form without the supervisor."""
    return netns_process.run(
        [sys.executable, str(TOOL), "-C", str(world.clone), *arguments],
        env={**os.environ, **GIT_ENV, STATE: str(world.state), **(env or {})},
        capture_output=True, text=True, timeout=180,
    )


def launch(world, *arguments, env=None, with_branch_argument=True):
    """The launcher of the form with the supervisor, started on the branch of the clone and of
    the origin, renamed to a name this start alone has; returns the launch and that name once
    the supervisor has ended. The name is of each start's own because the supervisor writes its
    status and output into files named after the branch in the shared temporary directory, and
    the same test runs from a copy of the scripts and in other sessions: with one name for
    all, a start can remove the file another waits on or end that wait on a status not its
    own. The files of the start are removed once the supervisor has ended. The branch is named
    in --branch unless `with_branch_argument` is false."""
    branch = f"branch-{uuid4().hex[:8]}"
    _git("branch", "-m", "feature", branch, cwd=world.clone)
    _git("branch", "-m", "feature", branch, cwd=world.origin)
    state_file = Path(f"/tmp/land-{branch}.state")
    result = netns_process.run(
        [sys.executable, str(TOOL), "-C", str(world.clone), "--supervise",
         "--supervise-retry-sleep", "1",
         *(("--branch", branch) if with_branch_argument else ()), *arguments],
        env={**os.environ, **GIT_ENV, STATE: str(world.state), **(env or {})},
        capture_output=True, text=True, timeout=180,
    )
    _wait_for_the_supervisor(state_file)
    state_file.unlink()
    state_file.with_suffix(".log").unlink()
    return result, branch


def _wait_for_the_supervisor(state_file: Path):
    """Wait until the supervisor has written a status that ends its work and has ended: the
    handover of the record and the removal of the branch come after that status and before
    its end."""
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        match = re.search(r"status=(\w+) supervisor_pid=(\d+)", state_file.read_text() if state_file.exists() else "")
        if match and match[1] in ("LANDED", "FAILED", "GAVE_UP") and _ended(match[2]):
            return
        time.sleep(0.2)
    pytest.fail(f"the supervisor did not end: {state_file.read_text() if state_file.exists() else 'no state'}")


def _ended(pid: str) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1].startswith("Z")
    except (FileNotFoundError, ProcessLookupError):
        return True


def _hook_at_the_push(world, *body: str):
    """Lines the repository's pre-push hook runs before the landing push is made."""
    hook = world.clone / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\n" + "\n".join(body) + "\nexit 0\n")
    hook.chmod(0o755)


def _record_of(result) -> tuple[Path, list[dict]]:
    match = RECORD_LINE.search(result.stdout)
    assert match, f"no record path printed:\n{result.stdout}\n{result.stderr}"
    return Path(match[1]), json_lines(Path(match[1]))


def json_lines(path: Path) -> list[dict]:
    """The lines of a record, read as each line's object."""
    assert path.is_file(), f"no record at {path}"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines, f"the record {path} is empty"
    return [json.loads(line) for line in lines]


def _of_kind(lines: list[dict], kind: str) -> list[dict]:
    return [line for line in lines if line["kind"] == kind]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _engine_stand_in(world, refused: str = "") -> dict:
    """A stand-in for the engine's command: it logs the arguments it received with the digest of
    the record, and refuses the record for the stages named."""
    script = world.root / "engine.py"
    script.write_text(STAND_IN)
    return {ENGINE_SEAM: str(script), "STAND_IN_LOG": str(world.root / "engine.log"),
            "REFUSED_STAGES": refused}


def _calls(world) -> list:
    return [json.loads(line) for line in (world.root / "engine.log").read_text().splitlines()]


def _remote_branches(world) -> str:
    return _git("branch", "--list", cwd=world.origin).stdout


def test_a_start_in_the_plain_form_writes_one_record_holding_the_options(world):
    result = start(world, "--branch", "feature", "--keep-branch", "--smoke-timeout", "120")

    assert result.returncode == 0, result.stderr
    path, lines = _record_of(result)
    assert path.is_relative_to(world.state / "land-branch" / "records" / "feature")
    assert [line["kind"] for line in lines] == ["start", "attempt_start", "pushed", "attempt_end", "end"]
    options = lines[0]["options"]
    assert (options["branch"], options["keep_branch"], options["smoke_timeout"], options["check"]) == (
        "feature", True, 120, False)


def test_an_attempt_holds_its_times_its_exit_code_its_free_space_and_its_printed_lines(world):
    _, lines = _record_of(start(world, "--branch", "feature"))

    began, ended = lines[1], _of_kind(lines, "attempt_end")[0]
    assert began["time"] <= ended["time"] and ended["time"] <= lines[-1]["time"]
    assert began["free_bytes"] > 0 and ended["exit_code"] == 0
    assert any(line.startswith("[land-branch] pushed feature -> origin/main (") for line in ended["lines"])


def test_the_free_space_reading_made_to_fall_below_a_figure_is_written_as_read(world):
    (world.root / "space").write_text("4321\n")

    _, lines = _record_of(start(world, "--branch", "feature", env={FREE_SPACE_SEAM: str(world.root / "space")}))

    assert [line["free_bytes"] for line in _of_kind(lines, "attempt_start")] == [4321]


def test_a_start_that_names_no_state_directory_writes_under_the_one_of_the_user(world, monkeypatch):
    monkeypatch.setenv("HOME", str(world.root))
    environment = {k: v for k, v in os.environ.items() if k != STATE}

    result = netns_process.run([sys.executable, str(TOOL), "-C", str(world.clone), "--branch", "feature"],
                               env=environment, capture_output=True, text=True, timeout=180)

    path, _ = _record_of(result)
    assert path.is_relative_to(world.root / ".local" / "state" / "land-branch" / "records")


def test_a_branch_with_a_slash_in_its_name_writes_under_a_path_with_that_slash(world):
    _git("branch", "-m", "team/feature", cwd=world.clone)
    _git("push", "--quiet", "-u", "origin", "team/feature", cwd=world.clone)

    result = start(world, "--branch", "team/feature")

    assert result.returncode == 0, result.stderr
    path, _ = _record_of(result)
    assert path.is_relative_to(world.state / "land-branch" / "records" / "team" / "feature")


def _a_change_the_suite_gate_refuses(world):
    (world.clone / "scripts").mkdir()
    (world.clone / "scripts" / "suite-gate.py").write_text("raise SystemExit(1)\n")
    _git("add", "scripts", cwd=world.clone)
    _git("commit", "--quiet", "-m", "a change the suite gate refuses", cwd=world.clone)
    return _git("rev-parse", "HEAD", cwd=world.clone).stdout.strip()


def test_a_start_a_gate_refused_pushes_nothing_and_ends_on_the_code_of_its_attempt(world):
    refused = _a_change_the_suite_gate_refuses(world)

    result = start(world, "--branch", "feature")

    assert result.returncode == 2
    assert _git("rev-parse", "main", cwd=world.origin).stdout.strip() != refused
    _, lines = _record_of(result)
    assert _of_kind(lines, "pushed") == []
    assert [line["exit_code"] for line in _of_kind(lines, "attempt_end") + _of_kind(lines, "end")] == [2, 2]


def test_an_attempt_that_pushes_and_ends_on_exit_3_still_names_its_commit(world):
    seed = _git("rev-parse", "main", cwd=world.origin).stdout.strip()
    stray = _git("commit-tree", f"{world.sha}^{{tree}}", "-m", "a commit no branch holds",
                 cwd=world.clone).stdout.strip()
    _hook_at_the_push(world, f"git update-ref refs/heads/main {stray}")

    result = start(world, "--branch", "feature")

    assert result.returncode == 3, result.stderr
    _, lines = _record_of(result)
    pushed = _of_kind(lines, "pushed")[0]
    assert (pushed["attempt"], pushed["commit"], pushed["parents"], pushed["trunk_tip"]) == (
        1, world.sha, [seed], seed)
    assert [_of_kind(lines, kind)[0]["exit_code"] for kind in ("attempt_end", "end")] == [3, 3]


def test_two_starts_write_two_records_and_the_first_does_not_change(world):
    first_result = start(world, "--branch", "feature", "--keep-branch")
    first, _ = _record_of(first_result)
    before = _digest(first)

    second_result = start(world, "--branch", "feature", "--keep-branch")
    second, _ = _record_of(second_result)

    assert second_result.returncode == 2 and first != second
    assert _digest(first) == before and len(json_lines(first)) == 5


def test_a_report_made_with_check_writes_no_record(world):
    result = start(world, "--branch", "feature", "--check")

    assert result.returncode == 0 and "LANDABLE" in result.stdout
    assert not (world.state / "land-branch").exists()


def test_a_start_a_gate_refused_that_names_a_session_hands_over_no_record(world):
    _a_change_the_suite_gate_refuses(world)
    engine = _engine_stand_in(world)

    result = start(world, "--branch", "feature", "--session", "sid", "--stage", "1", "--stage", "2", env=engine)

    assert result.returncode == 2
    assert not (world.root / "engine.log").exists()


def test_the_record_is_handed_to_the_engine_once_for_each_stage_and_the_branch_is_removed(world):
    engine = _engine_stand_in(world)
    _git("checkout", "--quiet", "-b", "aside", cwd=world.clone)

    result = start(world, "--branch", "feature", "--session", "sid", "--stage", "2", "--stage", "1", env=engine)

    assert result.returncode == 0, result.stderr
    path, _ = _record_of(result)
    assert [call[0][call[0].index("--stage") + 1] for call in _calls(world)] == ["2", "1"]
    assert all(call[1] == _digest(path) for call in _calls(world))
    assert "feature" not in _remote_branches(world) + _git("branch", "--list", cwd=world.clone).stdout


def test_a_record_the_engine_does_not_take_keeps_the_branch_and_prints_the_command(world):
    engine = _engine_stand_in(world, refused="2")
    seed = _git("rev-parse", "main", cwd=world.origin).stdout.strip()
    _git("checkout", "--quiet", "-b", "aside", cwd=world.clone)

    result = start(world, "--branch", "feature", "--session", "sid", "--stage", "1", "--stage", "2", env=engine)

    assert result.returncode == 0, result.stderr
    path, _ = _record_of(result)
    assert len(_calls(world)) == 2 and _calls(world)[1][1] == _digest(path)
    printed = next(line for line in result.stderr.splitlines() if "record-landing" in line)
    command = shlex.split(printed[:printed.rindex("):")])
    engine_cli = command[command.index("manually:") + 2]
    assert engine_cli.endswith("/agentctl-cli.py"), command
    assert command[command.index("record-landing"):] == [
        "record-landing", "--session", "sid", "--stage", "2", "--head", world.sha, "--base", seed,
        "--landing-record", str(path)]
    assert "feature" in _remote_branches(world) and "feature" in _git("branch", "--list", cwd=world.clone).stdout


def test_a_record_the_engine_refuses_gets_the_command_with_the_record_and_keeps_the_branch(world):
    engine = _engine_stand_in(world, refused="1")
    seed = _git("rev-parse", "main", cwd=world.origin).stdout.strip()

    result = start(world, "--branch", "feature", "--session", "sid", "--stage", "1", env=engine)

    assert result.returncode == 0, result.stderr
    path, _ = _record_of(result)
    assert [(call[0][call[0].index("--stage") + 1], call[1]) for call in _calls(world)] == [("1", _digest(path))]
    printed = next(line for line in result.stderr.splitlines() if "record-landing" in line)
    command = shlex.split(printed[:printed.rindex("):")])
    assert command[command.index("record-landing"):] == [
        "record-landing", "--session", "sid", "--stage", "1", "--head", world.sha, "--base", seed,
        "--landing-record", str(path)]
    assert "feature" in _remote_branches(world) and "feature" in _git("branch", "--list", cwd=world.clone).stdout


def test_the_engine_keeps_the_record_with_the_landing_it_records_and_the_branch_is_removed(world):
    env = {**_isolated_home(world.root / "engine"), "HOME": str(world.root / "engine-home")}
    home = Path(env["CLAUDE_CONFIG_DIR"])
    _seed_landed_session(home, "sid", world.clone)
    _git("checkout", "--quiet", "-b", "aside", cwd=world.clone)

    result = start(world, "--branch", "feature", "--session", "sid", "--stage", "1", env=env)

    assert result.returncode == 0, result.stderr
    assert "did not take" not in result.stderr
    path, _ = _record_of(result)
    from agentctl.store import FileStateStore
    outcome = FileStateStore(home / "agentctl" / "state").load("sid").stages[0].outcome
    assert (outcome.landed_head, outcome.landing_record_path, outcome.landing_record_digest) == (
        world.sha, str(path), _digest(path))
    assert "feature" not in _remote_branches(world) + _git("branch", "--list", cwd=world.clone).stdout


def test_a_start_in_the_form_with_the_supervisor_writes_one_record_and_the_launcher_names_it_last(world):
    result, branch = launch(world)

    assert result.returncode == 0, result.stderr
    path, lines = _record_of(result)
    assert result.stdout.strip().splitlines()[-1] == f"[land-branch] landing record {path}"
    assert [line["kind"] for line in lines] == ["start", "attempt_start", "pushed", "attempt_end", "end"]
    assert any(line.startswith(f"[land-branch] pushed {branch} -> origin/main (")
               for line in _of_kind(lines, "attempt_end")[0]["lines"])
    assert lines[0]["options"]["supervise"] is True and lines[-1]["exit_code"] == 0


def test_each_attempt_holds_its_own_measurement_and_the_pushed_commit_its_parents(world):
    other = world.root / "other"
    _git("clone", "--quiet", str(world.origin), str(other), cwd=world.root)
    (other / "later.txt").write_text("later\n")
    _git("add", "later.txt", cwd=other)
    _git("commit", "--quiet", "-m", "the trunk moves", cwd=other)
    _git("branch", "later", cwd=other)
    (world.root / "space").write_text("500\n")
    _hook_at_the_push(world, f"git -C {shlex.quote(str(other))} push -q origin later:main",
                      f"echo 100 > {shlex.quote(str(world.root / 'space'))}")
    moved = _git("rev-parse", "later", cwd=other).stdout.strip()

    result, _ = launch(world, env={FREE_SPACE_SEAM: str(world.root / "space")})

    assert result.returncode == 0, result.stderr
    _, lines = _record_of(result)
    attempts = _of_kind(lines, "attempt_start")
    assert [line["attempt"] for line in attempts] == [1, 2]
    assert [line["free_bytes"] for line in attempts] == [500, 100]
    assert [line["exit_code"] for line in _of_kind(lines, "attempt_end")] == [2, 0]
    pushed = _of_kind(lines, "pushed")[0]
    assert sorted(pushed["parents"]) == sorted([world.sha, moved]) and pushed["trunk_tip"] == moved
    assert lines[-1]["exit_code"] == 0


def test_the_record_of_a_start_in_the_form_with_the_supervisor_is_handed_to_the_engine_and_the_branch_is_removed(world):
    engine = _engine_stand_in(world)
    _git("checkout", "--quiet", "-b", "aside", cwd=world.clone)

    result, branch = launch(world, "--session", "sid", "--stage", "2", "--stage", "1", env=engine)

    assert result.returncode == 0, result.stderr
    path, lines = _record_of(result)
    assert [line["kind"] for line in lines] == ["start", "attempt_start", "pushed", "attempt_end", "end"]
    assert [call[0][call[0].index("--stage") + 1] for call in _calls(world)] == ["2", "1"]
    assert all(call[1] == _digest(path) for call in _calls(world))
    assert branch not in _remote_branches(world) + _git("branch", "--list", cwd=world.clone).stdout


def test_a_start_in_the_form_with_the_supervisor_that_names_no_branch_removes_the_remote_branch(world):
    """The start that names no branch lands the one checked out: the engine took its record, so
    the branch is gone from the remote and stays in the clone, where it is checked out."""
    engine = _engine_stand_in(world)

    result, branch = launch(world, "--session", "sid", "--stage", "1", env=engine, with_branch_argument=False)

    assert result.returncode == 0, result.stderr
    _, lines = _record_of(result)
    assert lines[0]["options"]["branch"] is None and lines[-1]["kind"] == "end"
    assert len(_calls(world)) == 1
    assert branch not in _remote_branches(world)
    assert branch in _git("branch", "--list", cwd=world.clone).stdout


def test_each_attempt_of_a_start_that_names_no_branch_lands_the_branch_checked_out_at_the_start(world):
    """The checkout of the repository can change while the supervisor waits between two
    attempts: the second attempt lands the branch the first one was landing, not the one checked
    out then. The hook that runs before the first landing push moves the trunk and switches the
    checkout: the push is refused, and the attempt ends with nothing pushed."""
    other = world.root / "other"
    _git("clone", "--quiet", str(world.origin), str(other), cwd=world.root)
    (other / "later.txt").write_text("later\n")
    _git("add", "later.txt", cwd=other)
    _git("commit", "--quiet", "-m", "the trunk moves", cwd=other)
    _git("branch", "later", cwd=other)
    _hook_at_the_push(world, f"git -C {shlex.quote(str(other))} push -q origin later:main",
                      f"git -C {shlex.quote(str(world.clone))} checkout -q -b aside")

    result, branch = launch(world, with_branch_argument=False)

    assert result.returncode == 0, result.stderr
    _, lines = _record_of(result)
    ends = _of_kind(lines, "attempt_end")
    assert [end["exit_code"] for end in ends] == [2, 0]
    pushed = [line for end in ends for line in end["lines"] if line.startswith("[land-branch] pushed ")]
    commit = _of_kind(lines, "pushed")[0]["commit"]
    assert pushed == [f"[land-branch] pushed {branch} -> origin/main ({commit})"]
    assert lines[-1]["exit_code"] == 0


def test_a_start_made_with_the_supervisor_on_a_detached_head_that_names_no_branch_is_refused(world):
    """Nothing is checked out that the start could land. Left to the attempts, each of them
    would read the checkout again and land a branch checked out after the start, so the launcher
    refuses the start with the line the landing itself gives, and writes no record."""
    _git("checkout", "--quiet", "--detach", cwd=world.clone)

    result = netns_process.run(
        [sys.executable, str(TOOL), "-C", str(world.clone), "--supervise"],
        env={**os.environ, **GIT_ENV, STATE: str(world.state)},
        capture_output=True, text=True, timeout=180,
    )

    assert result.returncode == 2, result.stderr
    assert result.stderr.strip() == "NOT-LANDABLE: detached HEAD: cannot infer branch (pass --branch explicitly)"
    assert RECORD_LINE.search(result.stdout) is None
    assert not world.state.exists() or not any(world.state.iterdir())


def test_a_start_made_with_the_supervisor_outside_a_repository_is_refused(tmp_path):
    """The launcher refuses the start before a supervisor starts, though the start names a
    branch, and writes no record. The branch has a name of this start's own and its two files
    are removed as in `launch`: a start that is not refused starts a supervisor that writes
    them."""
    plain = tmp_path / "plain"
    plain.mkdir()
    branch = f"outside-{uuid4().hex[:8]}"
    state_file = Path(f"/tmp/land-{branch}.state")
    try:
        result = netns_process.run(
            [sys.executable, str(TOOL), "-C", str(plain), "--supervise", "--branch", branch],
            env={**os.environ, **GIT_ENV, STATE: str(tmp_path / "state")},
            capture_output=True, text=True, timeout=180,
        )
        if result.returncode != 2:
            _wait_for_the_supervisor(state_file)
    finally:
        state_file.unlink(missing_ok=True)
        state_file.with_suffix(".log").unlink(missing_ok=True)

    assert result.returncode == 2, result.stderr
    assert result.stderr.strip() == f"[land-branch] not a git repository: {plain}"
    assert RECORD_LINE.search(result.stdout) is None
    assert not (tmp_path / "state").exists() or not any((tmp_path / "state").iterdir())
