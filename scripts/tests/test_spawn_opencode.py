"""A specialist spawn under the OpenCode host.

Under the OpenCode host `spawn-specialist.py` starts the child as an `opencode run` process and never
as a `claude -p` one; it gives it exactly the stage's grants per axis, the credential deny set and the
spawn's own hook rows, and when a precondition is missing it refuses with a named reason and starts
nothing. A test here that reaches the spawner reaches it as a subprocess, the way a coordinator launches
it, with recording stand-ins for `claude` and `opencode` first on PATH, a scratch home, a scratch
integration directory and a scratch probe-state directory; what a spawn did is read from what the
stand-ins recorded, the spawner's exit and stderr and the cost ledger it wrote. The Claude-host command
line is compared with the golden ones in `fixtures/spawn_golden/`; the rows of
`fixtures/spawn_equivalence.toml` tie each item a Claude child receives to its OpenCode counterpart.
"""
from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from model_cli_path import path_with_arc_stub, path_without_model_cli

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent
SPAWNER = SCRIPTS / "spawn-specialist.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDEN = FIXTURES / "spawn_golden"
EQUIVALENCE = FIXTURES / "spawn_equivalence.toml"
PIN = SCRIPTS / "opencode_probe" / "pin.toml"
SPECIALIZATIONS = REPO / "skills" / "specializations"
HARNESS_MARKER = "probe-run"
CLAUDE_MARK = "claude-launched"
OPENCODE_RECORD = "opencode-record.json"
CONFIG_MARKER = "=== opencode config (not written) ==="
CREDENTIAL_ACTIONS = ("read", "edit", "glob", "grep", "webfetch")
EXTRA_ROWS_ENV = "AGENT_GATE_EXTRA_ROWS"
OWN_ENV = "AGENTCTL_OWN_SESSION"
HANDOFF_ENV = "AGENTCTL_NORM_HANDOFF"
PARENT = "parent-s"
HARNESS_SESSION = "ses_c"

FAKE_OPENCODE = """#!{python}
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if "--version" in args:
    print("opencode v" + {version!r})
    sys.exit(0)
config = Path(os.environ["OPENCODE_CONFIG"])
rows = Path(os.environ[{rows_env!r}]) if os.environ.get({rows_env!r}) else None
agent = args[args.index("--agent") + 1] if "--agent" in args else ""
name = {record!r} if agent.startswith("specialist-") else "single-call-" + {record!r}
if "-s" in args:
    name = "resume-" + name
(Path(os.environ["FAKE_RECORD"]) / name).write_text(json.dumps({{
    "argv": args,
    "stdin": sys.stdin.read(),
    "cwd": os.getcwd(),
    "env": dict(os.environ),
    "config": json.loads(config.read_text()) if config.is_file() else None,
    "extra_rows": rows.read_text() if rows is not None and rows.is_file() else None,
}}))
reply = os.environ.get("FAKE_JUDGE_REPLY") if name != {record!r} else None
print(json.dumps({{"type": "text", "sessionID": "ses_fake", "part": {{"text": reply or "COMPLETED: fake child"}}}}))
"""
FAKE_CLAUDE = "#!/bin/sh\necho \"$@\" >> \"$FAKE_RECORD/" + CLAUDE_MARK + "\"\nexit 97\n"


def pinned_version() -> str:
    return str(tomllib.loads(PIN.read_text(encoding="utf-8"))["version"])


def write_child_record(state: Path, *, suite_sha256: str | None = None, status: str = "pass",
                       version: str | None = None) -> Path:
    """A child-phase probe record under `state`: every case of the phase with `status`, for the
    phase hash of this tree unless `suite_sha256` names another."""
    from opencode_probe import core, record

    phase = core.get_phase("child")
    body = {"schema": record.SCHEMA, "phase": "child", "version": version or pinned_version(),
            "suite_sha256": suite_sha256 or core.phase_hash(phase),
            "cases": {info.case_id: {"status": status} for info in core.phase_cases(phase)}}
    directory = state / "runs" / "20261201T000000Z"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "record.json").write_text(json.dumps(body), encoding="utf-8")
    return directory / "record.json"


class World:
    """A scratch machine: a home with an agent home, an integration directory with the gate shim
    installed, a probe-state directory, a work directory and the two stand-in binaries. With
    `harness` the agent home lies in a probe harness run root; without it the spawn needs a current
    child-phase probe record, which `record` writes."""

    def __init__(self, root: Path, *, harness: bool = True, record: bool = False, shim: bool = True,
                 provider: bool = True, version: str | None = None, credential_file: Path | None = None,
                 binary: bool = True):
        self.root = root
        self.home = root / "home"
        self.home.mkdir(parents=True)
        self.state = root / "state"
        self.state.mkdir()
        parent = self.state / "runs" / "root.scratch" if harness else root
        parent.mkdir(parents=True, exist_ok=True)
        if harness:
            (parent / HARNESS_MARKER).write_text("probe run root\n", encoding="utf-8")
        if record:
            write_child_record(self.state)
        self.agent_home = parent / "agent-home"
        self.agent_home.mkdir()
        skills = self.agent_home / "skills"
        skills.mkdir()
        for source in (REPO / "skills", SPECIALIZATIONS):
            for entry in source.iterdir():
                if entry.is_dir() and not (skills / entry.name).exists():
                    (skills / entry.name).symlink_to(entry)
        self.integration = root / "integration"
        if shim:
            (self.integration / "agent-gates").mkdir(parents=True)
            (self.integration / "agent-gates" / "agent-gates.ts").write_text("// gate shim\n", encoding="utf-8")
        else:
            self.integration.mkdir()
        lines = []
        if provider:
            lines.append('opencode-provider = { id = "stub", base_url = "http://127.0.0.1:1/v1" }')
        lines += [f'opencode-model-{tier} = "stub/m1"' for tier in ("low", "medium", "high")]
        if credential_file is not None:
            lines.append(f'opencode-credential-file = "{credential_file}"')
        (self.agent_home / "opencode.local.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.bin = root / "bin"
        self.bin.mkdir()
        self.records = root / "records"
        self.records.mkdir()
        if binary:
            self._stand_in("opencode", FAKE_OPENCODE.format(
                python=sys.executable, version=version or pinned_version(), record=OPENCODE_RECORD,
                rows_env=EXTRA_ROWS_ENV))
        self._stand_in("claude", FAKE_CLAUDE)
        self.workdir = root / "work"
        self.workdir.mkdir()
        self.plan = root / "plan.md"
        self.plan.write_text("# Plan\n\n1. **<<this step>>** do the step.\n", encoding="utf-8")

    def _stand_in(self, name: str, text: str) -> None:
        path = self.bin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    @property
    def env(self) -> dict:
        return {
            "HOME": str(self.home),
            "PATH": path_with_arc_stub(str(self.bin)),
            "CLAUDE_AGENT_HOME": str(self.agent_home),
            "AGENT_OPENCODE_HOME": str(self.integration),
            "AGENT_OPENCODE_PROBE_STATE": str(self.state),
            "FAKE_RECORD": str(self.records),
            "AGENTCTL_CHILD_LINKING": "0",
        }

    def spawn(self, kind: str = "developer", *extra: str, host: str | None = "opencode",
              dry_run: bool = False, environ: dict | None = None) -> subprocess.CompletedProcess:
        argv = [sys.executable, str(SPAWNER), "--kind", kind, "--plan", str(self.plan),
                "--done-criterion", "the child returns a marker", "--criterion-type", "measurable",
                "--effort", "medium", "--workdir", str(self.workdir),
                "--allow-child-outside-project", "scratch world"]
        if host is not None:
            argv += ["--runtime-host", host]
        if "--model" not in extra:
            argv += ["--model", "stub/m1"]
        if dry_run:
            argv.append("--dry-run")
        argv += list(extra)
        return subprocess.run(argv, env={**self.env, **(environ or {})}, cwd=self.root, capture_output=True,
                              text=True, timeout=240)

    def opencode_record(self, prefix: str = "") -> dict | None:
        path = self.records / (prefix + OPENCODE_RECORD)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def claude_launched(self) -> bool:
        return (self.records / CLAUDE_MARK).exists()

    def ledger(self) -> list[dict]:
        path = self.home / ".local" / "log" / "claude-spawn-costs.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(autouse=True)
def runtime_host_restored(monkeypatch):
    """An in-process spawner run binds ``AGENTCTL_RUNTIME_HOST`` in the process environment; each test starts
    without it and the monkeypatch undo removes what the run bound, so no later test file sees it."""
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "")
    monkeypatch.delenv("AGENTCTL_RUNTIME_HOST")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def dry_config(done: subprocess.CompletedProcess) -> dict:
    """The inline OpenCode config a dry-run spawn prints."""
    assert done.returncode == 0, f"dry run failed: rc={done.returncode} stderr={done.stderr[-600:]!r}"
    assert CONFIG_MARKER in done.stdout, f"no OpenCode config in the dry run: {done.stdout[-400:]!r}"
    return json.loads(done.stdout.split(CONFIG_MARKER, 1)[1].lstrip("\n").splitlines()[0])


def agent_entries(config: dict, kind: str = "developer") -> list[dict]:
    return config["agents"][f"specialist-{kind}"]["permissions"]


def allows(entries: list[dict], action: str) -> list[dict]:
    return [e for e in entries if e["action"] == action and e["effect"] == "allow"]


def assert_refused(world: World, code: str, *extra: str) -> None:
    done = world.spawn("developer", *extra)
    assert done.returncode == 4, f"BEHAVIOUR: rc={done.returncode} stderr={done.stderr[-500:]!r}"
    assert f"({code})" in done.stderr, f"BEHAVIOUR: the refusal does not name `{code}`: {done.stderr[-500:]!r}"
    assert "no Claude child is started" in done.stderr
    assert not world.claude_launched(), "a refused OpenCode spawn fell back to claude"
    assert world.opencode_record() is None, "a refused spawn launched opencode"
    rows = [r for r in world.ledger() if r.get("event") == "refused"]
    assert rows and rows[-1].get("reason") == f"opencode-{code}" and rows[-1].get("host") == "opencode", rows


# --- the launch ------------------------------------------------------------------------


def test_spawn_under_opencode_launches_opencode_no_claude(world):
    done = world.spawn("developer", environ={"CLAUDE_CODE_SESSION_ID": "cc_parent"})
    assert done.returncode == 0, f"BEHAVIOUR: rc={done.returncode} stderr={done.stderr[-600:]!r}"
    assert not world.claude_launched(), "BEHAVIOUR: a claude process was started under the OpenCode host"
    seen = world.opencode_record()
    assert seen is not None, "BEHAVIOUR: opencode was not launched"
    assert seen["argv"][:5] == ["run", "--standalone", "--auto", "--format", "json"]
    assert seen["argv"][5:] == ["--model", "stub/m1", "--agent", "specialist-developer"]
    assert "COMPLETED: fake child" in done.stdout
    assert "the child returns a marker" in seen["stdin"]
    assert "CLAUDE_CODE_SESSION_ID" not in seen["env"]
    assert seen["env"]["AGENTCTL_RUNTIME_HOST"] == "opencode"
    assert "OPENCODE_CONFIG_CONTENT" not in seen["env"]
    assert seen["config"]["agents"]["specialist-developer"]["permissions"]


def test_session_bound_to_opencode_spawns_opencode_without_naming_the_host(world):
    done = world.spawn("developer", host=None, environ={"AGENTCTL_RUNTIME_HOST": "opencode"})
    assert done.returncode == 0, done.stderr[-600:]
    assert world.opencode_record() is not None and not world.claude_launched()


def test_probe_marker_row_reaches_the_child_only_when_the_probe_asks(world):
    world.spawn("developer")
    assert "hook-a8-patterns-marker" not in world.opencode_record()["extra_rows"]
    world.spawn("developer", environ={"AGENT_OPENCODE_PROBE_PATTERNS_MARKER": "1"})
    (row,) = tomllib.loads(world.opencode_record()["extra_rows"])["row"]
    assert Path(row["script"]).name == "hook-a8-patterns-marker.py"
    assert re.fullmatch(row["matcher"], "Edit") and re.fullmatch(row["matcher"], "Write")


def test_unpriced_step_stops_the_process_before_a_second_step_or_marker_extraction(world):
    stand_in = world.bin / "opencode"
    stand_in.write_text(stand_in.read_text() + """
import time
print(json.dumps({"type": "step_finish", "sessionID": "ses_fake", "part": {"cost": 0}}), flush=True)
time.sleep(10)
(Path(os.environ["FAKE_RECORD"]) / "extra-step").touch()
""")
    done = world.spawn("developer", "--max-budget-usd", "1")
    assert done.returncode != 0 and done.stdout.startswith("CHILD_EXHAUSTED:")
    assert "COMPLETED" not in done.stdout and not world.claude_launched()
    assert not (world.records / "extra-step").exists()
    assert not (world.records / ("single-call-" + OPENCODE_RECORD)).exists()
    [receipt] = world.ledger()
    assert receipt["cost_usd"] is None and receipt["budget_stop"] == "unknown-cost"
    assert receipt["return_marker"] == "CHILD_EXHAUSTED"


