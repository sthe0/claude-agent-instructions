"""The short status and compact hook report the same evidence without driving the session."""
import datetime as dt
import io
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, gates, forecast
from agentctl.directive import Directive
from agentctl.state import OrderAgreement, PermissionRequest, SessionState
from agentctl.store import FileStateStore
from lib import config_root, engine_session_binding
from test_effort_trigger import _to_executing_stage1
from test_hook_session_due import _load_hook

SID = "engine-a"


@pytest.fixture
def profile(tmp_path, monkeypatch, venued_fixtures_dir):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "isolated"))
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "vendor/glm-5.4")
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "vendor/glm-5.3")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("AGENTCTL_COMPACT_BRIEF", raising=False)
    monkeypatch.setattr(forecast, "recent_rows", lambda *a, **k: [])
    store = FileStateStore(config_root.agentctl_state_dir())
    p = config_root.plans_dir() / "two.toml"
    p.parent.mkdir(parents=True)
    p.write_bytes((venued_fixtures_dir / "plan_two_stage.toml").read_bytes())
    _to_executing_stage1(store, SID, str(p))
    st = store.load(SID)
    st.goal = "Deliver a module\nwith tests" + " and examples" * 100
    st.order_agreement = OrderAgreement("a"*64, {}, str(p), 9, note="private-note")
    st.approval.note = "private-note"
    st.log("resolve_permission", decision="deny", by="user", note="private-note")
    st.log("dispatch", stage=1, kind="developer", returncode=0, raw="private-output")
    store.save(st)
    return store


def brief(store):
    result = cli.cmd_status(Namespace(session=SID, brief=True), store=store)
    assert result.ok
    return result.data


def test_brief_is_bounded_and_preserves_ordinary_status(profile):
    p = profile.path(SID)
    before = p.read_bytes()
    plain = cli.cmd_status(Namespace(session=SID), store=profile)
    assert "stages" in plain.data and "remaining" not in plain.data
    d = brief(profile)
    assert d["session"] == SID and d["node"] == "EXECUTING"
    assert d["stage"]["index"] == 1
    assert "module" in d["goal"] and len(d["goal"]) < 280
    assert d["accepted"]["order"] == "a"*64
    assert d["accepted"]["plan"] == profile.load(SID).accepted_plan_digest
    assert d["accepted"]["approved"] and d["review"]["version"] == "accepted"
    assert d["decisions"][-1]["decision"] == "deny"
    assert "inspect" in d["next"].lower() and "result" in d["next"].lower()
    assert "remaining" in d and "ask" in d and len(json.dumps(d)) < 3000
    assert "private-" not in json.dumps(d) and p.read_bytes() == before


def test_changed_plan_uses_existing_delta_and_no_new_authority(profile, monkeypatch):
    s = profile.load(SID)
    p = Path(s.plan_path)
    p.write_text(p.read_text().replace("Scaffold module", "Build module"))
    monkeypatch.setattr(gates, "plan_review_delta", lambda a, doc: (False, {1, 2}))
    result = brief(profile)
    assert result["review"]["version"] == "changed"
    assert result["review"]["stages"] == [1, 2]
    assert "plan-review-delta" in result["next"] and "dispatch" not in result["next"]
    p.write_text("invalid")
    result = brief(profile)
    assert result["review"]["version"] == "unavailable"
    assert "dispatch" not in result["next"]


def test_pending_permission_and_effort_never_become_implicit_grants(profile, monkeypatch):
    state = profile.load(SID)
    state.permission_request = PermissionRequest("Bash(echo private-output)", 1)
    profile.save(state)
    monkeypatch.setattr(gates, "open_fire_record", lambda s: {"axis":"minutes"})
    monkeypatch.setattr(forecast, "data", lambda *a, **k: {
        "forecast": {"remaining": {"usd": -2., "minutes": 17.}, "signal": 80}})
    d = brief(profile)
    assert {"permission", "effort"} <= set(d["pending"])
    assert "private-output" not in json.dumps(d)
    assert "dispatch" not in d["next"]
    assert d["remaining"] == {"usd": -2., "minutes": 17.}
    assert d["signal"] == 80


