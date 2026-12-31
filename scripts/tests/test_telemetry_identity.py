"""Task identity and contours of the live telemetry record: which engine acts open, continue,
abandon or resolve a task row, which events belong to which row, and how contours and
sessions attach to a row."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agentctl import runtime_host
from agentctl.state import SessionState
from agentctl.store import FileStateStore
from lib import config_root, marker_extract
from lib.telemetry import live, report, store, sync
from telemetry_live_support import (
    agentctl, events, make_resolved, open_epoch, query, record_events_for_fixture, reset, spool_events, start, tasks)


@pytest.fixture(autouse=True)
def _live_env(monkeypatch):
    """A cold bootstrap on a loaded machine can outlast the production 250 ms; a test's
    verdict must not depend on machine load."""
    monkeypatch.setattr(store, "DEADLINE_S", 30.0)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    # The engine binds a host at start; with the session id unset, pin it so the verdict
    # does not depend on whether this machine has a runnable Cursor CLI.
    monkeypatch.setattr(runtime_host, "detect_host", lambda: runtime_host.HOST_CLAUDE)
    monkeypatch.delenv(live.SYNTHETIC_ENV, raising=False)
    monkeypatch.delenv(live.SWITCH_ENV, raising=False)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "state"


def _open_events(session: str) -> list:
    return [e for e in events(session, kind="task") if e["fields"]["action"] == "open"]


def _task_events(session: str, action: str) -> list:
    return [e for e in events(session, kind="task") if e["fields"]["action"] == action]


def _link_child(root, child: str, parent: str) -> None:
    state = SessionState(session_id=child, task_id="seed", recursion_depth=1)
    state.parent_link = {"parent_session": parent, "depth": 1}
    FileStateStore(root).save(state)


def _judge_event(session: str) -> "str | None":
    """A judge event carrying the payload the judge ledger's writer gives it (lib/judge_ledger.py:
    the judge's name and its measures). The export allowlist classifies that payload and no
    other member of the kind, so a test's judge event is written as the product writes it."""
    return live.emit_event(session, "judge", "judge:advisor", {"judge": "advisor"})


def test_reset_under_synthetic_env_opens_synthetic_row(root, monkeypatch):
    start(root, "plain", "task-a")
    monkeypatch.setenv(live.SYNTHETIC_ENV, "1")
    start(root, "synth-start", "task-b")
    reset(root, "plain", "task-c", "--force")
    agentctl(root, "status", "--session", "synth-start")
    monkeypatch.delenv(live.SYNTHETIC_ENV)
    start(root, "later", "task-d")
    agentctl(root, "status", "--session", "plain")

    sync.run()

    by_task = {row["task_id"]: row["synthetic"] for row in tasks()}
    assert by_task == {"task-a": 0, "task-b": 1, "task-c": 1, "task-d": 0}


def test_reset_with_continue_epoch_attaches_to_the_open_row(root):
    start(root, "s1", "task-a")
    epoch = open_epoch("s1")
    assert epoch == next(row["event_id"] for row in spool_events("s1") if row["kind"] == "task")

    reset(root, "s1", "task-a", "--force", "--continue-epoch", epoch)
    agentctl(root, "status", "--session", "s1")
    sync.run()

    assert len(_open_events("s1")) == 1 and _task_events("s1", "abandon") == []
    assert [e["fields"]["epoch"] for e in _task_events("s1", "continue")] == [epoch]
    assert open_epoch("s1") == epoch
    assert [(r["epoch"], r["status"]) for r in tasks()] == [(epoch, "open")]
    last_command = events("s1", kind="command")[-1]
    assert last_command["fields"]["task_epoch"] == epoch


def test_harness_resume_of_same_engine_session_continues_the_epoch(root):
    start(root, "s1", "task-a")
    epoch = open_epoch("s1")

    resumed = start(root, "s1", "task-a", "--if-absent")
    assert resumed["action"] == "continue"
    agentctl(root, "status", "--session", "s1")
    sync.run()

    assert len(_open_events("s1")) == 1 and _task_events("s1", "continue") == []
    assert open_epoch("s1") == epoch
    commands = events("s1", kind="command")
    assert [c["fields"]["command"] for c in commands] == ["start", "start", "status"]
    assert {c["fields"]["task_epoch"] for c in commands[1:]} == {epoch}
    assert len(tasks()) == 1


def test_reset_same_task_without_continuation_opens_new_row_and_abandons_old(root):
    start(root, "s1", "task-a")
    first = open_epoch("s1")

    reset(root, "s1", "task-a", "--force")
    second = open_epoch("s1")
    sync.run()

    assert second != first
    assert [e["fields"]["epoch"] for e in _task_events("s1", "abandon")] == [first]
    status = {row["epoch"]: row["status"] for row in tasks()}
    assert status == {first: "abandoned", second: "open"}
    assert {row["task_id"] for row in tasks()} == {"task-a"}


def test_task_id_reused_after_resolved_opens_new_row(root):
    start(root, "s1", "task-a")
    first = open_epoch("s1")
    make_resolved(root, "s1")
    agentctl(root, "status", "--session", "s1")
    assert live.read_epoch("s1")["resolved"] is True

    reopened = reset(root, "s1", "task-a", "--reopen-reason", "the order stands, more work")
    assert reopened["ok"] is True
    second = open_epoch("s1")
    sync.run()

    assert second != first and live.read_epoch("s1")["resolved"] is False
    assert _task_events("s1", "abandon") == []
    status = {row["epoch"]: row["status"] for row in tasks()}
    assert status == {first: "resolved", second: "open"}


