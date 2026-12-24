"""Wiring of the solved_by_007 marker into cmd_resolve, plus the tracker_key join
field on the quality ledger row.

Covers: classify storing a fully-qualified github ref into state.tracker_key
(the issue-key-shaped branch is already covered by test_tracker_plugin.py);
resolve threading that key into both the quality row and solved_marker.stamp,
fail-open when stamp raises, and the no-key case stamping nothing.
"""
from __future__ import annotations

import json
from argparse import Namespace

import pytest

from agentctl import cli, log_paths, solved_marker
from agentctl.state import Node
from conftest import STAGE_OBSERVATIONS


def ns(**kw):
    return Namespace(**kw)


def _read_quality_rows(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _classify(store, sid, *, tracker_key=None):
    cli.cmd_start(ns(session=sid, task="demo", goal="g", done_criterion="dc",
                     criterion_type="measurable", recursion_depth=0), store=store)
    return cli.cmd_classify(ns(
        session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60,
        tracker_key=tracker_key, architectural=False, external_effect=False,
        new_dependency=False, public_api_change=False,
    ), store=store)


def _drive_to_resolved(store, sid, plan, *, tracker_key=None, skip_via=None,
                       leave_tracker_pending=False, fallback_key=None):
    """Start -> classify -> ... -> resolve, returning the resolve Directive."""
    _classify(store, sid, tracker_key=tracker_key)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)
    cli.cmd_approve(ns(session=sid, by="user"), store=store)
    cli.cmd_partition(ns(session=sid, m1=False, m2=False, m3=False, m4=False,
                         m3_severe=False, m4_severe=False), store=store)
    for observation in STAGE_OBSERVATIONS[:2]:
        cli.cmd_next_stage(ns(session=sid), store=store)
        cli.cmd_record_result(ns(session=sid, status="passed", actual="ok",
                                 control="reviewed: ok", observation=observation), store=store)
    cli.cmd_verify_final(ns(session=sid), store=store)
    cli.cmd_plugin_record(ns(session=sid, plugin="experience", phase="searched",
                             note=""), store=store)
    cli.cmd_plugin_record(ns(session=sid, plugin="experience", phase="skipped",
                             note="test fixture, nothing to record"), store=store)
    if tracker_key is not None and not leave_tracker_pending:
        # classify auto-activates the tracker plugin whenever tracker_key is set,
        # which gates resolve until plan/result/status are published — discharge it
        # with the honest skip form (no real tracker to post to in this fixture).
        for phase in ("plan", "result", "status"):
            cli.cmd_plugin_record(ns(session=sid, plugin="tracker", phase=phase,
                                     skipped=True, note="test fixture, nothing to publish"),
                                   store=store)
        # both plan_two_stage.toml stages declare output_artifacts, so the
        # per-stage journal gate also owes a progress:<n> entry for each —
        # discharge those with the same honest skip form.
        for stage_index in (1, 2):
            cli.cmd_plugin_record(ns(session=sid, plugin="tracker", phase="progress",
                                     stage=stage_index, skipped=True,
                                     note="test fixture, nothing to publish"),
                                   store=store)
    if fallback_key:
        state = store.load(sid)
        state.task_id = fallback_key
        store.save(state)
    if skip_via:
        confirmer = "--confirmed-by" if skip_via == "close" else "--by"
        args = cli.build_parser(allow_abbrev=False).parse_args(
            [skip_via, "--session", sid, confirmer, "user", "--quality", "5", "--skip-solved-marker"])
        return cli.COMMANDS[skip_via](args, store=store)
    return cli.cmd_resolve(ns(session=sid, by="user", quality=5, quality_by="user-confirmed",
                              quality_note=None), store=store)


# --- an explicit opt-out is independent of the tracker publishing phases ------

@pytest.mark.parametrize("via", ["resolve", "close"])
@pytest.mark.parametrize("key", ["PROJ-1", "org/repo#7"])
def test_skip_external_marker_keeps_local_record(via, key, store, monkeypatch, venued_fixtures_dir):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda *args, **kw: calls.append(args))
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")
    d = _drive_to_resolved(store, "local-result", plan, tracker_key=key, skip_via=via)
    assert d.ok, d
    assert store.load("local-result").node == Node.RESOLVED.value
    assert not calls
    assert d.data["solved_marker"] == {"key": key, "channel": None, "stamped": False,
                                      "skipped_reason": "--skip-solved-marker"}
    assert _read_quality_rows(log_paths.TASK_QUALITY_LOG)[-1]["tracker_key"] == key


@pytest.mark.parametrize("via", ["resolve", "close"])
def test_marker_opt_out_keeps_tracker_gate(via, store, monkeypatch, venued_fixtures_dir):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda *args, **kw: calls.append(args))
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")
    before = _read_quality_rows(log_paths.TASK_QUALITY_LOG)
    d = _drive_to_resolved(store, "pending", plan, tracker_key="PROJ-1",
                           skip_via=via, leave_tracker_pending=True)
    assert not d.ok, d
    assert any("tracker" in b for b in d.data["blockers"]), d
    assert store.load("pending").node == Node.RESOLUTION.value
    assert not calls
    assert _read_quality_rows(log_paths.TASK_QUALITY_LOG) == before


