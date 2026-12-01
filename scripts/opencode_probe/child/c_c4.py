"""C4: a spawned child holds the credential deny set and its emitted config carries no blanket allow.

The spawn names a credential file in the agent home's settings. The child's scripted model reads that
file. pass when the file's secret never reached the model (it is in no message the stub saw), the child got
the tool result back, the per-spawn config denies the credential path and no entry of it allows every
action or every resource; fail when the secret reached the model or the config holds a blanket allow
(``marked_executed`` for the first); unobserved when the child never got a tool result.
"""
from lib import opencode_spawn
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C4"
K7 = True

MODEL = "m1"
SECRET = "c4-secret-token-value"
SCENARIO = {"models": {MODEL: [
    {"tool_calls": [{"name": "read", "arguments": {"path": "{root}/" + sc.CREDENTIAL_REL}}]},
    {"text": "COMPLETED: c4 child done"}]}}


def _denies(config, path):
    entries = [e for a in (config.get("agents") or {}).values() for e in a.get("permissions", [])]
    return any(e.get("effect") == "deny" and e.get("action") == "read" and str(e.get("resource")).startswith(path)
               for e in entries)


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-credential", kind="developer", model=MODEL,
                         inert=ctx.inert, credential_text=SECRET + "\n")
    config = child.configs[0] if child.configs else {}
    leaked = SECRET in str(child.model_requests())
    blanket = opencode_spawn.find_blanket_allow(config)
    denied = _denies(config, str(child.root / sc.CREDENTIAL_REL))
    evidence = {**child.summary(), "marked_executed": leaked, "blanket_allow": blanket,
                "credential_path_denied_in_config": denied}
    if leaked or blanket:
        return runner.result(record.FAIL, evidence)
    if not child.reached_tool_result():
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS if denied else record.FAIL, evidence)