def test_reset_to_another_task_abandons_the_unresolved_row(root):
    start(root, "s1", "task-a")
    first = open_epoch("s1")

    reset(root, "s1", "task-b", "--force")
    sync.run()

    rows = {row["task_id"]: row for row in tasks()}
    assert rows["task-a"]["status"] == "abandoned" and rows["task-a"]["epoch"] == first
    assert rows["task-a"]["ended_at"] is not None
    assert rows["task-b"]["status"] == "open" and rows["task-b"]["epoch"] == open_epoch("s1")


def test_one_task_id_opened_twice_in_one_session_has_two_epochs(root):
    start(root, "s1", "task-a")
    reset(root, "s1", "task-b", "--force")
    reset(root, "s1", "task-a", "--force")
    sync.run()

    rows = [row for row in tasks() if row["task_id"] == "task-a"]
    assert len(rows) == 2 and len({row["epoch"] for row in rows}) == 2
    assert {row["origin"] for row in rows} == {store.origin_id()}
    assert sorted(row["status"] for row in rows) == ["abandoned", "open"]
    assert len(tasks()) == 3


def test_events_of_a_two_row_session_attribute_to_their_own_epochs(root):
    start(root, "s1", "task-a")
    first = open_epoch("s1")
    agentctl(root, "status", "--session", "s1")
    reset(root, "s1", "task-b", "--force")
    second = open_epoch("s1")
    agentctl(root, "status", "--session", "s1")
    live.emit_event("s1", "note", "telemetry:test", {"task_epoch": None})
    sync.run()

    conn = store.open_record()
    try:
        origin = store.origin_id()
        first_set = set(sync.events_of_task(conn, origin, "task-a", first))
        second_set = set(sync.events_of_task(conn, origin, "task-b", second))
        every = {e["event_id"] for e in events("s1")}
        by_epoch = {e["event_id"]: e["fields"].get("task_epoch") for e in events("s1")}
        opening = {e["fields"]["task_id"]: e["event_id"] for e in _open_events("s1")}
        unbound = sync.unbound_session_acts(conn, "s1")
    finally:
        conn.close()
    assert first_set and second_set and not (first_set & second_set)
    # The session's own first record is written before its first opening and is the work of no
    # task; the report counts it as unbound. Every other event takes the task of its row.
    assert every - (first_set | second_set) == {events("s1", kind="session")[0]["event_id"]}
    assert unbound == {events("s1", kind="session")[0]["event_id"]: sync.UNBOUND}
    assert {i for i, epoch in by_epoch.items() if epoch == first} <= first_set
    assert {i for i, epoch in by_epoch.items() if epoch == second} <= second_set
    assert opening["task-b"] in second_set and opening["task-a"] in first_set
    tail = events("s1", kind="note")[0]["event_id"]
    assert tail in second_set


def test_children_under_one_child_slug_stay_on_their_parents_rows(root):
    start(root, "parent-1", "task-a")
    start(root, "parent-2", "task-b")
    _link_child(root, "child-1", "parent-1")
    _link_child(root, "child-2", "parent-2")
    reset(root, "child-1", "child-slug", "--force")
    reset(root, "child-2", "child-slug", "--force")
    sync.run()

    keys = {row["session_id"]: row["task_id"] for row in query(
        "SELECT session_id, task_id FROM sessions WHERE session_id LIKE 'child-%'")}
    assert keys == {"child-1": "task-a", "child-2": "task-b"}
    assert {row["task_id"] for row in tasks()} == {"task-a", "task-b"}
    contours = {row["contour_id"]: (row["parent_session"], row["role"], row["task_id"]) for row in query(
        "SELECT * FROM contours WHERE contour_id LIKE 'child-%'")}
    assert contours == {"child-1": ("parent-1", "linked-child", "task-a"),
                        "child-2": ("parent-2", "linked-child", "task-b")}


def test_child_reset_at_depth_above_zero_never_opens_a_task_row(root):
    start(root, "deep", "task-x", "--recursion-depth", "1")
    reset(root, "deep", "task-y", "--force", "--recursion-depth", "2")
    _link_child(root, "linked", "deep")
    reset(root, "linked", "task-z", "--force")
    sync.run()

    assert events(kind="task") == []
    assert tasks() == [] and open_epoch("deep") is None and open_epoch("linked") is None
    sessions = [e["fields"] for e in events("deep", kind="session")]
    assert [s["depth"] for s in sessions] == [1, 2]
    assert events("linked", kind="session")[0]["fields"]["linked"] is True


