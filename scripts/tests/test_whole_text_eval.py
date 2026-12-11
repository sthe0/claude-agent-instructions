"""The whole-text judge's own evaluation: `whole-collect`, `whole-build`, `whole-run`, `whole-items`,
`whole-reading` and `check --kind whole-orders|whole-stage-descriptions` in method-statement-eval.py.

Every plan/order/stage fixture here is invented and written as a raw TOML string; the judge is a stub
runner queuing replies by call count.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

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
    expected = {s.label: s.text for s in M.order_statements(order, ()) if s.place == M.CUSTOMER_SIDE}
    assert rows[0]["fields"] == expected
