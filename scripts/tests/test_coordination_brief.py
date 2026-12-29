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
    status = brief(profile)
    del status["reminders"]
    assert json.loads(context.splitlines()[-1]) == status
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


def _bind(profile, *ids):
    for sid in ids:
        engine_session_binding.record_drive("outer", sid, dt.datetime.now(dt.timezone.utc))


@pytest.fixture
def parallel(profile, monkeypatch):
    import agentctl.store as stores
    monkeypatch.setattr(stores, "DEFAULT_ROOT", profile.root)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    for name in ("AGENTCTL_PARALLEL_REMINDER", "AGENTCTL_OWN_SESSION",
                 "AGENTCTL_NORM_HANDOFF", "AGENT_RECURSION_DEPTH"):
        monkeypatch.delenv(name, raising=False)
    ready = profile.load(SID)
    ready.host_binds = [{"root_session_id": "outer"}]
    profile.save(ready)
    ready.session_id, ready.task_id, ready.node = "delivery", "stage-checks", "VERIFYING"
    ready.current_stage = None
    ready.stages[0].outcome.status = "PASSED"
    ready.stages[1].optional = True
    ready.stages[1].outcome.status = "SKIPPED"
    profile.save(ready)
    profile.save(SessionState("parked", "private task details", node="BLOCKED",
                              weight_class="SUBSTANTIVE"))
    _bind(profile, "delivery", "parked", SID)
    return profile


def test_parallel_brief_prioritizes_pending_delivery_and_preserves_bindings(parallel, capsys):
    paths = [parallel.path(sid) for sid in ("delivery", "parked", SID)]
    paths.append(engine_session_binding._binding_path("outer"))
    before = [p.read_bytes() for p in paths]
    assert cli.main(["status", "--brief"]) == 0
    data = json.loads(capsys.readouterr().out)["data"]
    tasks = data["parallel_tasks"]
    assert data["session"] == SID and tasks["more"] == 0
    assert [r["session"] for r in tasks["items"]] == ["delivery", "parked"]
    assert "verify-final" in tasks["items"][0]["next"]
    assert "parked" in tasks["items"][1]["next"]
    assert "private" not in json.dumps(tasks)
    assert [p.read_bytes() for p in paths] == before
    assert cli.main(["--state-root", str(parallel.root), "status", "--brief", "--session", SID]) == 0
    assert "parallel_tasks" not in json.loads(capsys.readouterr().out)["data"]


def test_parallel_reminder_on_switch_once_and_with_no_authority(parallel, capsys, monkeypatch):
    _bind(parallel, "delivery")
    prior = parallel.path("delivery").read_bytes()

    def save(args, *, store):
        state = store.load(args.session)
        store.save(state)
        store.save(state)
        return Directive(True, state.node, "inspect", "unchanged")

    monkeypatch.setitem(cli.COMMANDS, "next-stage", save)
    for switched in (True, False):
        assert cli.main(["next-stage", "--session", SID]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["action"] == "inspect" and out["detail"] == "unchanged"
        assert ("parallel_tasks" in out["data"]) is switched
        assert engine_session_binding.resolve("outer") == SID
        assert parallel.path("delivery").read_bytes() == prior


@pytest.mark.parametrize("source", ["compact", "resume"])
def test_resume_and_compaction_keep_other_tasks_separate(parallel, source, monkeypatch, capsys):
    payload = {"hook_event_name": "SessionStart", "session_id": "outer", "source": source}
    h = _load_hook()

    def run(**extra):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload | extra)))
        h.compact_summary()
        return capsys.readouterr().out

    out = json.loads(run().splitlines()[-1])
    assert out["session"] == SID and out["parallel_tasks"]["items"][0]["session"] == "delivery"
    assert ("stage" in out) == (source == "compact")
    assert not run(agent_id="child")
    monkeypatch.setenv("AGENTCTL_PARALLEL_REMINDER", "0")
    assert "parallel_tasks" not in run()
    monkeypatch.delenv("AGENTCTL_PARALLEL_REMINDER")
    monkeypatch.setenv("AGENTCTL_COMPACT_BRIEF", "0")
    assert not run()


def test_parallel_tasks_ignore_foreign_resolved_broken_and_child_states(parallel, monkeypatch):
    from agentctl.brief import parallel_tasks
    closed = parallel.load("delivery")
    closed.resolution.passed = True
    closed.node = "RESOLVED"
    parallel.save(closed)
    other = parallel.load("parked")
    other.host_binds = [{"root_session_id": "someone-else"}]
    parallel.save(other)
    parallel.save(SessionState("child", "task", weight_class="SUBSTANTIVE",
                               parent_link={"parent_session": SID}))
    parallel.path("broken").write_text("{")
    parallel.save(SessionState("chat", "task", weight_class="CHAT"))
    parallel.save(SessionState("unbound", "task", weight_class="SUBSTANTIVE", node="RESOLUTION"))
    _bind(parallel, "missing", "broken", "child", "chat", SID)
    active = parallel.load(SID)
    assert not parallel_tasks(parallel, "outer", active)
    _bind(parallel, "unbound", SID)
    assert parallel_tasks(parallel, "outer", active)["parallel_tasks"]["items"][0]["node"] == "RESOLUTION"
    assert not parallel_tasks(parallel, "other", active)
    assert not parallel_tasks(parallel, "outer", parallel.load("child"))
    monkeypatch.setenv("AGENTCTL_NORM_HANDOFF", "1")
    assert not parallel_tasks(parallel, "outer", active)


def test_many_parallel_tasks_keep_closing_work_visible_after_resolution(parallel):
    from agentctl.brief import compact
    for n in range(7):
        parallel.save(SessionState(f"task-{n}", "task", weight_class="SUBSTANTIVE", node="PLANNING"))
        _bind(parallel, f"task-{n}")
    closed = parallel.load("delivery")
    closed.session_id = "closed"
    closed.resolution.passed = True
    closed.node = "RESOLVED"
    parallel.save(closed)
    _bind(parallel, "closed")
    out = compact({"hook_event_name": "SessionStart", "source": "compact", "session_id": "outer"})
    assert out["node"] == "RESOLVED"
    assert out["parallel_tasks"]["items"][0]["session"] == "delivery"
    assert len(out["parallel_tasks"]["items"]) == 4 and out["parallel_tasks"]["more"] == 6
    assert len(json.dumps(out)) < 1200
