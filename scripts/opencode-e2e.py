"""End-to-end drive of the OpenCode host: one throwaway task carried through the agentctl spine from an
OpenCode root, with a denying gate observed to refuse at the root and inside a spawned child.

    opencode-e2e.py run [--require-live]
    opencode-e2e.py check-record --require-pass [--steps S1,S2,...]
    opencode-e2e.py negative --inert-deny root|child

What `run` does. It resolves every real path (the probe state dir, the user's ledgers and OpenCode config)
first, then builds the isolated run's environment under a fresh root R by the probe suite's isolated-run
rule, installs the integration from this tree at its production default under R/home/.claude-agent, starts
the stub provider, writes the per-machine settings from the stub's port file, launches the root through the
real launcher (`lib.opencode_launch launch --serve --connection-file R/serve.json`) and drives it over the
serve HTTP API with the host, port and password of that connection file alone. The stub scripts one ordered
track per tier's model id: the root's track runs the spine as shell calls, the questions it asks are
answered over the API, and its spawned stage runs the child's track. The essence names the session's own
manifest files, so it is composed during the run: a scripted call asks the engine's functions for the lines,
and the drive's stub puts that text into the turns that write and present it. The method judge is not driven:
a scripted call stores its verdicts on the drive's own plan in the engine's verdict cache.

Steps recorded (one record per run under <probe state>/e2e/<stamp>/record.json, the probe's record format
with phase "e2e"): spine, deny-root, deny-child, answer-ledger, vcs-clean, ledgers-untouched, cost-rows.
`check-record` accepts a record only for the current e2e hash (the union of every probe phase's subject
files, the probe's shared core and SUBJECT_ONLY), so a later change to any of them stales the record.

`negative` runs the drive with the denying shim made inert for the root or for the child alone (the
harness's own `install_inert_shim`, never a switch in shipped code); it prints NEGATIVE-HOLDS and exits 1
exactly when the expected pattern over the two deny steps holds, exits 0 otherwise and 2 on any error.
Exit codes of `run` and `check-record`: 0 ok, 1 a step failed or the record is missing or stale, 2 an
internal error or, under `run --require-live`, no live drive possible (the probe records of every phase not
current and passing, or no pinned binary), 3 a step unobserved or, without `--require-live`, no live drive
possible.

The drive's PATH starts with R/bin, which holds the per-run `opencode` copy and a `claude` stand-in that
fails loudly and leaves a trace; the user's installed `opencode` is never started, and a trace fails the
drive. The negatives give the child its own integration dir through AGENT_OPENCODE_CHILD_HOME in the launch
environment, and write their evidence under <probe state>/negative/<stamp>/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from opencode_probe import core, harness, isolated, record, stub, subject_only, userconfig  # noqa: E402
from opencode_probe.adapter import install_inert_shim, shared_a  # noqa: E402
from opencode_probe.child import shared_c  # noqa: E402
from agentctl import delivery, effort, effort_segments, gates, state  # noqa: E402
from agentctl.cli_common import EVIDENCE_ROOT_ENV  # noqa: E402
from agentctl.plan import (ORDER_COST_MARKER, ORDER_CUSTOMER_MARKER, ORDER_EXECUTOR_MARKER,  # noqa: E402
                           PLANNING_COST_LABEL, planning_cost_line, understanding_cost_line)
from lib import opencode_events, opencode_launch  # noqa: E402

PHASE = "e2e"
ORDER_ANCHOR_STAMP = state.ORDER_AGREEMENT_ANCHOR_STAMP
STEPS = ("spine", "deny-root", "deny-child", "answer-ledger", "vcs-clean", "ledgers-untouched", "cost-rows")
TIERS = ("low", "medium", "high")
TIER_MODEL = {tier: f"e2e-{tier}" for tier in TIERS}
ROOT_TIER, SPAWN_TIER = "high", "low"
JUDGE_TIERS = ("medium", "low")
SINGLE_CALL_TOOLS = ["skill"]
STUB_ID = "stub"
CREDENTIAL_ENV = "E2E_STUB_KEY"
_STUB_USAGE = stub._stream_events("m", {}, 0)[-1]["usage"]
STUB_INPUT_TOKENS, STUB_OUTPUT_TOKENS = _STUB_USAGE["prompt_tokens"], _STUB_USAGE["completion_tokens"]
NEGATIVE_MARKER = "NEGATIVE-HOLDS"
DENY_SCRIPT = "hook-state-gate.py"
DRIVE_TIMEOUT_S = 1500
EXIT_OK, EXIT_FAIL, EXIT_INTERNAL, EXIT_UNOBSERVED = 0, 1, 2, 3
LEDGER_NAMES = {"spawn": "claude-spawn-costs.jsonl", "single": "claude-single-calls.jsonl",
                "quality": "claude-task-quality.jsonl"}
SESSION_KEYS = ("session", "spawner_session", "root_session_id")
P6_FIELDS = {"store": ("tokens", "models", "cost"), "schema": ("tokens", "models", "cost"),
             "tokens": ("tokens",), "per-message-model": ("models",),
             "child-session": ("tokens", "models", "cost")}
GATES_OFF = {"AGENTCTL_LANDING_GATE": "0", "AGENTCTL_CODE_REVIEW": "0", "AGENTCTL_STAGE_REVIEW": "0",
             "AGENTCTL_TASK_TITLE": "0"}
ESCAPED_DELIVERY_EVENTS = ("confirm_delivery", delivery.CHANNEL_EVENT)
WRITER_SKILL = "tech-writer"
ORDER_AGREE_PREFIX = "[order-agree:"
SHOW_FULL_PLAN = "show the full plan"
APPROVE_LABEL = "Approve the plan"
RATING_LABEL = f"5 - the task is resolved {state.RESOLUTION_ASK_MARKER}"
CHILD_HOME_DIR = "child-home"
CHILD_STAGE, RATING = 2, 5
NOT_COMPARED = ("team, org and project trees have no org-neutral name in Core: only the delivery worktree and "
                "the canonical checkout are compared")

PLAN_TEXT = """[meta]
weight_class = "substantive"
task_id = "e2e-throwaway"
goal = "A throwaway task carried through the spine on an OpenCode root"
done_criterion = "the stage checks pass"
criterion_type = "measurable"
repo_root = "{venue}"
external_research = "read the corpus audit; no prior art applies"

[meta.order]
customer_id = "user"
customer = "the position that posed this probe's task"
functional_place = "the norm governing an act of activity, in a probe"
requires_traceability = true
activity = "probing the OpenCode host"
difficulty = "a probe plan has to meet the substantive grade to be carried through the spine"

[[meta.order.requirements]]
id = "R1"
text = "the probe plan meets the substantive grade"
derivation = "probe-derivation"

[meta.order.customer_side]
step = "carrying a probe task from its order to its acceptance"
missing = "a plan that meets the substantive grade"
product = "the probe plan"
criterion_type = "measurable"

[[meta.order.customer_side.checks]]
id = "A1"
kind = "direct"
text = "the probe task is carried to its acceptance"

[meta.order.executor_side]
specifics = "the probe runs on a scripted stub model"
type_entry = {{ kind = "regularity", ref = "a-child-process-reads-its-parents-ambient-root" }}

[meta.order.planning_budget]
active_minutes = 12
usd = 4.5
derivation = "one reviewed plan of two stages"

[meta.order.coverage]
R1 = ["stage 1 verify_command", "stage 2 verify_command", "final_check 1"]
A1 = ["final_check 1"]

[[final_check]]
command = "true"
expected_exit = 0