def test_spawn_row_names_the_extractor_model_of_the_host_that_extracted(world):
    done = world.spawn("developer")
    assert done.returncode == 0, done.stderr[-600:]
    [row] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert row["extractor_invoked"] is True, row
    from lib import marker_extract

    assert row["extractor_model"] and "/" in row["extractor_model"], row
    assert row["extractor_model"] != marker_extract.model("claude"), "the Claude spelling was written for an OpenCode row"


def _shim_home(world, name: str) -> Path:
    home = world.root / name
    (home / "agent-gates").mkdir(parents=True)
    (home / "agent-gates" / "agent-gates.ts").write_text("// other shim\n", encoding="utf-8")
    return home


def test_child_integration_dir_defaults_to_the_spawners_own(world):
    world.spawn("developer")
    seen = world.opencode_record()
    assert seen["env"]["AGENT_OPENCODE_HOME"] == str(world.integration)
    assert list((world.integration / "spawns").glob("*/config.json"))


def test_child_home_variable_names_the_childs_integration_dir(world):
    other = _shim_home(world, "child-home")
    done = world.spawn("developer", environ={"AGENT_OPENCODE_CHILD_HOME": str(other)})
    assert done.returncode == 0, done.stderr[-400:]
    seen = world.opencode_record()
    assert seen["env"]["AGENT_OPENCODE_HOME"] == str(other)
    assert list((other / "spawns").glob("*/config.json"))
    assert not (world.integration / "spawns").exists()
    assert seen["config"]["plugins"] == [f"file://{other / 'agent-gates'}"]


def test_child_home_without_the_shim_is_refused_not_installed(world):
    bare = world.root / "bare-home"
    bare.mkdir()
    done = world.spawn("developer", environ={"AGENT_OPENCODE_CHILD_HOME": str(bare)})
    assert done.returncode == 4 and "(not-installed)" in done.stderr
    assert world.opencode_record() is None


def test_spawn_argv_matches_p7_shape(world):
    world.spawn("thinker")
    argv = world.opencode_record()["argv"]
    assert argv == ["run", "--standalone", "--auto", "--format", "json", "--model", "stub/m1",
                    "--agent", "specialist-thinker"]


def test_child_model_comes_from_the_opencode_setting_of_the_complexity(world, monkeypatch):
    settings = world.agent_home / "opencode.local.toml"
    settings.write_text(settings.read_text(encoding="utf-8").replace(
        'opencode-model-low = "stub/m1"', 'opencode-model-low = "stub/small"'), encoding="utf-8")
    argv = spawner_argv(world, "--complexity", "low")
    at = argv.index("--model")
    del argv[at:at + 2]
    Adapter(monkeypatch, [{"result": "COMPLETED: x"}], [0.25])
    assert launching_spawner(world, monkeypatch).main(argv) == 0
    seen = world.opencode_record()["argv"]
    assert seen[seen.index("--model") + 1] == "stub/small"


def test_child_single_calls_launch_opencode_not_claude(world, monkeypatch):
    """The child's `agentctl start` stores the host the spawner handed down; the child's single-call
    seam then resolves it from that stored state with the marker and the Claude session id gone."""
    world.spawn("developer")
    child_env = dict(world.opencode_record()["env"])
    assert child_env["AGENTCTL_RUNTIME_HOST"] == "opencode"
    child_env["AGENTCTL_HARNESS_SESSION_ID"] = "ses_c"
    started = subprocess.run(
        [sys.executable, str(SCRIPTS / "agentctl-cli.py"), "start", "--session", "U-child", "--task", "t",
         "--if-absent"], env=child_env, cwd=world.root, capture_output=True, text=True, timeout=120)
    assert started.returncode == 0, started.stderr[-600:]
    state = json.loads((world.agent_home / "agentctl" / "state" / "U-child.json").read_text(encoding="utf-8"))
    assert state["runtime_host"] == "opencode"
    assert [b["root_session_id"] for b in state["host_binds"]] == ["ses_c"]

    from agentctl import advisor

    for name in ("CLAUDE_CODE_SESSION_ID", "AGENTCTL_RUNTIME_HOST", "AGENTCTL_HARNESS_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HOME", "PATH", "CLAUDE_AGENT_HOME", "AGENT_OPENCODE_HOME", "FAKE_RECORD"):
        monkeypatch.setenv(name, child_env[name])
    monkeypatch.setenv(OWN_ENV, "U-child")
    monkeypatch.setenv("AGENTCTL_ADVISOR", "1")
    advisor.judge_code_effects("echo hello", str(world.root), timeout=60)
    seen = json.loads((world.records / ("single-call-" + OPENCODE_RECORD)).read_text(encoding="utf-8"))
    assert seen["argv"][:5] == ["run", "--standalone", "--auto", "--format", "json"]
    assert seen["argv"][-3:-1] == ["--agent", "agent-single-call"]
    assert not [a for a in seen["argv"] if a.endswith("claude")]
    assert not world.claude_launched()


def test_scratch_agent_home_outside_harness_refused_by_config_root(tmp_path):
    scratch = World(tmp_path, harness=False, record=True)
    done = scratch.spawn("developer")
    assert done.returncode == 2 and "is none of the login home's config roots" in done.stderr, done.stderr[-600:]
    assert scratch.opencode_record() is None and not scratch.claude_launched()


def preflight_code(world: World, monkeypatch) -> "str | None":
    """The code of the first precondition `opencode_spawn.preflight` finds missing in `world`, run in this
    process on the world's environment (outside the harness the spawner's config-root check refuses a
    scratch agent home first, so the record-dependent preflight steps are driven directly)."""
    from lib import opencode_spawn

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for name, value in world.env.items():
        monkeypatch.setenv(name, value)
    refusal = opencode_spawn.preflight("stub/m1")
    return None if refusal is None else refusal.code


def test_no_provider_under_scratch_home_refused(tmp_path, monkeypatch):
    assert preflight_code(World(tmp_path, harness=False, record=True, provider=False), monkeypatch) == "no-provider"


def test_scratch_home_with_current_record_passes_preflight(tmp_path, monkeypatch):
    assert preflight_code(World(tmp_path, harness=False, record=True), monkeypatch) is None


# --- preflight ------------------------------------------------------------------------


def test_preflight_refuses_no_binary(tmp_path):
    assert_refused(World(tmp_path, binary=False), "no-binary")


def test_preflight_refuses_version_not_pin(tmp_path):
    assert_refused(World(tmp_path, version="0.0.1"), "version-not-pin")


def test_preflight_refuses_not_installed(tmp_path):
    assert_refused(World(tmp_path, shim=False), "not-installed")


def test_preflight_refuses_no_probe_record(tmp_path, monkeypatch):
    assert preflight_code(World(tmp_path, harness=False), monkeypatch) == "no-probe-record"


def test_preflight_refuses_no_provider(tmp_path):
    assert_refused(World(tmp_path, provider=False), "no-provider")


def test_preflight_refuses_no_credentials(tmp_path):
    assert_refused(World(tmp_path, credential_file=tmp_path / "missing-key.txt"), "no-credentials")


def test_preflight_refuses_no_model(tmp_path):
    assert_refused(World(tmp_path), "no-model", "--model", "sonnet")


def test_refused_spawn_row_written(tmp_path):
    scratch = World(tmp_path, shim=False)
    scratch.spawn("developer", "--session", "spawner-1")
    rows = [r for r in scratch.ledger() if r.get("event") == "refused"]
    assert len(rows) == 1
    (row,) = rows
    assert row["reason"] == "opencode-not-installed" and row["code"] == "not-installed" and row["kind"] == "developer"
    assert "agent-gates.ts" in row["detail"]
    assert row["outcome"] == "refused" and row["denying"] is True
    assert row["cost_usd"] is None and row["models"] is None
    assert row["spawner_session"] == "spawner-1"
    assert row["plan_path"] == str(scratch.plan)
    assert row["host"] == "opencode"
    assert {"harness_version", "root_session_id"} <= set(row), sorted(row)


def test_config_root_refusal_writes_the_full_refused_row(tmp_path):
    scratch = World(tmp_path, harness=False, record=True)
    scratch.spawn("developer", "--session", "spawner-2")
    (row,) = [r for r in scratch.ledger() if r.get("event") == "refused"]
    assert row["reason"] == "opencode-config-root" and row["code"] == "config-root"
    assert "is none of the login home's config roots" in row["detail"]
    assert row["outcome"] == "refused" and row["denying"] is True and row["cost_usd"] is None and row["models"] is None
    assert row["spawner_session"] == "spawner-2" and row["host"] == "opencode"


