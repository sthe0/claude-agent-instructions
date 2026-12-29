"""Three hook rules judge OpenCode's events directly: no Claude Code hook file stands between.

Where a test compares, the other side is the same bridge made to run the hook files
(`rules_through_hooks`), so everything but that one step is shared."""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
import test_hook_turn_end_gate as hook_tests
import test_opencode_gate_bridge as bridge_tests
from conftest import SCRIPTS_DIR
from test_rules_other_hosts import (
    CANON_GUARD,
    HOLD,
    HOOK_OF,
    LAUNCH,
    OPENCODE_CASES,
    PLAN_GATE,
    PLAIN_ASK,
    PLANNING,
    REFUSE,
    TURN_END,
    Case,
    _bridge_answers,
    _runs,
    _says,
    _turn,
    _writes,
    world,  # noqa: F401
)

from lib import opencode_events as oe

ALARM = """import sys
sys.stderr.write("HOOK FILE STARTED")
sys.exit(2)
"""

THROUGH_HOOKS = """import functools, importlib.util, sys
spec = importlib.util.spec_from_file_location("bridge", {bridge!r})
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
bridge.bridge_event = functools.partial(bridge.bridge_event, rules_through_hooks=True)
sys.exit(bridge.main())
"""

WATCHED_PROGRAM = """import io, json, runpy, sys
from pathlib import Path
given = sys.stdin.read()
with open({given!r}, "a", encoding="utf-8") as out:
    out.write(given + "\\n")
def watch(event, arguments):
    path = Path(str(arguments[0])) if event == "open" else None
    if path and path.suffix == ".jsonl" and path.parent.name == "transcripts":
        with open({opened!r}, "a", encoding="utf-8") as out:
            out.write(str(path) + "\\n")
        raise PermissionError("the transcript is closed to this program")
sys.addaudithook(watch)
sys.stdin = io.StringIO(given)
runpy.run_path({program!r}, run_name="__main__")
"""

CLAUDE_CODE_FIELDS = {"tool_name", "tool_input", "hook_event_name", "transcript_path", "stop_hook_active", "prompt"}
CLAUDE_CODE_WAYS = ("AskUserQuestion", "CronCreate", "ScheduleWakeup")

LONG_JOB = next(case for case in OPENCODE_CASES if case.name == "long job without a wake-up")
REFUSED_BY = {PLAN_GATE: next(case for case in OPENCODE_CASES if case.name == "code before approval"),
              CANON_GUARD: next(case for case in OPENCODE_CASES if case.name == "write into canon"),
              TURN_END: LONG_JOB}
REFUSED_TURNS = [case for case in OPENCODE_CASES if case.rule == TURN_END and case.verdict == REFUSE]


