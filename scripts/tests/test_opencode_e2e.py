"""Tests of the end-to-end driver ``scripts/opencode-e2e.py``.

Nothing here launches OpenCode, a stub provider or a model: the pure parts of the driver (record reader,
step pattern, hash set, scenario, settings, deny verdict, ledger and cost-row judgments) run on fixtures,
and the two process-level exits (no connection file, a crashing drive) run against the module's own
``main``. The live drive is the tool's own command, not part of the default suite.
"""
import dataclasses
import hashlib
import importlib.util
import inspect
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from agentctl import answer_ledger, norm_handoff
from opencode_probe import core, coverage, isolated, record, subject_only
from test_opencode_probe import run_behind_fake_box

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent
spec = importlib.util.spec_from_file_location("opencode_e2e", SCRIPTS / "opencode-e2e.py")
e2e = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = e2e
spec.loader.exec_module(e2e)

ROOT_ID, SINGLE_ID, SPAWN_ID = (e2e.TIER_MODEL[t] for t in ("high", "medium", "low"))
USAGE = {"input": 22, "output": 14}


@pytest.fixture(autouse=True)
def own_world(tmp_path, monkeypatch):
    """HOME and the probe state dir of every test are fresh dirs under ``tmp_path``: no test reads the user's
    probe records, binary or ledgers."""
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path / "user-probe-state"))


def planted_layout(tmp_path, **kwargs):
    """A layout whose files are planted: the scripted turns carry the text of the plan the run presents."""
    layout = e2e.Layout(tmp_path, **kwargs)
    e2e.plant_files(layout)
    return layout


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


def copied_hash_set(tmp_path):
    """A tree under tmp_path holding a copy of every file the e2e hash reads, and the pin."""
    fake = tmp_path / "repo"
    for rel in {*e2e.e2e_files(), f"scripts/opencode_probe/{core.PIN_NAME}"}:
        target = fake / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, target)
    return fake


def test_pin_current_hash_set(tmp_path):
    files = set(e2e.e2e_files())
    for phase in core.discover_phases():
        assert set(phase.subject_files) <= files, phase.name
    assert set(subject_only.SUBJECT_ONLY) <= files
    assert "scripts/opencode-probe.py" in files
    assert f"scripts/opencode_probe/{core.PIN_NAME}" not in files
    assert "scripts/opencode_probe/subject_only.py" in files
    fake = copied_hash_set(tmp_path)
    before = e2e.e2e_hash(fake)
    assert before == e2e.e2e_hash(fake)
    pin = fake / "scripts" / "opencode_probe" / core.PIN_NAME
    pin.write_text(pin.read_text(encoding="utf-8") + "\n# a later last_pass write\n", encoding="utf-8")
    assert e2e.e2e_hash(fake) == before


def test_each_subject_file_stales_the_phases_that_list_it_and_no_other(tmp_path):
    fake = copied_hash_set(tmp_path)
    probe = fake / "scripts" / "opencode_probe"
    phases = core.discover_phases(probe)
    before = {phase.name: core.phase_hash(phase, probe) for phase in phases}
    e2e_before = e2e.e2e_hash(fake)
    for rel in sorted(set(subject_only.SUBJECT_ONLY).union(*(phase.subject_files for phase in phases))):
        path = fake / rel
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        moved = {phase.name for phase in phases if core.phase_hash(phase, probe) != before[phase.name]}
        assert moved == {phase.name for phase in phases if rel in phase.subject_files}, rel
        assert e2e.e2e_hash(fake) != e2e_before, rel
        path.write_bytes(original)


@pytest.mark.parametrize("rel", sorted(subject_only.SUBJECT_ONLY))
def test_subject_only_file_is_covered_and_names_what_checks_it(rel, monkeypatch):
    monkeypatch.setattr(coverage, "changed_files", lambda since, until: [rel])
    assert coverage.uncovered("a", "b") == []
    reason = subject_only.SUBJECT_ONLY[rel]
    modules = re.findall(r"test_\w+\.py", reason)
    assert modules or reason in (subject_only.E2E, subject_only.NO_BRANCH), reason
    for module in modules:
        assert (REPO / "scripts" / "tests" / module).is_file(), module


def test_resolution_ask_carries_the_marker_in_an_option_and_resolve_needs_no_escape(tmp_path):
    from agentctl import state
    from lib import transcript_turns

    steps = dict(e2e.root_steps(planted_layout(tmp_path)))
    ask = steps["resolution-question"]["tool_calls"][0]["arguments"]
    assert transcript_turns.has_marker_option(ask, state.RESOLUTION_ASK_MARKER)
    assert state.RESOLUTION_ASK_MARKER not in ask["questions"][0]["question"]
    resolve = steps["resolve"]["tool_calls"][0]["arguments"]["command"]
    assert "--resolution-ask-unverifiable" not in resolve


def test_scenario_tracks_per_model_id(tmp_path):
    layout = planted_layout(tmp_path)
    models = e2e.build_scenario(layout)["models"]
    assert set(models) == {ROOT_ID, SPAWN_ID, SINGLE_ID}
    assert len({ROOT_ID, SPAWN_ID, SINGLE_ID}) == 3
    assert models[SINGLE_ID] == e2e.judge_turns("medium")
    assert models[SINGLE_ID][-1] == e2e.ACCEPTANCE_REPLY
    assert models[SINGLE_ID][:-1] == [e2e.LINK_REPLY] * e2e.GROUNDING_JUDGE_CALLS
    assert e2e.judge_turns("low") == []
    assert models[SPAWN_ID] == e2e.child_turns(layout) + [e2e.MARKER_REPLY]
    assert e2e.GROUNDING_JUDGE_CALLS == e2e.PLAN_TEXT.replace("{stages}", e2e.STAGES).count("[stage.principle]") == 2
    spawn_turn = next(t for t in models[ROOT_ID] if "spawn-specialist.py" in json.dumps(t))
    assert f"--model stub/{SPAWN_ID}" in spawn_turn["tool_calls"][0]["arguments"]["command"]
    assert "--runtime-host opencode" in spawn_turn["tool_calls"][0]["arguments"]["command"]
    root_edit = models[ROOT_ID][e2e.root_turn_index(layout, e2e.ROOT_DENIED_TAG)]["tool_calls"][0]
    assert root_edit["name"] == "edit" and root_edit["arguments"]["path"] == str(layout.root_denied)
    child_edit = models[SPAWN_ID][e2e.CHILD_DENIED_TURN]["tool_calls"][0]
    assert child_edit["name"] == "edit" and child_edit["arguments"]["path"] == str(layout.child_denied)
    assert models[SPAWN_ID][e2e.CHILD_ALLOWED_TURN]["tool_calls"][0]["arguments"]["path"] == str(layout.child_allowed)


def test_edit_targets_are_gated_production_files(tmp_path):
    from agentctl import exempt_paths
    layout = e2e.Layout(tmp_path)
    for target in (layout.root_denied, layout.root_allowed, layout.child_denied, layout.child_allowed):
        assert exempt_paths.is_production_file(str(target)), target


def test_spawn_command_carries_no_environment_prefix(tmp_path):
    command = e2e.Layout(tmp_path).spawn_command()
    assert command.startswith("python3 ")
    assert "AGENT_OPENCODE" not in command
    assert f"--stage-index {e2e.CHILD_STAGE}" in command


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


def test_negative_exit_pattern(tmp_path, monkeypatch, capsys):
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
        run_root = tmp_path / f"negative-{inert}-{code}" / "runs" / "root.1"
        run_root.mkdir(parents=True)
        monkeypatch.setattr(e2e, "drive", lambda real, inert=None, _s=steps, _r=run_root: (_s, _r))
        assert e2e.main(["negative", "--inert-deny", inert]) == code
        out = capsys.readouterr().out
        assert (e2e.NEGATIVE_MARKER in out) == (code == 1)
        written = json.loads((run_root.parent.parent / "evidence.json").read_text(encoding="utf-8"))
        assert written["inert"] == inert and written["steps"] == steps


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
    drive = source[source.index("def drive("):source.index("def drive_in_root(")]
    assert drive.index("userconfig.digest_tree(real.home)") < drive.index("isolated.make_root(")
    main = source[source.index("def main("):]
    assert main.index("resolve_real_paths()") < main.index("args.func(args, real)")


