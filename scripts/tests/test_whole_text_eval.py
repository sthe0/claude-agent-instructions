"""The whole-text judge's own evaluation: `whole-collect`, `whole-build`, `whole-run`, `whole-items`,
`whole-reading` and `check --kind whole-orders|whole-stage-descriptions` in method-statement-eval.py.

Every plan/order/stage fixture here is invented and written as a raw TOML string; the judge is a stub
runner queuing replies by call count.
"""
from __future__ import annotations

import importlib.util
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_order_phase import home, ostore  # noqa: F401  (fixtures)

SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.fixture
def ev(monkeypatch):
    spec = importlib.util.spec_from_file_location("method_statement_eval", SCRIPTS / "method-statement-eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def no_judge():
        raise AssertionError("a judge was asked for without a stub")

    monkeypatch.setattr(module.method_statement, "default_runner", no_judge)
    return module


def _git(repo: Path, *argv) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@example.invalid", *argv],
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture
def commits(ev, tmp_path_factory, monkeypatch) -> SimpleNamespace:
    """A repository of its own for the evaluator, at `last`: `first` has the same frozen files, `other`
    has another rule."""
    repo = tmp_path_factory.mktemp("repo")
    _git(repo, "init", "-q")
    for name in ev.FROZEN_FILES:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
    made = {}
    for commit, rule in (("other", "another rule"), ("first", "the rule"), ("last", "the rule")):
        for name in ev.FROZEN_FILES:
            (repo / name).write_text(rule, encoding="utf-8")
        (repo / "note").write_text(commit, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", commit)
        made[commit] = _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(ev, "REPO_ROOT", repo)
    return SimpleNamespace(repo=repo, **made)


class Sink:
    def __init__(self):
        self.lines: list[str] = []

    def write(self, text):
        self.lines.append(text)

    def flush(self):
        pass

    @property
    def text(self) -> str:
        return "".join(self.lines)


def _main(ev, argv, runner=None) -> tuple[int, str]:
    sink = Sink()
    code = ev.main([str(a) for a in argv], runner=runner, out=sink)
    return code, sink.text


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").split("\n") if line.strip()]


OLD_FORM_PLAN = """\
[meta]
task_id = "{task_id}"
goal = "{goal}"
done_criterion = "{done_criterion}"
"""

OLD_FORM_PLAN_WITH_ORDER = """\
[meta]
task_id = "{task_id}"
goal = "{goal}"
done_criterion = "{done_criterion}"

[meta.order]
customer_id = "c1"
customer = "a customer"

[[meta.order.requirements]]
id = "R1"
text = "{req_text}"
derivation = "{req_derivation}"

[[meta.order.constraints]]
id = "C1"
text = "{constraint_text}"
"""

NEW_FORM_PLAN = """\
[meta]
task_id = "{task_id}"
goal = ""
done_criterion = ""

[meta.order]
customer_id = "c1"
customer = "a customer"

[meta.order.customer_side]
step = "{step}"
missing = "{missing}"
product = "{product}"
criterion_type = "measurable"

[[meta.order.binding_conditions]]
id = "B1"
text = "{binding_text}"

[meta.order.binding_conditions.objection]
text = "{objection_text}"
raised_by = "agent"
"""


def _write(path: Path, text: str, mtime: float | None = None) -> Path:
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        import os
        os.utime(path, (mtime, mtime))
    return path


def test_whole_collect_one_text_per_task_latest_file(ev, tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    _write(archive / "a-r1.toml", OLD_FORM_PLAN.format(task_id="T-1", goal="early goal", done_criterion="early"),
           mtime=100)
    _write(archive / "a-r2.toml", OLD_FORM_PLAN.format(task_id="T-1", goal="late goal", done_criterion="late"),
           mtime=200)
    out, digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    rows = _lines(out)
    assert len(rows) == 1
    assert rows[0]["task"] == "T-1"
    assert rows[0]["fields"]["goal"] == "late goal"


REFERENCED_GOAL_PLAN = """\
[meta]
task_id = "{task_id}"
goal = {{ ref = "{ref}", sha256 = "{sha256}" }}
done_criterion = "done"
"""


def test_whole_collect_reads_a_field_held_in_a_referenced_file(ev, tmp_path):
    import hashlib
    archive = tmp_path / "archive"
    (archive / "fields").mkdir(parents=True)
    held = "a goal kept in its own file"
    (archive / "fields" / "goal.md").write_bytes(held.encode("utf-8"))
    good = hashlib.sha256(held.encode("utf-8")).hexdigest()
    _write(archive / "a-r1.toml", REFERENCED_GOAL_PLAN.format(task_id="T-1", ref="fields/goal.md", sha256=good),
           mtime=100)
    # The later version of T-2 names bytes its file no longer holds: it is skipped, the earlier one read.
    _write(archive / "b-r1.toml", OLD_FORM_PLAN.format(task_id="T-2", goal="inline goal", done_criterion="d"),
           mtime=100)
    _write(archive / "b-r2.toml", REFERENCED_GOAL_PLAN.format(task_id="T-2", ref="fields/goal.md", sha256="0" * 64),
           mtime=200)
    out, digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    goals = {row["task"]: row["fields"]["goal"] for row in _lines(out)}
    assert goals == {"T-1": held, "T-2": "inline goal"}


def test_whole_collect_leaves_out_excluded_tasks_and_long_texts(ev, tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "WHOLE_MAX_CANDIDATE_CHARS", 20)
    archive = tmp_path / "archive"
    archive.mkdir()
    _write(archive / "a.toml", OLD_FORM_PLAN.format(task_id="T-1", goal="short", done_criterion="x"))
    _write(archive / "b.toml", OLD_FORM_PLAN.format(task_id="T-2", goal="a very much longer goal text indeed",
                                                     done_criterion="also long done criterion text"))
    _write(archive / "c.toml", OLD_FORM_PLAN.format(task_id="T-3", goal="short", done_criterion="y"))
    exclude = tmp_path / "exclude.txt"
    exclude.write_text("T-3\n", encoding="utf-8")
    out, digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--exclude-tasks", exclude,
                            "--out", out, "--digest-file", digest])
    assert code == 0, text
    rows = _lines(out)
    assert {r["task"] for r in rows} == {"T-1"}


def test_whole_collect_reads_earlier_plan_forms_by_field_name(ev, tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    _write(archive / "a.toml", OLD_FORM_PLAN_WITH_ORDER.format(
        task_id="T-1", goal="the goal", done_criterion="the criterion",
        req_text="the requirement", req_derivation="because", constraint_text="stay compatible"))
    out, digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    rows = _lines(out)
    assert len(rows) == 1
    fields = rows[0]["fields"]
    assert fields["goal"] == "the goal"
    assert fields["done_criterion"] == "the criterion"
    assert fields["requirement_1"] == "the requirement\nbecause"
    assert rows[0]["conditions"] == "stay compatible"


def test_whole_collect_new_form_order_equals_engine_text(ev, tmp_path):
    from agentctl import method_statement as M
    from agentctl import plan as plan_mod

    archive = tmp_path / "archive"
    archive.mkdir()
    _write(archive / "a.toml", NEW_FORM_PLAN.format(
        task_id="T-1", step="the step", missing="what is missing", product="the product",
        binding_text="a binding condition", objection_text="an objection"))
    out, digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    rows = _lines(out)
    assert len(rows) == 1

    raw = ev.tomllib.loads((archive / "a.toml").read_text(encoding="utf-8"))
    order = plan_mod._parse_order(raw["meta"]["order"])
    expected = {s.label: s.text for s in M.customer_side_whole_statements(order, ())}
    assert rows[0]["fields"] == expected
    assert rows[0]["conditions"] == M.order_conditions_text(order, ())


def _write_lines(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _order_line_rows() -> list[dict]:
    return [
        {"id": "o1", "source": "s1", "text": "the goal", "label": "neither", "reason": "", "side": "customer",
         "field": "goal"},
        {"id": "o2", "source": "s1", "text": "the criterion", "label": "neither", "reason": "", "side": "customer",
         "field": "done_criterion"},
        {"id": "o3", "source": "s1", "text": "executor only", "label": "neither", "reason": "", "side": "executor",
         "field": "requirement_1"},
        {"id": "o4", "source": "s2", "text": "other goal", "label": "neither", "reason": "", "side": "customer",
         "field": "goal"},
    ]


def _stage_line_rows() -> list[dict]:
    return [
        {"id": "b1", "source": "s1", "text": "title two", "label": "neither", "reason": "",
         "side": "stage_description", "field": "stage 2 title"},
        {"id": "b2", "source": "s1", "text": "result two", "label": "neither", "reason": "",
         "side": "stage_description", "field": "stage 2 result"},
        {"id": "b3", "source": "s1", "text": "procedure two", "label": "method", "reason": "",
         "side": "stage_description", "field": "stage 2 means"},
        {"id": "b4", "source": "s1", "text": "title three", "label": "neither", "reason": "",
         "side": "stage_description", "field": "stage 3 title"},
    ]


def test_whole_build_from_set_joins_by_site_key(ev, tmp_path):
    set_path = _write_lines(tmp_path / "orders.jsonl", _order_line_rows())
    out, digest = tmp_path / "cands.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--from-set", set_path, "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    built_by_source = {r["source"]: r for r in _lines(out)}
    assert set(built_by_source) == {"s1", "s2"}
    assert built_by_source["s1"]["fields"] == {"goal": "the goal", "done_criterion": "the criterion"}
    assert built_by_source["s2"]["fields"] == {"goal": "other goal"}

    set_path2 = _write_lines(tmp_path / "stage.jsonl", _stage_line_rows())
    out2, digest2 = tmp_path / "cands2.jsonl", tmp_path / "sets2.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "stage-descriptions", "--from-set", set_path2, "--out", out2,
                            "--digest-file", digest2])
    assert code == 0, text
    built_by_task = {r["task"]: r for r in _lines(out2)}
    assert set(built_by_task) == {"s1 stage 2", "s1 stage 3"}
    assert built_by_task["s1 stage 2"]["fields"] == {"stage 2 title": "title two", "stage 2 result": "result two"}
    assert built_by_task["s1 stage 3"]["fields"] == {"stage 3 title": "title three"}


def test_whole_build_from_set_keeps_every_statement_of_a_field_and_the_free_briefs(ev, tmp_path):
    order_rows = [
        {"id": "o1", "source": "s1", "text": "First sentence.", "label": "neither", "reason": "",
         "side": "customer", "field": "goal"},
        {"id": "o2", "source": "s1", "text": "The criterion.", "label": "neither", "reason": "",
         "side": "customer", "field": "done_criterion"},
        {"id": "o3", "source": "s1", "text": "Second sentence.", "label": "method", "reason": "",
         "side": "customer", "field": "goal"},
    ]
    out, digest = tmp_path / "cands.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--from-set",
                            _write_lines(tmp_path / "orders.jsonl", order_rows), "--out", out,
                            "--digest-file", digest])
    assert code == 0, text
    (built,) = _lines(out)
    assert built["fields"] == {"goal": "First sentence. Second sentence.", "done_criterion": "The criterion."}
    assert built["field_order"] == ["goal", "done_criterion"]

    stage_rows = [
        {"id": "b1", "source": "s1", "text": "Result one.", "label": "neither", "reason": "", "side": "parent",
         "field": "stage 1 result", "kind": "plan"},
        {"id": "b2", "source": "s1", "text": "Result two.", "label": "how-built", "reason": "", "side": "parent",
         "field": "stage 1 result", "kind": "plan"},
        {"id": "b3", "source": "s2.brief", "text": "Brief one.", "label": "neither", "reason": "",
         "side": "parent", "field": "brief", "kind": "brief"},
        {"id": "b4", "source": "s2.brief", "text": "Brief two.", "label": "method", "reason": "",
         "side": "parent", "field": "brief", "kind": "brief"},
        {"id": "b5", "source": "s3", "text": "No stage, no brief.", "label": "neither", "reason": "",
         "side": "parent", "field": "note", "kind": "plan"},
    ]
    out2, digest2 = tmp_path / "cands2.jsonl", tmp_path / "sets2.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "stage-descriptions", "--from-set",
                            _write_lines(tmp_path / "stage.jsonl", stage_rows), "--out", out2,
                            "--digest-file", digest2])
    assert code == 0, text
    built_by_task = {r["task"]: r for r in _lines(out2)}
    assert set(built_by_task) == {"s1 stage 1", "s2.brief"}
    assert built_by_task["s1 stage 1"]["fields"] == {"stage 1 result": "Result one. Result two."}
    assert built_by_task["s2.brief"]["fields"] == {"brief": "Brief one. Brief two."}


