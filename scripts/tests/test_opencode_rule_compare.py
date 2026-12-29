"""The tool that compares asking the three rules directly with asking them through their hook files.

No model is started: the throwaway machine's `opencode` answers from the event set.
"""
import copy
import dataclasses
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from opencode_probe import record

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("opencode_rule_compare", SCRIPTS / "opencode-rule-compare.py")
compare = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = compare
spec.loader.exec_module(compare)

CASES = compare.read_set(compare.EVENTS)
HOST_TEXTS = [text for path in compare.direct_modules()
              for text in compare.texts_that_can_differ(path, compare.names_of_claude_code())]
PROSE_QUESTION = "a question in prose, then the tool"
LONG_JOB = "a long job nobody waits for"
REFUSED_WRITE = "a write into the canonical checkout"


def case(name):
    [found] = [found for found in CASES if found.name == name]
    return found


def up_to_the_first_refusal(found):
    end = next(number for number, event in enumerate(found.events) if event.decision == "deny")
    return dataclasses.replace(found, events=found.events[:end + 1])


def on_disk(tmp_path, *histories):
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(history) + "\n" for history in histories), encoding="utf-8")
    return path


# ---- the set --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("histories, why", [
    ([{"name": "n", "rule": "plan_gate", "events": []}] * 2, "one name"),
    ([{"name": "n", "rule": "plan_gate", "events": [{"event": "experimental.idle", "txet": "x"}]}], "txet"),
])
def test_a_set_that_cannot_mean_what_it_says_is_refused(tmp_path, histories, why):
    with pytest.raises(compare.BadSet, match=why):
        compare.read_set(on_disk(tmp_path, *histories))


# ---- coverage ------------------------------------------------------------------------------------------

def test_the_set_covers_every_situation_and_every_text_the_way_of_asking_can_change(capsys):
    assert compare.coverage(CASES) == []
    read = {line.removeprefix("READ ") for line in capsys.readouterr().out.splitlines() if line.startswith("READ ")}
    assert {"opencode-rule.py", "plan_gate.py", "canon_guard.py", "turn_end.py"} <= read
    assert HOST_TEXTS


@pytest.mark.parametrize("situation", compare.SITUATIONS)
def test_a_situation_no_history_shows_is_reported(situation):
    shown = compare.SITUATIONS[situation]
    assert f"NOT COVERED {situation}" in compare.coverage([found for found in CASES if not shown(found)])


@pytest.mark.parametrize("text", HOST_TEXTS, ids=lambda text: text.where)
def test_a_text_no_history_shows_is_reported(text):
    silent = [dataclasses.replace(found, says=[part for part in found.says if part not in text.text])
              for found in CASES]
    assert f"NOT COVERED {text.where}: {', '.join(text.names)}" in compare.coverage(silent)


@pytest.mark.parametrize("added", [
    "def more(host):\n    return f'and then {host.question_tool} once more'\n",
    "def more(found):\n    found.append('or use AskUserQuestion once more')\n",
    "def more(text=\"ScheduleWakeup once more\"):\n    return text\n",
    "MORE = {'k': ('the job will auto-wake you',)}\n",
])
def test_a_text_added_to_a_rule_is_not_covered_until_a_history_shows_it(tmp_path, monkeypatch, added):
    grown = tmp_path / "turn_end.py"
    grown.write_text((SCRIPTS / "lib" / "rules" / "turn_end.py").read_text(encoding="utf-8") + added,
                     encoding="utf-8")
    monkeypatch.setattr(compare, "direct_modules", lambda: [grown])
    [problem] = compare.coverage(CASES)
    assert problem.startswith("NOT COVERED turn_end.py:")


@pytest.mark.parametrize("mark, said", [(True, "not on record"), (False, "on record")])
def test_a_form_is_marked_recorded_exactly_when_a_recorded_event_has_it(mark, said):
    [spoiled] = [found for found in CASES if found.name == "a long job with a background waiter"]
    events = [dataclasses.replace(event, recorded=mark) for event in spoiled.events]
    problems = compare.coverage([*CASES, dataclasses.replace(spoiled, events=events)])
    assert problems and all(problem.startswith("WRONG MARK a long job with a background waiter: ")
                            and problem.endswith(f"is {said}") for problem in problems)


