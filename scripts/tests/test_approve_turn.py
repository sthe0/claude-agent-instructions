"""A plan is not approved in the turn that submitted it.

The engine asks the marks a turn leaves beside the session state, the plan hook asks the marks and
the session log. The table drives both as real processes over one conversation, so an answer they
give apart has to be named: (a) the session has no mark, (b) a person confirmed the showing while
the turn still runs, (c) another hook refused the stop, so the log still shows the old turn.
"""
from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agentctl import delivery
from agentctl.state import SHOW_FULL_PLAN_MARKER as MARKER
from agentctl.store import FileStateStore
from lib import opencode_events as oe
from model_cli_path import path_with_arc_stub
from test_manifest_presentation import _presented

SCRIPTS = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SESSION = "plan-session"
NOTICE = "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"
SUBAGENT_REPORT = '<agent-message from="b">The search is done.</agent-message>'
OTHER_SESSION = "Another Claude session sent a message:\nThe search is done."
WORDS_AFTER_AN_AGENT = SUBAGENT_REPORT + "\nGo on, please."
UNKNOWN_INSERT = "<some-new-insert>The search is done.</some-new-insert>"

GATES = {"AGENTCTL_PLAN_PRESENTATION": "1", "AGENTCTL_PLAN_REVIEW": "0",
         "AGENTCTL_STAGE_REVIEW": "0", "AGENTCTL_ADVISOR": "0"}


_built_homes: list[Path] = []


@pytest.fixture
def presented_home(tmp_path_factory):
    """A session at the approval of its plan, with the plan shown and the showing proved.

    Built once, inside a test: a module-scoped fixture would run before the per-test isolation of
    the ledgers and write to the real ones."""
    if _built_homes:
        return _built_homes[0]
    root = tmp_path_factory.mktemp("presented")
    home = root / "home"
    with pytest.MonkeyPatch.context() as env:
        for name, value in GATES.items():
            env.setenv(name, value)
        env.setenv("CLAUDE_AGENT_HOME", str(home))
        env.delenv("CLAUDE_CONFIG_DIR", raising=False)
        env.setenv("AGENTCTL_EVIDENCE_ROOT", str(root / "evidence"))
        store = FileStateStore(home / "agentctl" / "state")
        _, _, receipt = _presented(store, FIXTURES, root, SESSION)
        assert store.load(SESSION).node == "PLAN_READY"
        delivery.write_stamp(store.path(SESSION), delivery.bound_stamp(
            receipt, verified_ts=receipt.presented_ts + 1, source=delivery.SOURCE_HOOK))
    _built_homes.append(home)
    return home


