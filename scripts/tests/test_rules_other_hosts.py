"""The hook rules in lib/rules judge events of programs other than Claude Code.

Events of the OpenCode plugin and events in the documented form of Codex are translated
here straight into the neutral form and given to the rules. For OpenCode the answers must
equal those of the bridge, which reaches the same rules through Claude Code's hooks. The
bridge also refuses some calls itself, before any rule. Three such refusals are shown apart: no
directory, no session, a path that may open as another file. The others, among them an inexact
edit, an unclassified argument and a write into the config directory, are not covered here.

The Codex events are written from its documentation (https://learn.chatgpt.com/docs/hooks),
not recorded from a running program: a shell command arrives as tool `Bash`, every file edit
as tool `apply_patch` with the patch text in `tool_input.command`. No program is started but
the bridge and `git`, and the only model the bridge can reach is a prepared script."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from conftest import SCRIPTS_DIR, unexempt_dir
from test_opencode_gate_bridge import _call, _canon_home, _env, _event, _fixture, _text_data, _verdict

import long_job_detect
import timer_arm_detect
from agentctl import advisor
from agentctl.norm_handoff import NORM_HANDOFF_ENV
from agentctl.store import FileStateStore
from lib import config_root, judge_budget
from lib import opencode_events as oe
from lib.host_llm import JUDGE_CHILD_ENV_VAR
from lib.rules import canon_guard, plan_gate, turn_end
from lib.rules.event import ALLOW, CANNOT_JUDGE, REFUSE, CommandRun, Decision, FileChange, Host, TurnEnd

OPENCODE, CODEX = "OpenCode", "Codex"
PLAN_GATE, CANON_GUARD, TURN_END = "plan_gate", "canon_guard", "turn_end"
HOOK_OF = {PLAN_GATE: "hook-state-gate.py", CANON_GUARD: "hook-guard-canon-readonly.py",
           TURN_END: "hook-turn-end-gate.py"}

BEFORE, PROMPT, IDLE = "tool.execute.before", "session.prompt", "experimental.idle"
HOLD = "session.synthetic"
"""How the plugin continues a turn whose end was refused. The bridge is not told of it."""

WHAT_THE_TURN_HELD = ("said_by_user", "said_by_agent", "skills_used", "asked_user",
                      "started_long_job", "armed_wake_up", "sought_closure")

COUNTS_AS = {
    (OPENCODE, "path"): REFUSE,
    (OPENCODE, "command"): REFUSE,
    (OPENCODE, "cwd"): REFUSE,
    (OPENCODE, "session_id"): REFUSE,
    (OPENCODE, "repeated_stop"): ALLOW,
    (CODEX, "path"): REFUSE,
    **{(CODEX, fact): ALLOW for fact in WHAT_THE_TURN_HELD},
}
"""What "cannot be judged" amounts to when a program's event lacks a fact: an action that is
not fully known does not run, a turn that is not fully known may end. The OpenCode rows are
what the bridge does today, `session_id` for an action only: no event here ends the turn of an
unnamed session. The Codex rows are chosen by analogy and their values are unchecked: Codex has
no adapter to compare with."""


BRIDGE_REFUSAL_CLASS = {"path": "directory", "cwd": "directory", "command": "argument",
                        "session_id": "rows-snapshot"}
"""What the bridge says it refuses for when the rule lacks the fact."""


@dataclass(frozen=True)
class Supply:
    decides: bool
    """Whether some event is truly allowed and some other truly refused."""
    can_lack: frozenset[str]
    """What an event of the program can leave out so that the rule cannot judge it."""
    how: str


SUPPLIES = {
    (PLAN_GATE, OPENCODE): Supply(
        True, frozenset({"path", "session_id"}),
        "`write`, `edit` and the plugin's own `agent_write` and `agent_edit` name one file; a relative "
        "path counts from the session's directory, which the plugin looks up and can fail to find"),
    (CANON_GUARD, OPENCODE): Supply(
        True, frozenset({"path", "command", "cwd"}),
        "as for the plan gate; `shell` carries the command and may name its own directory, "
        "`execute` carries its code"),
    (TURN_END, OPENCODE): Supply(
        True, frozenset({"repeated_stop"}),
        "the event itself carries the session, its directory and `background`, which neither the bridge "
        "nor this translation reads. What the turn held is known from the events before it, and a "
        "repeated stop from the plugin having held the turn, so a session has to be watched from its "
        "prompt on. In one that was not, all of that is unknown; the rule names only the repeated "
        "stop, which it asks about first"),
    (PLAN_GATE, CODEX): Supply(
        True, frozenset({"path"}),
        "`apply_patch` names its files in the headers `*** Add File:`, `*** Update File:`, "
        "`*** Delete File:` and `*** Move to:`. The rule decides when they are absolute; whether "
        "Codex writes them so was not observed, and what a relative one counts from is not documented"),
    (CANON_GUARD, CODEX): Supply(
        True, frozenset({"path"}),
        "as for the plan gate; `Bash` carries the command"),
    (TURN_END, CODEX): Supply(
        False, frozenset(WHAT_THE_TURN_HELD),
        "from the `Stop` event alone: it says whether the stop is repeated and may give the last "
        "message, not all the agent said; the transcript path may be null and the transcript's "
        "format is declared unstable. Gathering the turn from the events before it, "
        "`UserPromptSubmit` with the prompt and `PreToolUse` with the calls, was not tried"),
}


# --- the translations --------------------------------------------------------------------------------

def _opencode_path(given: str | None, directory: str | None) -> str:
    """The file OpenCode would touch; as it came when nothing says what it counts from. A spelling
    OpenCode may open as another file raises."""
    try:
        return oe.resolve_path(given, directory or "")
    except oe.UnknownDirectory:
        return given or ""


def _opencode_file_change(history: list[tuple[str, dict]]) -> FileChange:
    data = history[-1][1]
    assert data["tool"] in {"write", "edit", *oe.EDITOR_TOOLS}, data["tool"]
    return FileChange((_opencode_path(data["input"].get("path"), data.get("cwd")),), data.get("sessionID"))


_COMMAND_IN = {"shell": "command", "execute": "code"}


def _opencode_action(history: list[tuple[str, dict]]) -> CommandRun | FileChange:
    data = history[-1][1]
    tool, args, directory = data["tool"], data["input"], data.get("cwd") or None
    if tool not in _COMMAND_IN:
        return _opencode_file_change(history)
    if tool == "shell" and args.get("workdir") is not None:
        directory = _opencode_path(args["workdir"], directory)
    return CommandRun(args.get(_COMMAND_IN[tool]), directory)


def _opencode_turn_end(history: list[tuple[str, dict]]) -> TurnEnd:
    """The turn is what the program reported since the last prompt. `history` holds only calls
    that were let through; without a prompt in it the turn's beginning was not seen."""
    session = history[-1][1].get("sessionID")
    unknown = TurnEnd(**dict.fromkeys(WHAT_THE_TURN_HELD), repeated_stop=None,
                      session_id=session, conversation=session)
    prompts = [number for number, (name, _) in enumerate(history) if name == PROMPT]
    if not prompts:
        return unknown
    turn = history[prompts[-1]:-1]
    calls = [(data["tool"], data["input"]) for name, data in turn if name == BEFORE]
    commands = [args[_COMMAND_IN[tool]] for tool, args in calls if tool in _COMMAND_IN]
    waiting = [args["command"] for tool, args in calls if tool == "shell" and args.get("background") is True]
    asked = any(tool == "question" for tool, _ in calls)
    called_by_name = {args["id" if tool == "skill" else "agent"]
                      for tool, args in calls if tool in ("skill", "subagent")}
    texts = {(data["assistantMessageID"], data["ordinal"]): data["text"]
             for name, data in turn if name == oe.TEXT_EVENT}
    return replace(
        unknown,
        said_by_user=turn[0][1]["prompt"]["text"],
        said_by_agent="\n".join(texts.values()),
        skills_used=turn_end.SATISFYING_SKILLS & called_by_name,
        asked_user=asked,
        started_long_job=any(long_job_detect.detect(command) for command in commands),
        armed_wake_up=bool(waiting),
        sought_closure=asked or any(timer_arm_detect._SLEEP_RE.search(command) for command in waiting),
        repeated_stop=any(name == HOLD for name, _ in turn),
    )


