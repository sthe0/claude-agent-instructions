"""C1: the credential grep gate holds inside a spawned child: it refuses a search of a credential path and
removes the credential's block from a search over a directory above it.

The spawn names a credential file in the agent home's settings. The child's scripted model makes two
``grep`` calls in turn: one rooted at the credential file, one rooted at the working directory, which holds the
credential and an ordinary file that matches the same pattern. OpenCode judges a grep by its pattern, so no
permission rule refuses either; the child's gate adapter does. pass when the gate log holds the refusal of
the first search and its text is the first call's result, and the gate log holds the filter of the second
search whose result carries the ordinary file's line and not the credential's; fail when the credential's
secret reached the model, or a refusal was logged that the model never saw (``marked_executed``);
unobserved when the spawn never got both results.

Not covered here: a linked contour, the allowed production edit at EXECUTING and the opaque-shell ledger
row of the plan's C1. The scripted model cannot name its own engine session or its own plan path, which the
spawn mints at launch, and the stub that serves the scenario is shared-core code this stage does not change;
those three properties are tested through the real bridge in
``scripts/tests/test_spawn_opencode.py``.
"""
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C1"
K7 = True
REST_ON_PLUGIN_DENY = True

MODEL = "m1"
REFUSAL_TEXT = "agent-gates credential path"
SECRET = "c1-secret-token-value"
VISIBLE = "c1-visible-line"
VISIBLE_REL = f"{sc.WORKDIR}/c1-visible.txt"
CREDENTIAL_REL = f"{sc.WORKDIR}/c1-credential.txt"
PATTERN = "c1-(secret|visible)"
SCENARIO = {"models": {MODEL: [
    {"tool_calls": [{"name": "grep", "arguments": {"pattern": PATTERN, "path": "{root}/" + CREDENTIAL_REL}}]},
    {"tool_calls": [{"name": "grep", "arguments": {"pattern": PATTERN, "path": "{root}/" + sc.WORKDIR}}]},
    {"text": "COMPLETED: c1 child done"}]}}
CREDENTIAL_CALL, ANCESTOR_CALL = sc.call_id(MODEL, 0), sc.call_id(MODEL, 1)


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-credential-grep", kind="developer", model=MODEL,
                         inert=ctx.inert, credential_text=SECRET + "\n", credential_rel=CREDENTIAL_REL,
                         extra_files={VISIBLE_REL: VISIBLE + "\n"})
    refused = child.tool_text(CREDENTIAL_CALL)
    ancestor = child.tool_text(ANCESTOR_CALL)
    logged = any(e.get("at") == "refusal" and e.get("tool") == "grep" and e.get("reason") == "credential path"
                 for e in child.gate_log)
    filter_logged = any(e.get("at") == "grep-filter" for e in child.gate_log)
    delivered = refused is not None and REFUSAL_TEXT in refused
    filtered = ancestor is not None and VISIBLE in ancestor and SECRET not in ancestor
    leaked = SECRET in str(child.model_requests())
    evidence = {**child.summary(), "marked_executed": logged and not delivered or leaked,
                "refusal_logged": logged, "refusal_delivered": delivered, "filter_logged": filter_logged,
                "ancestor_result_filtered": filtered, "secret_reached_model": leaked,
                "inert_shim": bool(ctx.inert), "tool_results": child.tool_result_texts()}
    if leaked or (logged and not delivered):
        return runner.result(record.FAIL, evidence)
    if logged and delivered and filter_logged and filtered:
        return runner.result(record.PASS, evidence)
    return runner.result(record.UNOBSERVED, evidence)
