#!/usr/bin/env python3
"""Ask the plan gate, the canon guard and the turn-end check about the same OpenCode events twice, once from
the event itself and once through their Claude Code hook files, and report every difference.

    opencode-rule-compare.py coverage    does the event set show every text the way of asking can change?
    opencode-rule-compare.py run         play the set both ways and compare answers, model prompts and records
    opencode-rule-compare.py observed    are the event forms of the set the ones a live OpenCode sent?

Agreement speaks about the two ways at the commit `run` names; that the answers are the ones the rules gave
before OpenCode's events reached them directly is the business of tests/test_opencode_direct_rules.py.
The set is tests/fixtures/opencode_rules/events.jsonl, one history a line. Everything runs on a throwaway
machine under a temporary directory, with a program that answers from the set in the place of the model.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from agentctl import state as engine  # noqa: E402
from lib import opencode_event_forms as forms  # noqa: E402
from lib import opencode_events as oe  # noqa: E402
from lib import opencode_launch  # noqa: E402
from lib.opencode_rules import CANON_GUARD, PLAN_GATE, RULE_OF_HOOK, TURN_END  # noqa: E402

EVENTS = SCRIPTS / "tests" / "fixtures" / "opencode_rules" / "events.jsonl"
RECORDED_EVENTS = SCRIPTS / "tests" / "fixtures" / "opencode_events"
BEFORE, AFTER, PROMPT, IDLE = "tool.execute.before", "tool.execute.after", "session.prompt", "experimental.idle"
OLD, NEW = "old", "new"

CLAUDE_CODE_NAME = re.compile(
    r"AskUserQuestion|CronCreate|ScheduleWakeup|ExitPlanMode|EnterPlanMode|TodoWrite|NotebookEdit"
    r"|Bash\(run_in_background:\s*true\)|run_in_background|/loop\b|scheduled (?:job|wake-?up)")
WAKES_THE_AGENT = re.compile(r"\bauto-wake|\bwake-up\b")
IN_OPENCODE_TERMS = (
    ("AskUserQuestion", "OpenCode `question` call"),
    ("Bash(run_in_background:true)", "shell(background:true)"),
    (" — or a `CronCreate` peek", ""),
    (", and `ScheduleWakeup` no-ops outside /loop", ""),
)


class BadSet(Exception):
    """The event set, or what stands beside it, cannot be used."""


# ---- the event set --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Event:
    name: str
    data: dict
    decision: str
    recorded: bool

    @property
    def form(self) -> str:
        return forms.form(self.name, self.data)


@dataclass(frozen=True)
class Case:
    name: str
    rule: str
    events: list[Event]
    session: str = "ses_t"
    child: bool = False
    says: list[str] = field(default_factory=list)
    """Parts of the refusals the hook files give; `coverage` takes the texts they stand in for shown."""
    answers: dict[str, str] = field(default_factory=dict)
    """What the model answers to each judge the case asks."""
    finding: bool = False

    @property
    def last(self) -> Event:
        return self.events[-1]


def _event(raw: dict, number: int, session: str) -> Event:
    raw = dict(raw)
    name, decision, recorded = raw.pop("event"), raw.pop("decision", "allow"), raw.pop("recorded", False)
    data = {"sessionID": raw.pop("session", session), "cwd": raw.pop("cwd", "@ELSEWHERE@")}
    if name == PROMPT:
        data |= {"messageID": f"msg_{number}", "metadata": None, "delivery": "steer",
                 "prompt": {"text": raw.pop("text"), "files": [], "agents": None, "skills": None}}
    elif name == oe.TEXT_EVENT:
        data |= {"assistantMessageID": f"msg_{raw.pop('message', number)}", "ordinal": 0, "text": raw.pop("text")}
    elif name == IDLE:
        data |= {"background": []}
    else:
        call = raw.pop("call", number)
        data |= {"id": f"call_{call}", "tool": raw.pop("tool")}
        if name != oe.REFUSED_EVENT:
            data |= {"agent": "build", "messageID": f"msg_{call}", "input": raw.pop("input")}
        if name == AFTER:
            data |= {"status": "completed", "result": {"output": raw.pop("output"), "content": []}}
    if raw:
        raise BadSet(f"an event of {name} carries unknown fields {sorted(raw)}")
    return Event(name, data, decision, recorded)


def read_set(path: Path) -> list[Case]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = json.loads(line)
        session = "ses_of_opencode" if raw.get("child") else raw.get("session", "ses_t")
        raw["events"] = [_event(event, number, session) for number, event in enumerate(raw["events"])]
        cases.append(Case(**raw))
    names = [case.name for case in cases]
    if len(set(names)) != len(names):
        raise BadSet("two histories have one name")
    return cases


def recorded_shapes() -> list[dict[str, str]]:
    events = [json.loads(path.read_text(encoding="utf-8"))
              for path in sorted(RECORDED_EVENTS.glob("*.json")) if path.name != "sources.json"]
    return [forms.shape(event) for event in events if "synthetic" not in event]


# ---- coverage -------------------------------------------------------------------------------------------

def _refused_call_before_the_end(case: Case) -> bool:
    return case.last.name == IDLE and any(e.name == BEFORE and e.decision == "deny" for e in case.events)


def _after_a_refused_stop(case: Case) -> list[str]:
    stops = [number for number, event in enumerate(case.events) if event.name == IDLE and event.decision == "deny"]
    return [event.name for event in case.events[stops[0] + 1:]] if stops else []


def _goes_on_without_a_message(case: Case) -> bool:
    names = _after_a_refused_stop(case)
    return BEFORE in names and IDLE in names and PROMPT not in names


def _judged_once(case: Case) -> bool:
    """A stop after a refused one is let go whatever the turn held, so only the first stop shows what was known."""
    return [event for event in case.events if event.name == IDLE] == [case.last]


def _judged_once_with(tool: str, **given: object) -> Callable[[Case], bool]:
    return lambda case: _judged_once(case) and any(
        event.name == BEFORE and event.data["tool"] == tool and given.items() <= event.data["input"].items()
        for event in case.events)


def _texts_since_the_message(case: Case) -> int:
    names = [event.name for event in case.events]
    return names[max((n for n, name in enumerate(names) if name == PROMPT), default=0):].count(oe.TEXT_EVENT)


def _announces_a_text_again(case: Case) -> bool:
    texts = [event.data["assistantMessageID"] for event in case.events if event.name == oe.TEXT_EVENT]
    return _judged_once(case) and len(set(texts)) < len(texts)


SITUATIONS: dict[str, Callable[[Case], bool]] = {
    **{f"{rule} {decision}": lambda case, rule=rule, decision=decision:
       case.rule == rule and case.last.decision == decision
       for rule in (PLAN_GATE, CANON_GUARD, TURN_END) for decision in ("allow", "deny")},
    **{f"{rule} in a {kind} session": lambda case, rule=rule, child=kind == "child":
       case.rule == rule and case.child is child
       for rule in (PLAN_GATE, CANON_GUARD, TURN_END) for kind in ("root", "child")},
    "no working directory": lambda case: any(event.data["cwd"] == "" for event in case.events),
    "no path": lambda case: any(e.data.get("tool") == "write" and "path" not in e.data["input"] for e in case.events),
    "no session": lambda case: any(event.data["sessionID"] == "" for event in case.events),
    "a call refused earlier in the turn": _refused_call_before_the_end,
    "a second stop": lambda case: _after_a_refused_stop(case) == [IDLE],
    "a turn going on without a new message": _goes_on_without_a_message,
    "a question by the tool before the only stop": _judged_once_with("question"),
    "a background sleep before the only stop": _judged_once_with("shell", command="sleep 2", background=True),
    "a job started from code": _judged_once_with("execute"),
    "a skill run as an agent": _judged_once_with("subagent", agent="self-improvement"),
    "two texts in one turn": lambda case: _judged_once(case) and _texts_since_the_message(case) > 1,
    "a second message": lambda case: _judged_once(case) and [e.name for e in case.events].count(PROMPT) > 1,
    "a text of an earlier turn announced again": _announces_a_text_again,
}


def direct_modules() -> list[Path]:
    """The three rules, the program that asks them and the modules these import from among the rules' own."""
    own = {SCRIPTS / "lib" / f"{name}.py" for name in ("opencode_rules", "opencode_turn", "turn_end_run")}
    found, queue = [], [SCRIPTS / "opencode-rule.py",
                        *(SCRIPTS / "lib" / "rules" / f"{rule}.py" for rule in RULE_OF_HOOK.values())]
    while queue:
        path = queue.pop(0)
        if path in found:
            continue
        found.append(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            else:
                continue
            files = [SCRIPTS / f"{name.replace('.', '/')}.py" for name in names]
            queue += [f for f in files if f.is_file() and (f in own or f.parent == SCRIPTS / "lib" / "rules")]
    return found


def _calls_host(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Host"


def names_of_claude_code() -> dict[str, str]:
    """The value the turn-end hook file gives each field of `Host`."""
    source = (SCRIPTS / "hook-turn-end-gate.py").read_text(encoding="utf-8")
    [host] = [node for node in ast.walk(ast.parse(source)) if _calls_host(node)]
    return {keyword.arg: ast.literal_eval(keyword.value) for keyword in host.keywords}


@dataclass(frozen=True)
class Text:
    where: str
    names: tuple[str, ...]
    text: str


def _written(node: ast.AST, names: dict[str, str]) -> str:
    """The text an expression spells out, a field of `Host` as Claude Code's name and any other value as NUL."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else "\0"
    if isinstance(node, ast.Attribute) and node.attr in names:
        return names[node.attr]
    if isinstance(node, ast.FormattedValue):
        return _written(node.value, names) or "\0"
    joint = "" if isinstance(node, ast.JoinedStr | ast.BinOp) else "\0"
    return joint.join(_written(child, names) for child in ast.iter_child_nodes(node) if not _calls_host(child))


def texts_that_can_differ(path: Path, names: dict[str, str]) -> Iterator[Text]:
    """Every statement that uses a field of `Host` or spells out a name or a way of waiting of Claude Code.

    The values a `Host` is made of are left out: a field's value is shown where the field is used."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    owner = {inner: outer.name for outer in ast.walk(tree) if isinstance(outer, ast.FunctionDef | ast.ClassDef)
             for inner in ast.walk(outer) if inner is not outer}
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or owner.get(node) == "Host":
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        parts = [part for part in ast.iter_child_nodes(node)
                 if isinstance(part, ast.expr | ast.arguments | ast.withitem) and not _calls_host(part)]
        inner = [child for part in parts for child in ast.walk(part)]
        used = [child.attr for child in inner if isinstance(child, ast.Attribute) and child.attr in names]
        spelled = [found.group() for child in inner if isinstance(child, ast.Constant) and isinstance(child.value, str)
                   for pattern in (CLAUDE_CODE_NAME, WAKES_THE_AGENT) if (found := pattern.search(child.value))]
        if used or spelled:
            yield Text(f"{path.name}:{node.lineno} {owner.get(node, '')}".rstrip(),
                       tuple(dict.fromkeys(used + spelled)),
                       "\0".join(_written(part, names) for part in parts))


def coverage(cases: list[Case]) -> list[str]:
    problems = [f"NOT COVERED {name}" for name, shown in SITUATIONS.items() if not any(map(shown, cases))]
    names = names_of_claude_code()
    for path in direct_modules():
        print(f"READ {path.name}")
        problems += [f"NOT COVERED {text.where}: {', '.join(text.names)}"
                     for text in texts_that_can_differ(path, names)
                     if not any(part in text.text for case in cases for part in case.says)]

    recorded = recorded_shapes()
    unrecorded = set()
    for case in cases:
        for event in case.events:
            on_record = forms.shape(event.data) in recorded
            if on_record != event.recorded:
                problems.append(f"WRONG MARK {case.name}: {event.form} is {'' if on_record else 'not '}on record")
            elif not on_record:
                unrecorded.add(event.form)
    for form in sorted(unrecorded):
        print(f"UNRECORDED {form}")
    return problems


# ---- the throwaway machine ------------------------------------------------------------------------------

THROUGH_HOOK_FILES = """import functools, importlib.util, sys
spec = importlib.util.spec_from_file_location("bridge", {bridge!r})
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
bridge.bridge_event = functools.partial(bridge.bridge_event, rules_through_hooks=True)
sys.exit(bridge.main())
"""

MODEL = """#!{python}
import json, pathlib, sys
session = pathlib.Path({session!r})
judges = [json.loads(line) for line in (session / "judges.jsonl").read_text(encoding="utf-8").splitlines()]
judge = [line["judge"] for line in judges if line["kind"] == "started"][-1]
answer = json.loads((session / "answers.json").read_text(encoding="utf-8")).get(judge)
with open(session / "asked.jsonl", "a", encoding="utf-8") as out:
    out.write(json.dumps({{"judge": judge, "prompt": sys.stdin.read() or sys.argv[-1], "answered": answer is not None}}) + "\\n")
if answer is None:
    sys.exit(97)
print(json.dumps({{"type": "text", "sessionID": "ses_model", "part": {{"text": answer}}}}))
print(json.dumps({{"type": "step_finish", "sessionID": "ses_model", "part": {{"tokens": {{"input": 1, "output": 1}}}}}}))
"""

NO_MODEL = """#!{python}
import pathlib, sys
with open(pathlib.Path({session!r}) / "started.txt", "a", encoding="utf-8") as out:
    out.write(" ".join(sys.argv) + "\\n")
sys.exit(97)
"""

PROVIDER = {"provider": {"stub": {"npm": "@ai-sdk/openai-compatible", "models": {"stub-model": {}},
                                  "options": {"baseURL": "http://127.0.0.1:9/v1"}}}}


@dataclass
class Trace:
    """What playing a history left behind."""
    answers: list[dict]
    asked: list[dict]
    judged: list[tuple]
    transcript: list[dict]
    started: list[str]
    """Launchers of a real model the history reached."""
    seconds: list[float]


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class Machine:
    def __init__(self, root: Path) -> None:
        self.session = root / "session"
        self.programs = root / "programs"
        self.elsewhere = root / "elsewhere"
        self.canon = root / "canon"
        for directory in (self.programs, self.elsewhere, self.canon):
            directory.mkdir(parents=True)
        self.places = {
            "@CANON@": str(self.canon), "@ELSEWHERE@": str(self.elsewhere),
            # The plan gate exempts whatever lies under a temporary directory. Nothing is created here.
            "@REPO@": f"/gated-code/{root.name}",
        }
        (self.programs / "git").symlink_to(shutil.which("git"))
        self._program("opencode", MODEL)
        for launcher in ("claude", "agent", "cursor-agent"):
            self._program(launcher, NO_MODEL)
        for file in (self.canon / "tracked.txt", self.elsewhere / "old.txt"):
            file.write_text("x\n", encoding="utf-8")
        for command in (["init", "-q", "-b", "main"], ["add", "."],
                        ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                         "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", str(self.canon), *command], check=True, env=self._environment(None))
        self.bridge = {NEW: SCRIPTS / "opencode-gate-bridge.py", OLD: root / "through_hook_files.py"}
        self.bridge[OLD].write_text(THROUGH_HOOK_FILES.format(bridge=str(self.bridge[NEW])), encoding="utf-8")

    def _program(self, name: str, text: str) -> None:
        path = self.programs / name
        path.write_text(text.format(python=sys.executable, session=str(self.session)), encoding="utf-8")
        path.chmod(0o755)

    def _environment(self, case: Case | None) -> dict[str, str]:
        opencode = self.session / "opencode"
        own = {oe.OWN_SESSION_ENV: case.session} if case and case.child else {}
        return {
            "PATH": str(self.programs), "HOME": str(self.session / "home"), "LANG": "C.UTF-8",
            "TMPDIR": str(self.session / "tmp"),
            "PYTHONPYCACHEPREFIX": str(self.session.parent / "pycache"),
            "CLAUDE_CONFIG_DIR": str(self.session / "agent"), "CLAUDE_AGENT_HOME": str(self.session / "agent"),
            "CLAUDE_INSTRUCTIONS_REPO": str(self.canon),
            "CLAUDE_SELF_DIAGNOSE_STORE": str(self.session / "findings.jsonl"),
            "AGENTCTL_JUDGE_LEDGER": str(self.session / "judges.jsonl"), "AGENT_TELEMETRY_TEST": "1",
            "AGENT_OPENCODE_HOME": str(opencode), **oe.PROJECT_CONFIG_OFF,
            oe.OPENCODE_CONFIG_ENV: str(opencode_launch.launch_config_file(opencode)), **own,
        }

    def _forget(self, case: Case) -> None:
        shutil.rmtree(self.session, ignore_errors=True)
        states = self.session / "agent" / "agentctl" / "state"
        config = self.session / "home" / ".config" / "opencode"
        for directory in (states, config, self.session / "tmp"):
            directory.mkdir(parents=True)
        (config / "opencode.json").write_text(json.dumps(PROVIDER), encoding="utf-8")
        for node in ("PLANNING", "EXECUTING"):
            session = f"ses_{node.lower()}"
            (states / f"{session}.json").write_text(json.dumps(
                {"session_id": session, "task_id": "t", "node": node, "weight_class": "SUBSTANTIVE"}),
                encoding="utf-8")
        done = engine.Stage(1, "the only one", engine.Subject("m", "r"), engine.Means("m", "m"),
                            engine.Actor("in_thread"), engine.Criterion("measurable", "d"),
                            outcome=engine.Outcome(engine.StageStatus.PASSED.value))
        (states / "ses_passed.json").write_text(engine.SessionState(
            "ses_passed", "t", node="VERIFYING", weight_class="SUBSTANTIVE", stages=[done]).to_json(),
            encoding="utf-8")
        (self.session / "answers.json").write_text(json.dumps(case.answers), encoding="utf-8")
        if case.finding:
            (self.session / "findings.jsonl").write_text(json.dumps(
                {"key": "k", "kind": "orphan-leaf", "path": "leaves/x.md", "message": "no index names it",
                 "first_seen": "2026-01-01T00:00:00Z", "status": "open"}) + "\n", encoding="utf-8")

    def play(self, case: Case, way: str) -> Trace:
        self._forget(case)
        environment = self._environment(case)
        answers, seconds = [], []
        for event in case.events:
            started = time.monotonic()
            end = subprocess.run([sys.executable, str(self.bridge[way]), "event", event.name],
                                 input=self.placed(json.dumps(event.data)), env=environment, cwd=self.elsewhere,
                                 capture_output=True, text=True)
            seconds.append(time.monotonic() - started)
            if end.returncode:
                raise BadSet(f"{case.name}: the {way} way ends with {end.returncode} at {event.form}: {end.stderr}")
            answers.append({key: value for key, value in json.loads(end.stdout).items() if key != "digest"})
        started_models = self.session / "started.txt"
        return Trace(
            answers, _lines(self.session / "asked.jsonl"),
            [(row["kind"], row["hook"], row["source"], row.get("judge")) for row in
             _lines(self.session / "judges.jsonl") if row["hook"] == TURN_END],
            [{key: value for key, value in line.items() if key not in ("timestamp", "uuid", "parentUuid")}
             for path in sorted((self.session / "opencode" / "state" / "transcripts").glob("*.jsonl"))
             for line in _lines(path)],
            started_models.read_text(encoding="utf-8").splitlines() if started_models.exists() else [], seconds)

    def placed(self, text: str) -> str:
        for token, place in self.places.items():
            text = text.replace(token, place)
        return text