# ---- the comparison ------------------------------------------------------------------------------------

def test_the_two_ways_agree_on_a_refusal_with_other_tool_names_and_the_run_says_where(capsys):
    assert compare.run([case(LONG_JOB)]) == []
    said = capsys.readouterr().out
    assert "The two ways agree at this commit" in said
    assert said.startswith("COMMIT ")
    for way in ("old", "new"):
        assert f"TIME {way} median=" in said


@pytest.mark.parametrize("spoil, name, kind", [
    ("answer", REFUSED_WRITE, "answer"),
    ("judge-input", PROSE_QUESTION, "judge-input"),
    ("tool-name", PROSE_QUESTION, "tool-name"),
    ("background-call", LONG_JOB, "tool-name"),
])
def test_a_spoiled_trace_is_a_difference_of_its_kind(spoil, name, kind):
    problems = compare.run([up_to_the_first_refusal(case(name))], spoil)
    assert [problem.split(" ")[:2] for problem in problems] == [["DIFFERENCE", kind]]


def test_a_spoil_that_finds_nothing_to_damage_is_no_agreement():
    with pytest.raises(compare.BadSet, match="judge-input"):
        compare.run([case(REFUSED_WRITE)], "judge-input")


def test_two_ways_asked_nothing_do_not_agree():
    with pytest.raises(compare.BadSet, match="no history"):
        compare.run([])


def test_a_judge_the_set_has_no_answer_for_fails_the_run():
    unanswered = dataclasses.replace(up_to_the_first_refusal(case(PROSE_QUESTION)), answers={})
    assert "NO ANSWER a question in prose, then the tool: the set has none for the judge binary_ask" \
        in compare.run([unanswered])


def test_a_judge_that_passes_the_stand_in_by_fails_the_run(tmp_path, monkeypatch):
    around = "import subprocess\nsubprocess.run(['claude', '-p', 'judge this'])\n"
    monkeypatch.setattr(compare, "THROUGH_HOOK_FILES", around + compare.THROUGH_HOOK_FILES)
    problems = compare.run([case(REFUSED_WRITE)])
    assert [problem.partition("programs/")[2] for problem in problems] == ["claude -p judge this"]
    assert problems[0].startswith(f"REAL MODEL {REFUSED_WRITE}: ")


def traces(**changed):
    answer = {"decision": "deny", "reason": "ask with AskUserQuestion", "script": "hook-turn-end-gate.py",
              "context": [], "rows": []}
    old = compare.Trace([answer], [{"judge": "binary_ask", "prompt": "p", "answered": True}],
                        [("call", "turn_end", "s", "binary_ask")], [{"type": "user"}], [], [0.1])
    new = copy.deepcopy(old)
    new.answers[0]["reason"] = "ask with OpenCode `question` call"
    new.answers[0] |= changed.pop("answer", {})
    return old, dataclasses.replace(new, **changed)


ONE_STOP = compare.Case("one stop", "turn_end", [compare.Event("experimental.idle", {"sessionID": "s"}, "deny", False)])


@pytest.mark.parametrize("changed, kind", [
    ({}, None),
    ({"answer": {"decision": "allow"}}, "answer"),
    ({"answer": {"script": "hook-state-gate.py"}}, "answer"),
    ({"answer": {"rows": ["hook-x.py"]}}, "answer"),
    ({"answer": {"reason": "ask with ScheduleWakeup"}}, "tool-name"),
    ({"asked": []}, "judge-input"),
    ({"judged": []}, "ledger"),
    ({"transcript": []}, "transcript"),
])
def test_each_thing_left_behind_is_compared(changed, kind):
    found = [problem.split(" ")[1] for problem in compare.differences(ONE_STOP, *traces(**changed))]
    assert found == ([kind] if kind else [])


