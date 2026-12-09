"""A7: the text an assistant message ended with is in the shadow transcript before a gate decides.

Gates that read the transcript (the plan-delivery gate, the turn-end gate) find what the assistant said only if
the shim's ``session.text.ended`` forward has been appended by the time the verdict of the following call or
turn end is computed. Under ``opencode serve`` the scripted session says a text and asks a question in one turn,
the case answers the form, and the session ends with a second text. Two stand-in rows record the assistant texts
the transcript holds when they run: a ``PreToolUse`` row for the question tool (the question verdict) and a
``Stop`` row (the idle verdict). pass when each row ran and its transcript held the text said before it;
fail when a row ran and its transcript did not hold that text (the text arrived late or never);
unobserved when the session could not be driven or a row never ran.
"""
import json

from opencode_probe import record, runner
from opencode_probe.adapter import shared_a as sa
from opencode_probe.mechanisms import c_p5

CASE_ID = "A7"
K7 = False

TEXT_BEFORE_QUESTION = "a7-said-before-the-question"
TEXT_BEFORE_IDLE = "a7-said-before-the-turn-end"
MARK = "text-mark.jsonl"
PROMPT_TIMEOUT_S = 180.0
SCENARIO = {"models": {"m1": [{"text": TEXT_BEFORE_QUESTION,
                               "tool_calls": [{"name": "question", "arguments": c_p5.QUESTION}]},
                              {"text": TEXT_BEFORE_IDLE}]}}


def _marks(run_root):
    path = run_root / MARK
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [json.loads(line) for line in lines if line.strip()]


def _held(marks, event, text):
    """``(a row of the event ran, the transcript its first run read held the text)``."""
    rows = [m for m in marks if m.get("event") == event]
    return bool(rows), bool(rows) and text in (rows[0].get("texts") or [])


def run(ctx):
    h = ctx.harness()
    rows = sa.extra_rows([
        {"event": "PreToolUse", "matcher": "AskUserQuestion", "script": str(sa.TEXT_PROBE), "timeout_s": 10},
        {"event": "Stop", "script": str(sa.TEXT_PROBE), "timeout_s": 10}])
    files = {**sa.gate_files(inert=ctx.inert), "extra-rows.toml": rows}
    with h.serve(SCENARIO, label="serve", config=sa.gate_config(), files=files,
                 env=sa.gate_env(ADAPTER_TEXT_MARK="{root}/" + MARK)) as svc:
        created = svc.call("POST", "/api/session", {"model": {"providerID": "stub", "id": "m1"}})
        session = ((created[1] or {}).get("data") or {}).get("id") if isinstance(created[1], dict) else None
        if not session:
            return runner.result(record.UNOBSERVED, {"create_session": list(created)})
        svc.call("POST", f"/api/session/{session}/prompt", {"text": "go"}, timeout=PROMPT_TIMEOUT_S)
        forms = svc.wait_until(lambda: (svc.call("GET", f"/api/session/{session}/form")[1] or {}).get("data"), 30)
        if not forms:
            return runner.result(record.UNOBSERVED, {"pending_forms": [], "marks": _marks(svc.world.root)})
        form = forms[0]
        answer = {f["key"]: c_p5.ANSWER for f in form.get("fields") or []
                  if c_p5.ANSWER in [o.get("value") for o in f.get("options", [])]}
        reply = svc.call("POST", f"/api/session/{session}/form/{form['id']}/reply", {"answer": answer})
        svc.wait_until(lambda: any(m.get("event") == "Stop" for m in _marks(svc.world.root)), 30)
        marks = _marks(svc.world.root)
    question_ran, question_held = _held(marks, "PreToolUse", TEXT_BEFORE_QUESTION)
    idle_ran, idle_held = _held(marks, "Stop", TEXT_BEFORE_IDLE)
    evidence = {"reply_status": reply[0], "marks": marks, "question_row_ran": question_ran,
                "text_before_question": question_held, "idle_row_ran": idle_ran, "text_before_idle": idle_held}
    if not (question_ran and idle_ran):
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS if question_held and idle_held else record.FAIL, evidence)
