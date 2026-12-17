"""The negative control for the time-profile suites, run from pytest.

Each mutant in time_profile_mutants.MUTANTS must make the suite it belongs to (the
extractor or the aggregate suite, per suite_for) FAIL (exit 1), and a mutant that does
not exist must end the run with exit 4 rather than pass or fail.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from mutant_cases import run_cases
from time_profile_mutants import ENV, KILLERS, MUTANTS, suite_for

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
EXTRACT_SUITE = HERE / "test_time_profile_extract.py"


@pytest.mark.parametrize("suite", sorted({suite_for(name) for name in MUTANTS}))
def test_time_profile_detectors_pass_without_mutation(suite):
    assert KILLERS.keys() == MUTANTS.keys()
    run_cases(HERE / suite, ENV, "", [KILLERS[name] for name in MUTANTS if suite_for(name) == suite])


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_the_owning_suite_fails_under_the_mutant(mutant):
    run_cases(HERE / suite_for(mutant), ENV, mutant, [KILLERS[mutant]])


def test_an_unknown_mutant_name_ends_the_run_with_exit_4():
    run_cases(EXTRACT_SUITE, ENV, "no_such_mutant", expected=4)