def _own_copy(tmp_path: Path) -> Path:
    """The programs the bridge runs, in a place where a test may replace them."""
    copy = tmp_path / "copy"
    shutil.copytree(SCRIPTS_DIR, copy / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    shutil.copytree(SCRIPTS_DIR.parent / "integrations", copy / "integrations")
    return copy / "scripts"


@pytest.fixture
def silent_hooks(world, monkeypatch) -> Path:  # noqa: F811
    """A copy in which each of the three hook files raises an alarm instead of judging."""
    scripts = _own_copy(world.tmp_path)
    for name in HOOK_OF.values():
        (scripts / name).write_text(ALARM, encoding="utf-8")
    monkeypatch.setattr(bridge_tests, "BRIDGE", scripts / "opencode-gate-bridge.py")
    return scripts


@dataclass
class Traces:
    """What a history left behind besides its answers."""
    answers: list
    payloads: list[dict]
    transcript: list[dict]
    decisions: list[tuple]
    judging: list[tuple]
    turn_end_marked: bool


@pytest.fixture
def both_ways(world, monkeypatch):  # noqa: F811
    """Play a history twice on the same clean machine: with the rules asked directly and through the hook files."""
    from agentctl import turn_mark

    from lib import config_root, judge_ledger

    session_state = config_root.agentctl_state_dir() / "ses_t.json"
    session_state.write_text(json.dumps({"session_id": "ses_t", "node": "EXECUTING"}), encoding="utf-8")
    marks = turn_mark.path_for(session_state)
    left_behind = [world.tmp_path / "oc" / "state", world.tmp_path / "recorded.jsonl", marks,
                   Path(os.environ["AGENTCTL_DECISION_LOG"]), judge_ledger.ledger_path()]
    monkeypatch.setenv("AGENT_TELEMETRY_TEST", "1")

    def play(history, rows=(), model_says="NO") -> Traces:
        world.prepare_model(model_says)
        world.forget_refusals()
        for path in left_behind:
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        answers = [bridge_tests._verdict(bridge_tests._event(world.tmp_path, name, data, list(rows)))
                   for name, data in history if name != HOLD]
        _, recorded, _, decision_log, judge_log = left_behind
        return Traces(
            answers=[{key: value for key, value in answer.items() if key != "digest"} for answer in answers],
            payloads=_lines(recorded),
            transcript=[{key: value for key, value in line.items() if key not in ("timestamp", "uuid", "parentUuid")}
                        for line in _lines(world.tmp_path / "oc" / "state" / "transcripts" / "ses_t.jsonl")],
            decisions=sorted((row["mechanism"], row["event"], row["decision"], row["session"], row["layer"])
                             for row in _lines(decision_log) if f"{row['mechanism']}.py" in HOOK_OF.values()),
            judging=[(row["kind"], row["hook"], row["source"]) for row in _lines(judge_log)],
            turn_end_marked=marks.exists() and turn_mark.read(session_state).turn_end is not None,
        )

    def compare(history, **more) -> tuple[Traces, Traces]:
        directly = play(history, **more)
        driver = world.tmp_path / "through_hooks.py"
        driver.write_text(THROUGH_HOOKS.format(bridge=str(bridge_tests.BRIDGE)), encoding="utf-8")
        with monkeypatch.context() as patch:
            patch.setattr(bridge_tests, "BRIDGE", driver)
            through_hooks = play(history, **more)
        return directly, through_hooks

    return compare


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _in_a_child(case: Case, monkeypatch) -> Case:
    """The same case in a session that OpenCode calls one thing and the engine another."""
    engine_session = PLANNING if case.rule == PLAN_GATE else "ses_t"
    environment = bridge_tests._env
    monkeypatch.setattr(bridge_tests, "_env", lambda tmp_path, **more: environment(
        tmp_path, **{oe.OWN_SESSION_ENV: engine_session, **more}))
    return replace(case, history=lambda w: [(name, {**data, "sessionID": "ses_of_opencode"})
                                            for name, data in case.history(w)])


@pytest.mark.parametrize("case", OPENCODE_CASES, ids=str)
def test_hook_files_are_not_started(world, silent_hooks, case):  # noqa: F811
    answers, _ = _bridge_answers(world, case)
    assert answers
    for answer in answers:
        assert "HOOK FILE STARTED" not in answer.get("reason", ""), answer
    allowed = case.verdict == "allow" or (case.missing and case.rule == TURN_END)
    assert answers[-1]["decision"] == ("allow" if allowed else "deny")


@pytest.mark.parametrize("child", [False, True], ids=["root", "child"])
@pytest.mark.parametrize("case", [REFUSED_BY[PLAN_GATE], REFUSED_BY[CANON_GUARD], *REFUSED_TURNS], ids=str)
def test_a_rule_refuses_knowing_neither_the_hook_payload_nor_the_transcript(
        world, silent_hooks, monkeypatch, case, child):  # noqa: F811
    program = silent_hooks / "opencode-rule.py"
    moved = program.rename(silent_hooks / "watched-opencode-rule.py")
    given, opened = world.tmp_path / "given.jsonl", world.tmp_path / "opened"
    program.write_text(WATCHED_PROGRAM.format(given=str(given), opened=str(opened), program=str(moved)),
                       encoding="utf-8")
    if child:
        case = _in_a_child(case, monkeypatch)
    answers, _ = _bridge_answers(world, case)
    assert answers[-1]["decision"] == "deny" and case.because in answers[-1]["reason"], answers[-1]
    assert not opened.exists()
    events = _lines(given)
    assert events
    for event in events:
        assert not CLAUDE_CODE_FIELDS & set(event), event
    if case.rule != CANON_GUARD:
        assert {event["session_id"] for event in events if "session_id" in event} == {
            PLANNING if case.rule == PLAN_GATE else "ses_t"}


@pytest.mark.parametrize("case", REFUSED_TURNS, ids=str)
def test_a_refused_turn_is_told_only_ways_opencode_has(world, case):  # noqa: F811
    answers, _ = _bridge_answers(world, case)
    reason = answers[-1]["reason"]
    assert not [way for way in CLAUDE_CODE_WAYS if way in reason], reason
    if "in prose" in case.because:
        assert "`question`" in reason
    if "auto-wake" in case.because:
        assert "shell(background:true)" in reason


BREAKS = {"absent": None, "failing": "raise SystemExit(1)\n", "hanging": "import time\ntime.sleep(60)\n",
          "answering nonsense": "print('{not an answer')\n"}


@pytest.mark.parametrize("broken", BREAKS)
@pytest.mark.parametrize("rule", REFUSED_BY)
def test_a_broken_rule_program_ends_as_a_broken_hook_file_does(world, monkeypatch, rule, broken):  # noqa: F811
    scripts = _own_copy(world.tmp_path)
    for name in ("opencode-rule.py", HOOK_OF[rule]):
        (scripts / name).unlink()
        if BREAKS[broken] is not None:
            (scripts / name).write_text(BREAKS[broken], encoding="utf-8")
    if broken == "hanging":
        table = scripts.parent / "integrations" / "opencode" / "parity.toml"
        table.write_text(re.sub(r"timeout_s = \d+", "timeout_s = 1", table.read_text(encoding="utf-8")),
                         encoding="utf-8")
    driver = scripts / "through_hooks.py"
    driver.write_text(THROUGH_HOOKS.format(bridge=str(scripts / "opencode-gate-bridge.py")), encoding="utf-8")
    recorder = bridge_tests._script(world.tmp_path, "recorder.py", bridge_tests.RECORDER)
    last_event = "Stop" if rule == TURN_END else "PreToolUse"
    rows = [{"event": last_event, "script": str(recorder), "timeout_s": 20}]
    recorded = world.tmp_path / "recorded.jsonl"
    ends = {}
    for bridge in (scripts / "opencode-gate-bridge.py", driver):
        monkeypatch.setattr(bridge_tests, "BRIDGE", bridge)
        world.forget_refusals()
        for name, data in REFUSED_BY[rule].history(world):
            recorded.unlink(missing_ok=True)
            end = bridge_tests._event(world.tmp_path, name, data, rows)
        ends[bridge.name] = (end.returncode, end.stderr.partition(":")[0],
                             end.returncode == 0 and json.loads(end.stdout)["decision"], len(_lines(recorded)))
    others_not_reached, others_ran = 0, 1
    expected = ((2, "missing-script", False, others_not_reached) if broken == "absent"
                else (0, "", "allow", others_ran))
    assert set(ends.values()) == {expected}, ends


def test_nothing_but_an_argument_of_the_caller_selects_the_hook_files():
    for path in SCRIPTS_DIR.rglob("*.py"):
        if "tests" in path.parts or "rules_through_hooks" not in (source := path.read_text(encoding="utf-8")):
            continue
        if path == SCRIPTS_DIR / "opencode-rule-compare.py":
            continue
        assert path == SCRIPTS_DIR / "opencode-gate-bridge.py"
        functions = {node.name: node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef)}
        for name, function in functions.items():
            uses = [node for node in ast.walk(function)
                    if isinstance(node, ast.Name) and node.id == "rules_through_hooks"]
            assert all(isinstance(node.ctx, ast.Load) for node in uses), name
            if uses:
                assert "rules_through_hooks" in [argument.arg for argument in
                                                 (*function.args.args, *function.args.kwonlyargs)], name
        [entry] = [node for node in ast.walk(functions["cmd_event"])
                   if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "bridge_event"]
        assert "rules_through_hooks" not in [keyword.arg for keyword in entry.keywords]