def _candidates_file(tmp_path: Path, n: int, name: str = "candidates.jsonl") -> Path:
    rows = []
    for i in range(n):
        task = f"T{i}"
        fields = {"goal": f"goal {i}", "done_criterion": f"criterion {i}", "requirement_1": f"req {i}"}
        rows.append({"id": task, "task": task, "source": task, "fields": fields, "conditions": ""})
    return _write_lines(tmp_path / name, rows)


def _pool_file(tmp_path: Path, name: str, label: str, texts: list[str]) -> Path:
    rows = [{"id": f"{name}-{i}", "source": "p", "text": t, "label": label, "reason": "", "side": "customer",
             "field": "goal"} for i, t in enumerate(texts)]
    return _write_lines(tmp_path / name, rows)


def test_whole_build_is_deterministic_and_verifies(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 6)
    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["inserted method text"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["inserted how-built text"])
    out, digest = tmp_path / "set.jsonl", tmp_path / "sets.sha256"
    base_argv = ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "2", "--planted", "2",
                 "--pool", pool_method, "--pool", pool_how, "--seed", "7"]
    code, text = _main(ev, [*base_argv, "--out", out, "--digest-file", digest])
    assert code == 0, text

    code, text = _main(ev, [*base_argv, "--verify", out])
    assert code == 0, text

    mismatch_argv = ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "2", "--planted", "2",
                      "--pool", pool_method, "--pool", pool_how, "--seed", "8", "--verify", out]
    code, text = _main(ev, mismatch_argv)
    assert code == 1, text


def test_whole_build_planted_replaces_result_fields_only(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 6)
    original = {r["id"]: r for r in _lines(candidates)}
    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["inserted method text"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["inserted how-built text"])
    out, digest = tmp_path / "set.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "2",
                            "--planted", "2", "--pool", pool_method, "--pool", pool_how, "--seed", "3",
                            "--out", out, "--digest-file", digest])
    assert code == 0, text
    built = _lines(out)
    planted = [r for r in built if r["kind"] != "real"]
    assert len(planted) == 2
    assert {r["kind"] for r in planted} == set(ev.WHOLE_PLANT_LABELS)
    for row in planted:
        orig = original[row["id"]]
        assert set(row["fields"]) == set(orig["fields"])
        changed = [k for k in row["fields"] if row["fields"][k] != orig["fields"][k]]
        assert changed, row
        assert len(changed) == 1
        assert row["conditions"] == orig["conditions"]


def test_whole_build_refusals(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 3)
    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["x"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["y"])
    out, digest = tmp_path / "set.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "2",
                            "--planted", "2", "--pool", pool_method, "--pool", pool_how, "--seed", "1",
                            "--out", out, "--digest-file", digest])
    assert code == 1, text

    out2 = tmp_path / "set2.jsonl"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "1",
                            "--planted", "1", "--pool", pool_method, "--pool", pool_how, "--seed", "1",
                            "--out", out2, "--digest-file", digest])
    assert code == 0, text
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "1",
                            "--planted", "1", "--pool", pool_method, "--pool", pool_how, "--seed", "2",
                            "--out", out2, "--digest-file", digest])
    assert code == 1, text


class QueueRunner:
    """A stand-in for the host-model runner behind `judge_text`: answers each call with the next queued
    reply (a verdict dict), or the sentinel "fail" for a non-zero exit (-> could_not_read)."""

    def __init__(self, replies: list):
        self.replies = list(replies)
        self.calls = 0
        self.prompts: list[str] = []

    def __call__(self, argv, timeout=None, stdin=None):
        self.calls += 1
        self.prompts.append(stdin)
        reply = self.replies.pop(0)
        if reply == "fail":
            return SimpleNamespace(returncode=1, stdout="", stderr="unavailable", timed_out=False)
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="", timed_out=False)


def _named(remarks=None, *, verdict="result_named", free=True, quotes=()) -> dict:
    """A whole-text reply, with the second answer an order's customer side is asked for."""
    return {"verdict": verdict, "reason": "named", "remarks": remarks or [],
            "customer_side": {"free": free, "quotes": list(quotes)}}


def test_whole_run_records_readings_commit_and_set(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 2)
    runner = QueueRunner([_named(), _named()])
    out = tmp_path / "results.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", candidates, "--runs", "1",
                            "--max-calls", "10", "--out", out, "--commit", "abc1234"], runner=runner)
    assert code == 0, text
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["kind"] == "orders"
    assert result["commit"] == "abc1234"
    assert result["set_name"] == candidates.name
    assert result["set_sha256"] == ev.sha256_file(candidates)
    assert len(result["readings"]) == 2
    assert result["calls_used"] == 2
    assert all(r["stops"] == [False] for r in result["readings"])


def test_whole_run_refuses_over_max_calls(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 3)
    runner = QueueRunner([_named()] * 6)
    out = tmp_path / "results.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", candidates, "--runs", "2",
                            "--max-calls", "5", "--out", out, "--commit", "abc1234"], runner=runner)
    assert code == 1, text
    assert not out.exists()
    assert runner.calls == 0


def test_whole_run_asks_again_once_for_unread(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 1)
    runner = QueueRunner(["fail", _named()])
    out = tmp_path / "results.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", candidates, "--runs", "1",
                            "--max-calls", "5", "--out", out, "--commit", "abc1234"], runner=runner)
    assert code == 0, text
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["calls_used"] == 2
    assert runner.calls == 2
    reading = result["readings"][0]
    assert reading["unread"] == [False]
    assert reading["stops"] == [False]


def test_whole_run_repeats_count_against_max_calls(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 2)
    runner = QueueRunner(["fail", "fail"])
    out = tmp_path / "results.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", candidates, "--runs", "1",
                            "--max-calls", "2", "--out", out, "--commit", "abc1234"], runner=runner)
    assert code == 0, text
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["calls_used"] == 2
    assert runner.calls == 2
    first, second = result["readings"]
    assert first["unread"] == [True]
    assert first["stops"] == [True]
    assert second["unread"] == [True]
    assert second["stops"] == [True]
    # The second item was never asked: the result says so, and a check of it is refused.
    assert result["unasked"] == 1
    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", out, "--min-found", "0",
                            "--max-flagged", "1", "--min-real", "1", "--min-planted", "0"])
    assert code == 1, text
    assert "never asked" in text


def test_check_whole_shows_unread_trials_beside_the_shares(ev, tmp_path):
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(_whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "P0", "kind": "planted-method", "stops": [True, True], "unread": [False, True]},
    ])), encoding="utf-8")
    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                            "--max-flagged", "0.5", "--min-real", "1", "--min-planted", "1"])
    assert code == 0, text
    assert "unread real: 0 of 2 trials" in text
    assert "unread planted: 1 of 2 trials" in text


def test_whole_items_holds_every_stopped_real_text(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 4)
    rows = _lines(candidates)
    results = _whole_result("orders", [
        {"id": rows[0]["id"], "stops": [True, True]},
        {"id": rows[1]["id"], "stops": [False, True]},
        {"id": rows[2]["id"], "stops": [False, False]},
        {"id": rows[3]["id"], "stops": [False, False]},
    ], set_sha=ev.sha256_file(candidates))
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(results), encoding="utf-8")
    out = tmp_path / "items.jsonl"
    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", results_path,
                            "--passed", "1", "--planted", "0", "--seed", "5", "--out", out])
    assert code == 0, text
    items = _lines(out)
    ids = {item["id"] for item in items}
    assert {rows[0]["id"], rows[1]["id"]} <= ids
    assert len(items) == 3  # 2 stopped + 1 never-stopped drawn
    stopped_flags = {item["id"]: item["stopped"] for item in items}
    assert stopped_flags[rows[0]["id"]] is True
    assert stopped_flags[rows[1]["id"]] is True
    assert all(item["text"] for item in items)


def _items_file(tmp_path: Path, n: int, name: str = "items.jsonl") -> Path:
    rows = [{"id": f"T{i}", "task": f"T{i}", "kind": "real", "stopped": i == 0, "text": f"text {i}"}
            for i in range(n)]
    return _write_lines(tmp_path / name, rows)


def test_whole_reading_refusals(ev, tmp_path):
    items = _items_file(tmp_path, 2)
    items_sha = ev.sha256_file(items)
    out, digest = tmp_path / "reading.jsonl", tmp_path / "reading.sha256"
    base_argv = ["whole-reading", "--kind", "orders", "--items", items, "--out", out, "--digest-file", digest]

    wrong_sha = _write_lines(tmp_path / "answers_wrong_sha.jsonl", [
        {"item_id": "T0", "rater": "r1", "label": "fit", "comment": "", "items_sha256": "deadbeef"},
        {"item_id": "T1", "rater": "r1", "label": "fit", "comment": "", "items_sha256": items_sha},
    ])
    code, text = _main(ev, [*base_argv, "--answers", wrong_sha])
    assert code == 1, text

    bad_label = _write_lines(tmp_path / "answers_bad_label.jsonl", [
        {"item_id": "T0", "rater": "r1", "label": "maybe", "comment": "", "items_sha256": items_sha},
        {"item_id": "T1", "rater": "r1", "label": "fit", "comment": "", "items_sha256": items_sha},
    ])
    code, text = _main(ev, [*base_argv, "--answers", bad_label])
    assert code == 1, text

    missing = _write_lines(tmp_path / "answers_missing.jsonl", [
        {"item_id": "T0", "rater": "r1", "label": "fit", "comment": "", "items_sha256": items_sha},
    ])
    code, text = _main(ev, [*base_argv, "--answers", missing])
    assert code == 1, text
    assert not out.exists()