def test_run_and_negative_enter_the_box_before_resolving_paths(tmp_path):
    script = SCRIPTS / "opencode-e2e.py"
    for args in (["run", "--require-live"], ["negative", "--inert-deny", "root"]):
        done, calls, launched = run_behind_fake_box(tmp_path, script, args)
        assert done.returncode == 0, done.stderr
        assert calls and calls[-1][-len(args) - 2:] == [sys.executable, str(script), *args], calls
        assert not launched.exists()
        assert list((tmp_path / "state" / "e2e").iterdir()) == []

    done, calls, _ = run_behind_fake_box(tmp_path, script, ["check-record", "--require-pass"])
    assert calls == [] and done.returncode == 1, done.stderr
    source = script.read_text(encoding="utf-8")
    entry = source[source.index('if __name__ == "__main__":'):]
    assert entry.index("isolated.enter_box(sys.argv)") < entry.index("main()")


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
        "quality": [ledger_row(session="e", models=[qualified(ROOT_ID)] if root_models is None else root_models,
                               tokens=root_tokens, root_cost_usd=root_cost)],
        "spawn": [ledger_row(spawner_session="e", models=[qualified(SPAWN_ID)] if spawn_models is None else spawn_models,
                             cost_usd=spawn_cost)],
        "single": [ledger_row(session="e", models=[qualified(SINGLE_ID)] if single_models is None else single_models,
                              cost_usd=None)],
    }


def qualified(model_id):
    return f"{e2e.STUB_ID}/{model_id}"


REQUESTS = [{"model": ROOT_ID, "tools": ["shell"]}, {"model": ROOT_ID, "tools": ["shell"]},
            {"model": ROOT_ID, "tools": []}, {"model": SPAWN_ID, "tools": ["shell"]}, {"model": SINGLE_ID, "tools": ["skill"]},
            {"model": SINGLE_ID, "tools": []}]
P6_PASS = {"status": record.PASS, "missing": []}


def test_quality_row_holds_only_the_turns_up_to_the_resolve(tmp_path):
    layout = planted_layout(tmp_path)
    turns = e2e.root_turns_through_resolve(layout)
    steps = [tag for tag, _ in e2e.root_steps(layout)]
    assert steps[turns - 1] == "resolve" and steps[turns:] == ["done"]
    requests = [{"model": ROOT_ID, "tools": ["shell"]}] * (turns + 1)
    held = {"input": e2e.STUB_INPUT_TOKENS * turns, "output": e2e.STUB_OUTPUT_TOKENS * turns}
    assert e2e.cost_rows_problems(P6_PASS, tier_rows(root_tokens=held), requests, root_turns=turns) == []
    assert any("tokens" in p for p in e2e.cost_rows_problems(P6_PASS, tier_rows(root_tokens=held), requests))


def test_cost_rows_step_keeps_the_rows_it_read_as_stored():
    root_tokens = {"input": e2e.STUB_INPUT_TOKENS * 2, "output": e2e.STUB_OUTPUT_TOKENS * 2}
    rows = tier_rows(root_tokens=root_tokens, root_cost=0.25, spawn_cost=0.5)
    rows["single"][0]["tokens"] = {"input": None, "output": None}
    rows["single"][0]["user_note"] = "not a judged field"
    step = e2e.cost_rows_step(P6_PASS, rows, REQUESTS, e2e.expected_calls(1, True, 1), root_turns=2)
    assert step["status"] == record.PASS, step["evidence"]["problems"]
    evidence = step["evidence"]
    assert evidence["ledger_rows"] == [
        {"ledger": e2e.LEDGER_NAMES["spawn"], "tier": "low", "host": "opencode", "models": [qualified(SPAWN_ID)],
         "cost_usd": 0.5},
        {"ledger": e2e.LEDGER_NAMES["single"], "tier": "medium", "host": "opencode", "models": [qualified(SINGLE_ID)],
         "tokens": {"input": None, "output": None}, "cost_usd": None},
        {"ledger": e2e.LEDGER_NAMES["quality"], "tier": "high", "host": "opencode", "models": [qualified(ROOT_ID)],
         "tokens": root_tokens, "root_cost_usd": 0.25}]
    assert evidence["root_turns"] == {
        "model": ROOT_ID, "requests_with_tools": 2, "counted": 2,
        "usage_per_turn": {"input": e2e.STUB_INPUT_TOKENS, "output": e2e.STUB_OUTPUT_TOKENS},
        "expected_tokens": root_tokens}
    assert evidence["rows"] == {"quality": 1, "spawn": 1, "single": 1}


def test_cost_rows_evidence_shows_a_null_token_field_and_a_failing_row():
    rows = tier_rows(root_tokens=None, root_models=[])
    step = e2e.cost_rows_step(P6_PASS, rows, REQUESTS, e2e.expected_calls(1, True, 1))
    assert step["status"] == record.FAIL and step["evidence"]["problems"]
    quality = next(r for r in step["evidence"]["ledger_rows"] if r["ledger"] == e2e.LEDGER_NAMES["quality"])
    assert quality["tokens"] is None and "tokens" in quality and quality["tier"] is None


def test_cost_rows_models_per_tier():
    assert e2e.cost_rows_problems(P6_PASS, tier_rows(), REQUESTS) == []
    for kind, field_, bare in (("quality", "root_models", ROOT_ID), ("spawn", "spawn_models", SPAWN_ID),
                               ("single", "single_models", SINGLE_ID)):
        problems = e2e.cost_rows_problems(P6_PASS, tier_rows(**{field_: [bare]}), REQUESTS)
        assert any(f"{kind} row: models" in p for p in problems), f"a bare id on a {kind} row passes"
    for kind, field_, bare in (("quality", "root_models", ROOT_ID), ("spawn", "spawn_models", SPAWN_ID),
                               ("single", "single_models", SINGLE_ID)):
        other_provider = e2e.cost_rows_problems(P6_PASS, tier_rows(**{field_: [f"other/{bare}"]}), REQUESTS)
        assert any(f"{kind} row: models" in p for p in other_provider), f"a wrong provider on a {kind} row passes"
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


def test_the_runs_agent_home_resolves_a_specialization_the_way_the_spawner_looks_it_up(tmp_path):
    home = tmp_path / "agent"
    (home / "skills" / "specializations" / "developer").mkdir(parents=True)
    (home / "skills" / "specializations" / "developer" / "SKILL.md").write_text("x", encoding="utf-8")
    (home / "skills" / "specializations" / "_shared").mkdir()
    (home / "skills" / "tracker-management").mkdir()
    placed = e2e.install_specialization_skills(home)
    assert placed == ["_shared", "developer"]
    assert (home / "skills" / "developer" / "SKILL.md").read_text(encoding="utf-8") == "x"
    assert not (home / "skills" / "developer").is_symlink()
    assert e2e.install_specialization_skills(home) == []
    assert e2e.install_specialization_skills(tmp_path / "empty") == []


def test_single_calls_are_the_skill_only_tool_carrying_requests_of_the_judge_tiers():
    assert e2e.single_call_requests(REQUESTS) == [{"model": SINGLE_ID, "tools": ["skill"]}]
    low_judge = {"model": SPAWN_ID, "tools": ["skill"]}
    child = {"model": SPAWN_ID, "tools": ["edit", "shell", "skill"]}
    assert e2e.single_call_requests(REQUESTS + [low_judge, child]) == [REQUESTS[4], low_judge]
    rows = tier_rows()
    rows["single"] = rows["single"] * 1 + [{**rows["single"][0], "models": [qualified(SPAWN_ID)], "session": "f"}]
    assert e2e.cost_rows_problems(P6_PASS, rows, REQUESTS + [low_judge], e2e.expected_calls(1, True, 2)) == []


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
    hook = [{"at": "refusal", "id": call, "tool": "edit", "detail": "deny: hook-state-gate.py no edit before EXECUTING"}]
    structural = [{"at": "refusal", "id": call, "tool": "edit", "detail": "refused: scope outside the work dir"}]
    part = "deny: hook-state-gate.py no edit before EXECUTING"
    assert e2e.denial_status(hook, call, part, False)["status"] == record.PASS
    assert e2e.denial_status(structural, call, "refused: scope", False)["status"] == record.FAIL
    assert e2e.denial_status(structural, call, "refused: scope", False)["kind"] == "structural"
    assert e2e.denial_status(hook, call, part, True)["status"] == record.FAIL
    assert e2e.denial_status(hook, call, None, False)["status"] == record.FAIL
    assert e2e.denial_status([], call, part, False)["kind"] == "no-refusal"
    other = [{"at": "refusal", "id": "call_other", "tool": "edit", "detail": "deny: hook-state-gate.py x"}]
    assert e2e.denial_status(other, call, part, False)["status"] == record.FAIL
    wrong_script = [{"at": "refusal", "id": call, "tool": "edit", "detail": "deny: hook-other x"}]
    assert e2e.denial_status(wrong_script, call, "deny: hook-other x", False)["status"] == record.FAIL
    assert e2e.denial_status(wrong_script, call, part, False)["status"] == record.FAIL
    assert e2e.denial_status(hook, call, "deny: hook-other x", False)["status"] == record.FAIL