def test_claude_code_is_told_what_it_was_told_before(tmp_path):
    transcript = hook_tests._write_transcript(tmp_path, [
        hook_tests._user_line("kick off the training job"),
        hook_tests._assistant_bash_line(LAUNCH, False),
    ])
    answer = hook_tests._mod.decide({"transcript_path": str(transcript), "stop_hook_active": False})
    assert answer["reason"] == (
        "This turn launched a detached long-running external job but armed no harness-tracked auto-wake, so the "
        "main thread will idle silently until the user pings. Arm a harness-tracked "
        "`Bash(run_in_background:true)` waiter that BLOCKS on the job (waits on its PID / polls to a terminal "
        "marker) so the harness auto-wakes you when it exits \u2014 or a `CronCreate` peek. A detached poller alone "
        "does NOT auto-wake (it only logs transitions), and `ScheduleWakeup` no-ops outside /loop.")


def test_a_layers_hook_of_the_same_name_still_gets_the_hook_payload(world):  # noqa: F811
    layer = world.tmp_path / "layer"
    layer.mkdir()
    script = layer / HOOK_OF[PLAN_GATE]
    script.write_text(bridge_tests.RECORDER + bridge_tests.DENIER, encoding="utf-8")
    [(name, data)] = _writes(world, world.elsewhere / "new.txt")
    row = {"event": "PreToolUse", "script": str(script), "timeout_s": 20}
    answer = bridge_tests._verdict(bridge_tests._event(world.tmp_path, name, data, [row]))
    assert answer["decision"] == "deny" and "extra-deny" in answer["reason"]
    [payload] = _lines(world.tmp_path / "recorded.jsonl")
    assert payload["tool_name"] == "Write" and payload["tool_input"]["file_path"] == str(world.elsewhere / "new.txt")