def test_whole_reading_replaces_own_digest_line_keeps_others(ev, tmp_path):
    items = _items_file(tmp_path, 1)
    items_sha = ev.sha256_file(items)
    answers = _write_lines(tmp_path / "answers.jsonl", [
        {"item_id": "T0", "rater": "r1", "label": "fit", "comment": "good", "items_sha256": items_sha},
    ])
    out, digest = tmp_path / "reading.jsonl", tmp_path / "reading.sha256"
    digest.write_text("deadbeef  other.jsonl\n", encoding="utf-8")
    base_argv = ["whole-reading", "--kind", "orders", "--items", items, "--answers", answers, "--out", out,
                 "--digest-file", digest]
    code, text = _main(ev, base_argv)
    assert code == 0, text
    rows = _lines(out)
    assert rows == [{"id": "T0", "kind": "real", "stopped": True, "label": "fit", "rater": "r1", "comment": "good"}]
    digest_lines = digest.read_text(encoding="utf-8").splitlines()
    assert "deadbeef  other.jsonl" in digest_lines
    assert any(line.endswith("reading.jsonl") and not line.startswith("deadbeef") for line in digest_lines)

    code, text = _main(ev, base_argv)
    assert code == 0, text
    digest_lines = digest.read_text(encoding="utf-8").splitlines()
    assert sum(1 for line in digest_lines if line.endswith("reading.jsonl")) == 1
    assert "deadbeef  other.jsonl" in digest_lines


def _whole_result(kind, readings, commit="abc1234", set_name="candidates.jsonl", set_sha="deadbeef") -> dict:
    """A result of `readings`, each part a test leaves out filled in as the run writes it."""
    filled = []
    for reading in readings:
        stops = reading["stops"]
        unread = reading.get("unread", [False] * len(stops))
        answers = reading.get("answers", [["verdict"] if s and not u else [] for s, u in zip(stops, unread)])
        filled.append({"kind": "real", "reasons": [""] * len(stops), "remarks": [[] for _ in stops],
                       "unread": unread, "answers": answers, "unconfirmed": [False] * len(stops),
                       "quotes": [[{"field": "goal", "quote": "goal 0"}] if "customer_side" in a else []
                                  for a in answers], **reading})
    return {"kind": kind, "set_name": set_name, "set_sha256": set_sha, "commit": commit,
            "runs": len(filled[0]["stops"]), "max_calls": 100, "calls_used": 100, "unasked": 0, "readings": filled}


def test_check_whole_found_share_red_and_green(ev, tmp_path):
    results_path = tmp_path / "results.json"
    green = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "R1", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "P0", "kind": "planted-method", "stops": [True, True], "unread": [False, False]},
        {"id": "P1", "kind": "planted-method", "stops": [True, True], "unread": [False, False]},
    ])
    results_path.write_text(json.dumps(green), encoding="utf-8")
    base_argv = ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.75",
                 "--max-flagged", "0.5", "--min-real", "2", "--min-planted", "2"]
    code, text = _main(ev, base_argv)
    assert code == 0, text

    red = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "R1", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "P0", "kind": "planted-method", "stops": [True, False], "unread": [False, False]},
        {"id": "P1", "kind": "planted-method", "stops": [False, False], "unread": [False, False]},
    ])
    results_path.write_text(json.dumps(red), encoding="utf-8")
    code, text = _main(ev, base_argv)
    assert code == 1, text


def test_check_whole_flagged_share_counts_users_reading(ev, tmp_path):
    results_path = tmp_path / "results.json"
    result = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [True, True], "unread": [False, False]},
        {"id": "R1", "kind": "real", "stops": [False, False], "unread": [False, False]},
        {"id": "P0", "kind": "planted-method", "stops": [True, True], "unread": [False, False]},
    ])
    results_path.write_text(json.dumps(result), encoding="utf-8")
    base_argv = ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                 "--max-flagged", "0.6", "--min-real", "2", "--min-planted", "1"]

    reading_neutral = _write_lines(tmp_path / "reading_neutral.jsonl", [
        {"id": "R0", "label": "undecided"}, {"id": "R1", "label": "undecided"},
    ])
    code, text = _main(ev, [*base_argv, "--reading", reading_neutral])
    assert code == 0, text
    assert any("flagged real: 0.500" in line for line in text.splitlines())

    reading_unfit = _write_lines(tmp_path / "reading_unfit.jsonl", [
        {"id": "R0", "label": "unfit"}, {"id": "R1", "label": "undecided"},
    ])
    code, text = _main(ev, [*base_argv, "--reading", reading_unfit])
    assert code == 0, text
    assert any("flagged real: 0.000" in line for line in text.splitlines())


def test_check_whole_refuses_stopped_text_without_reading(ev, tmp_path):
    results_path = tmp_path / "results.json"
    result = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [True], "unread": [False]},
        {"id": "R1", "kind": "real", "stops": [False], "unread": [False]},
        {"id": "P0", "kind": "planted-method", "stops": [True], "unread": [False]},
    ])
    results_path.write_text(json.dumps(result), encoding="utf-8")
    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                            "--max-flagged", "0.6", "--min-real", "2", "--min-planted", "1"])
    assert code == 1, text


def test_check_whole_minimums_red_and_green(ev, tmp_path):
    results_path = tmp_path / "results.json"
    result = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False], "unread": [False]},
        {"id": "P0", "kind": "planted-method", "stops": [True], "unread": [False]},
    ])
    results_path.write_text(json.dumps(result), encoding="utf-8")
    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                            "--max-flagged", "0.6", "--min-real", "2", "--min-planted", "1"])
    assert code == 1, text

    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                            "--max-flagged", "0.6", "--min-real", "1", "--min-planted", "1"])
    assert code == 0, text


def test_check_whole_rule_rev_red_and_green(ev, tmp_path, commits):
    results_path = tmp_path / "results.json"
    real_commit = ev.head_commit()
    result = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False], "unread": [False]},
        {"id": "P0", "kind": "planted-method", "stops": [True], "unread": [False]},
    ], commit=real_commit)
    result["frozen_changed"] = False
    results_path.write_text(json.dumps(result), encoding="utf-8")
    base_argv = ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0.5",
                 "--max-flagged", "0.6", "--min-real", "1", "--min-planted", "1"]

    rev_same = tmp_path / "rule_rev_same.txt"
    rev_same.write_text(real_commit, encoding="utf-8")
    code, text = _main(ev, [*base_argv, "--rule-rev", rev_same])
    assert code == 0, text

    rev_fake = tmp_path / "rule_rev_fake.txt"
    rev_fake.write_text("0" * 40, encoding="utf-8")
    code, text = _main(ev, [*base_argv, "--rule-rev", rev_fake])
    assert code == 1, text


def test_whole_fresh_orders_without_planted(ev, tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    for i in range(1, 4):
        _write(archive / f"a{i}.toml", OLD_FORM_PLAN.format(task_id=f"T-{i}", goal=f"goal {i}",
                                                              done_criterion=f"criterion {i}"))
    texts, texts_digest = tmp_path / "texts.jsonl", tmp_path / "sets.sha256"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", texts,
                            "--digest-file", texts_digest])
    assert code == 0, text

    built, built_digest = tmp_path / "set.jsonl", tmp_path / "sets2.sha256"
    code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", texts, "--real", "3",
                            "--planted", "0", "--seed", "1", "--out", built, "--digest-file", built_digest])
    assert code == 0, text
    built_rows = _lines(built)
    assert len(built_rows) == 3
    assert {r["kind"] for r in built_rows} == {"real"}

    runner = QueueRunner([_named(), _named(), _named()])
    results = tmp_path / "results.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", built, "--runs", "1", "--max-calls", "10",
                            "--out", results, "--commit", "abc1234"], runner=runner)
    assert code == 0, text

    items_out = tmp_path / "items.jsonl"
    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", built, "--results", results,
                            "--passed", "2", "--planted", "0", "--seed", "1", "--out", items_out])
    assert code == 0, text
    items = _lines(items_out)
    assert len(items) == 2
    assert {it["kind"] for it in items} == {"real"}