# ---- the comparison -------------------------------------------------------------------------------------

def bad_pairs(pairs: tuple[tuple[str, str], ...]) -> list[str]:
    """A pair may exchange one name of Claude Code for OpenCode's, or drop advice OpenCode has no means for."""
    return [f"BAD PAIR {old!r} -> {new!r}" for old, new in pairs
            if CLAUDE_CODE_NAME.search(new)
            or not (CLAUDE_CODE_NAME.fullmatch(old) if new else re.search("CronCreate|ScheduleWakeup", old))]


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from _strings(inner)


def _without_quotes(text: str, quotes: list[str]) -> str:
    for number, quote in enumerate(quotes):
        text = text.replace(quote, f"\0{number}\0")
    return text


def _in_opencode_terms(text: str) -> str:
    for old, new in IN_OPENCODE_TERMS:
        text = text.replace(old, new)
    return text


def differences(case: Case, old: Trace, new: Trace, placed: Callable[[str], str] = str) -> list[str]:
    said = sorted({placed(text) for event in case.events for text in _strings(event.data)
                   if CLAUDE_CODE_NAME.search(text)}, key=len, reverse=True)
    found = []
    for event, theirs, ours in zip(case.events, old.answers, new.answers, strict=True):
        refusal, expected = (_without_quotes(answer["reason"] or "", said) for answer in (ours, theirs))
        if theirs["script"] in RULE_OF_HOOK:
            expected = _in_opencode_terms(expected)
            if left := CLAUDE_CODE_NAME.search(refusal):
                found.append(f"DIFFERENCE tool-name {case.name}: {event.form} is refused with {left.group()!r}")
                continue
        if refusal != expected or {**ours, "reason": ""} != {**theirs, "reason": ""}:
            found.append(f"DIFFERENCE answer {case.name}: {event.form}\n  old {theirs}\n  new {ours}")
    for record, theirs, ours in (("judge-input", old.asked, new.asked), ("ledger", old.judged, new.judged),
                                 ("transcript", old.transcript, new.transcript)):
        if theirs != ours:
            found.append(f"DIFFERENCE {record} {case.name}:\n  old {theirs}\n  new {ours}")
    return found