def test_only_what_the_event_says_word_for_word_may_name_a_tool_of_claude_code():
    path = "/w/AskUserQuestion.txt"
    event = compare.Event("tool.execute.before", {"tool": "write", "input": {"path": path}}, "deny", False)
    quoting = dataclasses.replace(ONE_STOP, events=[event])
    old, new = traces(answer={"reason": f"{path}: ask with OpenCode `question` call"})
    old.answers[0]["reason"] = f"{path}: ask with AskUserQuestion"
    assert compare.differences(quoting, old, new) == []
    new.answers[0]["reason"] = f"{path}: ask with AskUserQuestion"
    [problem] = compare.differences(quoting, old, new)
    assert problem.startswith("DIFFERENCE tool-name")


def test_the_names_exchanged_are_only_names():
    assert compare.bad_pairs(compare.IN_OPENCODE_TERMS) == []
    for pair in (("stops the turn", "lets it go"), ("AskUserQuestion", "CronCreate"), ("stops the turn", ""),
                 ("Use AskUserQuestion", "Use `question`")):
        assert compare.bad_pairs((pair,)), pair


def test_a_label_the_hook_files_do_not_bear_out_is_reported():
    old, _ = traces()
    assert compare.wrong_labels(ONE_STOP, old) == []
    [event] = ONE_STOP.events
    mislabelled = dataclasses.replace(ONE_STOP, events=[dataclasses.replace(event, decision="allow")],
                                      says=["never said"])
    assert [problem.partition(": ")[2] for problem in compare.wrong_labels(mislabelled, old)] == [
        "experimental.idle is answered with deny, not allow", "no refusal says 'never said'"]


# ---- the forms of a live run --------------------------------------------------------------------------

def live(name, data):
    return {"form": compare.forms.form(name, data), "shape": compare.forms.shape(data)}


def test_a_live_form_is_confirmed_missing_or_different(capsys):
    [write] = case(REFUSED_WRITE).events
    commit = case("a commit in the canonical checkout")
    cases = [case(REFUSED_WRITE), commit]
    assert compare.observed(cases, [live(write.name, write.data)]) == []
    said = capsys.readouterr().out.splitlines()
    assert said == ["FORM tool.execute.before shell(command,workdir) not-observed",
                    "FORM tool.execute.before write(content,path) confirmed"]

    [problem] = compare.observed(cases, [live(write.name, {**write.data, "agent": 7})])
    assert problem.startswith("DIFFERENT tool.execute.before write(content,path): ")
    [problem] = compare.observed(cases, [live(write.name, {**write.data, "input": {"path": "x", "mode": 1}})])
    assert problem.startswith("DIFFERENT tool.execute.before write(mode,path): ") and "has none" in problem


def test_the_plugins_own_fields_and_empty_ones_are_no_part_of_a_form():
    data = {"sessionID": "s", "tool": "write", "input": {"path": "p"}}
    assert compare.forms.shape(data) == compare.forms.shape(
        {**data, "cwd": "/w", "rowsDigest": "d", "metadata": None})
    assert compare.forms.shape(data) == {"sessionID": "str", "tool": "str", "input.path": "str"}


def test_observed_reads_the_live_record_of_this_code_and_refuses_without_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path))
    assert compare.main(["observed"]) == 1
    assert "no live run is on record for this code" in capsys.readouterr().out

    e2e = sys.modules["opencode_e2e"]
    [write] = case(REFUSED_WRITE).events
    entry = live(write.name, write.data)
    directory = tmp_path / e2e.PHASE / "20260101T000000Z"
    directory.mkdir(parents=True)
    record.write_record(directory, e2e.core.read_pin()["version"], e2e.PHASE, e2e.e2e_hash(),
                        {e2e.DIRECT_RULES: {"status": record.PASS, "evidence": {"forms": [entry]}}})
    assert compare.main(["observed"]) == 0
    assert "FORM tool.execute.before write(content,path) confirmed" in capsys.readouterr().out