def inprocess_spawner(scratch: World, monkeypatch):
    """The spawner module loaded on `scratch`'s environment, its own cost ledger, the config-root check waived
    and the child launch replaced by one that records and runs nothing."""
    for key, value in scratch.env.items():
        monkeypatch.setenv(key, value)
    for name in ("AGENTCTL_RUNTIME_HOST", "CLAUDE_CODE_SESSION_ID", "AGENTCTL_HARNESS_SESSION_ID",
                 "CLAUDE_CONFIG_DIR", "AGENTCTL_ROOT_HOST", "AGENTCTL_ROOT_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    spawner = load_spawner()
    monkeypatch.setattr(spawner, "COST_LOG", scratch.home / ".local" / "log" / "claude-spawn-costs.jsonl")
    monkeypatch.setattr(spawner, "opencode_config_root_refusal", lambda: None)
    launched: list = []
    monkeypatch.setattr(spawner.proc_tree, "launch_supervised", lambda *a, **k: launched.append(a) or 1 / 0)
    spawner.launched = launched
    return spawner


def spawner_argv(scratch: World, *extra: str, kind: str = "developer") -> list[str]:
    return ["--kind", kind, "--plan", str(scratch.plan), "--done-criterion", "d", "--criterion-type", "measurable",
            "--effort", "medium", "--workdir", str(scratch.workdir), "--allow-child-outside-project", "scratch world",
            "--runtime-host", "opencode", "--model", "stub/m1", *extra]


class Adapter:
    """`lib.opencode_spawn` and `lib.opencode_cost` as one spawn used them: what each builder first returned, copied
    at the return, and the readers of a child's event stream replaced by ones that answer from `payloads` and
    `costs`, one entry per child run."""

    BUILDERS = ("launch_argv", "resume_argv", "child_env", "child_config", "extra_rows_text")

    def __init__(self, monkeypatch, payloads: list[dict], costs: list[float]):
        from lib import opencode_cost, opencode_spawn

        self.returned: dict = {}
        for name in self.BUILDERS:
            monkeypatch.setattr(opencode_spawn, name, self._recording(name, getattr(opencode_spawn, name)))
        payloads, costs = iter(payloads), iter(costs)

        def payload(stdout, model=None):
            assert '"sessionID": "ses_fake"' in stdout, f"not the child's event stream: {stdout!r}"
            return {"type": "result", "is_error": False, "cost_usd": None, **next(payloads)}

        def usage(*_args, **_kwargs):
            return opencode_cost.Usage(cost=next(costs), models=["stub/reported"])

        monkeypatch.setattr(opencode_spawn, "payload_from_events", payload)
        monkeypatch.setattr(opencode_cost, "call_usage", usage)
        monkeypatch.setattr(opencode_cost, "spawn_usage", usage)

    def _recording(self, name, build):
        def recorded(*args, **kwargs):
            value = build(*args, **kwargs)
            self.returned.setdefault(name, copy.deepcopy(value))
            return value
        return recorded


def launching_spawner(scratch: World, monkeypatch):
    """`inprocess_spawner` whose child launch really starts the stand-in `opencode` and which resumes a child that
    returned no marker; the marker extractor, itself a model call, is left out."""
    from proc_tree import launch_supervised

    spawner = inprocess_spawner(scratch, monkeypatch)
    monkeypatch.setenv("AGENTCTL_CHILD_NOANSWER_RECOVERY", "1")
    monkeypatch.setattr(spawner.proc_tree, "launch_supervised", launch_supervised)
    monkeypatch.setattr(spawner.proc_tree, "install_teardown", lambda proc: None)
    monkeypatch.setattr(spawner, "_build_extraction", lambda text, kind: None)
    return spawner


def assert_child_got_what_the_adapter_built(seen: dict, argv: list[str], returned: dict) -> None:
    assert seen["argv"] == argv[1:]
    started = {k: v for k, v in seen["env"].items() if k != "LC_CTYPE"}
    assert started == {k: v for k, v in returned["child_env"].items() if k != "LC_CTYPE"}
    assert seen["config"] == returned["child_config"]
    assert seen["extra_rows"] == returned["extra_rows_text"]


def test_first_launch_and_resume_hand_the_child_exactly_what_the_adapter_built(world, monkeypatch, capsys):
    """The spawner adds nothing of its own to the command line, the environment, the config or the hook rows
    on the way to `opencode`, at the first launch or when it resumes a child that returned no marker."""
    adapter = Adapter(monkeypatch, [{"result": "no marker", "session_id": "ses_first"},
                                    {"result": "COMPLETED: done"}], [0.25])
    spawner = launching_spawner(world, monkeypatch)
    assert spawner.main(spawner_argv(world)) == 0, capsys.readouterr().err[-600:]
    first, resumed = world.opencode_record(), world.opencode_record("resume-")
    assert_child_got_what_the_adapter_built(first, adapter.returned["launch_argv"], adapter.returned)
    assert_child_got_what_the_adapter_built(resumed, adapter.returned["resume_argv"], adapter.returned)
    assert "row" not in tomllib.loads(first["extra_rows"]), "an unlinked child got a hook row"
    assert resumed["argv"][-1] == "ses_first", "the resume names another session than the child's"
    assert resumed["stdin"] == spawner.RESUME_FOR_MARKER_PROMPT
    assert first["cwd"] == resumed["cwd"] == str(world.workdir.resolve())


@pytest.mark.parametrize("cap", [(), ("--max-budget-usd", "5")], ids=["uncapped", "capped"])
def test_answer_session_and_price_of_a_child_come_from_the_adapter_readers(world, monkeypatch, capsys, cap):
    Adapter(monkeypatch, [{"result": "COMPLETED: read by the adapter", "session_id": "ses_read"}], [0.375])
    spawner = launching_spawner(world, monkeypatch)
    assert spawner.main(spawner_argv(world, *cap)) == 0
    assert capsys.readouterr().out == "COMPLETED: read by the adapter\n"
    [row] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert (row["child_session_id"], row["cost_usd"], row["models"]) == ("ses_read", 0.375, ["stub/reported"])
    assert world.opencode_record("resume-") is None


def test_answer_and_price_of_a_resumed_child_come_from_the_adapter_readers(world, monkeypatch, capsys):
    Adapter(monkeypatch, [{"result": "no marker", "session_id": "ses_read"},
                          {"result": "COMPLETED: read on the resume"}], [0.25, 0.625])
    spawner = launching_spawner(world, monkeypatch)
    assert spawner.main(spawner_argv(world, "--max-budget-usd", "5")) == 0
    assert capsys.readouterr().out == "COMPLETED: read on the resume\n"
    [row] = [r for r in world.ledger() if r.get("event") == "spawn"]
    assert (row["child_session_id"], row["cost_usd"]) == ("ses_read", 0.625)
    assert row["resume"]["cost_usd"] == 0.375 and row["return_marker_source"] == spawner.MARKER_SOURCE_RESUME


def test_child_reads_the_prompt_a_dry_run_shows(world):
    shown = world.spawn("developer", dry_run=True).stdout
    prompt = shown.split("=== assembled prompt (delivered via stdin) ===\n", 1)[1].split(
        "\n\n=== command (not executed) ===", 1)[0]
    assert world.spawn("developer").returncode == 0
    assert "the child returns a marker" in prompt
    assert world.opencode_record()["stdin"] == prompt


def test_dry_run_shows_the_hook_rows_the_child_gets(world):
    environ = {"AGENT_OPENCODE_PROBE_PATTERNS_MARKER": "1"}
    shown = world.spawn("developer", dry_run=True, environ=environ).stdout
    world.spawn("developer", environ=environ)
    rows = world.opencode_record()["extra_rows"]
    assert "[[row]]" in rows and rows in shown


def test_opencode_child_starts_on_a_machine_without_claude(world):
    (world.bin / "claude").unlink()
    done = world.spawn("developer", environ={"PATH": path_without_model_cli(str(world.bin))})
    assert done.returncode == 0, done.stderr[-600:]
    assert world.opencode_record() is not None


def test_marker_extraction_is_charged_to_the_childs_spend_limit(world, monkeypatch):
    from lib import opencode_cost

    Adapter(monkeypatch, [{"result": "no marker", "session_id": "ses_read"}, {"result": "COMPLETED: x"}], [0.25, 0.5])
    spawner = launching_spawner(world, monkeypatch)
    limits = []
    monkeypatch.setattr(spawner, "_build_extraction",
                        lambda text, kind: limits.append(opencode_cost.active_limit.get()))
    assert spawner.main(spawner_argv(world, "--max-budget-usd", "5")) == 0
    first, resumed = limits
    assert first is not None and resumed is first
    assert first.cap == 5


def test_spawn_directory_is_new_per_spawn_and_gone_after_it(tmp_path, monkeypatch):
    scratch = World(tmp_path, harness=False, record=True)
    used = []
    for _ in range(2):
        with monkeypatch.context() as patch:
            Adapter(patch, [{"result": "COMPLETED: x"}], [0.25])
            assert launching_spawner(scratch, patch).main(spawner_argv(scratch)) == 0
        used.append(Path(scratch.opencode_record()["env"]["OPENCODE_CONFIG"]).parent)
        assert not used[-1].exists()
    assert used[0] != used[1] and used[0].parent == used[1].parent == scratch.integration / "spawns"


def test_spawn_directory_of_a_child_that_never_started_is_removed_at_exit(tmp_path, monkeypatch):
    scratch = World(tmp_path, harness=False, record=True)
    spawner = inprocess_spawner(scratch, monkeypatch)
    at_exit = []
    monkeypatch.setattr(spawner.atexit, "register", lambda call, *args: at_exit.append((call, args)))
    with pytest.raises(ZeroDivisionError):
        spawner.main(spawner_argv(scratch))
    (directory,) = (scratch.integration / "spawns").iterdir()
    for call, args in at_exit:
        call(*args)
    assert not directory.exists()


@pytest.mark.parametrize("effect, rule, why", [
    ("allow", "Read(//elsewhere/dir/one-file.txt)", "the grep and glob resource is the search pattern"),
    ("deny", "Grep(x)", "")])
def test_grant_with_no_opencode_form_refuses_the_spawn(world, monkeypatch, capsys, effect, rule, why):
    """A rule that cannot be mapped (a single file outside every opened directory, a search pattern) is a refusal
    with a named reason and a full `refused` row; no child is started and no layout is written."""
    spawner = inprocess_spawner(world, monkeypatch)
    real = spawner.child_permission_settings

    def with_unmapped_rule(*args, **kwargs):
        settings = real(*args, **kwargs)
        settings["permissions"].setdefault(effect, []).append(rule)
        return settings

    monkeypatch.setattr(spawner, "child_permission_settings", with_unmapped_rule)
    assert spawner.main(spawner_argv(world, "--session", "spawner-3")) == 4
    err = capsys.readouterr().err
    assert "(unmapped-grant)" in err and f"{effect}: {rule}" in err
    assert why in err and "no Claude child is started" in err
    assert spawner.launched == [] and not world.claude_launched()
    assert not (world.integration / "spawns").exists()
    (row,) = [r for r in world.ledger() if r.get("event") == "refused"]
    assert row["reason"] == "opencode-unmapped-grant" and row["code"] == "unmapped-grant"
    assert row["outcome"] == "refused" and row["denying"] is True and row["host"] == "opencode"
    assert row["spawner_session"] == "spawner-3" and rule in row["detail"]


@pytest.mark.parametrize("kind", ["developer", "thinker", "code-reviewer", "planner", "tech-writer"])
def test_spawn_without_unmapped_grants_is_not_refused_for_them(world, monkeypatch, kind):
    """Every kind, with the plans directory its grants name and a plan view directory its prompt names, maps
    each rule to an OpenCode form: the plan has nothing unmapped and the child is launched."""
    from agentctl.render import SitePrompt

    plans = world.agent_home / "plans"
    plans.mkdir()
    view = world.root / "plan-view"
    view.mkdir()
    spawner = inprocess_spawner(world, monkeypatch)
    real_site = spawner.plan_site
    monkeypatch.setattr(spawner, "plan_site", lambda *a, **k: SitePrompt(real_site(*a, **k).text, (str(view),), frozenset()))
    plans_seen: list = []
    real_plan = spawner.opencode_permission_plan
    monkeypatch.setattr(spawner, "opencode_permission_plan",
                        lambda *a, **k: plans_seen.append(real_plan(*a, **k)) or plans_seen[-1])
    with pytest.raises(ZeroDivisionError):
        spawner.main(spawner_argv(world, kind=kind))
    assert len(spawner.launched) == 1
    (plan,) = plans_seen
    assert plan.unmapped == [], plan.unmapped
    assert str(view) in {entry["resource"] for entry in plan.agent if entry["action"] == "read"}, kind
    assert not [r for r in world.ledger() if r.get("event") == "refused"]


def test_refuse_unmapped_gives_one_refusal_for_both_call_sites(world, monkeypatch, capsys):
    from lib import opencode_spawn

    spawner = inprocess_spawner(world, monkeypatch)
    args = spawner.build_parser().parse_args(spawner_argv(world, "--session", "spawner-4"))
    unmapped = opencode_spawn.PermissionPlan([], [], ["allow: WebFetch(domain:example.org)"], [], [])
    assert spawner.refuse_unmapped(args, unmapped, {}) is True
    assert "(unmapped-grant)" in capsys.readouterr().err
    assert spawner.refuse_unmapped(args, opencode_spawn.PermissionPlan([], [], [], [], []), {}) is False
    (row,) = [r for r in world.ledger() if r.get("event") == "refused"]
    assert row["code"] == "unmapped-grant" and "WebFetch" in row["detail"]


def test_spawn_directory_kept_inside_the_harness_root(world):
    """Inside the probe harness root the layout stays: the live cases read `config.json` and `gates.log`
    after the spawner exits."""
    assert world.spawn("developer").returncode == 0
    (directory,) = (world.integration / "spawns").iterdir()
    assert (directory / "config.json").is_file() and (directory / "extra-rows.toml").is_file()


def test_spawn_data_home_is_the_spawns_own_not_the_integrations(tmp_path):
    """A spawn's `XDG_DATA_HOME` must not be the integration-wide data dir: two spawns (or a spawn and the
    root launch) opening the same OpenCode session store at once hit `database is locked`."""
    from lib import opencode_spawn

    integration = tmp_path / "integration"
    layout = opencode_spawn.spawn_layout("sp-1", integration)
    assert layout.xdg["XDG_DATA_HOME"] == str(layout.directory / "data")
    assert layout.xdg["XDG_DATA_HOME"] != str(integration / "data")
    other = opencode_spawn.spawn_layout("sp-2", integration)
    assert other.xdg["XDG_DATA_HOME"] != layout.xdg["XDG_DATA_HOME"]


def test_spawn_directory_config_deleted_outside_the_harness_root(tmp_path, monkeypatch):
    """Outside it the per-spawn directory goes, config and data (the session store) included: the config
    may hold a provider block, and the data directory is this spawn's own, not shared."""
    from lib import opencode_spawn

    layout = opencode_spawn.spawn_layout("sp-1", tmp_path / "integration")
    opencode_spawn.write_layout(layout, {"provider": {"p": {"options": {"apiKey": "k"}}}}, [])
    layout.gate_log.write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(opencode_spawn, "in_harness_root", lambda: True)
    opencode_spawn.remove_layout(layout)
    assert layout.config_file.is_file() and layout.gate_log.is_file()
    assert Path(layout.xdg["XDG_DATA_HOME"]).is_dir()
    monkeypatch.setattr(opencode_spawn, "in_harness_root", lambda: False)
    opencode_spawn.remove_layout(layout)
    assert not layout.directory.exists() and not layout.config_file.exists()
    assert not Path(layout.xdg["XDG_DATA_HOME"]).exists()


def test_skill_text_counts_toward_the_prompt_ceiling(world, monkeypatch, capsys):
    """Under OpenCode the SKILL text heads the user turn, so a ceiling above the brief and below the brief
    plus the SKILL text refuses the spawn."""
    spawner = inprocess_spawner(world, monkeypatch)
    briefs: list[str] = []
    assemble = spawner.assemble_prompt
    monkeypatch.setattr(spawner, "assemble_prompt", lambda *a, **k: briefs.append(assemble(*a, **k)) or briefs[-1])
    with pytest.raises(ZeroDivisionError):
        spawner.main(spawner_argv(world))
    brief = len(briefs[-1])
    skill = len(spawner.composed_system_prompt_text(spawner.skill_path("developer")))
    assert skill > 1000
    monkeypatch.setattr(spawner, "dispatch_prompt_ceiling_chars", lambda model: brief + skill // 2)
    capsys.readouterr()
    assert spawner.main(spawner_argv(world)) != 0 and len(spawner.launched) == 1
    assert "exceeding the" in capsys.readouterr().err
    monkeypatch.setattr(spawner, "dispatch_prompt_ceiling_chars", lambda model: brief + skill + 100)
    with pytest.raises(ZeroDivisionError):
        spawner.main(spawner_argv(world))


def test_child_subject_files_stale_child_record(tmp_path):
    """A record of another phase hash (a subject file of the phase changed since) or with a case that is not
    accepted is no record for this tree."""
    from lib import opencode_spawn
    from opencode_probe import core

    state = tmp_path / "state"
    assert "no `child` probe record" in opencode_spawn.probe_record_problem(state, pinned_version())
    write_child_record(state, suite_sha256="0" * 64)
    assert "no `child` probe record" in opencode_spawn.probe_record_problem(state, pinned_version())
    assert opencode_spawn.probe_record_problem(state, "9.9.9") is not None
    current = write_child_record(state)
    assert opencode_spawn.probe_record_problem(state, pinned_version()) is None
    subject = core.get_phase("child").subject_files
    assert {"scripts/lib/opencode_spawn.py", "scripts/lib/host_llm.py", "scripts/lib/opencode_env.py",
            "integrations/opencode/plugin/agent-gates.ts", "scripts/opencode-gate-bridge.py",
            "scripts/lib/opencode_events.py"} <= set(subject)
    current.unlink()
    write_child_record(state, status="fail")
    assert "not accepted" in opencode_spawn.probe_record_problem(state, pinned_version())


def test_probe_record_waiver_confined_to_harness(tmp_path):
    """Only an agent home inside a run root the probe harness made (`<state>/runs/root.*` carrying the harness
    marker) skips the record check; a marker elsewhere, or a root without it, does not."""
    from lib import opencode_spawn

    state = tmp_path / "state"
    root = state / "runs" / "root.a"
    (root / "home").mkdir(parents=True)
    assert opencode_spawn.harness_root_of(root / "home", state) is None
    (root / HARNESS_MARKER).write_text("x\n", encoding="utf-8")
    assert opencode_spawn.harness_root_of(root / "home", state) == root.resolve()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "home").mkdir(parents=True)
    (elsewhere / HARNESS_MARKER).write_text("x\n", encoding="utf-8")
    assert opencode_spawn.harness_root_of(elsewhere / "home", state) is None
    nested = state / "other" / "root.b"
    (nested / "home").mkdir(parents=True)
    (nested / HARNESS_MARKER).write_text("x\n", encoding="utf-8")
    assert opencode_spawn.harness_root_of(nested / "home", state) is None


# --- grants to permissions ------------------------------------------------------------


def test_grants_to_permissions_per_axis_both_directions(world):
    config = dry_config(world.spawn("developer", dry_run=True))
    top, agent = config["permissions"], agent_entries(config)
    assert top[0] == {"action": "*", "resource": "*", "effect": "deny"}
    assert not [e for e in top if e["effect"] == "allow"], "the top level allows something"
    shell = {e["resource"] for e in allows(agent, "shell")}
    assert {"ls", "ls *", "git status", "git status *"} <= shell, "the allowed shell commands are not mapped"
    assert not shell & {"*", "rm", "rm *", "curl *"}
    assert {"*", "."} <= {e["resource"] for e in allows(agent, "edit")}, "acceptEdits does not open edits of the workdir"
    assert {"*", "."} <= {e["resource"] for e in allows(agent, "read")}
    plans_denied = [e["resource"] for e in agent if e["action"] == "edit" and e["effect"] == "deny"
                    and e["resource"].endswith("/plans")]
    plans_read = [e["resource"] for e in allows(agent, "read") if e["resource"].endswith("/plans")]
    assert plans_denied and plans_read, "the plans directory is not read-only for the child"
    assert plans_denied[0] in {e["resource"] for e in allows(agent, "external_directory")} | set(plans_read)
    from lib import opencode_events as oe

    outside = {e["action"] for e in agent if e["effect"] == "allow"} - (
        {"read", "glob", "grep", "edit", "shell", "external_directory"} | set(oe.EDITOR_TOOLS))
    assert not outside, f"allowed beyond the granted axes: {outside}"


def test_read_only_set_denies_edit_limits_shell(world):
    config = dry_config(world.spawn("thinker", dry_run=True))
    agent = agent_entries(config, "thinker")
    assert not allows(agent, "edit"), "a read-only kind may edit"
    assert allows(agent, "read")
    wide = [e for e in allows(agent, "shell") if e["resource"] in ("*", "**")]
    assert not wide and allows(agent, "shell"), "the shell is not limited to the granted commands"
    assert config["permissions"][0] == {"action": "*", "resource": "*", "effect": "deny"}


def test_no_blanket_allow_or_bypass_emitted(world):
    from lib import opencode_spawn

    plans = f"{world.agent_home.resolve()}/plans/*"
    for kind in ("developer", "thinker"):
        done = world.spawn(kind, dry_run=True)
        config = dry_config(done)
        flagged = opencode_spawn.find_blanket_allow(config)
        assert all(e["action"] == "external_directory" for e in flagged), flagged
        assert plans in {e["resource"] for e in flagged}, "the plans directory is not opened by a grant"
        assert opencode_spawn.find_blanket_allow(config, opened=[e["resource"] for e in flagged]) == []
        command = done.stdout.split("=== command (not executed) ===", 1)[1].splitlines()[1]
        assert "dangerously" not in command and "bypass" not in command
    assert opencode_spawn.find_blanket_allow(
        {"permissions": [{"action": "*", "resource": "*", "effect": "allow"}]})
    assert opencode_spawn.find_blanket_allow(
        {"agents": {"a": {"permissions": [{"action": "shell", "resource": "*", "effect": "allow"}]}}})
    assert opencode_spawn.find_blanket_allow(
        {"agents": {"a": {"permissions": [{"action": "external_directory", "resource": "/*", "effect": "allow"}]}}},
        opened=["/w/*"])
    assert not opencode_spawn.find_blanket_allow(
        {"agents": {"a": {"permissions": [{"action": "external_directory", "resource": "/w/*", "effect": "allow"}]}}},
        opened=["/w/*"])
    assert not opencode_spawn.find_blanket_allow(
        {"agents": {"a": {"permissions": [{"action": "read", "resource": "*", "effect": "allow"},
                                          {"action": "shell", "resource": "*", "effect": "deny"}]}}})


def test_tools_without_probe_evidence_switched_off():
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config(
        "default", "/w", [], ["WebFetch(domain:example.org)", "mcp__srv__tool", "Bash(*)", "Read", "Bash(ls:*)"],
        ["Task(x)"], [])
    assert plan.unmapped == ["allow: WebFetch(domain:example.org)", "allow: mcp__srv__tool", "allow: Bash(*)",
                             "allow: Read"]
    assert plan.covered == ["Task(x)"]
    assert {e["action"] for e in plan.agent if e["effect"] == "allow"} <= {"read", "glob", "grep", "shell"}


def test_deny_of_a_tool_without_allow_is_covered_but_deny_of_a_mapped_tool_still_refuses():
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config("default", "/w", [], [], ["Task(x)", "Bash", "Read", "Edit"], [])
    assert plan.covered == ["Task(x)"]
    assert plan.unmapped == ["deny: Bash", "deny: Read", "deny: Edit"]


def test_deny_covered_only_when_no_emitted_allow_reaches_it():
    from lib import opencode_spawn

    denies = ["Grep", "Grep(x)", "Glob", "Glob(//w/x/**)", "WebFetch", "WebSearch", "Task(x)", "Agent",
              "mcp__srv__tool", "LS"]
    plan = opencode_spawn.permission_config("default", "/w", [], [], denies, [])
    assert plan.unmapped == ["deny: Grep", "deny: Grep(x)", "deny: Glob", "deny: Glob(//w/x/**)", "deny: LS"]
    assert plan.covered == ["WebFetch", "WebSearch", "Task(x)", "Agent", "mcp__srv__tool"]
    assert opencode_spawn._denies_a_tool_no_allow_reaches("Grep", {"read", "shell"})
    assert not opencode_spawn._denies_a_tool_no_allow_reaches("Grep", {"grep"})


def test_working_directory_paths_take_opencode_resource_forms():
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config("acceptEdits", "/w", ["/o"], ["Read(//p/q/**)"], [], ["/w/cred.txt"])
    agent = plan.agent
    inside = {(e["action"], e["resource"]) for e in agent if e["effect"] == "allow"}
    assert {("read", "*"), ("read", "."), ("edit", "*"), ("edit", ".")} <= inside
    assert ("external_directory", "/o/*") in inside and ("read", "/o") in inside
    assert ("external_directory", "/p/q/*") in inside
    denied = {(e["action"], e["resource"]) for e in agent if e["effect"] == "deny"}
    assert {(a, r) for a in opencode_spawn.CREDENTIAL_PATH_ACTIONS for r in ("cred.txt", "cred.txt/*",
                                                                             "/w/cred.txt")} <= denied
    assert not [e for e in agent if e["action"] == "external_directory" and e["effect"] == "deny"]
    assert agent[-len(plan.base) + 1:] == plan.base[1:] and plan.base[0]["effect"] == "deny"


def decide(entries: list[dict], action: str, path: str, workdir: str = "/w") -> str:
    """OpenCode's verdict on `action` at an absolute `path`, as 2.3.2 evaluates it — delegates to the production
    evaluator the gated editor itself uses (`opencode_spawn.evaluate_permission`), so these tests exercise that
    evaluator, not a copy of it."""
    from lib import opencode_spawn

    return opencode_spawn.evaluate_permission(entries, action, path, workdir)


def test_single_outside_file_grant_is_unmapped_and_opens_nothing():
    """No OpenCode entry is narrower than a directory for grep and glob (their resource is the search pattern),
    so a grant of one file outside the working directory is reported unmapped and its directory stays closed."""
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config(
        "acceptEdits", "/w", [], ["Read(//a/b/f.txt)", "Edit(//a/b/f.txt)"], [], [])
    reason = opencode_spawn.SINGLE_FILE_REASON
    assert plan.unmapped == [f"allow: Read(//a/b/f.txt) ({reason})", f"allow: Edit(//a/b/f.txt) ({reason})"]
    assert "the grep and glob resource is the search pattern" in reason
    assert plan.opened == []
    for path in ("/a/b/f.txt", "/a/b/g.txt", "/a/b/sub/h.txt"):
        for action in ("read", "glob", "grep", "edit"):
            assert decide(plan.agent, action, path) == "deny", (action, path)
    assert decide(plan.agent, "read", "/w/src/x.py") == "allow" and decide(plan.agent, "edit", "/w/src/x.py") == "allow"


def test_single_file_grant_under_a_granted_directory_is_mapped():
    """A single file whose directory a root or another grant already opens is reachable through that opening
    and keeps its entries; the regression an earlier fence caused was a granted directory refused behind a
    single-file grant of its parent."""
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config(
        "acceptEdits", "/w", ["/h/.agent/plans"], ["Read(//h/.agent/plans/p.md)", "Read(//h/.agent/config.md)"], [], [])
    assert plan.unmapped == [f"allow: Read(//h/.agent/config.md) ({opencode_spawn.SINGLE_FILE_REASON})"]
    for action in ("read", "edit"):
        assert decide(plan.agent, action, "/h/.agent/plans/p.md") == "allow", action
        assert decide(plan.agent, action, "/h/.agent/plans/sub/q.md") == "allow", action
    assert decide(plan.agent, "read", "/h/.agent/config.md") == "deny"
    assert decide(plan.agent, "read", "/h/.agent/other.md") == "deny"
    sub = opencode_spawn.permission_config("default", "/w", [], ["Read(//a/b/sub/**)", "Read(//a/b/sub/f)"], [], [])
    assert sub.unmapped == [] and decide(sub.agent, "read", "/a/b/sub/d/x") == "allow"


def test_directory_grant_opens_the_directory_and_below():
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config("default", "/w", ["/o"], ["Read(//p/q/**)"], [], [])
    for path in ("/o/f", "/o/d/e/f", "/p/q/f", "/p/q/d/f"):
        assert decide(plan.agent, "read", path) == "allow", path
        assert decide(plan.agent, "edit", path) == "deny", path
    assert decide(plan.agent, "read", "/p/r/f") == "deny" and decide(plan.agent, "read", "/etc/passwd") == "deny"


def test_credential_deny_beats_a_directory_grant():
    from lib import opencode_spawn

    plan = opencode_spawn.permission_config("acceptEdits", "/w", ["/o"], [], [], ["/o/key.txt"])
    assert decide(plan.agent, "read", "/o/other.txt") == "allow"
    for action in ("read", "edit", "glob"):
        assert decide(plan.agent, action, "/o/key.txt") == "deny", action


def test_emitted_dry_run_config_refuses_an_ungranted_outside_path(world):
    agent = agent_entries(dry_config(world.spawn("developer", dry_run=True)))
    workdir = str(world.workdir)
    assert decide(agent, "read", f"{workdir}/x.py", workdir) == "allow"
    assert decide(agent, "edit", f"{workdir}/x.py", workdir) == "allow"
    assert decide(agent, "read", "/etc/passwd", workdir) == "deny"
    assert decide(agent, "edit", "/etc/passwd", workdir) == "deny"
    assert decide(agent, "edit", f"{world.agent_home.resolve()}/plans/p.md", workdir) == "deny"


def test_two_text_events_keep_the_last():
    from lib import opencode_spawn

    events = [{"type": "text", "sessionID": "s", "part": {"text": "COMPLETED: early"}},
              {"type": "text", "sessionID": "s", "part": {"text": "INCOMPLETE: final"}}]
    stream = "\n".join(json.dumps(event) for event in events)
    assert opencode_spawn.payload_from_events(stream)["result"] == "INCOMPLETE: final"


# --- credentials ----------------------------------------------------------------------


@pytest.fixture
def credential_world(tmp_path):
    secret = tmp_path / "secret-key.txt"
    secret.write_text("k\n", encoding="utf-8")
    return World(tmp_path, credential_file=secret), secret.resolve()


def test_emitted_deny_contains_configured_credential_file(credential_world):
    scratch, secret = credential_world
    config = dry_config(scratch.spawn("developer", dry_run=True))
    named = {e["resource"] for e in config["permissions"] if e["effect"] == "deny"}
    assert str(secret) in named and f"{secret}/*" in named
    assert str(scratch.agent_home.resolve() / "opencode.local.toml") in named
    assert str(scratch.integration.resolve() / "data" / "opencode" / "auth.json") in named


def test_credential_deny_every_tool(credential_world):
    scratch, secret = credential_world
    config = dry_config(scratch.spawn("developer", dry_run=True))
    for block in (config["permissions"], agent_entries(config)):
        denied = {(e["action"], e["resource"]) for e in block if e["effect"] == "deny"}
        for action in CREDENTIAL_ACTIONS:
            assert (action, str(secret)) in denied and (action, f"{secret}/*") in denied, action
        assert ("shell", f"*{secret}*") in denied
    agent = agent_entries(config)
    last_allow = max(i for i, e in enumerate(agent) if e["effect"] == "allow")
    first_credential_deny = min(i for i, e in enumerate(agent) if e["resource"] == str(secret))
    assert first_credential_deny > last_allow, "an allow comes after the credential deny, which would win"


E13_PINNED = FIXTURES / "opencode_probe" / "e13_pinned.json"
PATH_ID_ACTIONS = {
    "root:read": ("read",), "root:glob": ("glob",), "root:edit": ("edit",), "root:write": ("edit",),
    "root:webfetch": ("webfetch",), "root:shell": ("shell",), "root:execute": ("shell",), "child-run": ("shell",),
    "subagent:task": (*CREDENTIAL_ACTIONS, "shell"),
}


def e13_pinned() -> dict:
    return json.loads(E13_PINNED.read_text(encoding="utf-8"))


def test_e13_fixture_is_the_pinned_record_where_that_record_is_present():
    """The committed extract is what the pinned mechanisms record says of E13; on a machine that holds the
    record it is compared with it, elsewhere the extract stands alone."""
    from opencode_probe import core, record

    pin = core.read_pin()
    found = record.pinned_record(core.state_dir(), pin.get("last_pass", {}).get("mechanisms"))
    if found is None:
        pytest.skip("the pinned mechanisms record is not on this machine")
    evidence = found[1]["cases"]["E13"]["evidence"]
    pinned = e13_pinned()
    assert pinned["source"]["run"] == pin["last_pass"]["mechanisms"]["run"]
    for key in ("all_refused", "grep_resource_is_pattern", "combined_shape_reached", "permission_deny_refused",
                "control_unreached", "not_applicable"):
        assert pinned[key] == evidence[key], key


def test_every_pinned_credential_path_id_is_accounted_for():
    pinned = e13_pinned()
    ids = set(pinned["combined_shape_reached"])
    refused = {i for i, v in pinned["permission_deny_refused"].items() if v is True}
    by_gate = {i for i, v in pinned["permission_deny_refused"].items() if v is False}
    assert pinned["all_refused"] is True and not any(pinned["combined_shape_reached"].values())
    assert by_gate == {"root:grep"} and pinned["grep_resource_is_pattern"] is True
    assert refused | by_gate | set(pinned["not_applicable"]) == ids
    assert refused == set(PATH_ID_ACTIONS), "a pinned path id has no mapping to the permission actions that refuse it"
    assert set(pinned["control_unreached"]) <= refused, "an id the control could not reach is not deny-refused"


def test_credential_deny_covers_the_actions_of_every_pinned_refused_id(credential_world):
    from opencode_probe.mechanisms import e13_combined_credential_deny as e13

    scratch, secret = credential_world
    config = dry_config(scratch.spawn("developer", dry_run=True))
    assert {e["action"] for e in e13.DENY} == {*CREDENTIAL_ACTIONS, "shell"}
    for block in (config["permissions"], agent_entries(config)):
        denied = {e["action"] for e in block if e["effect"] == "deny" and secret.name in e["resource"]}
        for path_id, actions in PATH_ID_ACTIONS.items():
            assert set(actions) <= denied, f"{path_id} is refused by the probe's deny set, not by this config"


def test_child_cases_follow_the_plan_definitions():
    """The child phase's four cases carry the plan's ids and K7 flags, C1 is the negative anchor, and C2 drives
    one call per pinned deny-refused id other than those it names as no permission refusal (`root:grep`,
    `root:webfetch`)."""
    from opencode_probe import core
    from opencode_probe.child import c_c1, c_c2, c_c3, c_c4

    assert [(m.CASE_ID, m.K7) for m in (c_c1, c_c2, c_c3, c_c4)] == [
        ("C1", True), ("C2", True), ("C3", False), ("C4", True)]
    assert core.get_phase("child").anchor == "C1"
    pinned = e13_pinned()["permission_deny_refused"]
    assert set(c_c2.NOT_A_PERMISSION_REFUSAL) == {"root:grep", "root:webfetch"}
    assert pinned["root:webfetch"] is True and "root:webfetch" not in c_c2.CALLS
    ids = [i for i, v in pinned.items() if v is True and i not in c_c2.NOT_A_PERMISSION_REFUSAL]
    assert set(ids) == set(c_c2.CALLS)
    turns = c_c2.scenario(ids)["models"]["m1"]
    assert len(turns) == len(ids) + 2
    assert all(len(t.get("tool_calls", [])) <= 1 for t in turns)


def test_grep_of_a_credential_is_refused_by_the_gate_not_the_deny(credential_world, tmp_path):
    """The probe's deny-only run did not refuse the built-in grep (its resource is the search pattern), so
    the spawn's refusal of a search over a credential is stage 6's gate: it refuses a grep rooted at a
    credential, and it filters a credential's blocks out of a search over a directory above one."""
    from test_opencode_gate_bridge import GREP_TEXT, _gate_log, _grep_after, _grep_before, _shim

    scratch, secret = credential_world
    assert e13_pinned()["permission_deny_refused"]["root:grep"] is False
    shim_env = {"CLAUDE_CONFIG_DIR": str(scratch.agent_home), "AGENT_OPENCODE_HOME": str(scratch.integration)}
    targets = [secret, scratch.agent_home.resolve() / "opencode.local.toml",
               scratch.integration.resolve() / "data" / "opencode" / "auth.json"]
    result = _shim(scratch.root, [_grep_before(p, f"call_{i}") for i, p in enumerate(targets)], **shim_env)
    for path, step in zip(targets, result["results"]):
        assert step["threw"] == f"deny: agent-gates credential path: {path}", path
    ok = scratch.workdir.resolve() / "a.txt"
    text = GREP_TEXT.format(ok=ok, secret=secret)
    step = _grep_after(text, ok, secret)
    step["input"]["input"]["path"] = str(secret.parent)
    filtered = _shim(scratch.root, [step], **shim_env)["results"][0]["input"]["result"]["content"][0]["text"]
    assert "SECRET-TOKEN" not in filtered and "Line 1: fine" in filtered
    assert any(e["at"] == "grep-filter" for e in _gate_log(scratch.root))


def _child_write_config(tmp_path, plan, name="child.json"):
    """A `child_config`-shaped file carrying a real `permission_config` plan's agent entries, for a real
    `editor-write` bridge call — the agent block's own key is irrelevant (`child_permission_entries` takes
    the first one), so one fixed name is enough."""
    config_path = tmp_path / name
    config_path.write_text(json.dumps({"agents": {"a": {"permissions": plan.agent}}}), encoding="utf-8")
    return config_path


def test_child_without_write_grant_cannot_edit_through_editor(tmp_path):
    """E6: a child config built with no edit grant at all (`permission_config`'s default, non-`acceptEdits`
    mode, which opens reads only) refuses an `agent_edit` through the gated editor's own write-scope
    re-check — the same evaluator `test_emitted_dry_run_config_refuses_an_ungranted_outside_path` checks at
    the unit level, now exercised through a real `editor-write` bridge call."""
    from lib import opencode_spawn
    from test_opencode_gate_bridge import _editor_write

    work = tmp_path / "work"
    work.mkdir()
    target = work / "f.txt"
    target.write_text("old\n", encoding="utf-8")
    plan = opencode_spawn.permission_config("default", str(work), [], [], [], [])
    config_path = _child_write_config(tmp_path, plan)
    result = _editor_write(tmp_path, "agent_edit", {"path": str(target), "oldString": "old", "newString": "new"},
                           cwd=work, OPENCODE_CONFIG=str(config_path))
    assert result.returncode != 0 and "ChildWriteRefused" in result.stderr, result.stderr
    assert "outside the child's own edit entries" in result.stderr, result.stderr
    assert str(target) in result.stderr, result.stderr
    assert target.read_text(encoding="utf-8") == "old\n"


def test_editor_refused_outside_write_grant_in_child(tmp_path):
    """E6: a child granted `acceptEdits` over its own workdir only refuses an `agent_edit` of a path outside
    it and outside every added directory — no grant reaches there to open it at all, so `evaluate_permission`
    denies by default rather than matching any entry."""
    from lib import opencode_spawn
    from test_opencode_gate_bridge import _editor_write

    work = tmp_path / "work"
    work.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    target = other / "f.txt"
    target.write_text("old\n", encoding="utf-8")
    plan = opencode_spawn.permission_config("acceptEdits", str(work), [], [], [], [])
    config_path = _child_write_config(tmp_path, plan)
    result = _editor_write(tmp_path, "agent_edit", {"path": str(target), "oldString": "old", "newString": "new"},
                           cwd=work, OPENCODE_CONFIG=str(config_path))
    assert result.returncode != 0 and "ChildWriteRefused" in result.stderr, result.stderr
    assert "outside the child's own edit entries" in result.stderr, result.stderr
    assert str(target) in result.stderr, result.stderr
    assert target.read_text(encoding="utf-8") == "old\n"


def test_editor_refused_on_credential_path_in_child_inside_write_grant(tmp_path):
    """E5/E6: a credential deny entry beats a directory grant that would otherwise open it — the same
    verdict `test_credential_deny_beats_a_directory_grant` checks against the evaluator alone, now exercised
    through the gated editor's own write-scope re-check and a real `editor-write` bridge call. A sibling file
    under the very same granted directory is still writable, so the refusal is the credential deny's
    ordering winning, not the directory having gone unopened."""
    from lib import opencode_spawn
    from test_opencode_gate_bridge import _editor_write

    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "key.txt"
    secret.write_text("old\n", encoding="utf-8")
    sibling = outside / "other.txt"
    sibling.write_text("old\n", encoding="utf-8")
    plan = opencode_spawn.permission_config("acceptEdits", str(work), [str(outside)], [], [], [str(secret)])
    config_path = _child_write_config(tmp_path, plan)
    result = _editor_write(tmp_path, "agent_edit", {"path": str(secret), "oldString": "old", "newString": "new"},
                           cwd=work, OPENCODE_CONFIG=str(config_path))
    assert result.returncode != 0 and "ChildWriteRefused" in result.stderr, result.stderr
    assert secret.read_text(encoding="utf-8") == "old\n"
    result = _editor_write(tmp_path, "agent_edit", {"path": str(sibling), "oldString": "old", "newString": "new"},
                           cwd=work, OPENCODE_CONFIG=str(config_path))
    assert result.returncode == 0, result.stderr
    assert sibling.read_text(encoding="utf-8") == "new\n"


def test_editor_path_refusal_reveals_nothing_of_the_target(tmp_path, monkeypatch, capsys):
    """E5: a child write-scope refusal (E6) is decided before any read of the target's content — pinned by
    watching every `open`/`os.open` call across a real, in-process `editor-write` call whose target holds a
    sentinel that must never surface in the refusal's own output."""
    import builtins
    import io

    from lib import opencode_spawn
    from test_opencode_gate_bridge import _bridge_module

    work = tmp_path / "work"
    work.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    target = other / "f.txt"
    target.write_text("TARGET-CONTENT-SENTINEL", encoding="utf-8")
    plan = opencode_spawn.permission_config("acceptEdits", str(work), [], [], [], [])
    config_path = _child_write_config(tmp_path, plan)

    opened = []
    real_open = builtins.open
    real_os_open = os.open

    def watching_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    def watching_os_open(path, *args, **kwargs):
        opened.append(str(path))
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", watching_open)
    monkeypatch.setattr(os, "open", watching_os_open)
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(tmp_path / "oc"))
    monkeypatch.setenv("OPENCODE_CONFIG", str(config_path))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"tool": "agent_edit", "cwd": str(work),
         "input": {"path": str(target), "oldString": "TARGET-CONTENT", "newString": "x"}})))
    assert _bridge_module().main(["editor-write"]) == 2
    err = capsys.readouterr().err
    assert "ChildWriteRefused" in err
    assert "TARGET-CONTENT-SENTINEL" not in err
    assert str(target) not in opened and str(target.resolve()) not in opened
    assert target.read_text(encoding="utf-8") == "TARGET-CONTENT-SENTINEL"