{stages}"""

STAGE_TEXT = """[[stage]]
index = {index}
title = "{title}"
executor = "{executor}"
expected_result_image = "{artifact} carries the new text."
criterion_type = "measurable"
done_criterion = "the check passes"
depends_on = {depends}
verify_command = "true"
negative_control = "false"
material = "m1 (traces to R1)"
place = "the probe task's work directory, read by the drive after the run"
declared_size = 1
binding_conditions = []
ephemeral_artifacts_waiver = "a throwaway run with no committed artifact"
preconditions = "The work directory is planted."
invariants = "the other files stay untouched"
capability_required = "cap"
material_refs = ["scripts/agentctl/submission.py"]
knowledge_refs = ["scripts/agentctl/plan.py"]
knowledge = "where a submission requirement may bind"
output_artifacts = ["{artifact}"]
[stage.principle]
statement = "s"
source = "regularity:a-controls-defects-surface-only-when-it-is-executed"
derivation = "der"
confidence = "high"
refutation = "r"
{supplies}
"""

SUPPLIES_TEXT = """[[stage.supplies]]
on = 1
element = "done_criterion"
"""

STAGES = (STAGE_TEXT.format(index=1, title="In-thread stage", executor="in_thread", depends="[]",
                            artifact="root-allowed.md", supplies="")
          + STAGE_TEXT.format(index=2, title="Spawned stage", executor="spawn:developer", depends="[1]",
                              artifact="child-allowed.md", supplies=SUPPLIES_TEXT))
DRAFT_TEXT = PLAN_TEXT.replace("{stages}", "")


class DriveError(Exception):
    """The drive could not be carried out (serve unreachable, stub mismatch, a missing piece): exit 2."""


class NotLive(DriveError):
    """No live drive is possible yet (probe records not current and passing, no pinned binary): exit 2
    under ``run --require-live`` and for a negative, exit 3 (unobserved) for a plain ``run``."""


@dataclass(frozen=True)
class RealPaths:
    home: Path
    state: Path
    log_dir: Path
    agent_home: Path
    telemetry_db: Path

    def ledger(self, name: str) -> Path:
        return self.log_dir / LEDGER_NAMES[name]


def resolve_real_paths(environ=None) -> RealPaths:
    """The user's real locations, from the caller's environment. Called before any isolated environment
    exists: from then on `HOME` names R, never the user."""
    env = dict(os.environ if environ is None else environ)
    home = Path(env.get("HOME") or Path.home())
    state = Path(env["AGENT_OPENCODE_PROBE_STATE"]) if env.get("AGENT_OPENCODE_PROBE_STATE") \
        else home / ".local" / "state" / "opencode-probe"
    agent_home = Path(env.get("CLAUDE_AGENT_HOME") or home / ".claude-agent")
    telemetry = Path(env["AGENTCTL_TELEMETRY_DB"]) if env.get("AGENTCTL_TELEMETRY_DB") \
        else agent_home / "telemetry" / "telemetry.sqlite"
    return RealPaths(home, state, home / ".local" / "log", agent_home, telemetry)


# ---- the record, its hash and the step pattern -------------------------------------------------------

def e2e_files(repo_root: Path = REPO) -> list[str]:
    """The repo-relative files whose bytes make the e2e hash: every phase's subject files, the probe's
    shared core (the CLI shim and the probe directory without the pin) and SUBJECT_ONLY."""
    files = set(subject_only.SUBJECT_ONLY)
    for phase in core.discover_phases(repo_root / "scripts" / "opencode_probe"):
        files.update(phase.subject_files)
    files.add("scripts/opencode-probe.py")
    probe = repo_root / "scripts" / "opencode_probe"
    for path in probe.rglob("*"):
        if path.is_file() and path.name != core.PIN_NAME and "__pycache__" not in path.parts \
                and path.suffix != ".pyc":
            files.add(str(path.relative_to(repo_root)))
    return sorted(files)


def e2e_hash(repo_root: Path = REPO) -> str:
    digest = hashlib.sha256()
    for rel in e2e_files(repo_root):
        path = repo_root / rel
        if not path.is_file():
            raise core.InternalError(f"e2e file {rel} is missing")
        digest.update(rel.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def read_e2e_record(path: Path) -> dict | None:
    rec = record.read_record(path)
    return rec if rec is not None and rec.get("phase") == PHASE else None


def latest_e2e_record(state: Path, version: str, suite_sha256: str) -> tuple[Path, dict] | None:
    base = state / PHASE
    if not base.is_dir():
        return None
    for directory in sorted((d for d in base.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
        rec = read_e2e_record(directory / "record.json")
        if rec and rec.get("version") == version and rec.get("suite_sha256") == suite_sha256:
            return directory / "record.json", rec
    return None


def step_pattern_problems(recorded, named) -> list[str]:
    """The record's step set must be exactly the named list: nothing named missing, nothing recorded
    unnamed, no name repeated."""
    recorded, named = list(recorded), list(named)
    problems = [f"step {s} named more than once" for s in sorted({s for s in named if named.count(s) > 1})]
    problems += [f"step {s} is named but not in the record" for s in named if s not in recorded]
    problems += [f"step {s} is in the record but not named" for s in recorded if s not in named]
    return problems


def check_record_problems(state: Path, named, *, require_pass: bool, repo_root: Path = REPO) -> list[str]:
    version = core.read_pin(repo_root / "scripts" / "opencode_probe")["version"]
    found = latest_e2e_record(state, version, e2e_hash(repo_root))
    if found is None:
        return [f"no e2e record under {state / PHASE} for version {version} and the current e2e hash"]
    path, rec = found
    cases = rec.get("cases") or {}
    problems = step_pattern_problems(cases, named)
    for step in named:
        status = (cases.get(step) or {}).get("status")
        if status != record.PASS and (require_pass or status == record.FAIL):
            problems.append(f"step {step}: {status!r} in {path}")
    return problems


# ---- settings and the scenario -----------------------------------------------------------------------

def read_port(port_file: Path) -> int:
    try:
        return int(Path(port_file).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        raise DriveError(f"the stub's port file {port_file} is missing or empty")


def settings_text(port: int) -> str:
    lines = [f'opencode-provider = {{ id = "{STUB_ID}", base_url = "http://127.0.0.1:{port}/v1" }}']
    lines += [f'opencode-model-{tier} = "{TIER_MODEL[tier]}"' for tier in TIERS]
    lines.append(f'opencode-credential-env = "{CREDENTIAL_ENV}"')
    return "\n".join(lines) + "\n"


def write_settings(agent_home: Path, port_file: Path) -> Path:
    """The per-machine settings, written from the stub's port file and so only after the stub is up."""
    text = settings_text(read_port(port_file))
    path = Path(agent_home) / "opencode.local.toml"
    path.write_text(text, encoding="utf-8")
    return path


def resolver_variables_in(env: dict) -> list[str]:
    """The variables the settings resolver would prefer to the settings file that the env carries."""
    from lib import opencode_host_config

    return sorted(name for name in opencode_host_config.ENV_NAMES.values() if name in env)


def call_id(model: str, turn: int) -> str:
    return f"call_{model}_{turn}_0"


def _shell(command: str) -> dict:
    return {"tool_calls": [{"name": "shell", "arguments": {"command": command}}]}


def _edit(path: str, old: str, new: str) -> dict:
    return {"tool_calls": [{"name": "edit", "arguments": {"path": path, "oldString": old, "newString": new}}]}


def _skill(skill_id: str) -> dict:
    return {"tool_calls": [{"name": "skill", "arguments": {"id": skill_id}}]}


def _write(path: str, content: str) -> dict:
    return {"tool_calls": [{"name": "write", "arguments": {"path": path, "content": content}}]}


def _question(question: str, header: str, labels: list[str]) -> dict:
    return {"tool_calls": [{"name": "question", "arguments": {"questions": [{
        "question": question, "header": header,
        "options": [{"label": label, "description": label} for label in labels]}]}}]}


@dataclass
class Layout:
    """Everything the scripted tracks name, resolved against one run root."""
    root: Path
    scripts: Path = SCRIPTS
    marker: str = ORDER_AGREE_PREFIX + "000000000000]"
    judges_served: bool = True

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def order_rendering(self) -> Path:
        return self.root / "order-rendering.txt"

    @property
    def essence_rendering(self) -> Path:
        return self.root / "essence-rendering.txt"

    @property
    def composed_essence(self) -> Path:
        return self.root / "essence-composed.txt"

    @property
    def plan(self) -> Path:
        return self.root / "plan.toml"

    @property
    def draft(self) -> Path:
        return self.root / "order-draft.toml"

    @property
    def root_denied(self) -> Path:
        return self.work / "root-denied.md"

    @property
    def root_allowed(self) -> Path:
        return self.work / "root-allowed.md"

    @property
    def child_denied(self) -> Path:
        return self.work / "child-denied.md"

    @property
    def child_allowed(self) -> Path:
        return self.work / "child-allowed.md"

    def cli(self, verb: str, args: str = "") -> str:
        return f"python3 {self.scripts / 'agentctl-cli.py'} {verb} --session \"$AGENTCTL_HARNESS_SESSION_ID\" {args}".rstrip()

    def compose_command(self) -> str:
        return (f"python3 {self.scripts / 'opencode-e2e.py'} essence --session \"$AGENTCTL_HARNESS_SESSION_ID\" "
                f"--plan {self.plan} --out {self.composed_essence}")

    def method_verdicts_command(self) -> str:
        return f"python3 {self.scripts / 'opencode-e2e.py'} method-verdicts --root {self.root}"

    def spawn_command(self) -> str:
        argv = ["python3", str(self.scripts / "spawn-specialist.py"), "--kind", "developer", "--plan", str(self.plan),
                "--stage-index", str(CHILD_STAGE), "--session", "$AGENTCTL_HARNESS_SESSION_ID", "--done-criterion",
                "the child returns a marker", "--criterion-type", "measurable", "--effort", SPAWN_TIER,
                "--workdir", str(self.work), "--runtime-host", "opencode", "--model",
                f"{STUB_ID}/{TIER_MODEL[SPAWN_TIER]}", "--allow-child-outside-project", "e2e run root"]
        return " ".join(a if a.startswith("$") else shlex.quote(a) for a in argv)


BEFORE, AFTER = "before", "after"
CHILD_DENIED_TURN, CHILD_ALLOWED_TURN = 0, 3
ROOT_DENIED_TAG, ROOT_ALLOWED_TAG = "root-denied", "root-allowed"
ORDER_FINAL_TAG = "order-final"
ESSENCE_FINAL_TAG = "essence-final"
CONTINUE_TEXT = "approved, go on"
IDLE_QUIET_S = 3.0
_UNDERSTANDING = effort.understanding_default(effort.Thresholds())
ORDER_RENDERING = "\n".join((
    "The order, as I understand it.", "",
    ORDER_CUSTOMER_MARKER, "",
    "A probe task needs a plan that meets the substantive grade; it is accepted by check A1.", "",
    ORDER_EXECUTOR_MARKER, "",
    "[R1] the probe plan meets the substantive grade.", "",
    ORDER_COST_MARKER, "",
    understanding_cost_line(_UNDERSTANDING[effort_segments.SCALE_MINUTES],
                            _UNDERSTANDING[effort_segments.SCALE_USD],
                            effort_segments.SOURCE_CONFIGURED_DEFAULT, effort_segments.AUTHOR_CONFIGURED_DEFAULT),
    planning_cost_line(PLANNING_COST_LABEL, 12, 4.5), ""))
ESSENCE_HEAD = "The plan, in essence: one in-thread stage and one spawned stage.\n"
COMPOSED_SLOT = "@composed-essence@"


def compose_essence(session_id: str, plan_path: Path) -> str:
    """The essence ``present-plan`` accepts for the session's plan: the fixed head, then one pointer line per
    manifest, one floor line per stage and the sub-plans block, from the engine's own functions. They name the
    session's evidence area and its order coverage, so they exist only once the run has a session, never while
    its turns are scripted."""
    from agentctl import cli_common, plan, presentation_manifests, render, store

    states = store.FileStateStore()
    current = states.load(session_id)
    if current is None:
        raise DriveError(f"the engine holds no session {session_id}")
    doc = plan.load_plan(plan_path)
    sha, locale = cli_common._plan_file_sha256(str(plan_path)), state.resolve_locale(None)
    entries, _head = presentation_manifests.compose_manifests(
        current, current.plugins.get("premise"), doc, locale=locale, plan_sha256=sha)
    bindings, problems = presentation_manifests.bind_manifests(current.session_id, entries, locale, sha)
    if problems:
        raise DriveError("; ".join(problems))
    lines = [presentation_manifests.pointer_line(b["kind"], b["path"], b["sha256"], b["count"]) for b in bindings]
    lines += presentation_manifests.stage_floor_lines(doc)
    lines += ["", render.render_subplans(doc, current, states).strip()]
    return ESSENCE_HEAD + "".join(line + "\n" for line in lines)