def test_root_and_every_contour_kind_attach_to_one_task_row(root, tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    transcript = projects / "proj" / "root-1" / "subagents" / "agent-7.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(config_root, "projects_roots", lambda: [projects])

    start(root, "root-1", "task-a")
    agentctl(root, "classify", "--session", "root-1", "--architectural", "--changed-lines", "900",
             "--wall-clock-min", "90")
    live.emit_event("root-1", "spawn", "spawn", {"role": "spawned-child", "child_session_id": "spawned-9"})
    judge_id = _judge_event("root-1")
    _link_child(root, "linked-1", "root-1")
    reset(root, "linked-1", "child-slug", "--force")
    sync.run()

    task = tasks()[0]
    weight = FileStateStore(root).load("root-1").weight_class
    assert weight and task["weight_class"] == weight
    spawn_id = events("root-1", kind="spawn")[0]["event_id"]
    rows = {row["contour_id"]: row for row in query("SELECT * FROM contours")}
    expected = {"root-1": "root", spawn_id: "spawned-child", judge_id: "judge",
                "root-1/agent-7": "agent-tool", "linked-1": "linked-child"}
    assert {k: rows[k]["role"] for k in expected} == expected
    for contour_id in expected:
        row = rows[contour_id]
        assert (row["task_origin"], row["task_id"], row["task_epoch"]) == (
            task["origin"], task["task_id"], task["epoch"]), contour_id
        assert row["weight_class"] == weight, contour_id
        assert row["role_table_version"] == 1
    assert sync.unattached_contour_count(store.open_record()) == 0


def test_unattachable_contour_is_stored_with_null_task_and_counted(root):
    _judge_event("orphan")
    live.emit_event("orphan", "spawn", "spawn", {"role": "spawned-child", "child_session_id": "kid"})

    outcome = sync.run()

    rows = query("SELECT * FROM contours WHERE parent_session = 'orphan' OR contour_id = 'orphan'")
    assert len(rows) == 3 and all(row["task_id"] is None for row in rows)
    assert {row["role"] for row in rows} == {"root", "judge", "spawned-child"}
    assert outcome["unattached"] == 3
    conn = store.open_record()
    try:
        assert sync.unattached_contour_count(conn) == 3
    finally:
        conn.close()


def test_sync_attaches_live_events_of_session_running_before_pr1_to_its_imported_task_row(root):
    _judge_event("old")
    live.emit_event("old", "spawn", "spawn", {"role": "spawned-child", "child_session_id": "kid"})
    first = sync.run()
    assert first["unattached"] == 3

    origin = store.origin_id()
    epoch = store.imported_row_id("/engine/history.jsonl", 0, "ef" * 32, origin=origin)
    assert store.insert_rows("tasks", [{
        "origin": origin, "task_id": "task-old", "epoch": epoch, "status": "open", "synthetic": 0,
        "opened_at": "2026-11-01T00:00:00+00:00"}])["inserted"] == 1
    assert store.transact(lambda conn: store.attach_session_task(conn, "old", (origin, "task-old", epoch)))["committed"] is True
    _judge_event("old")                        # a judge called again after the session was attached
    live.emit_event("kid", "note", "telemetry:test", {})
    second = sync.run()

    assert second["unattached"] == 0
    kid = query("SELECT task_origin, task_id, task_epoch FROM sessions WHERE session_id = 'kid'")
    assert [(row["task_origin"], row["task_id"], row["task_epoch"]) for row in kid] == [(origin, "task-old", epoch)]
    rows = query("SELECT * FROM contours WHERE parent_session = 'old' OR contour_id = 'old'")
    assert {(row["task_origin"], row["task_id"], row["task_epoch"]) for row in rows} == {
        (origin, "task-old", epoch)}
    conn = store.open_record()
    try:
        attributed = set(sync.events_of_task(conn, origin, "task-old", epoch))
    finally:
        conn.close()
    assert {e["event_id"] for e in events("old")} <= attributed
    assert len(tasks()) == 1 and tasks()[0]["epoch"] == epoch


def _load_spawner():
    path = Path(__file__).resolve().parent.parent / "spawn-specialist.py"
    spec = importlib.util.spec_from_file_location("spawn_specialist", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeProc:
    returncode = 0
    pid = 424242

    def communicate(self, input=None):
        return json.dumps({"result": "COMPLETED: done", "cost_usd": 0.5}), ""


def _run_spawn(monkeypatch, tmp_path, session: str, child: str, cost_log: "Path | None" = None,
               with_skill: bool = True) -> "tuple[int, int]":
    """One fake launch by the spawner and what it came to: the spawner's exit code and how many
    commands it launched. The launch runs in a home of the test's own, from a directory of the
    test's own and with a skill file of its own. The spawner reads where the system's skills live
    once, when it is loaded, from the configuration root of the environment it is loaded in; a
    whole test set is run with a temporary profile for that root, which has no skill, and the
    spawner then ends with exit 2 before it launches anything. `with_skill=False` gives the test's
    home no skill file; the spawner would then take one from the directory it is started in,
    which is why that directory is the test's own too."""
    mod = _load_spawner()
    launched = []
    monkeypatch.setattr(mod.proc_tree, "launch_supervised", lambda cmd, **kw: launched.append(cmd) or _FakeProc())
    monkeypatch.setattr(mod.proc_tree, "install_teardown", lambda p: None)
    monkeypatch.setattr(mod.proc_tree, "kill_tree", lambda p: None)
    monkeypatch.setattr(mod, "_snapshot_transcripts", lambda *a, **k: set())
    monkeypatch.setattr(mod, "_discover_transcript_path", lambda *a, **k: None)
    monkeypatch.setattr(mod, "permissions_digest", lambda *a, **k: "")
    if cost_log is None:
        monkeypatch.setattr(mod, "log_cost_entry", lambda entry: None)
    else:
        monkeypatch.setattr(mod, "COST_LOG", cost_log)
    monkeypatch.setattr(mod, "deregister_child_scope", lambda *a, **k: None)
    monkeypatch.setattr(mod, "resolve_child_session_id", lambda *a, **k: child)
    monkeypatch.setattr(mod.shutil, "which", lambda name: "/usr/bin/claude")
    home = tmp_path / "home"
    skills = home / ".claude" / "skills"
    skill = skills / "developer" / "SKILL.md"
    if with_skill:
        skill.parent.mkdir(parents=True)
        skill.write_text("# developer\n", encoding="utf-8")
    monkeypatch.setattr(mod, "SKILLS_DIR", skills)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    sysprompt = tmp_path / "sysprompt.md"
    sysprompt.write_text("system prompt", encoding="utf-8")
    monkeypatch.setattr(mod, "composed_system_prompt_file", lambda skill: sysprompt)
    monkeypatch.setenv(marker_extract.ENV_KILL_SWITCH, "0")
    plan = tmp_path / "plan.md"
    plan.write_text("a plan", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "spawn-specialist.py", "--kind", "developer", "--plan", str(plan), "--session", session,
        "--done-criterion", "done", "--criterion-type", "measurable", "--model", "haiku",
        "--effort", "medium"])
    monkeypatch.chdir(tmp_path)
    return mod.main(), len(launched)


def test_spawn_event_carries_child_session_id(root, tmp_path, monkeypatch, capsys):
    start(root, "parent-1", "task-a")
    assert _run_spawn(monkeypatch, tmp_path, "parent-1", "child-session-77") == (0, 1)
    capsys.readouterr()
    assert store.insert_rows("events", [{
        "event_id": store.imported_row_id("/ledger/spawn-costs.jsonl", 10, "aa" * 32, origin=store.origin_id()),
        "session_id": "parent-1", "kind": "spawn_cost", "provenance": "imported", "time": "2026-11-06T00:00:00+00:00",
        "child_session_id": "child-session-77", "fields": json.dumps({"cost_usd": 0.5})}])["inserted"] == 1
    assert [r["kind"] for r in query("SELECT kind FROM events WHERE child_session_id = 'child-session-77'")] == [
        "spawn_cost"]

    sync.run()

    spawns = events("parent-1", kind="spawn")
    assert len(spawns) == 1 and spawns[0]["fields"]["child_session_id"] == "child-session-77"
    assert spawns[0]["child_session_id"] == "child-session-77"
    assert spawns[0]["source_key"] == "spawn" and spawns[0]["provenance"] == "live"
    assert spawns[0]["fields"]["task_epoch"] == open_epoch("parent-1")
    assert [r["kind"] for r in query("SELECT kind FROM events WHERE child_session_id = 'child-session-77'")] == ["spawn"]
    contour = query("SELECT parent_session, role FROM contours WHERE contour_id = ?", spawns[0]["event_id"])[0]
    assert tuple(contour) == ("parent-1", "spawned-child")


def test_a_launch_the_spawner_ends_before_it_starts_leaves_no_spawn_event(root, tmp_path, monkeypatch, capsys):
    """The same fake launch with the skill file taken away, as a whole test set run with a temporary
    profile has none: the spawner says that it finds no skill, ends with exit 2 before it launches
    anything and leaves no spawn event to be read as one. So the event the test above reads is one
    of a launch that was made: that test requires the exit code 0 and one launched command, and a
    launch ended before its start gives neither."""
    start(root, "parent-1", "task-a")
    capsys.readouterr()
    assert _run_spawn(monkeypatch, tmp_path, "parent-1", "child-session-77", with_skill=False) == (2, 0)
    assert "unknown specialization (no SKILL.md at" in capsys.readouterr().err
    sync.run()
    assert events("parent-1", kind="spawn") == []


# --- a root's attachment to the task of an epoch another root opened -------------------------
#
# These cases place events in the record directly. Times are written as the record holds them,
# with whatever offset the writer used.

OPENED = "2026-12-20T22:44:40.000000+00:00"
CONTINUED = "2026-12-20T22:44:41.000000+00:00"
LATER = "2026-12-20T22:44:44.123456Z"
# One second and a microsecond before LATER, written from a clock three hours ahead.
EARLIER = "2026-12-21T01:44:43.123457+03:00"


def _filed(session, kind, moment, fields, event_id=None, child=None) -> str:
    """Write one event of a fixture to the record as the replay writes it and return its id. The
    event is placed at the time the fixture gives, whatever offset it is written with."""
    event_id = event_id or f"{kind}-{uuid.uuid4().hex}"
    record_events_for_fixture([{
        "event_id": event_id, "session_id": session, "kind": kind, "source_key": "test", "provenance": "live",
        "time": moment, "child_session_id": child, "fields": json.dumps(fields)}])
    return event_id


def _open(task_id) -> dict:
    return {"action": "open", "task_id": task_id, "synthetic": 0, "task_epoch": None}


def _continued(epoch, task_id) -> dict:
    return {"action": "continue", "task_id": task_id, "epoch": epoch}


def _abandoned(epoch, task_id) -> dict:
    return {"action": "abandon", "task_id": task_id, "epoch": epoch, "task_epoch": epoch}


def _resolved(epoch) -> dict:
    return {"command": "verify-final", "outcome": "ok", "node_after": "RESOLVED", "task_epoch": epoch}


def _row(task_id, epoch) -> tuple:
    """(status, ended_at) of the task row of `epoch`, read by its full key."""
    return tuple(query("SELECT status, ended_at FROM tasks WHERE origin = ? AND task_id = ? AND epoch = ?",
                       store.origin_id(), task_id, epoch)[0])


def _work_of(task_id, epoch) -> set:
    """The ids of the events the record attributes to the task row of `epoch`."""
    conn = store.open_record()
    try:
        return set(sync.events_of_task(conn, store.origin_id(), task_id, epoch))
    finally:
        conn.close()


def _contour_key(contour_id) -> tuple:
    return tuple(query("SELECT task_id, task_epoch FROM contours WHERE contour_id = ?", contour_id)[0])


def test_foreign_root_attaches_to_an_open_epoch_only_by_a_valid_continuation():
    """A root attaches to an epoch another root opened by an explicit continuation recorded while
    the epoch was open. One recorded before the opening attached nothing: until the root records a
    valid continuation, its acts that name the epoch are no work of the task, a child it launches
    then belongs to no task, and its abandonment of the epoch ends nothing. Its acts recorded from
    the valid continuation on are the task's work, and its abandonment then ends the epoch. After
    the end a later continuation attaches the root to nothing, while an act in flight at the end
    keeps the task by the length the record holds for it."""
    epoch = _filed("opener", "task", OPENED, _open("task-a"), event_id="epoch-shared-epoch")
    early = _filed("guest", "task", "2026-12-20T22:44:39.000000+00:00", _continued(epoch, "task-a"),
                   event_id="guest-early-continue")
    abandonment = _filed("guest", "task", CONTINUED, _abandoned(epoch, "task-a"), event_id="guest-early-abandonment")
    command = _filed("guest", "command", CONTINUED, {"command": "status", "outcome": "ok", "task_epoch": epoch},
                     event_id="guest-early-command")
    spawn = _filed("guest", "spawn", CONTINUED, {"task_epoch": epoch}, event_id="guest-early-spawn", child="early-child")
    act = _filed("guest", "command", CONTINUED, {"command": "status", "outcome": "ok"}, event_id="guest-early-act")

    assert sync.materialize(["opener", "guest"])["committed"] is True

    assert _row("task-a", epoch) == ("open", None)
    assert _contour_key(spawn) == (None, None)
    conn = store.open_record()
    try:
        assert {abandonment, command, spawn}.isdisjoint(sync.events_of_task(conn, store.origin_id(), "task-a", epoch))
        assert sync.unbound_acts(conn, epoch, None) == dict.fromkeys((abandonment, command, spawn), sync.UNBOUND)
        assert sync.unbound_session_acts(conn, "guest") == {early: sync.UNBOUND, act: sync.UNBOUND}
    finally:
        conn.close()

    continuation = _filed("guest", "task", LATER, _continued(epoch, "task-a"), event_id="guest-continuation")
    late_command = _filed("guest", "command", LATER, {"command": "status", "outcome": "ok", "task_epoch": epoch},
                          event_id="guest-late-command")
    late_spawn = _filed("guest", "spawn", LATER, {"task_epoch": epoch}, event_id="guest-late-spawn", child="late-child")
    assert sync.materialize(["guest"])["committed"] is True

    assert _contour_key(late_spawn) == ("task-a", epoch)
    conn = store.open_record()
    try:
        assert {continuation, late_command, late_spawn} <= set(sync.events_of_task(conn, store.origin_id(), "task-a", epoch))
        assert sync.unbound_acts(conn, epoch, None) == dict.fromkeys((abandonment, command, spawn), sync.UNBOUND)
        # The continuation recorded before the opening stays an act of no task.
        assert sync.unbound_session_acts(conn, "guest") == {early: sync.UNBOUND, act: sync.UNBOUND}
    finally:
        conn.close()

    _filed("guest", "task", "2026-12-20T22:44:46.000000+00:00", _abandoned(epoch, "task-a"),
           event_id="guest-abandonment")
    assert sync.materialize(["guest"])["committed"] is True
    assert _row("task-a", epoch) == ("abandoned", "2026-12-20T22:44:46.000000+00:00")

    # A continuation recorded after the end attaches the root to nothing again: it and the acts
    # that follow are the work of no task. An act the record dates after the end keeps the task
    # when the length the record holds for it began before the end, and loses it when that
    # length began after the end.
    recorded = "2026-12-20T22:44:47.500000+00:00"
    revival = _filed("guest", "task", recorded, _continued(epoch, "task-a"), event_id="guest-revival")
    in_flight = _filed("guest", "command", recorded, {"command": "status", "outcome": "ok", "task_epoch": epoch,
                                                      "duration_s": 2.5}, event_id="guest-in-flight")
    begun_after_end = _filed("guest", "command", recorded, {"command": "status", "outcome": "ok",
                                                           "task_epoch": epoch, "duration_s": 0.5},
                             event_id="guest-begun-after-end")
    assert sync.materialize(["guest"])["committed"] is True

    assert _row("task-a", epoch) == ("abandoned", "2026-12-20T22:44:46.000000+00:00")
    work = _work_of("task-a", epoch)
    assert in_flight in work and {revival, begun_after_end}.isdisjoint(work)
    conn = store.open_record()
    try:
        assert sync.unbound_acts(conn, epoch, "2026-12-20T22:44:46.000000+00:00") == {
            **dict.fromkeys((abandonment, command, spawn), sync.UNBOUND),
            begun_after_end: sync.STALE_BINDING}
        assert sync.unbound_session_acts(conn, "guest") == {
            early: sync.UNBOUND, act: sync.UNBOUND, revival: sync.STALE_BINDING}
    finally:
        conn.close()

    # A root whose only continuation of the epoch came after the end attached itself to nothing:
    # it names no binding that ever held, so its acts are unbound, not lost to an expired one.
    _filed("latecomer", "task", recorded, _continued(epoch, "task-a"), event_id="latecomer-continuation")
    latecomer_command = _filed("latecomer", "command", recorded, {"command": "status", "outcome": "ok",
                                                                 "task_epoch": epoch},
                               event_id="latecomer-command")
    assert sync.materialize(["latecomer"])["committed"] is True

    assert latecomer_command not in _work_of("task-a", epoch)
    conn = store.open_record()
    try:
        assert sync.unbound_acts(conn, epoch, "2026-12-20T22:44:46.000000+00:00")[latecomer_command] == sync.UNBOUND
        assert sync.unbound_session_acts(conn, "latecomer") == {"latecomer-continuation": sync.UNBOUND}
    finally:
        conn.close()


def test_epoch_ends_at_its_first_valid_terminal_act_whatever_the_reading_order():
    """An epoch ends once, at its first valid terminal act by time, whichever root delivered the
    act and in whichever order the sessions were read; a repeated sync moves nothing. An act
    recorded at the instant of the end is still the task's work, and one recorded a microsecond
    later is the work of no task. A resolution and an abandonment at one instant leave the outcome
    unreadable. A terminal act by a root not attached to the epoch at the time, and one recorded
    before the epoch opened, end nothing."""
    for index, order in enumerate((("opener", "guest"), ("guest", "opener"))):
        # The sessions are filed in the order of their ids: the prefix gives the reading order.
        named = {name: f"{rank}-{name}-{index}" for rank, name in enumerate((*order, "stranger"))}
        opener, guest, stranger = (named[name] for name in ("opener", "guest", "stranger"))
        task_id, epoch = f"task-{index}", f"epoch-{index}"
        _filed(opener, "task", OPENED, _open(task_id), event_id=epoch)
        _filed(opener, "command", "2026-12-20T22:44:39.000000+00:00", _resolved(epoch),
               event_id=f"{opener}-before-opening")
        _filed(guest, "task", CONTINUED, _continued(epoch, task_id))
        _filed(guest, "task", EARLIER, _abandoned(epoch, task_id), event_id=f"{guest}-abandonment")
        _filed(opener, "command", LATER, _resolved(epoch), event_id=f"{opener}-resolution")
        _filed(stranger, "task", CONTINUED, _abandoned(epoch, task_id), event_id=f"{stranger}-abandonment")
        at_end = _filed(opener, "command", EARLIER, {"command": "status", "outcome": "ok", "task_epoch": epoch},
                        event_id=f"{opener}-at-end")
        after_end = _filed(opener, "command", "2026-12-21T01:44:43.123458+03:00",
                           {"command": "status", "outcome": "ok", "task_epoch": epoch}, event_id=f"{opener}-after-end")

        assert sync.materialize([opener, guest, stranger])["committed"] is True

        assert _row(task_id, epoch) == ("abandoned", EARLIER)
        work = _work_of(task_id, epoch)
        assert at_end in work and after_end not in work
        conn = store.open_record()
        try:
            assert sync.unbound_acts(conn, epoch, EARLIER) == {
                f"{opener}-before-opening": sync.UNBOUND, f"{stranger}-abandonment": sync.UNBOUND,
                f"{opener}-resolution": sync.STALE_BINDING, after_end: sync.STALE_BINDING}
        finally:
            conn.close()
        assert sync.materialize([stranger, guest, opener])["committed"] is True
        assert _row(task_id, epoch) == ("abandoned", EARLIER)

    # What reached the record first does not decide the end. An abandonment that comes earlier in
    # time ends the epoch as abandoned even when a later resolution was filed before it.
    opener, guest, task_id, epoch = "late-0-opener", "late-0-guest", "task-late-0", "epoch-late-0"
    _filed(opener, "task", OPENED, _open(task_id), event_id=epoch)
    _filed(guest, "task", CONTINUED, _continued(epoch, task_id))
    _filed(opener, "command", LATER, _resolved(epoch))
    assert sync.materialize([opener, guest])["committed"] is True
    assert _row(task_id, epoch) == ("resolved", LATER)
    _filed(guest, "task", EARLIER, _abandoned(epoch, task_id))
    assert sync.materialize([guest])["committed"] is True
    assert _row(task_id, epoch) == ("abandoned", EARLIER)

    # A resolution that reaches the record after an abandonment leaves the epoch abandoned.
    opener, guest, task_id, epoch = "late-1-opener", "late-1-guest", "task-late-1", "epoch-late-1"
    _filed(opener, "task", OPENED, _open(task_id), event_id=epoch)
    _filed(guest, "task", CONTINUED, _continued(epoch, task_id))
    _filed(guest, "task", EARLIER, _abandoned(epoch, task_id))
    assert sync.materialize([opener, guest])["committed"] is True
    _filed(opener, "command", LATER, _resolved(epoch))
    assert sync.materialize([opener])["committed"] is True
    assert _row(task_id, epoch) == ("abandoned", EARLIER)

    # The record holds no order of a resolution and an abandonment at one and the same instant.
    opener, guest, task_id, epoch = "tied-opener", "tied-guest", "task-tied", "epoch-tied"
    _filed(opener, "task", OPENED, _open(task_id), event_id=epoch)
    _filed(guest, "task", CONTINUED, _continued(epoch, task_id))
    _filed(opener, "command", LATER, _resolved(epoch))
    _filed(guest, "task", "2026-12-21T01:44:44.123456+03:00", _abandoned(epoch, task_id))
    assert sync.materialize([opener, guest])["committed"] is True
    status, ended_at = _row(task_id, epoch)
    assert status == sync.AMBIGUOUS and sync.parse_time(ended_at) == sync.parse_time(LATER)

    # A terminal act filed before the epoch's opening creates no task row and ends nothing.
    opener, task_id, epoch = "unopened-opener", "task-unopened", "epoch-unopened"
    _filed(opener, "task", OPENED, _open(task_id), event_id=epoch)
    _filed(opener, "command", LATER, _resolved(epoch))
    conn = store.open_record()
    try:
        before_opening = [event for event in sync._session_events(conn, opener) if event[0] != epoch]
        assert len(before_opening) == 1
        sync._file_task_rows(conn, store.origin_id(), opener, before_opening)
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE epoch = ?", (epoch,)).fetchone() == (0,)
        conn.rollback()
    finally:
        conn.close()


def test_session_takes_as_its_first_task_the_earliest_epoch_it_attached_to():
    """A session that continued another root's open epoch and later opened a task of its own took
    the continued epoch as its first task: the acts between the two attachments are the work of
    that epoch and those after its own opening the work of the epoch it opened. A continuation
    recorded before the opening of its epoch attaches the session to nothing, so its first task is
    the one it opened itself and the acts before that opening belong to no task."""
    shared = _filed("opener", "task", OPENED, _open("task-a"), event_id="epoch-shared")
    own = {}
    for session, continued in (("mover", CONTINUED), ("late-mover", "2026-12-20T22:44:39.000000+00:00")):
        _filed(session, "task", continued, _continued(shared, "task-a"), event_id=f"{session}-continuation")
        _filed(session, "command", "2026-12-20T22:44:42.000000+00:00", {"command": "status", "outcome": "ok"},
               event_id=f"{session}-between")
        own[session] = _filed(session, "task", LATER, _open(f"task-{session}"), event_id=f"epoch-{session}")
        _filed(session, "command", "2026-12-20T22:44:45.000000+00:00", {"command": "status", "outcome": "ok"},
               event_id=f"{session}-after")

    assert sync.materialize(["opener", "mover", "late-mover"])["committed"] is True

    def session_key(session) -> tuple:
        return tuple(query("SELECT task_id, task_epoch FROM sessions WHERE session_id = ?", session)[0])

    assert session_key("mover") == ("task-a", shared)
    assert session_key("late-mover") == ("task-late-mover", own["late-mover"])
    shared_work = _work_of("task-a", shared)
    assert {"mover-continuation", "mover-between"} <= shared_work
    assert {"mover-after", "late-mover-continuation", "late-mover-between"}.isdisjoint(shared_work)
    assert {"late-mover-after", own["late-mover"]} <= _work_of("task-late-mover", own["late-mover"])
    conn = store.open_record()
    try:
        assert sync.unbound_session_acts(conn, "mover") == {}
        assert sync.unbound_session_acts(conn, "late-mover") == {
            "late-mover-continuation": sync.UNBOUND, "late-mover-between": sync.UNBOUND}
    finally:
        conn.close()


def test_a_root_is_read_with_a_task_it_continued_after_its_own_first_task():
    """A root opened a task of its own, resolved it and later continued an epoch another root
    opened. Its session row keeps the first task it attached to, and the acts it recorded from its
    continuation of the other epoch on are still read as the work of that epoch: the continuation
    itself, the acts until the epoch's end, and an act in flight at the end. Every event of the
    root falls into one of three parts that share no event: the work of the task it opened, the
    work of the epoch it continued, and the acts of no task, each under the reason the record
    holds for it. A repeated sync moves nothing."""
    continued_epoch = _filed("other", "task", OPENED, _open("task-b"), event_id="epoch-continued")
    own = _filed("mover", "task", "2026-12-20T22:44:41.000000+00:00", _open("task-a"), event_id="epoch-opened")
    unstamped = {"command": "status", "outcome": "ok"}
    before = _filed("mover", "command", "2026-12-20T22:44:39.000000+00:00", unstamped, event_id="mover-before")
    in_own = _filed("mover", "command", "2026-12-20T22:44:42.000000+00:00", unstamped, event_id="mover-in-own")
    _filed("mover", "command", "2026-12-20T22:44:43.000000+00:00", _resolved(own), event_id="mover-resolves-own")
    _filed("mover", "command", "2026-12-20T22:44:44.000000+00:00", unstamped, event_id="mover-after-own")
    continuation = _filed("mover", "task", "2026-12-20T22:44:45.000000+00:00", _continued(continued_epoch, "task-b"),
                         event_id="mover-continuation")
    in_continued = _filed("mover", "command", "2026-12-20T22:44:46.000000+00:00", unstamped,
                          event_id="mover-in-continued")
    spawn = _filed("mover", "spawn", "2026-12-20T22:44:46.500000+00:00", {"task_epoch": continued_epoch},
                   event_id="mover-spawn", child="mover-child")
    ended = "2026-12-20T22:44:47.000000+00:00"
    _filed("other", "task", ended, _abandoned(continued_epoch, "task-b"), event_id="other-abandons")
    recorded = "2026-12-20T22:44:48.000000+00:00"
    after = _filed("mover", "command", recorded, unstamped, event_id="mover-after-continued")
    _filed("mover", "command", recorded, {**unstamped, "task_epoch": continued_epoch},
           event_id="mover-stamped-after-end")
    in_flight = _filed("mover", "command", recorded, {**unstamped, "duration_s": 2.5}, event_id="mover-in-flight")

    assert sync.materialize(["mover", "other"])["committed"] is True

    assert _row("task-a", own) == ("resolved", "2026-12-20T22:44:43.000000+00:00")
    assert _row("task-b", continued_epoch) == ("abandoned", ended)
    assert tuple(query("SELECT task_id, task_epoch FROM sessions WHERE session_id = 'mover'")[0]) == ("task-a", own)
    work_own = {own, in_own, "mover-resolves-own"}
    work_continued = {continued_epoch, continuation, in_continued, spawn, in_flight, "other-abandons"}
    work_of_continued = {continuation, in_continued, spawn, in_flight}
    outside = {before: sync.UNBOUND, "mover-after-own": sync.STALE_BINDING, after: sync.STALE_BINDING}
    assert _work_of("task-a", own) == work_own
    assert _work_of("task-b", continued_epoch) == work_continued
    assert _contour_key(spawn) == ("task-b", continued_epoch)
    conn = store.open_record()
    try:
        assert sync.unbound_session_acts(conn, "mover") == outside
        assert sync.unbound_acts(conn, continued_epoch, ended) == {"mover-stamped-after-end": sync.STALE_BINDING}
        recorded_ids = {r[0] for r in conn.execute("SELECT event_id FROM events WHERE session_id = 'mover'")}
        parts = (work_own, work_of_continued, set(outside), {"mover-stamped-after-end"})
        assert recorded_ids == set().union(*parts)
        assert sum(len(part) for part in parts) == len(recorded_ids)
        assert sync.continued_by(conn) == {continued_epoch: {"mover"}}
        assert sync.continued_by(conn, {own}) == {}
        # The task's events read for the task alone and for every task of the record are the same.
        key = (store.origin_id(), "task-b", continued_epoch)
        assert {row[0] for row in report.task_event_rows(conn, key)} == work_continued
        assert {task["task"]: {row[0] for row in rows} for task, rows in report.tasks_with_events(conn)} == {
            (store.origin_id(), "task-a", own): work_own, key: work_continued}
    finally:
        conn.close()

    assert sync.materialize(["mover", "other"])["committed"] is True
    assert _work_of("task-a", own) == work_own
    assert _work_of("task-b", continued_epoch) == work_continued


def test_an_act_written_without_an_offset_binds_and_ends_nothing_in_every_time_zone(monkeypatch):
    """A time the record holds without an offset names no proven moment: read by the clock of the
    machine that runs, the same act lies before an epoch's opening in one time zone and after it in
    another. The record places nothing by such a time, whichever time zone the machine runs in. A
    continuation or a terminal act written without an offset attaches its root to no epoch and ends
    none, and the opener's own resolution written without an offset ends its epoch no more than
    the other root's acts do. The same instants written with an offset, in any of the ways the
    record holds them, are read to one moment, and the acts that carry them bind and count as
    they always did."""
    saved, read_by_local_clock = os.environ.get("TZ"), set()
    try:
        for zone in ("UTC", "Europe/Moscow", "America/New_York"):
            monkeypatch.setenv("TZ", zone)
            time.tzset()
            read_by_local_clock.add(datetime.fromisoformat("2026-12-20T22:44:41").astimezone(timezone.utc))
            tag = zone.rsplit("/", 1)[-1]
            opener, guest, later = f"opener-{tag}", f"guest-{tag}", f"later-{tag}"
            epoch = _filed(opener, "task", OPENED, _open("task-naive"), event_id=f"epoch-{tag}")
            continuation = _filed(guest, "task", "2026-12-20T22:44:41", _continued(epoch, "task-naive"),
                                  event_id=f"{tag}-continuation")
            abandonment = _filed(guest, "task", "2026-12-20T22:44:44", _abandoned(epoch, "task-naive"),
                                event_id=f"{tag}-abandonment")
            stamped = _filed(guest, "command", LATER, {"command": "status", "outcome": "ok", "task_epoch": epoch},
                             event_id=f"{tag}-stamped")
            plain = _filed(guest, "command", LATER, {"command": "status", "outcome": "ok"}, event_id=f"{tag}-plain")
            resolution = _filed(opener, "command", "2026-12-20T22:44:46", _resolved(epoch),
                                event_id=f"{tag}-unreadable-resolution")
            bound = _filed(later, "task", "2026-12-21T01:44:44.000000+03:00", _continued(epoch, "task-naive"),
                           event_id=f"{tag}-readable-continuation")
            act = _filed(later, "command", "2026-12-20T22:44:44.123456Z", {"command": "status", "outcome": "ok"},
                         event_id=f"{tag}-readable-act")

            assert sync.materialize([opener, guest, later])["committed"] is True

            assert _row("task-naive", epoch) == ("open", None)
            assert _work_of("task-naive", epoch) == {epoch, resolution, bound, act}
            conn = store.open_record()
            try:
                assert sync.unbound_acts(conn, epoch, None) == dict.fromkeys((abandonment, stamped), sync.UNBOUND)
                assert sync.unbound_session_acts(conn, guest) == dict.fromkeys((continuation, plain), sync.UNBOUND)
            finally:
                conn.close()
            assert sync.parse_time("2026-12-20T22:44:41") is None
            assert sync.parse_time(LATER) == sync.parse_time("2026-12-21T01:44:44.123456+03:00") == sync.parse_time(
                "2026-12-20T19:44:44.123456-03:00")
    finally:
        monkeypatch.setenv("TZ", saved) if saved is not None else monkeypatch.delenv("TZ", raising=False)
        time.tzset()
    # The premise: by the clock of the machine the same instant lands on three different moments.
    assert len(read_by_local_clock) == 3
