"""Coverage for clause_walk.py: the coverage check against c_a8's declared clause ids, the
assertion-shaped-failure classifier, apply_mutation's unique-match requirement and revert data, and
the walk itself over a throwaway Git tree."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from opencode_probe import clause_walk
from opencode_probe.adapter import c_a8

SUBJECT = "def verdict():\n    return True\n"
NODE = "test_subject.py::test_verdict"
ONE_ASSERT = "import subject\n\n\ndef test_verdict():\n    assert subject.verdict() is True\n"


def _walked_repo(tmp_path, monkeypatch, test_body):
    """A tracked subject and its test, a one-clause set breaking the subject, and the walker pointed
    at them."""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "subject.py").write_text(SUBJECT, encoding="utf-8")
    (root / "test_subject.py").write_text(test_body, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "subject.py", "test_subject.py"], check=True)
    clause_set = tmp_path / "set.toml"
    clause_set.write_text('[[clause]]\nid = "c.one"\nfile = "subject.py"\nsearch = "return True"\n'
                          f'replace = "return False"\nnodes = ["{NODE}"]\n', encoding="utf-8")
    monkeypatch.setattr(clause_walk.core, "REPO_ROOT", root)
    return root, clause_set


def _walk(monkeypatch, clause_set, report, *flags):
    monkeypatch.setattr(sys, "argv", ["clause_walk.py", "--set", str(clause_set), "--assertion-only",
                                      "--report", str(report), *flags])
    return clause_walk.main()


def test_clause_walk_never_writes_to_the_source_tree(tmp_path, monkeypatch):
    log, source = tmp_path / "seen.jsonl", tmp_path / "repo" / "subject.py"
    body = f"""import json
import pathlib

import subject


def test_verdict():
    seen = {{"source": pathlib.Path({str(source)!r}).read_text(), "here": pathlib.Path("subject.py").read_text(),
            "cwd": str(pathlib.Path.cwd()), "untracked": pathlib.Path("untracked.txt").exists()}}
    with pathlib.Path({str(log)!r}).open("a") as handle:
        handle.write(json.dumps(seen) + "\\n")
    assert subject.verdict() is True
"""
    root, clause_set = _walked_repo(tmp_path, monkeypatch, body)
    working = SUBJECT + "# edited since it was staged\n"
    source.write_text(working, encoding="utf-8")
    (root / "untracked.txt").write_text("not tracked\n", encoding="utf-8")
    written_at = source.stat().st_mtime_ns

    _walk(monkeypatch, clause_set, tmp_path / "report.md")

    baseline, mutated = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert source.stat().st_mtime_ns == written_at
    assert baseline["source"] == mutated["source"] == working
    assert baseline["here"] == working
    assert mutated["here"] == working.replace("return True", "return False")
    assert not baseline["untracked"]
    assert baseline["cwd"] != str(root) and not Path(baseline["cwd"]).exists()


def test_clause_walk_compares_fresh_evidence_without_republishing(tmp_path, monkeypatch):
    body = ("import time\n\nimport subject\n\n\ndef test_verdict():\n"
            "    assert subject.verdict() is True, f'ran at {time.time_ns()}'\n")
    _, clause_set = _walked_repo(tmp_path, monkeypatch, body)
    report = tmp_path / "report.md"

    assert _walk(monkeypatch, clause_set, report) == 1
    assert not report.exists()

    assert _walk(monkeypatch, clause_set, report, "--write-report") == 0
    published = report.read_text(encoding="utf-8")
    assert "test_subject.py::test_verdict\nassert subject.verdict() is True" in published
    assert "ran at" not in published

    written_at = report.stat().st_mtime_ns
    assert _walk(monkeypatch, clause_set, report) == 0
    assert report.stat().st_mtime_ns == written_at

    report.write_text(published + "stale\n", encoding="utf-8")
    assert _walk(monkeypatch, clause_set, report) == 1
    assert report.read_text(encoding="utf-8") == published + "stale\n"


def test_clause_walk_rejects_an_ambiguous_assertion(tmp_path, monkeypatch, capsys):
    root, clause_set = _walked_repo(tmp_path, monkeypatch, ONE_ASSERT + "    assert subject.verdict() is True\n")
    report = tmp_path / "report.md"

    assert _walk(monkeypatch, clause_set, report) == 1
    assert "c.one: the assertion that fired matches more than one place" in capsys.readouterr().err

    same_text_elsewhere = ONE_ASSERT + "\n\ndef test_other():\n    assert subject.verdict() is True\n"
    (root / "test_subject.py").write_text(same_text_elsewhere, encoding="utf-8")
    assert _walk(monkeypatch, clause_set, report, "--write-report") == 0


def test_clause_walk_rejects_an_assertion_fired_outside_the_named_test(tmp_path, monkeypatch, capsys):
    root, clause_set = _walked_repo(tmp_path, monkeypatch, ONE_ASSERT)
    guarded = "def answer():\n    return True\n\n\ndef verdict():\n    assert answer() is True\n    return True\n"
    (root / "subject.py").write_text(guarded, encoding="utf-8")
    clause_set.write_text(clause_set.read_text(encoding="utf-8").replace(
        'search = "return True"', 'search = "def answer():\\n    return True"').replace(
        'replace = "return False"', 'replace = "def answer():\\n    return False"'), encoding="utf-8")

    assert _walk(monkeypatch, clause_set, tmp_path / "report.md", "--write-report") == 1
    assert "c.one: the assertion that fired is not in the named test's file: subject.py" in capsys.readouterr().err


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


def test_apply_mutation_requires_exactly_one_match(tmp_path):
    target = tmp_path / "subject.py"
    target.write_text("def f():\n    return True\n", encoding="utf-8")

    entry_absent = {"id": "c.absent", "file": "subject.py", "search": "return False", "replace": "return True"}
    try:
        clause_walk.apply_mutation(entry_absent, tmp_path)
        raised = False
    except SystemExit:
        raised = True
    assert raised is True
    assert target.read_text(encoding="utf-8") == "def f():\n    return True\n"

    entry_dup = {"id": "c.dup", "file": "subject.py", "search": "return", "replace": "pass  #"}
    target.write_text("def f():\n    return True\nreturn True\n", encoding="utf-8")
    try:
        clause_walk.apply_mutation(entry_dup, tmp_path)
        raised = False
    except SystemExit:
        raised = True
    assert raised is True


def test_apply_mutation_writes_replacement_and_returns_original_for_revert(tmp_path):
    target = tmp_path / "subject.py"
    original_text = "def f():\n    return True\n"
    target.write_text(original_text, encoding="utf-8")

    entry = {"id": "c.one", "file": "subject.py", "search": "return True", "replace": "return False"}
    path, original = clause_walk.apply_mutation(entry, tmp_path)

    assert path == target
    assert original == original_text
    assert target.read_text(encoding="utf-8") == "def f():\n    return False\n"

    path.write_text(original, encoding="utf-8")
    assert target.read_text(encoding="utf-8") == original_text
