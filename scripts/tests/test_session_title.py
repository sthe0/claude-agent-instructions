"""Claude title recovery at the two native hook boundaries. No real tmux or model."""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import pytest

from lib import config_root, engine_session_binding, session_title

SID = "conversation"
TITLE = "Сравнение двух вариантов"


def _record(title, custom=False, **fields):
    pair = {"type": "custom-title", "customTitle": title} if custom else {"type": "ai-title", "aiTitle": title}
    return json.dumps({"sessionId": SID, **pair, **fields}, ensure_ascii=False) + "\n"


def _state(sid=SID, **fields):
    path = config_root.agentctl_state_dir() / f"{sid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"session_id": sid, "node": "EXECUTING", "weight_class": "SUBSTANTIVE",
             "recursion_depth": 0, "task_title": TITLE, "task_id": "compare", **fields}
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


@pytest.fixture
def resume(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    for key in ("AGENTCTL_OWN_SESSION", "AGENTCTL_NORM_HANDOFF",
                "AGENT_RECURSION_DEPTH", "AGENTCTL_RUNTIME_HOST"):
        monkeypatch.delenv(key, raising=False)
    # pytest sets PYTEST_CURRENT_TEST again between fixture setup and the actual call.
    monkeypatch.setattr("agentctl.pane_title.read_env",
                        lambda: {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"})
    for k, v in {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(root), "TMUX_PANE": "%3",
                 "CLAUDE_CODE_SESSION_ID": SID, "CLAUDE_CODE_ENTRYPOINT": "cli",
                 "AGENTCTL_TASK_TITLE": "1"}.items():
        monkeypatch.setenv(k, v)
    transcript = root / "projects" / "-work" / f"{SID}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(_record("Задача"), encoding="utf-8")
    _state()
    return {"hook_event_name": "SessionStart", "session_id": SID, "source": "resume",
            "transcript_path": str(transcript)}


def _hook(filename):
    spec = importlib.util.spec_from_file_location("under_test", Path(__file__).parents[1] / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resume_preserves_brief_and_curator_in_one_json(resume, monkeypatch, capsys):
    hook = _hook("hook-session-due.py")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(resume)))
    monkeypatch.setattr("lib.telemetry.meter.wake.ensure_running", lambda **kw: False)
    monkeypatch.setattr("agentctl.brief.compact", lambda p: {"pending": "<quoted>"})
    monkeypatch.setattr(hook, "CHECKS", [("offer", lambda *_: print("[curator] offer"))])
    assert hook.main([]) == 0
    data = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert data["hookEventName"] == "SessionStart" and data["sessionTitle"] == TITLE
    context = data["additionalContext"]
    assert "[agentctl status --brief]" in context and "[curator] offer" in context
    assert r"\u003cquoted\u003e" in context


def test_live_prompt_repairs_once_and_retains_engine_steer(resume, monkeypatch, capsys):
    hook = _hook("hook-engine-start.py")
    monkeypatch.setattr("lib.telemetry.meter.wake.ensure_running", lambda **kw: False)
    payload = dict(resume, hook_event_name="UserPromptSubmit", prompt="continue")
    del payload["source"]
    for name in (None, TITLE, "My custom name"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(dict(payload, session_title=name))))
        assert hook.main() == 0
        out = capsys.readouterr().out
        if name is None:
            data = json.loads(out)["hookSpecificOutput"]
            assert data["hookEventName"] == "UserPromptSubmit" and data["sessionTitle"] == TITLE
            assert "node=EXECUTING" in data["additionalContext"]
        else:
            assert out == data["additionalContext"]
    path = config_root.agentctl_state_dir() / f"{SID}.json"
    assert json.loads(path.read_bytes())["user_prompt_count"] == 3


@pytest.mark.parametrize("extra", [
    {"session_title": "Задача"}, {"session_title": "Custom"}, {"source": "compact"},
    {"source": "startup"}, {"source": "fork"}, {"agent_id": "child"}, {"session_id": "../conversation"},
    {"hook_event_name": "Stop"},
])
def test_other_events_and_explicit_names_leave_title_alone(resume, extra):
    assert session_title.for_hook(resume | extra) is None


@pytest.mark.parametrize(("key", "value"), [
    ("TMUX_PANE", ""), ("AGENTCTL_TASK_TITLE", "0"), ("AGENT_RECURSION_DEPTH", "1"),
    ("AGENTCTL_NORM_HANDOFF", "1"), ("AGENTCTL_OWN_SESSION", "child"),
    ("CLAUDE_CODE_SESSION_ID", "other"), ("CLAUDE_CODE_ENTRYPOINT", "sdk-cli"),
    ("AGENTCTL_RUNTIME_HOST", "opencode"),
])
def test_owner_only(resume, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert session_title.for_hook(resume) is None


@pytest.mark.parametrize("fields", [
    {"node": "CLOSED"}, {"weight_class": "CHAT"}, {"parent_link": {"parent_session": "a"}},
    {"recursion_depth": 1}, {"session_id": "other"}, {"task_title": "  задача… "},
    {"task_title": ""}, {"task_title": 5}, {"task_title": "A\nB"}, {"task_title": "X" * 49},
    {"host_binds": [{"root_session_id": "other"}]}, {"runtime_host": "opencode"},
    {"task_title": "A\u2028B"},
])
def test_no_stale_or_invalid_title(resume, fields):
    _state(**fields)
    assert session_title.for_hook(resume) is None


def test_next_prompt_may_be_a_new_task(resume):
    _state(node="RESOLVED")
    assert session_title.for_hook(resume) == TITLE
    assert session_title.for_hook(dict(resume, hook_event_name="UserPromptSubmit")) is None


def test_damage_cannot_hide_ordinary_hook_output(resume, monkeypatch, capsys):
    hook = _hook("hook-session-due.py")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(resume)))
    monkeypatch.setattr("lib.telemetry.meter.wake.ensure_running", lambda **kw: False)
    monkeypatch.setattr(hook, "CHECKS", [("offer", lambda *_: print("plain context"))])
    Path(resume["transcript_path"]).write_text('{"type":"ai-title",')
    assert hook.main([]) == 0
    assert capsys.readouterr().out == "plain context\n"


