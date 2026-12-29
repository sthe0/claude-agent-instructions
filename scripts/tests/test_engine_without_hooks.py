"""The engine alone tells a task's next step and what the task still owes.

A copy of the engine with no hook file runs its real commands from an empty home, so whatever the
answers say comes from the engine. The shared rules are loaded inside the cases: on a tree without
them a case then fails on what the engine answered.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentctl.state import GateRecord, Node, SessionState
from model_cli_path import path_with_arc_stub

SCRIPTS = Path(__file__).resolve().parent.parent
SESSION = "no-hooks"
STARTUP_ALLOWANCE_SEC = 60
PLAN = """[meta]
weight_class = "small_change"
task_id = "no-hooks"
goal = "Write a module and its test"
done_criterion = "both stages passed"
criterion_type = "measurable"
repo_root = {repo}
"""
STAGE = """
[[stage]]
index = {index}
title = "{title}"
executor = "in_thread"
expected_result_image = "{title}: done"
criterion_type = "measurable"
done_criterion = "{title}: seen"
"""


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


@pytest.fixture(scope="session")
def engine_copy(tmp_path_factory):
    copy = tmp_path_factory.mktemp("engine") / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("tests", "hook-*.py", "__pycache__"))
    shutil.copy(SCRIPTS.parent / "config.md", copy.parent)
    return copy


@pytest.fixture
def repo(tmp_path):
    """A personal branch with a commit its remote does not have."""
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "checkout", "-q", "-b", "work", "--no-track")
    git(repo, "commit", "-q", "--allow-empty", "-m", "work")
    return repo


class Engine:
    def __init__(self, scripts, home, repo):
        self.scripts, self.home, self.repo = scripts, home, repo
        self.path = path_with_arc_stub()
        self.home.mkdir()
        self.plan = home / "plan.toml"
        self.leave_and_delete = None

    def _run(self, script, *args, stdin=""):
        command = [sys.executable, str(script), *args]
        if self.leave_and_delete:
            self.leave_and_delete.mkdir()
            command = ["/bin/sh", "-c", 'cd "$0" && /bin/rmdir "$0" && exec "$@"',
                       str(self.leave_and_delete), *command]
        done = subprocess.run(
            command, input=stdin,
            capture_output=True, text=True, cwd=self.home, timeout=120,
            env=os.environ | {
                "PATH": self.path, "HOME": str(self.home), "CLAUDE_AGENT_HOME": str(self.home),
                "CLAUDE_CONFIG_DIR": str(self.home), "AGENT_TELEMETRY_TEST": "1",
                "GIT_CEILING_DIRECTORIES": str(self.home.parent),
                "PYTHONDONTWRITEBYTECODE": "1"})
        assert "Traceback" not in done.stderr, done.stderr
        return done.stdout

    def __call__(self, command, *args, ok=True):
        answer = json.loads(self._run(self.scripts / "agentctl-cli.py", command, "--session", SESSION, *args))
        assert answer["ok"] is ok, answer
        return answer

    def hint_of_the_prompt_hook(self):
        said = self._run(SCRIPTS / "hook-engine-start.py", stdin=json.dumps(
            {"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "prompt": "go on"}))
        return said.split(" Next: ", 1)[1]

    @property
    def state_file(self):
        return self.home / "agentctl" / "state" / f"{SESSION}.json"

    def edit(self, **fields):
        state = json.loads(self.state_file.read_text(encoding="utf-8")) | fields
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def status(self):
        """The full answer, after checking that the short one says the same."""
        full, short = self("status"), self("status", "--brief")
        assert full["data"].get("next"), f"NEXT-STEP-MISSING at {full['node']}"
        assert full["data"]["next"] == short["data"]["next"]
        assert full["data"]["next"] in full["detail"]
        for answer in (full, short):
            assert "reminders" in answer["data"], f"REMINDER-MISSING at {full['node']}"
            assert all(text in answer["detail"] for text in answer["data"]["reminders"])
        assert full["data"]["reminders"] == short["data"]["reminders"]
        assert "vcs_advice" not in short["data"]
        return full

    def to_plan(self, *classify):
        self("start", "--task", "no-hooks", "--goal", "g", "--done-criterion", "d",
             "--criterion-type", "measurable")
        self("classify", "--changed-lines", "300", "--architectural", "--host", "claude", *classify)
        self.plan.write_text(
            PLAN.format(repo=json.dumps(str(self.repo)))
            + STAGE.format(index=1, title="Write the module") + STAGE.format(index=2, title="Write the test"),
            encoding="utf-8")

    def to_settled(self, *classify):
        """Every stage passed; returns the answers of the commands that approve and settle."""
        self.to_plan(*classify)
        self("plan")
        self("submit-plan", "--plan", str(self.plan))
        approved = self("approve", "--by", "user")
        self("partition")
        passed = []
        for observation in ("mod.py is on disk and imports", "pytest ran one case and it passed"):
            self("next-stage")
            passed.append(self("record-result", "--status", "passed", "--actual", observation,
                               "--control", "read the diff", "--observation", observation))
        return approved, *passed


@pytest.fixture
def engine(engine_copy, tmp_path, repo):
    return Engine(engine_copy, tmp_path / "home", repo)


def about(answer):
    """Which reminders an answer carries, each by its opening words."""
    assert "reminders" in answer["data"], f"REMINDER-MISSING at {answer['node']}"
    words = {"publication": "[tracker-publish-reminder]", "experience": "[experience-record-reminder]",
             "landing": "The stages are settled.", "closing": "parked at the resolution gate"}
    texts = answer["data"]["reminders"]
    named = [name for name, opening in words.items() for text in texts if opening in text]
    assert len(named) == len(texts), texts
    return named


def test_a_ticket_task_is_told_each_step_and_debt_to_its_closing(engine):
    started = engine("start", "--task", "no-hooks", "--goal", "g", "--done-criterion", "d",
                     "--criterion-type", "measurable")
    assert "reminders" not in started["data"]
    assert about(engine.status()) == []

    approved, first, last = engine.to_settled("--tracker-key", "DEMO-1")
    assert about(approved) == ["publication"]
    assert "record: plan." in approved["data"]["reminders"][0]
    assert approved["data"]["reminders"][0] in approved["detail"]
    assert "reminders" not in first["data"]
    assert about(last) == ["publication", "experience", "landing"]

    settled = engine.status()
    assert about(settled) == ["publication", "experience", "landing"]
    assert "verify-final" in settled["data"]["next"]
    assert ["looks landable" in text for text in settled["data"]["vcs_advice"]] == [True]
    assert all(text in settled["detail"] for text in settled["data"]["vcs_advice"])

    checked = engine("verify-final")
    assert about(checked) == ["closing"]
    assert about(engine.status()) == ["publication", "experience", "closing"]

    refused = engine("resolve", "--by", "user", "--quality", "4", "--quality-by", "user-confirmed",
                     "--skip-solved-marker", ok=False)
    assert "reminders" not in refused["data"]

    for phase in ("plan", "result", "status"):
        recorded = engine("plugin-record", "--plugin", "tracker", "--phase", phase,
                          "--skipped", "--note", "outside the order")
        assert "reminders" not in recorded["data"]
    assert about(engine.status()) == ["experience", "closing"]
    engine("plugin-record", "--plugin", "experience", "--phase", "searched")
    engine("plugin-record", "--plugin", "experience", "--phase", "skipped", "--note", "one-off")
    assert about(engine.status()) == ["closing"]

    engine("resolve", "--by", "user", "--quality", "4", "--quality-by", "user-confirmed",
           "--skip-solved-marker")
    closed = engine.status()
    assert about(closed) == [] and "Closed" in closed["data"]["next"]


def test_a_waived_landing_is_not_asked_for(engine):
    engine.to_settled()
    engine.edit(landing_waiver="the order ends with a local commit")
    settled = engine("status")
    assert about(settled) == ["experience"]
    assert settled["data"]["vcs_advice"] == []


def test_a_task_without_a_plan_gets_one_command_from_the_engine_and_the_hook(engine):
    engine.to_plan()
    assert "submit-plan" in engine.status()["data"]["next"]
    assert "submit-plan" in engine.hint_of_the_prompt_hook()
    engine.edit(order_agreement_armed=True, order_agreement_exemption="")
    assert "order-list" in engine.status()["data"]["next"]
    assert "order-list" in engine.hint_of_the_prompt_hook()
    assert "next-stage" not in engine.hint_of_the_prompt_hook()


@pytest.mark.parametrize("node", [node.value for node in Node])
def test_both_forms_name_the_same_step_at_every_node(engine, node):
    from agentctl.brief import build
    from agentctl.store import FileStateStore

    def saved(at):
        state = SessionState(session_id=SESSION, task_id="t", weight_class="SUBSTANTIVE",
                             node=at, repo_root=str(engine.repo),
                             approval=GateRecord("approval", passed=at == "EXECUTING"),
                             resolution=GateRecord("resolution", passed=at == "RESOLVED"),
                             parent_link={"parent_session": "p"} if at == "CLOSED" else None)
        engine.state_file.parent.mkdir(parents=True, exist_ok=True)
        engine.state_file.write_text(state.to_json(), encoding="utf-8")
        return state

    fallback = build(FileStateStore(engine.state_file.parent), saved("NO-SUCH-NODE"))["next"]
    saved(node)
    step = engine.status()["data"]["next"]
    assert step != fallback
    if node in ("RESOLVED", "CLOSED"):
        assert "Closed" in step


def test_a_missing_task_is_said_in_both_forms(engine):
    assert engine("status") == engine("status", "--brief")
    assert "no session state" in engine("status")["detail"]


def stub_git(engine, tmp_path, body):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "git").write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    (stubs / "git").chmod(0o755)
    engine.path = path_with_arc_stub(str(stubs))


def git_silence(answer):
    said = [text for text in answer["data"].get("vcs_advice", []) if text.startswith("Git failed")]
    assert said, f"GIT-SILENCE-NOT-REPORTED at {answer['node']}"
    assert said[0] in answer["detail"]


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


def test_a_hanging_git_is_cut_off_with_its_children_and_reported(engine, tmp_path):
    engine.to_settled()
    children = tmp_path / "children"
    stub_git(engine, tmp_path, f"sleep 600 &\necho $! >> '{children}'\nwait")
    from agentctl.closing_reminders import GIT_LIMIT_SEC

    asked = time.monotonic()
    answer = engine("status")
    git_silence(answer)
    assert time.monotonic() - asked < GIT_LIMIT_SEC + STARTUP_ALLOWANCE_SEC
    assert any("within 10 seconds" in text for text in answer["data"]["vcs_advice"])
    started = children.read_text(encoding="utf-8").split()
    assert started
    ends = time.monotonic() + 30
    while any(map(alive, started)) and time.monotonic() < ends:
        time.sleep(0.05)
    assert not any(map(alive, started))


@pytest.mark.parametrize("stub", [
    "exit 3",
    "echo \"fatal: detected dubious ownership in repository at '/repo'\" >&2; exit 128",
    "echo 'fatal: not a git repository: /gone/.git/worktrees/repo' >&2; exit 128",
    None,
], ids=["fails", "distrusts the owner", "lost the repository of a worktree", "is absent"])
def test_a_git_that_gives_no_answer_is_reported(engine, tmp_path, stub):
    engine.to_settled()
    if stub:
        stub_git(engine, tmp_path, stub)
    else:
        engine.path = str(tmp_path / "empty")
    git_silence(engine("status"))


@pytest.mark.parametrize("has_git", [False, True], ids=["plain directory", "no commit yet"])
def test_a_tree_without_branches_is_not_a_failure_of_git(engine, tmp_path, has_git):
    engine.to_settled()
    tree = tmp_path / "tree"
    tree.mkdir()
    if has_git:
        git(tree, "init", "-q")
    engine.edit(repo_root=str(tree), delivery_worktree="")
    assert engine("status")["data"]["vcs_advice"] == []


def test_a_git_that_speaks_another_language_is_understood(engine, tmp_path):
    engine.to_settled()
    engine.edit(repo_root=str(tmp_path), delivery_worktree="")
    stub_git(engine, tmp_path, "[ \"$LC_ALL\" = C ] || { echo 'fatal: kein Git-Repository' >&2; exit 128; }\n"
             "echo 'fatal: not a git repository (or any of the parent directories): .git' >&2; exit 128")
    assert engine("status")["data"]["vcs_advice"] == []


def test_a_git_that_fails_at_a_later_question_takes_no_other_advice_away(engine, tmp_path):
    engine.to_settled()
    stub_git(engine, tmp_path, "case \" $* \" in *' for-each-ref '*) exit 3;; esac\n"
             f"exec '{shutil.which('git')}' \"$@\"")
    answer = engine("status")
    git_silence(answer)
    assert any("looks landable" in text for text in answer["data"]["vcs_advice"])


def test_a_damaged_repository_is_reported(engine, repo):
    engine.to_settled()
    (repo / ".git" / "HEAD").unlink()
    git_silence(engine("status"))


def test_a_tree_that_cannot_be_looked_at_is_reported(engine):
    engine.to_settled()
    engine.edit(repo_root="/" + "x" * 5000, delivery_worktree="")
    git_silence(engine("status"))


def test_a_deleted_working_directory_takes_no_answer_away(engine, tmp_path):
    engine.to_settled()
    usual = engine("status")
    engine.leave_and_delete = tmp_path / "gone"
    assert engine("status") == usual
    engine.edit(repo_root="", delivery_worktree="")
    git_silence(engine("status"))


def test_a_repository_without_the_remote_trunk_is_not_a_failure_of_git(engine, repo):
    git(repo, "branch", "merged", "origin/main")
    engine.to_settled()
    assert any("merged" in text for text in engine("status")["data"]["vcs_advice"])
    git(repo, "remote", "remove", "origin")
    advice = engine("status")["data"]["vcs_advice"]
    assert advice and not any("merged" in text or text.startswith("Git failed") for text in advice)


@pytest.mark.parametrize("stderr, may_push, silent", [
    ("! [rejected] HEAD -> HEAD (non-fast-forward)", True, False),
    ("git@host: Permission denied (publickey).", False, False),
    ("remote: Permission to a/b.git denied to c.", False, False),
    ("ssh: Could not resolve hostname host: Temporary failure in name resolution", False, True),
])
def test_a_push_probe_that_proves_nothing_is_reported(monkeypatch, stderr, may_push, silent):
    from agentctl import closing_reminders
    from agentctl.checkrun import RunResult

    monkeypatch.setattr(closing_reminders, "_default_runner",
                        lambda left: lambda argv: RunResult(128, "", stderr))
    questions = closing_reminders._GitWithinLimit()
    assert (questions.push_exit_code(["git", "push", "--dry-run"]) == 0) is may_push
    assert questions.silent is silent


@pytest.mark.parametrize("broken", range(4))
def test_one_advice_that_breaks_takes_no_other_with_it(broken):
    from lib.rules.task_reminders import branch_advice

    def broken_advice(repo_dir):
        raise OSError(repo_dir)

    advisers = [lambda _, text=text: text for text in ("land", "push", "clean up", "no request")]
    advisers[broken] = broken_advice
    lost = []
    # A branch that can land needs no advice to push, so a broken one is not asked.
    assert (branch_advice("/repo", *advisers, on_error=lambda: lost.append(1)), len(lost)) == [
        (["push", "clean up", "no request"], 1),
        (["land", "clean up", "no request"], 0),
        (["land", "no request"], 1),
        (["land", "clean up"], 1),
    ][broken]


def test_an_advice_that_breaks_is_reported_as_missing(monkeypatch, repo):
    from agentctl import closing_reminders

    def broken_advice(*_):
        raise ValueError

    monkeypatch.setattr(closing_reminders.task_reminders, "direct_push_advice", broken_advice)
    state = SessionState(session_id=SESSION, task_id="t", weight_class="SUBSTANTIVE", node="RESOLUTION",
                         repo_root=str(repo), resolution=GateRecord("resolution", passed=False))
    assert closing_reminders.NO_ANSWER_FROM_GIT in closing_reminders.branch_advice(state)