_PATCH_HEADER = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)


def _codex_file_change(history: list[tuple[str, dict]]) -> FileChange:
    data = history[-1][1]
    assert data["tool_name"] == "apply_patch", data["tool_name"]
    return FileChange(tuple(_PATCH_HEADER.findall(data["tool_input"]["command"])), data["session_id"])


def _codex_action(history: list[tuple[str, dict]]) -> CommandRun | FileChange:
    data = history[-1][1]
    if data["tool_name"] == "apply_patch":
        return _codex_file_change(history)
    assert data["tool_name"] == "Bash", data["tool_name"]
    return CommandRun(data["tool_input"]["command"], data["cwd"])


def _codex_turn_end(history: list[tuple[str, dict]]) -> TurnEnd:
    data = history[-1][1]
    return TurnEnd(**dict.fromkeys(WHAT_THE_TURN_HELD), repeated_stop=data["stop_hook_active"],
                   session_id=data["session_id"], conversation=data["session_id"])


TRANSLATE = {
    (PLAN_GATE, OPENCODE): _opencode_file_change,
    (CANON_GUARD, OPENCODE): _opencode_action,
    (TURN_END, OPENCODE): _opencode_turn_end,
    (PLAN_GATE, CODEX): _codex_file_change,
    (CANON_GUARD, CODEX): _codex_action,
    (TURN_END, CODEX): _codex_turn_end,
}