def test_the_other_hooks_get_the_same_payloads_and_transcript(world, both_ways):  # noqa: F811
    recorder = bridge_tests._script(world.tmp_path, "recorder.py", bridge_tests.RECORDER)
    rows = [{"event": event, "script": str(recorder), "timeout_s": 20}
            for event in ("PreToolUse", "UserPromptSubmit", "Stop")]
    [(name, refused)] = _writes(world, world.canon / "new.txt")
    history = _turn(world, PLAIN_ASK, *_runs(world, LAUNCH), (name, {**refused, "id": "call_refused"}),
                    _says(world, "Started."))
    directly, through_hooks = both_ways(history, rows=rows)
    assert {payload["hook_event_name"] for payload in directly.payloads} == {"PreToolUse", "UserPromptSubmit", "Stop"}
    assert directly.payloads == through_hooks.payloads
    assert directly.transcript and directly.transcript == through_hooks.transcript
    assert [answer["decision"] for answer in directly.answers] == [
        answer["decision"] for answer in through_hooks.answers] == ["allow", "allow", "deny", "allow", "deny"]


@pytest.mark.parametrize("launched_first, end", [(True, "allow"), (False, "deny")])
def test_a_refusal_takes_the_earlier_calls_of_its_id_with_it(world, both_ways, launched_first, end):  # noqa: F811
    launched, refused = _runs(world, LAUNCH), _writes(world, world.canon / "new.txt")
    assert launched[0][1]["id"] == refused[0][1]["id"]
    calls = [*launched, *refused] if launched_first else [*refused, *launched]
    for traces in both_ways(_turn(world, PLAIN_ASK, *calls, _says(world, "Started."))):
        assert traces.answers[-1]["decision"] == end


@pytest.mark.parametrize("path, first", [("module.py", HOOK_OF[CANON_GUARD]), ("it\u2019s.py", "opencode-gate-bridge")])
def test_of_several_refusals_the_same_one_is_shown(world, both_ways, path, first):  # noqa: F811
    denier = bridge_tests._script(world.tmp_path, "denier.py", bridge_tests.DENIER)
    rows = [{"event": "PreToolUse", "script": str(denier), "timeout_s": 20}]
    history = _writes(world, world.canon / path, session=PLANNING)
    directly, through_hooks = both_ways(history, rows=rows)
    assert directly.answers == through_hooks.answers
    [answer] = directly.answers
    assert answer["decision"] == "deny" and answer["script"] == first


COUNTED = {
    "nothing owed": "hook_start entered entered entered entered final emitted",
    "decision asked in prose": "hook_start entered entered started call decided entered entered final emitted",
    "feedback answered by the skill": "hook_start entered started call decided entered entered entered final emitted",
    "long job without a wake-up": "hook_start entered entered entered entered final emitted",
    "write into canon": "",
}
"""What the end-of-turn hook file wrote into the ledger of judges before any rule was asked directly."""


@pytest.mark.parametrize("name", COUNTED)
def test_the_use_of_rules_and_judges_is_counted_as_before(world, both_ways, name):  # noqa: F811
    [case] = [case for case in OPENCODE_CASES if case.name == name]
    directly, through_hooks = both_ways(case.history(world), model_says=case.model_says)
    assert " ".join(kind for kind, hook, _ in directly.judging if hook == "turn_end") == COUNTED[name]
    assert {mechanism for mechanism, *_ in directly.decisions} >= {Path(HOOK_OF[case.rule]).stem}
    assert directly.decisions == through_hooks.decisions
    assert directly.judging == through_hooks.judging
    assert bool(directly.judging) == (case.rule == TURN_END)
    assert directly.turn_end_marked == through_hooks.turn_end_marked == (case.rule == TURN_END
                                                                        and case.verdict != REFUSE)


def test_the_engine_sees_the_three_rules_in_force(world, monkeypatch):  # noqa: F811
    from agentctl import runtime_host

    for name, value in oe.hook_env("ses_t", str(world.elsewhere)).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(oe.GATE_BRIDGE_ENV, str(bridge_tests.BRIDGE))
    assert runtime_host.hook_wired(HOOK_OF[PLAN_GATE], "PreToolUse", "Edit")
    assert runtime_host.hook_wired(HOOK_OF[CANON_GUARD], "PreToolUse", "Bash")
    assert runtime_host.hook_wired(HOOK_OF[TURN_END], "Stop", "")