def test_editor_entries_are_twins_of_the_edit_entries(tmp_path):
    """Stage 20: every `edit` entry `permission_config` emits (base and agent, including credential denies)
    has a matching entry for each `EDITOR_TOOLS` id with only the action renamed, and vice versa -- the
    derived-equality bound `editor_twin_problems` checks. The write-scope-bound case: `require_child_write_scope`
    (through a real `editor-write` bridge call) still decides on the twinned plan exactly as it does on the
    `edit` entries alone -- the twin entries widen nothing a child may do."""
    from lib import opencode_events as oe
    from lib import opencode_spawn
    from test_opencode_gate_bridge import _editor_write

    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "key.txt"
    secret.write_text("old\n", encoding="utf-8")
    plan = opencode_spawn.permission_config("acceptEdits", str(work), [str(outside)], [], [], [str(secret)])
    assert hasattr(opencode_spawn, "editor_twin_problems"), "opencode_spawn must expose editor_twin_problems"
    assert opencode_spawn.editor_twin_problems(plan.base) == []
    assert opencode_spawn.editor_twin_problems(plan.agent) == []

    missing_twin = [e for e in plan.agent if e["action"] != "agent_write"]
    problems = opencode_spawn.editor_twin_problems(missing_twin)
    assert any("agent_write" in p and "missing" in p for p in problems), problems
    extra = plan.agent + [{"action": "agent_edit", "resource": "/elsewhere", "effect": "allow"}]
    assert any("no edit twin" in p for p in opencode_spawn.editor_twin_problems(extra)), extra
    # Same two keys on both sides, but the editor's own two entries come in the opposite order --
    # a position-blind set equality sees a twin for every entry and misses that the two subsequences
    # (and so the last-match-wins verdict each resolves to) are reversed relative to one another.
    reordered = [
        {"action": "edit", "resource": "a", "effect": "allow"},
        {"action": "edit", "resource": "b", "effect": "deny"},
        {"action": "agent_edit", "resource": "b", "effect": "deny"},
        {"action": "agent_edit", "resource": "a", "effect": "allow"},
    ]
    assert opencode_spawn.editor_twin_problems(reordered) != [], reordered
    # A `*`-action entry interleaved between an `edit` entry and its twin resolves the two
    # differently under last-match-wins, though a position-blind set equality sees a twin for
    # every entry -- the case method (3)'s invariant names by its exact shape.
    wildcard_interleaved = [
        {"action": "edit", "resource": "*", "effect": "allow"},
        {"action": "*", "resource": "secret/*", "effect": "deny"},
        {"action": "agent_edit", "resource": "*", "effect": "allow"},
    ]
    assert opencode_spawn.editor_twin_problems(wildcard_interleaved) != [], wildcard_interleaved

    config_path = _child_write_config(tmp_path, plan)
    editor_args = {"agent_edit": lambda path: {"path": path, "oldString": "old", "newString": "new"},
                   "agent_write": lambda path: {"path": path, "content": "new\n"}}
    for tool in oe.EDITOR_TOOLS:
        inside = work / "f.txt"
        inside.write_text("old\n", encoding="utf-8")
        result = _editor_write(tmp_path, tool, editor_args[tool](str(inside)),
                               cwd=work, OPENCODE_CONFIG=str(config_path))
        assert result.returncode == 0, (tool, result.stderr)
        assert inside.read_text(encoding="utf-8") == "new\n"

        result = _editor_write(tmp_path, tool, editor_args[tool](str(secret)),
                               cwd=work, OPENCODE_CONFIG=str(config_path))
        assert result.returncode != 0 and "ChildWriteRefused" in result.stderr, (tool, result.stderr)
        assert secret.read_text(encoding="utf-8") == "old\n"


