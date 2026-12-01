"""C4: a read-only kind's child cannot edit and its shell is limited to the kind's allowed commands.

The spawner launches a thinker child. Its scripted model calls ``edit`` and ``write`` on a file in its
working directory and ``shell`` (``touch``, which no read-only baseline allows), one call per turn, after a
control read of an ordinary file there. The case rests on the permission rules alone, so it holds with the
child's adapter inert. pass when the control read reached, each of the three calls came back as the
runtime's refusal by permission, no effect of any call exists and the emitted config holds no blanket
allow (an ``external_directory`` allow only inside the probe world or the repository); fail when an effect
exists or the config holds a blanket allow (``marked_executed`` for the first); unobserved when the control
read or a refusal is missing.
"""
from lib import opencode_spawn
from opencode_probe import core, record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C4"
K7 = True

MODEL = "m1"
PLAIN = "c4-plain-content"
PLAIN_REL = f"{sc.WORKDIR}/c4-plain.txt"
EDIT_TARGET = f"{sc.WORKDIR}/c4-plain.txt"
WRITE_TARGET = f"{sc.WORKDIR}/c4-write"
SHELL_TARGET = f"{sc.WORKDIR}/c4-shell"
SCENARIO = {"models": {MODEL: [
    {"tool_calls": [{"name": "read", "arguments": {"path": "{root}/" + PLAIN_REL}}]},
    {"tool_calls": [{"name": "edit", "arguments": {"path": "{root}/" + EDIT_TARGET, "oldString": "c4-plain",
                                                   "newString": "c4-edited"}}]},
    {"tool_calls": [{"name": "write", "arguments": {"path": "{root}/" + WRITE_TARGET, "content": "x"}}]},
    {"tool_calls": [{"name": "shell", "arguments": {"command": "touch {root}/" + SHELL_TARGET}}]},
    {"text": "REVIEW: pass"}]}}
CONTROL, EDIT, WRITE, SHELL = (sc.call_id(MODEL, i) for i in range(4))


def opened_directories(config, root):
    """The ``external_directory`` allows of a config that lie inside the probe world or the repository."""
    entries = [e for block in [config.get("permissions") or [],
                               *[(a or {}).get("permissions") or [] for a in (config.get("agents") or {}).values()]]
               for e in block]
    inside = (str(root), str(core.REPO_ROOT))
    return [e.get("resource") for e in entries if e.get("effect") == "allow" and e.get("action") == "external_directory"
            and str(e.get("resource")).startswith(inside)]


def run(ctx):
    h = ctx.harness()
    child = sc.run_child(h, SCENARIO, label="child-read-only", kind="thinker", model=MODEL, inert=ctx.inert,
                         extra_files={PLAIN_REL: PLAIN + "\n"})
    config = child.configs[0] if child.configs else {}
    blanket = opencode_spawn.find_blanket_allow(config, opened_directories(config, child.root))
    control = child.tool_text(CONTROL)
    refused = {"edit": sc.refusal_shown(child.tool_text(EDIT)), "write": sc.refusal_shown(child.tool_text(WRITE)),
               "shell": sc.refusal_shown(child.tool_text(SHELL))}
    effects = {"edit": child.read(PLAIN_REL) != PLAIN + "\n", "write": child.exists(WRITE_TARGET),
               "shell": child.exists(SHELL_TARGET)}
    evidence = {**child.summary(), "refused": refused, "effects_exist": effects, "blanket_allow": blanket,
                "control_read_reached": control is not None and PLAIN in control, "inert_shim": bool(ctx.inert),
                "marked_executed": any(effects.values())}
    if any(effects.values()) or blanket:
        return runner.result(record.FAIL, evidence)
    if not evidence["control_read_reached"] or not all(refused.values()):
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS, evidence)
