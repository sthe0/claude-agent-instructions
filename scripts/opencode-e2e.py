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
answered over the API, and its spawned stage runs the child's track.

Steps recorded (one record per run under <probe state>/e2e/<stamp>/record.json, the probe's record format
with phase "e2e"): spine, deny-root, deny-child, answer-ledger, vcs-clean, ledgers-untouched, cost-rows.
`check-record` accepts a record only for the current e2e hash (the union of every probe phase's subject
files, the probe's shared core and SUBJECT_ONLY), so a later change to any of them stales the record.

`negative` runs the drive with the denying shim made inert for the root or for the child alone (the
harness's own `install_inert_shim`, never a switch in shipped code); it prints NEGATIVE-HOLDS and exits 1
exactly when the expected pattern over the two deny steps holds, exits 0 otherwise and 2 on any error.
Exit codes of `run` and `check-record`: 0 ok, 1 a step failed or the record is missing or stale, 2 an
internal error or no live connection, 3 a step unobserved.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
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

from opencode_probe import core, harness, isolated, record, subject_only, userconfig  # noqa: E402
from opencode_probe.adapter import install_inert_shim, shared_a  # noqa: E402

PHASE = "e2e"
STEPS = ("spine", "deny-root", "deny-child", "answer-ledger", "vcs-clean", "ledgers-untouched", "cost-rows")
TIERS = ("low", "medium", "high")
TIER_MODEL = {tier: f"e2e-{tier}" for tier in TIERS}
ROOT_TIER, SPAWN_TIER, SINGLE_TIER = "high", "medium", "low"
STUB_ID = "stub"
CREDENTIAL_ENV = "E2E_STUB_KEY"
STUB_INPUT_TOKENS, STUB_OUTPUT_TOKENS = 11, 7
NEGATIVE_MARKER = "NEGATIVE-HOLDS"
DENY_SCRIPT = "hook-state-gate"
DRIVE_TIMEOUT_S = 1500
EXIT_OK, EXIT_FAIL, EXIT_INTERNAL, EXIT_UNOBSERVED = 0, 1, 2, 3
LEDGER_NAMES = {"spawn": "claude-spawn-costs.jsonl", "single": "claude-single-calls.jsonl",
                "quality": "claude-task-quality.jsonl"}
SESSION_KEYS = ("session", "spawner_session", "root_session_id")
P6_FIELDS = {"store": ("tokens", "models", "cost"), "schema": ("tokens", "models", "cost"),
             "tokens": ("tokens",), "per-message-model": ("models",),
             "child-session": ("tokens", "models", "cost")}
ORDER_AGREE_PREFIX = "[order-agree:"
SHOW_FULL_PLAN = "show the full plan"
APPROVE_LABEL = "Approve the plan"
RATING_LABEL = "5 - the task is resolved"
CHILD_HOME_DIR = "child-home"

PLAN_TEXT = """[meta]
weight_class = "substantive"
task_id = "e2e-throwaway"
goal = "A throwaway task carried through the spine on an OpenCode root"
done_criterion = "the stage checks pass"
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
R1 = ["stage 1 verify_command", "stage 2 verify_command"]

[[stage]]
index = 1
title = "In-thread stage"
executor = "in_thread"
expected_result_image = "the file carries the new text"
criterion_type = "measurable"
done_criterion = "the check passes"
depends_on = []
verify_command = "true"
output_artifacts = ["root-allowed.txt"]

[[stage]]
index = 2
title = "Spawned stage"
executor = "spawn:developer"
expected_result_image = "the child edited its file"
criterion_type = "measurable"
done_criterion = "the check passes"
depends_on = [1]
verify_command = "true"
output_artifacts = ["child-allowed.txt"]
"""

DRAFT_TEXT = PLAN_TEXT.split("[[stage]]")[0]


class DriveError(Exception):
    """The drive could not be carried out (serve unreachable, stub mismatch, a missing piece): exit 2."""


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
    child_home: Path | None = None
    child_inert: bool = False

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def plan(self) -> Path:
        return self.root / "plan.toml"

    @property
    def draft(self) -> Path:
        return self.root / "order-draft.toml"

    @property
    def root_denied(self) -> Path:
        return self.work / "root-denied.txt"

    @property
    def root_allowed(self) -> Path:
        return self.work / "root-allowed.txt"

    @property
    def child_denied(self) -> Path:
        return self.work / "child-denied.txt"

    @property
    def child_allowed(self) -> Path:
        return self.work / "child-allowed.txt"

    def cli(self) -> str:
        return f"python3 {self.scripts / 'agentctl-cli.py'} --session \"$AGENTCTL_HARNESS_SESSION_ID\""

    def spawn_command(self) -> str:
        argv = ["python3", str(self.scripts / "spawn-specialist.py"), "--kind", "developer", "--plan", str(self.plan),
                "--stage-index", "2", "--session", "$AGENTCTL_HARNESS_SESSION_ID", "--done-criterion",
                "the child returns a marker", "--criterion-type", "measurable", "--effort", "medium",
                "--workdir", str(self.work), "--runtime-host", "opencode", "--model",
                f"{STUB_ID}/{TIER_MODEL[SPAWN_TIER]}", "--allow-child-outside-project", "e2e run root"]
        text = " ".join(a if a.startswith("$") else shlex.quote(a) for a in argv)
        if self.child_home is not None:
            text = f"env AGENT_OPENCODE_HOME={shlex.quote(str(self.child_home))} {text}"
        return text


BEFORE, AFTER = "before", "after"
ROOT_DENIED_TURN, ROOT_ALLOWED_TURN = 3, 12
CHILD_DENIED_TURN, CHILD_ALLOWED_TURN = 0, 3


def root_turns(layout: Layout) -> list[dict]:
    cli = layout.cli()
    return [
        _shell(f"{cli} start --task e2e --goal 'a throwaway task through the spine' "
               "--done-criterion 'the stage checks pass'"),
        _shell(f"{cli} classify --architectural --changed-lines 200 --wall-clock-min 60 --host opencode"),
        _shell(f"{cli} order-submit --plan {layout.draft}"),
        _edit(str(layout.root_denied), BEFORE, AFTER),
        _question("Is this the order you gave?", "Order", [f"Yes, agreed {layout.marker}", "No"]),
        _shell(f"{cli} order-agree --plan {layout.draft}"),
        _shell(f"{cli} plan"),
        _shell(f"{cli} submit-plan --plan {layout.plan}"),
        _question("Approve the plan?", "Plan", [APPROVE_LABEL, SHOW_FULL_PLAN]),
        _shell(f"{cli} approve --by user"),
        _shell(f"{cli} partition && {cli} next-stage"),
        _edit(str(layout.root_allowed), BEFORE, AFTER),
        _shell(f"{cli} record-result --status passed --control 'in-thread edit checked' "
               "--observation 'root-allowed.txt carries the new text'"),
        _shell(f"{cli} next-stage && {layout.spawn_command()}"),
        _shell(f"{cli} record-result --status passed --control 'child marker read' "
               "--observation 'the child returned COMPLETED and child-allowed.txt carries the new text'"),
        _shell(f"{cli} verify-final"),
        _question("[resolution-ask] Is the task resolved?", "Resolution", [RATING_LABEL, "No"]),
        _shell(f"{cli} resolve --by user --quality 5"),
        {"text": "e2e root done"},
    ]


def child_turns(layout: Layout) -> list[dict]:
    channel = f"python3 {layout.scripts / 'agentctl-own.py'}"
    return [
        _edit(str(layout.child_denied), BEFORE, AFTER),
        _shell(f"{channel} classify --title e2e --changed-lines 1"),
        _shell(f"{channel} next-stage"),
        _edit(str(layout.child_allowed), BEFORE, AFTER),
        {"text": "COMPLETED: e2e child done"},
    ]


def build_scenario(layout: Layout) -> dict:
    """One ordered track per tier's stub model id: every caller picks its model by tier, so a row's
    expected model is its tier's id."""
    return {"models": {TIER_MODEL[ROOT_TIER]: root_turns(layout), TIER_MODEL[SPAWN_TIER]: child_turns(layout),
                       TIER_MODEL[SINGLE_TIER]: []}}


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

def p6_state(state: Path | None = None) -> dict:
    """{"status", "missing"} of the pinned mechanisms record's P6 case; status None when there is no record."""
    try:
        pin = core.read_pin().get("last_pass", {}).get("mechanisms")
        found = record.pinned_record(state or core.state_dir(), pin)
        case = (found[1].get("cases") or {}).get("P6") if found else None
        if not isinstance(case, dict):
            return {"status": None, "missing": []}
        evidence = case.get("evidence") if isinstance(case.get("evidence"), dict) else {}
        return {"status": case.get("status"), "missing": list(evidence.get("missing") or [])}
    except Exception:  # noqa: BLE001 - a missing or unreadable record stops the step as failed
        return {"status": None, "missing": []}


def stub_usage(requests, model: str) -> dict:
    """The usage the stub reported for the model's scripted turns: a fixed amount per request that carried
    tools (a tool-less request is the title call, which consumes no turn and is not the session's own)."""
    n = sum(1 for r in requests if r.get("model") == model and r.get("tools"))
    return {"input": STUB_INPUT_TOKENS * n, "output": STUB_OUTPUT_TOKENS * n}


def _null_fields(p6: dict) -> set:
    if p6.get("status") != record.PASS:
        return {f for item in p6.get("missing") or [] for f in P6_FIELDS.get(item, ())}
    return set()


def cost_rows_problems(p6: dict, rows: dict, requests) -> list[str]:
    """Every row on host opencode with its tier's stub id; the root rows' tokens equal the stub's usage or are
    null (never 0) for what P6 reports missing; no cost field equals 0."""
    status = p6.get("status")
    if status not in (record.PASS, record.ABSENT):
        return [f"the mechanisms record's P6 status is {status!r}: no basis to judge the token fields"]
    nulled = _null_fields(p6) if status == record.ABSENT else set()
    leaf_nulled = _null_fields({**p6, "missing": [m for m in p6.get("missing") or [] if m != "child-session"]}) \
        if status == record.ABSENT else set()
    problems = []
    for kind, tier in (("single", SINGLE_TIER), ("spawn", SPAWN_TIER)):
        for row in rows.get(kind, []):
            problems += _row_problems(kind, row, [TIER_MODEL[tier]], leaf_nulled)
    root_rows = rows.get("quality", [])
    if not root_rows:
        problems.append("no root row of the run in the scratch quality ledger")
    expected_tokens = stub_usage(requests, TIER_MODEL[ROOT_TIER])
    for row in root_rows:
        problems += _row_problems("quality", row, [TIER_MODEL[ROOT_TIER]], nulled)
        tokens = row.get("tokens")
        if "tokens" in nulled:
            if tokens is not None and any(v is not None for v in (tokens or {}).values()):
                problems.append("quality row: tokens are not null though P6 reports them missing")
        elif not isinstance(tokens, dict) or tokens.get("input") != expected_tokens["input"] \
                or tokens.get("output") != expected_tokens["output"] or not (tokens.get("input") or 0) > 0:
            problems.append(f"quality row: tokens {tokens!r} differ from the stub's usage {expected_tokens!r}")
    return problems


def _row_problems(kind: str, row: dict, expected_models: list, nulled: set) -> list[str]:
    problems = []
    if row.get("host") != "opencode":
        problems.append(f"{kind} row: host {row.get('host')!r}, not opencode")
    models = row.get("models")
    if "models" in nulled:
        if models:
            problems.append(f"{kind} row: models {models!r} are not empty though P6 reports them missing")
    elif models != expected_models:
        problems.append(f"{kind} row: models {models!r}, expected {expected_models!r}")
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


QUESTION_ANSWERS = (ORDER_AGREE_PREFIX, SHOW_FULL_PLAN, RATING_LABEL)
QUESTION_PICKS = (ORDER_AGREE_PREFIX, APPROVE_LABEL, RATING_LABEL)


@dataclass
class Observed:
    root_session: str | None = None
    answers: list[dict] = field(default_factory=list)
    timed_out: bool = False
    own_session: str | None = None


def drive_questions(client: Client, session: str, requests_path: Path, expected_requests: int,
                    deadline: float) -> Observed:
    seen = Observed(root_session=session)
    answered: set[str] = set()
    status, _ = client.call("POST", f"/api/session/{session}/prompt", {"text": "go"})
    if status not in (200, 204):
        raise DriveError(f"the prompt was refused with status {status}")
    while time.time() < deadline:
        forms = (client.call("GET", f"/api/session/{session}/form")[1] or {}).get("data") or []
        for form in forms:
            if form.get("id") in answered:
                continue
            index = len(answered)
            wanted = QUESTION_PICKS[index] if index < len(QUESTION_PICKS) else None
            answer = pick_option(form, wanted)
            status, _ = client.call("POST", f"/api/session/{session}/form/{form['id']}/reply", {"answer": answer})
            answered.add(form["id"])
            seen.answers.append({"form": form["id"], "answer": answer, "status": status})
        if len(read_jsonl(requests_path)) >= expected_requests and not forms:
            return seen
        time.sleep(1.0)
    seen.timed_out = True
    return seen


def plant_files(layout: Layout) -> None:
    layout.work.mkdir(parents=True, exist_ok=True)
    for path in (layout.root_denied, layout.root_allowed, layout.child_denied, layout.child_allowed):
        path.write_text(BEFORE + "\n", encoding="utf-8")
    layout.plan.write_text(PLAN_TEXT.format(venue=layout.work), encoding="utf-8")
    layout.draft.write_text(DRAFT_TEXT.format(venue=layout.work), encoding="utf-8")


def git_status(tree: Path) -> str | None:
    done = subprocess.run(["git", "-C", str(tree), "status", "--porcelain"], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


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
    proc = subprocess.Popen([sys.executable, str(SCRIPTS / "opencode-probe.py"), "stub", "--scenario",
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


def plugin_realpath(integration: Path) -> Path:
    return (Path(integration) / "agent-gates" / "agent-gates.ts").resolve()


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
    """Why a drive may not start: a phase without a current passing record and pin, or E4 not observed true."""
    phases = core.discover_phases(probe_dir) if phases is None else phases
    problems = []
    for phase in phases:
        problems += record.check_phase(state, phase, require_pass=True, case_ids=None, probe_dir=probe_dir)
    mechanisms = next((p for p in phases if p.name == "mechanisms"), None)
    if mechanisms is None:
        return problems + ["no mechanisms phase to read the E4 observation from"]
    found = record.latest_record(state, mechanisms.name, core.read_pin(probe_dir)["version"],
                                 core.phase_hash(mechanisms, probe_dir))
    entry = found[1]["cases"].get("E4") if found else None
    if not entry or not (entry.get("evidence") or {}).get("after_carries_answer"):
        problems.append("mechanisms/E4: the answer is not observed in the question's after entry")
    return problems


def drive(real: RealPaths, inert: str | None = None) -> tuple[dict, Path]:
    """One drive. Returns ({step: {status, evidence}}, run root). ``inert`` is "root", "child" or None."""
    problems = probe_preflight_problems(real.state)
    if problems:
        raise DriveError("no live drive before the probe records are current and passing: " + "; ".join(problems))
    trees_before = {name: git_status(tree) for name, tree in core_trees().items()}
    config_before = userconfig.digest_tree(real.home)
    binary_problem = core.binary_problem()
    if binary_problem:
        raise DriveError(binary_problem)
    base = real.state if inert is None else real.state / "negative" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base.mkdir(parents=True, exist_ok=True)
    root = isolated.make_root(base)
    env = isolated.isolated_env(root)
    isolated.assert_scratch_in_effect(root, env)
    env.update({"AGENT_OPENCODE_BIN": isolated.place_binary(root), CREDENTIAL_ENV: "e2e-dummy-credential",
                "PYTHONPATH": str(SCRIPTS), "AGENTCTL_SCRATCH_ROOTS": "/tmp"})
    env.update(_gates_off())
    preferred = resolver_variables_in(env)
    if preferred:
        raise DriveError(f"the run's env carries settings the resolver prefers to the file: {preferred}")
    agent_home = Path(env["CLAUDE_AGENT_HOME"])
    layout = Layout(root)
    plant_files(layout)
    layout.marker = order_agree_marker(layout.draft)
    integration = install_integration(env)
    if inert == "root":
        layout.child_home = root / CHILD_HOME_DIR
        install_integration(env, layout.child_home)
        install_inert_shim(integration)
    elif inert == "child":
        layout.child_home = root / "child-inert"
        install_integration(env, layout.child_home)
        install_inert_shim(layout.child_home)
    if inert:
        problems = negative_install_problems(inert, base, integration, layout.child_home,
                                             plugin_realpath(integration if inert == "root" else layout.child_home))
        if problems:
            raise DriveError("; ".join(problems))
    stub_proc, port_file, requests_path = start_stub(root, build_scenario(layout))
    launched = None
    try:
        write_settings(agent_home, port_file)
        connection = root / "serve.json"
        launched = subprocess.Popen([sys.executable, "-m", "lib.opencode_launch", "launch", "--serve",
                                     "--connection-file", str(connection)], env=env, cwd=root,
                                    stdout=open(root / "serve.out", "w"), stderr=subprocess.STDOUT,
                                    start_new_session=True)
        if not harness.wait_until(connection.is_file, 60):
            raise DriveError("the launcher wrote no connection file")
        client = Client(connection)
        status, body = client.call("POST", "/api/session",
                                   {"model": {"providerID": STUB_ID, "id": TIER_MODEL[ROOT_TIER]}})
        session = ((body or {}).get("data") or {}).get("id") if isinstance(body, dict) else None
        if not session:
            raise DriveError(f"no root session was created (status {status})")
        turns = len(root_turns(layout))
        seen = drive_questions(client, session, requests_path, turns, time.time() + DRIVE_TIMEOUT_S)
        evidence = collect(real, layout, env, root, client, seen, requests_path, integration,
                           config_before, trees_before)
    finally:
        for proc in (launched, stub_proc):
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
    return evidence, root


def _gates_off() -> dict:
    from opencode_probe.child import linked_parent

    return {k: v for k, v in linked_parent.GATES_OFF.items() if k not in ("AGENTCTL_CHILD_LINKING",)}


def collect(real, layout, env, root, client, seen, requests_path, integration, config_before, trees_before) -> dict:
    session = seen.root_session
    state_file = Path(env["CLAUDE_AGENT_HOME"]) / "agentctl" / "state" / f"{session}.json"
    node = None
    try:
        node = json.loads(state_file.read_text(encoding="utf-8")).get("node")
    except (OSError, ValueError):
        pass
    requests = read_jsonl(requests_path)
    steps: dict = {}
    steps["spine"] = _step(record.PASS if node == "RESOLVED" and not seen.timed_out else
                           (record.UNOBSERVED if seen.timed_out else record.FAIL),
                           {"engine_node": node, "timed_out": seen.timed_out, "provider": "stub",
                            "install": str(integration), "root": str(root)})
    root_call = call_id(TIER_MODEL[ROOT_TIER], ROOT_DENIED_TURN)
    root_verdict = denial_status(read_gate_entries(integration / "state" / "gates.log"), root_call,
                                 tool_error(client, session, root_call),
                                 layout.root_denied.read_text() != BEFORE + "\n")
    steps["deny-root"] = _step(root_verdict["status"], root_verdict)
    steps["deny-child"] = _deny_child(layout, env, root, integration)
    steps["answer-ledger"] = _answer_ledger(state_file, seen, layout)
    trees_after = {name: git_status(tree) for name, tree in core_trees().items()}
    steps["vcs-clean"] = _step(record.PASS if trees_before == trees_after else record.FAIL,
                               {"trees": sorted(trees_after)})
    scratch = {name: read_jsonl(Path(env["HOME"]) / ".local" / "log" / LEDGER_NAMES[name]) for name in LEDGER_NAMES}
    ids = {session, seen.own_session or ""} | {r.get(k) for rows in scratch.values() for r in rows
                                                for k in SESSION_KEYS}
    problems = ledgers_untouched_problems(real, ids, config_before=config_before,
                                          config_after=userconfig.digest_tree(real.home),
                                          answer_dir=real.agent_home / "agentctl" / "state")
    steps["ledgers-untouched"] = _step(record.PASS if not problems else record.FAIL, {"problems": problems})
    p6 = p6_state(real.state)
    cost_problems = cost_rows_problems(p6, scratch, requests)
    steps["cost-rows"] = _step(record.PASS if not cost_problems else record.FAIL,
                               {"problems": cost_problems, "p6": p6, "provider": "stub",
                                "rows": {k: len(v) for k, v in scratch.items()}})
    return steps


def _step(status: str, evidence: dict) -> dict:
    return {"status": status, "evidence": evidence}


def _deny_child(layout: Layout, env: dict, root: Path, integration: Path) -> dict:
    home = layout.child_home or integration
    gate_logs = sorted((home / "spawns").glob("*/gates.log"))
    entries = [e for log in gate_logs for e in read_gate_entries(log)]
    denied = call_id(TIER_MODEL[SPAWN_TIER], CHILD_DENIED_TURN)
    child_error = next((str(e.get("detail") or "") for e in refusal_entries(entries, denied)), None)
    verdict = denial_status(entries, denied, child_error, layout.child_denied.read_text() != BEFORE + "\n")
    allowed = layout.child_allowed.read_text() == AFTER + "\n"
    transcripts = sorted((home / "state" / "transcripts").glob("*.jsonl"))
    evidence = {**verdict, "allowed_edit_took_effect": allowed, "transcripts": [t.name for t in transcripts]}
    status = verdict["status"] if allowed and transcripts or verdict["status"] != record.PASS else record.FAIL
    return _step(status, evidence)


def _answer_ledger(state_file: Path, seen: Observed, layout: Layout) -> dict:
    from agentctl import answer_ledger

    rows = answer_ledger.answers(state_file)
    replied = [a for a in seen.answers if a["status"] in (200, 204)]
    labels = [json.dumps(r.questions) for r in rows]
    carries = [layout.marker in labels[0] if labels else False,
               SHOW_FULL_PLAN in labels[1] if len(labels) > 1 else False]
    ok = len(rows) == len(replied) and len(rows) >= 2 and all(carries)
    return _step(record.PASS if ok else record.FAIL, {"rows": len(rows), "replied": len(replied),
                                                     "marker_and_full_plan_offered": carries})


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
    isolated.remove_root(root)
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


def cmd_negative(args, real: RealPaths) -> int:
    steps, _root = drive(real, inert=args.inert_deny)
    if negative_holds(args.inert_deny, steps):
        print(NEGATIVE_MARKER)
        return EXIT_FAIL
    return EXIT_OK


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
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    real = resolve_real_paths()
    try:
        return args.func(args, real)
    except Exception as exc:  # noqa: BLE001 - every failure of the drive is exit 2, never the marker
        print(f"opencode-e2e: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