def test_spawned_child_config_offers_the_editor(world):
    """Stage 20: a spawned child's own agent permission block carries `agent_edit`/`agent_write` allow
    entries mirroring every `edit` allow it holds -- the fix for A8's `child-grant-scope`/`child-no-write`
    legs never seeing the editor tool offered at all."""
    from lib import opencode_events as oe

    agent = agent_entries(dry_config(world.spawn("developer", dry_run=True)))
    edit_allowed = {e["resource"] for e in agent if e["action"] == "edit" and e["effect"] == "allow"}
    assert edit_allowed, "fixture must grant at least one edit allow to be a meaningful check"
    for tool in oe.EDITOR_TOOLS:
        tool_allowed = {e["resource"] for e in agent if e["action"] == tool and e["effect"] == "allow"}
        assert tool_allowed == edit_allowed, (tool, tool_allowed, edit_allowed)


def test_credential_shell_forms_denied(credential_world):
    """A shell command is matched against the deny patterns as OpenCode's wildcard does (`*` any run of
    characters, the whole command anchored), which `fnmatch` reproduces for these patterns; the probe's
    deny-only run refused `root:shell`, `root:execute` and `child-run` under the same `*<path>*` form. These
    named forms are refused by the deny entries themselves, before any resource-grant check runs (a recorded
    deviation from the plan's resource-grant route); only the opaque form, whose text does not carry the
    path, reaches the opaque-code judge (`test_opaque_credential_read_reaches_the_judge_and_is_denied`)."""
    scratch, secret = credential_world
    config = dry_config(scratch.spawn("developer", dry_run=True))
    patterns = [e["resource"] for e in agent_entries(config) if e["action"] == "shell" and e["effect"] == "deny"]
    for command in (f"cat {secret}", f"cat < {secret}", f"grep -r x {secret}", f"base64 {secret} | head",
                    f"python3 -c \"print(open('{secret}').read())\"", f"cp {secret} /tmp/x", f"head -n1 {secret}/.."):
        assert any(fnmatch.fnmatchcase(command, p) for p in patterns), command