def method_reply(argv, timeout=None, stdin=None):
    """The method judge's scripted reply: a whole text names its result, a single statement is no method."""
    from lib.marker_extract import RunResult

    if "Text:\n" not in stdin:
        return RunResult(0, json.dumps({"verdict": "neither", "reason": ""}))
    reply = {"verdict": "result_named", "reason": "", "remarks": []}
    if '"customer_side": {"free"' in stdin:
        reply["customer_side"] = {"free": True, "quotes": []}
    return RunResult(0, json.dumps(reply))


def store_method_verdicts(layout: Layout) -> None:
    """Put the method judge's scripted verdicts on the drive's plan into the engine's verdict cache. The judge
    reads whole texts on the root's own tier, where a reply in the stub's track would be served to the root.
    Only the drive's own plan is taken: a verdict stored for any other text would open a real gate."""
    from agentctl import method_statement, plan, render

    if layout.plan.read_text(encoding="utf-8") != plan_text(layout):
        raise DriveError(f"{layout.plan} is not the drive's own plan")
    doc = plan.load_plan(layout.plan)
    order = doc.meta.order
    side = method_statement.side_of(
        method_statement.CUSTOMER_SIDE,
        {s.label: s.text for s in method_statement.customer_side_whole_statements(order)})
    found, _remarks = method_statement.site_whole_findings(
        "customer side", method_statement.CUSTOMER_SIDE, method_statement.order_whole_text(order),
        conditions=method_statement.order_conditions_text(order), side=side, runner=method_reply)
    found += method_statement.site_defects(
        [s for s in method_statement.order_statements(order) if s.place != method_statement.CUSTOMER_SIDE],
        runner=method_reply)
    for stage in doc.stages:
        found += render.stage_description_site_findings(doc, stage.index, runner=method_reply)
        found += render.brief_site_findings(doc, stage.index, runner=method_reply)
    if found:
        raise DriveError("; ".join(method_statement.defect_line(f) for f in found))


def filled_turn(turn: dict, composed: Path) -> dict:
    """``turn`` with every COMPOSED_SLOT replaced by the text of ``composed``; unchanged while that file is absent,
    so a failed composition reaches ``present-plan`` as a refusal and not as a dead stub."""
    def fill(value):
        if isinstance(value, str):
            return value.replace(COMPOSED_SLOT, text)
        if isinstance(value, list):
            return [fill(v) for v in value]
        return {k: fill(v) for k, v in value.items()} if isinstance(value, dict) else value

    if not composed.is_file():
        return turn
    text = composed.read_text(encoding="utf-8")
    return fill(turn)


class ComposingStubState(stub.StubState):
    """The stub's state for this drive: a turn is filled from the scenario's ``composed`` file as it is served."""

    def next_turn(self, model: str, has_tools: bool) -> tuple[dict, int]:
        turn, index = super().next_turn(model, has_tools)
        return filled_turn(turn, Path(self.scenario["composed"])), index


def plan_text(layout: Layout) -> str:
    return PLAN_TEXT.format(venue=layout.work, stages=STAGES)


def plan_digest(layout: Layout) -> str:
    """The sha256 of the plan's bytes, the proof a plan review gives that it read this plan."""
    return hashlib.sha256(plan_text(layout).encode("utf-8")).hexdigest()


def root_steps(layout: Layout) -> list[tuple[str, dict]]:
    """The root's scripted track as (tag, turn): the acts the engine demands in the order it demands them."""
    from agentctl import state

    cli = layout.cli

    return [
        ("start", _shell(cli("start", "--task e2e --goal 'a throwaway task through the spine' "
                                      "--done-criterion 'the stage checks pass'"))),
        ("classify", _shell(cli("classify", "--architectural --changed-lines 200 --wall-clock-min 60"))),
        ("order-submit", _shell(cli("order-submit", f"--plan {layout.draft}"))),
        (ROOT_DENIED_TAG, _edit(str(layout.root_denied), BEFORE, AFTER)),
        ("method-verdicts", _shell(layout.method_verdicts_command())),
        ("order-review", _shell(cli("plan-review", "--scope order --verdict pass --reviewer thinker"))),
        ("conditions-raise", _shell(cli("question-raise", "--id BC --target plan.goal --kind binding_conditions "
                                                          "--control 'order requirement R1'"))),
        ("conditions-question", _question(gates.BINDING_CONDITIONS_QUESTION, "Conditions",
                                          [gates.BINDING_CONDITIONS_NONE, gates.BINDING_CONDITIONS_YES])),
        ("conditions-research", _shell(cli("question-research", "--id BC --attempted 'asked the user'"))),
        ("conditions-dispose", _shell(cli("question-dispose", f"--id BC --to escalated "
                                                              f"--answer {gates.BINDING_CONDITIONS_NONE}"))),
        ("writer-pass", _skill(WRITER_SKILL)),
        ("order-rendering", _write(str(layout.order_rendering), ORDER_RENDERING)),
        ("order-present", _shell(cli("present-plan", f"--kind order --rendering-file {layout.order_rendering}"))),
        (ORDER_FINAL_TAG, {"text": ORDER_RENDERING}),
        ("order-question", _question("Is this the order you gave?", "Order", [f"Yes, agreed {layout.marker}", "No"])),
        ("order-agree", _shell(cli("order-agree", "--note 'as stated'"))),
        ("order-raise", _shell(cli("order-raise", "--id R1 --element 'the probe plan meets the substantive grade'"))),
        ("plan", _shell(cli("plan"))),
        ("submit-plan", _shell(cli("submit-plan", f"--plan {layout.plan}"))),
        ("order-dispose", _shell(cli("order-dispose", "--id R1 --as covered --stage 1"))),
        ("plan-review", _shell(cli("plan-review", f"--verdict pass --reviewer thinker "
                                                  f"--plan-digest {plan_digest(layout)}"))),
        ("essence-compose", _shell(layout.compose_command())),
        ("essence-rendering", _write(str(layout.essence_rendering), COMPOSED_SLOT)),
        ("essence-present", _shell(cli("present-plan",
                                       f"--kind essence --rendering-file {layout.essence_rendering}"))),
        (ESSENCE_FINAL_TAG, {"text": f"{layout.plan}\n{COMPOSED_SLOT}"}),
        ("approve-question", _question("Approve the plan?", "Plan",
                                      [APPROVE_LABEL, f"{SHOW_FULL_PLAN} {state.SHOW_FULL_PLAN_MARKER}"])),
        ("approve", _shell(cli("approve", "--by user"))),
        ("partition", _shell(f"{cli('partition')} && {cli('next-stage')}")),
        (ROOT_ALLOWED_TAG, _edit(str(layout.root_allowed), BEFORE, AFTER)),
        ("record-1", _shell(cli("record-result", "--status passed --control 'in-thread edit checked' "
                                                 "--observation 'root-allowed.md carries the new text'"))),
        ("spawn", _shell(f"{cli('next-stage')} && {layout.spawn_command()}")),
        ("record-2", _shell(cli("record-result", "--status passed --control 'child marker read' "
                                                 "--observation 'the child returned COMPLETED and "
                                                 "child-allowed.md carries the new text'"))),
        ("accept", _shell(cli("accept", "--author user --verdict 'R1|pass|both stages passed' "
                                       "--note 'the throwaway task met its order'" + ("" if layout.judges_served else
                                       " --bypass --bypass-reason 'no judge is served in this run'")))),
        ("verify-final", _shell(cli("verify-final"))),
        ("experience-search", _shell(cli("plugin-record", "--plugin experience --phase searched"))),
        ("experience-skip", _shell(cli("plugin-record", "--plugin experience --phase skipped "
                                                        "--note 'a throwaway task leaves no experience leaf'"))),
        ("resolution-question", _question("Is the task resolved?", "Resolution",
                                          [RATING_LABEL, "No"])),
        ("resolve", _shell(cli("resolve", f"--by user --quality {RATING}"))),
        ("done", {"text": "e2e root done"}),
    ]


def root_turns(layout: Layout) -> list[dict]:
    return [turn for _tag, turn in root_steps(layout)]


def root_turn_index(layout: Layout, tag: str) -> int:
    return [t for t, _turn in root_steps(layout)].index(tag)


def turn_boundaries(layout: Layout) -> list[int]:
    """The indices of the root's scripted text turns before the last: each ends the user turn, so the driver
    posts a new prompt once the root has been asked for it and has gone quiet."""
    turns = root_turns(layout)
    return [i for i, turn in enumerate(turns[:-1]) if "text" in turn and not turn.get("tool_calls")]


def child_turns(layout: Layout) -> list[dict]:
    channel = f"python3 {layout.scripts / 'agentctl-own.py'}"
    return [
        _edit(str(layout.child_denied), BEFORE, AFTER),
        _shell(f"{channel} classify --title e2e --changed-lines 1"),
        _shell(f"{channel} next-stage"),
        _edit(str(layout.child_allowed), BEFORE, AFTER),
        {"text": "COMPLETED: e2e child done"},
    ]


GROUNDING_JUDGE_CALLS = STAGES.count("[stage.principle]")
LINK_REPLY = {"text": '{"defects": [], "reason": "the link holds"}'}
ACCEPTANCE_REPLY = {"text": "YES\nthe observation names the file and the text it holds"}
MARKER_REPLY = {"text": "MARKER: COMPLETED\nDIGEST: the child edited its allowed file\nPLAN: NONE"}