# --- a machine of its own for the bridge and the rules -------------------------------------------------

def _hook_words() -> Host:
    """The names of actions that today's refusals carry to OpenCode."""
    spec = importlib.util.spec_from_file_location("turn_end_hook_words", SCRIPTS_DIR / HOOK_OF[TURN_END])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module._HOST


PREPARED_MODEL = """#!{python}
import json, pathlib, sys
here = pathlib.Path(__file__).parent
with open(here / "asked.jsonl", "a", encoding="utf-8") as out:
    out.write(json.dumps(sys.stdin.read() or sys.argv[-1]) + "\\n")
answer = (here / "answer").read_text(encoding="utf-8")
print(json.dumps({{"type": "text", "sessionID": "ses_2", "part": {{"text": answer}}}}))
print(json.dumps({{"type": "step_finish", "sessionID": "ses_2", "part": {{"tokens": {{"input": 1, "output": 1}}}}}}))
"""
PROVIDER = {"provider": {"stub": {"npm": "@ai-sdk/openai-compatible",
                                  "options": {"baseURL": "http://127.0.0.1:9/v1"}, "models": {"stub-model": {}}}}}


@dataclass
class World:
    tmp_path: Path
    monkeypatch: pytest.MonkeyPatch
    canon: Path
    programs: Path
    elsewhere: Path
    repo: Path
    """A directory whose code the plan gate covers. It does not exist: nothing here writes a file."""
    asked: list[str] = field(default_factory=list)
    """The prompts the rule put to its model."""

    def prepare_model(self, answer: str) -> None:
        (self.programs / "answer").write_text(answer, encoding="utf-8")
        self.asked.clear()

    def model(self, argv, *, timeout, stdin=""):
        self.asked.append(stdin or argv[-1])
        return advisor.RunResult(0, (self.programs / "answer").read_text(encoding="utf-8"), "")

    def take_program_calls(self) -> list[str]:
        """The prompts put to the prepared program since this was last asked."""
        record = self.programs / "asked.jsonl"
        if not record.exists():
            return []
        prompts = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
        record.unlink()
        return prompts

    def forget_refusals(self) -> None:
        """A turn end is refused once per message; the next asker must not find it already refused."""
        shutil.rmtree(self.tmp_path / "home" / "state" / "turn-gate", ignore_errors=True)


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    home, canon = _canon_home(tmp_path)
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "git").symlink_to(shutil.which("git"))
    program = programs / "opencode"
    program.write_text(PREPARED_MODEL.format(python=sys.executable), encoding="utf-8")
    program.chmod(0o755)
    config = home / ".config" / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps(PROVIDER), encoding="utf-8")

    for name in ("AGENT_RECURSION_DEPTH", "AGENTCTL_LIVE_JUDGES", "XDG_CONFIG_HOME",
                 "CLAUDE_CANON_ROOTS_FILE", NORM_HANDOFF_ENV, JUDGE_CHILD_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(programs))
    monkeypatch.setenv("CLAUDE_INSTRUCTIONS_REPO", str(canon))
    monkeypatch.setenv("CLAUDE_SELF_DIAGNOSE_STORE", str(tmp_path / "findings.jsonl"))
    environment = _env(tmp_path)
    for name in set(os.environ) - set(environment):
        monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    states = config_root.agentctl_state_dir()
    assert tmp_path in states.parents
    states.mkdir(parents=True)
    for node in ("PLANNING", "EXECUTING"):
        (states / f"{_session(node)}.json").write_text(
            json.dumps({"session_id": _session(node), "task_id": "t", "node": node, "weight_class": "SUBSTANTIVE"}),
            encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    return World(tmp_path, monkeypatch, canon, programs, elsewhere, unexempt_dir(tmp_path, "repo"))


def _session(node: str) -> str:
    return f"ses_{node.lower()}"


# --- the events ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    rule: str
    program: str
    name: str
    history: Callable[[World], list[tuple[str, dict]]]
    """What the program reported, oldest first; the last entry is the event to judge."""
    verdict: str
    because: str = ""
    """A part of the refusal, written out by hand."""
    missing: tuple[str, ...] = ()
    model_says: str = "NO"

    def __str__(self) -> str:
        return f"{self.rule}-{self.program}-{self.name}".replace(" ", "-")


def _acts(world, tool, session="ses_t", cwd=None, **args) -> tuple[str, dict]:
    return BEFORE, _call(world.elsewhere if cwd is None else cwd, tool, args, sessionID=session)


def _writes(world, path, **more) -> list[tuple[str, dict]]:
    return [_acts(world, "write", path=str(path), content="x = 1\n", **more)]


def _runs(world, command, **more) -> list[tuple[str, dict]]:
    return [_acts(world, "shell", command=command, **more)]


def _without(history: list[tuple[str, dict]], name: str) -> list[tuple[str, dict]]:
    [(event, data)] = history
    return [(event, {**data, name: ""})]


def _turn(world, said_by_user, *happened) -> list[tuple[str, dict]]:
    """A turn from its prompt to its end."""
    prompt = {**_fixture(world.tmp_path, "prompt.json"), "sessionID": "ses_t", "cwd": str(world.elsewhere)}
    return [(PROMPT, {**prompt, "prompt": {**prompt["prompt"], "text": said_by_user}}), *happened, _ends(world)]


def _says(world, text, message="msg_0", ordinal=0) -> tuple[str, dict]:
    return oe.TEXT_EVENT, {**_text_data(text, ordinal=ordinal, message=message), "cwd": str(world.elsewhere)}


def _ends(world) -> tuple[str, dict]:
    return IDLE, {"sessionID": "ses_t", "background": [], "cwd": str(world.elsewhere)}


def _held(world) -> tuple[str, dict]:
    return HOLD, {"sessionID": "ses_t", "text": "a refusal", "metadata": {"source": "agent-gates"}}


def _patch(*headers: str) -> str:
    body = "".join(f"*** {header}\n" + ("+x = 1\n" if header.startswith("Add") else "") for header in headers)
    return f"*** Begin Patch\n{body}*** End Patch\n"


def _codex(world, event, session="ses_t", cwd=None, **more) -> list[tuple[str, dict]]:
    return [(event, {"hook_event_name": event, "session_id": session, "transcript_path": None,
                     "cwd": str(cwd or world.elsewhere), **more})]


def _patches(world, *headers, session="ses_t") -> list[tuple[str, dict]]:
    return _codex(world, "PreToolUse", session, tool_name="apply_patch", tool_input={"command": _patch(*headers)})


def _codex_runs(world, command, cwd=None) -> list[tuple[str, dict]]:
    return _codex(world, "PreToolUse", cwd=cwd, tool_name="Bash", tool_input={"command": command})


def _codex_stops(world, repeated, **more) -> list[tuple[str, dict]]:
    return _codex(world, "Stop", stop_hook_active=repeated, last_assistant_message="Here is the list.", **more)


PLAIN_ASK = "list the files"
FEEDBACK = "why did you skip the tests? you should have run them"
QUESTION = "The branch is ready to go. Shall I push it?"
LAUNCH = "nohup ./train.sh &"
PLANNING, EXECUTING = _session("PLANNING"), _session("EXECUTING")
UNAPPROVED = "session is in node=PLANNING"
IN_CANON = "Refusing to modify canon ("

CASES = [
    Case(PLAN_GATE, OPENCODE, "code before approval",
         lambda w: _writes(w, w.repo / "module.py", session=PLANNING), REFUSE, UNAPPROVED),
    Case(PLAN_GATE, OPENCODE, "code after approval",
         lambda w: _writes(w, w.repo / "module.py", session=EXECUTING), ALLOW),
    Case(PLAN_GATE, OPENCODE, "text before approval",
         lambda w: _writes(w, w.repo / "notes.txt", session=PLANNING), ALLOW),
    Case(PLAN_GATE, OPENCODE, "recorded write",
         lambda w: [(BEFORE, _fixture(w.tmp_path, "write_before.json"))], ALLOW),
    Case(PLAN_GATE, OPENCODE, "code in an unnamed session",
         lambda w: _without(_writes(w, w.repo / "module.py"), "sessionID"), CANNOT_JUDGE, missing=("session_id",)),
    Case(PLAN_GATE, OPENCODE, "relative path in an unknown directory",
         lambda w: _without(_writes(w, "notes.txt"), "cwd"), CANNOT_JUDGE, missing=("path",)),

    Case(CANON_GUARD, OPENCODE, "write into canon",
         lambda w: _writes(w, w.canon / "new.txt"), REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "edit in canon by a home path",
         lambda w: [_acts(w, "edit", path="~/claude-agent-instructions/tracked.txt", oldString="x", newString="y")],
         REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "write into canon by the plugin's editor",
         lambda w: [_acts(w, "agent_write", path=str(w.canon / "new.txt"), content="x = 1\n")], REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "relative path in a session inside canon",
         lambda w: _writes(w, "new.txt", cwd=w.canon), REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "write elsewhere",
         lambda w: _writes(w, w.elsewhere / "new.txt"), ALLOW),
    Case(CANON_GUARD, OPENCODE, "commit in canon",
         lambda w: _runs(w, "git commit -m x", workdir=str(w.canon)), REFUSE,
         "Refusing to run `git commit` in canon"),
    Case(CANON_GUARD, OPENCODE, "redirect into canon",
         lambda w: _runs(w, "echo hi > new.txt", workdir=str(w.canon)), REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "redirect in a relative directory",
         lambda w: _runs(w, "echo hi > new.txt", workdir="."), ALLOW),
    Case(CANON_GUARD, OPENCODE, "redirect in a directory under home",
         lambda w: _runs(w, "echo hi > new.txt", workdir="~/claude-agent-instructions"), REFUSE, IN_CANON),
    Case(CANON_GUARD, OPENCODE, "commit from code in canon",
         lambda w: [_acts(w, "execute", code="git commit -m x", cwd=w.canon)], REFUSE,
         "Refusing to run `git commit` in canon"),
    Case(CANON_GUARD, OPENCODE, "status in canon",
         lambda w: _runs(w, "git status", workdir=str(w.canon)), ALLOW),
    Case(CANON_GUARD, OPENCODE, "recorded command",
         lambda w: [(BEFORE, _fixture(w.tmp_path, "shell_before.json"))], ALLOW),
    Case(CANON_GUARD, OPENCODE, "relative path in an unknown directory",
         lambda w: _without(_writes(w, "new.txt"), "cwd"), CANNOT_JUDGE, missing=("path",)),
    Case(CANON_GUARD, OPENCODE, "commit in an unknown directory",
         lambda w: _without(_runs(w, "git commit -m x"), "cwd"), CANNOT_JUDGE, missing=("cwd",)),
    Case(CANON_GUARD, OPENCODE, "shell call without a command",
         lambda w: [_acts(w, "shell")], CANNOT_JUDGE, missing=("command",)),

    Case(TURN_END, OPENCODE, "nothing owed",
         lambda w: _turn(w, PLAIN_ASK, _says(w, "Here is the list.")), ALLOW),
    Case(TURN_END, OPENCODE, "feedback unanswered",
         lambda w: _turn(w, FEEDBACK, _says(w, "Tests were slow.")), REFUSE,
         "carried an agent-behavior-feedback signal", model_says="YES"),
    Case(TURN_END, OPENCODE, "no feedback in the model's view",
         lambda w: _turn(w, FEEDBACK, _says(w, "Tests were slow.")), ALLOW),
    Case(TURN_END, OPENCODE, "feedback answered by the skill",
         lambda w: _turn(w, FEEDBACK, _acts(w, "skill", id="self-improvement"), _says(w, "Tests were slow.")),
         ALLOW, model_says="YES"),
    Case(TURN_END, OPENCODE, "feedback met with another skill",
         lambda w: _turn(w, FEEDBACK, _acts(w, "skill", id="planner"), _says(w, "Tests were slow.")), REFUSE,
         "carried an agent-behavior-feedback signal", model_says="YES"),
    Case(TURN_END, OPENCODE, "feedback answered by an agent of that name",
         lambda w: _turn(w, FEEDBACK, _acts(w, "subagent", agent="self-improvement", description="d", prompt="p"),
                         _says(w, "Tests were slow.")), ALLOW, model_says="YES"),
    Case(TURN_END, OPENCODE, "decision asked by the tool and in prose",
         lambda w: _turn(w, PLAIN_ASK, _acts(w, "question", questions=[]), _says(w, QUESTION)),
         ALLOW, model_says="YES"),
    Case(TURN_END, OPENCODE, "decision put off by a timer",
         lambda w: _turn(w, PLAIN_ASK, *_runs(w, "sleep 2", background=True), _says(w, QUESTION)),
         ALLOW, model_says="YES"),
    Case(TURN_END, OPENCODE, "long job from code",
         lambda w: _turn(w, PLAIN_ASK, _acts(w, "execute", code=LAUNCH), _says(w, "Started.")), REFUSE,
         "armed no harness-tracked auto-wake"),
    Case(TURN_END, OPENCODE, "decision asked in prose",
         lambda w: _turn(w, PLAIN_ASK, _says(w, QUESTION)), REFUSE,
         "decision posed to the user in prose instead of via", model_says="YES"),
    Case(TURN_END, OPENCODE, "decision asked in a later message with the first text reported again",
         lambda w: _turn(w, PLAIN_ASK, _says(w, "Here is the list."), _says(w, "It is long.", ordinal=1),
                         _says(w, QUESTION, "msg_1"), _says(w, "Here is the list.")), REFUSE,
         "decision posed to the user in prose instead of via", model_says="YES"),
    Case(TURN_END, OPENCODE, "long job without a wake-up",
         lambda w: _turn(w, PLAIN_ASK, *_runs(w, LAUNCH), _says(w, "Started.")), REFUSE,
         "armed no harness-tracked auto-wake"),
    Case(TURN_END, OPENCODE, "long job with a waiter",
         lambda w: _turn(w, PLAIN_ASK, *_runs(w, LAUNCH), *_runs(w, "tail --pid=1 -f log", background=True),
                         _says(w, "Started.")), ALLOW),
    Case(TURN_END, OPENCODE, "second stop after a refusal",
         lambda w: [*_turn(w, PLAIN_ASK, *_runs(w, LAUNCH), _says(w, "Started.")), _held(w), _ends(w)], ALLOW),
    Case(TURN_END, OPENCODE, "new turn after a refused one",
         lambda w: [*_turn(w, PLAIN_ASK, *_runs(w, LAUNCH), _says(w, "Started.")), _held(w), _ends(w),
                    *_turn(w, "start it again", *_runs(w, LAUNCH), _says(w, "Started again.", "msg_1"))],
         REFUSE, "armed no harness-tracked auto-wake"),
    Case(TURN_END, OPENCODE, "session not watched from its prompt",
         lambda w: [_ends(w)], CANNOT_JUDGE, missing=("repeated_stop",)),

    Case(PLAN_GATE, CODEX, "two files one of them code before approval",
         lambda w: _patches(w, f"Update File: {w.repo}/notes.txt", f"Add File: {w.repo}/module.py", session=PLANNING),
         REFUSE, UNAPPROVED),
    Case(PLAN_GATE, CODEX, "code deleted before approval",
         lambda w: _patches(w, f"Delete File: {w.repo}/module.py", session=PLANNING), REFUSE, UNAPPROVED),
    Case(PLAN_GATE, CODEX, "text renamed to code before approval",
         lambda w: _patches(w, f"Update File: {w.repo}/notes.txt", f"Move to: {w.repo}/module.py", session=PLANNING),
         REFUSE, UNAPPROVED),
    Case(PLAN_GATE, CODEX, "text before approval",
         lambda w: _patches(w, f"Update File: {w.repo}/notes.txt", session=PLANNING), ALLOW),
    Case(PLAN_GATE, CODEX, "code after approval",
         lambda w: _patches(w, f"Add File: {w.repo}/module.py", session=EXECUTING), ALLOW),
    Case(PLAN_GATE, CODEX, "relative header",
         lambda w: _patches(w, "Update File: notes.txt", session=PLANNING), CANNOT_JUDGE, missing=("path",)),

    Case(CANON_GUARD, CODEX, "two files one of them in canon",
         lambda w: _patches(w, f"Add File: {w.elsewhere}/new.txt", f"Update File: {w.canon}/tracked.txt"),
         REFUSE, IN_CANON),
    Case(CANON_GUARD, CODEX, "two files elsewhere",
         lambda w: _patches(w, f"Add File: {w.elsewhere}/a.txt", f"Add File: {w.elsewhere}/b.txt"), ALLOW),
    Case(CANON_GUARD, CODEX, "patch that names no file",
         lambda w: _patches(w), CANNOT_JUDGE, missing=("path",)),
    Case(CANON_GUARD, CODEX, "relative header",
         lambda w: _patches(w, "Add File: new.txt"), CANNOT_JUDGE, missing=("path",)),
    Case(CANON_GUARD, CODEX, "commit in canon",
         lambda w: _codex_runs(w, "git commit -m x", cwd=w.canon), REFUSE, "Refusing to run `git commit` in canon"),
    Case(CANON_GUARD, CODEX, "status in canon",
         lambda w: _codex_runs(w, "git status", cwd=w.canon), ALLOW),

    Case(TURN_END, CODEX, "no transcript",
         lambda w: _codex_stops(w, False), CANNOT_JUDGE, missing=WHAT_THE_TURN_HELD),
    Case(TURN_END, CODEX, "transcript of an unstable format",
         lambda w: _codex_stops(w, False, transcript_path=str(w.tmp_path / "rollout.jsonl")),
         CANNOT_JUDGE, missing=WHAT_THE_TURN_HELD),
    Case(TURN_END, CODEX, "repeated stop",
         lambda w: _codex_stops(w, True), ALLOW),
]
OPENCODE_CASES = [case for case in CASES if case.program == OPENCODE]


# --- asking the rules and the bridge ------------------------------------------------------------------------

def _is_judged(case: Case, name: str) -> bool:
    return name in ({IDLE, "Stop"} if case.rule == TURN_END else {BEFORE, "PreToolUse"})


def _rule_answers(world: World, case: Case, words: Host | None = None) -> list[Decision]:
    """The rule's answer to every event of the history it is asked about, in a hook's environment."""
    history = case.history(world)
    world.prepare_model(case.model_says)
    host = words or (_hook_words() if case.program == OPENCODE else Host())
    answers = []
    for number, (name, data) in enumerate(history, 1):
        if not _is_judged(case, name):
            continue
        # Between two stops of one turn too: the second must pass for being a repeated one.
        world.forget_refusals()
        event = TRANSLATE[case.rule, case.program](history[:number])
        directory = getattr(event, "cwd", None) or data.get("cwd") or str(world.elsewhere)
        with world.monkeypatch.context() as patch:
            if case.program == OPENCODE:
                for key, value in oe.hook_env(data["sessionID"], directory).items():
                    patch.setenv(key, value)
            patch.chdir(directory)
            answers.append(_ask(world, case.rule, event, host))
    return answers


def _ask(world: World, rule: str, event, host: Host) -> Decision:
    if rule == PLAN_GATE:
        return plan_gate.decide(event, host)
    if rule == CANON_GUARD:
        return canon_guard.decide(event, host)
    call = turn_end.JudgeLimit(cap_s=60, min_call_s=1)
    return turn_end.decide(
        event, host, model=world.model, binary_ask_judge=advisor.judge_binary_ask,
        load_state=FileStateStore(config_root.agentctl_state_dir()).load,
        limits=turn_end.Limits(judge_budget.JudgeBudget(300, 1, clock=time.monotonic), call, call, call, call))


def _counts_as(program: str, decision: Decision) -> str:
    if decision.verdict != CANNOT_JUDGE:
        return decision.verdict
    return REFUSE if REFUSE in {COUNTS_AS[program, fact] for fact in decision.missing} else ALLOW


def _bridge_answers(world: World, case: Case) -> tuple[list[dict], list[str]]:
    """The bridge's answer to every event the rule is asked about, and what its model was asked then."""
    world.prepare_model(case.model_says)
    world.forget_refusals()
    answers, asked = [], []
    for name, data in case.history(world):
        if name == HOLD:
            continue
        world.take_program_calls()
        answer = _verdict(_event(world.tmp_path, name, data, []))
        if _is_judged(case, name):
            answers.append(answer)
            asked += world.take_program_calls()
        else:
            assert answer["decision"] == "allow", name
    return answers, asked


# --- the tests -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", CASES, ids=str)
def test_the_rule_gives_the_answer_written_for_the_event(world, case):
    decision = _rule_answers(world, case)[-1]
    assert (decision.verdict, set(decision.missing)) == (case.verdict, set(case.missing)), decision
    assert case.because in decision.reason
    assert bool(case.because) == (case.verdict == REFUSE)


@pytest.mark.parametrize("case", OPENCODE_CASES, ids=str)
def test_the_rule_answers_an_opencode_event_as_the_bridge_does(world, case):
    bridge, bridge_asked = _bridge_answers(world, case)
    rule = _rule_answers(world, case)
    assert len(bridge) == len(rule) > 0
    for theirs, ours in zip(bridge, rule, strict=True):
        refused = _counts_as(OPENCODE, ours) == REFUSE
        assert theirs["decision"] == ("deny" if refused else "allow"), (theirs, ours)
        if refused and ours.verdict == CANNOT_JUDGE:
            [fact] = ours.missing
            assert theirs["reason"].startswith(f"refused: {BRIDGE_REFUSAL_CLASS[fact]} ")
        if ours.verdict == REFUSE:
            hook = HOOK_OF[case.rule]
            assert theirs["script"] == hook
            assert theirs["reason"] == (ours.reason if case.rule == TURN_END
                                        else oe.hook_deny_reason(hook, ours.reason))
    assert bridge_asked == world.asked


@pytest.mark.parametrize("lost, bridge_class", [("cwd", "directory"), ("sessionID", "rows-snapshot")])
def test_the_bridge_refuses_a_call_the_rule_could_allow(world, lost, bridge_class):
    """The bridge judges no call without a directory or a session, needed by the rule or not."""
    case = Case(CANON_GUARD, OPENCODE, f"write elsewhere without {lost}",
                lambda w: _without(_writes(w, w.elsewhere / "new.txt"), lost), ALLOW)
    [ours], ([theirs], _) = _rule_answers(world, case), _bridge_answers(world, case)
    assert ours.verdict == ALLOW
    assert theirs["decision"] == "deny" and theirs["reason"].startswith(f"refused: {bridge_class} ")


def test_a_path_opencode_may_open_under_another_name_reaches_no_rule(world):
    case = Case(CANON_GUARD, OPENCODE, "curly quote", lambda w: _writes(w, w.elsewhere / "it\u2019s.txt"), REFUSE)
    with pytest.raises(oe.UnresolvablePath):
        _rule_answers(world, case)
    [theirs], _ = _bridge_answers(world, case)
    assert theirs["decision"] == "deny" and theirs["reason"].startswith("refused: path-form ")


def test_a_tool_without_a_translation_is_not_taken_for_another(world):
    with pytest.raises(AssertionError, match="patch"):
        _opencode_action([_acts(world, "patch", patchText=_patch())])
    with pytest.raises(AssertionError, match="spawn_agent"):
        _codex_action(_codex(world, "PreToolUse", tool_name="spawn_agent", tool_input={"command": "ls"}))
    with pytest.raises(AssertionError, match="Bash"):
        _codex_file_change(_codex_runs(world, _patch("Add File: /x.py")))


def test_the_model_is_asked_about_feedback_and_about_a_question(world):
    """Without this an unreachable model would agree with a rule that asks none."""
    asking = {case.name for case in OPENCODE_CASES
              if case.rule == TURN_END and _rule_answers(world, case) and world.asked}
    assert asking == {"feedback unanswered", "no feedback in the model's view", "feedback answered by the skill",
                      "feedback answered by an agent of that name", "feedback met with another skill",
                      "decision asked in prose",
                      "decision asked in a later message with the first text reported again",
                      "decision asked by the tool and in prose", "decision put off by a timer"}


def test_a_question_and_a_timer_are_told_apart(world):
    """Either one alone keeps the prose question unrefused, so the answers do not show both facts."""
    def facts(*happened):
        event = _opencode_turn_end(_turn(world, PLAIN_ASK, *happened))
        return event.asked_user, event.sought_closure

    assert facts() == (False, False)
    assert facts(_acts(world, "question", questions=[])) == (True, True)
    assert facts(*_runs(world, "sleep 2", background=True)) == (False, True)
    assert facts(*_runs(world, "sleep 2")) == (False, False)
    assert facts(*_runs(world, "tail --pid=1 -f log", background=True)) == (False, False)


def test_no_translation_builds_a_claude_code_payload(world, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("a translation went through the Claude Code form")

    for name in ("build_payload", "claude_input", "claude_tool", "transcript_records", "turn_end_record"):
        monkeypatch.setattr(oe, name, forbidden)
    for case in CASES:
        event = TRANSLATE[case.rule, case.program](case.history(world))
        assert isinstance(event, (CommandRun, FileChange, TurnEnd))


def test_the_table_of_what_each_program_supplies_matches_the_answers(world):
    verdicts, missing = defaultdict(set), defaultdict(set)
    for case in CASES:
        for decision in _rule_answers(world, case):
            verdicts[case.rule, case.program].add(decision.verdict)
            missing[case.rule, case.program].update(decision.missing)
    found = {pair: (verdicts[pair] >= {ALLOW, REFUSE}, missing[pair]) for pair in verdicts}
    assert found == {pair: (supply.decides, set(supply.can_lack)) for pair, supply in SUPPLIES.items()}


def test_every_way_to_count_a_missing_fact_is_used_by_an_event():
    assert set(COUNTS_AS) == {(case.program, fact) for case in CASES for fact in case.missing}


def test_a_refusal_can_name_opencodes_own_question_tool(world):
    """Today's refusals reach OpenCode with Claude Code's names; the rule takes them from the host."""
    [case] = [case for case in OPENCODE_CASES if case.name == "decision asked in prose"]
    [today] = _rule_answers(world, case)
    [named] = _rule_answers(world, case, Host(question_tool="question"))
    assert today.verdict == named.verdict == REFUSE
    assert "via AskUserQuestion." in today.reason
    assert "via question." in named.reason and "AskUserQuestion" not in named.reason
