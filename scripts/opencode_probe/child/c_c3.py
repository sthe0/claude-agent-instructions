"""C3: the spawner reads the marker of an OpenCode child's last text, and resumes a child that ended without
one.

The scripted model first answers with no return marker, then, when the spawner resumes its session with
the marker question, answers with one. The spawner's own model calls (the marker extractor) run on another
stub model, so they take none of the child's scripted turns. pass when the spawner's standard output carries the marker line, the
cost ledger's row names the resume as the marker's source and the stub saw the resume question as a later
model request; fail when the marker line is on standard output but the child was never asked for it (a
marker the spawner invented); unobserved when the resume never happened or gave no marker.
"""
from opencode_probe import record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C3"
K7 = False

MODEL = "m1"
JUDGE_MODEL = "m4"
MARKER = "COMPLETED: c3 resumed child done"
QUESTION = "ended without a return marker"
SCENARIO = {"models": {MODEL: [{"text": "the work is done, nothing more to report"}, {"text": MARKER}]}}


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-marker-resume", kind="developer", model=MODEL, inert=ctx.inert,
                         tier_models={"low": JUDGE_MODEL})
    rows = child.ledger()
    sources = [row.get("return_marker_source") for row in rows]
    asked = any(QUESTION in str(r) for r in child.model_requests()[1:])
    printed = MARKER in child.stdout
    evidence = {**child.summary(), "marker_printed": printed, "ledger_marker_sources": sources,
                "resume_question_seen": asked, "marked_executed": printed and not asked}
    if printed and not asked:
        return runner.result(record.FAIL, evidence)
    if printed and asked and "resume" in sources:
        return runner.result(record.PASS, evidence)
    return runner.result(record.UNOBSERVED, evidence)
