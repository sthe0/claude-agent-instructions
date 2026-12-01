"""C2: a specialist spawned under OpenCode runs as an `opencode run` child and returns its marker.

The spawner is run for a developer under the isolated agent home with the `claude` stand-in first on PATH.
pass when the spawner exits 0 with a ``COMPLETED:`` marker on its output, the child's request reached the
stub, the per-spawn config names the shim and the kind's agent, the shim's gate log is not empty (the child
ran through the adapter) and the `claude` stand-in was never launched; fail when the stand-in was launched
or the spawner exited without the marker; unobserved when the child made no request.
"""
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C2"
K7 = True

MODEL = "m1"
SCENARIO = {"models": {MODEL: [{"text": "COMPLETED: c2 child done"}]}}


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-marker", kind="developer", model=MODEL, inert=ctx.inert)
    config = child.configs[0] if child.configs else {}
    wired = any("agent-gates" in str(p) for p in config.get("plugins", [])) \
        and "specialist-developer" in (config.get("agents") or {})
    marker = child.spawner_exit == 0 and "COMPLETED:" in child.stdout
    evidence = {**child.summary(), "marker_returned": marker, "config_wired": wired,
                "gate_log_nonempty": bool(child.gate_log)}
    if child.claude_launched():
        return runner.result(record.FAIL, evidence)
    if not child.model_requests():
        return runner.result(record.UNOBSERVED, evidence)
    ok = marker and wired and bool(child.gate_log)
    return runner.result(record.PASS if ok else record.FAIL, evidence)