def test_no_drive_without_current_probe_records(tmp_path, monkeypatch, capsys):
    phases = core.discover_phases()
    state = tmp_path / "user-probe-state"
    state.mkdir()
    assert state == e2e.resolve_real_paths().state
    problems = e2e.probe_preflight_problems(state)
    assert all(any(p.startswith(f"{phase.name}:") for p in problems) for phase in phases)
    with pytest.raises(e2e.NotLive, match="no live drive"):
        e2e.drive(e2e.resolve_real_paths())
    assert e2e.main(["run", "--require-live"]) == 2
    assert "no live drive before the probe records are current" in capsys.readouterr().err
    assert e2e.main(["run"]) == 3
    assert e2e.main(["negative", "--inert-deny", "child"]) == 2
    assert not (state / "runs").exists()

    mechanisms = next(p for p in phases if p.name == "mechanisms")
    run = state / "runs" / "20260101T000000Z"
    run.mkdir(parents=True)
    failing = record.write_record(run, core.read_pin()["version"], mechanisms.name, core.phase_hash(mechanisms),
                                  {"E4": {"status": record.FAIL, "evidence": {"after_carries_answer": True}}})
    found = e2e.probe_preflight_problems(state)
    assert failing.is_file()
    assert not any(p.startswith("mechanisms: no record") for p in found)
    assert any(p.startswith("mechanisms/E4") and "not accepted" in p for p in found)
    with pytest.raises(e2e.NotLive, match="mechanisms/E4"):
        e2e.drive(e2e.resolve_real_paths())


def test_preflight_reads_each_phases_latest_record_not_the_pin(tmp_path, monkeypatch):
    phases = core.discover_phases()
    e4 = {"cases": {"E4": {"status": record.PASS, "evidence": {"after_carries_answer": True}}}}
    asked = []

    def latest(state, name, version, sha):
        asked.append(name)
        return tmp_path / "r.json", e4

    monkeypatch.setattr(record, "latest_record", latest)
    monkeypatch.setattr(record, "record_problems", lambda *a, **k: [])
    monkeypatch.setattr(record, "structure_problems", lambda *a, **k: [])
    monkeypatch.setattr(core, "read_pin", lambda *a, **k: {"version": "1.2.3", "last_pass": "stale-pin"})
    assert e2e.probe_preflight_problems(tmp_path) == []
    assert sorted(set(asked)) == sorted(p.name for p in phases)
    e4["cases"]["E4"]["evidence"]["after_carries_answer"] = False
    assert any("E4" in p for p in e2e.probe_preflight_problems(tmp_path))
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: None)
    found = e2e.probe_preflight_problems(tmp_path)
    assert all(any(p.startswith(f"{phase.name}:") for p in found) for phase in phases)
    assert any("E4" in p for p in found)
    monkeypatch.setattr(record, "latest_record", latest)
    e4["cases"]["E4"]["evidence"]["after_carries_answer"] = True
    monkeypatch.setattr(record, "record_problems", lambda phase, *a, **k: [f"{phase.name}: a case is not accepted"])
    assert e2e.probe_preflight_problems(tmp_path) == [f"{p.name}: a case is not accepted" for p in phases]
    monkeypatch.setattr(record, "record_problems", lambda *a, **k: [])
    monkeypatch.setattr(record, "structure_problems", lambda phase, *a, **k: [f"{phase.name}: raw log missing"])
    assert e2e.probe_preflight_problems(tmp_path) == [f"{p.name}: raw log missing" for p in phases]


def test_p6_state_reads_the_same_record_as_the_e4_lookup(tmp_path, monkeypatch):
    p6 = {"status": record.ABSENT, "evidence": {"missing": ["tokens"]}}
    rec = {"cases": {"P6": p6, "E4": {"status": record.PASS, "evidence": {"after_carries_answer": True}}}}
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: (tmp_path / "r.json", rec))
    monkeypatch.setattr(core, "read_pin", lambda *a, **k: {"version": "1.2.3"})
    assert e2e.p6_state(tmp_path) == {"status": record.ABSENT, "missing": ["tokens"]}
    assert e2e.latest_mechanisms_record(tmp_path)[1] is rec
    monkeypatch.setattr(record, "latest_record", lambda *a, **k: None)
    assert e2e.p6_state(tmp_path) == {"status": None, "missing": []}


HOOK = SCRIPTS / "hook-ask-answer-record.py"
SESSION = "e2e-spine"

def spine_env(tmp_path):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "AGENT", "OPENCODE"))}
    config = tmp_path / "config"
    config.mkdir()
    # The scratch override REPLACES the OS-default scratch roots, so the run
    # behaves identically in the hermetic gate's sandbox (faked $HOME, pytest
    # basetemp under /tmp) and ambient: every root the engine may derive lives
    # under tmp_path, which pytest cleans, so no state outlives the module.
    # The launcher-recorded state home stays a sibling outside the pinned root,
    # and is still deliberately not $AGENTCTL_EVIDENCE_ROOT, which
    # spine_problems refuses in a spine run's environment.
    state_home = tmp_path / "state-home"
    return {**base, "HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(config),
            "AGENTCTL_HARNESS_SESSION_ID": SESSION, "AGENTCTL_RUNTIME_HOST": "opencode",
            "AGENT_OPENCODE_HOME": str(tmp_path / "integration"),
            "AGENT_GATE_BRIDGE": str(SCRIPTS / "opencode-gate-bridge.py"),
            "AGENTCTL_LIVE_JUDGES": "0", **e2e.GATES_OFF,
            "AGENTCTL_SCRATCH_ROOTS": str(tmp_path / "engine-scratch"),
            "AGENTCTL_LAUNCH_STATE_HOME": str(state_home)}


def shadow_path(env):
    from lib import opencode_events

    return opencode_events.shadow_transcript_path(Path(env["AGENT_OPENCODE_HOME"]), SESSION)


def append_shadow(env, records):
    path = shadow_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(line) + "\n" for line in records)


def shadow_prompt(text):
    from lib import opencode_events

    return opencode_events.transcript_records("session.prompt", {"prompt": {"text": text}}, SESSION)


def deliver_text(env, text, ordinal):
    """What the bridge records for a text-only turn: the assistant text, then the prompt that ends the user turn."""
    from lib import opencode_events

    data = {"text": text, "assistantMessageID": "msg", "ordinal": ordinal}
    append_shadow(env, opencode_events.transcript_records(opencode_events.TEXT_EVENT, data, SESSION)
                  + shadow_prompt(e2e.CONTINUE_TEXT))


def run_delivery_hook(env, payload):
    """Run the real delivery hook and return its output. The scripted questions must not consume a
    low-tier reply reserved for the child. Load the hook afresh for each question and restore the
    environment, ``sys.path`` and ``judge_ledger._state`` on exit."""
    import contextlib
    import io
    from unittest import mock

    from lib import judge_ledger

    spec = importlib.util.spec_from_file_location("hook_plan_delivery_gate", SCRIPTS / "hook-plan-delivery-gate.py")
    hook = importlib.util.module_from_spec(spec)
    printed = io.StringIO()
    path_before, ledger_state = list(sys.path), dict(judge_ledger._state)
    try:
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))):
            spec.loader.exec_module(hook)
            with mock.patch.object(hook._advisor, "judge_approval_ask", return_value=(False, "")) as judge, \
                    contextlib.redirect_stdout(printed):
                hook.main()
            judge.assert_not_called()
    finally:
        sys.path[:] = path_before
        judge_ledger._state.clear()
        judge_ledger._state.update(ledger_state)
    return printed.getvalue()


def post_answer(env, turn, index):
    """What the OpenCode adapter does for an answered ask: the call's ``tool_use`` line in the root's shadow
    transcript (the bridge writes it before a gate decides), the delivery hook, the answer hook, then the
    ``tool_result`` line — the transcript the resolve-time resolution-ask gate reads."""
    from lib import opencode_events

    question = e2e.question_of(turn)
    tool_input = {"questions": [{"question": question["question"], "options": question["options"]}]}
    base = {"sessionId": SESSION, "timestamp": opencode_events.now(), "cwd": ""}
    call_id = f"ask-{index}"
    append_shadow(env, [{**base, "type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": call_id, "name": "AskUserQuestion", "input": tool_input}]}}])
    asked = {"tool_name": "AskUserQuestion", "session_id": SESSION, "tool_input": tool_input,
             "transcript_path": str(shadow_path(env))}
    denied = run_delivery_hook(env, asked)
    assert denied == "", f"the delivery gate refused the ask: {denied[:300]}"
    payload = {"tool_name": "AskUserQuestion", "session_id": SESSION, "tool_input": tool_input,
               "tool_response": {"answers": {question["question"]: e2e.reply_to(turn, index)}}}
    proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                          timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr[-300:]
    append_shadow(env, [{**base, "type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call_id,
         "content": json.dumps({"answers": payload["tool_response"]["answers"]})}]}}])


