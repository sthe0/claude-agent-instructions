"""A failed scheduled login may delay another tick of that same recurring job only."""
import datetime as dt
import io
import json
import sys
import time

import pytest

from test_hook_engine_start import _load_module

PROMPT = "check project " * 22
SID = "session-a"
NOW = 1_800_000_000


def event(t, kind, **kw):
    return dict(type=kind, sessionId=SID, uuid=str(t), timestamp=dt.datetime.fromtimestamp(
        t, dt.timezone.utc).isoformat(), **kw)


def tick(t, *, task="a", cron="*/10 * * * *", prompt=PROMPT):
    return [
        event(t, "system", subtype="scheduled_task_fire", taskId=task, cron=cron,
              prompt=prompt[:200]),
        event(t + .2, "user", turnOrigin="scheduled", promptSource="system", isMeta=True,
              parentUuid=str(t), message={"content": prompt}),
    ]


def failure(t):
    return event(t, "assistant", isApiErrorMessage=True, error="authentication_failed",
                 message={"model": "<synthetic>", "content": [
                     {"type": "text", "text": "Login reached its time limit · Please run /login"}]})


def conversation(previous=NOW-600):
    return [*tick(previous), failure(previous+1), *tick(NOW)]


@pytest.fixture
def payload(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "vendor/glm-5.3")
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "vendor/glm-5.4")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("AGENTCTL_AUTH_WAIT", raising=False)
    p = tmp_path / (SID + ".jsonl")
    return dict(session_id=SID, transcript_path=str(p), prompt=PROMPT, hook_event_name="UserPromptSubmit")


def write(payload, rows):
    with open(payload["transcript_path"], "w", encoding="utf-8") as f:
        for r in rows:
            print(json.dumps(r), file=f)


def test_hook_blocks_only_the_tick_before_stamping_state(payload, monkeypatch, capsys):
    mod = _load_module()
    monkeypatch.setattr(time, "time", lambda: NOW + 1)
    monkeypatch.setattr(mod, "_load_state", lambda s: {"node": "EXECUTING"})
    calls = []
    monkeypatch.setattr(mod, "_stamp_prompt_ts", lambda *a: calls.append(a))
    write(payload, conversation())
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert mod.main() == 0
    hit = json.loads(capsys.readouterr().out)
    assert hit["decision"] == "block" and hit["hookSpecificOutput"]["suppressOriginalPrompt"]
    assert "/login" in hit["systemMessage"] and PROMPT not in json.dumps(hit)
    assert not calls


def decide(payload, rows, now=NOW+1):
    from lib.scheduled_auth import check
    write(payload, rows)
    return check(payload, now)


def test_consecutive_errors_back_off_and_signal_once(payload, tmp_path):
    a = tick(NOW-1800)
    history = [*a, failure(NOW-1799)]
    assert not decide(payload, history + tick(NOW))
    history += [*tick(NOW-600), failure(NOW-599)]
    first = decide(payload, history + tick(NOW))
    assert first["decision"] == "block" and "/login" in first["systemMessage"]
    later = decide(payload, history + tick(NOW+700), NOW+701)
    assert later["decision"] == "block" and "systemMessage" not in later
    assert not decide(payload, history + tick(NOW+1900), NOW+1901)
    for p in (tmp_path / "state").rglob("*"):
        if p.is_file():
            assert PROMPT not in p.read_text()


def test_tick_logged_before_the_user_row_requires_known_exact_prompt(payload):
    rows = conversation()[:-1]
    assert decide(payload, rows)["decision"] == "block"
    assert not decide({**payload, "prompt": PROMPT + " different"}, rows)


