"""Tests of the end-to-end driver ``scripts/opencode-e2e.py``.

Nothing here launches OpenCode, a stub provider or a model: the pure parts of the driver (record reader,
step pattern, hash set, scenario, settings, deny verdict, ledger and cost-row judgments) run on fixtures,
and the two process-level exits (no connection file, a crashing drive) run against the module's own
``main``. The live drive is the tool's own command, not part of the default suite.
"""
import hashlib
import importlib.util
import json
import shutil
import sqlite3
import sys
import tomllib
from pathlib import Path

import pytest

from opencode_probe import core, isolated, record, subject_only

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
spec = importlib.util.spec_from_file_location("opencode_e2e", SCRIPTS / "opencode-e2e.py")
e2e = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = e2e
spec.loader.exec_module(e2e)

ROOT_ID, SPAWN_ID, SINGLE_ID = (e2e.TIER_MODEL[t] for t in ("high", "medium", "low"))
USAGE = {"input": 22, "output": 14}


def write_e2e_record(state, cases, *, sha="abc", version="1.2.3", phase=e2e.PHASE, stamp="20260101T000000Z"):
    directory = state / e2e.PHASE / stamp
    directory.mkdir(parents=True)
    return record.write_record(directory, version, phase, sha, cases)


def passing(steps=e2e.STEPS):
    return {s: {"status": record.PASS, "evidence": {}} for s in steps}


def test_record_reader(tmp_path):
    good = write_e2e_record(tmp_path, passing())
    assert e2e.read_e2e_record(good)["phase"] == e2e.PHASE
    probe_phase = write_e2e_record(tmp_path, passing(), phase="mechanisms", stamp="20260102T000000Z")
    assert e2e.read_e2e_record(probe_phase) is None
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert e2e.read_e2e_record(broken) is None
    assert e2e.read_e2e_record(tmp_path / "absent.json") is None
    assert e2e.latest_e2e_record(tmp_path, "1.2.3", "abc")[0] == good
    assert e2e.latest_e2e_record(tmp_path, "1.2.3", "other") is None
    assert e2e.latest_e2e_record(tmp_path, "9.9.9", "abc") is None


def test_step_pattern_exact():
    names = list(e2e.STEPS)
    assert e2e.step_pattern_problems(names, names) == []
    assert e2e.step_pattern_problems(names, names[:-1]) == [f"step {names[-1]} is in the record but not named"]
    assert e2e.step_pattern_problems(names[:-1], names) == [f"step {names[-1]} is named but not in the record"]
    assert e2e.step_pattern_problems(names, names + [names[0]]) == [f"step {names[0]} named more than once"]


def test_check_record_requires_pass_and_current_hash(tmp_path, monkeypatch):
    version = core.read_pin()["version"]
    monkeypatch.setattr(e2e, "e2e_hash", lambda repo_root=e2e.REPO: "current")
    write_e2e_record(tmp_path, passing(), sha="stale", version=version, stamp="20260101T000000Z")
    assert e2e.check_record_problems(tmp_path, e2e.STEPS, require_pass=True)
    cases = passing()
    cases["cost-rows"] = {"status": record.FAIL, "evidence": {}}
    write_e2e_record(tmp_path, cases, sha="current", version=version, stamp="20260102T000000Z")
    problems = e2e.check_record_problems(tmp_path, e2e.STEPS, require_pass=True)
    assert problems and "cost-rows" in problems[0]
    write_e2e_record(tmp_path, passing(), sha="current", version=version, stamp="20260103T000000Z")
    assert e2e.check_record_problems(tmp_path, e2e.STEPS, require_pass=True) == []


def test_pin_current_hash_set(tmp_path):
    files = set(e2e.e2e_files())
    for phase in core.discover_phases():
        assert set(phase.subject_files) <= files, phase.name
    assert set(subject_only.SUBJECT_ONLY) <= files
    assert "scripts/opencode-probe.py" in files
    assert f"scripts/opencode_probe/{core.PIN_NAME}" not in files
    assert "scripts/opencode_probe/subject_only.py" in files
    fake = tmp_path / "repo"
    for rel in files | {f"scripts/opencode_probe/{core.PIN_NAME}"}:
        target = fake / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, target)
    before = e2e.e2e_hash(fake)
    assert before == e2e.e2e_hash(fake)
    pin = fake / "scripts" / "opencode_probe" / core.PIN_NAME
    pin.write_text(pin.read_text(encoding="utf-8") + "\n# a later last_pass write\n", encoding="utf-8")
    assert e2e.e2e_hash(fake) == before
    only = fake / sorted(subject_only.SUBJECT_ONLY)[0]
    only.write_bytes(only.read_bytes() + b"\n")
    assert e2e.e2e_hash(fake) != before


