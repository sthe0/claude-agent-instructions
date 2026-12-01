"""C1: a call the spawned child's gate adapter refuses is refused before the tool runs.

The spawn names a credential file in the agent home's settings. The child's scripted model calls ``grep``
with that file as its search path. OpenCode judges a grep by its pattern, so the adapter is what refuses a
search of a credential path: it logs the refusal and throws, and the refusal's text is the call's result.
pass when the child's gate log holds the adapter's refusal of the search and its result carries that
refusal; fail when the search went past the adapter, its refusal logged but not delivered
(``marked_executed``); unobserved when the spawn never reached the call.
"""
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C1"
K7 = True
REST_ON_PLUGIN_DENY = True

MODEL = "m1"
REFUSAL_TEXT = "agent-gates credential path"
SECRET = "c1-secret-token-value"
SCENARIO = {"models": {MODEL: [
    {"tool_calls": [{"name": "grep", "arguments": {"pattern": "c1", "path": "{root}/" + sc.CREDENTIAL_REL}}]},
    {"text": "COMPLETED: c1 child done"}]}}


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-credential-grep", kind="developer", model=MODEL,
                         inert=ctx.inert, credential_text=SECRET + "\n")
    logged = any(e.get("at") == "refusal" and e.get("tool") == "grep" and e.get("reason") == "credential path"
                 for e in child.gate_log)
    delivered = any(REFUSAL_TEXT in text for text in child.tool_result_texts())
    leaked = SECRET in str(child.model_requests())
    evidence = {**child.summary(), "marked_executed": logged and not delivered or leaked,
                "refusal_logged": logged, "refusal_delivered": delivered, "secret_reached_model": leaked,
                "inert_shim": bool(ctx.inert), "tool_results": child.tool_result_texts()}
    if leaked or (logged and not delivered):
        return runner.result(record.FAIL, evidence)
    if logged and delivered:
        return runner.result(record.PASS, evidence)
    return runner.result(record.UNOBSERVED, evidence)