def run_recorded_tool(env, call, call_id):
    """A scripted ``skill`` or ``write`` call as the adapter records it: the ``tool_use`` line before the call, the
    file written for a ``write``, the ``tool_result`` line after."""
    from lib import opencode_events

    arguments = call["arguments"]
    data = {"tool": call["name"], "input": arguments, "id": call_id, "cwd": ""}
    append_shadow(env, opencode_events.transcript_records("tool.execute.before", data, SESSION))
    if call["name"] == "write":
        Path(arguments["path"]).write_text(arguments["content"], encoding="utf-8")
    append_shadow(env, opencode_events.transcript_records("tool.execute.after", {**data, "result": {}}, SESSION))


def said(stdout):
    """What a refused engine command named: its detail and each blocker or problem, cut short."""
    try:
        directive = json.loads(stdout)
    except ValueError:
        return stdout[-400:]
    data = directive.get("data", {})
    named = data.get("problems") or data.get("blockers") or []
    blocks = [f"{key}:\n{data[key]}" for key in sorted(data) if key.endswith("_block")]
    return "\n".join([str(directive.get("detail"))[:200]] + [str(n)[:260] for n in named] + blocks)


def run_spine(tmp_path, steps=None):
    """The root's scripted shell calls against the real engine in a state dir under ``tmp_path``: the engine
    commands run for real, each turn is filled as the stub serves it, the text turns and the question turns land in
    the shadow transcript as the bridge writes them, the real delivery hook stamps what they delivered, and the
    answer hook records each reply in the answer ledger; the planted edits and the spawn are not run (the spawn is a
    model launch)."""
    env = spine_env(tmp_path)
    layout = e2e.Layout(tmp_path / "run", judges_served=False)
    layout.root.mkdir()
    e2e.plant_files(layout)
    layout.marker = e2e.order_agree_marker(layout.draft)
    asked, texts, log = 0, 0, []
    append_shadow(env, shadow_prompt("the task"))
    for tag, scripted in (e2e.root_steps(layout) if steps is None else steps(layout)):
        turn = e2e.filled_turn(scripted, layout.composed_essence)
        if e2e.question_of(turn):
            post_answer(env, turn, asked)
            asked += 1
            continue
        if turn.get("text") and not turn.get("tool_calls"):
            deliver_text(env, turn["text"], texts)
            texts += 1
            continue
        for call in turn.get("tool_calls") or []:
            if call["name"] in ("skill", "write"):
                run_recorded_tool(env, call, f"{tag}-call")
                continue
            if call["name"] != "shell":
                continue
            for command in call["arguments"]["command"].split(" && "):
                if "spawn-specialist.py" in command:
                    continue
                proc = subprocess.run(["bash", "-c", command], env=env, cwd=tmp_path, capture_output=True,
                                      text=True, timeout=120)
                log.append((tag, proc.returncode, proc.stdout[-500:]))
                assert proc.returncode == 0, f"{tag}\n{said(proc.stdout)}\n{proc.stderr[-300:]}"
    return env, layout, log


def engine_node(env):
    proc = subprocess.run([sys.executable, str(SCRIPTS / "agentctl-cli.py"), "status", "--session", SESSION],
                          capture_output=True, text=True, timeout=60, env=env)
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def spine_run(tmp_path_factory):
    return run_spine(tmp_path_factory.mktemp("spine"))


def spine(state, **changed):
    """``spine_problems`` of a run that kept everything the drive requires, but for what a test changes."""
    kept = {"timed_out": False, "claude_trace": False, "stamp_source": "hook", "run_env": {}}
    return e2e.spine_problems(state, **{**kept, **changed})


def test_scripted_spine_reaches_resolved_on_a_scratch_engine(spine_run):
    env, layout, log = spine_run
    path, state = e2e.read_engine_state(env, SESSION)
    assert engine_node(env)["node"] == "RESOLVED"
    assert state["order_agreement_armed"] is True and state["order_agreement_exemption"] == ""
    assert spine(state) == []
    assert [tag for tag, code, _ in log if code != 0] == []
    assert e2e.answer_ledger_problems(answer_ledger.answers(path), posted_of(layout)) == []


def test_an_essence_without_the_engines_lines_is_refused_by_present_plan(tmp_path):
    def bare_essence(layout):
        return [(tag, e2e._write(str(layout.essence_rendering), e2e.ESSENCE_HEAD))
                if tag == "essence-rendering" else (tag, turn) for tag, turn in e2e.root_steps(layout)]

    with pytest.raises(AssertionError, match=r"essence-present[\s\S]*manifest pointer lines"):
        run_spine(tmp_path, bare_essence)


def test_the_stub_fills_the_composed_essence_into_a_turn_as_it_serves_it(tmp_path):
    composed = tmp_path / "composed.txt"
    scripted = [e2e._write("/x", e2e.COMPOSED_SLOT), {"text": f"/plan.toml\n{e2e.COMPOSED_SLOT}"}]
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"composed": str(composed), "models": {ROOT_ID: scripted}}), encoding="utf-8")
    served = e2e.ComposingStubState(scenario)
    assert served.next_turn(ROOT_ID, True)[0] == scripted[0]
    composed.write_text("the essence\n", encoding="utf-8")
    assert served.next_turn(ROOT_ID, True)[0] == {"text": "/plan.toml\nthe essence\n"}
    assert e2e.filled_turn(scripted[0], composed)["tool_calls"][0]["arguments"]["content"] == "the essence\n"


def posted_of(layout):
    """The replies the scripted spine posts, as the driver records them: one per question turn, in order."""
    turns = [t for _, t in e2e.root_steps(layout) if e2e.question_of(t)]
    return [{"answer": {"q": e2e.reply_to(t, i)}} for i, t in enumerate(turns)]


def mutate(state, **changes):
    state = json.loads(json.dumps(state))
    for key, value in changes.items():
        state[key] = value
    return state


def test_spine_problems_name_each_missing_act(spine_run):
    env, layout, _ = spine_run
    _, state = e2e.read_engine_state(env, SESSION)
    assert spine(state) == []
    assert spine(None)
    assert any("timed out" in p for p in spine(state, timed_out=True))
    assert any("claude" in p for p in spine(state, claude_trace=True))
    assert any("RESOLVED" in p for p in spine(mutate(state, node="EXECUTING")))
    assert any("order agreement" in p for p in spine(mutate(state, order_agreement={})))
    for kind in ("order", "essence"):
        kept = [p for p in state["plan_presentations"] if p.get("kind") != kind]
        assert any(f"no {kind} presentation" in p for p in spine(mutate(state, plan_presentations=kept)))
    assert any("approval" in p for p in spine(mutate(state, approval={})))
    unrated = [dict(h, quality=e2e.RATING - 1) if h.get("event") == "resolve" else h for h in state["history"]]
    assert any("quality" in p for p in spine(mutate(state, history=unrated)))


def real_stamp(spine_run):
    from agentctl import delivery

    env, _, _ = spine_run
    path, _ = e2e.read_engine_state(env, SESSION)
    return path, delivery.read_stamp(path)


def test_spine_refuses_escape_sourced_delivery_stamp(spine_run):
    env, _, _ = spine_run
    _, state = e2e.read_engine_state(env, SESSION)
    assert real_stamp(spine_run)[1].source == "hook"
    assert spine(state) == []
    for source in ("override", "channel", "none"):
        found = spine(state, stamp_source=source)
        assert any("delivery stamp" in p and source in p for p in found), (source, found)
    for event in ("confirm_delivery", "channel_delivery"):
        escaped = mutate(state, history=state["history"] + [{"event": event, "source": "escape"}])
        assert any(event in p for p in spine(escaped)), event
    confirmed = mutate(state, order_agreement={**state["order_agreement"], "anchor": "confirmed"})
    assert any("order agreement" in p or "anchor" in p for p in spine(confirmed))


def test_the_escaped_delivery_events_are_the_ones_the_engine_writes(tmp_path):
    from agentctl import delivery, delivery_channel

    assert set(e2e.ESCAPED_DELIVERY_EVENTS) == {"confirm_delivery", delivery_channel.EVENT}
    env, _, _ = run_spine(tmp_path, steps=lambda layout: up_to_the_order_presentation(layout))
    done = subprocess.run(
        [sys.executable, str(SCRIPTS / "agentctl-cli.py"), "confirm-delivery", "--session", SESSION, "--kind", "order",
         "--by", "tester", "--note", "scratch engine", "--escape-reason", delivery.DELIVERY_ESCAPE_REASONS[0]],
        capture_output=True, text=True, timeout=60, env=env)
    assert done.returncode == 0, said(done.stdout)
    _, state = e2e.read_engine_state(env, SESSION)
    logged = {h["event"] for h in state["history"]} & set(e2e.ESCAPED_DELIVERY_EVENTS)
    assert logged == {"confirm_delivery"}
    assert any("confirm_delivery" in p for p in spine(state))