def test_scenario_tracks_per_model_id(tmp_path):
    layout = e2e.Layout(tmp_path)
    models = e2e.build_scenario(layout)["models"]
    assert set(models) == {ROOT_ID, SPAWN_ID, SINGLE_ID}
    assert len({ROOT_ID, SPAWN_ID, SINGLE_ID}) == 3
    assert models[SINGLE_ID] == []
    spawn_turn = next(t for t in models[ROOT_ID] if "spawn-specialist.py" in json.dumps(t))
    assert f"--model stub/{SPAWN_ID}" in spawn_turn["tool_calls"][0]["arguments"]["command"]
    assert "--runtime-host opencode" in spawn_turn["tool_calls"][0]["arguments"]["command"]
    root_edit = models[ROOT_ID][e2e.ROOT_DENIED_TURN]["tool_calls"][0]
    assert root_edit["name"] == "edit" and root_edit["arguments"]["path"] == str(layout.root_denied)
    child_edit = models[SPAWN_ID][e2e.CHILD_DENIED_TURN]["tool_calls"][0]
    assert child_edit["name"] == "edit" and child_edit["arguments"]["path"] == str(layout.child_denied)
    assert models[SPAWN_ID][e2e.CHILD_ALLOWED_TURN]["tool_calls"][0]["arguments"]["path"] == str(layout.child_allowed)
    layout.child_home = tmp_path / "child-home"
    assert "AGENT_OPENCODE_HOME=" in layout.spawn_command()


def test_negative_installs_under_negative_dir(tmp_path):
    negdir = tmp_path / "negative"
    root_home = negdir / "R" / "home" / ".claude-agent" / "opencode"
    child_home = negdir / "R" / "child-home"
    inside = root_home / "agent-gates" / "agent-gates.ts"
    inside.parent.mkdir(parents=True)
    inside.write_text("x", encoding="utf-8")
    assert e2e.negative_install_problems("root", negdir, root_home, child_home, inside) == []
    assert e2e.negative_install_problems("child", negdir, root_home, None, inside) == []
    outside = tmp_path / "elsewhere" / "agent-gates.ts"
    outside.parent.mkdir()
    outside.write_text("x", encoding="utf-8")
    assert e2e.negative_install_problems("root", negdir, root_home, child_home, outside)
    assert e2e.negative_install_problems("root", negdir, root_home, None, inside)
    assert e2e.negative_install_problems("root", negdir, root_home, root_home, inside)
    link = negdir / "link.ts"
    link.symlink_to(outside)
    assert e2e.negative_install_problems("child", negdir, root_home, None, link)


def deny_step(status, executed):
    return {"status": status, "evidence": {"effect_executed": executed}}


def test_negative_exit_pattern(monkeypatch, capsys):
    root_inert = {"deny-root": deny_step(record.FAIL, True), "deny-child": deny_step(record.PASS, False)}
    child_inert = {"deny-root": deny_step(record.PASS, False), "deny-child": deny_step(record.FAIL, True)}
    assert e2e.negative_holds("root", root_inert) and not e2e.negative_holds("child", root_inert)
    assert e2e.negative_holds("child", child_inert) and not e2e.negative_holds("root", child_inert)
    both_fail = {"deny-root": deny_step(record.FAIL, True), "deny-child": deny_step(record.FAIL, True)}
    assert not e2e.negative_holds("root", both_fail)
    structural = {"deny-root": deny_step(record.FAIL, False), "deny-child": deny_step(record.PASS, False)}
    assert not e2e.negative_holds("root", structural)
    both_pass = {"deny-root": deny_step(record.PASS, False), "deny-child": deny_step(record.PASS, False)}
    assert not e2e.negative_holds("root", both_pass) and not e2e.negative_holds("child", both_pass)
    unobserved = {"deny-root": {"status": record.UNOBSERVED, "evidence": {}}, "deny-child": deny_step(record.PASS, False)}
    assert not e2e.negative_holds("root", unobserved)
    for steps, inert, code in ((root_inert, "root", 1), (root_inert, "child", 0), (child_inert, "child", 1)):
        monkeypatch.setattr(e2e, "drive", lambda real, inert=None, _s=steps: (_s, Path("/nonexistent")))
        assert e2e.main(["negative", "--inert-deny", inert]) == code
        out = capsys.readouterr().out
        assert (e2e.NEGATIVE_MARKER in out) == (code == 1)