def test_whole_pipeline_in_stage_14_spellings(ev, tmp_path, monkeypatch, commits):
    """whole-collect, whole-build, whole-run, whole-items, whole-reading and check --kind whole-orders,
    run from the working directory with relative names, a stubbed judge, and a commit of its own for
    --rule-rev; the digest files from whole-collect/whole-build and from whole-reading both pass
    `sha256sum -c`."""
    monkeypatch.chdir(tmp_path)
    archive = Path("archive")
    archive.mkdir()
    for i in range(1, 4):
        _write(archive / f"a{i}.toml", OLD_FORM_PLAN.format(task_id=f"T-{i}", goal=f"goal {i}",
                                                              done_criterion=f"criterion {i}"))
    assert ev.main(["whole-collect", "--kind", "orders", "--archive", "archive", "--out", "texts.jsonl",
                    "--digest-file", "sets.sha256"], out=Sink()) == 0

    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["inserted method text"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["inserted how-built text"])
    assert ev.main(["whole-build", "--kind", "orders", "--candidates", "texts.jsonl", "--real", "2",
                    "--planted", "1", "--pool", str(pool_method), "--pool", str(pool_how), "--seed", "1",
                    "--out", "set.jsonl", "--digest-file", "sets.sha256"], out=Sink()) == 0

    commit = ev.head_commit()
    runner = QueueRunner([_named(), _named(), _named()])
    assert ev.main(["whole-run", "--kind", "orders", "--set", "set.jsonl", "--runs", "1", "--max-calls", "10",
                    "--out", "results.json", "--commit", commit], runner=runner, out=Sink()) == 0

    assert ev.main(["whole-items", "--kind", "orders", "--set", "set.jsonl", "--results", "results.json",
                    "--passed", "2", "--planted", "1", "--seed", "1", "--out", "items.jsonl"], out=Sink()) == 0

    items_sha = ev.sha256_file(Path("items.jsonl"))
    answers = [{"item_id": row["id"], "rater": "r1", "label": "fit", "comment": "", "items_sha256": items_sha}
               for row in _lines(Path("items.jsonl"))]
    _write_lines(Path("answers.jsonl"), answers)
    assert ev.main(["whole-reading", "--kind", "orders", "--items", "items.jsonl", "--answers", "answers.jsonl",
                    "--out", "reading.jsonl", "--digest-file", "reading.sha256"], out=Sink()) == 0

    rule_rev = Path("rule-rev.txt")
    rule_rev.write_text(commit, encoding="utf-8")
    sink = Sink()
    code = ev.main(["check", "--kind", "whole-orders", "--results", "results.json", "--set", "set.jsonl",
                    "--set-digest-file", "sets.sha256", "--min-found", "0", "--max-flagged", "1",
                    "--min-real", "2", "--min-planted", "1", "--min-runs", "1", "--reading", "reading.jsonl",
                    "--rule-rev", "rule-rev.txt"], out=sink)
    assert code == 0, sink.text

    for digest_file in ("sets.sha256", "reading.sha256"):
        done = subprocess.run(["sha256sum", "-c", digest_file], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr


# --- the second answer on an order's customer side ------------------------------------------------------


def _new_form_order():
    from agentctl import plan as plan_mod

    return plan_mod._parse_order({
        "customer_id": "c1", "customer": "a customer",
        "customer_side": {"step": "cutting a release", "missing": "a command that tags it",
                          "product": "the release command", "criterion_type": "measurable",
                          "checks": [{"id": "A1", "kind": "direct", "text": "the command tags a release"}]},
        "binding_conditions": [{"id": "B1", "text": "no change to the release branch", "set_by": "user"}]})


def _new_form_candidates(ev, tmp_path: Path, n: int = 1, name: str = "new.jsonl") -> Path:
    order = _new_form_order()
    rows = [{"id": f"N{i}", "task": f"N{i}", "source": f"N{i}", "fields": ev._new_form_order_fields(order),
             "conditions": ev._new_form_order_conditions(order)} for i in range(n)]
    return _write_lines(tmp_path / name, rows)


def _run(ev, tmp_path, candidates, replies, runs=1, name="results.json", extra=(), kind="orders"):
    runner = QueueRunner(replies)
    out = tmp_path / name
    code, text = _main(ev, ["whole-run", "--kind", kind, "--set", candidates, "--runs", runs,
                            "--max-calls", "20", "--out", out, "--commit", "abc1234", *extra], runner=runner)
    assert code == 0, text
    return json.loads(out.read_text(encoding="utf-8")), runner


def test_whole_run_old_form_order_stopped_on_goal_quote_only(ev, tmp_path):
    """An old-form order is asked the second answer on its goal and done criterion only: a quote of its
    requirement does not stop it, a quote of its goal does."""
    result, runner = _run(ev, tmp_path, _candidates_file(tmp_path, 1), [
        _named(free=False, quotes=["req 0"]), _named(free=False, quotes=["goal 0"])], runs=2)

    [reading] = result["readings"]
    assert reading["stops"] == [False, True]
    assert reading["answers"] == [[], ["customer_side"]]
    assert reading["quotes"] == [[], [{"field": "goal", "quote": "goal 0"}]]
    assert "`goal`, `done_criterion` of the text are the customer's side" in runner.prompts[0]
    assert "`requirement_1`" not in runner.prompts[0]


def test_whole_run_new_form_order_stopped_on_side_quote(ev, tmp_path):
    """A new-form order stops on a quote of its step, missing or product, not on one of an acceptance
    check."""
    result, _ = _run(ev, tmp_path, _new_form_candidates(ev, tmp_path), [
        _named(free=False, quotes=["the command tags a release"]),
        _named(free=False, quotes=["a command that tags it"])], runs=2)

    [reading] = result["readings"]
    assert reading["stops"] == [False, True]
    assert reading["answers"] == [[], ["customer_side"]]
    assert reading["quotes"][1] == [{"field": "customer side missing", "quote": "a command that tags it"}]
    assert reading["unconfirmed"] == [True, False]


def test_whole_run_stops_a_description_and_a_free_brief_on_a_direction(ev, tmp_path):
    """The measure of stage descriptions asks the second answer the engine asks: a direction quoted from
    a stage's title, place or result, or from a free brief, stops the text; one quoted from another
    field is kept as a remark. The recorded result is one the later commands accept."""
    direction = "split cli.py into modules"
    stage = {"stage 2 title": "a tagged release", "stage 2 place": "the release engine",
             "stage 2 result": f"the command tags a release; {direction}",
             "stage 2 done criterion": "the tag exists"}
    elsewhere = {**stage, "stage 2 result": "the command tags a release",
                 "stage 2 done criterion": f"the tag exists; {direction}"}
    texts = {"D0": stage, "D1": elsewhere, "D2.brief": {"brief": f"Tag a release: {direction}."}}
    candidates = _write_lines(tmp_path / "stages.jsonl", [
        {"id": i, "task": i, "source": i, "fields": fields, "conditions": ""} for i, fields in texts.items()])

    result, runner = _run(ev, tmp_path, candidates, [_named(), _named(free=False, quotes=[direction])] * 3,
                          kind="stage-descriptions")

    readings = ev.whole_readings(result, "stage-descriptions", candidates)
    assert {i: reading["answers"] for i, reading in readings.items()} == {
        "D0": [["customer_side"]], "D1": [[]], "D2.brief": [["customer_side"]]}
    assert readings["D0"]["quotes"] == [[{"field": "stage 2 result", "quote": direction}]]
    assert readings["D1"]["unconfirmed"] == [True] and direction in json.dumps(readings["D1"]["remarks"])
    assert ["directs the executor" in prompt for prompt in runner.prompts] == [False, True] * 3


def _free_briefs(tmp_path, count):
    return _write_lines(tmp_path / "briefs.jsonl", [
        {"id": f"D{i}", "task": f"D{i}", "source": f"D{i}", "fields": {"brief": f"Tag release {i}."},
         "conditions": ""} for i in range(count)])


def test_whole_run_counts_every_request_of_a_text_asked_twice(ev, tmp_path):
    """A text stopped by the first request costs one call, a text put to the second one two, and an
    unread second request is repeated with the first."""
    result, runner = _run(ev, tmp_path, _free_briefs(tmp_path, 3), [
        _named(verdict="no_result"), _named(), _named(), _named(), "fail", _named(), _named()],
        kind="stage-descriptions")

    assert result["calls_used"] == runner.calls == 7
    assert result["unasked"] == 0
    assert [reading["stops"] for reading in result["readings"]] == [[True], [False], [False]]


def test_whole_run_max_calls_bounds_requests_and_not_texts(ev, tmp_path):
    """The bound covers both requests of every text before the first is sent, and a text whose two
    requests could pass it is not started."""
    command = ["whole-run", "--kind", "stage-descriptions", "--set", _free_briefs(tmp_path, 2), "--runs", "1",
               "--out", tmp_path / "results.json", "--commit", "abc1234", "--max-calls"]
    refused = QueueRunner([])
    code, text = _main(ev, [*command, "3"], runner=refused)
    assert code != 0 and "up to 4 calls" in text and refused.calls == 0

    runner = QueueRunner([_named(), "fail", _named(), _named()])
    code, text = _main(ev, [*command, "5"], runner=runner)
    assert code == 0, text
    result = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert (result["calls_used"], runner.calls, result["unasked"]) == (4, 4, 1)


def test_stop_on_both_answers_counted_under_each(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 1)
    result, _ = _run(ev, tmp_path, candidates, [_named(verdict="no_result", free=False, quotes=["goal 0"])])

    assert result["readings"][0]["answers"] == [["verdict", "customer_side"]]
    reading = _write_lines(tmp_path / "reading.jsonl", [{"id": "T0", "label": "fit"}])
    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", tmp_path / "results.json",
                            "--min-found", "0", "--max-flagged", "1", "--min-real", "1", "--min-planted", "0",
                            "--reading", reading])
    assert code == 0, text
    assert "stops real: verdict 1, customer_side 1 of 1 trials" in text


def test_check_whole_counts_stops_by_answer(ev, tmp_path):
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(_whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [True, True], "unread": [False, False],
         "answers": [["verdict"], ["customer_side"]], "unconfirmed": [False, False]},
        {"id": "R1", "kind": "real", "stops": [False, False], "unread": [False, False],
         "answers": [[], []], "unconfirmed": [True, False]},
        {"id": "P0", "kind": "planted-method", "stops": [True, True], "unread": [False, False],
         "answers": [["customer_side"], ["customer_side"]], "unconfirmed": [False, False]},
    ])), encoding="utf-8")
    reading = _write_lines(tmp_path / "reading.jsonl", [{"id": "R0", "label": "fit"}])

    code, text = _main(ev, ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0",
                            "--max-flagged", "1", "--min-real", "1", "--min-planted", "1", "--reading", reading])

    assert code == 0, text
    assert "stops real: verdict 1, customer_side 1 of 4 trials" in text
    assert "stops planted: verdict 0, customer_side 2 of 2 trials" in text
    assert "unconfirmed customer side real: 1 of 4 trials" in text
    assert "unconfirmed customer side planted: 0 of 2 trials" in text


def _fit_result(tmp_path: Path) -> tuple[Path, Path]:
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(_whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [True], "unread": [False]},
        {"id": "R1", "kind": "real", "stops": [False], "unread": [False]},
        {"id": "P0", "kind": "planted-method", "stops": [True], "unread": [False]},
    ])), encoding="utf-8")
    reading = _write_lines(tmp_path / "reading.jsonl", [{"id": "R0", "label": "unfit"}, {"id": "R1", "label": "fit"}])
    return results_path, reading


def _fit_argv(results_path, reading) -> list:
    return ["check", "--kind", "whole-orders", "--results", results_path, "--min-found", "0", "--max-flagged", "1",
            "--min-real", "1", "--min-planted", "1", "--reading", reading]


def test_check_whole_min_fit_real_red_and_green(ev, tmp_path):
    """The floor counts the real texts left once the user's unfit ones are set aside."""
    results_path, reading = _fit_result(tmp_path)

    code, text = _main(ev, [*_fit_argv(results_path, reading), "--min-fit-real", "1"])
    assert code == 0, text
    assert "fit real texts: 1 (min 1)" in text

    code, text = _main(ev, [*_fit_argv(results_path, reading), "--min-fit-real", "2"])
    assert code == 1, text
    assert "1 real texts left after the unfit ones, fewer than --min-fit-real 2" in text


def test_check_whole_without_floor_is_unchanged(ev, tmp_path):
    """No floor is set unless given: the same result passes without one and prints no fit count."""
    results_path, reading = _fit_result(tmp_path)

    code, text = _main(ev, _fit_argv(results_path, reading))

    assert code == 0, text
    assert "fit real texts" not in text


def test_planted_copy_replaces_customer_side_fields_only(ev, tmp_path):
    """A planted copy replaces a goal or done criterion of an old-form order, never a requirement, and a
    step, missing or product of a new-form order, never its criterion type or an acceptance check."""
    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["inserted method text"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["inserted how-built text"])
    allowed = {"old": {"goal", "done_criterion"},
               "new": {"customer side step", "customer side missing", "customer side product"}}
    for form, candidates in (("old", _candidates_file(tmp_path, 8)), ("new", _new_form_candidates(ev, tmp_path, 8))):
        original = {r["id"]: r for r in _lines(candidates)}
        out = tmp_path / f"{form}-set.jsonl"
        code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", "0",
                                "--planted", "8", "--pool", pool_method, "--pool", pool_how, "--seed", "3",
                                "--out", out, "--digest-file", tmp_path / f"{form}.sha256"])
        assert code == 0, text
        changed = set()
        for row in _lines(out):
            changed |= {k for k in row["fields"] if row["fields"][k] != original[row["id"]]["fields"][k]}
        assert changed and changed <= allowed[form], (form, changed)


def test_measure_and_review_name_the_same_side_labels(ev, ostore, tmp_path, monkeypatch):  # noqa: F811
    """The order review command and a measuring run over the submitted order's file ask the second answer
    about the same fields, under the same labels: its step, missing and product."""
    from test_method_statement_rule import CombinedJudge, _review, _submitted

    asked = []

    class Recording(CombinedJudge):
        def __call__(self, argv, timeout=None, stdin=None):
            asked.extend(re.findall(r"^.* of the text are the customer's side.*$", stdin, re.M))
            return super().__call__(argv, timeout, stdin)

    monkeypatch.setattr(ev.method_statement, "cache_dir", lambda: tmp_path / "cache")
    _submitted(ostore, tmp_path)
    assert _review(ostore, Recording()).ok
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "order.toml").write_bytes((tmp_path / "draft.toml").read_bytes())
    collected = tmp_path / "set.jsonl"
    code, text = _main(ev, ["whole-collect", "--kind", "orders", "--archive", archive, "--out", collected,
                            "--digest-file", tmp_path / "sets.sha256"])
    assert code == 0, text
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", collected, "--runs", "1", "--max-calls", "1",
                            "--out", tmp_path / "results.json", "--commit", "abc1234"], runner=Recording())
    assert code == 0, text

    review, measure = asked
    assert review == measure
    assert "`customer side step`, `customer side missing`, `customer side product`" in review


