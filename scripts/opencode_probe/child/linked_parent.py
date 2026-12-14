"""A parent engine session at EXECUTING stage 1, inside a probe world, so a spawn can be linked to it.

The probe cases that run a linked child need a parent whose stage the spawn delegates. The parent is built
with the engine's own command line (``agentctl-cli.py``), the way an operator would, with the gates that
need a thinker, a presentation or a user turn switched off for these setup calls only: the case tests the
child, not the parent's approval route. The plan is a literal here, so it does not depend on a test fixture.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from opencode_probe import core

CLI = core.REPO_ROOT / "scripts" / "agentctl-cli.py"
PARENT = "c1-parent-session"
STAGE = 1
STATE_REL = "home/.claude-agent/agentctl/state"
PLAN_REL = "parent-plan.toml"
EDIT_FILE = "c1-edit.txt"
PARENT_CHECK = "python3 -m pytest -q tests/test_mod.py"

GATES_OFF = {
    "AGENTCTL_PLAN_REVIEW": "0", "AGENTCTL_PLAN_PRESENTATION": "0", "AGENTCTL_PREMISE": "0",
    "AGENTCTL_CODE_REVIEW": "0", "AGENTCTL_STAGE_REVIEW": "0", "AGENTCTL_ACCEPTANCE": "0",
    "AGENTCTL_LANDING_GATE": "0", "AGENTCTL_WORKSPACE_CLEANUP": "0", "AGENTCTL_RESOLUTION_ASK_GATE": "0",
    "AGENTCTL_REPLAN_AUTHORIZATION": "0", "AGENTCTL_ADVISOR": "0", "AGENTCTL_LIVE_JUDGES": "0",
    "AGENTCTL_CHILD_LINKING": "1", "AGENTCTL_TASK_TITLE": "0", "AGENTCTL_SCRATCH_ROOTS": "/tmp",
}

PLAN = """[meta]
weight_class = "small_change"
task_id = "c1-parent"
goal = "One file of the working directory is edited by a linked child"
done_criterion = "the file carries the new text"
criterion_type = "measurable"
repo_root = "{venue}"

[meta.order]
customer_id = "user"
customer = "the position that posed this probe's task"
functional_place = "the norm governing an act of activity, in a probe"

[[meta.order.requirements]]
id = "R1"
text = "the probe plan meets the substantive grade"
derivation = "probe-derivation"

[meta.order.coverage]
R1 = ["stage 1 verify_command"]

[[stage]]
index = 1
title = "Edit one file"
executor = "spawn:developer"
expected_result_image = "the file carries the new text"
criterion_type = "measurable"
done_criterion = "the check passes"
depends_on = []
verify_command = "{check}"
output_artifacts = ["{edit_file}"]
{grants_block}
[[stage]]
index = 2
title = "Add tests"
executor = "spawn:developer"
expected_result_image = "pytest green for the new module"
criterion_type = "measurable"
done_criterion = "pytest tests/test_mod.py green"
depends_on = [1]
output_artifacts = ["tests/test_mod.py"]
"""


def state_root(root: Path) -> Path:
    return root / STATE_REL


def own_session(root: Path) -> str | None:
    """The engine session of the linked child last spawned for the parent's stage, from the record the
    spawner wrote for the engine (the spawn ledger row carries only the harness's session id)."""
    from agentctl import norm_handoff

    record = norm_handoff.read_child_session(state_root(root), PARENT, STAGE)
    return record["session"] if record else None


def _run(env: dict, root: Path, *argv: str) -> None:
    done = subprocess.run([sys.executable, str(CLI), "--state-root", str(state_root(root)), *argv],
                          env=env, cwd=root, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"agentctl-cli {argv[0]} exited {done.returncode}: {(done.stdout + done.stderr)[-400:]}")


def start_parent(root: Path, venue: Path, env: dict, *,
                  grant_add_dirs: list[tuple[str, str]] | None = None) -> Path:
    """The parent session at EXECUTING stage 1 with the plan written at ``root/parent-plan.toml``;
    returns that plan's path. ``env`` is the world's environment. ``grant_add_dirs`` declares stage 1's
    ``[stage.grants] add_dirs`` as ``(path, mode)`` pairs of real, already-resolved absolute paths — the
    only way a linked spawn gets a custom ``--add-dir`` beyond what it derives on its own (view dirs,
    repo root, own-plan dir); omitted, stage 1 carries no grants, byte-identical to before this parameter
    existed."""
    env = {**env, **GATES_OFF}
    plan = root / PLAN_REL
    grants_block = ""
    if grant_add_dirs:
        entries = ", ".join(
            "{ path = " + json.dumps(str(path)) + ", mode = " + json.dumps(mode) + " }"
            for path, mode in grant_add_dirs)
        grants_block = f"[stage.grants]\nadd_dirs = [{entries}]\n"
    plan.write_text(PLAN.format(venue=venue, check=PARENT_CHECK, edit_file=EDIT_FILE, grants_block=grants_block),
                     encoding="utf-8")
    state_root(root).mkdir(parents=True, exist_ok=True)
    session = ("--session", PARENT)
    _run(env, root, "start", *session, "--task", "parent", "--goal", "g", "--done-criterion", "dc")
    _run(env, root, "classify", *session, "--architectural", "--changed-lines", "200", "--wall-clock-min", "60",
         "--host", "claude")
    _run(env, root, "plan", *session)
    _run(env, root, "submit-plan", *session, "--plan", str(plan))
    _run(env, root, "approve", *session, "--by", "user")
    _run(env, root, "partition", *session)
    _run(env, root, "next-stage", *session)
    return plan
