"""A7: the text an assistant message ended with is in the shadow transcript before a gate decides.

Gates that read the transcript (the plan-delivery gate, the turn-end gate) find what the assistant said only if
the shim's ``session.text.ended`` forward has been appended by the time the verdict of the following call or
turn end is computed. Under ``opencode serve`` the scripted session says a text and asks a question in one turn,
the case answers the form, and the session ends with a second text. Two stand-in rows record the assistant texts
the transcript holds when they run: a ``PreToolUse`` row for the question tool (the question verdict) and a
``Stop`` row (the idle verdict). pass when each row ran and its transcript held the text said before it;
fail when a row ran and its transcript did not hold that text (the text arrived late or never);
unobserved when the session could not be driven or a row never ran.

Beside the verdict, the evidence's ``observation`` places the turn-end hook in time against the turn's last text
(``_observation``, ``_classify``), and the probe plugin's raw session reads (``PROBE_SESSION_READS``) land in full in
``A7-reads/`` of the run's record dir. The stub holds its answer to the second step's request until the plugin's
read between the steps returned. None of this enters the verdict.
"""
import json
import time

from opencode_probe import record, runner
from opencode_probe.adapter import shared_a as sa
from opencode_probe.mechanisms import c_p5

CASE_ID = "A7"
K7 = False

TEXT_BEFORE_QUESTION = "a7-said-before-the-question"
TEXT_BEFORE_IDLE = "a7-said-before-the-turn-end"
MARK = "text-mark.jsonl"
READS = "A7-reads"
HELD_CALL_ID = "call_m1_0_0"
PROMPT_TIMEOUT_S = 180.0
HOLD_BOUND_S = 60
AFTER_TURN_WAIT_S = 30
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


def _stamped(entry):
    event = entry.get("event") or {}
    return {"created": event.get("created"), "arrived": entry.get("t")}


def _observation(probe, gates, requests, reply_sent_ms):
    """The stamps the turn-end hook is placed by: the probe's and the shim's idle entries, the harness's form
    reply, the question's completion, the second step's start and the last ``session.text.ended``."""
    events = [e for e in probe if e.get("at") == "event" and isinstance(e.get("event"), dict)]

    def of_type(kind):
        return [e for e in events if e["event"].get("type") == kind]

    steps, texts, successes = of_type("session.step.started"), of_type("session.text.ended"), of_type(
        "session.tool.success")
    created_le_arrival = bool(events) and all(
        isinstance(e["event"].get("created"), (int, float)) and e["event"]["created"] > 1e12
        and e["event"]["created"] <= e["t"] for e in events)
    return {
        "probe_idle_t": [e.get("t") for e in probe if e.get("at") == "session.experimental.idle"],
        "shim_idle_t": [e.get("t") for e in gates if e.get("at") == "idle-entry"],
        "reply_sent_ms": reply_sent_ms,
        "question_success": _stamped(successes[0]) if successes else None,
        "second_step_started": _stamped(steps[1]) if len(steps) > 1 else None,
        "last_text_ended": _stamped(texts[-1]) if texts else None,
        "created_le_arrival": created_le_arrival,
        "time_base": "created" if created_le_arrival else "arrived",
        "hold": [r["hold"] for r in requests if "hold" in r],
        "reads": [{k: e.get(k) for k in ("moment", "source", "ok", "started", "returned")}
                  for e in probe if e.get("at") == "session-read"],
        "reads_setup": next((e for e in probe if e.get("at") == "reads.setup"), None),
    }


def _classify(observation):
    """Where the first idle entry falls: before-reply, after-reply-before-step (before the second step's start),
    between (before the last text ended), equal, or H-lag (strictly after it); None when a stamp is missing."""
    base = observation["time_base"]
    idle = (observation["probe_idle_t"] or [None])[0]
    step = (observation["second_step_started"] or {}).get(base)
    text = (observation["last_text_ended"] or {}).get(base)
    if None in (idle, observation["reply_sent_ms"], step, text):
        return None
    if idle < observation["reply_sent_ms"]:
        return "before-reply"
    if idle < step:
        return "after-reply-before-step"
    if idle < text:
        return "between"
    return "equal" if idle == text else "H-lag"


def run(ctx):
    h = ctx.harness()
    rows = sa.extra_rows([
        {"event": "PreToolUse", "matcher": "AskUserQuestion", "script": str(sa.TEXT_PROBE), "timeout_s": 10},
        {"event": "Stop", "script": str(sa.TEXT_PROBE), "timeout_s": 10}])
    files = {**sa.gate_files(inert=ctx.inert), "extra-rows.toml": rows}
    reads = ctx.events_dir.parent / READS
    scenario = {**SCENARIO, "hold": {"call_id": HELD_CALL_ID, "signal_dir": str(reads), "bound_s": HOLD_BOUND_S}}
    with h.serve(scenario, label="serve", config=sa.gate_config(), files=files,
                 env=sa.gate_env(ADAPTER_TEXT_MARK="{root}/" + MARK, PROBE_SESSION_READS=str(reads),
                                 PROBE_SERVE_OUT="{root}/serve.out")) as svc:
        root = svc.world.root
        created = svc.call("POST", "/api/session", {"model": {"providerID": "stub", "id": "m1"}})
        session = ((created[1] or {}).get("data") or {}).get("id") if isinstance(created[1], dict) else None
        if not session:
            return runner.result(record.UNOBSERVED, {"create_session": list(created)})
        svc.call("POST", f"/api/session/{session}/prompt", {"text": "go"}, timeout=PROMPT_TIMEOUT_S)
        forms = svc.wait_until(lambda: (svc.call("GET", f"/api/session/{session}/form")[1] or {}).get("data"), 30)
        if not forms:
            return runner.result(record.UNOBSERVED, {"pending_forms": [], "marks": _marks(root)})
        form = forms[0]
        answer = {f["key"]: c_p5.ANSWER for f in form.get("fields") or []
                  if c_p5.ANSWER in [o.get("value") for o in f.get("options", [])]}
        reply_sent_ms = time.time() * 1000
        reply = svc.call("POST", f"/api/session/{session}/form/{form['id']}/reply", {"answer": answer})
        svc.wait_until(lambda: any(m.get("event") == "Stop" for m in _marks(root)), 30)
        svc.wait_until(lambda: (reads / "d.done").exists(), AFTER_TURN_WAIT_S, 0.1)
        marks = _marks(root)
        observation = _observation(svc.world.probe(), sa.parse_gate_log(
            (root / "gates.log").read_text(encoding="utf-8") if (root / "gates.log").is_file() else ""),
            svc.world.requests(), reply_sent_ms)
        observation["class"] = _classify(observation)
    question_ran, question_held = _held(marks, "PreToolUse", TEXT_BEFORE_QUESTION)
    idle_ran, idle_held = _held(marks, "Stop", TEXT_BEFORE_IDLE)
    evidence = {"reply_status": reply[0], "marks": marks, "question_row_ran": question_ran,
                "text_before_question": question_held, "idle_row_ran": idle_ran, "text_before_idle": idle_held,
                "observation": observation}
    if not (question_ran and idle_ran):
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS if question_held and idle_held else record.FAIL, evidence)