def test_whole_build_larger_real_keeps_earlier_draw(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 12)
    pool_method = _pool_file(tmp_path, "pool_method.jsonl", "method", ["inserted method text", "another method"])
    pool_how = _pool_file(tmp_path, "pool_how.jsonl", "how-built", ["inserted how-built text"])
    built = {}
    for real in (2, 5):
        out = tmp_path / f"set-{real}.jsonl"
        code, text = _main(ev, ["whole-build", "--kind", "orders", "--candidates", candidates, "--real", real,
                                "--planted", "3", "--pool", pool_method, "--pool", pool_how, "--seed", "5",
                                "--out", out, "--digest-file", tmp_path / f"sets-{real}.sha256"])
        assert code == 0, text
        built[real] = _lines(out)

    larger = built[5]
    assert all(row in larger for row in built[2])
    assert sum(1 for r in larger if r["kind"] == "real") == 5


def test_whole_run_carry_asks_only_added_rows(ev, tmp_path, commits):
    """A row equal to one of the carried set keeps its reading and is not asked; only the added rows
    are, and --max-calls bounds them alone. A carried result of another set is refused."""
    first_set = _candidates_file(tmp_path, 2, name="first.jsonl")
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", first_set, "--runs", "1", "--max-calls", "2",
                            "--out", tmp_path / "first.json", "--commit", commits.first],
                       runner=QueueRunner(["fail", "fail"]))
    assert code == 0, text
    first = json.loads((tmp_path / "first.json").read_text(encoding="utf-8"))
    assert first["unasked"] == 1

    rows = _lines(first_set)
    rows[0]["fields"]["goal"] = "a changed goal"
    rows.append({**rows[0], "id": "T9", "task": "T9", "source": "T9"})
    second_set = _write_lines(tmp_path / "second.jsonl", rows)
    runner = QueueRunner([_named(free=False, quotes=["a changed goal"]), _named()])
    out = tmp_path / "second.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", second_set, "--runs", "1", "--max-calls", "2",
                            "--out", out, "--commit", commits.last, "--carry-results", tmp_path / "first.json",
                            "--carry-set", first_set], runner=runner)

    assert code == 0, text
    assert runner.calls == 2
    second = json.loads(out.read_text(encoding="utf-8"))
    assert second["readings"][1] == first["readings"][1]
    assert second["readings"][0]["answers"] == [["customer_side"]]
    assert second["commit"] == commits.last
    assert second["commits"] == sorted([commits.first, commits.last])
    assert second["unasked"] == 1

    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", second_set, "--runs", "1", "--max-calls", "2",
                            "--out", tmp_path / "third.json", "--commit", commits.last,
                            "--carry-results", tmp_path / "first.json", "--carry-set", second_set],
                       runner=QueueRunner([]))
    assert code == 1 and "set digest" in text, text


def _reading_of(ev, tmp_path, items: Path, labels: dict, name: str) -> list[dict]:
    items_sha = ev.sha256_file(items)
    answers = _write_lines(tmp_path / f"{name}-answers.jsonl", [
        {"item_id": row["id"], "rater": "r1", "label": labels.get(row["id"], "fit"), "comment": "",
         "items_sha256": items_sha} for row in _lines(items)])
    out = tmp_path / f"{name}-reading.jsonl"
    code, text = _main(ev, ["whole-reading", "--kind", "orders", "--items", items, "--answers", answers,
                            "--out", out, "--digest-file", tmp_path / f"{name}.sha256"])
    assert code == 0, text
    return out


def test_whole_items_carry_keeps_earlier_tasks(ev, tmp_path):
    """--carry-items keeps every earlier task as it was and adds a task only for a real text stopped in
    a reading and not yet held, drawing no new sample; read again with the earlier answers confirmed,
    the earlier tasks give the same unfit labels and the same count of fit real texts."""
    candidates = _candidates_file(tmp_path, 6)
    readings = [{"id": f"T{i}", "kind": "real", "stops": [i == 0], "unread": [False]} for i in range(6)]
    set_sha = ev.sha256_file(candidates)
    first_results = tmp_path / "first.json"
    first_results.write_text(json.dumps(_whole_result("orders", readings, set_sha=set_sha)), encoding="utf-8")
    first_items = tmp_path / "first-items.jsonl"
    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", first_results,
                            "--passed", "1", "--planted", "0", "--seed", "1", "--out", first_items])
    assert code == 0, text
    earlier = _lines(first_items)
    held = {item["id"] for item in earlier}
    newly = next(r["id"] for r in readings if r["id"] not in held)
    for r in readings:
        r["stops"] = [r["id"] in ("T0", newly)]
    second_results = tmp_path / "second.json"
    second_results.write_text(json.dumps(_whole_result("orders", readings, set_sha=set_sha)), encoding="utf-8")

    second_items = tmp_path / "second-items.jsonl"
    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", second_results,
                            "--carry-items", first_items, "--out", second_items])
    assert code == 0, text
    later = _lines(second_items)
    assert [item for item in later if item["id"] in held] == earlier
    assert {item["id"] for item in later} - held == {newly}

    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", second_results,
                            "--carry-items", first_items, "--passed", "1", "--out", tmp_path / "x.jsonl"])
    assert code == 2, text

    labels = {"T0": "unfit"}
    first_reading = _lines(_reading_of(ev, tmp_path, first_items, labels, "first"))
    second_reading = _reading_of(ev, tmp_path, second_items, labels, "second")
    assert [r for r in _lines(second_reading) if r["id"] in held] == first_reading
    first_text = _main(ev, [*_fit_argv(first_results, _reading_of(ev, tmp_path, first_items, labels, "again")),
                            "--min-planted", "0", "--min-fit-real", "1"])[1]
    second_text = _main(ev, [*_fit_argv(second_results, second_reading), "--min-planted", "0",
                             "--min-fit-real", "1"])[1]
    assert "fit real texts: 5 (min 1)" in first_text and "fit real texts: 5 (min 1)" in second_text


# --- a control of invented texts, read and enlarged through the commands ------------------------------


STOP_ONCE = ("verdict", "pass", "pass")
# By place in the draw: the first 62 texts are the ones a person reads as unfit; 38 to 41 are left of 100
# to 103 drawn.
STOPS = {**dict.fromkeys(range(62), STOP_ONCE), 62: ("verdict", "side", "joint"), 63: STOP_ONCE,
         100: ("side", "pass", "pass"), 101: ("joint", "pass", "pass"), 102: ("verdict", "side", "joint")}
QUIET = {**STOPS, 100: ("pass",) * 3, 101: ("pass",) * 3, 64: STOP_ONCE, 65: STOP_ONCE}  # 6 stops of 114


def _finds(found: int, unread: int = 0) -> list:
    """The 45 trials of the 15 planted texts of one kind."""
    return ["joint"] + ["verdict"] * (found - 1) + ["pass"] * (45 - found - unread) + ["fail"] * unread


class ScheduledJudge:
    """A stand-in for the host-model runner: each text, known by its mark, gets its own trials in their
    order; `asked` counts the calls a text cost. A trial whose result is named lasts until the request
    that holds the second question."""

    def __init__(self, trials: dict):
        self.left = {name: [call for outcome in outcomes for call in ([outcome] * (1 + (outcome == "fail")))]
                     for name, outcomes in trials.items()}
        self.asked: Counter = Counter()

    def __call__(self, argv, timeout=None, stdin=None):
        name = re.search(r"mark of (T\d+)", stdin)[1]
        self.asked[name] += 1
        if not self.left[name]:
            pytest.fail(f"{name} was asked for more trials than it was given")
        outcome = self.left[name][0]
        if "customer_side" in stdin or outcome not in ("pass", "side"):
            self.left[name].pop(0)
        if outcome == "fail":
            return SimpleNamespace(returncode=1, stdout="", stderr="unavailable", timed_out=False)
        on_side = outcome in ("side", "joint")
        reply = _named(verdict="no_result" if outcome in ("verdict", "joint") else "result_named", free=not on_side,
                       quotes=[f"goal of {name}", f"criterion of {name}"] if on_side else [])
        return SimpleNamespace(returncode=0, stdout=json.dumps(reply), stderr="", timed_out=False)


