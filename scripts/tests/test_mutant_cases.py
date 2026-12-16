"""The negative control has to fail in exactly the requested test call."""
from pathlib import Path

import pytest

from mutant_cases import check_report


@pytest.mark.parametrize("body", [
    "", "<testcase classname='test_right' name='a'/>",
    "<testcase classname='test_right' name='a'><error/></testcase>",
    "<testcase classname='test_right' name='a'><skipped/></testcase>",
    "<testcase classname='test_right' name='other'><failure/></testcase>",
    "<testcase classname='test_other' name='a'><failure/></testcase>",
    "<testcase classname='test_right' name='a'><failure/></testcase>" * 2,
])
def test_a_missing_wrong_or_aborted_detector_cannot_kill_a_mutant(tmp_path, body):
    report = tmp_path / "report.xml"
    report.write_text(f"<testsuite>{body}</testsuite>")
    with pytest.raises(AssertionError):
        check_report(report, Path("test_right.py"), ["a"], red=True)