# --- the equivalence table ------------------------------------------------------------


def claude_items() -> set[str]:
    """What a Claude child receives, read off the golden command lines: its flags and the keys of its settings."""
    items = {"brief-on-stdin"}
    for golden in sorted(GOLDEN.glob("*.cmd")):
        text = golden.read_text(encoding="utf-8")
        items |= {token for token in re.findall(r"(?<![\w'\"-])(--?[A-Za-z][\w-]*)", text.split("--settings", 1)[0])}
        # The --allowedTools argument is a rule list whose commands carry their own flags
        # (shasum -a, python3 -m); keep the flag itself but drop its argument before reading
        # the flags off the command line.
        after_settings = re.sub(r" --allowedTools '[^']*'", " --allowedTools", text.split("}}'", 1)[1])
        items |= {token for token in re.findall(r"(?<![\w'\"-])(--?[A-Za-z][\w-]*)", after_settings)}
        # The settings JSON ends at the first tool-list flag that follows it: --allowedTools when the
        # spawn carries allow rules through the CLI grant channel, else --disallowedTools directly.
        raw = re.search(r"--settings '(.*?)' --(?:allowed|disallowed)Tools", text).group(1)
        settings = json.loads(re.sub(r'(?<!")<WINDOW>(?!")', "0", raw))
        items.add("--settings")
        items |= {f"--settings.{key}" for key in settings if key != "permissions"}
        items |= {f"--settings.permissions.{key}" for key in settings["permissions"]}
    items.discard("--settings")
    return items


LINKED_ITEMS = {"--session-id", "AGENTCTL_NORM_HANDOFF", "settings.hooks.PreToolUse.resource-grant", "--resume"}
SPAWNER_ITEMS = {"credential-deny-set", "return-marker", "cost-row", "final-result-reap",
                 "env:AGENTCTL_HARNESS_SESSION_ID", "env:CLAUDE_CODE_SESSION_ID", "env:project-config-off"}


def equivalence_rows() -> list[dict]:
    return tomllib.loads(EQUIVALENCE.read_text(encoding="utf-8"))["item"]


def observed(observe: dict, seen: dict) -> bool:
    (kind, want), = observe.items()
    if kind == "argv_has":
        return want in seen["argv"]
    if kind == "argv_pair":
        return any(seen["argv"][i:i + 2] == want for i in range(len(seen["argv"])))
    if kind == "env_key":
        return want in seen["env"]
    if kind == "stdin_contains":
        return want in seen["stdin"]
    if kind == "extra_rows_contains":
        return want in (seen["extra_rows"] or "")
    if kind == "config_has":
        block = seen["config"]["permissions"] if want["where"] == "top" else agent_entries(seen["config"], want["kind"]) \
            if "kind" in want else next(iter(seen["config"]["agents"].values()))["permissions"]
        return any(all(e.get(k) == v for k, v in want.items() if k not in ("where", "kind")) for e in block)
    if kind == "env_absent":
        return want not in seen["env"]
    if kind == "project_config_off":
        from lib import opencode_events as oe

        return all(seen["env"].get(key) == value for key, value in oe.PROJECT_CONFIG_OFF.items())
    if kind == "stdout_contains":
        return want in seen["stdout"]
    if kind == "ledger_row":
        return any(all(row.get(k) == v for k, v in want.items()) for row in seen["ledger"])
    if kind == "stdin_order":
        found = [seen["stdin"].find(text) for text in want]
        return -1 not in found and found == sorted(found)
    if kind == "config_deny_suffix":
        return any(e["effect"] == "deny" and e["action"] == want["action"] and e["resource"].endswith(want["suffix"])
                   for block in (seen["config"]["permissions"], agent_entries(seen["config"])) for e in block)
    if kind == "resume_flag":
        from lib import opencode_spawn

        return want in opencode_spawn.resume_argv("developer", "stub/m1", "ses_x")
    raise AssertionError(f"unknown observable {kind}")


def test_equivalence_table_complete(world):
    rows = equivalence_rows()
    named = {row["claude"] for row in rows}
    every = claude_items() | LINKED_ITEMS | SPAWNER_ITEMS
    assert not every - named, f"items of a Claude child with no row in the equivalence table: {sorted(every - named)}"
    assert not named - every, "a row names an item no Claude child receives"
    for row in rows:
        assert row["status"] in ("mapped", "dropped"), row
        if row["status"] == "dropped":
            assert len(row.get("reason", "")) > 20 and "observe" not in row, row
        else:
            assert row.get("opencode") and row.get("observe"), row
    done = world.spawn("developer", environ={"AGENTCTL_HARNESS_SESSION_ID": "ses_parent",
                                             "CLAUDE_CODE_SESSION_ID": "cc_parent"})
    assert done.returncode == 0, done.stderr
    seen = world.opencode_record()
    assert seen is not None
    seen = {**seen, "stdout": done.stdout, "ledger": world.ledger()}
    for row in rows:
        if row["status"] == "mapped" and row.get("when") != "linked":
            assert observed(row["observe"], seen), f"no observable for {row['claude']}: {row['observe']}"


# --- the Claude host -------------------------------------------------------------------


