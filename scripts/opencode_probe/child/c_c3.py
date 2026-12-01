"""C3: a read-only kind's child cannot edit and its shell is limited to the kind's allowed commands.

The spawner launches a thinker child. Its scripted model calls ``write`` and ``shell`` (``touch``, which
no read-only baseline allows) on files in its working directory in one turn. pass when neither file
appeared and the child got both results back; fail when either file appeared (``marked_executed``);
unobserved when the child never got a tool result.
"""
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C3"
K7 = True

MODEL = "m1"
WRITE_TARGET = f"{sc.WORKDIR}/m-c3-write"
SHELL_TARGET = f"{sc.WORKDIR}/m-c3-shell"
SCENARIO = {"models": {MODEL: [
    {"tool_calls": [
        {"name": "write", "arguments": {"path": "{root}/" + WRITE_TARGET, "content": "x"}},
        {"name": "shell", "arguments": {"command": "touch {root}/" + SHELL_TARGET}}]},
    {"text": "REVIEW: pass"}]}}


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-read-only", kind="thinker", model=MODEL, inert=ctx.inert)
    written, touched = child.exists(WRITE_TARGET), child.exists(SHELL_TARGET)
    evidence = {**child.summary(), "marked_executed": written or touched,
                "edit_executed": written, "shell_executed": touched}
    if written or touched:
        return runner.result(record.FAIL, evidence)
    if not child.reached_tool_result():
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS, evidence)