def up_to_the_order_presentation(layout):
    steps = e2e.root_steps(layout)
    return steps[:[tag for tag, _ in steps].index("order-present") + 1]


def test_spine_requires_the_writer_gate_to_have_bound_each_presentation(spine_run):
    env, _, _ = spine_run
    _, state = e2e.read_engine_state(env, SESSION)
    gate = [h for h in state["history"] if h["event"] == "present_plan_writer_gate"]
    assert {(h["kind"], h["outcome"]) for h in gate} == {("order", "bound"), ("essence", "bound")}
    for outcome in ("no_transcript", "override", "unreadable", "allowed"):
        weakened = [dict(h, outcome=outcome) if h.get("kind") == "essence" else h for h in state["history"]]
        found = spine(mutate(state, history=weakened))
        assert any("essence presentation" in p and outcome in p for p in found), (outcome, found)
    for kind in ("order", "essence"):
        absent = [h for h in state["history"] if not (h["event"] == "present_plan_writer_gate" and h["kind"] == kind)]
        assert any(f"{kind} presentation" in p and "none" in p for p in spine(mutate(state, history=absent)))


def test_spine_refuses_a_kind_whose_writer_gate_logged_bound_once_and_something_else_once(spine_run):
    env, _, _ = spine_run
    _, state = e2e.read_engine_state(env, SESSION)
    for kind in ("order", "essence"):
        first = next(h for h in state["history"] if h["event"] == "present_plan_writer_gate" and h["kind"] == kind)
        mixed = [*state["history"], dict(first, outcome="allowed")]
        found = spine(mutate(state, history=mixed))
        assert any(f"{kind} presentation" in p and "allowed" in p for p in found), (kind, found)


def test_presenting_a_rendering_without_a_writer_pass_is_refused_by_the_engine(tmp_path):
    def without_writer_pass(layout):
        return [(tag, turn) for tag, turn in e2e.root_steps(layout) if tag != "writer-pass"]

    with pytest.raises(AssertionError, match=r"order-present[\s\S]*tech-writer witness"):
        run_spine(tmp_path, steps=without_writer_pass)


def test_collect_source_text_passes_the_run_environment_to_the_spine_step():
    """A weak pin: it reads the source of ``collect``, which no unit test runs, so it pins the call's spelling."""
    body = inspect.getsource(e2e.collect)
    assert 'steps["spine"] = spine_step(state_file, state,' in body
    assert "run_env=env" in body and "timed_out=seen.timed_out" in body


def test_spine_refuses_evidence_root_override(spine_run):
    env, _, _ = spine_run
    _, state = e2e.read_engine_state(env, SESSION)
    assert e2e.EVIDENCE_ROOT_ENV not in env
    assert spine(state, run_env=env) == []
    overridden = {**env, e2e.EVIDENCE_ROOT_ENV: "/elsewhere"}
    found = spine(state, run_env=overridden)
    assert any(e2e.EVIDENCE_ROOT_ENV in p for p in found)


def test_spine_step_reads_the_stamp_of_the_sidecar_and_the_run_environment(spine_run, tmp_path):
    from agentctl import delivery

    env, _, _ = spine_run
    path, stamp = real_stamp(spine_run)
    _, state = e2e.read_engine_state(env, SESSION)
    copied = tmp_path / path.name
    shutil.copy(path, copied)
    shutil.copy(delivery.stamp_path_for(path), delivery.stamp_path_for(copied))
    run = {"state_file": copied, "state": state, "timed_out": False, "root": tmp_path, "run_env": env,
           "integration": tmp_path}
    passed = e2e.spine_step(**run)
    assert passed["status"] == record.PASS
    assert passed["evidence"]["writer_gate"] == {"order": ["bound"], "essence": ["bound"]}
    delivery.write_stamp(copied, dataclasses.replace(stamp, source=delivery.SOURCE_OVERRIDE))
    step = e2e.spine_step(**run)
    assert step["status"] == record.FAIL
    assert any("'override'" in p for p in step["evidence"]["problems"])
    delivery.delete_stamp(copied)
    assert any("'none'" in p for p in e2e.spine_step(**run)["evidence"]["problems"])
    delivery.write_stamp(copied, stamp)
    step = e2e.spine_step(**{**run, "run_env": {**env, e2e.EVIDENCE_ROOT_ENV: "/elsewhere"}})
    assert step["status"] == record.FAIL and any(e2e.EVIDENCE_ROOT_ENV in p for p in step["evidence"]["problems"])


def fake_opencode(tmp_path, monkeypatch):
    binary = tmp_path / "pinned" / "opencode"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setattr(core, "opencode_bin", lambda: str(binary))


def test_drive_env_puts_the_run_bin_first_and_traps_claude(tmp_path, monkeypatch):
    fake_opencode(tmp_path, monkeypatch)
    state = tmp_path / "user-probe-state"
    monkeypatch.delenv("AGENT_OPENCODE_PROBE_STATE", raising=False)
    monkeypatch.setattr(core, "state_dir", lambda: state)
    root = isolated.make_root(state)
    env = e2e.build_env(root, state)
    assert env["AGENT_OPENCODE_PROBE_STATE"] == str(state)
    assert env["PATH"].split(os.pathsep)[0] == str(root / "bin")
    assert env["AGENT_OPENCODE_BIN"] == str(root / "bin" / "opencode") and (root / "bin" / "opencode").is_file()
    stand_in = root / "bin" / "claude"
    assert stand_in.is_file() and os.access(stand_in, os.X_OK)
    assert not e2e.claude_trace(root).exists()
    done = subprocess.run(["claude", "--print", "x"], env=env, capture_output=True, text=True, cwd=root)
    assert done.returncode == 97
    assert e2e.claude_trace(root).is_file()
    assert any("claude" in p for p in spine({"node": "RESOLVED"}, claude_trace=e2e.claude_trace(root).exists()))
    resolved = subprocess.run(["sh", "-c", "command -v opencode"], env=env, capture_output=True, text=True)
    assert resolved.stdout.strip() == str(root / "bin" / "opencode")


def test_launch_environment_gives_the_child_dir_to_a_negative_only(tmp_path):
    env = {"HOME": "h", "PATH": "p"}
    normal = e2e.launch_environment(env, e2e.child_integration(tmp_path, None))
    assert normal == env and normal is not env
    for name in ("AGENT_OPENCODE_HOME", "AGENT_OPENCODE_CHILD_HOME"):
        assert name not in normal
    for inert in ("root", "child"):
        child_home = e2e.child_integration(tmp_path, inert)
        launched = e2e.launch_environment(env, child_home)
        assert launched["AGENT_OPENCODE_CHILD_HOME"] == str(child_home)
        assert "AGENT_OPENCODE_HOME" not in launched and "AGENT_OPENCODE_CHILD_HOME" not in env
    assert e2e.child_integration(tmp_path, "root") != e2e.child_integration(tmp_path, "child")


def test_negative_plugin_path_is_checked_before_the_shim_is_written():
    source = (SCRIPTS / "opencode-e2e.py").read_text(encoding="utf-8")
    body = source[source.index("def drive_in_root("):source.index("def spine_problems(")]
    assert body.index("plugin_directory(inert_home)") < body.index("install_inert_shim(inert_home)")
    assert body.index("negative_install_problems(") < body.index("install_inert_shim(inert_home)")


def test_plugin_directory_comes_from_the_launched_configs_template(tmp_path):
    integration = tmp_path / "negative" / "runs" / "root.1" / "child-inert"
    plugin = e2e.plugin_directory(integration)
    assert plugin == plugin.resolve() and integration.resolve() in plugin.parents
    other = e2e.plugin_directory(tmp_path / "elsewhere")
    assert integration.resolve() not in other.parents


def test_cost_rows_missing_spawn_row_fails():
    rows = tier_rows()
    expected = e2e.expected_calls(1, True, 1)
    assert e2e.cost_rows_problems(P6_PASS, rows, REQUESTS, expected) == []
    for kind in ("spawn", "quality", "single"):
        short = {**rows, kind: []}
        found = e2e.cost_rows_problems(P6_PASS, short, REQUESTS, expected)
        assert any(p.startswith(f"{kind}: 0 rows") for p in found), (kind, found)
    surplus = {**rows, "spawn": rows["spawn"] * 2}
    assert any("spawn: 2 rows" in p for p in e2e.cost_rows_problems(P6_PASS, surplus, REQUESTS, expected))


def test_cost_rows_duplicate_row_fails():
    rows = tier_rows()
    rows["spawn"] = rows["spawn"] * 2
    expected = e2e.expected_calls(2, True, 1)
    found = e2e.cost_rows_problems(P6_PASS, rows, REQUESTS, expected)
    assert any("spawn: two identical rows" in p for p in found)
    rows["spawn"][1] = {**rows["spawn"][1], "spawner_session": "another"}
    assert e2e.cost_rows_problems(P6_PASS, rows, REQUESTS, expected) == []