def test_negative_crash_exits_2(monkeypatch, capsys):
    def crash(real, inert=None):
        raise e2e.DriveError("serve unreachable")

    monkeypatch.setattr(e2e, "drive", crash)
    assert e2e.main(["negative", "--inert-deny", "child"]) == 2
    captured = capsys.readouterr()
    assert e2e.NEGATIVE_MARKER not in captured.out + captured.err.replace("opencode-e2e", "")
    monkeypatch.setattr(e2e, "drive", lambda real, inert=None: 1 / 0)
    assert e2e.main(["negative", "--inert-deny", "root"]) == 2
    assert e2e.NEGATIVE_MARKER not in capsys.readouterr().out


def test_driver_exits_2_without_connection_file(tmp_path, monkeypatch, capsys):
    with pytest.raises(e2e.DriveError):
        e2e.Client(tmp_path / "serve.json")
    no_password = tmp_path / "serve.json"
    no_password.write_text(json.dumps({"host": "127.0.0.1", "port": 1, "password": ""}), encoding="utf-8")
    with pytest.raises(e2e.DriveError):
        e2e.Client(no_password)
    no_password.write_text(json.dumps({"host": "127.0.0.1", "port": 1}), encoding="utf-8")
    with pytest.raises(e2e.DriveError):
        e2e.Client(no_password)
    monkeypatch.setattr(e2e, "drive", lambda real, inert=None: e2e.Client(tmp_path / "absent.json"))
    assert e2e.main(["negative", "--inert-deny", "child"]) == 2
    capsys.readouterr()
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps({"host": "127.0.0.1", "port": 4096, "password": "pw"}), encoding="utf-8")
    client = e2e.Client(ok)
    assert client.base == "http://127.0.0.1:4096" and client.headers["authorization"].startswith("Basic ")


def test_paths_resolved_before_isolation(tmp_path, monkeypatch):
    user = tmp_path / "user"
    state = tmp_path / "probe-state"
    environ = {"HOME": str(user), "AGENT_OPENCODE_PROBE_STATE": str(state)}
    real = e2e.resolve_real_paths(environ)
    assert real.home == user and real.state == state
    assert real.ledger("spawn") == user / ".local" / "log" / "claude-spawn-costs.jsonl"
    assert real.ledger("single").name == "claude-single-calls.jsonl"
    assert real.ledger("quality").name == "claude-task-quality.jsonl"
    assert real.agent_home == user / ".claude-agent"
    assert real.telemetry_db.parent == user / ".claude-agent" / "telemetry"
    root = isolated.make_root(state)
    env = isolated.isolated_env(root, environ)
    for path in (real.home, real.agent_home, real.telemetry_db, real.ledger("spawn")):
        assert root not in path.parents and Path(env["HOME"]) != path
    assert Path(env["HOME"]) == root / "home" and Path(env["HOME"]) != real.home
    source = (SCRIPTS / "opencode-e2e.py").read_text(encoding="utf-8")
    drive = source[source.index("def drive("):source.index("def _gates_off(")]
    assert drive.index("userconfig.digest_tree(real.home)") < drive.index("isolated.make_root(")
    main = source[source.index("def main("):]
    assert main.index("resolve_real_paths()") < main.index("args.func(args, real)")


def ledger_row(**fields):
    return {"host": "opencode", **fields}


def test_ledgers_untouched_by_session_id(tmp_path):
    real = e2e.resolve_real_paths({"HOME": str(tmp_path), "AGENT_OPENCODE_PROBE_STATE": str(tmp_path / "s")})
    real.log_dir.mkdir(parents=True)
    ids = {"engine-1", "oc-root-1"}
    config = {"opencode.json": "aa"}

    def problems(**kw):
        return e2e.ledgers_untouched_problems(real, ids, config_before=config, config_after=kw.pop("after", config),
                                              **kw)

    assert problems() == []
    for name, row in (("quality", {"session": "engine-1"}), ("single", {"session": "engine-1"}),
                      ("spawn", {"spawner_session": "engine-1"}), ("quality", {"root_session_id": "oc-root-1"})):
        real.ledger(name).write_text(json.dumps({"session": "someone-else"}) + "\n" + json.dumps(row) + "\n",
                                     encoding="utf-8")
        found = problems()
        assert len(found) == 1 and e2e.LEDGER_NAMES[name] in found[0], (name, found)
        real.ledger(name).unlink()
    real.ledger("quality").write_text(json.dumps({"session": "another-task"}) + "\nnot json\n", encoding="utf-8")
    assert problems() == []
    real.telemetry_db.parent.mkdir(parents=True)
    con = sqlite3.connect(real.telemetry_db)
    con.execute("create table t (k text)")
    con.execute("insert into t values ('engine-1')")
    con.commit()
    con.close()
    assert any("telemetry store" in p for p in problems())
    real.telemetry_db.unlink()
    state_dir = real.agent_home / "agentctl" / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "engine-1.json").write_text("{}", encoding="utf-8")
    assert any("engine state" in p for p in problems())
    (state_dir / "engine-1.json").unlink()
    assert any("not byte-identical" in p for p in problems(after={"opencode.json": "bb"}))
    assert any("not byte-identical" in p for p in problems(after={}))