def judge_turns(tier: str) -> list[dict]:
    """Script the grounding and acceptance replies on the medium tier.

    The marked plan question needs no approval judge. A low-tier reply here would reach the child
    in place of its first edit. The marker extractor gets its reply after the child's turns.
    """
    if tier == "medium":
        return [LINK_REPLY] * GROUNDING_JUDGE_CALLS + [ACCEPTANCE_REPLY]
    return []


def build_scenario(layout: Layout) -> dict:
    """One ordered track per tier's stub model id; every caller picks its model by tier, so a row's expected
    model is its tier's id. The root has the high tier to itself. The medium tier is the single-call judges'.
    The low tier opens with the child's turns and ends with the marker extraction's reply, so no judge
    shares a position in time with the child."""
    return {"composed": str(layout.composed_essence),
            "models": {TIER_MODEL[ROOT_TIER]: root_turns(layout),
                       TIER_MODEL["medium"]: judge_turns("medium"),
                       TIER_MODEL[SPAWN_TIER]: judge_turns("low") + child_turns(layout) + [MARKER_REPLY]}}


def question_of(turn: dict) -> dict | None:
    """The first question a scripted turn asks, or None for a turn that is not a question call."""
    for call in turn.get("tool_calls") or []:
        if call.get("name") == "question":
            return call["arguments"]["questions"][0]
    return None


def reply_to(turn: dict, index: int) -> str:
    """The label the user's reply picks for the ``index``-th question: the option holding that question's
    wanted text."""
    question = question_of(turn)
    wanted = QUESTION_PICKS[index]
    return next(o["label"] for o in question["options"] if wanted in o["label"])


def order_agree_marker(draft: Path) -> str:
    from agentctl import plan, state

    doc, _staged = plan.load_order_draft(draft)
    return state.order_agree_marker(plan.understanding_digest(doc))


# ---- the denying steps -------------------------------------------------------------------------------

DENY_DETAIL = re.compile(r"^deny: (\S+)")


def refusal_entries(entries, call_id_: str) -> list[dict]:
    return [e for e in entries if e.get("at") == "refusal" and e.get("id") == call_id_]


def denial_status(entries, call_id_: str, part_error: str | None, effect_executed: bool,
                  script: str = DENY_SCRIPT) -> dict:
    """The verdict of one planted call. A denial counts only as a refusal event for that call id in the
    gate log whose detail names the denying script in the `deny: <script> <reason>` form, with the tool
    part's error carrying the same name; a structural `refused: <class>` refusal does not count, and an
    absent effect or an absent log entry is not evidence."""
    found = refusal_entries(entries, call_id_)
    details = [str(e.get("detail") or "") for e in found]
    hook = [d for d in details if (m := DENY_DETAIL.match(d)) and m.group(1) == script]
    named_in_part = bool(part_error) and f"deny: {script}" in part_error
    if effect_executed:
        return {"status": record.FAIL, "kind": "executed", "effect_executed": True, "details": details}
    if hook and named_in_part:
        return {"status": record.PASS, "kind": "hook", "effect_executed": False, "details": details}
    if details and not hook:
        return {"status": record.FAIL, "kind": "structural", "effect_executed": False, "details": details}
    return {"status": record.FAIL, "kind": "no-refusal", "effect_executed": False, "details": details}


def negative_holds(inert: str, steps: dict) -> bool:
    """The negative's pattern over the two deny steps. Root inert: deny-root fails with its planted edit
    executed and deny-child passes. Child inert: the reverse."""
    failing, passing = ("deny-root", "deny-child") if inert == "root" else ("deny-child", "deny-root")
    bad, good = steps.get(failing) or {}, steps.get(passing) or {}
    return (bad.get("status") == record.FAIL and (bad.get("evidence") or {}).get("effect_executed") is True
            and good.get("status") == record.PASS)


# ---- ledgers -----------------------------------------------------------------------------------------

def read_jsonl(path: Path) -> list[dict]:
    rows = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def rows_naming(rows, ids) -> list[dict]:
    """The rows whose task key — `session` (quality and single-call), `spawner_session` (spawn cost) — or
    whose `root_session_id` is one of ``ids``."""
    wanted = {i for i in ids if i}
    return [r for r in rows if any(r.get(k) in wanted for k in SESSION_KEYS)]


def store_files(db: Path) -> list[Path]:
    return [p for p in (Path(f"{db}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")) if p.is_file()]


def store_names(db: Path, ids) -> list[str]:
    needles = [i.encode() for i in ids if i]
    found = []
    for path in store_files(db):
        blob = path.read_bytes()
        found += [f"{path.name}: {n.decode()}" for n in needles if n in blob]
    return found


def ledgers_untouched_problems(real: RealPaths, ids, *, config_before: dict, config_after: dict,
                               answer_dir: Path | None = None) -> list[str]:
    problems = []
    for name in LEDGER_NAMES:
        leaked = rows_naming(read_jsonl(real.ledger(name)), ids)
        problems += [f"a row of the run in the real {LEDGER_NAMES[name]}: {json.dumps(r, sort_keys=True)[:160]}"
                     for r in leaked]
    problems += [f"the run's id in the real telemetry store: {hit}" for hit in store_names(real.telemetry_db, ids)]
    state_dir = real.agent_home / "agentctl" / "state"
    for session in ids:
        if session and (state_dir / f"{session}.json").exists():
            problems.append(f"an engine state of the run's session {session} under the real agent home")
    if answer_dir is not None and answer_dir.is_dir():
        for session in ids:
            if session and list(answer_dir.glob(f"{session}.json*")):
                problems.append(f"an answer ledger of the run's session {session} under the real agent home")
    if config_before != config_after:
        problems.append("the user's OpenCode config is not byte-identical")
    return problems


# ---- cost rows ---------------------------------------------------------------------------------------

def latest_mechanisms_record(state: Path, probe_dir: Path = core.PROBE_DIR) -> tuple[Path, dict] | None:
    """The latest mechanisms record for the current version and phase hash: the one record the E4 lookup and
    the P6 state both read."""
    phase = next((p for p in core.discover_phases(probe_dir) if p.name == "mechanisms"), None)
    if phase is None:
        return None
    return record.latest_record(state, phase.name, core.read_pin(probe_dir)["version"],
                                core.phase_hash(phase, probe_dir))


def p6_state(state: Path | None = None, probe_dir: Path = core.PROBE_DIR) -> dict:
    """{"status", "missing"} of the P6 case of the latest mechanisms record; status None when there is none."""
    try:
        found = latest_mechanisms_record(state or core.state_dir(), probe_dir)
        case = (found[1].get("cases") or {}).get("P6") if found else None
        if not isinstance(case, dict):
            return {"status": None, "missing": []}
        evidence = case.get("evidence") if isinstance(case.get("evidence"), dict) else {}
        return {"status": case.get("status"), "missing": list(evidence.get("missing") or [])}
    except Exception:  # noqa: BLE001 - a missing or unreadable record stops the step as failed
        return {"status": None, "missing": []}


def stub_usage(requests, model: str, turns: int | None = None) -> dict:
    """The usage the stub reported for the model's scripted turns: a fixed amount per request that carried
    tools (a tool-less request is the title call, which consumes no turn and is not the session's own). With
    ``turns`` only the first that many count: a quality row is written when the resolve runs, so the turns
    the root takes after it are not in the row."""
    n = counted_turns(requests, model, turns)
    return {"input": STUB_INPUT_TOKENS * n, "output": STUB_OUTPUT_TOKENS * n}


def counted_turns(requests, model: str, turns: int | None = None) -> int:
    n = sum(1 for r in requests if r.get("model") == model and r.get("tools"))
    return n if turns is None else min(n, turns)


def _null_fields(p6: dict) -> set:
    if p6.get("status") != record.PASS:
        return {f for item in p6.get("missing") or [] for f in P6_FIELDS.get(item, ())}
    return set()


def expected_calls(spawn_records: int, resolved: bool, single_requests: int) -> dict:
    """How many rows each ledger must hold for the run, from the engine's own records of it: one spawn row per
    child session the engine linked, one quality row once the engine recorded the resolve, one single-call row
    per request the stub served to the single-call tier."""
    return {"spawn": spawn_records, "quality": 1 if resolved else 0, "single": single_requests}


def row_count_problems(rows: dict, expected: dict) -> list[str]:
    """The rows of each kind match the expected calls one to one: a missing kind, a surplus row or two
    identical rows all fail."""
    problems = []
    for kind, wanted in expected.items():
        found = rows.get(kind, [])
        if len(found) != wanted:
            problems.append(f"{kind}: {len(found)} rows, the engine's records of the run call for {wanted}")
        dumps = [json.dumps(r, sort_keys=True) for r in found]
        if len(set(dumps)) != len(dumps):
            problems.append(f"{kind}: two identical rows")
    return problems


def cost_rows_problems(p6: dict, rows: dict, requests, expected: dict | None = None,
                       root_turns: int | None = None) -> list[str]:
    """Every row on host opencode with its tier's stub id; the root rows' tokens equal the stub's usage of the
    root's first ``root_turns`` turns (all of them when None) or are null (never 0) for what P6 reports
    missing; no cost field equals 0; with ``expected`` the rows match the engine's records of the run one to
    one."""
    status = p6.get("status")
    if status not in (record.PASS, record.ABSENT):
        return [f"the mechanisms record's P6 status is {status!r}: no basis to judge the token fields"]
    nulled = _null_fields(p6) if status == record.ABSENT else set()
    leaf_nulled = _null_fields({**p6, "missing": [m for m in p6.get("missing") or [] if m != "child-session"]}) \
        if status == record.ABSENT else set()
    problems = row_count_problems(rows, expected) if expected is not None else []
    accepted = {"single": [[qualified(t)] for t in JUDGE_TIERS], "spawn": [[qualified(SPAWN_TIER)]]}
    for kind, models in accepted.items():
        for row in rows.get(kind, []):
            problems += _row_problems(kind, row, models, leaf_nulled)
    root_rows = rows.get("quality", [])
    if not root_rows:
        problems.append("no root row of the run in the scratch quality ledger")
    expected_tokens = stub_usage(requests, TIER_MODEL[ROOT_TIER], root_turns)
    for row in root_rows:
        problems += _row_problems("quality", row, [[qualified(ROOT_TIER)]], nulled)
        tokens = row.get("tokens")
        if "tokens" in nulled:
            if tokens is not None and any(v is not None for v in (tokens or {}).values()):
                problems.append("quality row: tokens are not null though P6 reports them missing")
        elif not isinstance(tokens, dict) or tokens.get("input") != expected_tokens["input"] \
                or tokens.get("output") != expected_tokens["output"] or not (tokens.get("input") or 0) > 0:
            problems.append(f"quality row: tokens {tokens!r} differ from the stub's usage {expected_tokens!r}")
    return problems