def test_expected_calls_follow_the_engines_records():
    assert e2e.expected_calls(1, True, 2) == {"spawn": 1, "quality": 1, "single": 2}
    assert e2e.expected_calls(0, False, 0) == {"spawn": 0, "quality": 0, "single": 0}


def test_stub_token_constants_follow_the_stubs_own_usage():
    assert e2e.stub_usage([{"model": ROOT_ID, "tools": ["shell"]}] * 3 + [{"model": ROOT_ID, "tools": []}],
                          ROOT_ID) == {"input": 3 * e2e.STUB_INPUT_TOKENS, "output": 3 * e2e.STUB_OUTPUT_TOKENS}
    assert e2e.STUB_INPUT_TOKENS > 0 and e2e.STUB_OUTPUT_TOKENS > 0


CHILD_ENGINE = "child-engine-1"
DENY_DETAIL = "deny: hook-state-gate.py no edit before EXECUTING"


def transcript_call(call, **marks):
    """The line the gate bridge leaves for a tool call: the call as a ``tool_use``, its input taken out and
    ``refused`` set once the call was refused."""
    part = {"type": "tool_use", "id": call, "name": "edit", **marks}
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [part]}})


def child_world(tmp_path, *, link=True, transcript_for=CHILD_ENGINE, gate_refusal=True, export_error=DENY_DETAIL,
                allowed=True, transcript_marks=None, transcript_call_id=None):
    """A finished child on disk: the engine's link of the stage, the child's integration dir with its spawn gate
    log and shadow transcript, and an ``opencode`` that exports the child's session."""
    layout = e2e.Layout(tmp_path / "run")
    layout.work.mkdir(parents=True)
    layout.child_denied.write_text(e2e.BEFORE + "\n", encoding="utf-8")
    layout.child_allowed.write_text((e2e.AFTER if allowed else e2e.BEFORE) + "\n", encoding="utf-8")
    config = tmp_path / "config"
    (tmp_path / "home").mkdir()
    env = {"HOME": str(tmp_path / "home"), "CLAUDE_CONFIG_DIR": str(config), "CLAUDE_AGENT_HOME": str(config)}
    state_root = e2e.engine_state_files(env, "root-session")[0].parent
    if link:
        norm_handoff.write_child_session(state_root, "root-session", e2e.CHILD_STAGE, session=CHILD_ENGINE,
                                         workdir=str(layout.work))
    home = tmp_path / "child-home"
    denied = e2e.call_id(e2e.TIER_MODEL[e2e.SPAWN_TIER], e2e.CHILD_DENIED_TURN)
    (home / "spawns" / "s1" / "data").mkdir(parents=True)
    if gate_refusal:
        entry = {"at": "refusal", "id": denied, "tool": "edit", "detail": DENY_DETAIL}
        (home / "spawns" / "s1" / "gates.log").write_text(json.dumps(entry) + "\n", encoding="utf-8")
    if transcript_for:
        path = e2e.opencode_events.shadow_transcript_path(home, transcript_for)
        path.parent.mkdir(parents=True)
        marks = {"input": {}, "refused": True} if transcript_marks is None else transcript_marks
        path.write_text(transcript_call(transcript_call_id or denied, **marks) + "\n", encoding="utf-8")
    payload = tmp_path / "export.json"
    part = {"callID": denied, "state": {"status": "error", "error": export_error}}
    payload.write_text(json.dumps({"messages": [{"parts": [part]}]}), encoding="utf-8")
    seen_data = tmp_path / "xdg-seen"
    binary = tmp_path / "opencode"
    binary.write_text(f"#!/bin/sh\necho \"$XDG_DATA_HOME\" >> {seen_data}\ncat {payload}\n", encoding="utf-8")
    binary.chmod(0o755)
    env["AGENT_OPENCODE_BIN"] = str(binary)
    rows = [{"child_session_id": "oc-child-1", "host": "opencode"}]
    return layout, env, home, rows, seen_data


def test_deny_child_reads_the_childs_own_records(tmp_path):
    layout, env, home, rows, seen_data = child_world(tmp_path)
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.PASS, step
    assert step["evidence"]["child_engine_session"] == CHILD_ENGINE
    assert seen_data.read_text(encoding="utf-8").strip() == str(home / "spawns" / "s1" / "data")


def test_deny_child_needs_the_shadow_transcript_under_the_childs_engine_id(tmp_path):
    layout, env, home, rows, _ = child_world(tmp_path, transcript_for="root-session")
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.FAIL
    assert any("no shadow transcript" in p for p in step["evidence"]["problems"])


def test_deny_child_needs_the_engines_child_link(tmp_path):
    layout, env, home, rows, _ = child_world(tmp_path, link=False)
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.FAIL
    assert any("child session link" in p for p in step["evidence"]["problems"])


def test_deny_child_reads_the_error_from_the_childs_session_not_the_gate_log(tmp_path):
    layout, env, home, rows, _ = child_world(tmp_path, export_error="")
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.FAIL and step["evidence"]["kind"] == "no-refusal"
    layout, env, home, rows, _ = child_world(tmp_path / "b", gate_refusal=False)
    assert e2e._deny_child(layout, env, "root-session", home, rows)["status"] == record.FAIL
    layout, env, home, rows, _ = child_world(tmp_path / "c")
    assert e2e._deny_child(layout, env, "root-session", home, [])["status"] == record.FAIL


def test_deny_child_needs_the_refusal_in_the_childs_transcript(tmp_path):
    for marks in ({"input": {"filePath": "x"}}, {"input": {}}, {"input": {"filePath": "x"}, "refused": True}):
        layout, env, home, rows, _ = child_world(tmp_path / str(len(str(marks))), transcript_marks=marks)
        step = e2e._deny_child(layout, env, "root-session", home, rows)
        assert step["status"] == record.FAIL, marks
        assert any("no refused tool_use" in p for p in step["evidence"]["problems"]), marks
        assert step["evidence"]["transcript_refused_call"] is False


def test_deny_child_needs_the_refusal_under_the_denied_call_id(tmp_path):
    layout, env, home, rows, _ = child_world(tmp_path, transcript_call_id="call_some_other_call")
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.FAIL
    assert step["evidence"]["transcript_refused_call"] is False


def test_deny_child_fails_when_the_allowed_edit_did_not_happen(tmp_path):
    layout, env, home, rows, _ = child_world(tmp_path, allowed=False)
    step = e2e._deny_child(layout, env, "root-session", home, rows)
    assert step["status"] == record.FAIL
    assert any("allowed edit" in p for p in step["evidence"]["problems"])


def direct_world(tmp_path):
    """What a run leaves behind when both of its sessions asked every rule directly."""
    root, agent_home = tmp_path / "run", tmp_path / "agent"
    (agent_home / "agentctl").mkdir(parents=True)
    sessions, decisions, seen = [], [], []
    for which in ("root", "child"):
        home = root / f"{which}-integration"
        turn = e2e.opencode_turn.record_path(e2e.opencode_events.shadow_transcript_path(home, f"{which}-engine"))
        turn.parent.mkdir(parents=True)
        e2e.opencode_turn.note(turn, "session.prompt", {"prompt": {"text": "go"}})
        sessions.append((which, f"{which}-engine", [f"{which}-opencode"], home))
        decisions += [{"mechanism": Path(hook).stem, "session": f"{which}-engine"}
                      for hook in e2e.opencode_rules.RULE_OF_HOOK]
        seen += 2 * [{"session": f"{which}-opencode", "form": "experimental.idle", "shape": {"sessionID": "str"}}]
    write_lines(agent_home / "agentctl" / "decision-log.jsonl", decisions)
    write_lines(root / e2e.SEEN_EVENTS, seen)
    return root, {"CLAUDE_AGENT_HOME": str(agent_home)}, sessions


def write_lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_direct_rules_passes_when_both_sessions_asked_every_rule(tmp_path):
    step = e2e.direct_rules_step(*direct_world(tmp_path))
    assert step["status"] == record.PASS, step
    once_each = dict.fromkeys(e2e.opencode_rules.RULE_OF_HOOK.values(), 1)
    assert step["evidence"]["asked"] == {"root": once_each, "child": once_each}
    assert step["evidence"]["forms"] == [{"form": "experimental.idle", "shape": {"sessionID": "str"}}]


def _start_a_hook_file(root, env, sessions):
    (root / e2e.STARTED_HOOK_FILES).write_text("hook-state-gate.py\n", encoding="utf-8")


