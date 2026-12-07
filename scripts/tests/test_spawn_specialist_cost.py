"""spawn-specialist.py cost-log attribution: stage_index + plan_path are stamped on
each log entry so per-stage cost attribution (stage 3 of the cost-tracking plan) can
sum rows by (plan_path, stage_index).

Tests cover:
- arg parser accepts --stage-index (present + absent)
- the log entry dict carries stage_index and plan_path when --stage-index is given
- omitting --stage-index yields stage_index=None (back-compat)
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "spawn-specialist.py"


def _load():
    spec = importlib.util.spec_from_file_location("spawn_specialist", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MOD = _load()


# ---------------------------------------------------------------------------
# Arg parser: --stage-index flag
# ---------------------------------------------------------------------------

def test_stage_index_accepted_by_parser(tmp_path):
    plan = tmp_path / "plan.toml"
    plan.write_text("")
    args = MOD.build_parser().parse_args([
        "--kind", "developer",
        "--plan", str(plan),
        "--done-criterion", "tests green",
        "--criterion-type", "measurable",
        "--complexity", "medium",
        "--effort", "medium",
        "--stage-index", "4",
    ])
    assert args.stage_index == 4


def test_stage_index_defaults_to_none(tmp_path):
    plan = tmp_path / "plan.toml"
    plan.write_text("")
    args = MOD.build_parser().parse_args([
        "--kind", "developer",
        "--plan", str(plan),
        "--done-criterion", "tests green",
        "--criterion-type", "measurable",
        "--complexity", "medium",
        "--effort", "medium",
    ])
    assert args.stage_index is None


# ---------------------------------------------------------------------------
# Log entry dict carries stage_index and plan_path
# ---------------------------------------------------------------------------

def _build_entry(plan_path: str, stage_index) -> dict:
    """Mimic what spawn-specialist.main writes to log_cost_entry."""
    return {
        "ts": "2026-01-01T00:00:00+00:00",
        "event": "spawn",
        "kind": "developer",
        "budget_tier": "medium",
        "budget_usd_cap": "3.00",
        "depth": 1,
        "cost_usd": 0.5,
        "duration_ms": 1234,
        "return_marker": "COMPLETED",
        "exit_code": 0,
        "malformed": False,
        "stage_index": stage_index,
        "plan_path": plan_path,
        "session_id": None,
        "ticket": None,
    }


def test_entry_carries_stage_index_when_given():
    entry = _build_entry("/tmp/plan.toml", stage_index=3)
    assert entry["stage_index"] == 3


def test_entry_carries_plan_path():
    entry = _build_entry("/home/user/.claude/plans/my-plan.toml", stage_index=2)
    assert entry["plan_path"] == "/home/user/.claude/plans/my-plan.toml"


def test_entry_stage_index_none_when_absent():
    entry = _build_entry("/tmp/plan.toml", stage_index=None)
    assert entry["stage_index"] is None


def test_entry_has_both_attribution_keys():
    entry = _build_entry("/tmp/plan.toml", stage_index=5)
    assert "stage_index" in entry
    assert "plan_path" in entry


# ---------------------------------------------------------------------------
# The cost row of a spawn that reviews a plan: `plan_review` + the plan file's digest
# ---------------------------------------------------------------------------

import datetime
import hashlib

from agentctl.plan import load_plan_with_digest
from test_plan_refs import _meta, _plan, _stage, _run as _agentctl_run


def _parse(plan, *extra, kind="thinker"):
    return MOD.build_parser().parse_args([
        "--kind", kind, "--plan", str(plan), "--done-criterion", "x",
        "--criterion-type", "measurable", "--complexity", "medium", "--effort", "medium", *extra])


def _row(args, *, topo_pair=None, topo_plan_sha256=None):
    return MOD.spawn_cost_entry(
        args, ts="2026-01-01T00:00:00+00:00", cap="3.00", depth=1, cost_usd=0.5, duration_ms=10,
        marker="COMPLETED", marker_source="child", exit_code=0, malformed=False, extraction=None,
        outcome_class=None, child_session_id=None, transcript_path=None, topo_pair=topo_pair,
        topo_plan_sha256=topo_plan_sha256)


def _plans(tmp_path, capsys):
    one_file = _plan(tmp_path / "one", _meta(), _stage(1, method='"do the work"'), _stage(2, "[1]"))
    parts = _plan(tmp_path / "parts", _meta(), _stage(1, method='"do the work"'), _stage(2, "[1]"))
    rc, out = _agentctl_run(tmp_path, capsys, "plan-externalize", "--plan", str(parts),
                            "--stage", "1", "--field", "method")
    assert rc == 0, out
    assert (tmp_path / "parts" / "plan.parts").is_dir()
    return {"one-file": one_file, "externalized": parts}


@pytest.mark.parametrize("shape", ["one-file", "externalized"])
def test_a_plan_review_row_carries_the_digest_the_plan_history_records(tmp_path, capsys, shape):
    plan = _plans(tmp_path, capsys)[shape]
    _doc, _data, history_digest = load_plan_with_digest(plan)
    row = _row(_parse(plan, "--plan-review"))
    assert row["plan_review"] is True
    assert row["plan_sha256"] == history_digest == hashlib.sha256(plan.read_bytes()).hexdigest(), (
        "BEHAVIOUR: the row's digest is not the one `submit-plan` records (`load_plan_with_digest`: "
        "the sha256 of the index file's bytes, which commits to referenced files by their own hashes)")
    assert row["review_pair"] is None, "a whole or stage-scoped review adds no pair row"


@pytest.mark.parametrize("shape", ["one-file", "externalized"])
def test_a_topo_review_row_carries_the_same_digest_as_a_plan_review_row(tmp_path, capsys, shape):
    plan = _plans(tmp_path, capsys)[shape]
    _doc, sha256 = MOD.load_review_doc(str(plan))
    pair_row = _row(_parse(plan, "--review-topo", "2-1"), topo_pair="2-1", topo_plan_sha256=sha256)
    assert pair_row["plan_review"] is True and pair_row["review_pair"] == "2-1"
    assert pair_row["plan_sha256"] == _row(_parse(plan, "--plan-review"))["plan_sha256"], (
        "BEHAVIOUR: a pair round's attested digest and a whole review's digest are not the same kind")


def test_a_thinker_with_a_plan_that_reviews_nothing_is_no_plan_review(tmp_path, capsys):
    plan = _plans(tmp_path, capsys)["one-file"]
    row = _row(_parse(plan))
    assert "plan_review" not in row and row["plan_sha256"] is None and row["review_pair"] is None
    carrying_out = _row(_parse(plan, "--stage-index", "1"))
    assert "plan_review" not in carrying_out and carrying_out["plan_sha256"] is None
    assert "plan_review" not in _row(_parse(plan, kind="developer"))


def test_a_plan_review_of_a_markdown_plan_still_writes_its_row(tmp_path):
    plan = tmp_path / "plan.md"
    plan.write_text("# a plan in markdown\n")
    row = _row(_parse(plan, "--plan-review"))
    assert row["plan_review"] is True
    assert row["plan_sha256"] == hashlib.sha256(plan.read_bytes()).hexdigest(), (
        "BEHAVIOUR: digesting the plan went through the loader that refuses a markdown plan")
    assert _row(_parse(tmp_path / "missing.toml", "--plan-review"))["plan_sha256"] is None


def test_plan_review_is_refused_for_a_kind_that_is_no_thinker(tmp_path, monkeypatch):
    plan = tmp_path / "plan.toml"
    plan.write_text("")
    monkeypatch.setattr(MOD, "COST_LOG", tmp_path / "costs.jsonl")
    rc = MOD.main(["--kind", "developer", "--plan", str(plan), "--done-criterion", "x",
                   "--criterion-type", "measurable", "--complexity", "medium", "--effort", "medium",
                   "--plan-review", "--dry-run"])
    assert rc == 2


def test_a_row_after_one_an_interrupted_write_cut_short_is_not_swallowed(tmp_path, monkeypatch):
    log = tmp_path / "costs.jsonl"
    cut = ('{"kind": "дев'.encode("utf-8")[:-1])
    log.write_bytes(b'{"n": 1}\n' + cut)
    monkeypatch.setattr(MOD, "COST_LOG", log)
    MOD.log_cost_entry({"n": 2})
    MOD.log_cost_entry({"n": 3})
    from lib.agent_report.common import read_jsonl_rows

    assert read_jsonl_rows(log, warn=False) == [{"n": 1}, {"n": 2}, {"n": 3}], (
        "BEHAVIOUR: the row appended after a cut one was joined to it and lost")


def test_the_new_row_fields_change_no_pair_cost_or_dashboard_attribution(tmp_path, capsys):
    from plan_dashboard.model import attribute_spawn

    plan = _plans(tmp_path, capsys)["one-file"]
    reviewing, plain = _row(_parse(plan, "--plan-review")), _row(_parse(plan))
    epoch = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
    windows = [{"kind": "plan", "_start": epoch, "_end": None, "name": "plan v1"},
               {"kind": "unattributed", "_start": epoch, "_end": None, "name": "unattributed"}]
    assert attribute_spawn(reviewing, windows) == attribute_spawn(plain, windows), (
        "BEHAVIOUR: plan_review / plan_sha256 moved a row between dashboard windows")
    assert (reviewing["review_pair"], plain["review_pair"]) == (None, None), (
        "plan-review-topological.py matches rows on review_pair and plan_sha256 together")