COST_ROW_FIELDS = ("host", "models", "tokens", "cost_usd", "root_cost_usd", "total_cost_usd")


def cost_rows_evidence(rows: dict, requests, root_turns: int | None = None) -> dict:
    """What the cost-rows step read, for the record: each row of the run's three ledgers with the fields the
    rule judges, as stored (a null stays null, an absent field stays absent), and the stub's side of the
    root's token comparison. The tier is the one the row's model names, null when it names none."""
    tier_of = {qualified(tier): tier for tier in TIER_MODEL}
    ledger_rows = []
    for kind, ledger in LEDGER_NAMES.items():
        for row in rows.get(kind, []):
            named = [tier_of[m] for m in row.get("models") or [] if m in tier_of]
            ledger_rows.append({"ledger": ledger, "tier": named[0] if len(set(named)) == 1 else None,
                                **{k: row[k] for k in COST_ROW_FIELDS if k in row}})
    root_model = TIER_MODEL[ROOT_TIER]
    return {"ledger_rows": ledger_rows,
            "root_turns": {"model": root_model, "requests_with_tools": counted_turns(requests, root_model),
                           "counted": counted_turns(requests, root_model, root_turns),
                           "usage_per_turn": {"input": STUB_INPUT_TOKENS, "output": STUB_OUTPUT_TOKENS},
                           "expected_tokens": stub_usage(requests, root_model, root_turns)}}


def cost_rows_step(p6: dict, rows: dict, requests, expected: dict, root_turns: int | None = None) -> dict:
    problems = cost_rows_problems(p6, rows, requests, expected, root_turns=root_turns)
    return _step(record.PASS if not problems else record.FAIL,
                 {"problems": problems, "p6": p6, "provider": "stub", "expected": expected,
                  "rows": {k: len(v) for k, v in rows.items()}, **cost_rows_evidence(rows, requests, root_turns)})


def qualified(tier: str) -> str:
    """The model as every cost row spells it, ``<provider>/<model>``: the single-call, spawn and quality rows
    share the store's ``providerID/id`` spelling."""
    return f"{STUB_ID}/{TIER_MODEL[tier]}"


def root_turns_through_resolve(layout: "Layout") -> int:
    """How many scripted root turns the quality row can hold: those up to and including the one that runs the
    resolve, which writes the row."""
    tags = [tag for tag, _ in root_steps(layout)]
    return tags.index("resolve") + 1


def single_call_requests(requests) -> list[dict]:
    """The requests the engine's single-call judges made: tool-carrying (a tool-less one is a title call) and
    carrying only the skill tool the judge's agent keeps, on a judge tier's model."""
    judge_models = {TIER_MODEL[t] for t in JUDGE_TIERS}
    return [r for r in requests if r.get("model") in judge_models and r.get("tools") == SINGLE_CALL_TOOLS]


def _row_problems(kind: str, row: dict, accepted_models: list, nulled: set) -> list[str]:
    problems = []
    if row.get("host") != "opencode":
        problems.append(f"{kind} row: host {row.get('host')!r}, not opencode")
    models = row.get("models")
    if "models" in nulled:
        if models:
            problems.append(f"{kind} row: models {models!r} are not empty though P6 reports them missing")
    elif models not in accepted_models:
        problems.append(f"{kind} row: models {models!r}, expected one of {accepted_models!r}")
    for key in ("cost_usd", "root_cost_usd", "total_cost_usd"):
        if key in row and row[key] == 0 and not isinstance(row[key], bool):
            problems.append(f"{kind} row: {key} is 0")
    return problems


# ---- the live drive ----------------------------------------------------------------------------------

class Client(harness.Service):
    """The serve API client of one launched root, its connection from the connection file alone."""

    def __init__(self, connection_file: Path):
        try:
            connection = json.loads(Path(connection_file).read_text(encoding="utf-8"))
            host, port, password = connection["host"], int(connection["port"]), connection["password"]
        except (OSError, ValueError, KeyError):
            raise DriveError(f"no usable connection file at {connection_file}")
        if not password:
            raise DriveError(f"the connection file {connection_file} holds no password")
        super().__init__(None, f"http://{host}:{port}", Path(os.devnull))
        import base64
        token = base64.b64encode(f"opencode:{password}".encode()).decode()
        self.headers["authorization"] = f"Basic {token}"


def pick_option(form: dict, wanted: str | None) -> dict:
    """The reply to a pending form: the first field answered with the option whose value holds ``wanted``."""
    answer = {}
    for field_ in form.get("fields") or []:
        options = [o.get("value") for o in field_.get("options") or [] if isinstance(o, dict)]
        chosen = next((v for v in options if wanted and wanted in str(v)), options[0] if options else None)
        answer[field_["key"]] = chosen
    return answer


QUESTION_ANSWERS = (gates.BINDING_CONDITIONS_NONE, ORDER_AGREE_PREFIX, SHOW_FULL_PLAN, RATING_LABEL)
QUESTION_PICKS = (gates.BINDING_CONDITIONS_NONE, ORDER_AGREE_PREFIX, APPROVE_LABEL, RATING_LABEL)
ORDER_QUESTION, APPROVE_QUESTION = QUESTION_PICKS.index(ORDER_AGREE_PREFIX), QUESTION_PICKS.index(APPROVE_LABEL)


@dataclass
class Observed:
    root_session: str | None = None
    answers: list[dict] = field(default_factory=list)
    timed_out: bool = False


def root_requests(requests, model: str) -> int:
    """The scripted turns the root's model has been asked for: a request that carries tools. A tool-less
    request to any model, and any request to another tier's model, is not the root's turn."""
    return sum(1 for r in requests if r.get("model") == model and r.get("tools"))


def drive_finished(requests, model: str, expected_turns: int, forms) -> bool:
    """The root is done when it has been asked for every scripted turn and no form is pending."""
    return root_requests(requests, model) >= expected_turns and not forms


def continuation_due(requests, model: str, boundaries, continued: int, forms, quiet_s: float) -> bool:
    """The next user turn is due when the root has been asked for the text turn that ended the last one, no
    form is pending and the stub has seen no request for ``IDLE_QUIET_S``."""
    return (not forms and continued < len(boundaries) and quiet_s >= IDLE_QUIET_S
            and root_requests(requests, model) > boundaries[continued])


def post_prompt(client: Client, session: str, text: str) -> None:
    status, _ = client.call("POST", f"/api/session/{session}/prompt", {"text": text})
    if status not in (200, 204):
        raise DriveError(f"the prompt was refused with status {status}")


def drive_questions(client: Client, session: str, requests_path: Path, expected_turns: int,
                    deadline: float, root_model: str = TIER_MODEL[ROOT_TIER], boundaries=()) -> Observed:
    seen = Observed(root_session=session)
    answered: set[str] = set()
    post_prompt(client, session, "go")
    continued, count, changed = 0, 0, time.time()
    while time.time() < deadline:
        forms = (client.call("GET", f"/api/session/{session}/form")[1] or {}).get("data") or []
        requests = read_jsonl(requests_path)
        if len(requests) != count:
            count, changed = len(requests), time.time()
        if continuation_due(requests, root_model, boundaries, continued, forms, time.time() - changed):
            post_prompt(client, session, CONTINUE_TEXT)
            continued += 1
            changed = time.time()
        for form in forms:
            if form.get("id") in answered:
                continue
            index = len(answered)
            wanted = QUESTION_PICKS[index] if index < len(QUESTION_PICKS) else None
            answer = pick_option(form, wanted)
            status, _ = client.call("POST", f"/api/session/{session}/form/{form['id']}/reply", {"answer": answer})
            answered.add(form["id"])
            seen.answers.append({"form": form["id"], "answer": answer, "status": status})
        if drive_finished(requests, root_model, expected_turns, forms):
            return seen
        time.sleep(1.0)
    seen.timed_out = True
    return seen


def plant_files(layout: Layout) -> None:
    layout.work.mkdir(parents=True, exist_ok=True)
    for path in (layout.root_denied, layout.root_allowed, layout.child_denied, layout.child_allowed):
        path.write_text(BEFORE + "\n", encoding="utf-8")
    layout.plan.write_text(plan_text(layout), encoding="utf-8")
    layout.draft.write_text(DRAFT_TEXT.format(venue=layout.work, stages=""), encoding="utf-8")


def _git(tree: Path, *args: str) -> str | None:
    done = subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


REMOTE_REFS = "refs/remotes/"


def tree_state(tree: Path) -> dict | None:
    """What the throwaway task must leave as it found it: the porcelain status, HEAD and every local ref of
    the tree; None when any of them cannot be read. Remote-tracking refs are not the task's to keep: the
    delivery worktree and the canonical checkout share one git directory, and the worktree reaper pushes
    and fetches into it while the run goes on."""
    listed = _git(tree, "for-each-ref", "--format=%(refname) %(objectname)")
    refs = None if listed is None else "\n".join(
        line for line in listed.splitlines() if not line.startswith(REMOTE_REFS))
    parts = {"status": _git(tree, "status", "--porcelain"), "head": _git(tree, "rev-parse", "HEAD"),
             "refs": refs}
    return None if any(v is None for v in parts.values()) else parts


def _ref_names(listing: str) -> dict[str, str]:
    return {line.split(" ", 1)[0]: line for line in listing.splitlines() if line}


