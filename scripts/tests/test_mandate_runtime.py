"""The service chooses its own client, independent of the interactive command that started it."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

from lib import host_llm, opencode_spawn
from mandate_cycle import driver, runtime


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "home"
    directory = home / ".config/agent-debt-cycle"
    directory.mkdir(parents=True)
    (home / ".local/bin").mkdir(parents=True)
    (home / ".opencode/bin").mkdir(parents=True)
    (home / ".claude-agent").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-agent"))
    monkeypatch.setenv("PATH", str(home / ".local/bin"))
    monkeypatch.setattr(runtime.opencode_cost, "p6_missing", lambda: frozenset())
    for name in ("AGENT_OPENCODE_MODEL_MEDIUM", "AGENTCTL_RUNTIME_HOST", "AGENTCTL_OWN_SESSION"):
        monkeypatch.delenv(name, raising=False)
    return directory


def executable(path, text="#!/bin/sh\nexit 0\n"):
    path.write_text(text)
    path.chmod(0o700)


def check_cli(capsys, *, success):
    code = driver.main(["runtime-check", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is success and (code == 0) is success
    return data


@pytest.mark.parametrize("text", [
    "", 'runtime="mistake"', 'runtime="opencode"\nlauncher="claude"',
    'runtime="claude"\nmodel="other/m"', 'runtime="claude"\nlauncher="../bin/claude"',
    'runtime="claude"\nlauncher="claude;exit"', 'runtime="opencode"\nmodel="bad model"',
    'runtime="opencode"\nunsupported="do-not-print"', 'runtime="unterminated', 'runtime=[]',
])
def test_bad_configuration_never_falls_back_to_an_installed_command(profile, capsys, text):
    executable(Path.home()/".local/bin/claude")
    (profile / "runtime.toml").write_text(text)
    result = check_cli(capsys, success=False)
    assert result["reason"] == "invalid-config" and "do-not-print" not in str(result)


def test_open_code_only_no_claude_no_parent_and_no_probe_bypass(profile, capsys, monkeypatch):
    (profile / "launcher").write_text("claude-old\n")
    (profile / "runtime.toml").write_text('runtime = "opencode"\nmodel = "local/sample"\n')
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "unrelated")
    monkeypatch.setenv("AGENTCTL_OWN_SESSION", "old")
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "cursor")
    monkeypatch.setenv("PATH", str(runtime.SELECTOR) + ":" + os.environ["PATH"])
    original = dict(os.environ)
    assert check_cli(capsys, success=False)["reason"] == "no-binary"
    executable(Path.home()/".opencode/bin/opencode")
    calls = []

    def preflight(model):
        assert not shutil.which("claude")
        assert host_llm.bound_host() == "opencode"
        assert not os.getenv("CLAUDE_CODE_SESSION_ID") and not os.getenv("AGENTCTL_OWN_SESSION")
        calls.append(model)
        if len(calls) == 1:
            return opencode_spawn.Refusal("no-probe-record", "stale child record")
        return None

    monkeypatch.setattr(opencode_spawn, "preflight", preflight)
    assert check_cli(capsys, success=False)["reason"] == "no-probe-record"
    info = check_cli(capsys, success=True)
    assert info["runtime"] == "opencode" and info["model"] == "local/sample"
    assert calls == ["local/sample", "local/sample"] and dict(os.environ) == original


def test_switching_configs_in_one_process_never_reuses_a_parent_or_selector(profile, capsys, monkeypatch):
    monkeypatch.setenv("AGENTCTL_RUNTIME_HOST", "opencode")
    executable(Path.home()/".local/bin/claude-personal")
    (profile / "launcher").write_text("claude-personal\n")
    legacy = check_cli(capsys, success=True)
    assert legacy["runtime"] == "claude" and legacy["launcher"] == "claude-personal"
    (profile / "runtime.toml").write_text('runtime="claude"\nlauncher="claude-different"\n')
    assert check_cli(capsys, success=False)["reason"] == "no-launcher"
    executable(Path.home()/".local/bin/claude-different")
    assert check_cli(capsys, success=True)["launcher"] == "claude-different"
    (profile / "runtime.toml").write_text('runtime="claude"\n')
    assert check_cli(capsys, success=False)["reason"] == "no-binary"
    executable(Path.home()/".local/bin/claude")
    assert check_cli(capsys, success=True)["launcher"] == "claude"
    assert os.environ["AGENTCTL_RUNTIME_HOST"] == "opencode"


def test_tool_subprocesses_are_not_engine_sessions(profile, monkeypatch):
    for key in ("AGENTCTL_RUNTIME_HOST", "AGENTCTL_HARNESS_SESSION_ID", "CLAUDE_CODE_SESSION_ID",
                "AGENTCTL_OWN_SESSION", "AGENTCTL_ROOT_SESSION_ID"):
        monkeypatch.setenv(key, "opencode")
    got = driver.real_run([sys.executable, "-c",
        "import os; print([k for k in os.environ if os.environ[k] == 'opencode'])"])
    assert got.returncode == 0 and got.stdout.strip() == "[]"
    assert os.environ["AGENTCTL_RUNTIME_HOST"] == "opencode"


def _step(cost, tokens=None):
    return json.dumps({"type": "step_finish", "sessionID": "oc",
                       "part": {"cost": cost, "tokens": tokens or {}}})


def test_budget_uses_reported_cost_and_adds_marker_calls_only_once():
    from lib.opencode_cost import SpendLimit
    meter = SpendLimit(1.0, "lab/sample")
    assert not meter.observe("not a JSON event")
    assert not meter.observe('{"type":"step_start"}')
    assert not meter.observe(_step(0.25))
    meter.reconcile(0.25)
    meter.add_call(0.25)
    assert meter.total == 0.50
    assert meter.observe(_step(0.50))
    assert meter.reason == "max-budget-usd" and meter.total == 1
    meter.reconcile(0.85)
    assert meter.total == pytest.approx(1.10)


def test_partial_or_malformed_usage_never_reopens_a_budget():
    from lib.opencode_cost import SpendLimit
    for bad in (None, float("nan"), -1, True, False, 10**400):
        limit = SpendLimit(15, "lab/sample", prices={})
        assert limit.observe(_step(bad))
        assert limit.reason == "unknown-cost" and limit.total is None
        limit.reconcile(1)
        assert limit.total is None


def test_step_limit_prices_proxy_tokens_like_the_session_store():
    from lib.opencode_cost import SpendLimit
    prices = {"sample": dict(input_per_mtok=2, cache_write_per_mtok=3, cache_read_per_mtok=1,
                             output_per_mtok=4)}
    limit = SpendLimit(2, "lab/sample", prices=prices)
    tokens = dict(input=100_000, output=100_000, reasoning=100_000, cache=dict(read=100_000, write=100_000))
    assert not limit.observe(_step(0, tokens))
    assert limit.total == pytest.approx(1.4)
    assert limit.observe(_step(0, tokens)) and limit.reason == "max-budget-usd"


def test_auxiliary_calls_share_the_remaining_allowance(monkeypatch):
    from lib import opencode_cost, opencode_env
    monkeypatch.setattr(opencode_env, "not_ready", lambda: None)
    monkeypatch.setattr(opencode_env, "run_kwargs", lambda: {"env": {}})
    monkeypatch.setattr(opencode_cost, "call_usage", lambda *a, **k: opencode_cost.Usage(cost=0.25))
    monkeypatch.setattr(host_llm, "_write_ledger", lambda *a, **kw: None)
    called = []

    def fake_run(*args, **kwargs):
        called.append(args)
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    limit = opencode_cost.SpendLimit(1, "lab/sample")
    limit.reconcile(0.75)
    argv = ["opencode", "run", "--standalone", "--auto", "--format", "json", "--model", "lab/sample",
            "--agent", opencode_env.AGENT_NAME]
    with opencode_cost.meter_calls(limit):
        first = host_llm.launch_single_call(argv, stdin="fixture", timeout=1)
        assert first.cost_usd == 0.25 and limit.total == 1.0
        assert host_llm.launch_single_call(argv, stdin="again", timeout=1).returncode != 0
    assert host_llm.launch_single_call(argv, stdin="unrelated", timeout=1).returncode == 0
    assert len(called) == 2


def test_judge_uses_measured_open_code_cost_not_a_flat_charge(monkeypatch):
    monkeypatch.setattr(host_llm, "effective_host", lambda _: "opencode")
    monkeypatch.setattr(driver, "model_for", lambda *_: "fixture/test")
    monkeypatch.setattr(driver, "judge_ledger", Mock())

    def fake(argv, **kwargs):
        out = json.dumps({"type": "text", "part": {"text": "OK"}})
        proc = subprocess.CompletedProcess(argv, 0, out, "")
        proc.cost_usd = 0.002
        return proc

    monkeypatch.setattr(host_llm, "launch_single_call", fake)
    assert driver.real_judge("triage", max_budget_usd=1.5) == ("OK", 0.002)


def test_check_proposed_file_preserves_the_active_launcher(profile, capsys, monkeypatch):
    (profile / "launcher").write_text("claude-old\n")
    executable(Path.home()/".local/bin/claude-old")
    proposed = profile / "runtime.opencode.toml"
    args = ["runtime-check", "--config", str(proposed), "--json"]
    assert driver.main(args) != 0
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid-config"
    proposed.write_text('runtime = "opencode"\nmodel="lab/chosen"\n')
    monkeypatch.setattr(opencode_spawn, "preflight", lambda _: None)
    assert driver.main(args) == 0
    assert json.loads(capsys.readouterr().out)["model"] == "lab/chosen"
    assert check_cli(capsys, success=True)["launcher"] == "claude-old"
    assert not (profile / "runtime.toml").exists()


def test_check_rejects_a_model_routed_outside_the_configured_provider(profile, capsys, monkeypatch):
    from lib import opencode_env
    monkeypatch.setattr(opencode_spawn, "preflight", lambda _: None)
    monkeypatch.setattr(opencode_env, "provider_config", lambda: {"providers": {"local": {}}})
    (profile / "runtime.toml").write_text('runtime = "opencode"\nmodel="other/chosen"\n')
    assert check_cli(capsys, success=False)["reason"] == "wrong-provider"


def test_missing_cost_store_evidence_stops_before_a_paid_call(profile, capsys, monkeypatch):
    monkeypatch.setattr(opencode_spawn, "preflight", lambda _: None)
    monkeypatch.setattr(runtime.opencode_cost, "p6_missing", lambda: {"schema"})
    (profile / "runtime.toml").write_text('runtime = "opencode"\nmodel="lab/chosen"\n')
    info = check_cli(capsys, success=False)
    assert info["reason"] == "no-cost-store"
    assert info["local_price_rows"] == {"medium": False, "low": False}


def test_tool_env_cannot_launch_the_selector_or_inherit_the_selected_model(profile, monkeypatch):
    monkeypatch.setenv("PATH", str(runtime.SELECTOR) + ":" + os.environ["PATH"])
    monkeypatch.setenv("AGENT_LINEAGE_IDS", "a,b")
    with runtime.activated(runtime.Runtime("opencode", model="isolated/chosen")):
        tools = runtime.tool_env()
        assert "AGENT_OPENCODE_MODEL_MEDIUM" not in tools
        assert "AGENT_LINEAGE_IDS" not in os.environ
        assert not shutil.which("claude", path=tools["PATH"])
    with runtime.activated(runtime.Runtime("claude", "claude-test")):
        assert shutil.which("claude")
        assert not shutil.which("claude", path=runtime.tool_env()["PATH"])


def test_a_cycle_keeps_its_wrapper_until_the_next_invocation(profile):
    binaries = Path.home() / ".local/bin"
    (binaries / "bash").symlink_to("/bin/bash")
    for launcher in ("claude-first", "claude-next"):
        executable(binaries / launcher, '#!/bin/sh\nprintf "%s\\n" "$CLAUDE_MANDATE_LAUNCHER" "$@"\n')
    config = profile / "runtime.toml"
    config.write_text('runtime = "claude"\nlauncher = "claude-first"\n')
    with runtime.activated(runtime.load()):
        config.write_text('runtime = "claude"\nlauncher = "claude-next"\n')
        selected = subprocess.check_output(["claude", "--max-budget-usd", "1.25"], text=True, timeout=5)
        assert selected.splitlines() == ["claude-first", "--max-budget-usd", "1.25"]
    with runtime.activated(runtime.load()):
        assert subprocess.check_output(["claude"], text=True, timeout=5).strip() == "claude-next"