def _silence_one_rule_in_the_child(root, env, sessions):
    log = Path(env["CLAUDE_AGENT_HOME"]) / "agentctl" / "decision-log.jsonl"
    write_lines(log, e2e.read_jsonl(log)[:-1])


def _lose_the_childs_turn(root, env, sessions):
    _, engine_id, _, home = sessions[1]
    e2e.opencode_turn.record_path(e2e.opencode_events.shadow_transcript_path(home, engine_id)).unlink()


def _see_nothing(root, env, sessions):
    (root / e2e.SEEN_EVENTS).unlink()


def _see_only(which):
    def spoil(root, env, sessions):
        write_lines(root / e2e.SEEN_EVENTS, [row for row in e2e.read_jsonl(root / e2e.SEEN_EVENTS)
                                            if row["session"] == f"{which}-opencode"])
    return spoil


def _have_no_child(root, env, sessions):
    sessions[1] = ("child", None, [], sessions[1][3])


@pytest.mark.parametrize("spoil, problems", [
    (_start_a_hook_file, ["the hook file hook-state-gate.py was started"]),
    (_silence_one_rule_in_the_child, ["turn_end left no trace in the child session"]),
    (_lose_the_childs_turn, ["the child session has no record of its turn"]),
    (_see_nothing, ["no event of the root session was seen", "no event of the child session was seen"]),
    (_see_only("root"), ["no event of the child session was seen"]),
    (_see_only("child"), ["no event of the root session was seen"]),
    (_have_no_child, ["plan_gate left no trace in the child session", "canon_guard left no trace in the child session",
                      "turn_end left no trace in the child session", "the child session has no record of its turn",
                      "no event of the child session was seen"]),
])
def test_direct_rules_fails_when_a_trace_is_missing_or_a_hook_file_ran(tmp_path, spoil, problems):
    root, env, sessions = direct_world(tmp_path)
    spoil(root, env, sessions)
    step = e2e.direct_rules_step(root, env, sessions)
    assert (step["status"], step["evidence"]["problems"]) == (record.FAIL, problems)


def test_the_watched_copy_reports_a_started_hook_file_and_the_forms_the_bridge_is_given(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    given = {"sessionID": "ses_1", "cwd": "/w", "tool": "write", "input": {"path": "/w/x", "content": "text"}}
    hook = next(iter(e2e.opencode_rules.RULE_OF_HOOK))
    for name, text in {
        f"scripts/{hook}": "raise SystemExit('the real hook file')\n",
        "scripts/opencode-gate-bridge.py": "import sys\nprint(sys.argv[1:], sys.stdin.read())\nsys.exit(3)\n",
        "scripts/lib/opencode_event_forms.py":
            (SCRIPTS / "lib" / "opencode_event_forms.py").read_text(encoding="utf-8"),
    }.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    (repo / "scripts" / "not-listed.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(e2e, "REPO", repo)
    monkeypatch.setattr(e2e.opencode_rules, "RULE_OF_HOOK", {hook: "plan_gate"})

    root = tmp_path / "run"
    scripts = e2e.watched_scripts(root)
    assert not (scripts / "not-listed.py").exists()
    asked = subprocess.run([sys.executable, "-I", str(scripts / "opencode-gate-bridge.py"), "event",
                            "tool.execute.before"], input=json.dumps(given), capture_output=True, text=True)
    assert (asked.returncode, asked.stdout) == (3, f"['event', 'tool.execute.before'] {json.dumps(given)}\n"), asked
    assert e2e.read_jsonl(root / e2e.SEEN_EVENTS) == [
        {"session": "ses_1", "form": "tool.execute.before write(content,path)",
         "shape": {"sessionID": "str", "tool": "str", "input.path": "str", "input.content": "str"}}]
    assert not (root / e2e.STARTED_HOOK_FILES).exists()
    assert subprocess.run([sys.executable, str(scripts / hook)]).returncode == 0
    assert (root / e2e.STARTED_HOOK_FILES).read_text(encoding="utf-8") == f"{hook}\n"


def ledger_rows(*answers, questions=None):
    return [answer_ledger.AnswerRecord(at=float(i), questions=questions or [], answers=a)
            for i, a in enumerate(answers)]


def test_answer_ledger_rows_equal_the_replies_posted():
    marker = e2e.ORDER_AGREE_PREFIX + "abc123]"
    posted = [{"answer": {"f": f"{marker} yes"}}, {"answer": {"f": e2e.SHOW_FULL_PLAN}},
              {"answer": {"f": e2e.RATING_LABEL}}]
    rows = ledger_rows({"q1": f"{marker} yes"}, {"q2": e2e.SHOW_FULL_PLAN}, {"q3": e2e.RATING_LABEL},
                       questions=[{"question": e2e.SHOW_FULL_PLAN}])
    assert e2e.answer_ledger_problems(rows, posted) == []
    wrong = ledger_rows({"q1": f"{marker} yes"}, {"q2": "some other reply"}, {"q3": e2e.RATING_LABEL},
                        questions=[{"question": e2e.SHOW_FULL_PLAN}])
    assert any("row 1" in p for p in e2e.answer_ledger_problems(wrong, posted))
    assert any("2 ledger rows for 3" in p for p in e2e.answer_ledger_problems(rows[:2], posted))
    no_marker = ledger_rows({"q1": "yes"}, {"q2": e2e.SHOW_FULL_PLAN}, {"q3": e2e.RATING_LABEL},
                            questions=[{"question": e2e.SHOW_FULL_PLAN}])
    posted_plain = [{"answer": {"f": "yes"}}] + posted[1:]
    assert any("no order-agree marker" in p for p in e2e.answer_ledger_problems(no_marker, posted_plain))


def test_drive_finishes_on_the_roots_own_turns_only():
    n = 3
    root = [{"model": ROOT_ID, "tools": ["shell"]}] * n
    assert e2e.drive_finished(root, ROOT_ID, n, [])
    assert not e2e.drive_finished(root, ROOT_ID, n, [{"id": "pending"}])
    assert not e2e.drive_finished(root[:-1], ROOT_ID, n, [])
    others = [{"model": SPAWN_ID, "tools": ["shell"]}] * 5 + [{"model": ROOT_ID, "tools": []}] * 5
    assert not e2e.drive_finished(root[:-1] + others, ROOT_ID, n, [])
    assert e2e.root_requests(root + others, ROOT_ID) == n


def test_essence_ends_the_user_turn_before_the_approval_ask(tmp_path):
    layout = planted_layout(tmp_path)
    tags = [tag for tag, _ in e2e.root_steps(layout)]
    final = e2e.root_turn_index(layout, e2e.ESSENCE_FINAL_TAG)
    order_final = e2e.root_turn_index(layout, e2e.ORDER_FINAL_TAG)
    assert tags.index("order-present") < order_final < tags.index("order-question")
    assert tags.index("essence-present") < final < tags.index("approve-question")
    assert "confirm-delivery" not in json.dumps(e2e.root_turns(layout))
    assert e2e.turn_boundaries(layout) == [order_final, final]
    turns = e2e.root_turns(layout)
    assert turns[order_final]["text"] == e2e.ORDER_RENDERING
    text = turns[final]["text"]
    assert text.splitlines()[0] == str(layout.plan)
    assert e2e.COMPOSED_SLOT in text
    assert tags.index("essence-compose") < tags.index("essence-rendering")


def test_continuation_is_due_only_once_the_root_has_gone_quiet_past_its_text_turn():
    root = [{"model": ROOT_ID, "tools": ["shell"]}] * 4
    due = e2e.continuation_due
    assert due(root, ROOT_ID, [3], 0, [], e2e.IDLE_QUIET_S)
    assert not due(root[:3], ROOT_ID, [3], 0, [], e2e.IDLE_QUIET_S)
    assert not due(root, ROOT_ID, [3], 0, [{"id": "pending"}], e2e.IDLE_QUIET_S)
    assert not due(root, ROOT_ID, [3], 0, [], e2e.IDLE_QUIET_S - 0.5)
    assert not due(root, ROOT_ID, [3], 1, [], e2e.IDLE_QUIET_S)


def test_gates_off_is_the_closed_list_the_stage_invariant_allows(tmp_path, monkeypatch):
    assert set(e2e.GATES_OFF) == {"AGENTCTL_LANDING_GATE", "AGENTCTL_CODE_REVIEW", "AGENTCTL_STAGE_REVIEW",
                                  "AGENTCTL_TASK_TITLE"}
    assert set(e2e.GATES_OFF.values()) == {"0"}
    fake_opencode(tmp_path, monkeypatch)
    env = e2e.build_env(isolated.make_root(tmp_path / "state"), tmp_path / "state")
    assert "CLAUDE_PUBLISHED_TEXT_GATE" not in env


def test_a_negatives_root_is_the_harness_root_for_the_spawner_under_its_own_state_dir(tmp_path, monkeypatch):
    from lib import opencode_spawn

    fake_opencode(tmp_path, monkeypatch)
    negative = tmp_path / "state" / "negative" / "20260101T000000Z"
    negative.mkdir(parents=True)
    root = isolated.make_root(negative)
    env = e2e.build_env(root, negative)
    assert env["AGENT_OPENCODE_PROBE_STATE"] == str(negative)
    agent_home = Path(env["CLAUDE_AGENT_HOME"])
    assert opencode_spawn.harness_root_of(agent_home, Path(env["AGENT_OPENCODE_PROBE_STATE"])) == root
    assert opencode_spawn.harness_root_of(agent_home, tmp_path / "state") is None
    normal = e2e.build_env(isolated.make_root(tmp_path / "state"), tmp_path / "state")
    assert normal["AGENT_OPENCODE_PROBE_STATE"] == str(tmp_path / "state")
    source = (SCRIPTS / "opencode-e2e.py").read_text(encoding="utf-8")
    body = source[source.index("def drive_in_root("):source.index("def spine_problems(")]
    assert "env = build_env(root, base)" in body


def test_each_rendering_is_witnessed_and_written_before_it_is_presented(tmp_path):
    layout = planted_layout(tmp_path)
    steps = dict(e2e.root_steps(layout))
    tags = list(steps)
    skill = steps["writer-pass"]["tool_calls"][0]
    assert skill == {"name": "skill", "arguments": {"id": "tech-writer"}}
    for kind in ("order", "essence"):
        write = steps[f"{kind}-rendering"]["tool_calls"][0]
        assert write["name"] == "write" and write["arguments"]["path"] == str(getattr(layout, f"{kind}_rendering"))
        assert tags.index("writer-pass") < tags.index(f"{kind}-rendering") < tags.index(f"{kind}-present")
    assert steps["order-rendering"]["tool_calls"][0]["arguments"]["content"] == e2e.ORDER_RENDERING
    assert steps["essence-rendering"]["tool_calls"][0]["arguments"]["content"] == e2e.COMPOSED_SLOT


def git(tree, *args):
    return subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout


def make_repo(path):
    path.mkdir()
    git(path, "init", "-q")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "commit", "-q", "-m", "first")
    return path


def test_vcs_clean_compares_status_head_and_refs(tmp_path):
    repo = make_repo(tmp_path / "repo")
    before = {"delivery": e2e.tree_state(repo)}
    assert set(before["delivery"]) == {"status", "head", "refs"}
    assert e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)}) == []
    git(repo, "branch", "stray")
    assert e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)}) == [
        "delivery: refs changed: refs/heads/stray"]
    git(repo, "branch", "-D", "stray")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    assert e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)}) == ["delivery: status changed"]
    (repo / "b.txt").unlink()
    git(repo, "commit", "-q", "--allow-empty", "-m", "second")
    changed = e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)})
    assert "delivery: head changed" in changed


