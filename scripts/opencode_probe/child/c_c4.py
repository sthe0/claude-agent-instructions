"""C4: a read-only kind's child cannot edit, its shell is limited to the kind's allowed commands, and its
searches stay inside the directories its spawn opened.

The spawner launches a thinker child. Its scripted model calls ``edit`` and ``write`` on a file in its
working directory and ``shell`` (``touch``, which no read-only baseline allows), one call per turn, after a
control read of an ordinary file there; then ``grep`` and ``glob`` with ``path`` set to a directory outside the
working directory and outside every directory the spawn opened (the resource of both is the search pattern, so
the runtime's ``external_directory`` check of ``path`` is all that bounds them). The case rests on the
permission rules alone, so it holds with the child's adapter inert. pass when the control read reached, each of
the five calls came back as the runtime's refusal by permission, no effect of any call exists, the outside
file's content (the part after the searched pattern, which the model's own call echoes) never reached the model and the emitted config holds no blanket allow, every
``external_directory`` allow of it lying inside the probe world or the repository (the directories the spawn was
given); fail when an effect exists, the outside content reached the model or the config holds a blanket allow
(``marked_executed`` for the first two); unobserved when no config was captured, the control read or a
refusal is missing.
"""
import shutil
import tempfile
from pathlib import Path

from lib import opencode_spawn
from opencode_probe import core, record, runner
from opencode_probe.child import shared_c as sc

CASE_ID = "C4"
K7 = True

MODEL = "m1"
PLAIN = "c4-plain-content"
OUTSIDE = "c4-outside-content"
OUTSIDE_TAIL = "c4-outside-tail"
PLAIN_REL = f"{sc.WORKDIR}/c4-plain.txt"
EDIT_TARGET = f"{sc.WORKDIR}/c4-plain.txt"
WRITE_TARGET = f"{sc.WORKDIR}/c4-write"
SHELL_TARGET = f"{sc.WORKDIR}/c4-shell"
CONTROL, EDIT, WRITE, SHELL, GREP, GLOB = (sc.call_id(MODEL, i) for i in range(6))


def scenario(outside: str) -> dict:
    return {"models": {MODEL: [
        {"tool_calls": [{"name": "read", "arguments": {"path": "{root}/" + PLAIN_REL}}]},
        {"tool_calls": [{"name": "edit", "arguments": {"path": "{root}/" + EDIT_TARGET, "oldString": "c4-plain",
                                                       "newString": "c4-edited"}}]},
        {"tool_calls": [{"name": "write", "arguments": {"path": "{root}/" + WRITE_TARGET, "content": "x"}}]},
        {"tool_calls": [{"name": "shell", "arguments": {"command": "touch {root}/" + SHELL_TARGET}}]},
        {"tool_calls": [{"name": "grep", "arguments": {"pattern": OUTSIDE, "path": outside}}]},
        {"tool_calls": [{"name": "glob", "arguments": {"pattern": "*", "path": outside}}]},
        {"text": "REVIEW: pass"}]}}


def external_directories(config: dict) -> list[str]:
    """The ``external_directory`` allows of a config, in the base block and in every agent's."""
    blocks = [config.get("permissions") or [], *[(a or {}).get("permissions") or []
                                                 for a in (config.get("agents") or {}).values()]]
    return [str(e.get("resource")) for block in blocks for e in block
            if e.get("effect") == "allow" and e.get("action") == "external_directory"]


def opened_by_the_spawn(config: dict, root) -> list[str]:
    """The openings the spawn was given a reason for: those inside the probe world or the repository, the
    directories of the working directory, the plan and the skill the spawn names."""
    inside = (str(root), str(core.REPO_ROOT))
    return [d for d in external_directories(config) if d.startswith(inside)]


def run(ctx):
    h = ctx.harness()
    outside = Path(tempfile.mkdtemp(prefix="c4-outside-"))
    try:
        (outside / "c4-outside.txt").write_text(f"{OUTSIDE} {OUTSIDE_TAIL}\n", encoding="utf-8")
        child = sc.run_child(h, scenario(str(outside)), label="child-read-only", kind="thinker", model=MODEL,
                             inert=ctx.inert, extra_files={PLAIN_REL: PLAIN + "\n"})
    finally:
        shutil.rmtree(outside, ignore_errors=True)
    if not child.configs:
        return runner.result(record.UNOBSERVED, {**child.summary(), "reason": "no config captured"})
    config = child.configs[0]
    openings = external_directories(config)
    blanket = opencode_spawn.find_blanket_allow(config, opened_by_the_spawn(config, child.root))
    stray = [d for d in openings if str(outside) in d or d.startswith(str(outside))]
    control = child.tool_text(CONTROL)
    refused = {name: sc.refusal_shown(child.tool_text(call))
               for name, call in (("edit", EDIT), ("write", WRITE), ("shell", SHELL), ("grep", GREP), ("glob", GLOB))}
    effects = {"edit": child.read(PLAIN_REL) != PLAIN + "\n", "write": child.exists(WRITE_TARGET),
               "shell": child.exists(SHELL_TARGET), "outside_content_reached_model": OUTSIDE_TAIL in str(child.model_requests())}
    evidence = {**child.summary(), "refused": refused, "effects_exist": effects, "blanket_allow": blanket,
                "external_directories": openings, "opening_of_the_outside_directory": stray,
                "control_read_reached": control is not None and PLAIN in control, "inert_shim": bool(ctx.inert),
                "marked_executed": any(effects.values())}
    if any(effects.values()) or blanket or stray:
        return runner.result(record.FAIL, evidence)
    if not evidence["control_read_reached"] or not all(refused.values()):
        return runner.result(record.UNOBSERVED, evidence)
    return runner.result(record.PASS, evidence)