@dataclass(frozen=True)
class Control:
    """A control as it stands after its last draw. Every method that changes something returns another
    control and leaves this one, and its files, as they are."""

    ev: object
    home: Path
    commit: str
    kind: str = "orders"
    floor: int | None = 40
    stops: dict = field(default_factory=lambda: STOPS)
    planted: tuple = (_finds(40), _finds(41))
    drawn: tuple = (2, 2)
    unfit: tuple = tuple(range(62))
    labels: dict = field(default_factory=dict)
    max_calls: int = 1000
    versions: tuple = ()
    judge: ScheduledJudge | None = None

    @property
    def last(self) -> dict:
        return self.versions[-1]

    @property
    def real(self) -> list:
        return [row["id"] for row in _lines(self.last["set"]) if row["kind"] == "real"]

    def rows(self, name: str) -> list:
        return _lines(self.last[name])

    def result(self) -> dict:
        return json.loads(self.last["results"].read_text(encoding="utf-8"))

    def text(self, *names) -> list:
        """The invented texts, 133 of them; a mark stands where nothing is planted."""
        fields = ({"goal": "goal of {0}", "done_criterion": "criterion of {0}", "requirement_1": "mark of {0}"}
                  if self.kind == "orders" else
                  {"stage 1 title": "goal of {0}", "stage 1 result": "criterion of {0}", "stage 1 material": "mark of {0}"})
        return [{"id": name, "task": name, "source": name, "conditions": "", "field_order": list(fields),
                 "fields": {key: value.format(name) for key, value in fields.items()}} for name in names]

    def _path(self, name: str) -> Path:
        return Path(tempfile.mkdtemp(dir=self.home)) / name

    def _do(self, *argv, runner=None) -> None:
        code, text = _main(self.ev, argv, runner)
        assert code == 0, text

    def with_files(self, version: int = -1, **files) -> "Control":
        versions = [dict(v) for v in self.versions]
        versions[version].update(files)
        return replace(self, versions=tuple(versions))

    def changed(self, name: str, edit, version: int = -1) -> "Control":
        """The control with one file of a version as `edit` leaves its JSON; nothing else follows it."""
        path = self.versions[version][name]
        lines = name in ("set", "items", "answers", "reading")
        data = _lines(path) if lines else json.loads(path.read_text(encoding="utf-8"))
        edit(data)
        new = self._path(path.name)
        new.write_text(self.ev._lines_text(data) if lines else json.dumps(data), encoding="utf-8")
        return self.with_files(version, **{name: new})

    def run(self, set_path: Path, commit: str | None = None, runs: int = 3) -> tuple:
        """Read a set, carrying the last version where there is one: (exit, output, result, judge)."""
        rows = _lines(set_path)
        real = [row["id"] for row in rows if row["kind"] == "real"]
        trials = {name: self.stops.get(place, ("pass",) * 3) for place, name in enumerate(real)}
        for label, outcomes in zip(("planted-method", "planted-how-built"), self.planted):
            for place, name in enumerate(row["id"] for row in rows if row["kind"] == label):
                trials[name] = outcomes[3 * place:3 * place + 3]
        judge, out = ScheduledJudge(trials), self._path("results.json")
        carry = ["--carry-results", self.last["results"], "--carry-set", self.last["set"]] if self.versions else []
        code, text = _main(self.ev, ["whole-run", "--kind", self.kind, "--set", set_path, "--runs", runs,
                                     "--max-calls", self.max_calls, "--out", out, "--commit", commit or self.commit,
                                     *carry], runner=judge)
        return code, text, out, judge

    def built(self, real: int) -> Path:
        candidates = _write_lines(self._path("candidates.jsonl"), self.text(*(f"T{i:03}" for i in range(133))))
        out = self._path("set.jsonl")
        self._do("whole-build", "--kind", self.kind, "--candidates", candidates, "--real", real, "--planted", 30,
                 "--pool", _pool_file(self.home, "means.jsonl", "method", ["a planted means"]),
                 "--pool", _pool_file(self.home, "build.jsonl", "how-built", ["a planted build"]),
                 "--seed", 7, "--out", out, "--digest-file", out.with_name("sets.sha256"))
        return out

    def draw(self, real: int, commit: str | None = None, **changes) -> "Control":
        """A first draw of `real` real texts, or the control enlarged to them."""
        new = replace(self, **changes)
        set_path = new.built(real)
        code, text, results, judge = new.run(set_path, commit)
        assert code == 0, text
        items = new._path("items.jsonl")
        source = ["--carry-items", self.last["items"]] if self.versions else \
            ["--passed", new.drawn[0], "--planted", new.drawn[1], "--seed", 5]
        new._do("whole-items", "--kind", new.kind, "--set", set_path, "--results", results, *source, "--out", items)
        version = {"set": set_path, "results": results, "items": items}
        return replace(new, versions=(*new.versions, version), judge=judge).answered()

    def answered(self, labels=None) -> "Control":
        """The last page answered, by name where `labels` gives it, and its three events witnessed."""
        labels = {**self.labels, **(labels or {})}
        unfit = {name for place, name in enumerate(self.real) if place in self.unfit}
        sha = self.ev.sha256_file(self.last["items"])
        answers = _write_lines(self._path("answers.jsonl"), [
            {"item_id": item["id"], "rater": "a person", "comment": f"read {item['id']}", "items_sha256": sha,
             "label": labels.get(item["id"], "unfit" if item["id"] in unfit else "fit")}
            for item in self.rows("items")])
        return replace(self, labels=labels).with_files(answers=answers).read().witnessed()

    def read(self) -> "Control":
        out = self._path("reading.jsonl")
        self._do("whole-reading", "--kind", self.kind, "--items", self.last["items"], "--answers",
                 self.last["answers"], "--out", out, "--digest-file", out.with_name("reading.sha256"))
        return self.with_files(reading=out)

    def witnessed(self) -> "Control":
        """The receipts of the last version's events, for its files as they are."""
        number, result = len(self.versions), self.result()
        sha = {name: self.ev.sha256_file(self.last[name]) for name in ("results", "items", "answers")}
        seen = {
            "run": {**{k: result.get(k) for k in ("kind", "set_sha256", "runs", "commit", "commits", "frozen_changed")},
                    "results_sha256": sha["results"], "predecessor": self.predecessor(number - 1)},
            "presentation": {"items_sha256": sha["items"]},
            "return": {"items_sha256": sha["items"], "answers_sha256": sha["answers"]}}
        receipts = {}
        for hour, (event, saw) in enumerate(seen.items()):
            path = receipts[f"{event}_receipt"] = self._path(f"{event}.json")
            path.write_text(json.dumps({"event": event, "at": f"2026-01-0{number}T0{hour}:00:00+00:00", **saw}),
                            encoding="utf-8")
        return self.with_files(**receipts)

    def predecessor(self, index: int):
        return self.ev.sha256_file(self.versions[index - 1]["results"]) if index else None

    def evidence(self) -> Path:
        """The evidence file over the versions' files as they are."""
        out = self._path("evidence.json")
        out.write_text(json.dumps({"kind": self.kind, "versions": [
            {**{name: {"path": str(path), "sha256": self.ev.sha256_file(path)} for name, path in version.items()},
             "predecessor": self.predecessor(index)} for index, version in enumerate(self.versions)]}), encoding="utf-8")
        return out

    def argv(self, *extra, replay: bool = True, evidence: Path | None = None) -> list:
        argv = ["check", "--kind", f"whole-{self.kind}", "--results", self.last["results"], "--set", self.last["set"],
                "--reading", self.last["reading"], "--min-found", "0.90", "--max-flagged", "0.05", "--min-runs", 3,
                "--min-real", 100, "--min-planted", 30, *extra]
        if self.floor is not None:
            argv += ["--min-fit-real", self.floor]
        if replay:
            argv += ["--items", self.last["items"], "--answers", self.last["answers"], "--evidence",
                     evidence or self.evidence(), "--passed", self.drawn[0], "--planted", self.drawn[1], "--seed", 5]
        return argv

    def check(self, *extra, **how) -> tuple[int, list]:
        code, text = _main(self.ev, self.argv(*extra, **how))
        return code, text.splitlines()

    def decided(self, *extra) -> tuple[int, list]:
        """The decision, which replaying the history of an honest control does not change."""
        alone = self.check(*extra, replay=False)
        assert self.check(*extra) == alone
        return alone

    def counts(self) -> tuple:
        """(retained texts, verdict stops, side stops, both, either, trials), counted from the files."""
        unfit = {row["id"] for row in self.rows("reading") if row["label"] == "unfit"}
        kept = [r for r in self.result()["readings"] if r["kind"] == "real" and r["id"] not in unfit]
        trials = [set(answers) for r in kept for answers in r["answers"]]
        return (len(kept), sum("verdict" in t for t in trials), sum("customer_side" in t for t in trials),
                sum(len(t) == 2 for t in trials), sum(bool(t) for t in trials), len(trials))


@pytest.fixture
def control(ev, commits, tmp_path) -> Control:
    return Control(ev, tmp_path, commits.last)


@pytest.fixture
def descriptions(control) -> Control:
    return replace(control, kind="stage-descriptions", floor=None, stops=dict.fromkeys(range(62), STOP_ONCE))


SHORT = "not met: {} real texts left after the unfit ones, fewer than --min-fit-real 40"
PLANTED_SHORT = "found share of pooled planted trials 80/90 (0.889) is below 0.9"


def test_whole_measurement_fresh_and_two_extensions_agree(control, commits):
    """One draw reached in one, two and three steps gives one result: the same rows, readings and decision.
    A step costs three calls for each added text, and the earlier page, its sample included, stays."""
    expected = {100: (38, 3, 2, 1, 4, 114), 101: (39, 3, 3, 1, 5, 117), 102: (40, 4, 4, 2, 6, 120),
                103: (41, 6, 6, 3, 9, 123)}
    first = control.draw(100, commit=commits.first)
    second = first.draw(101, max_calls=3)
    third = second.draw(102, max_calls=3)
    fresh = {real: control.draw(real) for real in expected}
    direct = {real: first.draw(real, max_calls=3 * (real - 100)) for real in (102, 103)}

    assert set(first.judge.asked.values()) == {3} and len(first.judge.asked) == 130
    assert first.result()["commits"] == [commits.first]
    assert third.result()["commits"] == sorted([commits.first, commits.last])
    for earlier, later in ((first, second), (second, third), (first, direct[102]), (first, direct[103])):
        assert later.judge.asked == {name: 3 for name in later.real[len(earlier.real):]}
        kept = {item["id"]: item for item in later.rows("items")}
        assert all(kept[item["id"]] == item for item in earlier.rows("items"))
        assert kept.keys() - {item["id"] for item in earlier.rows("items")} == set(later.judge.asked)

    last_lines = {100: SHORT.format(38), 101: SHORT.format(39), 102: "met: whole-orders",
                  103: "not met: flagged share 9/123 (0.073) is above 0.05"}
    for real, paths in {100: [first], 101: [second], 102: [third, direct[102]], 103: [direct[103]]}.items():
        code, report = fresh[real].decided()
        for one in (fresh[real], *paths):
            assert one.counts() == expected[real]
            assert one.rows("set") == fresh[real].rows("set")
            assert one.result()["readings"] == fresh[real].result()["readings"]
            assert one.decided() == (code, report)
        retained, _, _, _, either, trials = expected[real]
        assert code == (real != 102) and report[-1] == last_lines[real]
        assert f"fit real texts: {retained} (min 40)" in report
        assert f"flagged real: {either / trials:.3f} ({either}/{trials})" + " provisional" * (real < 102) in report
        both = Counter(a for r in one.result()["readings"] if r["kind"] == "real" for t in r["answers"] for a in t)
        assert f"stops real: verdict {both['verdict']}, customer_side {both['customer_side']} of {3 * real} trials" in report


def test_undecided_texts_stay_in_the_decision(control):
    """A text the person could not decide on is counted; the share without it is shown and decides nothing.
    Only an answer of unfit takes it out."""
    forty_one = control.draw(103)
    doubted = forty_one.real[102]
    code, report = forty_one.answered({doubted: "undecided"}).decided()
    assert code == 1 and report[-3:] == ["flagged real: 0.073 (9/123)", "without undecided: 0.050 (6/120)",
                                         "not met: flagged share 9/123 (0.073) is above 0.05"]
    unfit = forty_one.answered({doubted: "unfit"})
    assert unfit.counts() == (40, 4, 4, 2, 6, 120) and unfit.result() == forty_one.result()
    assert unfit.decided()[1][-3:] == ["flagged real: 0.050 (6/120)", "without undecided: 0.050 (6/120)",
                                       "met: whole-orders"]

    forty = control.draw(102)
    sampled = next(i["id"] for i in forty.rows("items") if i["kind"] == "real" and not i["stopped"])
    code, report = forty.answered({sampled: "undecided"}).decided()
    assert code == 0 and report[-3:-1] == ["flagged real: 0.050 (6/120)", "without undecided: 0.051 (6/117)"]


def test_description_rates_are_undefined_without_retained_texts(descriptions):
    """With every text read as unfit there is no share, which is a refusal and not a share of zero; one
    text left, read as undecided or fit, gives one."""
    assert descriptions.draw(100).decided()[1][-3:] == [
        "flagged real: 0.000 (0/114)", "without undecided: 0.000 (0/114)", "met: whole-stage-descriptions"]

    page = descriptions.draw(100, stops=dict.fromkeys(range(80), STOP_ONCE), unfit=tuple(range(100)), drawn=(20, 2))
    assert len([i for i in page.rows("items") if i["kind"] == "real"]) == 100
    sampled = next(i["id"] for i in page.rows("items") if i["kind"] == "real" and not i["stopped"])
    for label, code, tail in (
            ("unfit", 1, ["flagged real: undefined (0/0)", "without undecided: undefined (0/0)",
                          "not met: no real trials left to compute a flagged share"]),
            ("undecided", 0, ["flagged real: 0.000 (0/3)", "without undecided: undefined (0/0)",
                              "met: whole-stage-descriptions"]),
            ("fit", 0, ["flagged real: 0.000 (0/3)", "without undecided: 0.000 (0/3)",
                        "met: whole-stage-descriptions"])):
        got, report = page.answered({sampled: label}).decided()
        assert (got, report[-3:]) == (code, tail), label


