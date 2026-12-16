"""Every plan-dashboard mutation turns its tests red; with none installed they stay green.

Each case runs a test file in a subprocess with one mutation installed, so a mutation that no
test notices fails here: ``MUTATIONS`` against the model tests, the standard-library rows of
``TUI_MUTATIONS`` against ``test_plan_dashboard_tui.py``, ``WEB_MUTATIONS`` against
``test_plan_dashboard_web.py``, ``WEB_PAGE_MUTATIONS`` against ``test_plan_dashboard_web_dom.py``
(node is required as that file requires it: ``PLAN_DASHBOARD_REQUIRE_NODE=1`` fails without it, otherwise
the cases skip), and the rows that target the textual layer against the pilot file, when textual can be
imported (see ``pilot_interpreter_has_textual``).
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

import plan_dashboard_mutations as mutations
from mutant_cases import run_cases
from test_plan_dashboard_web_dom import find_node

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
MODEL_TESTS = TESTS / "test_plan_dashboard_model.py"
TUI_TESTS = TESTS / "test_plan_dashboard_tui.py"
PILOT_TESTS = TESTS / "test_plan_dashboard_tui_app.py"
WEB_TESTS = TESTS / "test_plan_dashboard_web.py"
DOM_TESTS = TESTS / "test_plan_dashboard_web_dom.py"
PILOT_MUTATIONS = sorted(name for name, (module, _, _) in mutations.TUI_MUTATIONS.items()
                         if module == mutations.TUI_APP)
STDLIB_TUI_MUTATIONS = sorted(set(mutations.TUI_MUTATIONS) - set(PILOT_MUTATIONS))
REQUIRED = os.environ.get("PLAN_DASHBOARD_REQUIRE_TEXTUAL") == "1"


def pilot_interpreter_has_textual() -> bool:
    return importlib.util.find_spec("textual") is not None


def check_case(test_file: Path, mutation: str = ""):
    """One parameter owns one child. xdist can split a family without repeating it."""
    if test_file == DOM_TESTS and find_node() is None:
        if os.environ.get("PLAN_DASHBOARD_REQUIRE_NODE") == "1":
            pytest.fail("PLAN_DASHBOARD_REQUIRE_NODE=1 but node was not found (PLAN_DASHBOARD_NODE or PATH)")
        pytest.skip("node not found")
    if test_file == PILOT_TESTS and not (REQUIRED or pilot_interpreter_has_textual()):
        pytest.skip("textual is not importable here; run under the uv command in docs/components/plan-dashboard.md")
    nodes = [mutations.KILLERS[mutation]] if mutation else []
    run = run_cases(test_file, mutations.ENV, mutation, nodes, plugin="plan_dashboard_mutations")
    status = mutation + " applied" if mutation else "none"
    assert f"plan-dashboard mutation: {status}" in run.stdout, run.stdout[-1200:]


def test_every_dashboard_mutant_has_a_named_detector():
    assert mutations.KILLERS.keys() == (mutations.MUTATIONS.keys() | mutations.TUI_MUTATIONS.keys()
                                        | mutations.WEB_MUTATIONS.keys() | mutations.WEB_PAGE_MUTATIONS.keys())


def test_the_model_tests_are_green_with_no_mutation():
    check_case(MODEL_TESTS)


@pytest.mark.parametrize("name", sorted(mutations.MUTATIONS))
def test_a_mutation_turns_a_model_test_red(name):
    check_case(MODEL_TESTS, name)


def test_the_console_tests_are_green_with_no_mutation():
    check_case(TUI_TESTS)


@pytest.mark.parametrize("name", STDLIB_TUI_MUTATIONS)
def test_a_console_mutation_turns_a_console_test_red(name):
    check_case(TUI_TESTS, name)


def test_the_web_tests_are_green_with_no_mutation():
    check_case(WEB_TESTS)


@pytest.mark.parametrize("name", sorted(mutations.WEB_MUTATIONS))
def test_a_web_mutation_turns_a_web_test_red(name):
    check_case(WEB_TESTS, name)


def test_the_page_tests_are_green_with_no_mutation():
    check_case(DOM_TESTS)


@pytest.mark.parametrize("name", sorted(mutations.WEB_PAGE_MUTATIONS))
def test_a_page_mutation_turns_a_page_test_red(name):
    check_case(DOM_TESTS, name)


def test_the_pilot_tests_are_green_with_no_mutation():
    check_case(PILOT_TESTS)


@pytest.mark.parametrize("name", PILOT_MUTATIONS)
def test_a_console_mutation_turns_a_pilot_test_red(name):
    check_case(PILOT_TESTS, name)
