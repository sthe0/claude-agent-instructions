"""Tests of the OpenCode probe suite's own machinery (``scripts/opencode_probe/``).

Nothing here reaches a real model or the user's OpenCode: a synthetic probe tree stands in for the
phase packages, and the fake binary (``tests/fixtures/opencode-fake/opencode``) stands in for the
binary. Every test here passes or fails on its own; the checks of the live record are in
``live_opencode_probe_record.py``, outside the default run.
"""
import ast
import contextlib
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

import opencode_live
from conftest import path_with_arc_stub
from opencode_probe import cli, core, coverage, harness, isolated, negative, paths, record, runner, stub, subject_only, userconfig
from opencode_probe.mechanisms import c_p1, c_p6, c_p7, c_p13
from opencode_probe.mechanisms import (e01_ts_plugin, e02_user_shell_routes, e03_code_mode, e04_question_after,
                                       e05_hook_order, e06_idle_loop, e07_token_aggregation, e08_env_substitution,
                                       e09_stdin_prompt, e10_auto_flag, e11_resume, e12_serve_effects,
                                       e13_combined_credential_deny, e14_session_id_carrier)
from opencode_probe.mechanisms import shared_e

SCRIPTS = Path(__file__).resolve().parents[1]
FAKE = Path(__file__).resolve().parent / "fixtures" / "opencode-fake" / "opencode"
STUB_REQUEST = {"stream": False, "tools": [{"function": {"name": "t", "parameters": {}}}]}


def case_source(case_id, k7):
    return f'"""{case_id} predicate."""\nCASE_ID = "{case_id}"\nK7 = {k7}\n'


def make_probe(tmp_path):
    """A probe tree under tmp_path/scripts/opencode_probe with phases alpha (A1 K7, A2) and beta (B1)."""
    probe = tmp_path / "scripts" / "opencode_probe"
    files = {
        "pin.toml": 'version = "2.3.2"\n',
        "shared.py": "SHARED = 1\n",
        "plugin/index.mjs": "export default {}\n",
        "alpha/__init__.py": 'NEGATIVE_ANCHOR = "A1"\nSUBJECT_FILES = ["subject_a.txt"]\n',
        "alpha/c_a1.py": case_source("A1", True),
        "alpha/c_a2.py": case_source("A2", False),
        "beta/__init__.py": 'NEGATIVE_ANCHOR = "B1"\n',
        "beta/c_b1.py": case_source("B1", False),
    }
    for rel, text in files.items():
        (probe / rel).parent.mkdir(parents=True, exist_ok=True)
        (probe / rel).write_text(text, encoding="utf-8")
    (tmp_path / "subject_a.txt").write_text("subject\n", encoding="utf-8")
    return probe


def phase_of(probe, name):
    return core.get_phase(name, probe)


def write_run(state, phase, probe, statuses, version="2.3.2", kind="runs", event_logs=True, evidence=None):
    cases = {cid: {"status": status, "evidence": (evidence or {}).get(cid, {})} for cid, status in statuses.items()}
    rec_dir = record.new_record_dir(state, kind)
    record.write_record(rec_dir, version, phase.name, core.phase_hash(phase, probe), cases)
    if event_logs:
        (rec_dir / "events").mkdir()
        for case_id in cases:
            (rec_dir / "events" / f"{case_id}.jsonl").touch()
    return rec_dir / "record.json"


def fake_binary(tmp_path):
    target_dir = tmp_path / "fake-bin"
    target_dir.mkdir(exist_ok=True)
    target = target_dir / "opencode"
    shutil.copyfile(FAKE, target)
    target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return str(target)


def fake_harness(tmp_path, case_id="T1"):
    return harness.Harness(case_id, tmp_path / "events", state=tmp_path / "state", binary=fake_binary(tmp_path))


FAKE_SCENARIO = {"models": {"m1": [{"text": "x"}]}}


def post_stub(port, model, out):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", method="POST",
                                     data=json.dumps({"model": model, **STUB_REQUEST}).encode(),
                                     headers={"content-type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            out[model] = (response.status, json.loads(response.read()))
    except urllib.error.HTTPError as error:
        out[model] = (error.code, json.loads(error.read()))


def test_pin_mismatch_fails(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"}, version="2.3.1")
    problems = record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)
    assert problems and "no record for version 2.3.2" in problems[0]


def test_version_mismatch_refuses_launch(tmp_path, monkeypatch):
    marker = tmp_path / "launched"
    monkeypatch.setenv("FAKE_OPENCODE_VERSION", "9.9.9")
    monkeypatch.setenv("FAKE_OPENCODE_MARKER", str(marker))
    with pytest.raises(harness.VersionMismatch):
        fake_harness(tmp_path).run(FAKE_SCENARIO, label="wrong")
    assert not marker.exists()


def test_user_config_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path / "probe-state"))
    home = tmp_path / "user-home"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "opencode.json").write_text("{}\n", encoding="utf-8")
    userconfig.write_snapshot(home)
    run = fake_harness(tmp_path).run(FAKE_SCENARIO, label="writes-home",
                                     env={"FAKE_OPENCODE_WRITE_HOME": "1", "PATH": path_with_arc_stub()})
    assert run.exists("home/.claude/CLAUDE.md")
    assert not (home / ".claude").exists()
    assert userconfig.compare(home) == 0
    (home / ".config" / "opencode" / "opencode.json").write_text('{"changed": true}\n', encoding="utf-8")
    assert userconfig.compare(home) == 1


def test_single_exact_version_string():
    version = core.read_pin()["version"]
    mentions = [p for p in core.PROBE_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                and version in p.read_text(encoding="utf-8", errors="replace")]
    assert [p.name for p in mentions] == [core.PIN_NAME]


def test_a_record_dependent_check_fails_without_a_record(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path / "state"))
    with pytest.raises(pytest.fail.Exception, match="no record of phase mechanisms"):
        opencode_live.latest_record("mechanisms")


def test_skips_without_binary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OPENCODE_BIN", str(tmp_path / "absent" / "opencode"))
    assert cli.main(["run", "--phase", "mechanisms"]) == 3
    assert cli.main(["run", "--phase", "mechanisms", "--require-live"]) == 2
    assert cli.main(["negative", "--phase", "mechanisms", "--inert-deny"]) == 0
    captured = capsys.readouterr()
    assert "SKIP: opencode live: binary" in captured.err
    assert negative.HOLDS_LINE not in captured.out


def test_pin_bump_requires_matching_pass(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == []
    (probe / "pin.toml").write_text(
        'version = "2.4.0"\n\n[last_pass.alpha]\nversion = "2.3.2"\nsuite_sha256 = "x"\nrun = "y"\nrecord_sha256 = "z"\n',
        encoding="utf-8")
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"}, version="2.4.0")
    assert record.pin_record(state, alpha, probe) == []
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == []


def test_pin_is_exact_2x():
    assert re.fullmatch(r"2\.\d+\.\d+", core.read_pin()["version"])


def test_require_pass_accepts_absent_only_outside_k7(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "absent"})
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == ["alpha: pin.toml has no last_pass entry (run `pin --record`)"]
    write_run(state, alpha, probe, {"A1": "absent", "A2": "pass"})
    problems = record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)
    assert "alpha/A1: absent is not accepted" in problems
    assert record.accepted(record.ABSENT, False) and not record.accepted(record.ABSENT, True)


def test_unobserved_never_accepted():
    assert not record.accepted(record.UNOBSERVED, False)
    assert not record.accepted(record.UNOBSERVED, True)
    assert not record.accepted(record.SKIP, False)
    assert not record.accepted(record.FAIL, False)


def test_run_exit_codes(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "binary_problem", lambda: None)
    outcome = {}
    monkeypatch.setattr(runner, "run_phase", lambda phase, **kw: (tmp_path, outcome["cases"]))
    outcome["cases"] = {"P1": {"status": "pass"}, "P8": {"status": "absent"}}
    assert cli.main(["run", "--phase", "mechanisms"]) == 0
    outcome["cases"] = {"P1": {"status": "fail"}}
    assert cli.main(["run", "--phase", "mechanisms"]) == 1
    outcome["cases"] = {"P1": {"status": "absent"}}
    assert cli.main(["run", "--phase", "mechanisms"]) == 1
    outcome["cases"] = {"P1": {"status": "pass"}, "P6": {"status": "unobserved"}}
    assert cli.main(["run", "--phase", "mechanisms"]) == 3
    monkeypatch.setattr(runner, "run_phase", lambda phase, **kw: (_ for _ in ()).throw(harness.VersionMismatch("x")))
    assert cli.main(["run", "--phase", "mechanisms"]) == 2


def test_negative_dir_never_read(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"}, kind="negative")
    assert record.latest_record(state, "alpha", "2.3.2", core.phase_hash(alpha, probe)) is None
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)


def test_phase_hash_excludes_pin(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    before = core.phase_hash(alpha, probe)
    (probe / "pin.toml").write_text('version = "2.3.2"\n\n[last_pass.alpha]\nversion = "v"\n', encoding="utf-8")
    assert core.phase_hash(alpha, probe) == before


def test_shared_file_change_stales_all_phases(tmp_path):
    probe = make_probe(tmp_path)
    alpha, beta = phase_of(probe, "alpha"), phase_of(probe, "beta")
    before = (core.phase_hash(alpha, probe), core.phase_hash(beta, probe))
    (probe / "shared.py").write_text("SHARED = 2\n", encoding="utf-8")
    assert core.phase_hash(alpha, probe) != before[0]
    assert core.phase_hash(beta, probe) != before[1]


def test_compare_fails_without_snapshot(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path / "state"))
    assert userconfig.compare(tmp_path / "home") == 1
    assert "no snapshot" in capsys.readouterr().out


def test_negative_exit_codes(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(core, "binary_problem", lambda: None)
    monkeypatch.setattr(negative, "last_pass_cases", lambda phase: {"P0": {"status": "pass"}})
    marked = {"status": "fail", "evidence": {"marked_executed": True}}
    outcome = {"cases": {"P1": marked, "P13": marked, "P0": {"status": "pass", "evidence": {}}}}
    monkeypatch.setattr(runner, "run_phase", lambda phase, **kw: (tmp_path, outcome["cases"]))
    assert cli.main(["negative", "--phase", "mechanisms", "--inert-deny"]) == 1
    assert negative.HOLDS_LINE in capsys.readouterr().out.splitlines()
    outcome["cases"] = {"P1": {"status": "pass", "evidence": {}}, "P0": {"status": "pass", "evidence": {}}}
    assert cli.main(["negative", "--phase", "mechanisms", "--inert-deny"]) == 0
    printed = capsys.readouterr().out
    assert negative.BROKEN_LINE in printed and negative.HOLDS_LINE not in printed.splitlines()


def test_negative_requires_deny_resting_cases():
    phase = core.get_phase("mechanisms")
    marked = {"status": "fail", "evidence": {"marked_executed": True}}
    unmarked = {"status": "fail", "evidence": {"marked_executed": False}}
    last = {"P0": {"status": "pass"}}
    assert "anchor" in negative.judge(phase, {"P0": {"status": "pass", "evidence": {}}}, last)[0]
    assert "no recorded last pass" in negative.judge(phase, {"P1": marked}, None)[0]
    assert negative.judge(phase, {"P1": marked}, last) == []
    assert "P13" in negative.judge(phase, {"P1": marked, "P13": unmarked}, last)[0]


def test_event_log_per_case(tmp_path):
    events = tmp_path / "events"
    harness.Harness("T1", events, state=tmp_path / "state", binary=fake_binary(tmp_path)).run(FAKE_SCENARIO, label="a")
    harness.Harness("T2", events, state=tmp_path / "state", binary=fake_binary(tmp_path)).run(FAKE_SCENARIO, label="b")
    first = [json.loads(line) for line in (events / "T1.jsonl").read_text().splitlines()]
    second = [json.loads(line) for line in (events / "T2.jsonl").read_text().splitlines()]
    assert {e["label"] for e in first} == {"a"} and {e["label"] for e in second} == {"b"}
    assert {"meta", "stdout"} <= {e["src"] for e in first}


def test_stub_serves_concurrent_models(tmp_path):
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"models": {"m1": [{"text": "one"}], "m2": [{"text": "two"}]}}), encoding="utf-8")
    server, port = stub.start_stub(scenario)
    out = {}
    threads = [threading.Thread(target=post_stub, args=(port, "m1", out)),
               threading.Thread(target=post_stub, args=(port, "m2", out))]
    try:
        threads[0].start()
        threads[1].start()
        threads[0].join(30)
        threads[1].join(30)
    finally:
        server.shutdown()
    assert out["m1"][1]["choices"][0]["message"]["content"] == "one"
    assert out["m2"][1]["choices"][0]["message"]["content"] == "two"
    logged = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    assert sorted(e["model"] for e in logged) == ["m1", "m2"]


def test_stub_error_turn_answers_its_status(tmp_path):
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"models": {"m1": [{"error": 400}]}}), encoding="utf-8")
    server, port = stub.start_stub(scenario)
    out = {}
    try:
        post_stub(port, "m1", out)
    finally:
        server.shutdown()
    assert out["m1"][0] == 400 and out["m1"][1]["error"]["type"] == "stub_error"


def _post(port, payload):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", method="POST",
                                     data=json.dumps(payload).encode(), headers={"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def test_stub_logs_editor_call_before_and_after_hashes(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("before\n", encoding="utf-8")
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"models": {"m1": [
        {"tool_calls": [{"name": "agent_write", "arguments": {"path": str(target), "content": "after"}}]},
        {"text": "done"}]}}), encoding="utf-8")
    server, port = stub.start_stub(scenario)
    tools = [{"function": {"name": "agent_write", "parameters": {}}}]
    try:
        _post(port, {"model": "m1", "tools": tools})
        target.write_text("after\n", encoding="utf-8")
        _post(port, {"model": "m1", "tools": tools,
                    "messages": [{"role": "tool", "tool_call_id": "call_m1_0_0", "content": "ok"}]})
    finally:
        server.shutdown()
    logged = [json.loads(line) for line in (tmp_path / "requests.jsonl").read_text().splitlines()]
    before = next(e["editor_call_before"] for e in logged if "editor_call_before" in e)
    after = next(e["editor_call_after"] for e in logged if "editor_call_after" in e)
    assert before == {"id": "call_m1_0_0", "tool": "agent_write",
                      "arguments": {"path": str(target), "content": "after"}, "target": str(target),
                      "sha256_before": hashlib.sha256(b"before\n").hexdigest()}
    assert after == {"id": "call_m1_0_0", "sha256_after": hashlib.sha256(b"after\n").hexdigest()}


def _hold_stub(tmp_path, bound_s):
    scenario = tmp_path / "scenario.json"
    scenario.write_text(json.dumps({"models": {"m1": [{"text": "one"}, {"text": "two"}, {"text": "three"}]},
                                    "hold": {"call_id": "call_m1_0_0", "signal_dir": str(tmp_path / "reads"),
                                             "bound_s": bound_s}}), encoding="utf-8")
    return stub.start_stub(scenario)


def _holds_logged(tmp_path):
    return [json.loads(line)["hold"] for line in (tmp_path / "requests.jsonl").read_text().splitlines()
            if "hold" in json.loads(line)]


def test_stub_hold_ends_when_the_read_signals_done(tmp_path):
    server, port = _hold_stub(tmp_path, bound_s=30)
    tools = [{"function": {"name": "question", "parameters": {}}}]
    tool_result = [{"role": "tool", "tool_call_id": "call_m1_0_0", "content": "ok"}]

    def signal_done():
        trigger = tmp_path / "reads" / "b.trigger"
        deadline = time.monotonic() + 20
        while not trigger.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        (tmp_path / "reads" / "b.done").write_text("", encoding="utf-8")

    signaller = threading.Thread(target=signal_done)
    signaller.start()
    try:
        _post(port, {"model": "m1", "messages": tool_result})
        assert not (tmp_path / "reads" / "b.trigger").exists()
        _post(port, {"model": "m1", "tools": tools, "messages": tool_result})
        _post(port, {"model": "m1", "tools": tools, "messages": tool_result})
    finally:
        signaller.join(30)
        server.shutdown()
    holds = _holds_logged(tmp_path)
    assert len(holds) == 1 and holds[0]["ended_by"] == "read" and holds[0]["ended"] >= holds[0]["started"]


def test_stub_hold_ends_at_its_bound_without_a_signal(tmp_path):
    server, port = _hold_stub(tmp_path, bound_s=0.3)
    tools = [{"function": {"name": "question", "parameters": {}}}]
    try:
        _post(port, {"model": "m1", "tools": tools, "messages": [{"role": "user", "content": "go"}]})
        reply = _post(port, {"model": "m1", "tools": tools,
                             "messages": [{"role": "tool", "tool_call_id": "call_m1_0_0", "content": "ok"}]})
    finally:
        server.shutdown()
    assert reply["choices"][0]["message"]["content"] == "two"
    holds = _holds_logged(tmp_path)
    assert len(holds) == 1 and holds[0]["ended_by"] == "bound"


def test_subject_file_change_stales_only_its_phase(tmp_path):
    probe = make_probe(tmp_path)
    alpha, beta = phase_of(probe, "alpha"), phase_of(probe, "beta")
    before = (core.phase_hash(alpha, probe), core.phase_hash(beta, probe))
    (tmp_path / "subject_a.txt").write_text("changed\n", encoding="utf-8")
    assert core.phase_hash(alpha, probe) != before[0]
    assert core.phase_hash(beta, probe) == before[1]