def test_whole_order_floor_precedes_real_share_decision(control):
    """Too few real texts left is the only refusal then, whatever their share, and the only state more
    texts may cure; from enough texts on the share decides and the draw is over."""
    short = control.draw(100, stops=QUIET)
    code, report = short.decided()
    assert code == 1 and "flagged real: 0.053 (6/114) provisional" in report and report[-1] == SHORT.format(38)

    enough = short.draw(102, max_calls=6)
    assert enough.counts()[4:] == (6, 120) and enough.decided()[0] == 0
    assert enough.rows("items") == short.rows("items") and enough.judge.asked.total() == 6
    flagged = short.draw(102, stops={**QUIET, 100: STOP_ONCE})
    code, report = flagged.decided()
    assert code == 1 and report[-1] == "not met: flagged share 7/120 (0.058) is above 0.05"
    for finished in (enough, flagged):
        code, [reason] = finished.draw(103).check()
        assert code == 1 and "version 2" not in reason and "version 3: the control before it could not be" in reason

    both = control.draw(100, stops=QUIET, planted=(_finds(40), _finds(40)))
    code, report = both.decided()
    assert code == 1 and report[-1] == f"not met: {PLANTED_SHORT}; {SHORT.format(38).removeprefix('not met: ')}"
    code, [reason] = both.draw(102).check()
    assert code == 1 and "could not be enlarged" in reason and PLANTED_SHORT in reason

    none_left = control.draw(100, unfit=tuple(range(100)), drawn=(36, 2))
    code, report = none_left.decided()
    assert code == 1 and report[-3:] == ["flagged real: undefined (0/0) provisional",
                                         "without undecided: undefined (0/0)", SHORT.format(0)]

    without_floor = replace(control.draw(100), floor=None).check(replay=False)
    assert without_floor[0] == 0 and "flagged real: 0.035 (4/114)" in without_floor[1]


@pytest.mark.parametrize("kind", ["orders", "stage-descriptions"])
def test_whole_check_pools_planted_trials(control, descriptions, kind):
    """Planted trials of both kinds are one count against --min-found, taken before rounding; the share of
    a kind is information. A trial stopped on both answers is one find."""
    base = {"orders": control, "stage-descriptions": descriptions}[kind]
    for method, build in ((40, 41), (41, 40), (40, 40)):
        read = base.draw(102, planted=(_finds(method), _finds(build)))
        for one in (read, replace(read, floor=None)):
            code, report = one.decided()
            assert report[:3] == [f"found planted-method: {method}/45 ({method / 45:.3f})",
                                  f"found planted-how-built: {build}/45 ({build / 45:.3f})",
                                  f"found pooled: {method + build}/90 ({(method + build) / 90:.3f})"]
            met = method + build == 81
            assert code == (not met) and report[-1] == (f"met: whole-{kind}" if met else f"not met: {PLANTED_SHORT}")


def test_whole_measurement_distinguishes_unread_unasked_and_missing(control, descriptions):
    """A trial asked and not read stays counted against the rule, with no answer given to it; one never
    asked refuses the result until it is run again."""
    unread = (_finds(40), _finds(40, unread=2))
    for base in (control, descriptions):
        read = base.draw(102, planted=unread)
        code, report = read.decided()
        assert code == 1 and report[-1] == f"not met: {PLANTED_SHORT}"
        assert "unread planted: 2 of 90 trials (counted as stopped for real, as not found for planted)" in report
    for trials, stops, met in ((("fail", "pass", "pass"), 6, True), (("fail", "fail", "pass"), 7, False)):
        read = control.draw(102, stops={**STOPS, 101: trials})
        name, failed = read.real[101], trials.count("fail")
        code, report = read.decided()
        assert (code == 0) == met and f"flagged real: {stops / 120:.3f} ({stops}/120)" in report
        assert read.judge.asked[name] == 3 + failed
        [reading] = [r for r in read.result()["readings"] if r["id"] == name]
        assert reading["answers"] == [[], [], []] and reading["quotes"] == [[], [], []]
        assert reading["unread"] == [trial == "fail" for trial in trials]
        [card] = [item for item in read.rows("items") if item["id"] == name]
        assert (card["stopped"], card["answers"], card["quotes"], card["unread"]) == (True, [], [], failed)

    last = {**STOPS, 0: ("fail", "pass", "pass")}
    cut = control.draw(100, stops=last, max_calls=390)
    result = cut.result()
    assert (result["calls_used"], result["unasked"]) == (390, 1)
    asked, never = (next(r for r in result["readings"] if r["id"] == name)
                    for name in (cut.real[0], result["readings"][-1]["id"]))
    assert asked["unread"][0] is never["unread"][2] is True
    assert isinstance(asked["reasons"][0], str) and never["reasons"][2] is None
    grown = cut.draw(101, max_calls=4, stops={**STOPS, 100: ("fail", "fail", "pass")})
    assert (grown.result()["calls_used"], grown.result()["unasked"]) == (4, 2)
    for one, count in ((cut, 1), (grown, 2)):
        code, [reason] = one.check(replay=False)
        assert code == 1 and reason.startswith(f"not met: {count} trial(s) were never asked")


DAMAGES = {
    "another kind": (lambda r: r.update(kind="other"), "kind"),
    "another set": (lambda r: r.update(set_sha256="0" * 64), "digest"),
    "another run count": (lambda r: r.update(runs=2), "incomplete"),
    "no run count": (lambda r: r.pop("runs"), "None runs"),
    "a repeated row": (lambda r: r["readings"].append(r["readings"][0]), "two rows with one id"),
    "a missing row": (lambda r: r["readings"].pop(), "not of the rows"),
    "an extra row": (lambda r: r["readings"].append({**r["readings"][0], "id": "T999"}), "not of the rows"),
    "another row": (lambda r: r["readings"][0].update(id="T999"), "not of the rows"),
    "a row without an id": (lambda r: r["readings"][0].update(id=""), "without an id"),
    "another planted kind": (lambda r: r["readings"][-1].update(kind="planted-method"), "not of the rows"),
    "a missing trial": (lambda r: [r["readings"][0][k].pop() for k in ("stops", "unread")], "incomplete"),
    "a missing unread flag": (lambda r: r["readings"][0]["unread"].pop(), "incomplete"),
    "a missing part": (lambda r: r["readings"][0].pop("answers"), "incomplete"),
    "a number for a flag": (lambda r: r["readings"][0]["unread"].__setitem__(0, 0), "no reply gives"),
    "a stop without an answer": (lambda r: r["readings"][-1]["stops"].__setitem__(2, True), "no reply gives"),
    "an answer of an unread trial": (lambda r: r["readings"][0]["unread"].__setitem__(0, True), "no reply gives"),
    "a quote of an answer without one": (
        lambda r: [r["readings"][0][key].__setitem__(1, value) for key, value in
                   (("unconfirmed", True), ("quotes", [{"field": "goal", "quote": "a goal"}]))], "no reply gives"),
    "a wrong count of unasked trials": (lambda r: r.update(unasked=1), "never asked"),
    "no count of unasked trials": (lambda r: r.pop("unasked"), "never asked"),
}


def test_whole_carry_requires_compatible_origins(control, descriptions, commits):
    """Readings are carried only from a complete result of the same kind, set, run count and committed
    rule, whichever of its extensions they were read in; a refusal comes before any call."""
    first = control.draw(100, commit=commits.first)
    grown = first.built(101)
    code, text, _, judge = first.run(grown)
    assert code == 0 and judge.asked.total() == 3, text

    def refused(one, reason, set_path=grown, **how):
        code, text, _, judge = one.run(set_path, **how)
        assert code == 1 and reason in text and not judge.asked, (reason, text)

    for damage, reason in DAMAGES.values():
        refused(first.changed("results", damage), reason)
    refused(first, "was read 3 times", runs=2)
    refused(replace(first, kind="stage-descriptions"), "kind")
    for changed, reason in (({"frozen_changed": True}, "frozen files that differed"),
                            ({"frozen_changed": None}, "frozen files that differed"),
                            ({"commit": "0" * 40}, "cannot be compared")):
        refused(first.changed("results", lambda r: r.update(changed)), reason)

    second = first.draw(101)
    refused(first, "differ from", commit=commits.other)
    refused(second, "differ from", set_path=second.built(102), commit=commits.other)
    mixed = second.changed("results", lambda r: r.update(commits=[commits.other, commits.last]))
    refused(mixed, f"at {commits.other} differ from", set_path=second.built(102))
    rev = control.home / "rule.rev"
    rev.write_text(commits.last, encoding="utf-8")
    assert second.check("--rule-rev", rev, replay=False)[1][-1] == SHORT.format(39)
    code, [reason] = mixed.check("--rule-rev", rev, replay=False)
    assert code == 1 and f"at {commits.other} differ from" in reason

    (commits.repo / "scripts/agentctl/method_statement.py").write_text("an uncommitted rule", encoding="utf-8")
    refused(first, "the frozen files here differ")


def test_whole_check_requires_complete_rows_and_trials(control, descriptions):
    """A result that is not one complete reading of its set is refused before any share is computed."""
    for base in (control, descriptions):
        whole = base.draw(102)
        assert whole.decided()[0] == 0
        for name, (damage, reason) in DAMAGES.items():
            code, report = whole.changed("results", damage).check(replay=False)
            assert code == 1 and len(report) == 1 and reason in report[0], (name, report)

    def of_another_text(rows):
        rows[0].update(id="T999")

    for edit, reason in ((of_another_text, "not a text of the result"),
                         (lambda rows: rows.append(rows[0]), "two rows with one id"),
                         (lambda rows: rows[0].update(label="good"), "labelled one of")):
        code, [line] = whole.changed("reading", edit).check(replay=False)
        assert code == 1 and reason in line
    for empty in ({"readings": []}, {"readings": {}}, {"readings": None}):
        assert whole.changed("results", lambda r: r.update(empty)).check(replay=False) == (2, [])
    listed = whole._path("list.json")
    listed.write_text("[]", encoding="utf-8")
    assert whole.with_files(results=listed).check(replay=False) == (2, [])