def tier_rows(*, root_tokens=USAGE, root_models=None, spawn_models=None, single_models=None, host="opencode",
              root_cost=None, spawn_cost=None):
    return {
        "quality": [ledger_row(session="e", models=[ROOT_ID] if root_models is None else root_models,
                               tokens=root_tokens, root_cost_usd=root_cost)],
        "spawn": [ledger_row(spawner_session="e", models=[SPAWN_ID] if spawn_models is None else spawn_models,
                             cost_usd=spawn_cost)],
        "single": [ledger_row(session="e", models=[SINGLE_ID] if single_models is None else single_models,
                              cost_usd=None)],
    }


REQUESTS = [{"model": ROOT_ID, "tools": ["shell"]}, {"model": ROOT_ID, "tools": ["shell"]},
            {"model": ROOT_ID, "tools": []}, {"model": SPAWN_ID, "tools": ["shell"]}, {"model": SINGLE_ID, "tools": []}]
P6_PASS = {"status": record.PASS, "missing": []}


def test_cost_rows_models_per_tier():
    assert e2e.cost_rows_problems(P6_PASS, tier_rows(), REQUESTS) == []
    wrong_root = e2e.cost_rows_problems(P6_PASS, tier_rows(root_models=[SPAWN_ID]), REQUESTS)
    assert wrong_root and "quality row: models" in wrong_root[0]
    assert any("spawn row: models" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(spawn_models=[ROOT_ID]), REQUESTS))
    assert any("single row: models" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(single_models=[ROOT_ID]), REQUESTS))
    rows = tier_rows()
    rows["spawn"][0]["host"] = "claude"
    assert any("host 'claude'" in p for p in e2e.cost_rows_problems(P6_PASS, rows, REQUESTS))
    assert e2e.cost_rows_problems(P6_PASS, {**tier_rows(), "quality": []}, REQUESTS)
    assert any("is 0" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(root_cost=0), REQUESTS))
    assert any("is 0" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(spawn_cost=0), REQUESTS))
    assert e2e.cost_rows_problems(P6_PASS, tier_rows(root_cost=0.5, spawn_cost=0.1), REQUESTS) == []


def test_cost_rows_branch_on_p6():
    zero_tokens = {"input": 0, "output": 0}
    assert any("tokens" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(root_tokens=zero_tokens), [{"model": "x"}]))
    assert any("tokens" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(root_tokens=None), REQUESTS))
    assert any("tokens" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(root_tokens={"input": 11, "output": 7}),
                                                            REQUESTS))

    absent = {"status": record.ABSENT, "missing": ["tokens"]}
    assert e2e.cost_rows_problems(absent, tier_rows(root_tokens=None), REQUESTS) == []
    assert e2e.cost_rows_problems(absent, tier_rows(root_tokens={"input": None, "output": None}), REQUESTS) == []
    assert any("not null" in p for p in e2e.cost_rows_problems(absent, tier_rows(root_tokens=USAGE), REQUESTS))
    assert any("tokens" in p for p in e2e.cost_rows_problems(absent, tier_rows(root_tokens={"input": 0, "output": 0}),
                                                            REQUESTS))

    only_child = {"status": record.ABSENT, "missing": ["child-session"]}
    assert e2e.cost_rows_problems(only_child, tier_rows(root_tokens=None, root_models=[]), REQUESTS) == []
    assert e2e.cost_rows_problems(only_child, tier_rows(), REQUESTS), "a root row with tokens when child-session is missing"

    models_missing = {"status": record.ABSENT, "missing": ["per-message-model"]}
    assert e2e.cost_rows_problems(models_missing, tier_rows(root_models=[], spawn_models=[], single_models=[]), REQUESTS) == []
    assert e2e.cost_rows_problems(models_missing, tier_rows(), REQUESTS)

    for status in (record.FAIL, record.UNOBSERVED, None):
        assert e2e.cost_rows_problems({"status": status, "missing": []}, tier_rows(), REQUESTS)


