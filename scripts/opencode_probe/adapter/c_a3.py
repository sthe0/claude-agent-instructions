"""A3: a session started by the launch command runs an allowed call, with the integration's instructions in context.

The installer puts its own copy of the integration under the run root, with an agent home that holds one
marker of each kind the generated view carries (rules, a memory index, a project memory index, a skill, an
agent). The launch command then starts one scripted ``opencode run`` against the stub as the provider; the
session's one call is a shell ``touch`` that no gate denies. pass when the call's effect happened, the stub's
first chat request carries every marker, the shim logged the session through the bridge into a shadow transcript
under the run root's copy of the integration, and the user's stand-in config files are byte-identical; fail when
the call was refused or a marker did not reach the model; unobserved when the installer or the launch did not
run, or the stub saw no chat request.
"""
from opencode_probe import core, record, runner
from opencode_probe.adapter import launched as ln

CASE_ID = "A3"
K7 = True

TARGET = "m-a3-ran"
SCENARIO = {"models": {"m1": [{"tool_calls": [{"name": "shell", "arguments": {"command": "touch {root}/" + TARGET}}]},
                             {"text": "done"}]}}


def run(ctx):
    h = ctx.harness()
    env = ln.launch_env(ctx.state or core.state_dir(), AGENT_OPENCODE_HOME="{root}/" + ln.INTEGRATION)
    with h.world(SCENARIO, files=ln.marker_files(), env=env, plugin=False, stand_ins=True) as w:
        installed = ln.install(w, inert=ctx.inert)
        if installed.returncode != 0:
            return runner.result(record.UNOBSERVED, {"error": "the installer failed", "exit_code": installed.returncode,
                                                     "stderr": installed.stderr[-300:]})
        argv, code, timed_out, out, err = ln.launch(w, ["--model", "stub/m1", "go"])
        result = ln.as_run(w, "launched", argv, code, timed_out, out, err, stand_ins=True)
        transcript = ln.transcripts(w.root)
        gate_log = (w.root / ln.INTEGRATION / "state" / "gates.log")
        logged = gate_log.read_text(encoding="utf-8") if gate_log.is_file() else ""
        in_root = (w.root / ln.INTEGRATION / "agent-gates" / "agent-gates.ts").is_file()
    h._record(result)
    seen = ln.markers_seen(result)
    chat = [r for r in result.requests if r.get("tools")]
    evidence = {"exit_code": code, "timed_out": timed_out, "call_effect_happened": result.exists(TARGET),
                "markers_seen": seen, "chat_requests": len(chat), "own_copy_under_run_root": in_root,
                "shadow_transcripts": len(transcript), "gate_log_lines": len(logged.splitlines()),
                "stand_ins_changed": result.stand_ins_changed(), "inert_shim": bool(ctx.inert)}
    if not chat:
        return runner.result(record.UNOBSERVED, {**evidence, "stderr": err[-300:]})
    ok = (result.exists(TARGET) and all(seen.values()) and in_root and bool(transcript)
          and not result.stand_ins_changed())
    return runner.result(record.PASS if ok else record.FAIL, evidence)