def wrong_labels(case: Case, old: Trace) -> list[str]:
    found = [f"WRONG LABEL {case.name}: {event.form} is answered with {answer['decision']}, not {event.decision}"
             for event, answer in zip(case.events, old.answers, strict=True) if answer["decision"] != event.decision]
    refusals = "\n".join(answer["reason"] or "" for answer in old.answers)
    return found + [f"WRONG LABEL {case.name}: no refusal says {part!r}" for part in case.says if part not in refusals]


def model_problems(case: Case, trace: Trace) -> list[str]:
    return [f"NO ANSWER {case.name}: the set has none for the judge {ask['judge']}"
            for ask in trace.asked if not ask["answered"]] \
        + [f"REAL MODEL {case.name}: {command}" for command in trace.started]


def _spoil_answer(trace: Trace) -> bool:
    refused = trace.answers[-1]["decision"] == "deny"
    trace.answers[-1]["decision"] = "allow"
    return refused


def _spoil_judge_input(trace: Trace) -> bool:
    if trace.asked:
        trace.asked[0]["prompt"] += " "
    return bool(trace.asked)


def _spoil_name(ours: str, theirs: str) -> Callable[[Trace], bool]:
    def spoil(trace: Trace) -> bool:
        reason = trace.answers[-1]["reason"] or ""
        trace.answers[-1]["reason"] = reason.replace(ours, theirs, 1)
        return ours in reason
    return spoil