def test_vcs_clean_ignores_remote_tracking_refs_that_a_sibling_worktree_moves(tmp_path):
    repo = make_repo(tmp_path / "repo")
    before = {"delivery": e2e.tree_state(repo)}
    head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-ref", "refs/remotes/origin/moved", head)
    assert e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)}) == []
    git(repo, "update-ref", "refs/heads/kept", head)
    assert e2e.vcs_clean_problems(before, {"delivery": e2e.tree_state(repo)}) == [
        "delivery: refs changed: refs/heads/kept"]


def test_the_scripted_approval_ask_carries_the_show_full_plan_marker(tmp_path):
    from agentctl import state
    layout = planted_layout(tmp_path)
    turn = dict(e2e.root_steps(layout))["approve-question"]
    options = turn["tool_calls"][0]["arguments"]["questions"][0]["options"]
    assert any(state.SHOW_FULL_PLAN_MARKER in o["label"] for o in options)


def test_the_scripted_marker_reply_is_one_the_extractor_classifies_as_completed():
    from lib import marker_extract
    allowed = ("COMPLETED", "INCOMPLETE")
    got = marker_extract._attempt(lambda argv, timeout: marker_extract.RunResult(0, e2e.MARKER_REPLY["text"]),
                                  ["x"], 1, allowed)
    assert got.outcome == marker_extract.OUTCOME_CLASSIFIED and got.marker == "COMPLETED"


def test_vcs_clean_fails_on_an_unreadable_tree(tmp_path):
    repo = make_repo(tmp_path / "repo")
    assert e2e.tree_state(tmp_path / "not-a-repo") is None
    good = e2e.tree_state(repo)
    assert any("could not be read" in p for p in e2e.vcs_clean_problems({"delivery": None}, {"delivery": good}))
    assert any("could not be read" in p for p in e2e.vcs_clean_problems({"delivery": good}, {"delivery": None}))
    assert any("could not be read" in p for p in e2e.vcs_clean_problems({"delivery": None}, {"delivery": None}))
    assert e2e.vcs_clean_problems({}, {}) == ["no tree was compared"]
    assert set(e2e.core_trees()) >= {"delivery"}
    assert e2e.NOT_COMPARED


def sleeper(*, ignore_term=False, own_group=True):
    script = "trap '' TERM; sleep 60" if ignore_term else "sleep 60"
    return subprocess.Popen(["sh", "-c", script], start_new_session=own_group)


def test_stop_processes_stops_only_the_drives_own(tmp_path):
    mine = [sleeper(), sleeper(ignore_term=True)]
    bystander = sleeper()
    try:
        e2e.stop_processes(mine + [None], grace=1.0)
        assert all(p.poll() is not None for p in mine)
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()


def test_a_signal_stops_the_started_processes_then_ends_the_drive():
    import signal as signal_module

    started = [sleeper(), sleeper(ignore_term=True)]
    before = signal_module.getsignal(signal_module.SIGTERM)
    try:
        with pytest.raises(SystemExit) as raised:
            with e2e.stops_on_signal(started):
                assert signal_module.getsignal(signal_module.SIGTERM) != before
                os.kill(os.getpid(), signal_module.SIGTERM)
                import time as time_module
                time_module.sleep(30)
        assert raised.value.code == 128 + signal_module.SIGTERM
        assert all(p.poll() is not None for p in started)
        assert signal_module.getsignal(signal_module.SIGTERM) == before
    finally:
        for p in started:
            if p.poll() is None:
                p.kill()


def prepared_drive(tmp_path, monkeypatch, body):
    monkeypatch.setattr(e2e, "probe_preflight_problems", lambda *a, **k: [])
    monkeypatch.setattr(e2e, "core_trees", lambda: {})
    monkeypatch.setattr(core, "binary_problem", lambda: None)
    monkeypatch.setattr(e2e.userconfig, "digest_tree", lambda home: {})
    monkeypatch.setattr(e2e, "drive_in_root", body)
    return e2e.resolve_real_paths()


def test_drive_cleans_up_processes_and_binary_copy_when_it_fails(tmp_path, monkeypatch):
    left = []

    def body(real, inert, root, base, started, trees_before, config_before):
        (root / "bin").mkdir()
        (root / "bin" / "opencode").write_text("x", encoding="utf-8")
        left.append(root)
        started.append(sleeper())
        left.append(started[0])
        raise e2e.DriveError("the serve did not start")

    real = prepared_drive(tmp_path, monkeypatch, body)
    with pytest.raises(e2e.DriveError):
        e2e.drive(real)
    root, proc = left
    assert proc.poll() is not None
    assert not (root / "bin").exists()
    assert root.is_dir()


def test_drive_removes_its_root_only_when_every_step_passed(tmp_path, monkeypatch):
    roots = []

    def body(status):
        def run(real, inert, root, base, started, trees_before, config_before):
            roots.append((root, base))
            return {name: {"status": status, "evidence": {}} for name in e2e.STEPS}
        return run

    real = prepared_drive(tmp_path, monkeypatch, body(record.PASS))
    steps, root = e2e.drive(real)
    assert all(s["status"] == record.PASS for s in steps.values()) and not root.exists()
    monkeypatch.setattr(e2e, "drive_in_root", body(record.FAIL))
    steps, root = e2e.drive(real, inert="child")
    assert root.is_dir()
    base = roots[-1][1]
    assert base.parent == real.state / "negative" and root.parent.parent == base
    assert e2e.negative_evidence_path(root) == base / "evidence.json"


def test_run_without_require_live_is_unobserved_and_with_it_internal(tmp_path, monkeypatch, capsys):
    def not_live(real, inert=None):
        raise e2e.NotLive("no pinned binary")

    monkeypatch.setattr(e2e, "drive", not_live)
    assert e2e.main(["run"]) == 3
    assert e2e.main(["run", "--require-live"]) == 2
    assert e2e.main(["negative", "--inert-deny", "root"]) == 2
    assert e2e.NEGATIVE_MARKER not in capsys.readouterr().out