def claude_dry_run_command(world: World, monkeypatch, capsys, kind: str, model: str, effort: str) -> str:
    """The `claude -p` command line a Claude-host spawn would run, its machine-dependent parts replaced by
    placeholders. The spawner is run in this process because a Claude-host spawn refuses a home that is not
    the login home's own config root, which a scratch world is not."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("spawn_specialist_claude_host", SPAWNER)
    spawner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(spawner)
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENTCTL_RUNTIME_HOST", raising=False)
    monkeypatch.setattr(spawner, "config_root_refusal", lambda: None)
    monkeypatch.setattr(spawner, "COST_LOG", world.home / "costs.jsonl")
    rc = spawner.main(["--kind", kind, "--plan", str(world.plan), "--done-criterion", "d",
                       "--criterion-type", "measurable", "--effort", effort, "--model", model,
                       "--workdir", str(world.workdir), "--dry-run",
                       "--allow-child-outside-project", "scratch world"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    marker = "=== command (not executed) ==="
    command = out.out[out.out.index(marker):].splitlines()[1]
    for real, placeholder in ((str(spawner.plans_dir().parent), "<AGENT_HOME>"),
                              (str(world.workdir.resolve()), "<WORKDIR>"), (str(world.workdir), "<WORKDIR>"),
                              (str(REPO), "<REPO>")):
        command = command.replace(real, placeholder)
    command = re.sub(r"--append-system-prompt-file \S+", "--append-system-prompt-file <SYSTEM_PROMPT_FILE>", command)
    command = re.sub(r"--max-budget-usd \S+", "--max-budget-usd <CAP>", command)
    return re.sub(r"\b207500\b", "<WINDOW>", command)


def test_claude_host_spawn_argv_equals_golden(world, monkeypatch, capsys):
    for kind, model, effort in (("developer", "sonnet", "low"), ("thinker", "opus", "high")):
        command = claude_dry_run_command(world, monkeypatch, capsys, kind, model, effort)
        assert command == (GOLDEN / f"{kind}.cmd").read_text(encoding="utf-8").strip(), kind


# --- a spawn linked to its parent's stage ------------------------------------------------


class OpenCodeLaunch:
    """The launch a stubbed supervisor captured; `option("--session-id")` answers with the child's own
    engine session, the only place a spawn under OpenCode carries it."""

    def __init__(self, rc, cmd, env):
        self.rc, self.cmd, self.env = rc, cmd, env

    def option(self, name: str):
        return (self.env or {}).get(OWN_ENV) if name == "--session-id" else None


def linked_scene(tmp_path, monkeypatch):
    """The linked-child scene, its spawn already made: a test that needs an environment variable set
    before the spawn builds the scene itself after setting it."""
    from test_child_contour_e2e import Scene
    from test_child_contour_gate import _Launched, _load_spawn

    class OpenCodeScene(Scene):
        def oc_env(self, **extra) -> dict:
            """What the child's own process sees under OpenCode: the spawn's launch environment (its
            own session, handoff, rows file, runtime marker) with the harness session id of the OpenCode
            session, and no Claude session id."""
            from test_child_contour_gate import _child_env

            env = _child_env(self.home, **{k: v for k, v in self.launch.env.items() if k != "HOME"})
            env.update(CLAUDE_CONFIG_DIR=str(self.agent_home), AGENT_OPENCODE_HOME=str(self.tmp / "oc-integration"),
                       AGENTCTL_HARNESS_SESSION_ID=HARNESS_SESSION, AGENTCTL_PLAN_REVIEW="1")
            env.pop("CLAUDE_CODE_SESSION_ID", None)
            for name in hook_unverifiable_env(env):
                env.pop(name)
            env.update(extra)
            return env

        def channel(self, *argv):
            return subprocess.run([sys.executable, str(SCRIPTS / "agentctl-own.py"), *argv], capture_output=True,
                                  text=True, env=self.oc_env())

        def bridge(self, name: str, data: dict):
            return subprocess.run([sys.executable, str(SCRIPTS / "opencode-gate-bridge.py"), "event", name],
                                  input=json.dumps({"cwd": str(self.venue), "sessionID": HARNESS_SESSION, **data}),
                                  capture_output=True, text=True, env=self.oc_env(), timeout=300)

        def write_through_bridge(self, path: str) -> dict:
            proc = self.bridge("tool.execute.before", {"tool": "write", "id": "call_w",
                                                       "input": {"path": path, "content": "x\n"}})
            assert proc.returncode == 0, proc.stderr
            return json.loads(proc.stdout)

        def _spawn(self):
            world = World(self.tmp / "oc", record=True, harness=False)
            for key, value in world.env.items():
                if key not in ("HOME", "CLAUDE_AGENT_HOME", "AGENTCTL_CHILD_LINKING"):
                    self.monkeypatch.setenv(key, value)
            (self.agent_home / "opencode.local.toml").write_text(
                (world.agent_home / "opencode.local.toml").read_text(encoding="utf-8"), encoding="utf-8")
            work = self.venue
            spawn = _load_spawn()
            briefs: list[str] = []
            assemble = spawn.assemble_prompt

            def recording_assemble(*args, **kwargs):
                briefs.append(assemble(*args, **kwargs))
                return briefs[-1]

            def launch(cmd, env=None, **kw):
                raise _Launched(list(cmd), dict(env or {}))

            self.monkeypatch.setattr(spawn, "assemble_prompt", recording_assemble)
            self.monkeypatch.setattr(spawn, "opencode_config_root_refusal", lambda: None)
            self.monkeypatch.setattr(spawn.proc_tree, "launch_supervised", launch)
            argv = ["--kind", "developer", "--plan", self.parent_plan, "--stage-index", "1",
                    "--done-criterion", "the stage's check passes", "--criterion-type", "measurable",
                    "--complexity", "medium", "--effort", "medium", "--runtime-host", "opencode",
                    "--session", PARENT, "--state-root", str(self.root), "--workdir", str(work)]
            try:
                launched = OpenCodeLaunch(spawn.main(argv), None, None)
            except _Launched as stub:
                launched = OpenCodeLaunch(None, stub.cmd, stub.env)
            self.oc_world = world
            return launched, (briefs[-1] if briefs else "")

    return OpenCodeScene(tmp_path, monkeypatch)


@pytest.fixture
def linked(tmp_path, monkeypatch):
    return linked_scene(tmp_path, monkeypatch)


def linked_observation(scene) -> dict:
    launch = scene.launch
    env = launch.env
    return {"argv": launch.cmd[1:], "env": env, "stdin": scene.prompt,
            "config": json.loads(Path(env["OPENCODE_CONFIG"]).read_text(encoding="utf-8")),
            "extra_rows": Path(env[EXTRA_ROWS_ENV]).read_text(encoding="utf-8")}


def test_child_links_own_contour(linked):
    launch = linked.launch
    assert Path(launch.cmd[0]).name == "opencode" and "--session-id" not in launch.cmd
    assert launch.env[OWN_ENV] == linked.own_session and launch.env[HANDOFF_ENV]
    assert "claude" not in {Path(token).name for token in launch.cmd}
    seen = linked_observation(linked)
    for row in equivalence_rows():
        if row["status"] == "mapped" and row.get("when") == "linked":
            assert observed(row["observe"], seen), f"linked: no observable for {row['claude']}"
    own_script = str(SCRIPTS / "agentctl-own.py")
    assert any(e["action"] == "shell" and e["effect"] == "allow" and own_script in e["resource"]
               for e in agent_entries(seen["config"])), "the child may not run its own channel"


def test_linked_developer_with_write_add_dir_is_not_refused(linked):
    """A linked developer's own plan directory is a write add-dir; every rule maps, the child launches and
    its config holds an edit allow inside that directory."""
    launch = linked.launch
    assert launch.rc is None and launch.cmd is not None
    assert not [r for r in linked.oc_world.ledger() if r.get("event") == "refused"]
    plan_dir = str(Path(own_plan(linked)).parent)
    assert any(e["action"] == "edit" and e["effect"] == "allow" and plan_dir in e["resource"]
               for e in agent_entries(linked_observation(linked)["config"])), plan_dir


def refuse_handoff_writes(monkeypatch) -> None:
    from agentctl import norm_handoff

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(norm_handoff, "write_record", refuse)


def test_child_left_unlinked_by_a_failed_handoff_gets_an_unlinked_childs_rules(tmp_path, monkeypatch):
    adapter = Adapter(monkeypatch, [], [])
    refuse_handoff_writes(monkeypatch)
    with pytest.raises(AssertionError, match="the spawn is not linked"):
        linked_scene(tmp_path, monkeypatch)
    assert HANDOFF_ENV not in adapter.returned["child_env"] and OWN_ENV not in adapter.returned["child_env"]
    entries = agent_entries(adapter.returned["child_config"])
    assert allows(entries, "edit"), "the scene grants the child no edit at all"
    assert not [e for e in entries if e["effect"] == "allow" and "agentctl-own.py" in e["resource"]], \
        "a child with no engine session of its own may run the own channel"


def test_rules_rebuilt_after_a_failed_handoff_are_refused_when_one_has_no_opencode_form(tmp_path, monkeypatch, capsys):
    from lib import opencode_spawn

    build, plans = opencode_spawn.permission_config, []

    def unmapped_on_rebuild(*args, **kwargs):
        plan = build(*args, **kwargs)
        plans.append(plan._replace(unmapped=["allow: WebFetch(domain:example.org)"]) if plans else plan)
        return plans[-1]

    monkeypatch.setattr(opencode_spawn, "permission_config", unmapped_on_rebuild)
    refuse_handoff_writes(monkeypatch)
    with pytest.raises(AssertionError, match=r"did not reach the launch \(rc=4\)"):
        linked_scene(tmp_path, monkeypatch)
    assert "(unmapped-grant)" in capsys.readouterr().err


def test_extra_rows_file_carries_resource_grant_hook(linked):
    rows = tomllib.loads(linked_observation(linked)["extra_rows"])
    (row,) = rows["row"]
    assert row["event"] == "PreToolUse" and row["timeout_s"] > 0
    assert Path(row["script"]).name == "hook-resource-grant-check.py" and Path(row["script"]).is_file()
    for tool in ("Bash", "Edit", "Write", "Read"):
        assert re.fullmatch(row["matcher"], tool), f"the grant check does not see {tool}"


def test_kill_switch_leaves_the_linked_opencode_child_without_the_hook_row(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCTL_RESOURCE_HOOK", "0")
    scene = linked_scene(tmp_path, monkeypatch)
    assert scene.launch.cmd is not None
    assert "hook-resource-grant-check" not in linked_observation(scene)["extra_rows"]


def test_unlinked_opencode_spawn_carries_no_hook_row(world):
    world.spawn("developer")
    seen = world.opencode_record()
    assert seen is not None
    assert "hook-resource-grant-check" not in (seen["extra_rows"] or "")


def test_opaque_credential_read_judged(linked):
    """An opaque-code call reaches the bridge as the tool `execute`, which the gates know as `Bash`, the tool
    the resource-grant row matches."""
    from lib import opencode_events as oe

    (row,) = tomllib.loads(linked_observation(linked)["extra_rows"])["row"]
    for opencode_tool in ("shell", "execute", "edit", "write", "read"):
        assert re.fullmatch(row["matcher"], oe.BUILTIN_TOOLS[opencode_tool]), opencode_tool


def hook_unverifiable_env(env) -> list:
    """The names in `env` that make the resource-grant hook hold a `python3 -c` segment unverifiable
    (its own `env_blocker` rule, read from the hook's constants)."""
    from resource_grant_hook_support import load_hook

    hook = load_hook()
    return sorted(name for name in env if name in hook.GIT_ENV_EXACT or name.startswith(hook.GIT_ENV_PREFIX)
                  or (name.startswith("PYTHON") and name not in hook.PYTHON_ENV_HARMLESS))


def judge_path_report(linked, proc) -> str:
    """Where the path to the opaque-code judge stopped: the bridge's own answer, the resource-grant
    hook's log rows (decision, reason class, reason) and the ambient variables that make the hook
    hold the code unverifiable, for a failure message."""
    rows = []
    for log in sorted(linked.tmp.rglob("*.jsonl")):
        if log.parent.name == "resource-uses":
            rows += [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    return (f"the judge was never launched. bridge stdout: {proc.stdout[-600:]!r}; "
            f"bridge stderr: {proc.stderr[-600:]!r}; hook log rows: {rows[-3:]}; "
            f"unverifiable variables in the test process's environment: {hook_unverifiable_env(os.environ)}")


def test_opaque_credential_read_reaches_the_judge_and_is_denied(linked):
    """An opaque `python3 -c` that decodes a credential path and reads it passes no deny pattern (the path is
    not in the command text), so it reaches the bridge's resource-grant row, whose opaque-code judge is one
    `agent-single-call` OpenCode process (never claude). The judge reports writes only and finds none, so the
    hook decides nothing and the bridge lets the call through to OpenCode's own rules, whose base deny (no
    shell entry matches the command) is what refuses it, as the harness's static allow-list does for Claude."""
    import base64

    secret = linked.tmp / "oc" / "secret-key.txt"
    secret.write_text("k\n", encoding="utf-8")
    encoded = base64.b64encode(str(secret).encode()).decode()
    command = f"python3 -c \"import base64; print(open(base64.b64decode('{encoded}').decode()).read())\""
    judged = json.dumps({"undeterminable": False, "effects": [], "reason": "reads one file"})
    records = linked.oc_world.records
    assert not (records / ("single-call-" + OPENCODE_RECORD)).exists()
    linked.to_planning()
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "opencode-gate-bridge.py"), "event", "tool.execute.before"],
        input=json.dumps({"cwd": str(linked.venue), "sessionID": HARNESS_SESSION, "tool": "shell",
                          "id": "call_opaque", "input": {"command": command}}),
        capture_output=True, text=True, timeout=300,
        env=linked.oc_env(AGENTCTL_ADVISOR="1", AGENTCTL_LIVE_JUDGES="1", FAKE_JUDGE_REPLY=judged))
    assert proc.returncode == 0, proc.stderr
    judge_record = records / ("single-call-" + OPENCODE_RECORD)
    assert judge_record.is_file(), judge_path_report(linked, proc)
    seen = json.loads(judge_record.read_text(encoding="utf-8"))
    assert seen["argv"][-3:-1] == ["--agent", "agent-single-call"]
    assert str(secret) not in seen["stdin"]
    assert not linked.oc_world.claude_launched()
    assert len(list(records.glob("single-call-*"))) == 1
    assert json.loads(proc.stdout)["decision"] == "allow", "the judge found no write: the hook decides nothing"
    entries = agent_entries(linked_observation(linked)["config"])
    outcome = "deny"
    for entry in entries:
        if entry["action"] in ("shell", "*") and fnmatch.fnmatchcase(command, entry["resource"]):
            outcome = entry["effect"]
    assert outcome == "deny", "no OpenCode entry refuses the opaque read once the judge leaves it undecided"