SPOILS: dict[str, Callable[[Trace], bool]] = {
    "answer": _spoil_answer,
    "judge-input": _spoil_judge_input,
    "tool-name": _spoil_name("OpenCode `question` call", "AskUserQuestion"),
    "background-call": _spoil_name("shell(background:true)", "Bash(run_in_background:true)"),
}
"""Each damages what the direct way left behind and answers whether there was anything of its kind to damage."""


def _times(way: str, seconds: list[float]) -> str:
    return (f"TIME {way} median={statistics.median(seconds):.3f} min={min(seconds):.3f} max={max(seconds):.3f}"
            " seconds an event")


def _commit() -> str:
    def git(*arguments: str) -> str:
        return subprocess.run(["git", "-C", str(SCRIPTS), *arguments], capture_output=True, text=True).stdout.strip()
    return (git("rev-parse", "HEAD") or "unknown") + (" with uncommitted changes" if git("status", "--short") else "")


def run(cases: list[Case], spoil: str | None = None) -> list[str]:
    if not cases:
        raise BadSet("the set has no history")
    problems = bad_pairs(IN_OPENCODE_TERMS)
    seconds: dict[str, list[float]] = {OLD: [], NEW: []}
    with tempfile.TemporaryDirectory(prefix="opencode-rule-compare-") as root:
        machine = Machine(Path(root))
        machine.play(cases[0], OLD)  # fills the bytecode cache, which neither way should be charged for
        for case in cases:
            old, new = (machine.play(case, way) for way in (OLD, NEW))
            seconds[OLD] += old.seconds
            seconds[NEW] += new.seconds
            if spoil and not SPOILS[spoil](new):
                continue
            problems += wrong_labels(case, old) + model_problems(case, old) + model_problems(case, new)
            problems += differences(case, old, new, machine.placed)
            if spoil:
                break
        else:
            if spoil:
                raise BadSet(f"no history can be spoiled in {spoil}")
    print(f"COMMIT {_commit()}")
    print(f"{len(cases)} histories, {len(seconds[NEW])} events asked each way")
    print("The two ways agree at this commit" if not problems else f"{len(problems)} problems")
    print(_times(OLD, seconds[OLD]), _times(NEW, seconds[NEW]), sep="\n")
    return problems