def test_whole_items_rejects_stale_tasks_and_answers(control):
    """An answer holds for the text and the reading the person was shown. A text changed under its old id
    is read afresh, and its earlier task, with the answer to it, is refused."""
    first = control.draw(100)
    shown = first.real[0]

    def change(rows):
        next(row for row in rows if row["id"] == shown)["fields"]["goal"] = f"a changed goal of {shown}"

    moved = first.changed("set", change)
    code, text, results, judge = first.run(moved.last["set"])
    assert code == 0 and judge.asked == {shown: 3}, text
    page = ["whole-items", "--kind", "orders", "--set", moved.last["set"], "--results", results,
            "--out", first._path("items.jsonl")]
    code, text = _main(control.ev, [*page, "--carry-items", first.last["items"]])
    assert code == 1 and f"the earlier task(s) {shown} no longer show the text and the reading" in text
    code, text = _main(control.ev, [*page, "--passed", 2, "--planted", 2, "--seed", 5])
    assert code == 0, text
    code, text = _main(control.ev, ["whole-reading", "--kind", "orders", "--items", page[-1], "--answers",
                                    first.last["answers"], "--out", first._path("reading.jsonl"),
                                    "--digest-file", first._path("sha256")])
    assert code == 1 and "items_sha256 does not match" in text

    def refused(one, reason):
        code, report = one.check()
        assert code == 1 and len(report) == 1 and reason in report[0], (reason, report)

    grown = first.draw(102)
    assert grown.check()[0] == 0
    side_card = next(n for n, item in enumerate(grown.rows("items")) if item["quotes"])
    for name, edit, reason in (
            ("items", lambda rows: rows[0].update(text="another text"), "its items are not the tasks"),
            ("items", lambda rows: rows[side_card].update(quotes=[]), "its items are not the tasks"),
            ("items", lambda rows: rows.pop(), "its items are not the tasks"),
            ("answers", lambda rows: rows.pop(), "not one to each item"),
            ("answers", lambda rows: rows.append(rows[0]), "two rows with one id"),
            ("answers", lambda rows: rows.append({**rows[0], "item_id": "T999"}), "not one to each item"),
            ("answers", lambda rows: rows[0].update(item_id="T999"), "not one to each item"),
            ("answers", lambda rows: rows[0].update(items_sha256="0" * 64), "items_sha256 does not match")):
        refused(grown.changed(name, edit).witnessed(), reason)
    for name, edit in (("answers", lambda rows: rows[0].update(label="undecided")),
                       ("reading", lambda rows: rows[0].update(comment="another"))):
        refused(first.changed(name, edit).witnessed(), "its reading is not the one")

    def another_comment(rows):
        rows[0].update(comment="another")

    refused(first.changed("answers", another_comment).read(),
            "its return_receipt differs from the files in answers_sha256")
    earlier = grown.changed("answers", lambda rows: [another_comment([row]) for row in rows]).read().witnessed()
    refused(earlier, "keep every earlier row, reading and answer")


def test_whole_measurement_retains_nonblocking_remarks(ev, tmp_path):
    """A quote from outside the customer's fields stops nothing and stays beside the reading as a remark,
    as in an order review; a quote found nowhere is dropped."""
    remark = {"quote": "req 0", "verdict": "side_not_free", "reason": ""}
    replies = [_named(free=False, quotes=["req 0", "found nowhere"]), _named(free=False, quotes=["goal 0", "req 0"]),
               _named(free=False, quotes=["found nowhere"])]
    result, _ = _run(ev, tmp_path, _candidates_file(tmp_path, 1), replies, runs=3)
    [reading] = result["readings"]
    assert reading["remarks"] == [[remark], [remark], []]
    assert reading["stops"] == [False, True, False]
    assert reading["unconfirmed"] == [True, False, True]


@pytest.mark.parametrize("kind", ["orders", "stage-descriptions"])
def test_whole_evidence_binds_unshown_trials_before_sampling(control, descriptions, kind):
    """The run's receipt holds every trial, shown to the person or not, from before the page was drawn: a
    result changed later is refused though its page, answers and reading are the same."""
    base = {"orders": control, "stage-descriptions": descriptions}[kind]
    read = base.draw(102, planted=(_finds(40), _finds(40)))
    assert read.check()[1][-1] == f"not met: {PLANTED_SHORT}"
    shown = {item["id"] for item in read.rows("items")}

    def one_more_find(result):
        missed = next(r for r in result["readings"] if r["kind"] != "real" and r["id"] not in shown and False in r["stops"])
        place = missed["stops"].index(False)
        missed["stops"][place], missed["answers"][place] = True, ["verdict"]

    better = read.changed("results", one_more_find)
    page = better._path("items.jsonl")
    better._do("whole-items", "--kind", kind, "--set", better.last["set"], "--results", better.last["results"],
               "--passed", 2, "--planted", 2, "--seed", 5, "--out", page)
    assert page.read_bytes() == read.last["items"].read_bytes()
    assert better.check(replay=False)[0] == 0
    assert better.check() == (1, ["not met: version 1: its run_receipt differs from the files in results_sha256"])
    code, [reason] = better.check(evidence=read.evidence())
    assert code == 1 and "--results is not the results of the last version" in reason
    assert base.draw(102).check()[0] == 0

    replaced = better.witnessed()
    assert replaced.check()[0] == 0
    issued, held = (read.ev.sha256_file(one.last["run_receipt"]) for one in (read, replaced))
    assert issued != held

    for receipt in ("run_receipt", "presentation_receipt", "return_receipt"):
        met = base.draw(102)
        manifest = met.evidence()
        met.last[receipt].unlink()
        code, [reason] = met.check(evidence=manifest)
        assert code == 1 and f"its {receipt} is missing or is not the file recorded" in reason


def test_whole_evidence_binds_every_enlargement(control):
    """Each version names the one before it and keeps it; a changed earlier result, a late receipt or a
    version left out breaks the history, and an unchanged chain passes."""
    chain = control.draw(100).draw(101).draw(102)
    assert chain.check()[0] == 0

    def refused(one, reason):
        code, report = one.check()
        assert code == 1 and len(report) == 1 and reason in report[0], (reason, report)

    def other_reason(result):
        result["readings"][-1]["reasons"][0] = "another reason"

    refused(chain.changed("results", other_reason, version=0), "version 1: its run_receipt differs")
    refused(chain.changed("results", lambda r: r.update(frozen_changed=True), version=0),
            "frozen files that differed from its commit")
    refused(chain.changed("results", lambda r: r.update(commit="0" * 40), version=0), "cannot be compared")
    refused(replace(chain, versions=chain.versions[1:]), "version 1: it does not name the result before it")
    refused(replace(chain, versions=(chain.versions[0], chain.versions[2])), "version 2: it does not name the result")
    for receipt, late, reason in (
            ("run_receipt", "2026-01-09T00:00:00+00:00", "its presentation_receipt is not in order"),
            ("return_receipt", "2026-01-01T00:00:00+00:00", "its return_receipt is not in order"),
            ("presentation_receipt", "2026-01-03T01:00:00", "its presentation_receipt gives no time with a zone"),
            ("presentation_receipt", None, "its presentation_receipt gives no time with a zone")):
        refused(chain.changed(receipt, lambda data: data.update(at=late)), f"version 3: {reason}")
    assert _main(control.ev, [a for a in chain.argv() if a not in ("--seed", 5)]) == (2, "")


def test_whole_comment_with_unicode_line_separators_is_read_back(control):
    """A person's comment may hold characters that Unicode calls line breaks; the row stays one line."""
    comment = "a\u2028b\u2029c\u0085d"
    read = control.draw(102).changed("answers", lambda rows: rows[0].update(comment=comment)).read().witnessed()
    assert comment in read.last["reading"].read_text(encoding="utf-8")
    assert read.decided()[0] == 0


def test_whole_evidence_of_a_page_without_tasks(control):
    """Orders none of which was stopped, with no sample asked for, give an empty page, which is a valid
    history."""
    empty = control.draw(100, stops={}, drawn=(0, 0))
    assert empty.rows("items") == [] and empty.rows("reading") == []
    assert empty.decided()[0] == 0


FIXTURE = Path(__file__).parent / "fixtures" / "whole_text_eval"
FIXTURE_REPORT = """\
found planted-method: {method}
found planted-how-built: {build}
found pooled: {pooled}
unread real: 0 of 3 trials (counted as stopped for real, as not found for planted)
stops real: verdict 0, customer_side 0 of 3 trials
unconfirmed customer side real: 0 of 3 trials
unread planted: 0 of 3 trials (counted as stopped for real, as not found for planted)
stops planted: verdict {found}, customer_side 0 of 3 trials
unconfirmed customer side planted: 0 of 3 trials
"""


def _fixture_check(results=FIXTURE / "results.json", texts=FIXTURE / "texts.jsonl", *, min_found="0.90",
                   max_flagged="0.05", min_planted="3", extra=()):
    done = subprocess.run(
        [sys.executable, str(Path(__file__).parents[1] / "method-statement-eval.py"), "check", "--kind",
         "whole-orders", "--results", str(results), "--set", str(texts), "--reading", str(FIXTURE / "reading.jsonl"),
         "--min-found", min_found, "--max-flagged", max_flagged, "--min-runs", "1", "--min-real", "3",
         "--min-planted", min_planted, *extra], capture_output=True, text=True, timeout=60)
    assert done.stderr == ""
    return done.returncode, done.stdout


@pytest.mark.parametrize("missed, method, build", [("EX-1", "1/2 (0.500)", "1/1 (1.000)"),
                                                   ("EX-6", "2/2 (1.000)", "0/1 (0.000)")])
def test_command_prints_the_report_before_one_refusal(tmp_path, missed, method, build):
    result = json.loads((FIXTURE / "results.json").read_text(encoding="utf-8"))
    [reading] = [r for r in result["readings"] if r["id"] == missed]
    reading.update(stops=[False], answers=[[]])
    changed = tmp_path / "miss.json"
    changed.write_text(json.dumps(result), encoding="utf-8")
    assert _fixture_check(changed) == (1, FIXTURE_REPORT.format(
        method=method, build=build, pooled="2/3 (0.667)", found=2) + """\
flagged real: 0.000 (0/3)
without undecided: 0.000 (0/3)
not met: found share of pooled planted trials 2/3 (0.667) is below 0.9
""")


def test_command_refuses_a_changed_set_with_the_reason_alone(tmp_path):
    before = (FIXTURE / "texts.jsonl").read_text(encoding="utf-8")
    said, turned = "a subscriber gets the newsletter once, not twice", "a subscriber gets the newsletter twice, not once"
    assert before.count(said) == 1
    changed = tmp_path / "texts.jsonl"
    changed.write_text(before.replace(said, turned), encoding="utf-8")
    recorded, actual = (hashlib.sha256(path.read_bytes()).hexdigest() for path in (FIXTURE / "texts.jsonl", changed))
    assert _fixture_check(texts=changed) == (
        1, f"not met: the result's recorded set digest {recorded} is not the sha256 {actual} of {changed}\n")


def test_command_marks_a_share_short_of_texts_as_provisional():
    def with_floor(floor):
        return _fixture_check(min_found="0", max_flagged="1", min_planted="2", extra=(
            "--set-digest-file", str(FIXTURE / "sets.sha256"), "--min-fit-real", floor))

    report = FIXTURE_REPORT.format(method="2/2 (1.000)", build="1/1 (1.000)", pooled="3/3 (1.000)", found=3)
    assert with_floor("99") == (1, report + """\
fit real texts: 3 (min 99)
flagged real: 0.000 (0/3) provisional
without undecided: 0.000 (0/3)
not met: 3 real texts left after the unfit ones, fewer than --min-fit-real 99
""")
    assert with_floor("1") == (0, report + """\
fit real texts: 3 (min 1)
flagged real: 0.000 (0/3)
without undecided: 0.000 (0/3)
met: whole-orders
""")


def test_whole_items_shows_stop_answer_and_quotes(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 2)
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(_whole_result("orders", [
        {"id": "T0", "kind": "real", "stops": [True, True], "unread": [False, False],
         "answers": [["customer_side"], ["verdict", "customer_side"]],
         "quotes": [[{"field": "goal", "quote": "goal 0"}], [{"field": "goal", "quote": "goal 0"}]]},
        {"id": "T1", "kind": "real", "stops": [False, False], "unread": [False, False]},
    ], set_sha=ev.sha256_file(candidates))), encoding="utf-8")
    out = tmp_path / "items.jsonl"

    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", results_path,
                            "--passed", "0", "--planted", "0", "--seed", "1", "--out", out])

    assert code == 0, text
    [item] = _lines(out)
    assert item["answers"] == ["customer_side", "verdict"]
    assert item["quotes"] == [{"field": "goal", "quote": "goal 0"}]
