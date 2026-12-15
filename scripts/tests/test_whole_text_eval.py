"""The whole-text judge's own evaluation: `whole-collect`, `whole-build`, `whole-run`, `whole-items`,
`whole-reading` and `check --kind whole-orders|whole-stage-descriptions` in method-statement-eval.py.

Every plan/order/stage fixture here is invented and written as a raw TOML string; the judge is a stub
runner queuing replies by call count.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]


@pytest.fixture
def ev():
    spec = importlib.util.spec_from_file_location("method_statement_eval", SCRIPTS / "method-statement-eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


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
    results = {
        "kind": "orders",
        "readings": [
            {"id": rows[0]["id"], "stops": [True]},
            {"id": rows[1]["id"], "stops": [False, True]},
            {"id": rows[2]["id"], "stops": [False]},
            {"id": rows[3]["id"], "stops": [False]},
        ],
    }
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
    return {"kind": kind, "set_name": set_name, "set_sha256": set_sha, "commit": commit, "runs": 2,
            "max_calls": 100, "calls_used": 100, "readings": readings}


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


def test_check_whole_rule_rev_red_and_green(ev, tmp_path):
    results_path = tmp_path / "results.json"
    real_commit = ev.head_commit()
    result = _whole_result("orders", [
        {"id": "R0", "kind": "real", "stops": [False], "unread": [False]},
        {"id": "P0", "kind": "planted-method", "stops": [True], "unread": [False]},
    ], commit=real_commit)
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


def test_whole_pipeline_in_stage_14_spellings(ev, tmp_path, monkeypatch):
    """whole-collect, whole-build, whole-run, whole-items, whole-reading and check --kind whole-orders,
    run from the working directory with relative names, a stubbed judge, and the real commit for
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


def _run(ev, tmp_path, candidates, replies, runs=1, name="results.json", extra=()):
    runner = QueueRunner(replies)
    out = tmp_path / name
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", candidates, "--runs", runs,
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


def test_measure_and_review_name_the_same_side_labels(ev, tmp_path, monkeypatch):
    """The measure asks the second answer about the same fields, under the same labels, as the order
    review: the step, missing and product of a new-form order."""
    from agentctl import method_statement as M

    order = _new_form_order()
    review_side = M.side_of(M.CUSTOMER_SIDE, {s.label: s.text for s in M.customer_side_whole_statements(order, ())})
    review = QueueRunner([_named()])
    monkeypatch.setattr(M, "cache_dir", lambda: tmp_path / "cache")
    M.site_whole_findings("customer side", M.CUSTOMER_SIDE, M.order_whole_text(order),
                          conditions=M.order_conditions_text(order), side=review_side, runner=review)
    _, measure = _run(ev, tmp_path, _new_form_candidates(ev, tmp_path), [_named()])

    assert list(review_side) == ["customer side step", "customer side missing", "customer side product"]
    assert review.prompts == measure.prompts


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


def test_whole_run_carry_asks_only_added_rows(ev, tmp_path):
    """A row equal to one of the carried set keeps its reading and is not asked; only the added rows
    are, and --max-calls bounds them alone. A carried result of another set is refused."""
    first_set = _candidates_file(tmp_path, 2, name="first.jsonl")
    first, _ = _run(ev, tmp_path, first_set, [_named(), _named()], name="first.json")
    first["unasked"] = 1
    (tmp_path / "first.json").write_text(json.dumps(first), encoding="utf-8")

    rows = _lines(first_set)
    rows[1]["fields"]["goal"] = "a changed goal"
    rows.append({**rows[0], "id": "T9", "task": "T9", "source": "T9"})
    second_set = _write_lines(tmp_path / "second.jsonl", rows)
    runner = QueueRunner([_named(free=False, quotes=["a changed goal"]), _named()])
    out = tmp_path / "second.json"
    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", second_set, "--runs", "1", "--max-calls", "2",
                            "--out", out, "--commit", "def5678", "--carry-results", tmp_path / "first.json",
                            "--carry-set", first_set], runner=runner)

    assert code == 0, text
    assert runner.calls == 2
    second = json.loads(out.read_text(encoding="utf-8"))
    assert second["readings"][0] == first["readings"][0]
    assert second["readings"][1]["answers"] == [["customer_side"]]
    assert (second["commit"], second["carried_commit"]) == ("def5678", "abc1234")
    assert second["unasked"] == 1

    code, text = _main(ev, ["whole-run", "--kind", "orders", "--set", second_set, "--runs", "1", "--max-calls", "2",
                            "--out", tmp_path / "third.json", "--commit", "def5678",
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
    first_results = tmp_path / "first.json"
    first_results.write_text(json.dumps(_whole_result("orders", readings)), encoding="utf-8")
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
    second_results.write_text(json.dumps(_whole_result("orders", readings)), encoding="utf-8")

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


def test_whole_items_shows_stop_answer_and_quotes(ev, tmp_path):
    candidates = _candidates_file(tmp_path, 2)
    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps(_whole_result("orders", [
        {"id": "T0", "kind": "real", "stops": [True, True], "unread": [False, False],
         "answers": [["customer_side"], ["verdict", "customer_side"]],
         "quotes": [[{"field": "goal", "quote": "goal 0"}], [{"field": "goal", "quote": "goal 0"}]]},
        {"id": "T1", "kind": "real", "stops": [False, False], "unread": [False, False]},
    ])), encoding="utf-8")
    out = tmp_path / "items.jsonl"

    code, text = _main(ev, ["whole-items", "--kind", "orders", "--set", candidates, "--results", results_path,
                            "--passed", "0", "--planted", "0", "--seed", "1", "--out", out])

    assert code == 0, text
    [item] = _lines(out)
    assert item["answers"] == ["customer_side", "verdict"]
    assert item["quotes"] == [{"field": "goal", "quote": "goal 0"}]