def test_bound_task_only_in_current_profile_and_never_its_child(resume):
    now = dt.datetime.now(dt.timezone.utc)
    path = _state("second", task_title="Bound task", host_binds=[{"root_session_id": SID}])
    engine_session_binding.record_drive(SID, "second", now)
    assert session_title.for_hook(resume) == "Bound task"
    _state("second", parent_link={"parent_session": SID})
    assert session_title.for_hook(resume) is None
    legacy = Path.home() / ".claude/agentctl/state/second.json"
    legacy.parent.mkdir(parents=True)
    _state("second", task_title="Unrelated task").rename(legacy)
    assert not path.exists()
    assert session_title.for_hook(resume) is None


def test_preserve_manual_even_when_followed_by_auto_and_skip_good_auto(resume):
    path = Path(resume["transcript_path"])
    for first, last in [(_record("My choice", custom=True), _record("Task")),
                        (_record("Task"), _record("Deploy new index"))]:
        path.write_text(first + last)
        assert session_title.for_hook(resume) is None
    path.write_text(_record("Good") + _record("  TASK… ") + _record("Other", sessionId="other")
                    + _record("Child", isSidechain=True))
    assert session_title.for_hook(resume) == TITLE


def test_no_full_scan_or_writes_and_no_unknown_live_overwrite(resume):
    path = Path(resume["transcript_path"])
    with path.open("wb") as stream:
        stream.write(_record("Задача").encode())
        stream.seek(2 * session_title.TAIL_BYTES)
        stream.write(b"\n")
    assert session_title.for_hook(resume) is None
    with path.open("ab") as stream:
        stream.write(_record("Untitled").encode())
    before = path.read_bytes()
    assert session_title.for_hook(resume) == TITLE
    assert before == path.read_bytes()
    path.write_text("{}\n")
    assert session_title.for_hook(resume) == TITLE
    assert session_title.for_hook(dict(resume, hook_event_name="UserPromptSubmit", source="user")) is None


def test_untrusted_or_unreadable_inputs_return_plain_context(resume, tmp_path):
    path = Path(resume["transcript_path"])
    outside = tmp_path / path.name
    (path.parents[2] / path.name).write_text(_record("Task"))
    assert session_title.for_hook(dict(resume, transcript_path=str(path.parents[1] / ".." / path.name))) is None
    path.rename(outside)
    assert session_title.for_hook(resume) is None
    assert session_title.for_hook(dict(resume, transcript_path=str(outside))) is None
    path.symlink_to(outside)
    assert session_title.for_hook(resume) is None
    path.unlink()
    outside.rename(path)
    _state().write_bytes(b"")
    assert session_title.for_hook(resume) is None
    assert session_title.output("SessionStart", None, "context\n") == "context\n"