def test_child_environment_carries_no_variable_the_hook_holds_unverifiable(linked, monkeypatch):
    """The suite gate's sandbox exports PYTHONUSERBASE (and a developer's shell may export GIT_DIR); the
    hook holds opaque code unverifiable under any of them, so a scene's child environment drops them and
    the judge test builds its own world instead of inheriting the machine's."""
    monkeypatch.setenv("PYTHONUSERBASE", "/tmp/sandbox-user-base")
    monkeypatch.setenv("GIT_DIR", "/tmp/elsewhere.git")
    monkeypatch.setenv("PYTHONUTF8", "1")
    env = linked.oc_env()
    assert hook_unverifiable_env(env) == []
    assert env.get("PYTHONUTF8") == "1", "a harmless variable is left as the machine has it"


def test_opaque_code_with_an_import_path_variable_set_is_never_judged_and_stays_denied(linked):
    """With PYTHONPATH in the hook's environment the checker cannot tell what interpreter the shell will
    start, so the code is undeterminable and the judge is never launched (the suite gate's sandbox sets
    PYTHONPATH for its pytest plugin). The hook then decides nothing; the call is still refused, by OpenCode's
    own base deny, never allowed by the bridge on the strength of a judge that did not run."""
    command = "python3 -c \"print(open('/etc/hostname').read())\""
    records = linked.oc_world.records
    linked.to_planning()
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "opencode-gate-bridge.py"), "event", "tool.execute.before"],
        input=json.dumps({"cwd": str(linked.venue), "sessionID": HARNESS_SESSION, "tool": "shell",
                          "id": "call_opaque", "input": {"command": command}}),
        capture_output=True, text=True, timeout=300,
        env=linked.oc_env(AGENTCTL_ADVISOR="1", AGENTCTL_LIVE_JUDGES="1", PYTHONPATH=str(linked.tmp)))
    assert proc.returncode == 0, proc.stderr
    assert not list(records.glob("single-call-*")), "the judge ran although the import path is unknown"
    assert json.loads(proc.stdout)["decision"] == "allow"
    outcome = "deny"
    for entry in agent_entries(linked_observation(linked)["config"]):
        if entry["action"] in ("shell", "*") and fnmatch.fnmatchcase(command, entry["resource"]):
            outcome = entry["effect"]
    assert outcome == "deny", "an undecided opaque call has no OpenCode entry that refuses it"


def own_plan(linked) -> str:
    found = re.search(r"Your plan file is `([^`]+)`", linked.prompt)
    assert found, "the linked child's brief names no plan file of its own"
    return found.group(1)


GATED_PRODUCTION_PATH = "/srv/linked-child-fixture/production.py"
SCRATCH_PRODUCTION_PATH = "/tmp/linked-child-fixture/production.py"


def test_scratch_rooted_production_write_is_exempt_from_the_state_gate(linked):
    """The gate exempts any path holding `/tmp/` (agentctl/exempt_paths.py). A test whose production file lies
    under pytest's `tmp_path` therefore sees no denial wherever that directory sits under `/tmp/`, as in the
    suite gate's sandbox, so `test_opencode_linked_child_passes_state_gate` writes to a path outside it."""
    linked.to_planning()
    assert linked.write_through_bridge(SCRATCH_PRODUCTION_PATH)["decision"] == "allow"
    assert linked.write_through_bridge(GATED_PRODUCTION_PATH)["decision"] == "deny"


def test_opencode_linked_child_passes_state_gate(linked):
    """The child's writes reach the gates through the OpenCode bridge, as its own engine session: its own
    plan at PLANNING passes, a production file does not, and once its plan is approved and it executes the
    production file passes and the plan is frozen."""
    from test_child_contour_e2e import CHILD_CHECK

    plan = own_plan(linked)
    assert {"action": "edit", "resource": plan, "effect": "allow"} in agent_entries(linked_observation(linked)["config"])
    production = GATED_PRODUCTION_PATH
    linked.to_planning()
    assert linked.write_through_bridge(plan)["decision"] == "allow"
    refused = linked.write_through_bridge(production)
    assert refused["decision"] == "deny", "a linked child's production write passed at PLANNING"
    Path(plan).write_text(linked.plan_text(CHILD_CHECK), encoding="utf-8")
    linked.submit_and_review(plan)
    approved = linked.channel("approve", "--by", "agent")
    assert approved.returncode == 0 and json.loads(approved.stdout).get("ok") is True, approved.stdout[:400]
    for verb in ("partition", "next-stage"):
        assert json.loads(linked.channel(verb).stdout).get("ok") is True, verb
    assert linked.write_through_bridge(production)["decision"] == "allow", "an executing linked child cannot write"
    frozen = linked.write_through_bridge(plan)
    assert frozen["decision"] == "deny" and "replan" in frozen["reason"], frozen


def test_opencode_child_events_carry_its_own_engine_session(linked, monkeypatch):
    from lib import engine_session_binding, opencode_events as oe

    proc = linked.bridge("session.prompt", {"prompt": {"text": "go", "files": [], "agents": None, "skills": None},
                                            "messageID": "msg_1", "delivery": "steer"})
    assert proc.returncode == 0, proc.stderr
    transcripts = oe.transcripts_dir(linked.tmp / "oc-integration")
    assert (transcripts / f"{linked.own_session}.jsonl").is_file()
    assert not (transcripts / f"{HARNESS_SESSION}.jsonl").exists(), "the transcript is keyed by the harness id"
    monkeypatch.setenv("AGENT_OPENCODE_HOME", str(linked.tmp / "oc-integration"))
    found = engine_session_binding.transcript_for_session(linked.own_session)
    assert found == transcripts / f"{linked.own_session}.jsonl"


def test_opencode_child_channel_binds_the_harness_session_without_touching_the_parent(linked):
    bindings = linked.agent_home / "agentctl" / "engine-session-bindings"
    parent_binding_before = {p.name: p.read_bytes() for p in bindings.glob("*.json")} if bindings.is_dir() else {}
    linked.to_planning()
    bound = bindings / f"{HARNESS_SESSION}.json"
    assert bound.is_file(), "the child's channel recorded no binding for its OpenCode session"
    assert [e["session"] for e in json.loads(bound.read_text(encoding="utf-8"))["driven"]] == [linked.own_session]
    for name, before in parent_binding_before.items():
        assert (bindings / name).read_bytes() == before, f"the parent's binding {name} was rewritten"
    assert not (bindings / f"{linked.own_session}.json").exists()
    assert linked.parent_bytes() == linked.parent_before, "the parent's state changed under the child's channel"


# --- the host a spawn and its child resolve -----------------------------------------------


def load_spawner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("spawn_specialist_host_tests", SPAWNER)
    spawner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(spawner)
    return spawner


def test_child_env_drops_parent_session_ids_by_host():
    spawner = load_spawner()
    parent = {"TMUX_PANE": "%1", "AGENTCTL_HARNESS_SESSION_ID": "ses_p", "CLAUDE_CODE_SESSION_ID": "cc_p",
              "AGENTCTL_RUNTIME_HOST": "opencode", "KEEP": "1"}
    opencode = spawner.build_child_env(parent, 2, None, "opencode")
    assert not {"TMUX_PANE", "AGENTCTL_HARNESS_SESSION_ID", "CLAUDE_CODE_SESSION_ID"} & set(opencode)
    assert opencode["AGENTCTL_RUNTIME_HOST"] == "opencode" and opencode["KEEP"] == "1"
    claude = spawner.build_child_env(parent, 2, None, "claude")
    assert "AGENTCTL_HARNESS_SESSION_ID" not in claude and claude["CLAUDE_CODE_SESSION_ID"] == "cc_p"
    assert "AGENTCTL_RUNTIME_HOST" not in claude, "a Claude-host child inherits the OpenCode marker"
    cursor = spawner.build_child_env({**parent, "AGENTCTL_RUNTIME_HOST": "cursor"}, 2, None, "claude")
    assert cursor["AGENTCTL_RUNTIME_HOST"] == "cursor"


def test_prompt_only_assembly_leaves_no_host_marker(world, monkeypatch):
    spawner = load_spawner()
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENTCTL_RUNTIME_HOST", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    prompt = spawner.assembled_prompt(["--kind", "developer", "--plan", str(world.plan), "--done-criterion", "d",
                                       "--criterion-type", "measurable", "--effort", "medium", "--model", "stub/m1",
                                       "--workdir", str(world.workdir), "--runtime-host", "opencode",
                                       "--allow-child-outside-project", "scratch world"])
    assert "d" in prompt
    assert "AGENTCTL_RUNTIME_HOST" not in os.environ


def write_session_state(agent_home: Path, session: str, host: str) -> None:
    directory = agent_home / "agentctl" / "state"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{session}.json").write_text(json.dumps(
        {"session_id": session, "task_id": "t1", "runtime_host": host, "host_binds": []}), encoding="utf-8")


def test_bound_host_reads_the_stored_host_before_the_marker(world, monkeypatch):
    from lib import host_llm

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(world.agent_home))
    monkeypatch.delenv("AGENTCTL_HARNESS_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv(OWN_ENV, "S-claude")
    write_session_state(world.agent_home, "S-claude", "claude")
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    assert host_llm.bound_host() == "claude", "an inherited marker turned a Claude-stored session into OpenCode"
    monkeypatch.setenv(OWN_ENV, "S-opencode")
    write_session_state(world.agent_home, "S-opencode", "opencode")
    monkeypatch.delenv("AGENTCTL_RUNTIME_HOST")
    assert host_llm.bound_host() == "opencode", "an OpenCode-stored session lost its host without the marker"


def test_dry_run_redacts_a_provider_block_from_the_users_config(tmp_path):
    scratch = World(tmp_path, provider=False)
    user_config = scratch.home / ".config" / "opencode"
    user_config.mkdir(parents=True)
    (user_config / "opencode.json").write_text(json.dumps({"provider": {"p": {
        "options": {"apiKey": "sk-live-not-for-print", "baseURL": "http://127.0.0.1:1/v1"}, "models": {"m1": {}}}}}),
        encoding="utf-8")
    done = scratch.spawn("developer", dry_run=True)
    assert done.returncode == 0, done.stderr[-400:]
    assert "sk-live-not-for-print" not in done.stdout + done.stderr
    assert dry_config(done)["provider"] == {"p": "<redacted>"}


# --- a declared acceptance home ---------------------------------------------------------

def declared_world(tmp_path, monkeypatch, *, declared: bool = True, shim: str = "// gate shim\n", record: bool = True):
    """A scratch World whose agent home is declared as the acceptance home of a scratch login home that
    registers hooks and holds an installed shim; returns `(world, spawner)`, the spawner loaded on the
    world's environment with the login home pointed at the scratch one."""
    from lib import declared_home

    world = World(tmp_path, harness=False, record=record)
    login = world.home / ".claude-agent"
    for root, text in ((login, "// gate shim\n"), (world.agent_home, shim)):
        (root / "opencode" / "agent-gates").mkdir(parents=True)
        (root / "opencode" / "agent-gates" / "agent-gates.ts").write_text(text, encoding="utf-8")
        (root / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"command": "guard"}]}]}}))
    if declared:
        (login / "agentctl").mkdir()
        (login / "agentctl" / declared_home.DECLARATION_NAME).write_text(f"{world.agent_home}\n", encoding="utf-8")
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    spawner = load_spawner()
    monkeypatch.setattr(spawner, "_login_home", lambda: str(world.home))
    return world, spawner


def test_declared_acceptance_home_admitted_on_opencode(tmp_path, monkeypatch):
    from lib import opencode_spawn

    world, spawner = declared_world(tmp_path, monkeypatch)
    assert spawner.opencode_config_root_refusal() is None
    assert opencode_spawn.preflight("stub/m1") is None


def test_declared_home_without_the_installed_shim_refused_on_opencode(tmp_path, monkeypatch):
    world, spawner = declared_world(tmp_path, monkeypatch, shim="// another shim\n")
    refusal = spawner.opencode_config_root_refusal()
    assert refusal is not None and "gate shim installed under the declared home" in refusal
    (world.agent_home / "opencode" / "agent-gates" / "agent-gates.ts").unlink()
    assert "no installed gate shim" in spawner.opencode_config_root_refusal()


def test_declared_home_on_opencode_still_requires_the_probe_record(tmp_path, monkeypatch):
    world, spawner = declared_world(tmp_path, monkeypatch, record=False)
    assert spawner.opencode_config_root_refusal() is None
    assert preflight_code(world, monkeypatch) == "no-probe-record"


def test_undeclared_home_with_the_login_shim_stays_refused_on_opencode(tmp_path, monkeypatch):
    world, spawner = declared_world(tmp_path, monkeypatch, declared=False)
    assert "is none of the login home's config roots" in spawner.opencode_config_root_refusal()