def test_marker_opt_out_applies_to_task_id_fallback(store, monkeypatch, venued_fixtures_dir):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda *args, **kw: calls.append(args))
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")
    d = _drive_to_resolved(store, "old-state", plan, fallback_key="PROJ-2", skip_via="resolve")
    assert d.ok and not calls
    assert d.data["solved_marker"]["key"] == "PROJ-2"
    assert d.data["solved_marker"]["skipped_reason"] == "--skip-solved-marker"


# --- classify: a github ref is stored into state.tracker_key ------------------

def test_classify_stores_github_ref_into_tracker_key(store):
    _classify(store, "gh-1", tracker_key="org/repo#7")
    state = store.load("gh-1")
    assert state.tracker_key == "org/repo#7"


def test_classify_ignores_bare_number(store):
    _classify(store, "gh-2", tracker_key="7")
    state = store.load("gh-2")
    assert state.tracker_key is None


# --- resolve: tracker_key threads into the quality row + the stamp ------------

def test_resolve_with_an_issue_key_writes_row_and_invokes_stamp(store, monkeypatch, venued_fixtures_dir, tmp_path):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda key, **kw: calls.append(key) or
                         {"channel": "orgchan", "key": key, "stamped": True})
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-issue-key", plan, tracker_key="PROJ-1")

    assert d.ok is True
    assert d.marker == "COMPLETED"
    assert calls == ["PROJ-1"]
    assert d.data["solved_marker"]["stamped"] is True
    assert d.data["quality"]["tracker_key"] == "PROJ-1"
    rows = _read_quality_rows(log_paths.TASK_QUALITY_LOG)
    assert rows[-1]["tracker_key"] == "PROJ-1"


def test_resolve_with_github_ref_invokes_stamp_with_that_ref(store, monkeypatch, venued_fixtures_dir):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda key, **kw: calls.append(key) or
                         {"channel": "github", "key": key, "stamped": True})
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-github", plan, tracker_key="org/repo#7")

    assert d.ok is True
    assert calls == ["org/repo#7"]
    assert d.data["solved_marker"]["channel"] == "github"
    assert d.data["quality"]["tracker_key"] == "org/repo#7"


def test_resolve_stamp_raising_still_completes_and_still_wrote_row(store, monkeypatch, venued_fixtures_dir):
    def _raise(key, **kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(solved_marker, "stamp", _raise)
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-raise", plan, tracker_key="PROJ-2")

    assert d.ok is True
    assert d.node == Node.RESOLVED.value
    assert d.marker == "COMPLETED"
    assert d.data["solved_marker"]["stamped"] is False
    rows = _read_quality_rows(log_paths.TASK_QUALITY_LOG)
    assert rows[-1]["tracker_key"] == "PROJ-2"
    assert rows[-1]["quality"] == 5


def test_resolve_without_tracker_key_writes_null_and_stamps_nothing(store, monkeypatch, venued_fixtures_dir):
    calls = []
    monkeypatch.setattr(solved_marker, "stamp", lambda key, **kw: calls.append(key) or
                         {"channel": None, "key": key, "stamped": False,
                          "skipped_reason": "no key or unclassifiable key"})
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-none", plan, tracker_key=None)

    assert d.ok is True
    assert calls == [None]
    assert d.data["solved_marker"]["stamped"] is False
    assert d.data["quality"]["tracker_key"] is None
    rows = _read_quality_rows(log_paths.TASK_QUALITY_LOG)
    assert rows[-1]["tracker_key"] is None


# --- resolve: workspace cleanup runs after the stamp and never blocks ---------

def test_resolve_workspace_cleanup_runs_after_solved_marker_and_reports(store, monkeypatch, venued_fixtures_dir):
    from agentctl import workspace_cleanup
    order = []
    report = {"enabled": True, "dry_run": False,
              "removed": [{"path": "/w", "kind": "git-worktree", "reason": "clean and landed"}],
              "would_remove": [], "kept": []}
    monkeypatch.setattr(solved_marker, "stamp", lambda key, **kw: order.append("stamp") or
                         {"channel": None, "key": key, "stamped": False})
    monkeypatch.setattr(workspace_cleanup, "run", lambda *a, **kw: order.append("cleanup") or report)
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-ws-cleanup", plan)

    assert d.ok is True
    assert order == ["stamp", "cleanup"]
    assert d.data["workspace_cleanup"] == report


def test_resolve_workspace_cleanup_raising_still_completes(store, monkeypatch, venued_fixtures_dir):
    from agentctl import workspace_cleanup

    def _raise(*a, **kw):
        raise RuntimeError("cleanup exploded")
    monkeypatch.setattr(workspace_cleanup, "run", _raise)
    plan = str(venued_fixtures_dir / "plan_two_stage.toml")

    d = _drive_to_resolved(store, "res-ws-cleanup-raise", plan)

    assert d.ok is True
    assert d.node == Node.RESOLVED.value
    assert d.marker == "COMPLETED"
    assert d.data["workspace_cleanup"]["error"] == "cleanup exploded"
    assert d.data["workspace_cleanup"]["removed"] == []
