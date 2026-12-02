"""A3b: a plain session after an install in a stand-in home loads nothing of the integration.

The installer runs in the run root's stand-in HOME with its default integration directory (under the agent
home), the agent home holding one marker of each kind the generated view carries. A plain ``opencode run`` (no
launch command, the harness's own environment) then runs a scripted session, with the user's stand-in
instruction files seeded in HOME. The record carries the seeded stand-in markers and the integration markers
the stub's first chat request holds. pass when no integration marker reached the model, the integration's gate
shim never ran (no gate log, no shadow transcript), and the stand-in files are byte-identical; fail when an
integration marker reached the model or the shim ran; unobserved when the integration directory lies outside the
stand-in home (the install did not happen where the case claims), the installer failed or the stub saw no chat
request.
"""
import subprocess

from opencode_probe import harness, record, runner
from opencode_probe.adapter import launched as ln

CASE_ID = "A3b"
K7 = True

STAND_IN_TOKENS = ("stand-in global instructions", "stand-in-agents")
SCENARIO = {"models": {"m1": [{"text": "plain done"}]}}


def unobserved_reason(root, integration):
    """Why the case cannot observe its claim, else None: the install must be inside the stand-in home."""
    if not ln.integration_in_home(root, integration):
        return f"the integration directory {integration} is outside the stand-in home"
    return None


def run(ctx):
    h = ctx.harness()
    with h.world(SCENARIO, files=ln.marker_files(), plugin=False, stand_ins=True) as w:
        installed = ln.install(w)
        default_dir = w.root / ln.AGENT_HOME / "opencode"
        if installed.returncode != 0:
            return runner.result(record.UNOBSERVED, {"error": "the installer failed", "exit_code": installed.returncode,
                                                     "stderr": installed.stderr[-300:]})
        reason = unobserved_reason(w.root, default_dir)
        if reason or not (default_dir / "agent-gates" / "agent-gates.ts").is_file():
            return runner.result(record.UNOBSERVED, {"error": reason or "the installer wrote no shim there"})
        argv = [w.binary, *harness.CLI_BASE, "--model", "stub/m1", "go"]
        done = subprocess.run(argv, env=w.env, cwd=w.root, capture_output=True, text=True, timeout=ln.LAUNCH_TIMEOUT_S)
        result = ln.as_run(w, "plain", argv, done.returncode, False, done.stdout, done.stderr, stand_ins=True)
        gate_ran = (default_dir / "state" / "gates.log").exists() or bool(list((default_dir / "state").glob("transcripts/*")))
    h._record(result)
    chat = [r for r in result.requests if r.get("tools")]
    seen = ln.markers_seen(result)
    text = (str(chat[0].get("messages")) + str(chat[0].get("tool_descriptions"))) if chat else ""
    evidence = {"exit_code": done.returncode, "integration_markers_seen": seen,
                "stand_in_markers_seen": {t: t in text for t in STAND_IN_TOKENS}, "gate_shim_ran": gate_ran,
                "stand_ins_changed": result.stand_ins_changed(), "integration_dir_in_stand_in_home": True}
    if not chat:
        return runner.result(record.UNOBSERVED, {**evidence, "stderr": done.stderr[-300:]})
    ok = not any(seen.values()) and not gate_ran and not result.stand_ins_changed()
    return runner.result(record.PASS if ok else record.FAIL, evidence)