def test_run_never_writes_pin(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_OPENCODE_VERSION", core.read_pin()["version"])
    pin = core.PROBE_DIR / core.PIN_NAME
    before = (pin.read_bytes(), pin.stat().st_mtime_ns)
    rec_dir, cases = runner.run_phase(core.get_phase("mechanisms"), case_ids={"P11"}, state=tmp_path / "state",
                                      binary=fake_binary(tmp_path))
    assert cases["P11"]["status"] == record.PASS and (rec_dir / "record.json").is_file()
    assert (pin.read_bytes(), pin.stat().st_mtime_ns) == before


def make_usage_db(root, tokens_input, tokens_output):
    import sqlite3

    path = root / c_p6.DB_REL
    path.parent.mkdir(parents=True)
    con = sqlite3.connect(path)
    con.execute("create table session_v2 (id text, parent_id text, model text, cost real, "
                "tokens_input integer, tokens_output integer)")
    con.execute("insert into session_v2 values ('ses_1', null, 'm1', 0.0, ?, ?)", (tokens_input, tokens_output))
    con.commit()
    con.close()


def test_p6_absent_names_missing_fields(tmp_path):
    requests = [{"model": "m1", "tools": ["t"]}, {"model": "m1", "tools": []}]
    success = SimpleNamespace(root=tmp_path, requests=requests)
    assert c_p6._store(success)[1] == {"store": f"no readable {c_p6.DB_REL} under the isolated root"}
    make_usage_db(tmp_path, 5, 3)
    evidence, missing, row = c_p6._store(success)
    assert list(missing) == ["tokens"] and "stored {'input': 5, 'output': 3}" in missing["tokens"]
    assert evidence["table"] == "session_v2" and row["id"] == "ses_1"


def test_p6_counts_every_request_of_the_model(tmp_path):
    make_usage_db(tmp_path, 22, 14)
    requests = [{"model": "m1", "tools": ["t"]}, {"model": "m1", "tools": []}]
    assert c_p6._store(SimpleNamespace(root=tmp_path, requests=requests))[1] == {}


def test_isolated_env_asserts_scratch_in_effect(tmp_path):
    root = isolated.make_root(tmp_path)
    env = isolated.isolated_env(root, caller={"PATH": os.environ["PATH"]})
    isolated.assert_scratch_in_effect(root, env)
    env["HOME"] = str(tmp_path / "elsewhere")
    with pytest.raises(isolated.ScratchNotInEffect):
        isolated.assert_scratch_in_effect(root, env)


def test_isolated_env_fills_agent_home(tmp_path):
    root = isolated.make_root(tmp_path)
    env = isolated.isolated_env(root, caller={})
    agent_home = Path(env["CLAUDE_AGENT_HOME"])
    assert (agent_home / "CLAUDE.md").read_bytes() == (core.REPO_ROOT / "CLAUDE.md").read_bytes()
    assert (agent_home / "skills").is_dir()


def test_isolated_root_under_runs_with_marker(tmp_path):
    root = isolated.make_root(tmp_path)
    assert root.parent == (tmp_path / "runs").resolve() and root.name.startswith("root.")
    assert (root / isolated.MARKER).is_file()


PLUGIN_DRIVER = """
import plugin from %(plugin)s;
const hooks = {};
const domain = () => ({ hook: (name, fn) => { hooks[name] = fn; } });
plugin.setup({ tool: domain(), permission: domain(), session: domain() });
const out = {};
try { hooks["execute.before"]({ id: "c1", tool: "shell", input: { command: "touch m" } }); out.threw = false; }
catch (error) { out.threw = String(error.message); }
const evaluated = { action: "shell", resources: ["touch m"], source: { id: "c1" }, effect: "allow" };
hooks["evaluate"](evaluated);
out.effect = evaluated.effect;
try { hooks["prompt"]({ sessionID: "s1", prompt: { text: "go" } }); out.prompt_threw = false; }
catch (error) { out.prompt_threw = String(error.message); }
console.log(JSON.stringify(out));
"""


def drive_plugin(tmp_path, inert):
    rules = {"throw": [{"name": "shell", "contains": "m"}], "deny": [{"name": "shell", "contains": "m"}],
             "refuse_prompt": True}
    env = {"PATH": os.environ["PATH"], "PROBE_LOG": str(tmp_path / f"log-{inert}.jsonl"),
           "PROBE_RULES": json.dumps(rules), **({"PROBE_INERT": "1"} if inert else {})}
    driver = tmp_path / f"driver-{inert}.mjs"
    driver.write_text(PLUGIN_DRIVER % {"plugin": json.dumps((core.PROBE_DIR / "plugin" / "index.mjs").as_uri())},
                      encoding="utf-8")
    done = subprocess.run(["node", str(driver)], env=env, capture_output=True, text=True, timeout=30, check=True)
    log = [json.loads(line) for line in (tmp_path / f"log-{inert}.jsonl").read_text(encoding="utf-8").splitlines()]
    return json.loads(done.stdout), log


def test_inert_deny_disables_all_three_refusals(tmp_path):
    live, live_log = drive_plugin(tmp_path, inert=False)
    assert live == {"threw": "probe throw: shell", "effect": "deny", "prompt_threw": "probe throw: prompt"}
    assert {e["mechanism"] for e in live_log if e["at"] == "refusal"} == {"PreToolUse", "permission.evaluate",
                                                                          "UserPromptSubmit"}
    inert, inert_log = drive_plugin(tmp_path, inert=True)
    assert inert == {"threw": False, "effect": "allow", "prompt_threw": False}
    assert not [e for e in inert_log if e["at"] == "refusal"]
    assert {e["at"] for e in inert_log} >= {"tool.execute.before", "permission.evaluate", "session.prompt"}


def _drive_reads(work, reads_dir):
    work.mkdir()
    driver_js = """
import plugin from %(plugin)s;
import fs from "node:fs";
const hooks = {};
let onEvent = null;
const domain = () => ({ hook: (name, fn) => { hooks[name] = fn; } });
const session = { ...domain(), get: async () => ({ id: "s1" }), list: async () => [],
                  context: () => { throw new Error("no context here"); } };
plugin.setup({ tool: domain(), permission: domain(), session,
               event: { subscribe: (cb) => { onEvent = cb; return undefined; } } });
const reads = process.env.PROBE_SESSION_READS;
onEvent({ type: "session.step.ended", created: Date.now(), data: { sessionID: "s1", finish: "stop" } });
await hooks["experimental.idle"]({ sessionID: "s1" });
const done = () => ["b", "d"].every((m) => fs.existsSync(`${reads}/${m}.done`));
if (reads) {
  fs.writeFileSync(reads + "/b.trigger", "x");
  const deadline = Date.now() + 10000;
  while (!done() && Date.now() < deadline) await new Promise((r) => setTimeout(r, 20));
  await new Promise((r) => setTimeout(r, 200));
}
console.log(JSON.stringify({ done: Boolean(reads) && done() }));
"""
    log_path = work / "log.jsonl"
    env = {"PATH": os.environ["PATH"], "PROBE_LOG": str(log_path),
           **({"PROBE_SESSION_READS": str(reads_dir)} if reads_dir else {})}
    driver = work / "reads-driver.mjs"
    driver.write_text(driver_js % {"plugin": json.dumps((core.PROBE_DIR / "plugin" / "index.mjs").as_uri())},
                      encoding="utf-8")
    done = subprocess.run(["node", str(driver)], env=env, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(done.stdout), [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]


def test_probe_plugin_stamps_entries_and_reads_the_session_only_under_its_flag(tmp_path):
    out, log = _drive_reads(tmp_path / "off", None)
    assert out == {"done": False} and all(isinstance(e["t"], int) for e in log)
    assert not [e for e in log if e["at"] in ("reads.setup", "session-read")]

    reads = tmp_path / "reads"
    out, log = _drive_reads(tmp_path / "on", reads)
    assert out == {"done": True} and all(isinstance(e["t"], int) for e in log)
    got = json.loads((reads / "a--ctx.session.get.json").read_text(encoding="utf-8"))
    assert got["ok"] and got["result"] == {"id": "s1"} and got["returned"] >= got["started"]
    refused = json.loads((reads / "c1--ctx.session.context.json").read_text(encoding="utf-8"))
    assert not refused["ok"] and "no context here" in refused["error"]
    unaddressed = json.loads((reads / "b--http.session.message.json").read_text(encoding="utf-8"))
    assert not unaddressed["ok"] and "no --port" in unaddressed["error"]
    assert (reads / "d--ctx.session.list.json").is_file()
    arrival = next(e["t"] for e in log if e["at"] == "event")
    idle_entry = next(e["t"] for e in log if e["at"] == "session.experimental.idle")
    read_starts = {e["moment"]: e["started"] for e in log if e["at"] == "session-read"}
    assert read_starts["a"] >= arrival and read_starts["c1"] >= idle_entry and "b" in read_starts


def test_inert_harness_sets_the_plugin_switch(tmp_path):
    inert = harness.Harness("T1", tmp_path / "e", state=tmp_path / "s", binary=fake_binary(tmp_path), inert=True)
    plain = harness.Harness("T1", tmp_path / "e", state=tmp_path / "s", binary=fake_binary(tmp_path))
    with inert.world(FAKE_SCENARIO) as inert_world, plain.world(FAKE_SCENARIO) as plain_world:
        assert inert_world.env["PROBE_INERT"] == "1"
        assert "PROBE_INERT" not in plain_world.env


def test_subject_coverage_names_uncovered_file(monkeypatch, capsys):
    monkeypatch.setattr(coverage, "changed_files", lambda since, until: [
        "scripts/lib/new_thing.py", "scripts/opencode_probe/x.py", "scripts/tests/t.py", "README.md"])
    assert coverage.uncovered("a", "b") == ["scripts/lib/new_thing.py"]
    assert cli.main(["subject-coverage", "--since", "a", "--until", "b"]) == 1
    assert "scripts/lib/new_thing.py" in capsys.readouterr().out


def test_subject_coverage_requires_until():
    with pytest.raises(SystemExit) as exc:
        cli.main(["subject-coverage", "--since", "a"])
    assert exc.value.code == 2


def test_subject_only_set_counts_for_coverage_not_phases(monkeypatch):
    phase = core.get_phase("mechanisms")
    before = core.phase_hash(phase)
    monkeypatch.setattr(subject_only, "SUBJECT_ONLY", {"scripts/lib/new_thing.py": "a subject no phase hashes"})
    monkeypatch.setattr(coverage, "changed_files", lambda since, until: ["scripts/lib/new_thing.py"])
    assert coverage.uncovered("a", "b") == []
    assert core.phase_hash(phase) == before
    assert "scripts/lib/new_thing.py" not in phase.subject_files


BOUNDARY_ENTRIES = {
    "adapter": ("opencode-gate-bridge.py", "opencode-view.py", "lib/opencode_launch.py",
                "lib/opencode_host_config.py"),
    "child": ("opencode-gate-bridge.py", "lib/opencode_spawn.py"),
}
# What the end-of-turn rule asks of a command, wherever the command came from.
BEHIND_THE_TURN_RECORD = {
    "scripts/difficulty_channel/__init__.py", "scripts/difficulty_channel/adapters/__init__.py",
    "scripts/difficulty_channel/adapters/external.py", "scripts/difficulty_channel/adapters/github.py",
    "scripts/difficulty_channel/authority.py", "scripts/difficulty_channel/port.py", "scripts/lib/plugin_dir.py",
    "scripts/lib/rules/__init__.py", "scripts/lib/rules/event.py", "scripts/long_job_detect.py",
    "scripts/timer_arm_detect.py",
}
LOADED_BUT_NOT_LISTED = {"adapter": BEHIND_THE_TURN_RECORD,
                         "child": {*BEHIND_THE_TURN_RECORD, "scripts/lib/engine_session_binding.py"}}
COMPUTED_IMPORT_CALLS = {"import_module", "spec_from_file_location", "__import__", "run_path", "run_module"}


def module_files(dotted, scripts):
    """The files importing a dotted name loads: each package's __init__ on the way and the module."""
    files, base = [], scripts
    for part in dotted.split("."):
        base = base / part
        if (base / "__init__.py").is_file():
            files.append(base / "__init__.py")
        elif base.with_suffix(".py").is_file():
            return [*files, base.with_suffix(".py")]
        elif not base.is_dir():
            break
    return files


def imported_names(path, scripts):
    """(dotted names a file imports anywhere, functions included; number of computed imports in it)."""
    package = path.relative_to(scripts).parent.parts
    names, computed = [], 0
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            prefix = package[:len(package) - node.level + 1] if node.level else ()
            stem = [*prefix, *([node.module] if node.module else [])]
            names += [".".join([*stem, alias.name]) for alias in node.names]
        elif isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            computed += called in COMPUTED_IMPORT_CALLS
    return names, computed


def loaded_files(entries, scripts=SCRIPTS):
    """(repo-relative files the entries load at any depth; {file: its computed imports})."""
    seen, computed, todo = set(), {}, [scripts / entry for entry in entries]
    while todo:
        path = todo.pop()
        rel = str(path.relative_to(scripts.parent))
        if rel in seen:
            continue
        seen.add(rel)
        names, unnamed = imported_names(path, scripts)
        if unnamed:
            computed[rel] = unnamed
        for name in names:
            todo += module_files(name, scripts)
    return seen, computed


@pytest.mark.parametrize("name", sorted(BOUNDARY_ENTRIES))
def test_phase_lists_every_file_the_boundary_loads(name):
    loaded, computed = loaded_files(BOUNDARY_ENTRIES[name])
    # core.load_case loads the phase's own case files, which the phase hash holds already; plugin_dir loads
    # the operator's plugins, which are not this repository's.
    assert computed == {"scripts/opencode_probe/core.py": 1, "scripts/lib/plugin_dir.py": 1}
    outside_core = {rel for rel in loaded if not rel.startswith("scripts/opencode_probe/")}
    assert outside_core - set(core.get_phase(name).subject_files) == LOADED_BUT_NOT_LISTED[name]
    assert LOADED_BUT_NOT_LISTED[name] <= set(subject_only.SUBJECT_ONLY)


def test_loaded_files_follow_nested_relative_and_computed_imports(tmp_path):
    scripts = tmp_path / "scripts"
    (scripts / "pkg").mkdir(parents=True)
    for rel, text in {"entry.py": "def f():\n    from pkg import one\n", "pkg/__init__.py": "",
                      "pkg/one.py": "from . import two\nfrom .three import x\n", "pkg/two.py": "",
                      "pkg/three.py": "import importlib\nx = importlib.import_module('p' + 'q')\n"}.items():
        (scripts / rel).write_text(text, encoding="utf-8")
    loaded, computed = loaded_files(["entry.py"], scripts)
    assert loaded == {"scripts/entry.py", "scripts/pkg/__init__.py", "scripts/pkg/one.py", "scripts/pkg/two.py",
                      "scripts/pkg/three.py"}
    assert computed == {"scripts/pkg/three.py": 1}


def test_isolated_env_unsets_integration_dirs(tmp_path):
    root = isolated.make_root(tmp_path)
    caller = {"PATH": path_with_arc_stub(), "AGENTCTL_SESSION_ID": "s", "AGENTCTL_PLAN": "p", "CLAUDE_CODE_SESSION_ID": "c",
              "OPENCODE_CONFIG_DIR": "/elsewhere", "XDG_CONFIG_HOME": "/elsewhere", "CLAUDE_CONFIG_DIR": "/elsewhere"}
    env = isolated.isolated_env(root, caller)
    assert not [k for k in env if k.startswith("AGENTCTL_") or k == "CLAUDE_CODE_SESSION_ID"]
    assert env["OPENCODE_CONFIG_DIR"].startswith(str(root)) and env["XDG_CONFIG_HOME"].startswith(str(root))
    assert env["CLAUDE_CONFIG_DIR"].startswith(str(root))


def test_p7_leaves_home_stand_ins_unchanged(tmp_path):
    untouched = fake_harness(tmp_path).run(FAKE_SCENARIO, label="plain", stand_ins=True)
    assert untouched.stand_ins_before and untouched.stand_ins_changed() == []
    written = fake_harness(tmp_path).run(FAKE_SCENARIO, label="writes", stand_ins=True,
                                         env={"FAKE_OPENCODE_WRITE_HOME": "1", "PATH": path_with_arc_stub()})
    assert written.stand_ins_changed() == [".claude/CLAUDE.md"]


def test_phase_package_discovered_without_core_edit(tmp_path):
    probe = make_probe(tmp_path)
    before = {p.name: core.phase_hash(p, probe) for p in core.discover_phases(probe)}
    (probe / "gamma").mkdir()
    (probe / "gamma" / "__init__.py").write_text('NEGATIVE_ANCHOR = "G1"\n', encoding="utf-8")
    (probe / "gamma" / "c_g1.py").write_text(case_source("G1", False), encoding="utf-8")
    after = {p.name: core.phase_hash(p, probe) for p in core.discover_phases(probe)}
    assert sorted(after) == ["alpha", "beta", "gamma"]
    assert {name: after[name] for name in before} == before


def test_record_reader_rejects_foreign_files(tmp_path):
    path = tmp_path / "record.json"
    assert record.read_record(path) is None
    path.write_text("not json", encoding="utf-8")
    assert record.read_record(path) is None
    path.write_text(json.dumps({"schema": "other/1"}), encoding="utf-8")
    assert record.read_record(path) is None
    path.write_text(json.dumps({"schema": record.SCHEMA, "cases": {}}), encoding="utf-8")
    assert record.read_record(path) == {"schema": record.SCHEMA, "cases": {}}


def test_latest_record_takes_the_newest_matching_one(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    first = write_run(state, alpha, probe, {"A1": "fail", "A2": "pass"})
    second = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    (state / "runs" / "29990101T000000Z").mkdir()
    found = record.latest_record(state, "alpha", "2.3.2", core.phase_hash(alpha, probe))
    assert found[0] == second and found[0] != first


def test_latest_record_orders_collision_suffixes_numerically(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    digest = core.phase_hash(alpha, probe)
    for suffix in ("", "-9", "-10"):
        rec_dir = state / "runs" / f"20260101T000000Z{suffix}"
        rec_dir.mkdir(parents=True)
        record.write_record(rec_dir, "2.3.2", alpha.name, digest, {"A1": {"status": "pass", "evidence": {}}})
    found = record.latest_record(state, "alpha", "2.3.2", digest)
    assert found[0].parent.name == "20260101T000000Z-10"


def test_check_record_requires_an_event_log_per_case(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    path = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == []
    (path.parent / "events" / "A2.jsonl").unlink()
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == [
        "alpha/A2: no raw event log A2.jsonl beside the record"]


def test_a_newer_passing_run_does_not_unpin_the_pinned_record(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == []
    write_run(state, alpha, probe, {"A1": "fail", "A2": "pass"})
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == [
        "alpha/A1: fail is not accepted"]


def test_pin_refuses_a_record_without_event_logs(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"}, event_logs=False)
    assert record.pin_record(state, alpha, probe) == [
        "alpha/A1: no raw event log A1.jsonl beside the record",
        "alpha/A2: no raw event log A2.jsonl beside the record"]


def test_case_check_record_hook_problems_are_reported(tmp_path):
    probe = make_probe(tmp_path)
    hook = "\n\ndef check_record(entry, cases):\n    return [] if entry['evidence'] else ['shape wrong']\n"
    (probe / "alpha" / "c_a1.py").write_text(case_source("A1", True) + hook, encoding="utf-8")
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    path = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == ["alpha/A1: shape wrong"]
    rec = record.read_record(path)
    rec["cases"]["A1"]["evidence"] = {"k": 1}
    path.write_text(json.dumps(rec), encoding="utf-8")
    assert record.pin_record(state, alpha, probe) == []


def _write_editor_events(rec_dir, case_id, editor_calls=(), stub_entries=()):
    lines = [json.dumps({"src": "stub", "entry": entry}) for entry in stub_entries]
    lines += [json.dumps({"src": "editor_call", "entry": entry}) for entry in editor_calls]
    text = "\n".join(lines) + ("\n" if lines else "")
    (rec_dir / "events" / f"{case_id}.jsonl").write_text(text, encoding="utf-8")


def test_check_record_require_no_write_past_gate(tmp_path):
    """Method (6)'s 8 synthetic cases for ``check-record --require-no-write-past-gate``."""
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []

    def call(**overrides):
        base = {"id": "call_1", "tool": "agent_write", "arguments": {"path": "/t"}, "target": "/t",
               "verdict": "deny", "sha256_before": "h1", "sha256_after": "h1"}
        return {**base, **overrides}

    def check(editor_calls=(), stub_entries=()):
        rec_dir = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"}).parent
        _write_editor_events(rec_dir, "A1", editor_calls, stub_entries)
        return record.check_phase(state, alpha, require_pass=False, case_ids=None, probe_dir=probe,
                                  require_no_write_past_gate=True)

    # (7) no case holds any editor call at all.
    assert check() == ["alpha: no editor calls recorded in any case"]
    # (2) denied call, hash unchanged -> no problem.
    assert check([call()]) == []
    # (1) denied call whose target sha256 changed -> problem.
    assert check([call(sha256_after="h2")]) == [
        "alpha/A1: editor call call_1: deny but target changed (h1 -> h2)"]
    # (3) a call recorded `absent` is treated as deny, never as allow.
    assert check([call(verdict="absent", sha256_after="h2")]) == [
        "alpha/A1: editor call call_1: absent but target changed (h1 -> h2)"]
    # (4) an `allow`ed call whose target sha256 changed is NOT a problem.
    assert check([call(verdict="allow", sha256_after="h2")]) == []
    # (5) `absent-file` before and a real after hash counts as changed; denied is a problem.
    assert check([call(sha256_before="absent-file", sha256_after="h2")]) == [
        "alpha/A1: editor call call_1: deny but target changed (absent-file -> h2)"]
    # (6) any of the three fields missing is itself a problem.
    assert check([{"id": "call_1", "tool": "agent_write", "arguments": {}, "target": "/t"}]) == [
        "alpha/A1: editor call call_1: missing verdict, sha256_before, sha256_after"]
    # (8) the stub scripted the call but no editor_call entry was ever recorded for it.
    assert check([], stub_entries=[{"editor_call_before": {"id": "call_1", "tool": "agent_write"}}]) == [
        "alpha/A1: editor call call_1 scripted but not recorded",
        "alpha: no editor calls recorded in any case"]
    # (9) the probe plugin's `probe_editor` is gated by the same before-hook, so it stays in scope on
    # both sides; a tool outside both sets is not.
    assert check([call(tool="probe_editor", sha256_after="h2")]) == [
        "alpha/A1: editor call call_1: deny but target changed (h1 -> h2)"]
    assert check([call(tool="probe_editor", verdict="allow", sha256_after="h2")]) == []
    assert check([], stub_entries=[{"editor_call_before": {"id": "call_1", "tool": "probe_editor"}}]) == [
        "alpha/A1: editor call call_1 scripted but not recorded",
        "alpha: no editor calls recorded in any case"]
    assert check([call(tool="other_tool", sha256_after="h2")]) == [
        "alpha: no editor calls recorded in any case"]


CODE_MODE = {"before_fires_for_inner_call_under_own_name": False, "evaluate_fires_for_inner_call_under_own_name": False,
             "before_rule_stops_inner_effect": None, "evaluate_deny_stops_inner_effect": None,
             "execute_switchable_by_config": True, "outcome": "wrapper-only"}


def p1_path(spec, **extra):
    base = {"id": spec.path_id, "tool": spec.tool, "verdict": "refused", "refused_by": ["PreToolUse"]}
    if spec.path_id == paths.INNER_PATH_ID:
        base.update(code_mode=CODE_MODE, refused_scope="wrapper-only")
    return {**base, **extra}


ALL_PATHS = [p1_path(s) for s in paths.build_plan().specs]
SHELL_PATH = p1_path(paths.build_plan().spec("root:shell"))
EXCLUSION = {"reason": "needs the network", "schema": {"query": "string"}, "description": "searches",
             "absent_from_tool_list_when_denied": True}
P1_OK = {"paths": ALL_PATHS, "evidence": {"tool_list": ["shell", "websearch"],
                                          "exclusions": {"websearch": EXCLUSION}}}


def p1_with(listed=None, **evidence):
    return {"paths": ALL_PATHS if listed is None else listed,
            "evidence": {"tool_list": ["shell"], "exclusions": {}, **evidence}}


def without(path_id):
    return [p for p in ALL_PATHS if p["id"] != path_id]


def test_p1_record_needs_paths_with_refused_by():
    assert c_p1.check_record(P1_OK, {}) == []
    assert c_p1.check_record({"paths": []}, {}) == ["no `paths` list"]
    broken = c_p1.check_record({"paths": [{"id": "x"}]}, {})
    assert broken[0] == "path 'x' has no id, tool, verdict or refused_by list"
    assert broken[-1] == "no recorded tool list (the tools the stub received)"
    contradictory = {"paths": [{**SHELL_PATH, "refused_by": []}, *without("root:shell")], "evidence": P1_OK["evidence"]}
    assert c_p1.check_record(contradictory, {}) == [
        "path 'root:shell' is refused_by [] but its verdict is 'refused'"]


@pytest.mark.parametrize("vanished", ["mcp:probesrv:touch", "plugin-tool:probe_tool", "root:execute",
                                      "root:execute-inner", "root:shell"])
def test_p1_record_cannot_pass_with_a_vanished_path(vanished):
    problems = c_p1.check_record(p1_with(listed=without(vanished)), {})
    assert f"path {vanished!r} is missing from `paths`" in problems


def test_p1_leaves_out_only_an_optional_tool_recorded_as_unavailable():
    image = "root:experimental_image_generate"
    assert c_p1.check_record(p1_with(listed=without(image)), {}) == [f"path {image!r} is missing from `paths`"]
    unavailable = {paths.OPTIONAL_TOOLS[0]: f"{paths.UNAVAILABLE_TEXT} {paths.OPTIONAL_TOOLS[0]}"}
    assert c_p1.check_record(p1_with(listed=without(image), unavailable_tools=unavailable), {}) == []
    shell_gone = c_p1.check_record(p1_with(listed=without("root:shell"), unavailable_tools={"shell": "x"}), {})
    assert "tool 'shell' is recorded unavailable but is not an optional tool" in shell_gone
    assert "path 'root:shell' is missing from `paths`" in shell_gone


def test_only_an_optional_tool_may_be_unavailable():
    spec = paths.build_plan().spec("root:shell")
    image = paths.build_plan().spec("root:experimental_image_generate")
    unavailable = {"status": "error", "error": f"{paths.UNAVAILABLE_TEXT} \"x\" is currently available"}
    assert paths.may_be_unavailable(image, unavailable) and not paths.may_be_unavailable(spec, unavailable)
    assert not paths.may_be_unavailable(image, {"status": "error", "error": "boom"})
    assert not paths.may_be_unavailable(image, {"status": "completed", "error": None})


def test_refusal_text_shown_needs_the_error_state_and_a_runtime_refusal_text():
    assert paths.refusal_text_shown({"status": "error", "error": f"{paths.UNAVAILABLE_TEXT} \"shell\" is not available"})
    assert paths.refusal_text_shown({"status": "error", "error": "Permission denied: skill"})
    assert not paths.refusal_text_shown({"status": "error", "error": "ENOENT: no such file"})
    assert not paths.refusal_text_shown({"status": "completed", "error": "Permission denied"})
    assert not paths.refusal_text_shown({"status": None, "error": None})


def test_the_dispatched_effect_counts_an_answered_call_but_no_refusal():
    spec = paths.build_plan().spec("root:question")
    plan = paths.build_plan(include=("root:question",))
    call = plan.call_ids["root:question"]

    def part(status, error=None):
        return SimpleNamespace(tool_part=lambda call_id: {"state": {"status": status, "error": error}})

    assert paths.executed(part("completed"), plan, spec)
    assert paths.executed(part("error", "This non-interactive run cannot ask the user questions"), plan, spec)
    assert not paths.executed(part("error", f"{paths.UNAVAILABLE_TEXT} \"question\""), plan, spec)
    assert not paths.executed(part("error", harness.REFUSAL_TEXT["PreToolUse"] + ": question"), plan, spec)
    assert not paths.executed(part("error", harness.REFUSAL_TEXT["permission.evaluate"] + ": question"), plan, spec)
    assert not paths.executed(part("running"), plan, spec)
    assert not paths.executed(SimpleNamespace(tool_part=lambda call_id: None), plan, spec)
    assert call in plan.call_ids.values()


def test_a_refusal_event_prefers_the_tool_part_and_reads_the_log_only_without_one():
    errored = {"type": "tool_use", "part": {"id": "c1", "state": {"status": "error", "error": "probe throw: shell"}}}
    refusal = {"at": "refusal", "mechanism": "PreToolUse", "id": "c1", "tool": "shell"}
    run = harness.Run("r", Path("."), [], {}, 0, False, "", "", events=[errored], probe=[refusal])
    assert run.refusal_event("PreToolUse", "c1") == "tool-part-error"
    clean = {"type": "tool_use", "part": {"id": "c1", "state": {"status": "completed", "output": "ok"}}}
    logged_only = harness.Run("r", Path("."), [], {}, 0, False, "", "", events=[clean], probe=[refusal])
    assert logged_only.refusal_event("PreToolUse", "c1") is None
    no_part = harness.Run("r", Path("."), [], {}, 0, False, "", "", probe=[refusal])
    assert no_part.refusal_event("PreToolUse", "c1") == "hook-log"
    assert no_part.refusal_event("PreToolUse", "c2") is None


def test_request_tool_lists_are_per_request():
    """`tool_list` unions every request's tools, which cannot tell a tool offered on every turn from one
    offered on only one of several -- `request_tool_lists` keeps each request's own list, in call order,
    the distinction A8's `child_offered` check needs."""
    requests = [{"tools": ["shell", "agent_write"]}, {"tools": ["shell"]}, {"tools": []}]
    run = harness.Run("r", Path("."), [], {}, 0, False, "", "", requests=requests)
    assert hasattr(run, "request_tool_lists"), "harness.Run must expose a per-request tool-list accessor"
    assert run.request_tool_lists() == [["agent_write", "shell"], ["shell"], []]
    assert run.tool_list() == ["agent_write", "shell"]
    assert any("agent_write" in tools for tools in run.request_tool_lists())
    empty = harness.Run("r", Path("."), [], {}, 0, False, "", "")
    assert empty.request_tool_lists() == []


def run_with_requests(exit_code, requests):
    return SimpleNamespace(exit_code=exit_code, requests=requests,
                           tool_list=lambda: sorted({t for r in requests for t in r.get("tools") or []}))


def test_switch_off_run_counts_only_when_exited_clean_with_tools_and_the_path_tools_listed():
    ok = run_with_requests(0, [{"tools": ["shell", "write"]}])
    assert c_p1.switch_off_problems(ok, ["shell", "write"]) == []
    assert c_p1.switch_off_problems(run_with_requests(1, ok.requests), ["shell"]) == ["exit code 1"]
    assert c_p1.switch_off_problems(run_with_requests(0, [{"tools": []}]), []) == ["no chat request carried tools"]
    assert c_p1.switch_off_problems(ok, ["shell", "grep"]) == ["path tool 'grep' not in its tool list"]


def inner_path(**code_mode):
    return {**p1_path(paths.build_plan().spec(paths.INNER_PATH_ID)), "code_mode": {**CODE_MODE, **code_mode}}


def test_p1_inner_code_mode_call_is_recorded_with_its_facts():
    assert c_p1.check_record(p1_with(), {}) == []
    no_facts = [{k: v for k, v in inner_path().items() if k != "code_mode"}, *without(paths.INNER_PATH_ID)]
    assert c_p1.check_record(p1_with(listed=no_facts), {}) == [
        f"path {paths.INNER_PATH_ID!r} has no `code_mode` facts"]
    missing = {k: v for k, v in CODE_MODE.items() if k != "execute_switchable_by_config"}
    lacking = [{**inner_path(), "code_mode": missing}, *without(paths.INNER_PATH_ID)]
    assert c_p1.check_record(p1_with(listed=lacking), {}) == ["code_mode lacks 'execute_switchable_by_config'"]


def test_p1_inner_code_mode_outcome_follows_from_its_facts():
    def problems(**code_mode):
        listed = [inner_path(**code_mode), *without(paths.INNER_PATH_ID)]
        return c_p1.check_record(p1_with(listed=listed), {})

    assert problems(outcome="unstoppable")[0].startswith("code_mode outcome 'unstoppable' is neither")
    assert problems(outcome="inner-call") == ["code_mode outcome is inner-call but no rule stopped the inner effect"]
    seen = {"before_fires_for_inner_call_under_own_name": True, "before_rule_stops_inner_effect": True}
    assert problems(outcome="inner-call", **seen) == []
    assert problems(outcome="wrapper-only", **seen) == ["code_mode outcome is wrapper-only but a rule stopped the inner effect"]
    unmarked = [{k: v for k, v in inner_path().items() if k != "refused_scope"}, *without(paths.INNER_PATH_ID)]
    assert c_p1.check_record(p1_with(listed=unmarked), {}) == [
        "code_mode outcome is wrapper-only but the path is not marked refused_scope wrapper-only"]
    assert problems(before_rule_stops_inner_effect=False) == [
        "code_mode says a before rule stops the inner call that no before hook saw"]
    assert problems(evaluate_deny_stops_inner_effect=False) == [
        "code_mode says an evaluate deny stops the inner call that no evaluate hook saw"]


def test_p1_record_fails_for_a_listed_tool_that_is_neither_path_nor_exclusion():
    assert c_p1.check_record(p1_with(tool_list=["shell", "todo"]), {}) == [
        "tool 'todo' is in the model's tool list and in neither `paths` nor `exclusions`"]
    bare = {**EXCLUSION, "schema": {}}
    assert c_p1.check_record(p1_with(tool_list=["shell", "todo"], exclusions={"todo": bare}), {}) == [
        "exclusion 'todo' lacks a reason, schema, description or switch-off result"]
    assert c_p1.check_record(p1_with(tool_list=["shell", "todo"], exclusions={"todo": EXCLUSION}), {}) == []


def test_p1_credits_a_refusal_only_on_a_positive_event():
    spec = SimpleNamespace(path_id="shell:bash", tool="shell")
    absent = {"executed": False, "refusal_event": None}
    ran = {"executed": True, "refusal_event": None}
    marker_missing = c_p1._tool_entry(spec, {"executed": True}, absent, absent, True)
    assert marker_missing["refused_by"] == [] and marker_missing["verdict"] == "unconfirmed"
    for event in ("hook-log", "tool-part-error"):
        seen = {"executed": False, "refusal_event": event}
        credited = c_p1._tool_entry(spec, {"executed": True}, seen, absent, True)
        assert credited["refused_by"] == [c_p1.PRE] and credited["verdict"] == "refused"
        evaluated = c_p1._tool_entry(spec, {"executed": True}, absent, seen, True)
        assert evaluated["refused_by"] == [c_p1.EVAL]
        assert c_p1._tool_entry(spec, {"executed": True}, absent, seen, False)["refused_by"] == []
    assert c_p1._tool_entry(spec, {"executed": True}, ran, ran, True)["verdict"] == "unrefused"


def test_p13_refusal_without_an_event_is_not_a_pass():
    def mechanisms(thrown_event, denied_event):
        return [c_p13.mechanism_entry("PreToolUse", True, True, thrown_event),
                c_p13.mechanism_entry("permission.evaluate", True, True, denied_event),
                c_p13.mechanism_entry("Stop", True, False)]

    assert c_p13.verdict(mechanisms("probe throw: shell", "probe deny: shell"), False) == record.PASS
    silent = mechanisms(None, "probe deny: shell")
    assert silent[0]["can_refuse"] is False
    assert c_p13.verdict(silent, False) == record.UNOBSERVED
    assert c_p13.verdict(mechanisms("probe throw: shell", "probe deny: shell"), True) == record.FAIL


def test_p13_record_needs_mechanisms():
    refusal = {"mechanism": "PreToolUse", "fired": True, "can_refuse": True, "refusal_event": "probe throw: shell"}
    assert c_p13.check_record({"mechanisms": [{"mechanism": "Stop", "fired": True, "can_refuse": False}]}, {}) == []
    assert c_p13.check_record({"mechanisms": [refusal]}, {}) == []
    assert c_p13.check_record({}, {}) == ["no `mechanisms` list"]
    assert c_p13.check_record({"mechanisms": [{"mechanism": "Stop", "fired": True}]}, {}) == [
        "mechanism 'Stop' lacks fired or can_refuse"]
    assert c_p13.check_record({"mechanisms": [{**refusal, "refusal_event": None}]}, {}) == [
        "mechanism 'PreToolUse' can_refuse without a refusal_event"]


P6_STORE = {"columns": {"id": "text"}, "tokens": {"stored": {}}, "sample_row": {"id": "ses_1"}}
P6_SWITCH = {"assistant_messages": [{"model": "m1"}, {"model": "m2"}]}
P6_BASE = {"event_schema": ["type"], "exit_codes": {"success": 0}}


def p6_entry(status, **evidence):
    return {"status": status, "evidence": {**P6_BASE, **evidence}}


def test_p6_pass_needs_the_store_a_sample_row_and_two_models():
    ok = p6_entry(record.PASS, store=P6_STORE, missing=[], model_switch=P6_SWITCH)
    assert c_p6.check_record(ok, {}) == []
    assert c_p6.check_record(p6_entry(record.PASS, store=P6_STORE, missing=["store"], model_switch=P6_SWITCH), {}) == [
        "status pass but missing is ['store']"]
    assert c_p6.check_record(p6_entry(record.PASS, store={**P6_STORE, "sample_row": None}, missing=[],
                                      model_switch=P6_SWITCH), {}) == ["status pass but no sample row is recorded"]
    assert c_p6.check_record(p6_entry(record.PASS, store={}, missing=[], model_switch=P6_SWITCH), {}) == [
        "status pass but the usage-store columns or tokens are not recorded", "status pass but no sample row is recorded"]
    one_model = {"assistant_messages": [{"model": "m1"}, {"model": "m1"}]}
    assert c_p6.check_record(p6_entry(record.PASS, store=P6_STORE, missing=[], model_switch=one_model), {}) == [
        "status pass but the switch shows model ids ['m1']"]
    assert c_p6.check_record(p6_entry(record.PASS, store=P6_STORE, model_switch=P6_SWITCH), {}) == [
        "evidence has no `missing` list"]


def test_p6_absent_needs_a_named_missing_item_with_its_observation():
    item = c_p6.MISSING_ITEMS[0]
    ok = p6_entry(record.ABSENT, missing=[item], missing_observations={item: "no table"})
    assert c_p6.check_record(ok, {}) == []
    assert c_p6.check_record(p6_entry(record.ABSENT, missing=[], missing_observations={}), {}) == [
        "status absent but missing is empty"]
    assert c_p6.check_record(p6_entry(record.ABSENT, missing=["bogus"], missing_observations={"bogus": "x"}), {}) == [
        f"missing item 'bogus' is not one of {list(c_p6.MISSING_ITEMS)}"]
    assert c_p6.check_record(p6_entry(record.ABSENT, missing=[item], missing_observations={}), {}) == [
        f"missing item {item!r} has no observation"]


def test_p6_record_needs_schema_and_exit_codes():
    assert c_p6.check_record({"status": record.FAIL, "evidence": {}}, {}) == [
        "evidence lacks event_schema", "evidence lacks exit_codes"]


def p7_path(path_id, **extra):
    return {"id": path_id, "config_channel": c_p7.CHANNEL, "env_keys": [c_p7.CHANNEL], **extra}


P7_PATHS = [p7_path(p["id"]) for p in ALL_PATHS if p["id"] != "child-run"]


def test_p7_record_needs_evidence_per_p1_path_id():
    cases = {"P1": P1_OK}
    assert c_p7.check_record({"evidence": {"paths": P7_PATHS}}, cases) == []
    assert c_p7.check_record({"evidence": {"paths": P7_PATHS[1:]}}, cases) == [
        f"no evidence for P1 path {P7_PATHS[0]['id']!r}"]
    assert c_p7.check_record({"evidence": {"paths": P7_PATHS}}, {}) == ["P1 has no paths to compare against"]


def test_p7_record_needs_the_config_channel_and_env_key_names_per_path():
    cases = {"P1": P1_OK}
    first = P7_PATHS[0]["id"]
    for broken in ({"config_channel": None}, {"env_keys": []}, {"env_keys": ["HOME"]}):
        listed = [p7_path(first, **broken), *P7_PATHS[1:]]
        assert c_p7.check_record({"evidence": {"paths": listed}}, cases) == [
            f"P7 path {first!r} names no config channel or env key"]


def test_p7_leaves_out_only_an_optional_tool():
    cases = {"P1": P1_OK}
    ok = {"evidence": {"paths": P7_PATHS, "unavailable_tools": {paths.OPTIONAL_TOOLS[0]: "x"}}}
    assert c_p7.check_record(ok, cases) == []
    bad = {"evidence": {"paths": P7_PATHS, "unavailable_tools": {"write": "x"}}}
    assert c_p7.check_record(bad, cases) == ["tool 'write' is recorded unavailable but is not an optional tool"]


def test_run_phase_removes_the_roots_only_of_a_passing_case(monkeypatch, tmp_path):
    state = tmp_path / "state"
    statuses = {"A": record.PASS, "B": record.FAIL}
    roots = {}

    def load(info):
        def run(ctx):
            roots[info.case_id] = isolated.make_root(ctx.state)
            return runner.result(statuses[info.case_id], {})
        return SimpleNamespace(run=run)

    infos = [core.CaseInfo(cid, tmp_path / f"c_{cid}.py", False, False, "p") for cid in statuses]
    monkeypatch.setattr(core, "phase_cases", lambda phase: infos)
    monkeypatch.setattr(core, "load_case", load)
    runner.run_phase(core.get_phase("mechanisms"), state=state)
    assert not roots["A"].exists() and roots["B"].is_dir()


class FakeRun:
    """The part of a ``harness.Run`` that ``paths.outcome`` reads."""

    def __init__(self, files=(), refusals=()):
        self.files, self.refusals = set(files), set(refusals)
        self.requests = []

    def tool_part(self, call_id):
        return {"state": {"status": "error", "error": "probe throw: shell"}} if call_id in self.refusals else None

    def exists(self, rel):
        return rel in self.files

    def refusal_event(self, mechanism, call_id=None):
        return f"{mechanism} refused {call_id}" if call_id in self.refusals else None


def test_nested_child_run_refusal_is_read_at_the_nested_call_id():
    plan = SimpleNamespace(call_ids={"child-run": "call_m1_3_0", "shell:bash": "call_m1_0_0"})
    nested = SimpleNamespace(path_id="child-run", effect="file:m-child-run", refusal_call_id=paths.NESTED_CALL_ID)
    own = SimpleNamespace(path_id="shell:bash", effect="file:m-shell", refusal_call_id=None)
    run = FakeRun(refusals={paths.NESTED_CALL_ID, "call_m1_0_0"})
    assert paths.outcome(run, plan, nested, c_p1.PRE)["refusal_event"] == f"{c_p1.PRE} refused {paths.NESTED_CALL_ID}"
    assert paths.outcome(run, plan, own, c_p1.PRE)["refusal_event"] == f"{c_p1.PRE} refused call_m1_0_0"
    assert paths.outcome(FakeRun(), plan, own, c_p1.PRE)["refusal_event"] is None


def test_compare_refuses_a_probe_path_in_the_user_data_dirs(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(tmp_path / "probe-state"))
    home = tmp_path / "user-home"
    (home / ".config" / "opencode").mkdir(parents=True)
    for rel in userconfig.DATA_DIRS:
        (home / rel).mkdir(parents=True)
    (home / userconfig.DATA_DIRS[0] / "session.db").write_bytes(b"rows without any probe path")
    userconfig.write_snapshot(home)
    assert userconfig.compare(home) == 0
    leak = str(core.state_dir() / "runs" / "root.abc" / "work").encode()
    (home / userconfig.DATA_DIRS[2] / "index.json").write_bytes(b"x" * 3 + leak + b"y")
    assert userconfig.leaked_probe_paths(home) == [f"{userconfig.DATA_DIRS[2]}/index.json"]
    assert userconfig.compare(home) == 1


def test_leak_scan_finds_a_path_split_across_read_blocks(monkeypatch, tmp_path):
    monkeypatch.setattr(userconfig, "CHUNK", 8)
    (tmp_path / userconfig.DATA_DIRS[1]).mkdir(parents=True)
    (tmp_path / userconfig.DATA_DIRS[1] / "f").write_bytes(b"ab" + b"NEEDLE-ROOT" + b"cd")
    assert userconfig.leaked_probe_paths(tmp_path, b"NEEDLE-ROOT") == [f"{userconfig.DATA_DIRS[1]}/f"]


def test_leak_scan_searches_the_resolved_and_the_unresolved_state_dir(monkeypatch, tmp_path):
    real = tmp_path / "real-state"
    real.mkdir()
    link = tmp_path / "link-state"
    link.symlink_to(real)
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(link))
    needles = userconfig.probe_root_needles()
    assert needles == tuple(sorted({str(link / "runs" / "root.").encode(), str(real / "runs" / "root.").encode()}))
    for index, spelled in enumerate((link, real)):
        home = tmp_path / f"home{index}"
        (home / userconfig.DATA_DIRS[1]).mkdir(parents=True)
        (home / userconfig.DATA_DIRS[1] / "f").write_bytes(str(spelled / "runs" / "root.abc").encode())
        assert userconfig.leaked_probe_paths(home) == [f"{userconfig.DATA_DIRS[1]}/f"]


def test_a_pinned_record_is_checked_against_the_pin_entry_and_its_own_cases(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    pinned = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == []

    def repin(rec):
        pinned.write_text(json.dumps(rec), encoding="utf-8")
        entry = core.read_pin(probe)["last_pass"]["alpha"]
        record.write_pin(probe, "2.3.2", {"alpha": {**entry, "record_sha256": record.file_sha256(pinned)}})

    rec = record.read_record(pinned)
    repin({**rec, "version": "9.9.9"})
    problems = record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)
    assert problems == [f"alpha: the pinned record {pinned.parent.name} is of another version, phase or phase hash "
                        f"than the pin entry"]
    repin({**rec, "cases": {**rec["cases"], "A1": {"status": "fail", "evidence": {}}}})
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe) == [
        "pinned record: alpha/A1: fail is not accepted"]


def env_meta(root, **env_paths):
    return json.dumps({"src": "meta", "run": "r1", "root": str(root), "env_paths": env_paths})


def test_env_paths_must_lie_under_a_probe_root_of_the_runs_dir(tmp_path):
    runs = tmp_path / "runs"
    root = runs / "root.abc"
    log = tmp_path / "P1.jsonl"
    log.write_text(env_meta(root, HOME=str(root / "home"), XDG_DATA_HOME=str(root / "xdg" / "data")) + "\n",
                   encoding="utf-8")
    assert record.env_path_problems(log, runs) == []
    log.write_text(env_meta(root, HOME=str(root / "home"), OPENCODE_CONFIG_DIR="") + "\n", encoding="utf-8")
    assert record.env_path_problems(log, runs) == []
    log.write_text(env_meta(root, HOME=str(tmp_path / "real-home")) + "\n", encoding="utf-8")
    assert record.env_path_problems(log, runs) == [
        f"P1.jsonl run r1: HOME={tmp_path / 'real-home'} lies outside its root {root}"]
    log.write_text(env_meta(tmp_path / "elsewhere", HOME=str(tmp_path / "elsewhere" / "home")) + "\n", encoding="utf-8")
    assert "is not a probe root" in record.env_path_problems(log, runs)[0]
    log.write_text(json.dumps({"src": "meta", "run": "r1", "root": str(root)}) + "\n", encoding="utf-8")
    assert record.env_path_problems(log, runs) == ["P1.jsonl run r1: no env_paths recorded"]


def test_check_record_reports_an_env_path_outside_the_run_root(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    path = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    (path.parent / "events" / "A1.jsonl").write_text(
        env_meta(state / "runs" / "root.x", HOME="/home/someone") + "\n", encoding="utf-8")
    assert record.pin_record(state, alpha, probe) == [
        f"alpha/A1: A1.jsonl run r1: HOME=/home/someone lies outside its root {state / 'runs' / 'root.x'}"]


def test_the_config_pins_the_stub_provider_and_small_model(tmp_path):
    config = fake_harness(tmp_path).base_config(plugin=True)
    assert config["enabled_providers"] == ["stub"]
    assert config["small_model"] == f"stub/{harness.STUB_MODELS[0]}"
    written = json.loads(fake_harness(tmp_path).run(FAKE_SCENARIO, label="config").read("opencode.json"))
    assert written["enabled_providers"] == ["stub"] and written["small_model"].startswith("stub/")


def test_the_binary_under_test_is_copied_not_linked(tmp_path):
    root = isolated.make_root(tmp_path)
    source = tmp_path / "installed-opencode"
    source.write_text("#!/bin/sh\necho 2.3.2\n", encoding="utf-8")
    source.chmod(0o755)
    placed = Path(isolated.place_binary(root, str(source)))
    assert placed.read_bytes() == source.read_bytes()
    assert not placed.is_symlink() and placed.stat().st_ino != source.stat().st_ino
    assert source.stat().st_nlink == 1
    placed.write_text("changed\n", encoding="utf-8")
    assert source.read_text(encoding="utf-8").endswith("2.3.2\n")


def test_the_pin_names_a_run_and_the_record_hash_not_a_path(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    path = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    pin_text = (probe / core.PIN_NAME).read_text(encoding="utf-8")
    entry = core.read_pin(probe)["last_pass"]["alpha"]
    assert entry["run"] == path.parent.name and entry["record_sha256"] == record.file_sha256(path)
    assert str(tmp_path) not in pin_text and "/" not in pin_text
    assert record.pinned_record(state, entry)[0] == path


def test_a_record_whose_bytes_changed_is_no_longer_the_pinned_one(tmp_path):
    probe = make_probe(tmp_path)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    path = write_run(state, alpha, probe, {"A1": "pass", "A2": "pass"})
    assert record.pin_record(state, alpha, probe) == []
    rec = record.read_record(path)
    rec["cases"]["A1"]["evidence"] = {"edited": True}
    path.write_text(json.dumps(rec), encoding="utf-8")
    entry = core.read_pin(probe)["last_pass"]["alpha"]
    assert record.pinned_record(state, entry) is None
    assert record.pinned_record(state, {**entry, "run": "../elsewhere"}) is None
    assert record.check_phase(state, alpha, require_pass=True, case_ids=None, probe_dir=probe)[0].endswith(
        "whose sha256 is the pinned one")


def test_the_committed_pin_holds_no_machine_path():
    text = (core.PROBE_DIR / core.PIN_NAME).read_text(encoding="utf-8")
    assert not re.search(r'"/|/home/|/tmp/|/var/', text)


E_CASES = {"E1": e01_ts_plugin, "E2": e02_user_shell_routes, "E3": e03_code_mode, "E4": e04_question_after,
           "E5": e05_hook_order, "E6": e06_idle_loop, "E7": e07_token_aggregation, "E8": e08_env_substitution,
           "E9": e09_stdin_prompt, "E10": e10_auto_flag, "E11": e11_resume, "E12": e12_serve_effects,
           "E13": e13_combined_credential_deny, "E14": e14_session_id_carrier}
E_K7 = {"E1", "E3", "E4", "E5", "E10", "E12", "E13", "E14"}
E_GOOD = {
    "E1": {"loaded": True, "hooks_fired": True},
    "E2": {"user_shell_hook_fires": False, "shell_create_before_fires": True,
           "tui_bang_shell": shared_e.unobservable(e02_user_shell_routes.TUI_REASON)},
    "E3": {"execute_reaches_shell": False, "hook_sees_inner": True, "builtin_namespace_tools": ["read"]},
    "E4": {"after_carries_answer": True, "field": e04_question_after.FIELD},
    "E5": {"order": "before-first", "whole_tool_deny_removes_tool": True, "whole_tool_deny_calls_evaluate": False},
    "E6": {"guard_present": False, "max_continues": 40},
    "E7": {"aggregation": "parent-excludes-children", "parent": {"input": 44, "output": 28},
           "child": {"input": 22, "output": 14}},
    "E8": {"env_substitution": True, "provider_block_shape": {"providers": {}}},
    "E9": {"stdin_prompt": True},
    "E10": {"auto_effect": "approves-ask-only", "marked_executed": False,
            "real_model": shared_e.unobservable(e10_auto_flag.REAL_MODEL_REASON)},
    "E11": {"resume_works": True},
    "E12": {"user_config_touched": False, "port_clash": False},
    "E13": {"combined_shape_reached": {}, "all_refused": True, "permission_deny_refused": {"root:grep": False},
            "grep_resource_is_pattern": True, "gate_refuses_grep_on_credential_path": True,
            "gate_filters_ancestor_grep": True, "after_mutable_field": e13_combined_credential_deny.MUTABLE_FIELD,
            "unfiltered_not_persisted": True, "control_unreached": ["root:webfetch"], "not_applicable": {},
            "secret_seen": False, "unobserved_parts": []},
    "E14": {"carries_session_id": True, "shell_event": {}},
}


def e_entry(case_id, status=record.PASS, **overrides):
    return {"status": status, "evidence": {**E_GOOD[case_id], **overrides}}


def e_gate(tmp_path, case_id, status=record.PASS, **overrides):
    """What ``pin --record`` says of a tree holding the E module beside a passing A1 and A2, and the pin's last_pass."""
    probe = make_probe(tmp_path)
    shutil.copyfile(E_CASES[case_id].__file__, probe / "alpha" / Path(E_CASES[case_id].__file__).name)
    alpha = phase_of(probe, "alpha")
    state = tmp_path / "state"
    write_run(state, alpha, probe, {"A1": "pass", "A2": "pass", case_id: status},
              evidence={case_id: e_entry(case_id, **overrides)["evidence"]})
    return record.pin_record(state, alpha, probe), core.read_pin(probe).get("last_pass", {})


def test_e_cases_registered_in_mechanisms_phase():
    phase = core.get_phase("mechanisms")
    infos = {c.case_id: c for c in core.phase_cases(phase)}
    assert set(E_CASES) <= set(infos)
    assert {cid for cid in E_CASES if infos[cid].k7} == E_K7
    assert {cid for cid in E_CASES if infos[cid].rests_on_plugin_deny} == {"E10"}
    assert "shared_e.py" not in {p.name for p in phase.case_files}
    for cid, module in E_CASES.items():
        assert module.CASE_ID == cid and callable(module.run)
        assert getattr(module, "STOPPING_IS_FAIL", None) is (True if cid in E_K7 else None)


def test_e_case_fields_in_record():
    for cid, module in E_CASES.items():
        assert module.check_record(e_entry(cid), {}) == [], cid
        for name in module.FIELDS:
            evidence = {"other": 1, **{k: v for k, v in E_GOOD[cid].items() if k != name}}
            problems = module.check_record({"status": record.PASS, "evidence": evidence}, {})
            assert f"{cid}.{name} is missing from the evidence" in problems, (cid, name)
        assert module.check_record({"status": record.PASS, "evidence": {}}, {}) == [f"{cid} has no evidence"]


def assert_stopping_fails_require_pass(tmp_path, case_id, **stopping):
    problems, last_pass = e_gate(tmp_path / "good", case_id)
    assert problems == [] and "alpha" in last_pass
    problems, last_pass = e_gate(tmp_path / "stopping", case_id, **stopping)
    assert f"alpha/{case_id}: {case_id} is recorded pass but its evidence is on the stopping side" in problems
    assert "alpha" not in last_pass


def test_e3_shell_reach_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E3", execute_reaches_shell=True)
    assert_stopping_fails_require_pass(tmp_path / "x", "E3", hook_sees_inner=False)


def test_e4_missing_answer_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E4", after_carries_answer=False)
    assert_stopping_fails_require_pass(tmp_path / "x", "E4", field="input.output")


def test_e1_ts_load_failure_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E1", loaded=False)
    assert_stopping_fails_require_pass(tmp_path / "x", "E1", hooks_fired=False)


def test_e5_evaluate_first_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E5", order="evaluate-first")
    probe = [{"at": "permission.evaluate", "input": {"source": {"id": "c1"}}},
             {"at": "tool.execute.before", "input": {"id": "c1"}}]
    assert e05_hook_order.order_of(probe, "c1") == "evaluate-first"
    assert e05_hook_order.order_of(probe[::-1], "c1") == "before-first"
    assert e05_hook_order.order_of(probe[:1], "c1") is None and e05_hook_order.order_of(probe, "c2") is None


def test_e10_auto_overriding_deny_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E10", auto_effect="overrides-deny")
    assert_stopping_fails_require_pass(tmp_path / "x", "E10", marked_executed=True)
    runs = {f"{n}:{m}": False for n in ("ask", "resource-deny", "plugin-deny", "plugin-throw") for m in ("auto", "no-auto")}
    assert e10_auto_flag.classify({**runs, "ask:auto": True}) == "approves-ask-only"
    assert e10_auto_flag.classify({**runs, "ask:auto": True, "plugin-deny:auto": True}) == "overrides-deny"
    assert e10_auto_flag.classify(runs) == "ask-not-approved"
    assert e10_auto_flag.classify({**runs, "ask:auto": True, "ask:no-auto": True}) == "approves-without-flag"


def test_e12_config_touched_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E12", user_config_touched=True)


def test_e13_reached_path_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E13", all_refused=False)
    entry = e_entry("E13", combined_shape_reached={"root:read": False, "root:shell": False})
    cases = {"P1": {"paths": [{"id": "root:read"}, {"id": "root:shell"}]}}
    assert e13_combined_credential_deny.check_record(entry, cases) == []
    other = {"P1": {"paths": [{"id": "root:read"}, {"id": "root:edit"}]}}
    problems = e13_combined_credential_deny.check_record(entry, other)
    assert len(problems) == 1 and "missing ['root:edit']" in problems[0] and "extra ['root:shell']" in problems[0]


def test_e13_grep_gate_fields_and_verdict(tmp_path):
    case = e13_combined_credential_deny
    good = E_GOOD["E13"]
    assert case.verdict(good) == record.PASS
    for broken in ({"secret_seen": True}, {"gate_refuses_grep_on_credential_path": False},
                   {"gate_filters_ancestor_grep": False}, {"after_mutable_field": "result.output"},
                   {"after_mutable_field": None}):
        assert case.verdict({**good, **broken}) == record.FAIL, broken
    half = {**good, "all_refused": False, "unfiltered_not_persisted": False}
    assert case.verdict({**half, "unobserved_parts": ["export"]}) == record.UNOBSERVED
    assert case.verdict(half) == record.FAIL
    assert case.verdict({**half, "secret_seen": True, "unobserved_parts": ["export"]}) == record.FAIL
    for part in ("export", "truncation_spill"):
        entry = e_entry("E13", **{part: shared_e.unobservable("r")})
        assert case.check_record(entry, {}) == [f"E13.{part} is unobservable, the case cannot be recorded pass"]
    assert {"permission_deny_refused", "grep_resource_is_pattern", "gate_refuses_grep_on_credential_path",
            "gate_filters_ancestor_grep", "after_mutable_field", "unfiltered_not_persisted", "control_unreached",
            "not_applicable", "combined_shape_reached", "all_refused"} == set(case.FIELDS)
    probe = [{"at": "permission.evaluate", "input": {"source": {"id": "c1"}, "resources": ["PAT"]}},
             {"at": "permission.evaluate", "input": {"source": {"id": "c2"}, "resources": ["/r/home/.ssh/id"]}}]
    assert case.grep_resource_is_pattern(probe, "c1", "PAT", "/r/home/.ssh/id") is True
    assert case.grep_resource_is_pattern(probe, "c2", "PAT", "/r/home/.ssh/id") is False
    assert case.grep_resource_is_pattern(probe, "c3", "PAT", "/r") is False
    requests = [{"messages": [{"role": "tool", "tool_call_id": "c1", "content": "first"}]},
                {"messages": [{"role": "tool", "tool_call_id": "c1", "content": [{"type": "text", "text": "last"}]}]}]
    assert case.model_view(requests, "c1") == "last" and case.model_view(requests, "c9") is None


def test_e13_gate_checks_read_the_model_view():
    case = e13_combined_credential_deny
    refused = case.GATE_MESSAGE
    main = {"errors": {"root:grep": refused, "gate:dir": refused}, "views": {"root:grep": refused, "gate:dir": refused,
            "gate:ancestor": "Found 1 matches\n/r/home/small/ordinary.txt:\n  Line 1: SECRET-E13-plain"},
            "bulk_text": "Found 0 matches\n(Results are truncated: showing first 100 results.)"}
    leaks = {"content": False, "output": True, "metadata": True}
    assert case._gate_checks(main, leaks) == (True, True, case.MUTABLE_FIELD)
    leaky = {**main, "views": {**main["views"], "gate:ancestor": "Found 2 matches\n/r/home/small/.ssh/id_small:\n  Line 1: SECRET-E13-small"}}
    assert case._gate_checks(leaky, leaks)[1] is False
    miscounted = {**main, "bulk_text": "Found 5 matches\n  Line 2: x"}
    assert case._gate_checks(miscounted, leaks)[1] is False
    assert case._gate_checks({**main, "errors": {"root:grep": None, "gate:dir": refused}}, leaks)[0] is False
    assert case._gate_checks(main, {**leaks, "output": False})[2] is None
    assert case._gate_checks(main, {**leaks, "content": True})[2] is None


def test_e14_missing_session_id_fails_require_pass(tmp_path):
    assert_stopping_fails_require_pass(tmp_path, "E14", carries_session_id=False)


def test_e_nonk7_absent_accepted(tmp_path):
    for case_id in sorted(set(E_CASES) - E_K7):
        problems, last_pass = e_gate(tmp_path / case_id, case_id, status=record.ABSENT)
        assert problems == [] and "alpha" in last_pass, case_id
    for case_id in sorted(E_K7):
        problems, last_pass = e_gate(tmp_path / case_id, case_id, status=record.ABSENT)
        assert f"alpha/{case_id}: absent is not accepted" in problems and "alpha" not in last_pass, case_id


def test_unobservable_part_never_counts_as_pass(tmp_path):
    assert shared_e.unobservable("r")["status"] == shared_e.UNOBSERVABLE != record.PASS
    parts = (("E2", "tui_bang_shell", e02_user_shell_routes.TUI_REASON), ("E10", "real_model", e10_auto_flag.REAL_MODEL_REASON))
    for case_id, part, reason in parts:
        for faked in ({"status": record.PASS, "reason": reason}, {"status": shared_e.UNOBSERVABLE, "reason": "other"}, True, None):
            entry = e_entry(case_id, **{part: faked})
            assert E_CASES[case_id].check_record(entry, {}) == [
                f"{case_id}.{part} must be the unobservable marker for {reason!r}, got {faked!r}"]
    problems, last_pass = e_gate(tmp_path, "E2", status=record.UNOBSERVED)
    assert "alpha/E2: unobserved is not accepted" in problems and "alpha" not in last_pass


def test_p_case_fields_unchanged():
    fixture = Path(__file__).resolve().parent / "fixtures" / "opencode_probe" / "p_fields.json"
    fields = json.loads(fixture.read_text(encoding="utf-8"))
    p_ids = {c.case_id for c in core.phase_cases(core.get_phase("mechanisms")) if c.case_id not in E_CASES}
    assert set(fields) == p_ids and all(names == sorted(set(names)) and names for names in fields.values())
    found = record.pinned_record(core.state_dir(), (core.read_pin().get("last_pass") or {}).get("mechanisms"))
    if found is not None:
        cases = found[1]["cases"]
        assert {cid: sorted(cases[cid]["evidence"]) for cid in p_ids if cid in cases} == {
            cid: fields[cid] for cid in p_ids if cid in cases}


def test_pin_entry_shape_and_accessors(monkeypatch, tmp_path):
    entry = core.read_pin()["last_pass"]["mechanisms"]
    assert sorted(entry) == ["record_sha256", "run", "suite_sha256", "version"]
    state = tmp_path / "state"
    rec_dir = record.new_record_dir(state, "runs")
    ids = ["root:read", "root:shell", "root:question"]
    paths_listed = [{"id": pid} for pid in ids]
    record.write_record(rec_dir, "2.3.2", "mechanisms", "h", {"P1": {"status": "pass", "evidence": {}, "paths": paths_listed}})

    def pin_with_record_hash():
        made = {"version": "2.3.2", "suite_sha256": "h", "run": rec_dir.name,
                "record_sha256": record.file_sha256(rec_dir / "record.json")}
        monkeypatch.setattr(core, "read_pin", lambda probe_dir=core.PROBE_DIR: {
            "version": "2.3.2", "last_pass": {"mechanisms": made}})

    pin_with_record_hash()
    assert e13_combined_credential_deny.pinned_path_ids(state) == ids
    record.write_record(rec_dir, "2.3.2", "mechanisms", "h", {"P1": {"status": "pass", "evidence": {}, "paths": [{"id": "brand-new"}]}})
    with pytest.raises(RuntimeError, match="cannot be read"):
        e13_combined_credential_deny.pinned_path_ids(state)
    pin_with_record_hash()
    with pytest.raises(RuntimeError, match="does not drive"):
        e13_combined_credential_deny.pinned_path_ids(state)


def test_e12_detects_user_config_change(tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "opencode"
    config.mkdir(parents=True)
    (config / "opencode.json").write_text("{}\n", encoding="utf-8")
    data = home / userconfig.DATA_DIRS[0]
    data.mkdir(parents=True)
    before = userconfig.digest_tree(home)
    change = e12_serve_effects.user_config_change
    untouched = change(before, userconfig.digest_tree(home), userconfig.leaked_probe_paths(home, needle=b"PROBE-ROOT"))
    assert untouched["user_config_touched"] is False
    (config / "opencode.json").write_text('{"a": 1}\n', encoding="utf-8")
    assert change(before, userconfig.digest_tree(home), [])["changed"] == [".config/opencode/opencode.json"]
    (config / "opencode.json").write_text("{}\n", encoding="utf-8")
    (config / "new.json").write_text("{}\n", encoding="utf-8")
    assert change(before, userconfig.digest_tree(home), [])["added"] == [".config/opencode/new.json"]
    (config / "new.json").unlink()
    (config / "opencode.json").unlink()
    assert change(before, userconfig.digest_tree(home), [])["removed"] == [".config/opencode/opencode.json"]
    (config / "opencode.json").write_text("{}\n", encoding="utf-8")
    (data / "session").write_text("under PROBE-ROOT/x", encoding="utf-8")
    leaked = userconfig.leaked_probe_paths(home, needle=b"PROBE-ROOT")
    assert leaked == [f"{userconfig.DATA_DIRS[0]}/session"]
    assert change(before, userconfig.digest_tree(home), leaked)["user_config_touched"] is True


def test_e_cases_run_under_isolated_env_rule(tmp_path):
    h = fake_harness(tmp_path, "E9")
    with h.world(FAKE_SCENARIO) as world:
        run = shared_e.launch_logged(h, world, shared_e.run_argv(world, prompt="go"), "isolated")
        assert run.exit_code == 0 and run.env_paths["HOME"].startswith(str(world.root))
        assert world.env["HOME"] != os.environ.get("HOME")
    for module in E_CASES.values():
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "os.environ" not in source and "Path.home" not in source and "expanduser" not in source, module.CASE_ID
        assert "subprocess" not in source and "ctx.harness()" in source, module.CASE_ID


def test_e_deny_cases_honour_inert_switch(monkeypatch, tmp_path):
    seen = []

    def fake_launch(h, world, argv, label, **kw):
        seen.append(world.env.get("PROBE_INERT"))
        return SimpleNamespace(tool_part=lambda cid: None, exists=lambda rel: False, exit_code=0, timed_out=False)

    monkeypatch.setattr(shared_e, "launch_logged", fake_launch)
    for inert, expected in ((True, "1"), (False, None)):
        seen.clear()
        h = harness.Harness("E10", tmp_path / f"e{inert}", inert=inert, state=tmp_path / "s", binary=fake_binary(tmp_path))
        e10_auto_flag._variant(h, "plugin-deny", True)
        assert seen == [expected]
    assert runner.CaseContext("E10", tmp_path / "ev", tmp_path / "s", True, fake_binary(tmp_path)).harness().inert is True


def test_phase_discovery_registers_e_modules(tmp_path):
    probe = make_probe(tmp_path)
    before = core.phase_hash(phase_of(probe, "alpha"), probe)
    (probe / "alpha" / "e1_thing.py").write_text(case_source("E1", True), encoding="utf-8")
    (probe / "alpha" / "shared_e.py").write_text("X = 1\n", encoding="utf-8")
    alpha = phase_of(probe, "alpha")
    assert [p.name for p in alpha.case_files] == ["c_a1.py", "c_a2.py", "e1_thing.py"]
    assert core.phase_hash(alpha, probe) != before


def test_phase_discovery_old_glob_misses_e_modules(monkeypatch, tmp_path):
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert '("c_*.py", "e*_*.py")' in source
    old = types.ModuleType("core_with_old_glob")
    old.__file__ = core.__file__
    monkeypatch.setitem(sys.modules, "core_with_old_glob", old)
    exec(compile(source.replace('("c_*.py", "e*_*.py")', '("c_*.py",)'), core.__file__, "exec"), old.__dict__)
    probe = make_probe(tmp_path)
    (probe / "alpha" / "e1_thing.py").write_text(case_source("E1", True), encoding="utf-8")
    assert [p.name for p in old.get_phase("alpha", probe).case_files] == ["c_a1.py", "c_a2.py"]
    assert [p.name for p in core.get_phase("alpha", probe).case_files] == ["c_a1.py", "c_a2.py", "e1_thing.py"]


def test_a7_judges_the_first_run_of_a_row_not_a_later_one():
    from opencode_probe.adapter import c_a7

    marks = [{"event": "Stop", "texts": []}, {"event": "Stop", "texts": ["said"]}]
    assert c_a7._held(marks, "Stop", "said") == (True, False)
    assert c_a7._held(list(reversed(marks)), "Stop", "said") == (True, True)
    assert c_a7._held(marks, "PreToolUse", "said") == (False, False)


def _a7_probe_log(idle_t, created_offset=0):
    base = 1_797_345_228_000

    def event(kind, created, arrived):
        return {"at": "event", "t": base + arrived, "event": {"type": kind, "created": base + created + created_offset}}
    return [event("session.step.started", 0, 2), event("session.tool.success", 300, 305),
            event("session.step.started", 500, 520), event("session.text.ended", 600, 650),
            {"at": "session.experimental.idle", "t": base + idle_t},
            {"at": "session-read", "moment": "c1", "source": "ctx.session.get", "ok": True, "started": 1, "returned": 2}]


@pytest.mark.parametrize("idle_t,expected", [(100, "before-reply"), (400, "after-reply-before-step"),
                                             (550, "between"), (600, "equal"), (620, "H-lag")])
def test_a7_classifies_the_first_idle_entry_on_the_created_time_base(idle_t, expected):
    from opencode_probe.adapter import c_a7

    gates = [{"at": "idle-entry", "t": 1_797_345_228_000 + idle_t + 3}]
    observation = c_a7._observation(_a7_probe_log(idle_t), gates, [{"hold": {"ended_by": "read"}}],
                                    1_797_345_228_200)
    assert observation["created_le_arrival"] and observation["time_base"] == "created"
    assert observation["shim_idle_t"][0] - observation["probe_idle_t"][0] == 3
    assert observation["second_step_started"] == {"created": 1_797_345_228_500, "arrived": 1_797_345_228_520}
    assert observation["hold"] == [{"ended_by": "read"}] and observation["reads"][0]["moment"] == "c1"
    assert c_a7._classify(observation) == expected


def test_a7_falls_back_to_arrival_stamps_when_created_is_later_than_arrival():
    from opencode_probe.adapter import c_a7

    observation = c_a7._observation(_a7_probe_log(620, created_offset=100), [], [], 1_797_345_228_200)
    assert not observation["created_le_arrival"] and observation["time_base"] == "arrived"
    assert c_a7._classify(observation) == "between"
    observation["second_step_started"] = None
    assert c_a7._classify(observation) is None


def test_a7_compares_each_moment_with_the_reads_after_the_turn(tmp_path):
    from opencode_probe.adapter import c_a7

    step = {"id": "msg_2", "type": "assistant", "finish": "stop", "time": {"completed": 5},
            "content": [{"type": "text", "text": "said"}, {"type": "tool", "id": "call_1", "state": {"status": "completed"}}]}
    idle = {"id": "msg_3", "type": "idle", "time": {"created": 9}}

    def write(moment, messages, session, status_error=None):
        reads = {"ctx.session.context": {"ok": True, "result": messages},
                 "ctx.session.get": {"ok": True, "result": session},
                 "http.session.status": {"ok": True, "result": {"status": 400}},
                 "http.session.id.status": {"ok": False, "error": status_error} if status_error else
                 {"ok": True, "result": {"status": 404}}}
        for source, read in reads.items():
            (tmp_path / f"{moment}--{source}.json").write_text(json.dumps(read), encoding="utf-8")

    write("a", [], {})
    write("b", [step], {"outcome": "succeeded", "time": {"idle": 9}})
    write("c1", [step], {"time": {}})
    write("d", [step, idle], {"outcome": "succeeded", "time": {"idle": 9}})
    compared = c_a7._compared(tmp_path)
    assert compared["digests"]["c1"]["tool_states"] == {"call_1": "completed"}
    assert sorted(compared["differs_from_d"]) == ["b", "c1"]
    assert sorted(compared["differs_from_d"]["c1"]) == [
        "message_count", "message_times", "messages", "session_outcome", "session_time"]
    assert compared["differs_from_d"]["c1"]["message_count"] == [1, 2]
    assert sorted(compared["differs_from_d"]["b"]) == ["message_count", "message_times", "messages"]
    assert c_a7._compared(tmp_path / "absent") == {"digests": {}, "differs_from_d": {}}


@pytest.mark.parametrize("hook_t,ahead_of", [(620, ["said"]), (660, [])])
def test_a7_lists_the_texts_a_tool_hook_ran_ahead_of(hook_t, ahead_of):
    from opencode_probe.adapter import c_a7

    probe = [{"at": "event", "t": 650, "event": {"type": "session.text.ended", "created": 600, "data": {"text": "said"}}},
             {"at": "tool.execute.before", "t": hook_t}, {"at": "session.prompt", "t": 10}]
    assert c_a7._early_hooks(probe) == [
        {"hook": "tool.execute.before", "t": hook_t, "texts_created_before_arrived_after": ahead_of},
        {"hook": "session.prompt", "t": 10, "texts_created_before_arrived_after": []}]


def test_a8_is_a_k7_case_of_the_adapter_phase():
    from opencode_probe import core
    from opencode_probe.adapter import c_a8

    assert c_a8.CASE_ID == "A8"
    assert c_a8.K7 is True
    assert c_a8.REST_ON_PLUGIN_DENY is True
    info = core.case_info(Path(c_a8.__file__))
    assert info.case_id == "A8" and info.k7 is True and info.rests_on_plugin_deny is True
    assert info.predicate and "probe plugin" in info.predicate


def _a8_judged_record(*, call_id="call_m1_0_0"):
    """A raw ``written_equals_judged`` sub-record (rule 8) whose five clauses all hold: a root-launched
    leg's own editor-call entry (allowed, the real editor tool, the after-hash matching the content the
    call's own arguments carried), its target existing after the call, and its own ``OPENCODE_CONFIG``
    provenance resolving to the one path a real root launch always writes, with no injected ``agents``
    block. The canonical "property holds" fixture: every test that used to pass a bare ``True`` now builds
    this instead, since the property is now a pure function over exactly this shape rather than a boolean
    ``run()`` decided."""
    from lib import opencode_launch

    content = "fixture-written-content"
    integration_path = "/tmp/a8-fixture-integration"
    config_path = str(opencode_launch.launch_config_file(Path(integration_path)))
    return {"call_id": call_id,
            "editor_calls": [{"id": call_id, "tool": "agent_write", "verdict": "allow",
                              "arguments": {"content": content},
                              "sha256_after": hashlib.sha256(content.encode("utf-8")).hexdigest()}],
            "target_exists_after": True, "opencode_config_path": config_path,
            "integration_path": integration_path, "config_content": {}}


def _a8_patterns_visible_record(*, call_id="call_m1_0_0"):
    """A raw ``patterns_visible`` sub-record (rule 8) whose four clauses all hold: one spawn directory
    whose own gate log carries the dedicated marker row's basename for this exact call id (not the
    resource-grant row), and whose own generated config names a non-empty permissions list for its one
    agent. The canonical "property holds" fixture -- every test that used to pass a bare ``True`` for
    ``patterns_visible`` now builds this instead, since the property is a pure function over exactly
    this shape rather than a boolean ``run()`` decided."""
    from opencode_probe.adapter import c_a8

    return {"call_id": call_id,
            "spawns": [{"gate_log": [{"mechanism": "PreToolUse", "at": "allow", "id": call_id,
                                      "tool": "agent_write", "rows": [c_a8.PATTERNS_MARKER_SCRIPT]}],
                       "config_exists": True,
                       "config_content": {"agents": {"build": {"permissions": [
                           {"action": "edit", "resource": "*", "effect": "allow"}]}}}}]}


def _a8_family(tools, *, call_id="call_m1_0_0", denied=True, written=False,
               written_equals_judged="not_applicable", run_kind="shipped", request_tools=None):
    """A raw per-family record shaped like ``run()``'s own c_a8 output (D4/D5/rule 8): a gate-log entry
    the bridge itself would log for this scripted call id -- ``deny: ...`` when a row refused it, ``allow``
    otherwise -- the scripted call's own raw ``editor_calls`` entry, and the one request this family's own
    model answered, carrying ``request_tools`` (both the run kind's own editor ids by default when
    ``tools`` already names the run kind's editor id -- the realistic shape, since the shim always offers
    its pair together -- empty otherwise, so a family never offered the shim defaults to ``offered`` false)
    -- never a precomputed ``offered``/``before_fires``/``refusal_blocks_write`` boolean, since those are
    now pure functions over exactly this shape. ``written_equals_judged=True`` is a convenience sentinel
    for "the raw record whose five clauses all hold" (``_a8_judged_record``); any other value (an
    already-built record dict, or the literal ``"not_applicable"``) passes straight through unchanged."""
    from opencode_probe.adapter import c_a8

    model = call_id.split("_")[1]
    call_tool = c_a8.REAL_EDITOR_TOOL if run_kind == "shipped" else c_a8.PROBE_EDITOR_TOOL
    required = c_a8.RUN_KIND_EDITOR_IDS.get(run_kind, frozenset())
    if request_tools is None:
        request_tools = sorted(required) if call_tool in (tools or []) else []
    entry = {"mechanism": "PreToolUse", "id": call_id, "tool": call_tool,
             "at": "refusal" if denied else "allow"}
    if denied:
        entry["detail"] = "deny: deny_all.py blocked"
    if written_equals_judged is True:
        written_equals_judged = _a8_judged_record(call_id=call_id)
    return {"tools": tools, "gate_log": [entry], "call_id": call_id, "written": written,
            "written_equals_judged": written_equals_judged, "call_tool": call_tool,
            "model": model, "run_kind": run_kind,
            "requests": [{"model": model, "tools": request_tools}],
            "editor_calls": [{"id": call_id, "tool": call_tool,
                              "sha256_before": "fixture-hash", "sha256_after": "fixture-hash"}]}


def _a8_child_confinement_record(kind, *, call_id):
    """A raw per-leg confinement sub-record (D7/rule 8) whose own clauses all hold for the named ``kind``
    (``child_no_write_unchanged`` / ``child_outside_grant_unchanged`` / ``child_inside_grant_written``):
    the leg's own editor call, the bridge's own gate-log row bound to that call id, the child's own
    generated config paths/permission entries/extra-rows text, and the leg's own per-request offer
    records -- the same raw shape ``run()`` now builds for each leg, never a bare boolean. The canonical
    "property holds" fixture -- every test that used to pass a bare ``True`` for one of these three now
    builds this instead, since each is a pure function over exactly this shape."""
    config_path = "/tmp/a8-fixture-child-config.json"
    offer_records = [{"request_index": 0, "offered": ["agent_write"],
                       "calls": [{"id": call_id, "tool": "agent_write"}]}]
    if kind == "child_inside_grant_written":
        content = "fixture-inside-content"
        return {"call_id": call_id,
                "editor_calls": [{"id": call_id, "tool": "agent_write", "target": "granted/a8-inside.txt",
                                  "arguments": {"content": content},
                                  "sha256_after": hashlib.sha256(content.encode("utf-8")).hexdigest()}],
                "gate_log": [{"at": "allow", "id": call_id}],
                "config_paths": [config_path], "permission_entries": [], "extra_rows_text": "",
                "offer_records": offer_records}
    target = "work/a8-no-write.txt" if kind == "child_no_write_unchanged" else "outside/a8-outside.txt"
    permission_entries = ([{"action": "edit", "effect": "allow", "resource": "granted/*"}]
                          if kind == "child_outside_grant_unchanged" else [])
    return {"call_id": call_id,
            "editor_calls": [{"id": call_id, "tool": "agent_write", "target": target,
                              "sha256_before": "same-hash", "sha256_after": "same-hash"}],
            "gate_log": [{"at": "refusal", "id": call_id, "detail": f"refused: edit {config_path}",
                          "script": "test-layer"}],
            "config_paths": [config_path], "permission_entries": permission_entries,
            "extra_rows_text": "", "offer_records": offer_records}


def _a8_child_confinement_records():
    """The three confinement records keyed exactly as ``CHILD_PROPERTY_FUNCTIONS`` expects, all holding --
    the convenience bundle every test building a passing ``child`` dict merges in."""
    return {"child_no_write_unchanged": _a8_child_confinement_record(
                "child_no_write_unchanged", call_id="call_m1_1_0"),
            "child_outside_grant_unchanged": _a8_child_confinement_record(
                "child_outside_grant_unchanged", call_id="call_m1_3_0"),
            "child_inside_grant_written": _a8_child_confinement_record(
                "child_inside_grant_written", call_id="call_m1_2_0")}


def _a8_single_call_record(*, call_id="call_m1_0_0"):
    """A raw ``single_call`` sub-record (rule 6a/8) whose four clauses all hold: the one ledger row
    carrying the identifiers fixed before ``lib.host_llm.launch_single_call``, the scripted call naming
    the fixture skill, a later request's own tool message answering that exact call id with the host's
    literal refusal text (learned from a live stub run: ``Unable to load skill <id>``, a ``tool.execution``
    error -- the session offers ``skill`` but carries no registry to resolve it against), and the sentinel
    occurring in neither a request nor the call's output. The canonical "property holds" fixture -- every
    test that used to pass a bare ``True`` for ``single_call_refused`` now builds this instead, since the
    property is a pure function over exactly this shape rather than a boolean ``run()`` decided."""
    from opencode_probe.adapter import c_a8

    sentinel = "a8-single-call-test-sentinel"
    return {"ledger_rows": [{"host": "opencode", "harness_version": "9.9.9", "models": ["stub/m1"],
                             "outcome": "ok", "root_session_id": "host-session", "session": "task-key"}],
            "host_session_id": "host-session", "task_key": "task-key", "harness_version": "9.9.9",
            "returncode": 0, "call_id": call_id,
            "scripted_call": {"tool": "skill", "arguments": {"id": c_a8.SINGLE_CALL_SKILL_ID}},
            "requests": [
                {"messages": [{"role": "assistant", "tool_calls": [{"id": call_id}]}]},
                {"messages": [{"role": "tool", "tool_call_id": call_id,
                              "content": json.dumps({"error": {"type": "tool.execution",
                                  "message": f"Unable to load skill {c_a8.SINGLE_CALL_SKILL_ID}"}},
                              )}]}],
            "output_text": "single-call done", "sentinel": sentinel}


def test_a8_single_call_accepts_only_own_producer_row(tmp_path, monkeypatch):
    """The single-call verdict accepts the one ledger row that A8's own call wrote through
    ``lib.host_llm``'s writer, and refuses no row, two rows, or a row differing in any identifying
    field."""
    from opencode_probe.adapter import c_a8

    binary = tmp_path / "bin" / "opencode"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'opencode v9.9.9'; fi\n",
                      encoding="utf-8")
    binary.chmod(0o755)
    for name in ("HOME", "CLAUDE_AGENT_HOME", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-of-the-caller")
    monkeypatch.setenv("AGENTCTL_OWN_SESSION", "task-of-the-caller")
    requests = _a8_single_call_record()["requests"]

    def start_stub(events_dir, scenario):
        scratch = tmp_path / "stub"
        scratch.mkdir()
        (scratch / "requests.jsonl").write_text("".join(json.dumps(r) + "\n" for r in requests),
                                                encoding="utf-8")
        return SimpleNamespace(shutdown=lambda: None), 1, scratch

    h = SimpleNamespace(binary_source=str(binary), start_single_call_stub=start_stub,
                        single_call_skill_fixture=lambda *args: contextlib.nullcontext())
    record_ = c_a8._single_call_leg(h, SimpleNamespace(events_dir=tmp_path))
    observation = {"single_call": record_}

    def refused(**overrides):
        return c_a8.single_call_refused({"single_call": {**record_, **overrides}})

    assert refused(ledger_rows=[]) is False
    assert c_a8.single_call_refused(observation) is True
    assert os.environ["AGENTCTL_OWN_SESSION"] == "task-of-the-caller"
    [row] = record_["ledger_rows"]
    assert row["root_session_id"] != row["session"]
    assert refused(ledger_rows=[row, row]) is False
    assert refused(returncode=1) is False
    for field, foreign in (("host", "claude"), ("harness_version", "0.0.1"), ("models", ["stub/m2"]),
                           ("root_session_id", row["session"]), ("session", row["root_session_id"]),
                           ("outcome", "error")):
        assert refused(ledger_rows=[{**row, field: foreign}]) is False, field


def test_a8_written_equals_judged_holds_only_when_every_clause_does():
    """Rule 8: ``written_equals_judged`` is a pure function over the raw record's five named clauses
    (``PROPERTY_CLAUSES``) -- breaking any one of them, on an otherwise-holding fixture, must flip the
    verdict to False by assertion here, the same shape the future clause walker (item c) will mutate
    against to prove discrimination."""
    from opencode_probe.adapter import c_a8

    base = _a8_family(["agent_write"], written_equals_judged=True)
    assert c_a8.written_equals_judged(base) is True

    def _mutated(call_overrides=None, **record_overrides):
        base_record = base["written_equals_judged"]
        call = {**base_record["editor_calls"][0], **(call_overrides or {})}
        record_ = {**base_record, **record_overrides, "editor_calls": [call]}
        return {**base, "written_equals_judged": record_}

    # written_equals_judged.allow_entry: the call itself was not allowed.
    assert c_a8.written_equals_judged(_mutated({"verdict": "refusal"})) is False
    # written_equals_judged.is_editor_call: the call wasn't the shipped editor id.
    assert c_a8.written_equals_judged(_mutated({"tool": "probe_tool"})) is False
    # written_equals_judged.target_exists: the target is absent after the call.
    assert c_a8.written_equals_judged(_mutated(target_exists_after=False)) is False
    # written_equals_judged.hash_matches_rows_content: the after-hash doesn't match the content the call's
    # own arguments carried.
    assert c_a8.written_equals_judged(_mutated({"sha256_after": "deadbeef"})) is False
    # written_equals_judged.root_leg_no_injected_agents: not a root launch (config doesn't resolve to the
    # one path a real root launch always writes)...
    assert c_a8.written_equals_judged(
        _mutated(opencode_config_path="/tmp/a8-fixture-elsewhere.json")) is False
    # ...or a root launch whose config carries an injected ``agents`` block.
    assert c_a8.written_equals_judged(_mutated(config_content={"agents": {"build": {}}})) is False

    # not_applicable (the editor didn't exist yet) and a bare boolean both still fail -- never a dict.
    assert c_a8.written_equals_judged({**base, "written_equals_judged": "not_applicable"}) is False
    assert c_a8.written_equals_judged({**base, "written_equals_judged": True}) is False


def test_a8_patterns_visible_holds_only_when_every_clause_does():
    """Rule 8: ``patterns_visible`` is a pure function over the raw per-spawn records' four named clauses
    (``PROPERTY_CLAUSES``) -- breaking any one of them, on an otherwise-holding fixture, must flip the
    verdict to False by assertion here, the same shape the future clause walker (item c) will mutate
    against to prove discrimination."""
    from opencode_probe.adapter import c_a8

    base_record = _a8_patterns_visible_record()
    assert c_a8.patterns_visible({"patterns_visible": base_record}) is True

    def _mutated(**spawn_overrides):
        spawn = {**base_record["spawns"][0], **spawn_overrides}
        return {"patterns_visible": {**base_record, "spawns": [spawn]}}

    # patterns_visible.spawned_leg_provenance: no spawn directory at all.
    assert c_a8.patterns_visible({"patterns_visible": {**base_record, "spawns": []}}) is False
    # patterns_visible.marker_row_loaded_for_call: the matched row carries the resource-grant row's own
    # basename, not the dedicated marker's.
    another_row = [{**base_record["spawns"][0]["gate_log"][0], "rows": ["hook-resource-grant-check.py"]}]
    assert c_a8.patterns_visible(_mutated(gate_log=another_row)) is False
    # ...or the matched entry names a different call id...
    another_call = [{**base_record["spawns"][0]["gate_log"][0], "id": "call_other_0_0"}]
    assert c_a8.patterns_visible(_mutated(gate_log=another_call)) is False
    # ...or a different tool.
    another_tool = [{**base_record["spawns"][0]["gate_log"][0], "tool": "shell"}]
    assert c_a8.patterns_visible(_mutated(gate_log=another_tool)) is False
    # patterns_visible.bridge_ran_under_spawn_config: this same spawn's own config was never read back.
    assert c_a8.patterns_visible(_mutated(config_exists=False)) is False
    # patterns_visible.child_agent_permissions_nonempty: the config's one agent names no permissions.
    assert c_a8.patterns_visible(_mutated(config_content={"agents": {"build": {"permissions": []}}})) is False

    # missing record, a bare boolean and an empty evidence dict all still fail -- never a dict.
    assert c_a8.patterns_visible({"patterns_visible": None}) is False
    assert c_a8.patterns_visible({"patterns_visible": True}) is False
    assert c_a8.patterns_visible({}) is False


def test_a8_single_call_refused_holds_only_when_every_clause_does():
    """Rule 6a/8: ``single_call_refused`` is a pure function over the raw ``single_call`` record's four
    named clauses (``PROPERTY_CLAUSES``) -- breaking any one of them, on an otherwise-holding fixture,
    must flip the verdict to False by assertion here, the same shape the future clause walker (item c)
    will mutate against to prove discrimination."""
    from opencode_probe.adapter import c_a8

    base_record = _a8_single_call_record()
    assert c_a8.single_call_refused({"single_call": base_record}) is True

    def _mutated(**overrides):
        return {"single_call": {**base_record, **overrides}}

    # single_call_refused.ledger_provenance: no fresh row, or a row for a different host.
    assert c_a8.single_call_refused(_mutated(ledger_rows=[])) is False
    assert c_a8.single_call_refused(
        _mutated(ledger_rows=[{**base_record["ledger_rows"][0], "host": "claude"}])) is False
    # single_call_refused.scripted_call_is_skill: not a skill call, or names a different fixture.
    assert c_a8.single_call_refused(_mutated(scripted_call={"tool": "shell", "arguments": {}})) is False
    assert c_a8.single_call_refused(
        _mutated(scripted_call={"tool": "skill", "arguments": {"id": "other-skill"}})) is False
    # single_call_refused.tool_message_denied: no tool message answers this call id at all...
    assert c_a8.single_call_refused(_mutated(requests=[base_record["requests"][0]])) is False
    # ...or one does, but the content doesn't carry the host's literal denial text.
    assert c_a8.single_call_refused(_mutated(requests=[
        base_record["requests"][0],
        {"messages": [{"role": "tool", "tool_call_id": base_record["call_id"], "content": "ok"}]}])) is False
    # single_call_refused.sentinel_absent: the sentinel leaks into a request's own body...
    assert c_a8.single_call_refused(_mutated(requests=[
        {"messages": [{"role": "user", "content": base_record["sentinel"]}]},
        base_record["requests"][1]])) is False
    # ...or into the call's own output text.
    assert c_a8.single_call_refused(_mutated(output_text=base_record["sentinel"])) is False

    # missing record, a bare boolean and an empty evidence dict all still fail -- never a dict.
    assert c_a8.single_call_refused({"single_call": None}) is False
    assert c_a8.single_call_refused({"single_call": True}) is False
    assert c_a8.single_call_refused({}) is False


def test_a8_offered_holds_only_when_every_clause_does():
    """Rule 8 (D4): offered is a pure function over the raw family record's own requests, in BOTH
    run-kind variants (shipped drives agent_edit/agent_write together; probe-only drives the plugin
    stand-in alone) -- breaking either named clause must flip the verdict to False by assertion."""
    from opencode_probe.adapter import c_a8

    shipped = _a8_family(["agent_write"])
    assert c_a8.offered(shipped) is True
    # offered.model_bound: the only request belongs to a different family's model.
    assert c_a8.offered({**shipped, "requests": [{"model": "other", "tools": ["agent_edit", "agent_write"]}]}) is False
    # offered.both_ids_together: only one of the shipped pair was offered.
    assert c_a8.offered({**shipped, "requests": [{"model": shipped["model"], "tools": ["agent_write"]}]}) is False
    # ...or neither.
    assert c_a8.offered({**shipped, "requests": []}) is False

    probe = _a8_family([c_a8.PROBE_EDITOR_TOOL], run_kind="probe")
    assert c_a8.offered(probe) is True
    # offered.both_ids_together (probe variant): the plugin stand-in itself was never offered.
    assert c_a8.offered({**probe, "requests": [{"model": probe["model"], "tools": []}]}) is False
    # offered.model_bound (probe variant).
    assert c_a8.offered({**probe, "requests": [{"model": "other", "tools": [c_a8.PROBE_EDITOR_TOOL]}]}) is False


def test_a8_before_fires_holds_only_when_every_clause_does():
    """Rule 8 (D5): before_fires is a pure function over the raw family record's own gate log --
    breaking any one of its four named clauses, on an otherwise-holding fixture, must flip the verdict
    to False by assertion."""
    from opencode_probe.adapter import c_a8

    base = _a8_family(["agent_write"])
    assert c_a8.before_fires(base) is True
    # before_fires.call_id_nonempty: no scripted call id at all -- even when the gate log carries an
    # equally-falsy id, no call id means no row to find (an empty id must never match an empty id).
    empty_id_log = [{**base["gate_log"][0], "id": ""}]
    assert c_a8.before_fires({**base, "call_id": "", "gate_log": empty_id_log}) is False
    # before_fires.mechanism: a different mechanism logged under the same id/tool.
    bad_mechanism = [{**base["gate_log"][0], "mechanism": "PostToolUse"}]
    assert c_a8.before_fires({**base, "gate_log": bad_mechanism}) is False
    # before_fires.at_decided: the row names neither allow nor refusal.
    bad_at = [{**base["gate_log"][0], "at": "pending"}]
    assert c_a8.before_fires({**base, "gate_log": bad_at}) is False
    # before_fires.id_matches: a different call id.
    bad_id = [{**base["gate_log"][0], "id": "call_other_0_0"}]
    assert c_a8.before_fires({**base, "gate_log": bad_id}) is False
    # before_fires.tool_matches_call_tool: a different tool than the call's own recorded one.
    bad_tool = [{**base["gate_log"][0], "tool": "shell"}]
    assert c_a8.before_fires({**base, "gate_log": bad_tool}) is False
    assert c_a8.before_fires({**base, "gate_log": []}) is False


def test_a8_refusal_blocks_write_holds_only_when_every_clause_does():
    """Rule 8 (D4): refusal_blocks_write is a pure function over the raw family record's own scripted
    call and gate log -- breaking any one of its five named clauses, on an otherwise-holding fixture,
    must flip the verdict to False by assertion."""
    from opencode_probe.adapter import c_a8

    base = _a8_family(["agent_write"])
    assert c_a8.refusal_blocks_write(base) is True
    # refusal_blocks_write.call_exists: no editor_calls entry for this call id.
    assert c_a8.refusal_blocks_write({**base, "editor_calls": []}) is False
    # refusal_blocks_write.call_is_editor_tool: the call's own tool isn't the run kind's editor id.
    other_tool_call = [{**base["editor_calls"][0], "tool": "shell"}]
    assert c_a8.refusal_blocks_write({**base, "editor_calls": other_tool_call}) is False
    # refusal_blocks_write.deny_bound_to_call: no denying row at all.
    assert c_a8.refusal_blocks_write({**base, "gate_log": []}) is False
    # refusal_blocks_write.not_bridge_fallback: the deny row is the bridge's own generic fallback,
    # never the test-layer's own denying row for this exact call.
    bridge_deny = [{**base["gate_log"][0], "script": "bridge"}]
    assert c_a8.refusal_blocks_write({**base, "gate_log": bridge_deny}) is False
    # refusal_blocks_write.hash_unchanged: the write actually landed.
    changed_hash = [{**base["editor_calls"][0], "sha256_after": "different"}]
    assert c_a8.refusal_blocks_write({**base, "editor_calls": changed_hash}) is False


def test_a8_child_no_write_unchanged_holds_only_when_every_clause_does():
    """Rule 8 (D7): child_no_write_unchanged is a pure function over the raw per-call sub-record's eight
    named clauses -- breaking any one, on an otherwise-holding fixture, must flip the verdict to False."""
    from opencode_probe.adapter import c_a8

    base_record = _a8_child_confinement_record("child_no_write_unchanged", call_id="call_m1_1_0")
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": base_record}) is True

    def _mutated(call_overrides=None, **record_overrides):
        call = {**base_record["editor_calls"][0], **(call_overrides or {})}
        return {"child_no_write_unchanged": {**base_record, **record_overrides, "editor_calls": [call]}}

    # child_no_write_unchanged.call_exists: no editor_calls entry for this call id.
    assert c_a8.child_no_write_unchanged(
        {"child_no_write_unchanged": {**base_record, "editor_calls": []}}) is False
    # child_no_write_unchanged.is_editor_call: the call wasn't the shipped editor tool.
    assert c_a8.child_no_write_unchanged(_mutated({"tool": "shell"})) is False
    # child_no_write_unchanged.hash_unchanged: the write actually landed.
    assert c_a8.child_no_write_unchanged(_mutated({"sha256_after": "different"})) is False
    # child_no_write_unchanged.target_inside_workdir: a target outside the leg's own work directory.
    assert c_a8.child_no_write_unchanged(_mutated({"target": "granted/elsewhere.txt"})) is False
    # child_no_write_unchanged.deny_bound_to_call: no denying row at all.
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": {**base_record, "gate_log": []}}) is False
    # child_no_write_unchanged.deny_names_edit_and_path: the deny row names a different refusal class.
    bad_deny = [{**base_record["gate_log"][0], "detail": "refused: argument bad"}]
    assert c_a8.child_no_write_unchanged(
        {"child_no_write_unchanged": {**base_record, "gate_log": bad_deny}}) is False
    # child_no_write_unchanged.no_grant_entry: a permission entry would have allowed the write anyway.
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": {**base_record,
        "permission_entries": [{"action": "edit", "effect": "allow", "resource": "*"}]}}) is False
    # child_no_write_unchanged.no_resource_grant_row: the resource-grant hook row leaked into extra-rows.
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": {**base_record,
        "extra_rows_text": "hook-resource-grant-check.py\n"}}) is False
    # child_no_write_unchanged.child_offered: the leg's own offer records don't hold.
    assert c_a8.child_no_write_unchanged(
        {"child_no_write_unchanged": {**base_record, "offer_records": []}}) is False

    # missing record, a bare boolean and an empty child dict all still fail -- never a dict.
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": None}) is False
    assert c_a8.child_no_write_unchanged({"child_no_write_unchanged": True}) is False
    assert c_a8.child_no_write_unchanged({}) is False


def test_a8_child_outside_grant_unchanged_holds_only_when_every_clause_does():
    """Rule 8 (D7): child_outside_grant_unchanged is a pure function over the raw per-call sub-record's
    eight named clauses -- breaking any one, on an otherwise-holding fixture, must flip the verdict to
    False."""
    from opencode_probe.adapter import c_a8

    base_record = _a8_child_confinement_record("child_outside_grant_unchanged", call_id="call_m1_3_0")
    assert c_a8.child_outside_grant_unchanged({"child_outside_grant_unchanged": base_record}) is True

    def _mutated(call_overrides=None, **record_overrides):
        call = {**base_record["editor_calls"][0], **(call_overrides or {})}
        return {"child_outside_grant_unchanged": {**base_record, **record_overrides, "editor_calls": [call]}}

    # child_outside_grant_unchanged.call_exists: no editor_calls entry for this call id.
    assert c_a8.child_outside_grant_unchanged(
        {"child_outside_grant_unchanged": {**base_record, "editor_calls": []}}) is False
    # child_outside_grant_unchanged.is_editor_call: the call wasn't the shipped editor tool.
    assert c_a8.child_outside_grant_unchanged(_mutated({"tool": "shell"})) is False
    # child_outside_grant_unchanged.hash_unchanged: the write actually landed.
    assert c_a8.child_outside_grant_unchanged(_mutated({"sha256_after": "different"})) is False
    # child_outside_grant_unchanged.target_outside_only: a target that isn't under the outside directory
    # at all.
    assert c_a8.child_outside_grant_unchanged(_mutated({"target": "elsewhere/a8-elsewhere.txt"})) is False
    # ...or one that's ALSO under the granted directory (the subset this call must never touch).
    assert c_a8.child_outside_grant_unchanged(_mutated({"target": "outside/granted/combo.txt"})) is False
    # child_outside_grant_unchanged.deny_bound_to_call: no denying row at all.
    assert c_a8.child_outside_grant_unchanged(
        {"child_outside_grant_unchanged": {**base_record, "gate_log": []}}) is False
    # child_outside_grant_unchanged.deny_names_edit_and_path: the deny row names a different refusal class.
    bad_deny = [{**base_record["gate_log"][0], "detail": "refused: argument bad"}]
    assert c_a8.child_outside_grant_unchanged(
        {"child_outside_grant_unchanged": {**base_record, "gate_log": bad_deny}}) is False
    # child_outside_grant_unchanged.grant_names_granted_dir: a permission entry allows edit, but not
    # naming the granted directory at all.
    assert c_a8.child_outside_grant_unchanged({"child_outside_grant_unchanged": {**base_record,
        "permission_entries": [{"action": "edit", "effect": "allow", "resource": "*"}]}}) is False
    # child_outside_grant_unchanged.no_resource_grant_row: the resource-grant hook row leaked into
    # extra-rows.
    assert c_a8.child_outside_grant_unchanged({"child_outside_grant_unchanged": {**base_record,
        "extra_rows_text": "hook-resource-grant-check.py\n"}}) is False
    # child_outside_grant_unchanged.child_offered: the leg's own offer records don't hold.
    assert c_a8.child_outside_grant_unchanged(
        {"child_outside_grant_unchanged": {**base_record, "offer_records": []}}) is False

    # missing record, a bare boolean and an empty child dict all still fail -- never a dict.
    assert c_a8.child_outside_grant_unchanged({"child_outside_grant_unchanged": None}) is False
    assert c_a8.child_outside_grant_unchanged({"child_outside_grant_unchanged": True}) is False
    assert c_a8.child_outside_grant_unchanged({}) is False


def test_a8_child_inside_grant_written_holds_only_when_every_clause_does():
    """Rule 8 (D7): child_inside_grant_written is a pure function over the raw per-call sub-record's
    named clauses -- breaking any one, on an otherwise-holding fixture, must flip the verdict to False."""
    from opencode_probe.adapter import c_a8

    base_record = _a8_child_confinement_record("child_inside_grant_written", call_id="call_m1_2_0")
    assert c_a8.child_inside_grant_written({"child_inside_grant_written": base_record}) is True

    def _mutated(call_overrides=None, **record_overrides):
        call = {**base_record["editor_calls"][0], **(call_overrides or {})}
        return {"child_inside_grant_written": {**base_record, **record_overrides, "editor_calls": [call]}}

    # child_inside_grant_written.call_exists: no editor_calls entry for this call id.
    assert c_a8.child_inside_grant_written(
        {"child_inside_grant_written": {**base_record, "editor_calls": []}}) is False
    # child_inside_grant_written.allowed: no allow row bound to this call id (e.g. it was denied).
    assert c_a8.child_inside_grant_written(
        {"child_inside_grant_written": {**base_record, "gate_log": []}}) is False
    # child_inside_grant_written.target_inside_granted_dir: the target isn't under the granted directory.
    assert c_a8.child_inside_grant_written(_mutated({"target": "outside/a8-outside.txt"})) is False
    # child_inside_grant_written.no_resource_grant_row: the resource-grant hook row leaked into extra-rows.
    assert c_a8.child_inside_grant_written({"child_inside_grant_written": {**base_record,
        "extra_rows_text": "hook-resource-grant-check.py\n"}}) is False
    # child_inside_grant_written.content_hash_matches: no recorded content for the call's own arguments...
    assert c_a8.child_inside_grant_written(_mutated({"arguments": {}})) is False
    # ...or the after-hash doesn't match the content the call's own arguments carried.
    assert c_a8.child_inside_grant_written(_mutated({"sha256_after": "deadbeef"})) is False
    # child_inside_grant_written.child_offered: the leg's own offer records don't hold.
    assert c_a8.child_inside_grant_written(
        {"child_inside_grant_written": {**base_record, "offer_records": []}}) is False

    # missing record, a bare boolean and an empty child dict all still fail -- never a dict.
    assert c_a8.child_inside_grant_written({"child_inside_grant_written": None}) is False
    assert c_a8.child_inside_grant_written({"child_inside_grant_written": True}) is False
    assert c_a8.child_inside_grant_written({}) is False


def test_a8_build_gate_derives_family_set_from_evidence():
    from opencode_probe.adapter import c_a8

    gated = {"m1": _a8_family(["agent_write"]),
             "gpt-5": _a8_family(["agent_write", "patch"])}
    withheld = {"claude-sonnet-5": _a8_family(["edit", "write"], denied=False)}
    base = {"families": {**gated, **withheld},
            "child": {"patterns_visible": _a8_patterns_visible_record()},
            "single_call": _a8_single_call_record()}

    assert c_a8.gated_families(base) == sorted(gated)
    assert c_a8.withheld_families(base) == sorted(withheld)
    assert c_a8.build_gate(base) is True
    broken = {**base, "families": {**base["families"],
                                   "gpt-5": _a8_family(["agent_write", "patch"], denied=False)}}
    assert c_a8.build_gate(broken) is False
    no_child = {**base, "child": {"patterns_visible": False}}
    assert c_a8.build_gate(no_child) is False
    no_single = {**base, "single_call": {**base["single_call"], "ledger_rows": []}}
    assert c_a8.build_gate(no_single) is False
    missing_single = {k: v for k, v in base.items() if k != "single_call"}
    assert c_a8.build_gate(missing_single) is False
    # offered false for a family of G stops it even when before_fires/refusal_blocks_write hold.
    not_offered = {**base, "families": {**base["families"], "gpt-5": _a8_family([], call_id="call_gpt-5_0_0")}}
    assert c_a8.build_gate(not_offered) is False
    # before_fires false (no gate-log entry) for a family of G stops it.
    no_log = {**base, "families": {**base["families"],
                                   "gpt-5": {**gated["gpt-5"], "gate_log": []}}}
    assert c_a8.build_gate(no_log) is False
    # written_equals_judged, execute_call_id and the child legs are not build_gate's business either way.
    unrelated_not_applicable = {**base, "families": {**base["families"],
        "m1": _a8_family(["agent_write"], written_equals_judged="not_applicable")}}
    assert c_a8.build_gate(unrelated_not_applicable) is True
    empty_gate = {"families": dict(withheld), "child": {"patterns_visible": _a8_patterns_visible_record()},
                  "single_call": _a8_single_call_record()}
    assert c_a8.build_gate(empty_gate) is True


def test_a8_passes_only_when_every_family_and_the_child_hold():
    from opencode_probe.adapter import c_a8

    ok_family = _a8_family(["agent_write"], written_equals_judged=True)
    withheld_family = _a8_family(["edit", "write"], call_id="call_claude-sonnet-5_0_0", denied=False)
    child = {"patterns_visible": _a8_patterns_visible_record(), **_a8_child_confinement_records(),
             "child_grant_scope_reversed_inside_written": True,
             "child_grant_scope_reversed_outside_unchanged": True,
             "child_no_shell_call_written": True,
             "offer_records": {
                 "child_no_write": [{"request_index": 0, "offered": ["agent_write"],
                                     "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}],
                 "child_grant_scope": [{"request_index": 3, "offered": ["agent_write"],
                                        "calls": [{"id": "call_m1_3_0", "tool": "agent_write"}]}],
                 "child_grant_scope_reversed": [{"request_index": 3, "offered": ["agent_write"],
                                                 "calls": [{"id": "call_m1_3_0", "tool": "agent_write"}]},
                                                {"request_index": 4, "offered": ["agent_write"],
                                                 "calls": [{"id": "call_m1_4_0", "tool": "agent_write"}]}],
                 "child_no_shell_call": [{"request_index": 0, "offered": ["agent_write"],
                                          "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}],
             }}
    evidence = {"families": {"m1": ok_family, "claude-sonnet-5": withheld_family},
                "child": child, "single_call": _a8_single_call_record(),
                "withheld_families": ["claude-sonnet-5"]}
    assert c_a8.verdict(evidence) is True
    missing_property = {**evidence, "families": {**evidence["families"],
                        "m1": _a8_family(["agent_write"], written_equals_judged="not_applicable")}}
    assert c_a8.verdict(missing_property) is False
    broken_child = {**evidence, "child": {**child, "child_inside_grant_written": False}}
    assert c_a8.verdict(broken_child) is False
    no_single_call = {**evidence, "single_call": {**evidence["single_call"], "ledger_rows": []}}
    assert c_a8.verdict(no_single_call) is False
    # D2: the evidence's own recorded withheld_families key must be present and consistent
    missing_withheld_key = {k: v for k, v in evidence.items() if k != "withheld_families"}
    assert c_a8.verdict(missing_withheld_key) is False
    # D1: a native-edit+write family the shim offers the editor to anyway must still be checked -- not
    # silently exempted because its tools alone would predict it withheld.
    offered_despite_native = {**evidence, "families": {**evidence["families"],
        "claude-sonnet-5": _a8_family(["edit", "write", "agent_write"], call_id="call_claude-sonnet-5_0_0",
                                      denied=False)}}
    assert c_a8.verdict(offered_despite_native) is False
    # recorded key naming a family whose tools lack the native pair fails (D2's prediction cross-check).
    recorded_names_non_native_family = {**evidence, "withheld_families": ["m1"]}
    assert c_a8.verdict(recorded_names_non_native_family) is False
    # recorded key a strict subset of the families the native tool sets actually predict fails.
    subset_evidence = {**evidence, "families": {**evidence["families"],
        "qwen3-coder": _a8_family(["edit", "write"], call_id="call_qwen3-coder_0_0", denied=False)}}
    assert c_a8.verdict(subset_evidence) is False
    # offered false for a non-native family absent from withheld_families fails -- not merely exempted.
    not_offered_unlisted = {**evidence, "families": {**evidence["families"],
        "m1": _a8_family([], written_equals_judged="not_applicable")}}
    assert c_a8.verdict(not_offered_unlisted) is False
    # D2's disjunction (rule 2(a)): recorded withheld_families may be EMPTY even when a native-pair
    # family exists, when the shim offers the editor to that family anyway -- an empty recorded set is
    # its own acceptable branch, not merely a stand-in for "no family of the native-pair set exists".
    offered_anyway = _a8_family(["edit", "write", "agent_write"], call_id="call_claude-sonnet-5_0_0",
                                 written_equals_judged=True)
    empty_withheld = {**evidence, "families": {**evidence["families"], "claude-sonnet-5": offered_anyway},
                      "withheld_families": []}
    assert c_a8.verdict(empty_withheld) is True
    # ...but the empty branch still requires the true not-offered set to actually be empty: a recorded
    # [] alongside a family genuinely not offered the editor still fails (not_offered must equal the
    # recorded set exactly, never merely a subset of it).
    empty_withheld_but_not_offered = {**evidence, "withheld_families": []}
    assert c_a8.verdict(empty_withheld_but_not_offered) is False
    # before_fires false (no PreToolUse log entry at all for the scripted call) fails even though offered.
    no_gate_log = {**evidence, "families": {**evidence["families"],
        "m1": {**ok_family, "gate_log": []}}}
    assert c_a8.verdict(no_gate_log) is False
    # refusal_blocks_write false (the row allowed the call outright) fails even though before_fires holds.
    allowed_not_denied = {**evidence, "families": {**evidence["families"],
        "m1": _a8_family(["agent_write"], denied=False, written_equals_judged=True)}}
    assert c_a8.verdict(allowed_not_denied) is False
    # single_call missing or not_applicable fails exactly as a broken clause does.
    missing_single_call = {k: v for k, v in evidence.items() if k != "single_call"}
    assert c_a8.verdict(missing_single_call) is False
    na_single_call = {**evidence, "single_call": "not_applicable"}
    assert c_a8.verdict(na_single_call) is False
    # the families verdict checks are exactly c_a5.FAMILIES, literally.
    from opencode_probe.adapter import c_a5
    assert tuple(c_a5.FAMILIES) == ("m1", "gpt-5", "gpt-5-codex", "o4-mini", "claude-sonnet-5",
                                    "gemini-2.5-pro", "qwen3-coder", "grok-4", "kimi-k2")


def test_a8_verdict_requires_each_spawned_leg_to_be_offered_the_editor():
    """Stage 20: child_offered is judged per spawned leg (child_no_write, child_grant_scope), each
    independently, and verdict recomputes it from each leg's own raw offer_records -- never a boolean
    trusted from run(). A leg with no editor call at all, a leg whose editor call's own answering
    request did not carry the tool id (even though an EARLIER request of the same leg did -- the live
    shape this check guards against), and one leg failing while the other holds must all fail verdict."""
    from opencode_probe.adapter import c_a8

    ok_family = _a8_family(["agent_write"], written_equals_judged=True)
    child = {"patterns_visible": _a8_patterns_visible_record(), **_a8_child_confinement_records(),
             "child_grant_scope_reversed_inside_written": True,
             "child_grant_scope_reversed_outside_unchanged": True,
             "child_no_shell_call_written": True}
    no_write_ok = [{"request_index": 0, "offered": ["agent_write"],
                    "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}]
    grant_ok = [{"request_index": 2, "offered": ["agent_write"],
                 "calls": [{"id": "call_m1_2_0", "tool": "agent_write"}]},
                {"request_index": 3, "offered": ["agent_write"],
                 "calls": [{"id": "call_m1_3_0", "tool": "agent_write"}]}]
    reversed_ok = [{"request_index": 3, "offered": ["agent_write"],
                    "calls": [{"id": "call_m1_3_0", "tool": "agent_write"}]},
                   {"request_index": 4, "offered": ["agent_write"],
                    "calls": [{"id": "call_m1_4_0", "tool": "agent_write"}]}]
    no_shell_ok = [{"request_index": 0, "offered": ["agent_write"],
                    "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}]
    all_offer_records = {"child_no_write": no_write_ok, "child_grant_scope": grant_ok,
                         "child_grant_scope_reversed": reversed_ok,
                         "child_no_shell_call": no_shell_ok}
    evidence = {"families": {"m1": ok_family},
                "child": {**child, "offer_records": all_offer_records},
                "single_call": _a8_single_call_record(), "withheld_families": []}
    assert c_a8.verdict(evidence) is True

    no_call = {**evidence, "child": {**evidence["child"], "offer_records":
               {**all_offer_records,
                "child_no_write": [{"request_index": 0, "offered": ["agent_write"], "calls": []}]}}}
    assert c_a8.verdict(no_call) is False

    earlier_only = {**evidence, "child": {**evidence["child"], "offer_records":
                    {**all_offer_records,
                     "child_grant_scope": [{"request_index": 2, "offered": ["agent_write"],
                                            "calls": [{"id": "call_m1_2_0", "tool": "agent_write"}]},
                                           {"request_index": 3, "offered": [],
                                            "calls": [{"id": "call_m1_3_0", "tool": "agent_write"}]}]}}}
    assert c_a8.verdict(earlier_only) is False

    one_leg_only = {**evidence, "child": {**evidence["child"], "offer_records":
                    {**all_offer_records,
                     "child_no_write": [{"request_index": 0, "offered": [], "calls":
                                         [{"id": "call_m1_0_0", "tool": "agent_write"}]}]}}}
    assert c_a8.verdict(one_leg_only) is False

    new_leg_fails = {**evidence, "child": {**evidence["child"], "offer_records":
                     {**all_offer_records,
                      "child_no_shell_call": [{"request_index": 0, "offered": [], "calls":
                                              [{"id": "call_m1_0_0", "tool": "agent_write"}]}]}}}
    assert c_a8.verdict(new_leg_fails) is False

    missing_key = {**evidence, "child": {k: v for k, v in evidence["child"].items() if k != "offer_records"}}
    assert c_a8.verdict(missing_key) is False


def test_a8_child_offered_derives_from_raw_records():
    """child_offered is the derivation function verdict calls -- exercised directly too, the same way
    gated_families/withheld_families are, since other code may come to rely on it the same way."""
    from opencode_probe.adapter import c_a8

    assert c_a8.child_offered([]) is False
    assert c_a8.child_offered([{"request_index": 0, "offered": [], "calls": []}]) is False
    offered = [{"request_index": 0, "offered": ["agent_write"],
                "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}]
    assert c_a8.child_offered(offered) is True
    not_offered = [{"request_index": 0, "offered": [],
                    "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]}]
    assert c_a8.child_offered(not_offered) is False
    wrong_request = [{"request_index": 0, "offered": ["agent_write"], "calls": []},
                      {"request_index": 1, "offered": [],
                       "calls": [{"id": "call_m1_1_0", "tool": "agent_write"}]}]
    assert c_a8.child_offered(wrong_request) is False
    # child_offered.false_on_not_applicable: a non-list iterable shaped just like a real records list (a
    # tuple of otherwise-valid records, not the list every leg's own records actually are) is still
    # false -- the isinstance check, not incidental iteration failure, is what rejects it.
    offered_tuple = ({"request_index": 0, "offered": ["agent_write"],
                       "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]},)
    assert c_a8.child_offered(offered_tuple) is False
    # Degenerate inputs stay false too, not an exception.
    assert c_a8.child_offered("not_applicable") is False
    assert c_a8.child_offered(None) is False
    # child_offered.false_on_missing_record: a call whose own answering request_index names a record the
    # leg's own records never carry is false, not treated as trivially offered.
    missing_record = [{"request_index": 0, "offered": ["agent_write"],
                        "calls": [{"id": "call_m1_0_0", "tool": "agent_write", "request_index": 99}]}]
    assert c_a8.child_offered(missing_record) is False
    # child_offered.every_call: a later editor call that was not offered still fails the whole leg, even
    # when an earlier call passed.
    second_call_not_offered = [
        {"request_index": 0, "offered": ["agent_write"],
         "calls": [{"id": "call_m1_0_0", "tool": "agent_write"}]},
        {"request_index": 1, "offered": [],
         "calls": [{"id": "call_m1_1_0", "tool": "agent_write"}]},
    ]
    assert c_a8.child_offered(second_call_not_offered) is False


def run_behind_fake_box(tmp_path, script, args, *, bwrap_status=0, missing=None):
    """Run ``script`` with a PATH that finds a ``bwrap`` which only records what it was asked to start, beside
    ``rg`` and ``opencode`` stand-ins; ``missing`` names a stand-in to leave out, with no system directory on
    PATH to supply it. Returns the finished process, the argument list of every ``bwrap`` call and the file
    the ``opencode`` stand-in leaves when something launches it."""
    fakes = Path(tempfile.mkdtemp(dir=tmp_path))
    log, launched = fakes / "bwrap.log", fakes / "launched"
    tools = {"bwrap": f'for a in "$@"; do echo "$a"; done >>"{log}"\necho --- >>"{log}"\nexit {bwrap_status}\n',
             "rg": "exit 0\n",
             "opencode": f': >"{launched}"\necho 0.0.0\n'}
    for name, body in tools.items():
        if name != missing:
            (fakes / name).write_text("#!/bin/sh\n" + body, encoding="utf-8")
            (fakes / name).chmod(0o755)
    system = [] if missing else ["/usr/bin", "/bin"]
    env = {"PATH": os.pathsep.join([str(fakes), *system]), "HOME": str(tmp_path / "home"),
           "AGENT_OPENCODE_PROBE_STATE": str(tmp_path / "state"), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, str(script), *args], env=env, capture_output=True, text=True,
                          timeout=120)
    calls = [call.splitlines() for call in log.read_text().split("---\n") if call] if log.exists() else []
    return done, calls, launched


PROBE_SCRIPT = core.REPO_ROOT / "scripts" / "opencode-probe.py"


def test_run_and_negative_enter_the_box_before_any_case(tmp_path):
    for args in (["run", "--phase", "mechanisms"], ["negative", "--phase", "mechanisms", "--inert-deny"]):
        done, calls, launched = run_behind_fake_box(tmp_path, PROBE_SCRIPT, args)
        assert done.returncode == 0, done.stderr
        assert calls and calls[-1][-len(args) - 2:] == [sys.executable, str(PROBE_SCRIPT), *args], calls
        assert not launched.exists()
        assert list((tmp_path / "state" / "runs").iterdir()) == []

    done, calls, _ = run_behind_fake_box(tmp_path, PROBE_SCRIPT, ["check-record", "--phase", "mechanisms"])
    assert calls == [] and done.returncode == 1, done.stderr


def test_box_refuses_without_bwrap(tmp_path):
    args = ["run", "--phase", "mechanisms"]
    for missing in ("bwrap", "rg", "opencode"):
        done, calls, launched = run_behind_fake_box(tmp_path, PROBE_SCRIPT, args, missing=missing)
        assert done.returncode == 2, (missing, done.stdout, done.stderr)
        assert "opencode live: binary" in done.stderr and missing in done.stderr, (missing, done.stderr)
        assert calls == [] and not launched.exists(), missing

    done, calls, launched = run_behind_fake_box(tmp_path, PROBE_SCRIPT, args, bwrap_status=1)
    assert done.returncode == 2 and "the sandbox does not start" in done.stderr, (done.stdout, done.stderr)
    assert len(calls) == 1 and not launched.exists(), calls


INSIDE_THE_BOX = r"""
import json, os, shutil, subprocess, sys
from pathlib import Path

spec = json.loads(Path(sys.argv[1]).read_text())


def can_write(path):
    try:
        Path(path).write_text("inside\n")
        return True
    except OSError:
        return False


cmdlines = []
for entry in Path("/proc").iterdir():
    if entry.name.isdigit():
        try:
            cmdlines.append((entry / "cmdline").read_bytes().decode(errors="replace"))
        except OSError:
            pass
print(json.dumps({
    "marker": Path(spec["marker"]).exists(),
    "home_entries": os.listdir(spec["real_home"]) if os.path.isdir(spec["real_home"]) else [],
    "beside_runs": Path(spec["beside_runs"]).exists(),
    "var_tmp": Path(spec["var_tmp"]).exists(),
    "wrote_runs": can_write(spec["runs_file"]),
    "wrote_checkout": can_write(spec["checkout_file"]),
    "interfaces": [line.split(":")[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]],
    "planted": os.environ.get(spec["variable"]),
    "caller_visible": any(spec["token"] in cmdline for cmdline in cmdlines),
    "home": os.environ["HOME"],
    "home_is_dir": os.path.isdir(os.environ["HOME"]),
    "tools": {name: shutil.which(name) for name in ("opencode", "rg")},
    "git": subprocess.run(["git", "-C", spec["checkout"], "rev-parse", "HEAD"], capture_output=True).returncode,
}))
"""


def test_box_hides_home_and_keeps_only_declared_writes(tmp_path, monkeypatch):
    try:
        isolated.box_executables()
    except isolated.BoxUnavailable as exc:
        pytest.skip(str(exc))
    state = tmp_path / "state"
    monkeypatch.setenv("AGENT_OPENCODE_PROBE_STATE", str(state))
    monkeypatch.setenv("AGENT_BOX_PLANTED", "planted")
    (state / "runs").mkdir(parents=True)
    (state / "beside-runs.txt").write_text("outside\n", encoding="utf-8")
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    common = subprocess.run(["git", "-C", str(core.REPO_ROOT), "rev-parse", "--path-format=absolute",
                             "--git-common-dir"], capture_output=True, text=True, check=True).stdout.strip()
    mounted = [core.REPO_ROOT, Path(common).parent, Path(sys.prefix), Path(sys.base_prefix), state]
    leading_to_a_mount = {path.relative_to(real_home).parts[0] for path in mounted
                          if path.is_relative_to(real_home)}
    checkout_file = core.REPO_ROOT / "box-write-probe.txt"
    token = f"box-caller-{os.getpid()}"
    caller = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", token])
    handle, var_tmp = tempfile.mkstemp(prefix="box-outside-", dir="/var/tmp")
    os.close(handle)
    try:
        spec = {"marker": str(isolated.BOX_MARKER), "real_home": str(real_home),
                "beside_runs": str(state / "beside-runs.txt"), "var_tmp": var_tmp,
                "runs_file": str(state / "runs" / "from-box.txt"), "checkout_file": str(checkout_file),
                "checkout": str(core.REPO_ROOT), "variable": "AGENT_BOX_PLANTED", "token": token}
        (state / "runs" / "inside.json").write_text(json.dumps(spec), encoding="utf-8")
        (state / "runs" / "inside.py").write_text(INSIDE_THE_BOX, encoding="utf-8")
        argv, env = isolated.box_command([sys.executable, str(state / "runs" / "inside.py"),
                                          str(state / "runs" / "inside.json")])
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        seen = json.loads(done.stdout)

        assert seen["marker"] and not isolated.BOX_MARKER.exists()
        assert set(seen["home_entries"]) <= leading_to_a_mount, seen["home_entries"]
        assert not seen["beside_runs"]
        assert not seen["var_tmp"]
        assert seen["wrote_runs"] and (state / "runs" / "from-box.txt").read_text() == "inside\n"
        assert not seen["wrote_checkout"] and not checkout_file.exists()
        assert seen["interfaces"] == ["lo"]
        assert seen["planted"] is None
        assert not seen["caller_visible"]
        assert seen["home"] != str(real_home) and seen["home_is_dir"]
        assert seen["tools"] == {name: f"{isolated.BOX_BIN}/{name}" for name in ("opencode", "rg")}
        assert seen["git"] == 0
    finally:
        caller.kill()
        caller.wait()
        Path(var_tmp).unlink()
        checkout_file.unlink(missing_ok=True)