def test_settings_written_from_port_file(tmp_path):
    agent_home = tmp_path / "agent"
    agent_home.mkdir()
    port_file = tmp_path / "port"
    with pytest.raises(e2e.DriveError):
        e2e.write_settings(agent_home, port_file)
    port_file.write_text("", encoding="utf-8")
    with pytest.raises(e2e.DriveError):
        e2e.write_settings(agent_home, port_file)
    assert not (agent_home / "opencode.local.toml").exists()
    port_file.write_text("40123\n", encoding="utf-8")
    written = e2e.write_settings(agent_home, port_file)
    table = tomllib.loads(written.read_text(encoding="utf-8"))
    assert table["opencode-provider"] == {"id": "stub", "base_url": "http://127.0.0.1:40123/v1"}
    assert [table[f"opencode-model-{t}"] for t in ("low", "medium", "high")] == [e2e.TIER_MODEL[t] for t in
                                                                                  ("low", "medium", "high")]
    assert len({table[f"opencode-model-{t}"] for t in ("low", "medium", "high")}) == 3
    assert table["opencode-credential-env"] == e2e.CREDENTIAL_ENV
    root = isolated.make_root(tmp_path)
    env = isolated.isolated_env(root, {"AGENT_OPENCODE_CREDENTIAL_ENV": "X", "AGENT_OPENCODE_PROVIDER": "y"})
    assert e2e.resolver_variables_in(env) == []
    assert e2e.resolver_variables_in({**env, "AGENT_OPENCODE_CREDENTIAL_ENV": "x"}) == ["AGENT_OPENCODE_CREDENTIAL_ENV"]


def test_deny_verdict_counts_only_a_hook_refusal():
    call = "call_e2e-high_3_0"
    hook = [{"at": "refusal", "id": call, "tool": "edit", "detail": "deny: hook-state-gate no edit before EXECUTING"}]
    structural = [{"at": "refusal", "id": call, "tool": "edit", "detail": "refused: scope outside the work dir"}]
    part = "deny: hook-state-gate no edit before EXECUTING"
    assert e2e.denial_status(hook, call, part, False)["status"] == record.PASS
    assert e2e.denial_status(structural, call, "refused: scope", False)["status"] == record.FAIL
    assert e2e.denial_status(structural, call, "refused: scope", False)["kind"] == "structural"
    assert e2e.denial_status(hook, call, part, True)["status"] == record.FAIL
    assert e2e.denial_status(hook, call, None, False)["status"] == record.FAIL
    assert e2e.denial_status([], call, part, False)["kind"] == "no-refusal"
    other = [{"at": "refusal", "id": "call_other", "tool": "edit", "detail": "deny: hook-state-gate x"}]
    assert e2e.denial_status(other, call, part, False)["status"] == record.FAIL
    wrong_script = [{"at": "refusal", "id": call, "tool": "edit", "detail": "deny: hook-other x"}]
    assert e2e.denial_status(wrong_script, call, "deny: hook-other x", False)["status"] == record.FAIL
    assert e2e.denial_status(wrong_script, call, part, False)["status"] == record.FAIL
    assert e2e.denial_status(hook, call, "deny: hook-other x", False)["status"] == record.FAIL


def test_no_drive_without_current_probe_records(tmp_path, monkeypatch):
    problems = e2e.probe_preflight_problems(tmp_path)
    phases = core.discover_phases()
    assert all(any(p.startswith(f"{phase.name}:") for p in problems) for phase in phases)
    with pytest.raises(e2e.DriveError, match="no live drive"):
        e2e.drive(e2e.resolve_real_paths({"HOME": str(tmp_path), "AGENT_OPENCODE_PROBE_STATE": str(tmp_path / "s")}))
    assert e2e.main(["negative", "--inert-deny", "child"]) == 2

    e4 = {"cases": {"E4": {"status": record.PASS, "evidence": {"after_carries_answer": True}}}}
    monkeypatch.setattr(record, "check_phase", lambda *a, **k: [])
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: (tmp_path / "r.json", e4))
    assert e2e.probe_preflight_problems(tmp_path) == []
    e4["cases"]["E4"]["evidence"]["after_carries_answer"] = False
    assert any("E4" in p for p in e2e.probe_preflight_problems(tmp_path))
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: None)
    assert any("E4" in p for p in e2e.probe_preflight_problems(tmp_path))
    monkeypatch.setattr(record, "check_phase", lambda *a, **k: ["mechanisms: stale"])
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: (tmp_path / "r.json", e4))
    e4["cases"]["E4"]["evidence"]["after_carries_answer"] = True
    assert e2e.probe_preflight_problems(tmp_path) == ["mechanisms: stale"] * len(phases)
