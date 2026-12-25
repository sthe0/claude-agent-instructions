"""Tests for temporal-frontmatter emission in record-experience.py.

Adding a context records an edit. Only explicit verification renews a check.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


def _load():
    path = SCRIPTS_DIR / "record-experience.py"
    spec = importlib.util.spec_from_file_location("record_experience", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


re_mod = _load()


def test_monthly_additions_preserve_curated_sections(tmp_path, monkeypatch):
    curated = "# Experience\n\n## Scope\n\n- [Check the order.](2026-05-01-check.md)\n"
    index = tmp_path / "MEMORY.md"
    index.write_text(curated)
    monkeypatch.setattr(re_mod.edit_ledger, "stamp", lambda *a, **kw: None)
    for date in ("2026-05-02", "2026-06-01", "2026-06-02"):
        re_mod.update_subindex(tmp_path, date, "Incident", f"{date}-case.md", "Check scope.")
    text = index.read_text()
    assert text.startswith(curated)
    assert text.count("## 2026-06") == text.count("## 2026-05") == 1
    assert text.index("2026-06-02-case") < text.index("2026-06-01-case") < text.index("2026-05-02-case")
    assert text.count("- [Check scope.]") == 3


def test_frontmatter_emits_both_dates():
    fm = re_mod.frontmatter("n", "d", "ok", None, None, None, "2026-06-29")
    assert "created: 2026-06-29" in fm
    assert "last_modified: 2026-06-29" in fm
    assert "last_verified: 2026-06-29" in fm


def test_standalone_body_carries_dates():
    a = SimpleNamespace(
        date="2026-06-29", slug="s", title="T", description="d", confirmed_by="ok",
        refs=None, plan_file=None, difficulty="x", order="o", criterion="c",
        context_label="L", context_where="W", plan="P", cost=None, self_critique=None,
    )
    body = re_mod.standalone_body(a)
    assert "created: 2026-06-29" in body
    assert "last_verified: 2026-06-29" in body


def test_set_fm_field_replaces_existing():
    text = "---\nname: x\nlast_verified: 2026-01-01\n---\nbody\n"
    out = re_mod.set_fm_field(text, "last_verified", "2026-06-29")
    assert "last_verified: 2026-06-29" in out
    assert "2026-01-01" not in out


def test_set_fm_field_appends_when_absent():
    text = "---\nname: x\n---\nbody\n"
    out = re_mod.set_fm_field(text, "created", "2026-06-29")
    assert "created: 2026-06-29" in out
    assert out.endswith("body\n")


def test_set_last_verified_mode(tmp_path):
    leaf = tmp_path / "leaf.md"
    leaf.write_text("---\nname: x\ncreated: 2026-06-01\nlast_verified: 2026-06-01\n---\nbody\n",
                    encoding="utf-8")
    re_mod.cmd_set_last_verified(SimpleNamespace(leaf=str(leaf), date="2026-06-29"))
    text = leaf.read_text(encoding="utf-8")
    assert "last_verified: 2026-06-29" in text
    assert "created: 2026-06-01" in text  # created untouched


def test_extend_marks_legacy_check_unknown(tmp_path):
    # A legacy leaf predating the contract: no created/last_verified.
    leaf = tmp_path / "leaf.md"
    leaf.write_text(
        "---\nname: x\nschema: difficulty/v1\n---\n\n# T\n\n## Contexts\n\n### 2026-01-01 — old\n",
        encoding="utf-8")
    a = SimpleNamespace(
        leaf=str(leaf), date="2026-06-29", context_label="new", context_where="W",
        plan="P", common=None, variations=None,
    )
    re_mod.cmd_extend(a)
    text = leaf.read_text(encoding="utf-8")
    assert "created: 2026-06-29" in text
    assert "last_verified: unverified" in text
    assert "last_modified: 2026-06-29" in text


def test_examples_and_reverification_are_separate_events(tmp_path):
    leaf = tmp_path / "leaf.md"
    leaf.write_text("---\nname: t\ncreated: 2026-01-01\nlast_verified: 2026-02-01\n---\n"
                    "## Contexts\n\n### 2026-01-01 — first\n")
    for date in ("2026-10-01", "2026-09-01"):
        a = SimpleNamespace(leaf=str(leaf), date=date, context_label=date, context_where="W",
                            plan="P", common=None, variations=None)
        assert re_mod.cmd_extend(a) == 0
        assert "last_verified: 2026-02-01" in leaf.read_text()
        assert "last_modified: 2026-10-01" in leaf.read_text()
    a.date = "2026-11-01"
    assert re_mod.cmd_set_last_verified(a) == 0
    expected = leaf.read_text()
    assert "last_verified: 2026-11-01" in expected
    assert "last_modified: 2026-10-01" in expected
    for a.date in ("2025-09-01", "not-a-date"):
        with pytest.raises(SystemExit):
            re_mod.cmd_set_last_verified(a)
        assert leaf.read_text() == expected


def _record(kind, project, description, *extra):
    args = [kind, "--scope", "project", "--project-dir", str(project), "--date", "2026-10-12",
            "--slug", "case", "--title", "An old incident", "--description", description,
            "--confirmed-by", 'user said "done"', "--difficulty", "the original difficulty",
            "--order", "resolve", "--criterion", "works", "--context-where", "here", "--plan", "done"]
    if kind == "ticket":
        args += ["--ticket", "DEMO-1"]
    return re_mod.build_parser().parse_args([*args, *extra])


@pytest.mark.parametrize("kind", ["new", "ticket"])
def test_discovery_uses_the_case_and_shows_only_current_advice(kind, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(re_mod.edit_ledger, "stamp", lambda *a, **k: None)
    monkeypatch.setattr(re_mod, "ledger_record", lambda *a, **k: None)
    description = 'old incident: "redwood" # ' + "evidence " * 22
    advice = 'Check the "current" path before retrying.'
    record = _record(kind, tmp_path, description, "--guidance", advice)
    assert record.func(record) == 0
    root = re_mod.experience_dir("project", str(tmp_path))
    leaf = root / "2026-10-12-case.md"
    fm = re_mod.leaf_forms.frontmatter_of(leaf.read_text())
    assert re_mod.leaf_forms.field(fm, "guidance") == advice
    assert re_mod.leaf_forms.field(fm, "description") == description
    if kind == "ticket":
        assert "Related ticket:" in leaf.read_text()
        assert "Full structured record" not in leaf.read_text()
    index = (root / "MEMORY.md").read_text()
    assert f"- [{advice}]({leaf.name})" in index and "redwood" not in index
    capsys.readouterr()
    search = re_mod.build_parser().parse_args(
        ["search", "--scope", "project", "--project-dir", str(tmp_path), "redwood"])
    assert re_mod.cmd_search(search) == 0
    shown = capsys.readouterr().out
    assert leaf.name in shown and advice in shown and "redwood" not in shown


def test_ticket_reference_preserves_key_when_url_omits_it(tmp_path):
    record = _record("ticket", tmp_path, "Check the issue.", "--ticket-url", "https://example.org/view/13")
    text = re_mod.ticket_leaf_body(record).split("\n---\n", 1)[1]
    assert record.ticket in text and record.ticket_url in text
    assert "in the ticket:" not in text


@pytest.mark.parametrize("kind", ["new", "ticket"])
@pytest.mark.parametrize("extra", [[], ["--guidance", "too\nlong"], ["--guidance", " "],
                                    ["--guidance", "x" * 161], ["--date", "2026-02-31"]])
def test_bad_advice_or_dates_are_rejected_before_writing(kind, tmp_path, extra):
    record = _record(kind, tmp_path, "x" * 161, *extra)
    with pytest.raises(SystemExit, match="guidance|invalid record date"):
        record.func(record)
    assert not list(tmp_path.iterdir())


def test_short_description_can_also_be_the_advice(tmp_path):
    record = _record("new", tmp_path, "x" * 160)
    assert re_mod.pointer_advice(record) == "x" * 160
