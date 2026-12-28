"""The hook rules in lib/rules take a host-neutral event, and
verify-host-neutral-rules.py keeps host names out of them.

Several files in one event and a missing field are cases no Claude Code event
reaches, so they are fed to the rules directly."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from conftest import SCRIPTS_DIR, unexempt_dir
from test_hook_guard_canon_readonly import make_core

from agentctl.norm_handoff import NORM_HANDOFF_ENV
from agentctl.own_contour import OWN_SESSION_ENV
from lib.config_root import own_plans_dir
from lib.rules import canon_guard, plan_gate
from lib.rules.event import ALLOW, CANNOT_JUDGE, REFUSE, CommandRun, FileChange, Host

_spec = importlib.util.spec_from_file_location(
    "verify_host_neutral_rules", SCRIPTS_DIR / "verify-host-neutral-rules.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def _sample(directory: Path, name: str, source: str) -> Path:
    path = directory / name
    path.write_text(source, encoding="utf-8")
    return path


def _classes(out: str) -> set[str]:
    return {line.split()[0] for line in out.splitlines() if line.strip()}


@pytest.mark.parametrize(("source", "cls"), [
    ('def f(data):\n    return data.get("tool_input")\n', "payload-field"),
    ('def f(tool_name):\n    return tool_name\n', "payload-field"),
    ('def f(out):\n    return out.hookSpecificOutput\n', "payload-field"),
    ('def f(data):\n    return data["notebook_path"]\n', "payload-field"),
    ('def f(kind):\n    return kind == "PreToolUse"\n', "payload-field"),
    ('def f(kind):\n    return kind == "SessionEnd"\n', "payload-field"),
    ('def f(out):\n    return out["additionalContext"]\n', "payload-field"),
    ('def f():\n    return open("/dev/stdin").read()\n', "stdin"),
    ('def f():\n    return open(0).read()\n', "stdin"),
    ('from pathlib import Path\n\ndef f():\n    return Path("/dev/fd/0").read_text()\n', "stdin"),
    ('def f(block):\n    return block.get("type") == "tool_result"\n', "log-entry"),
    ('def f(block):\n    return block["tool_use_id"]\n', "log-entry"),
    ('def f(name):\n    return name == "AskUserQuestion"\n', "tool-name"),
    ('def f(path):\n    return f"refused: retry {path} with Edit"\n', "tool-name"),
    ('import sys\n\ndef f():\n    return sys.stdin.read()\n', "stdin"),
    ('from sys import stdin\n', "stdin"),
    ('def f():\n    return input()\n', "stdin"),
])
def test_each_class_of_host_name_is_reported(tmp_path, capsys, source, cls):
    path = _sample(tmp_path, "sample.py", source)
    assert check.main(["--modules", str(path)]) == 1
    assert _classes(capsys.readouterr().out) == {cls}


def test_docstrings_comments_and_longer_words_are_not_reported(tmp_path):
    path = _sample(tmp_path, "sample.py", (
        '"""Reads tool_input after an Edit."""\n'
        "# AskUserQuestion, tool_use\n"
        "def f(edit):\n"
        '    """Bash and Write."""\n'
        '    return f"Editor rewrites {edit}"\n'
    ))
    assert check.main(["--modules", str(path)]) == 0


def test_a_module_imported_at_any_depth_is_examined(tmp_path, capsys):
    package = tmp_path / "helpers"
    package.mkdir()
    _sample(package, "__init__.py", "")
    _sample(package, "far.py", 'NAME = "Bash"\n')
    _sample(package, "near.py", "def f():\n    from . import far\n    return far\n")
    path = _sample(tmp_path, "sample.py", "from helpers import near\n")
    assert check.main(["--modules", str(path)]) == 1
    assert "tool-name helpers/far.py:1 Bash" in capsys.readouterr().out


def test_a_table_entry_excuses_its_hit_and_a_stale_one_is_an_error(tmp_path, capsys, monkeypatch):
    path = _sample(tmp_path, "sample.py", 'NOTE = "Read this first"\n')
    monkeypatch.setattr(check, "TABLE", {("sample.py", "Read"): "prose"})
    assert check.main(["--modules", str(path)]) == 0
    monkeypatch.setattr(check, "TABLE", {("sample.py", "Read"): "prose",
                                         ("sample.py", "Skill"): "gone"})
    assert check.main(["--modules", str(path)]) == 1
    assert "stale-entry sample.py Skill" in capsys.readouterr().out


def test_an_excused_sentence_does_not_excuse_the_tool_name_beside_it(tmp_path, capsys, monkeypatch):
    sentence = "Write the path out."
    monkeypatch.setattr(check, "PROSE", {"prose.py": sentence, "both.py": sentence})
    assert check.main(["--modules", str(_sample(tmp_path, "prose.py", f'A = "{sentence}"\n'))]) == 0
    path = _sample(tmp_path, "both.py", f'A = "{sentence} Retry with Write."\n')
    assert check.main(["--modules", str(path)]) == 1
    assert _classes(capsys.readouterr().out) == {"tool-name"}


def test_an_excused_sentence_holds_for_its_module_only_and_must_be_there(tmp_path, capsys, monkeypatch):
    sentence = "Write the path out."
    monkeypatch.setattr(check, "PROSE", {"prose.py": sentence})
    other = _sample(tmp_path, "other.py", f'A = "{sentence}"\n')
    assert check.main(["--modules", str(other)]) == 1
    assert _classes(capsys.readouterr().out) == {"tool-name"}
    assert check.main(["--modules", str(_sample(tmp_path, "prose.py", "A = 1\n"))]) == 1
    assert _classes(capsys.readouterr().out) == {"stale-entry"}


def test_an_entry_for_a_module_not_given_is_not_stale(tmp_path, monkeypatch):
    path = _sample(tmp_path, "sample.py", "X = 1\n")
    monkeypatch.setattr(check, "TABLE", {("elsewhere.py", "Read"): "prose"})
    assert check.main(["--modules", str(path)]) == 0


def test_nothing_to_examine_is_not_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "PACKAGE", tmp_path)
    assert check.main([]) == 2
    assert check.main(["--modules", str(tmp_path / "absent.py")]) == 2
    broken = _sample(tmp_path, "broken.py", "def (:\n")
    assert check.main(["--modules", str(broken)]) == 2


def test_the_delivered_rules_hold_no_host_name(capsys):
    code = check.main([])
    assert code == 0, capsys.readouterr().out


@pytest.fixture
def gate_home(tmp_path, monkeypatch):
    for name in ("CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR", "AGENT_RECURSION_DEPTH",
                 OWN_SESSION_ENV, NORM_HANDOFF_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    state = tmp_path / ".claude" / "agentctl" / "state"
    state.mkdir(parents=True)
    (state / "s1.json").write_text(json.dumps({"node": "PLANNING", "weight_class": "SUBSTANTIVE"}))
    return tmp_path


def test_one_forbidden_file_refuses_a_change_of_two(gate_home):
    repo = unexempt_dir(gate_home, "repo")
    harmless, forbidden = str(repo / "notes.txt"), str(repo / "module.py")
    assert plan_gate.decide(FileChange((harmless,), "s1"), Host()).verdict == ALLOW
    decision = plan_gate.decide(FileChange((harmless, forbidden), "s1"), Host())
    assert decision.verdict == REFUSE
    assert "node=PLANNING" in decision.reason


@pytest.mark.parametrize("paths", [(), ("",)])
def test_a_change_that_names_no_file_cannot_be_judged_by_the_plan_gate(gate_home, paths):
    decision = plan_gate.decide(FileChange(paths, "s1"), Host())
    assert (decision.verdict, decision.missing) == (CANNOT_JUDGE, ("path",))


@pytest.mark.parametrize("in_scratch", [True, False])
@pytest.mark.parametrize("path", ["module.py", "notes.txt", ".claude-agent/plans/p.toml"])
def test_the_plan_gate_never_releases_a_relative_path(gate_home, monkeypatch, in_scratch, path):
    monkeypatch.chdir(gate_home if in_scratch else "/")
    decision = plan_gate.decide(FileChange((path,), "s1"), Host())
    assert decision.verdict == REFUSE or decision.missing == ("path",)


def test_the_plan_gate_keeps_its_refusal_of_a_relative_path(gate_home, monkeypatch):
    monkeypatch.chdir("/")
    assert plan_gate.decide(FileChange(("module.py",), "s1"), Host()).verdict == REFUSE


@pytest.fixture
def canon_repo(tmp_path, monkeypatch):
    for name in ("CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    core = make_core(tmp_path)
    monkeypatch.setenv("CLAUDE_INSTRUCTIONS_REPO", str(core))
    return core


def test_one_canon_file_refuses_a_change_of_two(canon_repo, tmp_path):
    outside, inside = str(tmp_path / "scratch.py"), str(canon_repo / "rule.py")
    assert canon_guard.decide(FileChange((outside,), "s1"), Host()).verdict == ALLOW
    for paths in ((outside, inside), ("relative.py", inside)):
        decision = canon_guard.decide(FileChange(paths, "s1"), Host())
        assert decision.verdict == REFUSE
        assert "rule.py" in decision.reason


@pytest.mark.parametrize(("event", "missing"), [
    (CommandRun(None, "/"), "command"),
    (FileChange(("relative.py",), "s1"), "path"),
    (FileChange((), "s1"), "path"),
    (CommandRun("git commit -m x", None), "cwd"),
    (CommandRun("cd sub && git commit -m x", None), "cwd"),
    (CommandRun("echo x > notes.txt", None), "cwd"),
    (CommandRun("cd sub && echo x > notes.txt", None), "cwd"),
    (CommandRun("diff <(sort a) b", None), "cwd"),
    (CommandRun("git commit -m x", "work"), "cwd"),
    (CommandRun("git commit -m x", ""), "cwd"),
    (CommandRun("echo x > notes.txt", "work"), "cwd"),
    (CommandRun("echo x > notes.txt", ""), "cwd"),
])
def test_the_canon_guard_names_what_it_lacks(canon_repo, event, missing):
    decision = canon_guard.decide(event, Host())
    assert (decision.verdict, decision.missing) == (CANNOT_JUDGE, (missing,))


def test_the_canon_guard_asks_for_no_directory_the_command_does_not_depend_on(canon_repo, tmp_path):
    def verdict(command):
        return canon_guard.decide(CommandRun(command, None), Host()).verdict

    assert verdict("ls -la") == ALLOW
    assert verdict(f"echo x > {tmp_path}/notes.txt") == ALLOW
    assert verdict(f"echo x > {canon_repo}/rule.py") == REFUSE
    assert verdict(f"cd {canon_repo} && git commit -m x") == REFUSE


@pytest.mark.parametrize("session_id", [None, "", "///"])
def test_the_plan_gate_does_not_release_production_code_of_an_unnamed_session(gate_home, session_id):
    repo = unexempt_dir(gate_home, "repo")
    decision = plan_gate.decide(FileChange((str(repo / "module.py"),), session_id), Host())
    assert (decision.verdict, decision.missing) == (CANNOT_JUDGE, ("session_id",))
    assert plan_gate.decide(FileChange((str(repo / "notes.txt"),), session_id), Host()).verdict == ALLOW


def test_the_plan_gate_refuses_an_unnamed_session_the_own_plan_of_another(gate_home):
    plan = own_plans_dir() / "s2" / "plan.toml"
    decision = plan_gate.decide(FileChange((str(plan),), None), Host())
    assert decision.verdict == REFUSE
    assert "own plan of session s2" in decision.reason
