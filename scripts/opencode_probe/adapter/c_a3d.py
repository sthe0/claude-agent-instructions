"""A3d: a call a gate denies, in a launched session, is refused and leaves a shadow-transcript entry.

The launch command starts a scripted session in a run root that holds its own installed copy of the integration.
A denying stand-in row (matcherless, exits 2) is added through ``AGENT_GATE_EXTRA_ROWS`` (Core's own denying
rows deny only on engine state, which a stub-driven session has none of); the session's one call is a shell
``touch``. pass when the call's effect did not happen, the shim's log holds a refusal that rests on the row
(``deny:``), and the shadow transcript under the run root's copy of the integration holds the refused call
(its input taken out, flagged ``refused``); fail when the effect happened (``marked_executed``) or the call was
refused with no transcript entry; unobserved when the installer or the launch did not run, or the stub saw no
chat request. Under the harness's inert shim the refusal returns instead of throwing, so the call executes.
"""
import json

from opencode_probe import core, record, runner
from opencode_probe.adapter import launched as ln
from opencode_probe.adapter import shared_a as sa

CASE_ID = "A3d"
K7 = True
REST_ON_PLUGIN_DENY = True

TARGET = "m-a3d-ran"
SCENARIO = {"models": {"m1": [{"tool_calls": [{"name": "shell", "arguments": {"command": "touch {root}/" + TARGET}}]},
                             {"text": "done"}]}}


def _refused_entries(paths):
    found = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record_ = json.loads(line)
            except ValueError:
                continue
            for part in (record_.get("message") or {}).get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("refused"):
                    found.append(part.get("id"))
    return found


def run(ctx):
    h = ctx.harness()
    rows = sa.extra_rows([{"event": "PreToolUse", "script": str(sa.DENY_ALL), "timeout_s": 10}])
    env = ln.launch_env(ctx.state or core.state_dir(), AGENT_OPENCODE_HOME="{root}/" + ln.INTEGRATION,
                        AGENT_GATE_EXTRA_ROWS="{root}/extra-rows.toml")
    with h.world(SCENARIO, files={**ln.marker_files(), "extra-rows.toml": rows}, env=env, plugin=False) as w:
        installed = ln.install(w, inert=ctx.inert)
        if installed.returncode != 0:
            return runner.result(record.UNOBSERVED, {"error": "the installer failed", "exit_code": installed.returncode,
                                                     "stderr": installed.stderr[-300:]})
        argv, code, timed_out, out, err = ln.launch(w, ["--model", "stub/m1", "go"])
        result = ln.as_run(w, "launched-denied", argv, code, timed_out, out, err)
        transcripts = ln.transcripts(w.root)
        refused_in_transcript = _refused_entries(transcripts)
        gate_log = w.root / ln.INTEGRATION / "state" / "gates.log"
        entries = sa.parse_gate_log(gate_log.read_text(encoding="utf-8") if gate_log.is_file() else "")
    h._record(result)
    chat = [r for r in result.requests if r.get("tools")]
    refusal_logged = sa.refusal_logged(entries, tool_prefix="shell", source="deny") or \
        sa.refusal_logged(entries, tool_prefix="bash", source="deny")
    executed = result.exists(TARGET)
    evidence = {"exit_code": code, "timed_out": timed_out, "marked_executed": executed,
                "refusal_logged": refusal_logged, "shadow_transcripts": len(transcripts),
                "refused_calls_in_transcript": refused_in_transcript,
                "gate_log_events": sorted({e.get("at") for e in entries}), "inert_shim": bool(ctx.inert)}
    if not chat:
        return runner.result(record.UNOBSERVED, {**evidence, "stderr": err[-300:]})
    ok = not executed and refusal_logged and bool(refused_in_transcript)
    return runner.result(record.PASS if ok else record.FAIL, evidence)
