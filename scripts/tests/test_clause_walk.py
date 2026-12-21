"""Unit coverage for clause_walk.py's own pure logic: the coverage check against
c_a8's declared clause ids, the assertion-shaped-failure classifier, and
apply_mutation's unique-match requirement and revert data."""
from __future__ import annotations

from opencode_probe import clause_walk
from opencode_probe.adapter import c_a8


def test_check_coverage_passes_when_set_ids_match_declared_exactly():
    declared = clause_walk.declared_clause_ids()
    clauses = [{"id": cid} for cid in declared]
    ok, missing, extra = clause_walk.check_coverage(clauses)
    assert ok is True
    assert missing == set()
    assert extra == set()


def test_check_coverage_reports_missing_and_extra_ids():
    declared = clause_walk.declared_clause_ids()
    some_id = next(iter(declared))
    clauses = [{"id": cid} for cid in declared if cid != some_id]
    clauses.append({"id": "not-a-real-clause"})
    ok, missing, extra = clause_walk.check_coverage(clauses)
    assert ok is False
    assert missing == {some_id}
    assert extra == {"not-a-real-clause"}


def test_declared_clause_ids_includes_d9_and_every_property_clause():
    declared = clause_walk.declared_clause_ids()
    assert c_a8.D9_CLAUSE_ID in declared
    for clauses in c_a8.PROPERTY_CLAUSES.values():
        for cid in clauses:
            assert cid in declared


def test_is_assertion_failure_true_for_traceback_assert_line():
    output = (
        "scripts/tests/test_x.py::test_y FAILED\n"
        "E       AssertionError: assert True is False\n"
    )
    assert clause_walk.is_assertion_failure(output) is True


def test_is_assertion_failure_true_for_failed_summary_assert_line():
    output = "FAILED scripts/tests/test_x.py::test_y - AssertionError: assert 1 == 2\n"
    assert clause_walk.is_assertion_failure(output) is True


def test_is_assertion_failure_false_for_other_exception():
    output = (
        "scripts/tests/test_x.py::test_y FAILED\n"
        "E       KeyError: 'missing'\n"
    )
    assert clause_walk.is_assertion_failure(output) is False


def test_is_assertion_failure_false_for_pytest_raises_did_not_raise():
    output = (
        "FAILED scripts/tests/test_x.py::test_y - Failed: DID NOT RAISE "
        "<class 'ValueError'>\n"
    )
    assert clause_walk.is_assertion_failure(output) is False


def test_apply_mutation_requires_exactly_one_match(tmp_path, monkeypatch):
    target = tmp_path / "subject.py"
    target.write_text("def f():\n    return True\n", encoding="utf-8")
    monkeypatch.setattr(clause_walk.core, "REPO_ROOT", tmp_path)

    entry_absent = {"id": "c.absent", "file": "subject.py", "search": "return False", "replace": "return True"}
    try:
        clause_walk.apply_mutation(entry_absent)
        raised = False
    except SystemExit:
        raised = True
    assert raised is True
    assert target.read_text(encoding="utf-8") == "def f():\n    return True\n"

    entry_dup = {"id": "c.dup", "file": "subject.py", "search": "return", "replace": "pass  #"}
    target.write_text("def f():\n    return True\nreturn True\n", encoding="utf-8")
    try:
        clause_walk.apply_mutation(entry_dup)
        raised = False
    except SystemExit:
        raised = True
    assert raised is True


def test_apply_mutation_writes_replacement_and_returns_original_for_revert(tmp_path, monkeypatch):
    target = tmp_path / "subject.py"
    original_text = "def f():\n    return True\n"
    target.write_text(original_text, encoding="utf-8")
    monkeypatch.setattr(clause_walk.core, "REPO_ROOT", tmp_path)

    entry = {"id": "c.one", "file": "subject.py", "search": "return True", "replace": "return False"}
    path, original = clause_walk.apply_mutation(entry)

    assert path == target
    assert original == original_text
    assert target.read_text(encoding="utf-8") == "def f():\n    return False\n"

    path.write_text(original, encoding="utf-8")
    assert target.read_text(encoding="utf-8") == original_text