class Conversation:
    """One conversation whose turns run through the real hooks. `log` names the session log the hooks
    are given: "claude", "opencode" (the shadow log of the gate bridge), "none", "absent", "unreadable"."""

    def __init__(self, presented_home: Path, root: Path, log: str, *, session: str = SESSION):
        self.home = root / "home"
        shutil.copytree(presented_home, self.home)
        self.states = self.home / "agentctl" / "state"
        self.state_file = self.states / f"{SESSION}.json"
        self.marks_file = self.states / f"{SESSION}.turn.json"
        self.session = session
        self.kind = log
        self.log = None if log == "none" else root / "log.jsonl"
        if log == "unreadable":
            self.log.write_bytes(b"\xff\xfe{not json\n")
        elif log in ("claude", "opencode"):
            self.log.write_text("", encoding="utf-8")
        self.bin = root / "bin"
        self.bin.mkdir()
        self.judges_say("NO")
        self.edit(last_user_prompt_ts=time.time())

    def judges_say(self, verdict: str) -> None:
        stub = self.bin / "claude"
        stub.write_text(f"#!/bin/sh\necho {verdict}\n")
        stub.chmod(0o755)

    def edit(self, **fields) -> None:
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.state_file.write_text(json.dumps(state | fields), encoding="utf-8")

    def marks(self) -> dict:
        try:
            return json.loads(self.marks_file.read_text(encoding="utf-8"))
        except OSError:
            return {}

    def run(self, script: str, *args, stdin: dict | None = None) -> subprocess.CompletedProcess:
        env = os.environ | GATES | {
            "PATH": path_with_arc_stub(str(self.bin)), "HOME": str(self.home),
            "CLAUDE_AGENT_HOME": str(self.home), "CLAUDE_CONFIG_DIR": str(self.home),
            "AGENTCTL_LIVE_JUDGES": "1", "AGENT_TELEMETRY_TEST": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, str(SCRIPTS / script), *args], input=json.dumps(stdin or {}),
                              capture_output=True, text=True, env=env, cwd=self.home, timeout=120)
        assert "Traceback" not in done.stderr, done.stderr
        return done

    def payload(self, event: str, **fields) -> dict:
        where = {} if self.log is None else {"transcript_path": str(self.log)}
        return {"session_id": self.session, "cwd": str(self.home), "hook_event_name": event} | where | fields

    def _append(self, *records: dict) -> None:
        if self.kind in ("claude", "opencode"):
            with self.log.open("a", encoding="utf-8") as log:
                log.writelines(json.dumps(record) + "\n" for record in records)

    def _claude_record(self, role: str, text: str) -> dict:
        return {"type": role, "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "message": {"role": role, "content": [{"type": "text", "text": text}]}}

    def prompt(self, text: str = "Go on, please.") -> str:
        if self.kind == "opencode":
            self._append(*oe.transcript_records("session.prompt", {"prompt": {"text": text}}, self.session))
        else:
            self._append(self._claude_record("user", text))
        return self.run("hook-engine-start.py", stdin=self.payload("UserPromptSubmit", prompt=text)).stdout

    def submit(self) -> None:
        self.edit(plan_submitted_ts=time.time())
        # The gate bridge cuts its times to whole milliseconds; a message must not look older than this.
        time.sleep(0.002)

    def stop(self, *, says: str = "Here is the plan.", refused_elsewhere: bool = False) -> str:
        self._append(self._claude_record("assistant", says))
        answer = self.run("hook-turn-end-gate.py", stdin=self.payload("Stop", stop_hook_active=False)).stdout
        if self.kind == "opencode" and not refused_elsewhere:
            self._append(oe.turn_end_record(self.session, str(self.home)))
        return answer

    def stop_refused_by_the_marking_hook(self) -> None:
        self.judges_say("YES")
        answer = self.stop(says="The plan is ready. Shall I go ahead with it, yes or no?")
        self.judges_say("NO")
        assert '"block"' in answer

    def losing(self, action) -> None:
        kept = self.marks_file.read_bytes() if self.marks_file.exists() else None
        action()
        if kept is None:
            self.marks_file.unlink(missing_ok=True)
        else:
            self.marks_file.write_bytes(kept)

    def confirm(self) -> None:
        done = self.run("agentctl-cli.py", "confirm-delivery", "--session", SESSION, "--by", "user",
                        "--note", "saw the plan in the chat", "--escape-reason", "other")
        assert json.loads(done.stdout)["ok"], done.stdout

    def hook(self) -> tuple[str, str]:
        ask = {"questions": [{"question": "Approve the plan?", "options": [
            {"label": f"Show me the full plan {MARKER}"}, {"label": "Yes"}]}]}
        done = self.run("hook-plan-delivery-gate.py", stdin=self.payload(
            "PreToolUse", tool_name="AskUserQuestion", tool_input=ask))
        said = json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else {}
        if said.get("permissionDecision") != "deny":
            return "allow", ""
        assert "same turn" in said["permissionDecisionReason"], said
        return "refuse", said["permissionDecisionReason"]

    def engine(self) -> tuple[str, str]:
        done = self.run("agentctl-cli.py", "approve", "--session", SESSION, "--by", "user")
        said = json.loads(done.stdout)
        if said["ok"]:
            warned = "could not tell" in said["detail"]
            assert warned == any("could not tell" in a for a in said["data"].get("advisories", []))
            return "allow, with a warning" if warned else "allow", said["detail"]
        blockers = said["data"].get("blockers", [])
        assert len(blockers) == 1 and "same turn" in blockers[0], said
        return "refuse", blockers[0]


def test_approve_is_refused_with_the_submitting_turn_still_running(presented_home, tmp_path):
    talk = Conversation(presented_home, tmp_path, "none")
    talk.prompt()
    talk.submit()
    answer, reason = talk.engine()
    assert answer == "refuse", "APPROVED-IN-SUBMITTING-TURN"
    assert "a new message from the user" in reason
    assert "confirm-delivery" in reason


BOTH = ("claude", "none")
ALLOW, REFUSE, WARN = "allow", "refuse", "allow, with a warning"


def nothing(talk):
    pass


def next_message(talk):
    talk.stop()
    talk.prompt()


def end_lost(talk):
    talk.losing(talk.stop)
    talk.prompt(NOTICE)


def message_lost(talk):
    talk.losing(talk.prompt)


def both_lost(talk):
    talk.losing(talk.stop)
    talk.losing(talk.prompt)


def then_a_message(lost):
    def steps(talk):
        lost(talk)
        talk.prompt()
    return steps


def confirmed_in_the_running_turn(talk):
    talk.confirm()


def confirmed_after_lost_marks(talk):
    both_lost(talk)
    talk.confirm()


def drop_marks(talk):
    talk.marks_file.unlink(missing_ok=True)


def without_marks(steps):
    def run(talk):
        steps(talk)
        drop_marks(talk)
    return run


def unreadable_marks(talk):
    talk.marks_file.write_text("{not json", encoding="utf-8")


def no_time_of_submission(talk):
    talk.edit(plan_submitted_ts=None)


def equal_times(talk):
    talk.edit(plan_submitted_ts=talk.marks()["user_message_ts"])


def only_an_earlier_end(talk):
    talk.marks_file.write_text(json.dumps({"turn_end_ts": talk.marks()["turn_end_ts"]}), encoding="utf-8")


def closed_task(talk):
    state = json.loads(talk.state_file.read_text(encoding="utf-8"))
    talk.edit(node="RESOLVED", partition={"verdict": "not_required"},
              approval=state["approval"] | {"passed": True, "by": "user"},
              resolution=state["resolution"] | {"passed": True, "by": "user"},
              stages=[stage | {"outcome": stage["outcome"] | {"status": "PASSED"}} for stage in state["stages"]])


def prompt_of(text):
    return lambda talk: talk.prompt(text)


def stop_refused_elsewhere(talk):
    talk.stop(refused_elsewhere=True)


ROWS = {
    # name: (steps after the submission, session logs, hook, engine, letter)
    "the turn runs": (nothing, BOTH + ("opencode", "absent", "unreadable"), REFUSE, REFUSE, ""),
    "the next message": (next_message, BOTH + ("opencode", "absent", "unreadable"), ALLOW, ALLOW, ""),
    "a stop the marking hook refused": (
        Conversation.stop_refused_by_the_marking_hook, ("claude",), REFUSE, REFUSE, ""),
    "a stop another hook refused": (stop_refused_elsewhere, ("claude",), REFUSE, ALLOW, "c"),
    "a stop another hook refused, no log": (stop_refused_elsewhere, ("none",), ALLOW, ALLOW, ""),
    "interrupted, then a message": (prompt_of("Go on."), BOTH + ("opencode",), ALLOW, ALLOW, ""),
    "a message during the turn": (prompt_of("Also check the tests."), BOTH + ("opencode",), ALLOW, ALLOW, ""),
    "the end lost": (end_lost, BOTH, REFUSE, REFUSE, ""),
    "the message lost": (message_lost, BOTH, REFUSE, REFUSE, ""),
    "the end and the message lost": (both_lost, BOTH, REFUSE, REFUSE, ""),
    "the end lost, then a message": (then_a_message(end_lost), BOTH, ALLOW, ALLOW, ""),
    "the message lost, then a message": (then_a_message(message_lost), BOTH, ALLOW, ALLOW, ""),
    "both lost, then a message": (then_a_message(both_lost), BOTH, ALLOW, ALLOW, ""),
    "confirmed in the running turn": (confirmed_in_the_running_turn, BOTH, REFUSE, ALLOW, "b"),
    "confirmed after lost marks": (confirmed_after_lost_marks, BOTH, REFUSE, ALLOW, "b"),
    "words after a message of an agent": (prompt_of(WORDS_AFTER_AN_AGENT), BOTH, REFUSE, REFUSE, ""),
    "words after a message of an agent, then a message": (
        then_a_message(prompt_of(WORDS_AFTER_AN_AGENT)), BOTH, ALLOW, ALLOW, ""),
    "a notification in the turn": (prompt_of(NOTICE), BOTH, REFUSE, REFUSE, ""),
    "a report of a subagent in the turn": (prompt_of(SUBAGENT_REPORT), BOTH, REFUSE, REFUSE, ""),
    "a message of another session in the turn": (prompt_of(OTHER_SESSION), BOTH, REFUSE, REFUSE, ""),
    "no marks, the turn runs": (without_marks(nothing), BOTH, REFUSE, WARN, "a"),
    "no marks, the next message": (without_marks(next_message), BOTH, ALLOW, WARN, ""),
    "unreadable marks": (unreadable_marks, BOTH, REFUSE, WARN, "a"),
    "no time of submission": (no_time_of_submission, BOTH, ALLOW, WARN, ""),
    "equal times": (equal_times, BOTH, REFUSE, REFUSE, ""),
    "an end only before the submission": (only_an_earlier_end, BOTH, REFUSE, REFUSE, ""),
    "a closed task": (closed_task, BOTH, ALLOW, ALLOW, ""),
}


@pytest.mark.parametrize("name, log", [(name, log) for name, row in ROWS.items() for log in row[1]])
def test_hook_and_engine_answer_as_the_table_says(presented_home, tmp_path, name, log):
    steps, _, hook, engine, letter = ROWS[name]
    talk = Conversation(presented_home, tmp_path, log)
    talk.prompt("Plan the work.")
    talk.stop()
    talk.prompt("Submit the plan.")
    talk.submit()
    steps(talk)
    answers = talk.hook()[0], talk.engine()[0]
    assert answers == (hook, engine)
    assert bool(letter) == (hook != engine.partition(",")[0])


@pytest.mark.parametrize("steps, answer", [(nothing, REFUSE), (next_message, ALLOW)])
def test_a_conversation_that_drives_two_tasks_marks_both(presented_home, tmp_path, steps, answer):
    talk = Conversation(presented_home, tmp_path, "claude", session="second")
    second = json.loads(talk.state_file.read_text(encoding="utf-8")) | {
        "session_id": "second", "node": "ROUTED", "plan_path": None, "plan_submitted_ts": None}
    (talk.states / "second.json").write_text(json.dumps(second), encoding="utf-8")
    bindings = talk.home / "agentctl" / "engine-session-bindings"
    bindings.mkdir(parents=True)
    (bindings / "second.json").write_text(
        json.dumps({"driven": [{"session": SESSION}, {"session": "second"}]}), encoding="utf-8")
    talk.prompt("Submit the plan.")
    talk.submit()
    steps(talk)
    assert (talk.hook()[0], talk.engine()[0]) == (answer, answer)


def _sequences():
    tails = [()] + [(end, opener) for end in ("ended", "interrupted") for opener in (UNKNOWN_INSERT, "Go on.", NOTICE)]
    inside = ("Go on.", NOTICE, UNKNOWN_INSERT, "stop refused elsewhere")
    for count, tail in itertools.product(range(3), tails):
        for middle in itertools.product(inside, repeat=count):
            yield middle, tail


def test_every_short_sequence_differs_only_where_it_may():
    from lib.rules import plan_turn
    from si_feedback_detect import written_by_user

    submitted = 110.0
    changes, apart = set(), set()
    for (middle, tail), log, earlier_marks, notice_stamped in itertools.product(
            _sequences(), (True, False), (True, False), (True, False)):
        events = [e for e in middle + tail if e != "interrupted"]
        marking = [i for i, e in enumerate(events) if e.startswith(("ended", "stop")) or written_by_user(e)]
        for lost in itertools.chain.from_iterable(
                itertools.combinations(marking, n) for n in range(len(marking) + 1)):
            now, turn_start, last_prompt = submitted, 100.0, 100.0
            end = message = 50.0 if earlier_marks else None
            for i, event in enumerate(events):
                now += 5
                stopped = event.startswith(("ended", "stop"))
                if not stopped:
                    turn_start = now
                    if event != NOTICE or notice_stamped:
                        last_prompt = now
                if i in marking and i not in lost:
                    end, message = (now, message) if stopped else (end, now)
            marks = plan_turn.TurnMarks(turn_end=end, user_message=message)
            start = turn_start if log else None
            before = plan_turn.same_turn_by_log(submitted, last_prompt, start)
            hook = plan_turn.refusal(submitted, last_prompt, start, marks) is not None
            engine = plan_turn.turn_by_marks(submitted, marks)
            still_the_turn = not tail and all(e in (NOTICE, "stop refused elsewhere") for e in middle)
            seen = (middle, tail, log, lost)
            if hook != before:
                if before:
                    assert not log, seen
                    changes.add("the turn ended" if not still_the_turn else "another hook refused the stop")
                else:
                    assert engine == plan_turn.SAME_TURN, seen
                    changes.add("a notice in the turn" if still_the_turn else "a mark is missing")
            if engine == plan_turn.NOT_KNOWN:
                assert marks == plan_turn.NO_MARKS and hook == before, seen
                apart.add("a")
            elif hook != (engine == plan_turn.SAME_TURN):
                assert hook and log and "stop refused elsewhere" in middle, seen
                apart.add("c")
    assert changes == {"the turn ended", "another hook refused the stop", "a notice in the turn", "a mark is missing"}
    assert apart == {"a", "c"}


@pytest.mark.parametrize("steps, plain_words", [(prompt_of(NOTICE), True), (nothing, False)])
def test_the_hook_offers_plain_words_only_where_the_marks_alone_refuse(presented_home, tmp_path, steps, plain_words):
    talk = Conversation(presented_home, tmp_path, "claude")
    talk.prompt("Submit the plan.")
    talk.submit()
    steps(talk)
    answer, reason = talk.hook()
    assert answer == REFUSE
    assert ("confirm-delivery" in reason) == plain_words


def test_reset_deletes_the_marks(presented_home, tmp_path):
    talk = Conversation(presented_home, tmp_path, "none")
    talk.prompt()
    assert talk.marks()
    closed_task(talk)
    done = talk.run("agentctl-cli.py", "reset", "--session", SESSION, "--task", "next", "--goal", "g")
    assert json.loads(done.stdout)["ok"], done.stdout
    assert not talk.marks_file.exists()


def test_marks_that_cannot_be_written_leave_both_hooks_their_answers(presented_home, tmp_path):
    answers = []
    for name in ("writable", "unwritable"):
        root = tmp_path / name
        root.mkdir()
        talk = Conversation(presented_home, root, "claude")
        if name == "unwritable":
            talk.marks_file.mkdir()
        answers.append((talk.prompt(), talk.stop()))
        assert talk.marks_file.is_dir() == (name == "unwritable")
    assert answers[0] == answers[1]


def test_writing_one_mark_keeps_the_other(presented_home, tmp_path):
    talk = Conversation(presented_home, tmp_path, "claude")
    talk.prompt()
    first = talk.marks()
    talk.stop()
    both = talk.marks()
    assert set(both) == {"user_message_ts", "turn_end_ts"}
    assert both["user_message_ts"] == first["user_message_ts"] < both["turn_end_ts"]
    talk.prompt()
    assert talk.marks()["turn_end_ts"] == both["turn_end_ts"]
    assert talk.marks()["user_message_ts"] > both["turn_end_ts"]


def test_an_empty_prompt_leaves_no_mark(presented_home, tmp_path):
    talk = Conversation(presented_home, tmp_path, "none")
    talk.prompt("  ")
    assert talk.marks() == {}