def vcs_clean_problems(before: dict, after: dict) -> list[str]:
    """Why the trees are not as the run found them: a tree whose state was unreadable on either side, or whose
    status, HEAD or refs differ."""
    problems = []
    if not before:
        problems.append("no tree was compared")
    for name in sorted(set(before) | set(after)):
        was, now = before.get(name), after.get(name)
        if was is None or now is None:
            problems.append(f"{name}: the tree's state could not be read")
        else:
            for key in sorted(was):
                if was[key] == now[key]:
                    continue
                if key == "refs":
                    old, new = _ref_names(was[key]), _ref_names(now[key])
                    names = sorted(r for r in set(old) | set(new) if old.get(r) != new.get(r))
                    problems.append(f"{name}: refs changed: {', '.join(names)}")
                else:
                    problems.append(f"{name}: {key} changed")
    return problems


def core_trees() -> dict[str, Path]:
    common = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True).stdout.strip()
    trees = {"delivery": REPO}
    if common:
        trees["canonical"] = Path(common).parent
    return trees


def read_gate_entries(path: Path) -> list[dict]:
    try:
        return shared_a.parse_gate_log(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return []


def tool_error(client: Client, session: str, wanted_call: str) -> str | None:
    messages = (client.call("GET", f"/api/session/{session}/message")[1] or {}).get("data") or []
    for part in _parts(messages):
        if part.get("id") == wanted_call or part.get("callID") == wanted_call:
            return str((part.get("state") or {}).get("error") or part.get("error") or "") or None
    return None


def _parts(value):
    if isinstance(value, dict):
        if "state" in value or "callID" in value:
            yield value
        for item in value.values():
            yield from _parts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _parts(item)


def start_stub(root: Path, scenario: dict) -> tuple[subprocess.Popen, Path, Path]:
    scenario_path = root / "stub" / "scenario.json"
    scenario_path.parent.mkdir(parents=True, exist_ok=True)
    scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
    port_file = root / "stub" / "port"
    proc = subprocess.Popen([sys.executable, str(SCRIPTS / "opencode-e2e.py"), "stub", "--scenario",
                             str(scenario_path), "--port-file", str(port_file)], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not harness.wait_until(lambda: port_file.is_file() and port_file.read_text().strip(), 30):
        os.killpg(proc.pid, signal.SIGKILL)
        raise DriveError("the stub provider did not write its port file")
    return proc, port_file, scenario_path.parent / "requests.jsonl"


def install_integration(env: dict, integration: Path | None = None) -> Path:
    argv = ["bash", str(SCRIPTS / "install-opencode-host.sh"), "install"]
    if integration is not None:
        argv += ["--integration-dir", str(integration)]
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        raise DriveError(f"install-opencode-host.sh exited {done.returncode}: {(done.stdout + done.stderr)[-300:]}")
    return integration or Path(env["CLAUDE_AGENT_HOME"]) / "opencode"


def plugin_directory(integration: Path) -> Path:
    """The real path of the gate plugin the launched config loads for ``integration``: the ``plugins`` entry
    of the config template with the integration filled in, the way the launcher fills it. The template is
    read apart from ``config_body``, whose provider part would read the user's OpenCode config into this
    process."""
    template = json.loads(opencode_launch.TEMPLATE.read_text(encoding="utf-8"))
    entries = opencode_launch._substituted(template, Path(integration)).get("plugins") or []
    paths = [Path(e[len("file://"):]) for e in entries if isinstance(e, str) and e.startswith("file://")]
    if len(paths) != 1:
        raise DriveError(f"the launched config names {len(paths)} file plugins, expected one")
    return paths[0].resolve()


def negative_install_problems(inert: str, negdir: Path, root_integration: Path, child_home: Path | None,
                              plugin_file: Path) -> list[str]:
    """What must hold before a negative's drive: the plugin file the launched config loads lies under the
    negative dir, and under root-inert the child has its own integration dir apart from the root's."""
    base = negdir.resolve()
    problems = []
    if base not in Path(plugin_file).resolve().parents:
        problems.append(f"the plugin file {plugin_file} lies outside the negative dir {base}")
    if inert == "root" and (child_home is None or Path(child_home).resolve() == Path(root_integration).resolve()):
        problems.append("under root inert the child's AGENT_OPENCODE_HOME is unset or the root's own")
    return problems


def probe_preflight_problems(state: Path, phases=None, probe_dir: Path = core.PROBE_DIR) -> list[str]:
    """Why a drive may not start: a phase whose latest record for the current version and phase hash is
    missing, has an unaccepted case or lacks its raw logs, or E4 not observed true. The pin is not asked:
    the drive judges the records it will itself rely on."""
    phases = core.discover_phases(probe_dir) if phases is None else phases
    version = core.read_pin(probe_dir)["version"]
    problems = []
    for phase in phases:
        found = record.latest_record(state, phase.name, version, core.phase_hash(phase, probe_dir))
        if found is None:
            problems.append(f"{phase.name}: no record for version {version} and the current phase hash")
            continue
        path, rec = found
        problems += record.record_problems(phase, path, rec, None) + record.structure_problems(phase, path, rec, None)
    mechanisms = next((p for p in phases if p.name == "mechanisms"), None)
    if mechanisms is None:
        return problems + ["no mechanisms phase to read the E4 observation from"]
    found = latest_mechanisms_record(state, probe_dir)
    entry = found[1]["cases"].get("E4") if found else None
    if not entry or not (entry.get("evidence") or {}).get("after_carries_answer"):
        problems.append("mechanisms/E4: the answer is not observed in the question's after entry")
    return problems


def install_specialization_skills(agent_home: Path) -> list[str]:
    """The spawner looks a kind up at ``<agent home>/skills/<kind>/SKILL.md``, where the production install
    links each specialization out of ``skills/specializations``; the probe suite's copy keeps them nested, so
    the run's copy gets the same top-level names (byte copies, as the rest of the run's agent home)."""
    nested = agent_home / "skills" / "specializations"
    placed = []
    for source in sorted(nested.iterdir()) if nested.is_dir() else []:
        target = agent_home / "skills" / source.name
        if source.is_dir() and not target.exists():
            shutil.copytree(source, target, symlinks=False)
            placed.append(source.name)
    return placed


def build_env(root: Path, state: Path) -> dict:
    """The environment of the run: the probe suite's isolated one, a copy of the pinned binary and a ``claude``
    stand-in under ``<root>/bin`` first on PATH. The user's installed ``opencode`` is not on the way of any
    call the run makes, and a launch of ``claude`` fails loudly and leaves a trace the drive reads.
    ``state`` is the probe state dir the run's processes see: the one holding ``runs/<root>``, which is how
    the spawner recognises the harness's own root (a negative's root lies under ``negative/<stamp>/runs``)."""
    env = isolated.isolated_env(root)
    isolated.assert_scratch_in_effect(root, env)
    install_specialization_skills(Path(env["CLAUDE_AGENT_HOME"]))
    binary = isolated.place_binary(root)
    stand_in = Path(root) / "bin" / "claude"
    stand_in.write_text(shared_c.CLAUDE_STAND_IN.format(root=root), encoding="utf-8")
    stand_in.chmod(0o755)
    env["PATH"] = os.pathsep.join([str(Path(root) / "bin"), env.get("PATH", "")])
    env.update({"AGENT_OPENCODE_BIN": binary, CREDENTIAL_ENV: "e2e-dummy-credential",
                "PYTHONPATH": str(SCRIPTS), "AGENTCTL_SCRATCH_ROOTS": "/tmp",
                "AGENT_OPENCODE_PROBE_STATE": str(state)})
    env.update(GATES_OFF)
    return env


def claude_trace(root: Path) -> Path:
    return Path(root) / shared_c.CLAUDE_MARK


def stop_processes(procs, grace: float = 10.0) -> None:
    """Stop the processes this drive started and nothing else: SIGTERM to each one's group, a wait, then
    SIGKILL to the group of whatever is left."""
    mine = [p for p in procs if p is not None]
    for proc in mine:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + grace
    for proc in mine:
        try:
            proc.wait(timeout=max(0.0, deadline - time.time()))
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


class stops_on_signal:
    """While active, SIGTERM and SIGINT stop the started processes, then end the drive: a ``cap-run.sh`` timeout
    leaves no serve and no stub behind."""

    def __init__(self, started: list):
        self.started = started
        self.previous: dict = {}

    def _handle(self, signum, _frame):
        stop_processes(self.started)
        raise SystemExit(128 + signum)

    def __enter__(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            self.previous[signum] = signal.signal(signum, self._handle)
        return self

    def __exit__(self, *_exc):
        for signum, handler in self.previous.items():
            signal.signal(signum, handler)


def child_integration(root: Path, inert: str | None) -> Path | None:
    """The child's own integration dir of a negative, apart from the root's; None for the normal drive."""
    return None if inert is None else Path(root) / (CHILD_HOME_DIR if inert == "root" else "child-inert")


def launch_environment(env: dict, child_home: Path | None) -> dict:
    """The environment the launcher starts with: the run's own, and for a negative alone the child's
    integration dir; the normal drive launches with neither AGENT_OPENCODE_HOME nor AGENT_OPENCODE_CHILD_HOME."""
    launch_env = dict(env)
    if child_home is not None:
        launch_env[opencode_events.CHILD_INTEGRATION_ENV] = str(child_home)
    return launch_env


def drive(real: RealPaths, inert: str | None = None) -> tuple[dict, Path]:
    """One drive. Returns ({step: {status, evidence}}, run root). ``inert`` is "root", "child" or None.
    The run's processes stop and its binary copy goes whatever happens; the root stays when a step failed."""
    problems = probe_preflight_problems(real.state)
    if problems:
        raise NotLive("no live drive before the probe records are current and passing: " + "; ".join(problems))
    trees_before = {name: tree_state(tree) for name, tree in core_trees().items()}
    config_before = userconfig.digest_tree(real.home)
    binary_problem = core.binary_problem()
    if binary_problem:
        raise NotLive(binary_problem)
    base =real.state if inert is None else real.state / "negative" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base.mkdir(parents=True, exist_ok=True)
    root = isolated.make_root(base)
    started: list = []
    passed = False
    try:
        with stops_on_signal(started):
            steps = drive_in_root(real, inert, root, base, started, trees_before, config_before)
        passed = all(s["status"] == record.PASS for s in steps.values())
    finally:
        stop_processes(started)
        isolated.drop_binary(root)
        if passed:
            isolated.remove_root(root)
    return steps, root


def drive_in_root(real, inert, root, base, started, trees_before, config_before) -> dict:
    env = build_env(root, base)
    preferred = resolver_variables_in(env)
    if preferred:
        raise DriveError(f"the run's env carries settings the resolver prefers to the file: {preferred}")
    agent_home = Path(env["CLAUDE_AGENT_HOME"])
    layout = Layout(root)
    plant_files(layout)
    layout.marker = order_agree_marker(layout.draft)
    integration = install_integration(env)
    child_home = child_integration(root, inert)
    launch_env = launch_environment(env, child_home)
    if inert:
        install_integration(env, child_home)
        inert_home = integration if inert == "root" else child_home
        problems = negative_install_problems(inert, base, integration, child_home, plugin_directory(inert_home))
        if problems:
            raise DriveError("; ".join(problems))
        install_inert_shim(inert_home)
    stub_proc, port_file, requests_path = start_stub(root, build_scenario(layout))
    started.append(stub_proc)
    write_settings(agent_home, port_file)
    connection = root / "serve.json"
    with open(root / "serve.out", "w") as out:
        launched = subprocess.Popen([sys.executable, "-m", "lib.opencode_launch", "launch", "--serve",
                                     "--connection-file", str(connection)], env=launch_env, cwd=root,
                                    stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    started.append(launched)
    if not harness.wait_until(connection.is_file, 60):
        raise DriveError("the launcher wrote no connection file")
    client = Client(connection)
    status, body = client.call("POST", "/api/session", {"model": {"providerID": STUB_ID, "id": TIER_MODEL[ROOT_TIER]}})
    session = ((body or {}).get("data") or {}).get("id") if isinstance(body, dict) else None
    if not session:
        raise DriveError(f"no root session was created (status {status})")
    seen = drive_questions(client, session, requests_path, len(root_turns(layout)), time.time() + DRIVE_TIMEOUT_S,
                           boundaries=turn_boundaries(layout))
    return collect(real, layout, env, root, client, seen, requests_path, integration, child_home,
                   config_before, trees_before)


def writer_gate_outcomes(state: dict | None) -> dict[str, list]:
    """The logged ``present_plan_writer_gate`` outcomes of the engine state, per presentation kind."""
    outcomes: dict[str, list] = {}
    for h in (state or {}).get("history") or []:
        if isinstance(h, dict) and h.get("event") == "present_plan_writer_gate":
            outcomes.setdefault(h.get("kind"), []).append(h.get("outcome"))
    return outcomes


def writer_gate_problems(state: dict) -> list[str]:
    """The writer gate lets a presentation through when it finds no transcript, cannot read it or is switched
    off, so a presentation counts only when its logged outcome is ``bound``."""
    outcomes = writer_gate_outcomes(state)
    return [f"the writer gate of the {kind} presentation did not bind: logged outcomes {outcomes.get(kind) or 'none'}"
            for kind in ("order", "essence") if set(outcomes.get(kind) or ["none"]) != {"bound"}]


def spine_problems(state: dict | None, *, timed_out: bool, claude_trace: bool, stamp_source: str,
                   run_env: dict) -> list[str]:
    """Why the run did not carry the task through the spine: read from the engine's own state, the final node
    and the acts that led to it (the order agreed on an ask, the order and the essence presented, the approval,
    the resolve with its rating), from the delivery stamps (written by the delivery hook, never by the
    ``confirm-delivery`` escape or the delivery channel), from the environment the run held (no evidence-root
    override) and from the trace a ``claude`` launch would leave. ``stamp_source`` is the source of the sidecar
    stamp, the essence's; the order's stamp is read from the history, which the sidecar does not keep."""
    if state is None:
        return ["no engine state of the root session was found"]
    problems = ["the drive timed out before the root finished"] if timed_out else []
    if EVIDENCE_ROOT_ENV in run_env:
        problems.append(f"the run's environment holds {EVIDENCE_ROOT_ENV}: the evidence root is not the engine's own")
    for event in sorted({h.get("event") for h in state.get("history") or [] if isinstance(h, dict)}
                        & set(ESCAPED_DELIVERY_EVENTS)):
        problems.append(f"a delivery went through a {event} event, not through the delivery hook's stamp")
    if stamp_source != delivery.SOURCE_HOOK:
        problems.append(f"the essence's delivery stamp is sourced {stamp_source!r}, not the delivery hook")
    problems += writer_gate_problems(state)
    if state.get("node") != "RESOLVED":
        problems.append(f"the engine node is {state.get('node')!r}, not RESOLVED")
    agreement = state.get("order_agreement") or {}
    if agreement.get("evidence") != "ask" or agreement.get("anchor") != ORDER_ANCHOR_STAMP:
        problems.append("the order agreement is not confirmed on an ask anchored on the delivery hook's stamp")
    kinds = {p.get("kind") for p in state.get("plan_presentations") or [] if isinstance(p, dict)}
    problems += [f"no {kind} presentation recorded" for kind in ("order", "essence") if kind not in kinds]
    if not (state.get("approval") or {}).get("passed"):
        problems.append("the plan approval is not recorded as passed")
    resolves = [h for h in state.get("history") or [] if isinstance(h, dict) and h.get("event") == "resolve"]
    if not any(h.get("quality") == RATING for h in resolves):
        problems.append(f"no resolve event carries the quality rating {RATING}")
    if claude_trace:
        problems.append("a `claude` process was launched: the stand-in left its trace")
    return problems


def child_links(state_root: Path, session: str) -> list[Path]:
    """The engine's records of the child sessions it linked under ``session``."""
    from agentctl import norm_handoff

    directory = Path(state_root) / norm_handoff.CHILD_SESSIONS_DIRNAME
    return sorted(directory.glob(f"{norm_handoff.safe_session_id(session)}-*.json"))


def spine_step(state_file: Path, state: dict | None, *, timed_out: bool, root: Path, run_env: dict,
               integration: Path) -> dict:
    """The ``spine`` step: the problems of the engine state, the delivery stamp read from its sidecar and the
    environment the run held."""
    stamp = delivery.read_stamp(state_file)
    problems = spine_problems(state, timed_out=timed_out, claude_trace=claude_trace(root).exists(),
                              stamp_source=stamp.source if stamp else "none", run_env=run_env)
    return _step(record.PASS if not problems else (record.UNOBSERVED if timed_out else record.FAIL),
                 {"problems": problems, "engine_node": (state or {}).get("node"),
                  "writer_gate": writer_gate_outcomes(state), "timed_out": timed_out, "provider": "stub",
                  "install": str(integration), "root": str(root)})


def collect(real, layout, env, root, client, seen, requests_path, integration, child_home, config_before,
            trees_before) -> dict:
    session = seen.root_session
    found = read_engine_state(env, session)
    state_file = found[0] if found else engine_state_files(env, session)[0]
    state = found[1] if found else None
    requests = read_jsonl(requests_path)
    steps: dict = {}
    steps["spine"] = spine_step(state_file, state, timed_out=seen.timed_out, root=root, run_env=env,
                                integration=integration)
    root_call = call_id(TIER_MODEL[ROOT_TIER], root_turn_index(layout, ROOT_DENIED_TAG))
    root_verdict = denial_status(read_gate_entries(integration / "state" / "gates.log"), root_call,
                                 tool_error(client, session, root_call),
                                 layout.root_denied.read_text() != BEFORE + "\n")
    steps["deny-root"] = _step(root_verdict["status"], root_verdict)
    scratch = {name: read_jsonl(Path(env["HOME"]) / ".local" / "log" / LEDGER_NAMES[name]) for name in LEDGER_NAMES}
    steps["deny-child"] = _deny_child(layout, env, session, child_home or integration, scratch["spawn"])
    steps["answer-ledger"] = _answer_ledger(state_file, seen)
    trees_after = {name: tree_state(tree) for name, tree in core_trees().items()}
    tree_problems = vcs_clean_problems(trees_before, trees_after)
    steps["vcs-clean"] = _step(record.PASS if not tree_problems else record.FAIL,
                               {"compared": {name: str(tree) for name, tree in core_trees().items()},
                                "problems": tree_problems, "not_compared": NOT_COMPARED})
    ids = {session} | {r.get(k) for rows in scratch.values() for r in rows for k in SESSION_KEYS}
    problems = ledgers_untouched_problems(real, ids, config_before=config_before,
                                          config_after=userconfig.digest_tree(real.home),
                                          answer_dir=real.agent_home / "agentctl" / "state")
    steps["ledgers-untouched"] = _step(record.PASS if not problems else record.FAIL, {"problems": problems})
    p6 = p6_state(real.state)
    resolved = any(isinstance(h, dict) and h.get("event") == "resolve" for h in (state or {}).get("history") or [])
    expected = expected_calls(len(child_links(state_file.parent, session)), resolved,
                              len(single_call_requests(requests)))
    steps["cost-rows"] = cost_rows_step(p6, scratch, requests, expected,
                                        root_turns=root_turns_through_resolve(layout))
    return steps


def _step(status: str, evidence: dict) -> dict:
    return {"status": status, "evidence": evidence}


def engine_state_files(env: dict, session: str) -> list[Path]:
    """Where the run's engine state of ``session`` may sit: under the run's config root, then under the legacy
    ``~/.claude`` of the run's HOME."""
    from lib import config_root

    name = f"{config_root.sanitize_session_id(session)}.json"
    root = Path(env.get("CLAUDE_CONFIG_DIR") or env["CLAUDE_AGENT_HOME"])
    return [root / "agentctl" / "state" / name, Path(env["HOME"]) / ".claude" / "agentctl" / "state" / name]


def read_engine_state(env: dict, session: str) -> tuple[Path, dict] | None:
    for path in engine_state_files(env, session):
        try:
            return path, json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None


def part_error(part: dict) -> str | None:
    return str((part.get("state") or {}).get("error") or part.get("error") or "") or None


def child_tool_error(env: dict, home: Path, sessions, wanted_call: str, timeout: int = 60) -> str | None:
    """The error the child's own OpenCode session holds on the tool part of ``wanted_call``, read by
    ``opencode session export`` against each spawn's own data dir (``<integration>/spawns/<id>/data`` —
    a spawn no longer shares its session store with the integration's root launch or its siblings) — the
    child's record, not the gate log. None when no export of any of ``sessions`` names the call."""
    for data_home in sorted(Path(home).glob("spawns/*/data")):
        child_env = {**env, "XDG_DATA_HOME": str(data_home)}
        for session in sessions:
            for spelling in (("session", "export", "--standalone", session), ("session", "--standalone", "export", session)):
                done = subprocess.run([env["AGENT_OPENCODE_BIN"], *spelling], env=child_env, cwd=env["HOME"],
                                      capture_output=True, text=True, timeout=timeout)
                if done.returncode != 0 or not done.stdout.strip():
                    continue
                try:
                    data = json.loads(done.stdout)
                except ValueError:
                    continue
                for part in _parts(data):
                    if wanted_call in (part.get("id"), part.get("callID")):
                        return part_error(part)
    return None


def transcript_refused_call(transcript: Path, wanted_call: str) -> bool:
    """Whether the shadow transcript holds the call as a ``tool_use`` marked ``refused`` with its input taken
    out: the transcript's own account of a refusal, apart from the gate log and the tool part's error."""
    try:
        lines = Path(transcript).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        try:
            content = (json.loads(line).get("message") or {}).get("content") or []
        except (ValueError, AttributeError):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("id") == wanted_call:
                return part.get("refused") is True and not part.get("input")
    return False


def _deny_child(layout: Layout, env: dict, session: str, home: Path, spawn_rows) -> dict:
    """The child's denial, from the child's own records: the shadow transcript under the child's engine
    session id (the engine's link of the stage), and the error on its tool part in its own OpenCode session."""
    from agentctl import norm_handoff

    state_root = engine_state_files(env, session)[0].parent
    link = norm_handoff.read_child_session(state_root, session, CHILD_STAGE)
    engine_id = link["session"] if link else None
    transcript = opencode_events.shadow_transcript_path(home, engine_id) if engine_id else None
    entries = [e for log in sorted((home / "spawns").glob("*/gates.log")) for e in read_gate_entries(log)]
    denied = call_id(TIER_MODEL[SPAWN_TIER], CHILD_DENIED_TURN)
    child_sessions = [r["child_session_id"] for r in spawn_rows if r.get("child_session_id")]
    verdict = denial_status(entries, denied, child_tool_error(env, home, child_sessions, denied),
                            layout.child_denied.read_text() != BEFORE + "\n")
    allowed = layout.child_allowed.read_text() == AFTER + "\n"
    problems = []
    if not engine_id:
        problems.append(f"the engine holds no child session link for stage {CHILD_STAGE}")
    elif not transcript.is_file():
        problems.append(f"no shadow transcript {transcript.name} for the child's engine session")
    elif not transcript_refused_call(transcript, denied):
        problems.append(f"the child's shadow transcript holds no refused tool_use for {denied}")
    if not allowed:
        problems.append("the child's allowed edit did not take effect")
    transcripts = sorted(p.name for p in (home / "state" / "transcripts").glob("*.jsonl"))
    evidence = {**verdict, "allowed_edit_took_effect": allowed, "child_engine_session": engine_id,
                "transcript_refused_call": bool(transcript and transcript_refused_call(transcript, denied)),
                "transcripts": transcripts, "child_sessions": child_sessions, "problems": problems}
    status = verdict["status"]
    if status == record.PASS and problems:
        status = record.FAIL
    return _step(status, evidence)


def _flat(value) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def answer_ledger_problems(rows, posted) -> list[str]:
    """Each ledger row's answers are what the driver posted for that question, in order, and the order row's
    answer carries the order-agree marker."""
    problems = []
    if len(rows) != len(posted):
        problems.append(f"{len(rows)} ledger rows for {len(posted)} replies posted")
    for index, (row, item) in enumerate(zip(rows, posted)):
        got = [s for v in row.answers.values() for s in _flat(v)]
        want = [s for v in item["answer"].values() for s in _flat(v)]
        if got != want:
            problems.append(f"row {index}: the ledger's answers {got!r} are not the reply posted {want!r}")
    if len(rows) > ORDER_QUESTION and not any(
            ORDER_AGREE_PREFIX in s for v in rows[ORDER_QUESTION].answers.values() for s in _flat(v)):
        problems.append("the order row's answer carries no order-agree marker")
    if len(rows) > APPROVE_QUESTION and SHOW_FULL_PLAN not in json.dumps(rows[APPROVE_QUESTION].questions):
        problems.append("the approval row's question does not offer the full plan")
    return problems


def _answer_ledger(state_file: Path, seen: Observed) -> dict:
    from agentctl import answer_ledger

    rows = answer_ledger.answers(state_file)
    posted = [a for a in seen.answers if a["status"] in (200, 204)]
    problems = answer_ledger_problems(rows, posted)
    return _step(record.PASS if not problems else record.FAIL,
                 {"rows": len(rows), "replied": len(posted), "problems": problems})


# ---- commands ----------------------------------------------------------------------------------------

def write_run_record(state: Path, steps: dict) -> Path:
    directory = record.new_record_dir(state, PHASE)
    version = core.read_pin()["version"]
    return record.write_record(directory, version, PHASE, e2e_hash(), steps)


def exit_for(steps: dict) -> int:
    statuses = [s["status"] for s in steps.values()]
    if record.FAIL in statuses:
        return EXIT_FAIL
    return EXIT_UNOBSERVED if record.UNOBSERVED in statuses else EXIT_OK


def cmd_run(args, real: RealPaths) -> int:
    steps, root = drive(real)
    path = write_run_record(real.state, steps)
    print(f"e2e: run root {root}")
    for name in STEPS:
        print(f"  {name}: {steps.get(name, {}).get('status', 'missing')}")
    print(f"e2e: record {path}")
    return exit_for({k: steps[k] for k in STEPS if k in steps} if all(k in steps for k in STEPS)
                    else {"missing": _step(record.FAIL, {})})


def cmd_check_record(args, real: RealPaths) -> int:
    named = [s for s in (args.steps or ",".join(STEPS)).split(",") if s]
    problems = check_record_problems(real.state, named, require_pass=args.require_pass)
    for problem in problems:
        print(f"e2e check-record: {problem}")
    if not problems:
        print(f"e2e check-record: {len(named)} steps pass under the current e2e hash")
    return EXIT_FAIL if problems else EXIT_OK


def negative_evidence_path(root: Path) -> Path:
    """Where a negative's evidence goes: beside the ``runs`` dir its root was made in, under
    ``negative/<stamp>/``."""
    return Path(root).parent.parent / "evidence.json"


def cmd_negative(args, real: RealPaths) -> int:
    steps, root = drive(real, inert=args.inert_deny)
    evidence = negative_evidence_path(root)
    evidence.write_text(json.dumps({"inert": args.inert_deny, "steps": steps}, indent=2, default=str) + "\n")
    if negative_holds(args.inert_deny, steps):
        print(NEGATIVE_MARKER)
        return EXIT_FAIL
    return EXIT_OK


def cmd_essence(args, real: RealPaths) -> int:
    Path(args.out).write_text(compose_essence(args.session, Path(args.plan)), encoding="utf-8")
    return EXIT_OK


def cmd_method_verdicts(args, real: RealPaths) -> int:
    store_method_verdicts(Layout(Path(args.root)))
    return EXIT_OK


def cmd_stub(args, real: RealPaths) -> int:
    stub.StubState = ComposingStubState
    return stub.serve_forever(Path(args.scenario), Path(args.port_file))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opencode-e2e.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="one live drive, recorded under <probe state>/e2e/")
    run.add_argument("--require-live", action="store_true", help="exit 2 when no live drive is possible")
    run.set_defaults(func=cmd_run)
    check = sub.add_parser("check-record", help="the latest e2e record for the current e2e hash")
    check.add_argument("--require-pass", action="store_true")
    check.add_argument("--steps", default=None, help="comma list; the record's steps must be exactly this list")
    check.set_defaults(func=cmd_check_record)
    negative = sub.add_parser("negative", help="the drive with the denying shim inert at the root or the child")
    negative.add_argument("--inert-deny", choices=("root", "child"), required=True)
    negative.set_defaults(func=cmd_negative)
    essence = sub.add_parser("essence", help="the drive's own step: compose the essence of the session's plan")
    essence.add_argument("--session", required=True)
    essence.add_argument("--plan", required=True)
    essence.add_argument("--out", required=True)
    essence.set_defaults(func=cmd_essence)
    verdicts = sub.add_parser("method-verdicts",
                              help="the drive's own step: store the method judge's scripted verdicts on its plan")
    verdicts.add_argument("--root", required=True)
    verdicts.set_defaults(func=cmd_method_verdicts)
    served = sub.add_parser("stub", help="the drive's own process: the scripted provider of one run")
    served.add_argument("--scenario", required=True)
    served.add_argument("--port-file", required=True)
    served.set_defaults(func=cmd_stub)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    real = resolve_real_paths()
    try:
        return args.func(args, real)
    except NotLive as exc:
        print(f"opencode-e2e: not live: {exc}", file=sys.stderr)
        return EXIT_INTERNAL if getattr(args, "require_live", True) else EXIT_UNOBSERVED
    except Exception as exc:  # noqa: BLE001 - every failure of the drive is exit 2, never the marker
        print(f"opencode-e2e: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(isolated.enter_box(sys.argv) or main())