@pytest.mark.parametrize("kind", [
    "manual", "login", "user", "system", "session", "wrong-task", "other-prompt", "one-shot",
    "recent-success", "manual-intervened", "other-error", "old-event", "future", "unrelated",
    "other-model", "off", "missing-error", "bad-clock", "child", "attachment", "wrong-origin",
])
def test_manual_unknown_and_stale_fail_open(payload, kind, monkeypatch):
    rows = conversation()
    now = NOW+1
    if kind == "manual":
        payload["prompt"] = "run it now"
    if kind == "login":
        payload["prompt"] = "/login"
    if kind == "user":
        rows[-1].pop("isMeta")
    if kind == "system":
        rows[-2]["subtype"] = "another"
    if kind == "session":
        payload["session_id"] = "other"
    if kind == "wrong-task":
        rows[-2]["taskId"] = "b"
    if kind == "other-prompt":
        rows[1]["message"]["content"] += " changed"
    if kind == "one-shot":
        rows[-2]["cron"] = ""
    if kind == "recent-success":
        rows.insert(-2, event(NOW-590, "assistant", message={"model": "glm-5.3"}))
    if kind == "manual-intervened":
        rows.insert(-2, event(NOW-500, "user", message={"content": "Retry now"}))
    if kind == "other-error":
        rows[2]["error"] = "overloaded_error"
    if kind == "old-event":
        now += 60
    if kind == "future":
        now -= 80
    if kind == "unrelated":
        rows[2]["message"]["content"][0]["text"] = "Something else"
    if kind == "other-model":
        monkeypatch.setenv("ANTHROPIC_MODEL", "other")
    if kind == "off":
        monkeypatch.setenv("AGENTCTL_AUTH_WAIT", "0")
    if kind == "missing-error":
        del rows[2]
    if kind == "bad-clock":
        rows[-2]["timestamp"] = "?"
    if kind == "child":
        payload["agent_id"] = "child"
    if kind == "attachment":
        payload["attachments"] = [{"type": "document"}]
    if kind == "wrong-origin":
        rows[-1]["turnOrigin"] = "human"
    assert not decide(payload, rows, now)


def test_repeated_wait_is_capped_and_stops_at_manual_login(payload):
    history = []
    for gap in (34500, 30000, 24000, 17000, 9600, 8000):
        history += [*tick(NOW-gap), failure(NOW-gap+2)]
    assert not decide(payload, history+tick(NOW))
    history += [*tick(NOW-1000), failure(NOW-999)]
    assert decide(payload, history+tick(NOW))["decision"] == "block"
    assert not decide(payload, history+[event(NOW-500, "system", subtype="local_command")]+tick(NOW))


def test_unreadable_or_truncated_transcript_cannot_pause_a_manual_turn(payload):
    from lib.scheduled_auth import check

    assert not check(payload, NOW)
    write(payload, conversation())
    with open(payload["transcript_path"], "ab") as f:
        f.write(b'{"type": "user",')
    assert not check(payload, NOW+1)


@pytest.mark.parametrize("keep", ["both", "fire", "neither"])
def test_real_queue_shapes_and_one_notice_as_old_errors_leave_the_tail(payload, keep):
    first = tick(NOW-1800) + [failure(NOW-1799)]
    service = [event(NOW-1500, name) for name in (
        "queue-operation", "last-prompt", "agent-name", "permission-mode",
        "session-owner", "atis-latch", "ai-title", "mode", "api-request-route")]
    assert "systemMessage" in decide(payload, first+service+tick(NOW-1200), NOW-1199)
    second = tick(NOW-600) + [failure(NOW-599)]
    old_skip = tick(NOW-400)[:{"both": 2, "fire": 1, "neither": 0}[keep]]
    r = decide(payload, first+second+service+old_skip+tick(NOW))
    assert r["decision"] == "block" and "systemMessage" not in r
    r = decide(payload, second+tick(NOW-60)+[failure(NOW-59)]+tick(NOW))
    assert r["decision"] == "block" and "systemMessage" not in r
    # Another incident after a real answer deserves its own signal.
    success = event(NOW-45, "assistant", message={"model": "glm-5.3"})
    later = tick(NOW-30) + [failure(NOW-29)]
    assert "systemMessage" in decide(payload, second+[success]+later+tick(NOW))


def test_non_glm_defaults_and_explicit_human_input(payload, monkeypatch):
    assert not decide(payload | {"turn_origin": "human"}, conversation())
    assert not decide(payload | {"model": "glm-other"}, conversation())
    assert not decide(payload | {"model": "glm-5.3/other"}, conversation())
    assert not decide(payload | {"prompt_source": "user"}, conversation())
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "other")
    assert not decide(payload, conversation())


def test_disk_failure_cannot_consume_the_turn(payload, monkeypatch):
    from lib import scheduled_auth
    monkeypatch.setattr(scheduled_auth, "_notice", lambda *a: (_ for _ in ()).throw(OSError("full")))
    assert not decide(payload, conversation())


def test_real_hook_returns_block_json_and_no_engine_state(payload, tmp_path):
    import subprocess
    from test_hook_engine_start import HOOK_SCRIPT

    now = time.time()
    write(payload, tick(now-600) + [failure(now-599)] + tick(now-.5))
    p = subprocess.run([sys.executable, str(HOOK_SCRIPT)], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=10)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["decision"] == "block"
    assert PROMPT not in p.stdout + p.stderr
    assert not (tmp_path / "agentctl" / "state" / (SID + ".json")).exists()
