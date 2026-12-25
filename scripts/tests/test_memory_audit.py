"""Age comes from checks. The index is a graph, including cycles between sub-indexes."""
from __future__ import annotations

import datetime as dt
import runpy
from pathlib import Path

audit = runpy.run_path(str(Path(__file__).parents[1] / "memory-audit.py"))


def test_nested_project_indexes_ignore_examples_and_report_real_orphans(tmp_path, capsys):
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "ok.md").write_text("ok")
    (tmp_path / "MEMORY.md").write_text("[one](a/MEMORY.md)\n<!-- [template](missing.md) -->\n")
    (tmp_path / "a/MEMORY.md").write_text("[leaf](ok.md#example) [two](../b/MEMORY.md)\n")
    (tmp_path / "b/MEMORY.md").write_text("[leaf](ok.md) [one](../a/MEMORY.md) [broken](gone.md)")
    (tmp_path / "orphan.md").write_text("missing link")
    audit["audit_memory"](tmp_path, 180, "project", True, False, False, True)
    out = capsys.readouterr().out
    assert "leaves on disk: 3" in out and "ORPHAN leaves (on disk, not in MEMORY.md): 1" in out
    assert "orphan.md" in out and "b/gone.md" in out
    assert "ok.md" not in out and "missing.md" not in out


def test_stale_uses_check_date_instead_of_checkout_or_edit_date(tmp_path, capsys):
    today = dt.date.today()
    for name, date in (("old", today - dt.timedelta(days=181)), ("unknown", "unverified"),
                       ("boundary", today - dt.timedelta(days=180))):
        (tmp_path / (name + ".md")).write_text(
            f"---\nlast_verified: {date}\nlast_modified: {today}\nmetadata:\n  last_verified: {today}\n---\n")
    audit["audit_memory"](tmp_path, 180, "global", False, False, True, False)
    out = capsys.readouterr().out
    assert "181d  old.md" in out and "unknown.md" in out and "boundary.md" not in out
    assert "CHECK NEEDED" in out