def test_cli_refusal_has_no_raw_arguments_or_error_and_expires(profile, monkeypatch, capsys):
    monkeypatch.setitem(cli.COMMANDS, "approve", lambda args, **kw: Directive(
        False, "EXECUTING", "review_plan", "private-reason and output"))
    a = ["--state-root", str(profile.root)]
    assert cli.main(a + ["approve", "--session", SID, "--by", "private-person"]) == 1
    capsys.readouterr()
    assert cli.main(a + ["status", "--session", SID, "--brief"]) == 0
    d = json.loads(capsys.readouterr().out)["data"]
    assert d["last_refusal"]["command"] == "approve"
    assert d["last_refusal"]["action"] == "review_plan"
    assert "private" not in json.dumps(d)
    s = profile.load(SID)
    s.log("next_stage", stage=1)
    profile.save(s)
    assert brief(profile)["last_refusal"] is None


def test_session_start_after_compaction_uses_binding_and_preserves_state(profile, monkeypatch, capsys):
    h = _load_hook()
    monkeypatch.setattr(h, "CHECKS", [])
    from lib.telemetry.meter import wake
    monkeypatch.setattr(wake, "ensure_running", lambda **kwargs: None)
    profile.save(SessionState("harness", "unrelated"))
    engine_session_binding.record_drive("harness", SID, dt.datetime.now(dt.timezone.utc))
    p = profile.path(SID)
    before = p.read_bytes()

    def run(source):
        payload = {"hook_event_name": "SessionStart", "session_id": "harness", "source": source}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        assert h.main([]) == 0
        return capsys.readouterr().out

    assert not run("startup") and not run("resume")
    context = run("compact")
    assert SID in context and "unrelated" not in context and "private-" not in context
    assert json.loads(context.splitlines()[-1]) == brief(profile)
    assert p.read_bytes() == before
    monkeypatch.setenv("AGENTCTL_COMPACT_BRIEF", "0")
    assert not run("compact")
    monkeypatch.delenv("AGENTCTL_COMPACT_BRIEF")
    monkeypatch.setenv("ANTHROPIC_MODEL", "other")
    assert not run("compact")
    monkeypatch.setenv("AGENTCTL_COMPACT_BRIEF", "1")
    assert SID in run("compact")


def test_unsubmitted_order_never_implies_approval(store):
    st = SessionState(SID, "task", node="PLANNING", goal="target", order_agreement_armed=True)
    store.save(st)
    d = brief(store)
    assert d["accepted"]["order"] is None
    assert not d["accepted"]["approved"]
    assert "order" in d["pending"] and "order" in d["next"]
    assert d["remaining"] is None


def test_implicit_brief_follows_binding_only_for_default_status(profile, monkeypatch, capsys):
    import agentctl.store as stores
    monkeypatch.setattr(stores, "DEFAULT_ROOT", profile.root)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    profile.save(SessionState("outer", "unused"))
    engine_session_binding.record_drive("outer", SID, dt.datetime.now(dt.timezone.utc))
    assert cli.main(["status", "--brief"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["session"] == SID
    assert cli.main(["status", "--session", "outer", "--brief"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["session"] == "outer"
    assert engine_session_binding.resolve("outer") == SID


def test_private_refusal_expires_on_edited_file_and_tolerates_disk_full(profile, monkeypatch):
    from agentctl import brief as summaries
    s = profile.load(SID)
    args = Namespace(command="approve", session=SID)
    r = Directive(False, s.node, "inspect", "private-reason", marker="ESCALATE")
    version = summaries.before(args, profile)
    summaries.remember(args, profile, version, None, r)
    assert brief(profile)["last_refusal"]["marker"] == "ESCALATE"
    path = Path(s.plan_path)
    path.write_text(path.read_text() + "\n# new version")
    assert brief(profile)["last_refusal"] is None

    def full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(summaries, "replace_state", full)
    summaries.remember(args, profile, version, None, r)
    assert brief(profile)["last_refusal"] is None


def test_inspection_failure_is_never_a_live_refusal(profile):
    from agentctl import brief as summaries
    assert summaries.before(Namespace(command="dispatch", session=SID, preflight=True), profile) is None
    assert summaries.before(Namespace(command="pr-round", session=SID, show=True), profile) is None
    assert summaries.before(Namespace(command="status", session=SID), profile) is None


def test_compact_does_not_render_foreign_child_or_corrupt_state(profile, monkeypatch):
    from agentctl.brief import compact
    data = {"session_id": SID, "source": "compact", "hook_event_name": "SessionStart"}
    assert not compact(data | {"agent_id": "unrelated"})
    monkeypatch.setenv("AGENTCTL_NORM_HANDOFF", "1")
    assert not compact(data)
    monkeypatch.delenv("AGENTCTL_NORM_HANDOFF")
    profile.path(SID).write_text("{}")
    h = _load_hook()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    h.compact_summary()
    assert profile.path(SID).read_text() == "{}"