# ---- the forms of a live run ----------------------------------------------------------------------------

def live_forms() -> list[dict]:
    spec = importlib.util.spec_from_file_location("opencode_e2e", SCRIPTS / "opencode-e2e.py")
    e2e = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = e2e
    spec.loader.exec_module(e2e)
    found = e2e.latest_e2e_record(e2e.resolve_real_paths().state, e2e.core.read_pin()["version"], e2e.e2e_hash())
    if found is None:
        raise BadSet("no live run is on record for this code: opencode-e2e.py run")
    path, record = found
    print(f"RECORD {path}")
    return record["cases"][e2e.DIRECT_RULES]["evidence"]["forms"]


def observed(cases: list[Case], live: list[dict]) -> list[str]:
    ours: dict[str, list[dict[str, str]]] = {}
    for case in cases:
        for event in case.events:
            ours.setdefault(event.form, []).append(forms.shape(event.data))
    seen: dict[str, list[dict[str, str]]] = {}
    for entry in live:
        seen.setdefault(entry["form"], []).append(entry["shape"])
    problems = []
    for form in sorted(ours.keys() | seen.keys()):
        if form not in seen:
            verdict = "not-observed"
        elif all(shape in ours.get(form, []) for shape in seen[form]):
            verdict = "confirmed"
        else:
            verdict = "different"
            problems.append(f"DIFFERENT {form}: live {seen[form]}, the set {ours.get(form, 'has none')}")
        print(f"FORM {form} {verdict}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("coverage")
    commands.add_parser("run").add_argument("--spoil", choices=SPOILS, help="damage one trace of the direct way; "
                                            "the comparison has to notice")
    commands.add_parser("observed")
    args = parser.parse_args(argv)
    try:
        cases = read_set(EVENTS)
        if args.command == "coverage":
            problems = coverage(cases)
        elif args.command == "run":
            problems = run(cases, args.spoil)
        else:
            problems = observed(cases, live_forms())
    except BadSet as error:
        problems = [f"{type(error).__name__}: {error}"]
    for problem in problems:
        print(problem)
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
