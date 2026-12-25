"""One mutant per refusal of the `kind = "suite_record"` check and of its loader, and
one for each other line the tests of the kind pin: the tip the check binds with, the
verdict its event carries, the words and the rule sentences of the manual section, the
landed line the preserved behaviour still walks, and the places that read the stage a
check is about. A scratch copy of the delivered `scripts/` directory with that piece
removed (or replaced) makes exactly the named test of test_final_check_suite_record.py
red, while a copy with nothing removed runs the same tests green.

The copy is made once per session under pytest's temporary directory and removed
afterwards; each mutant changes the lines of one refusal or lookup in the copy and puts
them back. Every mutant asserts its anchor was found and replaced, so a mutant that
matches nothing is an error, not a pass; a mutant counts as red only when its named
test was green on the untouched copy and fails for no other reason than the mutation.

The check admits a record by the suite gate's own rule and keeps none of its own, so
the mutants of that rule are anchored in `lib/suite_gate.py`, which the kind leaves as
it is.
"""
from __future__ import annotations

import os
import shutil
from contextlib import contextmanager
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_final_check_suite_record import MANUAL_REFUSALS_AND_RULE  # noqa: E402

RUN_TIMEOUT_S = 600
TEST_FILE = "tests/test_final_check_suite_record.py"

EVALUATION = "agentctl/cli_common.py"
EVALUATION_FN = "_suite_record_check_result"
GATE_RULE = "lib/suite_gate.py"
PLAN_FILE = "agentctl/plan.py"
STATE_FILE = "agentctl/state.py"
GATES_FILE = "agentctl/gates.py"
FINAL_FILE = "agentctl/cli_final.py"
MANUAL_FILE = "agentctl/README.md"
OUTPUT_KEEP = 6000
#: The tail of the output of the last run of the copy, shown with a failed assertion.
OUTPUT: "list[str]" = []

# --- the named test of each mutant ------------------------------------------

NO_LANDING_TEST = "test_refuses_with_no_recorded_landing_on_the_stage"
NO_RECORD_TEST = "test_refuses_with_no_suite_record_for_the_landing_commit"
UNREADABLE_TEST = "test_refuses_a_record_that_cannot_be_read"
NO_STAGE_TEST = "test_refuses_a_stage_the_session_does_not_hold"
ANOTHER_COMMIT_TEST = "test_refuses_a_record_built_for_another_commit_than_the_landing"
ANOTHER_TIP_TEST = "test_refuses_a_record_built_on_another_tip_than_the_landing_record_names"
FAIL_TEST = "test_refuses_the_status_fail"
NO_WAIVER_TEST = "test_refuses_unavailable_with_no_waiver"
MALFORMED_TEST = "test_refuses_a_malformed_record"
GATE_REFUSAL_TESTS = (ANOTHER_COMMIT_TEST, ANOTHER_TIP_TEST, FAIL_TEST,
                      NO_WAIVER_TEST, MALFORMED_TEST)
VERIFY_KIND_TEST = "test_loader_refuses_the_kind_as_a_stage_verify_kind"
NAMES_NO_STAGE_TEST = "test_loader_refuses_a_check_that_names_no_stage"
EXISTING_STAGE_TEST = "test_loader_refuses_a_check_that_names_a_stage_the_plan_does_not_hold"
OPTIONAL_STAGE_TEST = "test_the_loader_refuses_a_check_that_rests_on_an_optional_stage"
COMMAND_TEST = "test_loader_refuses_a_check_that_carries_a_command_or_an_expected_exit"
TRUNK_TEST = "test_passes_while_the_trunk_stands_at_another_commit"
EVENT_TEST = "test_event_of_a_passed_check_carries_its_verdict"
MANUAL_TEST = "test_manual_holds_the_section"
LANDED_LINE_TEST = "test_plan_of_shell_and_landed_kinds_loads_and_finally_verifies_as_before"
READER_TEST = "test_a_change_of_the_delivered_stage_moves_the_check_in_every_reader"
LANDING_TEST = "test_a_check_of_the_kind_asserts_the_landing_of_a_delivery_worktree_plan"

# --- the anchors: the delivered lines each mutant removes or replaces -------

#: The refusals of the check that are its own (`agentctl/cli_common.py`): the two
#: records it reads and none other.
NO_LANDING = '''    if not (outcome.landed_head and outcome.landed_base):
        return None, (
            f"stage {spec.delivered_stage} has no recorded landing — "
            "record the landing (record-landing) before the final verification")
'''
NO_RECORD = '''    if record is None:
        return None, (
            f"no suite record for the landing commit {outcome.landed_head[:12]} — "
            "the suite gate has not run the suite on that commit")
'''
UNREADABLE = '''    except landing_gate.RecordError as exc:
        return None, f"the suite record of the landing is unreadable: {exc}"
'''
UNREADABLE_SWALLOWED = '''    except landing_gate.RecordError:
        pass
'''
NO_STAGE = '''    except KeyError:
        return None, f"stage {spec.delivered_stage} does not exist"
'''
NO_STAGE_SWALLOWED = '''    except KeyError:
        pass
'''
#: The check's own look at the gate's verdict, written without it.
NOT_ADMITTED = '''    if not admitted:
        return None, f"the suite record does not admit the landing: {reason}"
'''

#: The rules of the suite gate (`lib/suite_gate.py`, `record_admits`), each removed.
GATE_BINDING = '''    if not bound:
        return False, why_not
'''
GATE_MALFORMED = '''    if status not in STATUSES or not isinstance(new_failures, list) or not isinstance(reason, str):
        return False, "record is malformed"
'''
GATE_FAIL = '''    if status == FAIL:
        shown = ", ".join(one_line(i, 120) for i in new_failures[:3])
        more = f", +{len(new_failures) - 3} more" if len(new_failures) > 3 else ""
        return False, f"the candidate adds {len(new_failures)} test failure(s) absent on the tip: {shown}{more}"
'''
GATE_NO_WAIVER = '''    if not _waiver_ok(record.get("waiver")):
        return False, (
            f"suite result is UNAVAILABLE and carries no waiver ({one_line(reason, 240)}); "
            "rerun it, or waive with a recorded reason"
        )
'''

#: The recorded landed_base in the tip position; in its place a live read of the trunk,
#: and the record's own base — which makes every record agree with the tip it names.
LANDED_BASE_TIP = "    tip = outcome.landed_base\n"
LIVE_TRUNK_TIP = "    tip = landing_gate.resolve_commit(state.repo_root, \"origin/main\")\n"
RECORD_BASE_TIP = "    tip = record[\"base_sha\"]\n"

#: The refusals of the loader (`agentctl/plan.py`).
VERIFY_KIND = '''        if verify_kind == CheckKind.SUITE_RECORD.value:
            raise PlanError(
                f"{stage_ctx}: verify_kind = \\"suite_record\\" is not a verify kind — "
                "the check reads the engine's own records of a landing, "
                "so it is valid only in a [[final_check]]")
'''
NAMES_NO_STAGE = '''    if not isinstance(raw_table, dict) or not raw_table or "delivered_stage" not in raw_table:
        raise PlanError(
            f"{context}: kind = \\"suite_record\\" names no stage — "
            "a [*.suite_record] table with delivered_stage is required")
'''
EXISTING_STAGE = '''    if delivered_stage not in stage_indices:
        raise PlanError(
            f"{context}: suite_record.delivered_stage {delivered_stage} "
            "does not name an existing stage")
'''
COMMAND = '''        if fc_kind == CheckKind.SUITE_RECORD.value:
            if fc.get("command") or "expected_exit" in fc:
                carried = "command" if fc.get("command") else "expected_exit"
                raise PlanError(
                    f"{fc_ctx}: kind = \\"suite_record\\" must not carry {carried!r} "
                    "— the engine reads its own records")
'''

#: The verdict the event of a passed check carries, written without it.
EVENT_VERDICT = "            check_id, str(REPO_ROOT), \"\", decision=check_cache.MISS, reason=verdict,\n"
EVENT_NO_VERDICT = "            check_id, str(REPO_ROOT), \"\", decision=check_cache.MISS, reason=\"\",\n"

#: The manual section's heading and the sentence that makes the pre-approval run a rule.
MANUAL_HEADING = "### Suite-record checks\n"
MANUAL_RULE = "It is a rule for the author of a plan; the engine has no gate for it."
MANUAL_RULE_DROPPED = "The engine runs it before approval."
#: The phrases the mutants of the manual remove from the section in turn are
#: MANUAL_REFUSALS_AND_RULE, the list test_manual_holds_the_section holds the
#: section to: a phrase that list gains gets its mutant here too.

#: The landed line of the final_check loop, which the plan of the kinds shell and
#: landed still walks.
LANDED_LINE = '''    for number, fc in enumerate(state.final_check, 1):
        check_id = f"final_check:{number}"
        if fc.kind == CheckKind.LANDED.value:
'''
LANDED_LINE_CUT = '''    for number, fc in enumerate(state.final_check, 1):
        check_id = f"final_check:{number}"
        if False:
'''

#: The stage of the check, as each place that compares plan versions reads it, and the
#: two lines that make a check of the kind assert a landing (`agentctl/state.py`).
PLACE_ENTRY = '''         *((("suite_record", fc.suite_record.delivered_stage),) if fc.suite_record else ()),
'''
IDENTITY_ENTRY = '''            check.expected_exit, check.landed,
            *(("suite_record", check.suite_record.delivered_stage) if check.suite_record else ()),
            *(("landing_record", check.landing_record.delivered_stage, check.landing_record.least_free_bytes)
              if check.landing_record else ()))
'''
IDENTITY_ENTRY_CUT = '''            check.expected_exit, check.landed,
            *(("landing_record", check.landing_record.delivered_stage, check.landing_record.least_free_bytes)
              if check.landing_record else ()))
'''
OPERATIVE_TAIL = '''            _landed_sort_key(fc.landed),
            _suite_record_stage(fc.suite_record),
'''
OPERATIVE_TAIL_CUT = "            _landed_sort_key(fc.landed),\n"
SURFACE_TAIL = '''        (fc.command, fc.expected_exit, fc.venue, fc.kind, _landed_sort_key(fc.landed),
         _suite_record_stage(fc.suite_record), _landing_record_key(fc.landing_record))
'''
SURFACE_TAIL_CUT = '''        (fc.command, fc.expected_exit, fc.venue, fc.kind, _landed_sort_key(fc.landed),
         _landing_record_key(fc.landing_record))
'''
READER_MUTANTS = {
    "final_check_digest": ((PLAN_FILE, "_final_check_place", PLACE_ENTRY), ""),
    "identity": ((PLAN_FILE, "_final_check_identity", IDENTITY_ENTRY), IDENTITY_ENTRY_CUT),
    "operative_surface": ((GATES_FILE, "_operative_surface", OPERATIVE_TAIL), OPERATIVE_TAIL_CUT),
    "final_check_surface": ((GATES_FILE, "_final_check_surface", SURFACE_TAIL), SURFACE_TAIL_CUT),
}
STAGE_OF_THE_CHECK = '''    if check.kind == CheckKind.SUITE_RECORD.value and check.suite_record is not None:
        return check.suite_record.delivered_stage
'''
ASSERTS_LANDING = "    ) or any(fc.kind in KINDS_READING_LANDING for fc in final_check or [])\n"
ASSERTS_ONLY_LANDED = "    ) or any(fc.kind == CheckKind.LANDED.value for fc in final_check or [])\n"

#: The producer of the landing record (`agentctl/cli_results.py`): its opening
#: closed again to the landed check alone, so a plan of the new kind alone has
#: no command that writes the record its check reads.
PRODUCER_FILE = "agentctl/cli_results.py"
READS_THE_LANDING = '''    if ((spec is None or spec.provider != "git")
            and not _final_check_reads_landing(state, args.stage)):
'''
READS_ONLY_LANDED = '''    if ((spec is None or spec.provider != "git")
            and True):
'''
PRODUCER_TEST = "test_record_landing_records_the_landing_a_plan_of_the_kind_alone_reads"
#: The gate of the delivered-head freeze (`agentctl/cli_results.py`), closed again
#: to the landed check alone: a plan of the new kind alone then keeps the landing
#: that the record-result of a new head must clear.
FREEZE_GATE = '''    return (_landed_spec_for_stage(state, stage_index) is not None
            or _final_check_reads_landing(state, stage_index))
'''
FREEZE_GATE_LANDED_ONLY = "    return _landed_spec_for_stage(state, stage_index) is not None\n"
FREEZE_GATE_TEST = ("test_a_new_head_of_a_re_recorded_stage_clears_the_landing_"
                    "a_plan_of_the_kind_alone_reads")
#: The provider branch of the same freeze, returned from before the landing is
#: cleared: a stage that a provider other than git lands and a check of the new
#: kind names then keeps the landing a new delivery must clear.
PROVIDER_BRANCH = '''        if (_final_check_reads_landing(state, stage.index)
                and stage.outcome.delivered_head != previous_token):
            _clear_recorded_landing(stage)
        return
'''
PROVIDER_BRANCH_NO_CLEARING = "        return\n"
PROVIDER_TOKEN_TEST = ("test_a_new_delivery_token_clears_the_landing_"
                       "a_provider_check_shares_with_the_kind")


@pytest.fixture(scope="session")
def scratch(tmp_path_factory) -> Path:
    """A scratch copy of `scripts/` with `config.md` beside it, without the compiled bytecode."""
    copy = tmp_path_factory.mktemp("suite-record-scratch") / "scripts"
    shutil.copytree(SCRIPTS, copy, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copy2(SCRIPTS.parent / "config.md", copy.parent / "config.md")
    yield copy
    shutil.rmtree(copy.parent, ignore_errors=True)


def _run(scratch: Path, arguments: "list[str]") -> "tuple[set[str], set[str]]":
    """(failed, passed): the tests a run of the scratch copy reports as failed and as
    passed."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short",
         "-rA", *arguments],
        cwd=scratch, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)
    assert completed.returncode in (0, 1), completed.stdout[-2000:] + completed.stderr[-2000:]
    OUTPUT.append(completed.stdout[-OUTPUT_KEEP:])

    def named(outcome: str) -> "set[str]":
        return {line.split("::", 1)[1].split(" - ")[0].split()[0]
                for line in completed.stdout.splitlines() if line.startswith(outcome)}

    return named("FAILED "), named("PASSED ")


@pytest.fixture(scope="session")
def green(scratch) -> "set[str]":
    """The tests green on the copy with nothing rewritten — the whole file, and no
    failure among them."""
    failed, passed = _run(scratch, [TEST_FILE])
    assert not failed, OUTPUT[-1][-3000:]
    return passed


def _node(test: str) -> "list[str]":
    return [TEST_FILE + "::" + test]


@contextmanager
def _without(scratch: Path, change: "tuple", replacement: str = ""):
    """Rewrites `change`'s lines in the copy for the body of the `with` block, then restores
    them. With `function`, the lines are the first match inside that function's body;
    without it, the file's only match."""
    file, function, lines = change
    mutated = scratch / file
    original = mutated.read_text(encoding="utf-8")
    if function is None:
        assert original.count(lines) == 1, file
        rewritten = original.replace(lines, replacement)
    else:
        start = original.index(f"def {function}(")
        head, body = original[:start], original[start:]
        assert lines in body, (file, function)
        rewritten = head + body.replace(lines, replacement, 1)
    try:
        mutated.write_text(rewritten, encoding="utf-8")
        yield
    finally:
        mutated.write_text(original, encoding="utf-8")


def _assert_mutant(green: "set[str]", scratch: Path, test: str, change: "tuple",
                   replacement: str = ""):
    """With `change`'s lines rewritten in the copy, the named test fails and only it."""
    assert test in green, test
    with _without(scratch, change, replacement):
        assert _run(scratch, _node(test))[0] == {test}


# --- the refusals of the check ------------------------------------------------


def test_without_the_no_landing_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, NO_LANDING_TEST, (EVALUATION, EVALUATION_FN, NO_LANDING))


def test_without_the_no_record_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, NO_RECORD_TEST, (EVALUATION, EVALUATION_FN, NO_RECORD))


def test_with_an_unreadable_record_not_refused_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, UNREADABLE_TEST, (EVALUATION, EVALUATION_FN, UNREADABLE),
                   UNREADABLE_SWALLOWED)


def test_with_a_missing_stage_not_refused_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, NO_STAGE_TEST, (EVALUATION, EVALUATION_FN, NO_STAGE),
                   NO_STAGE_SWALLOWED)


# --- the rules of the suite gate, which the check keeps no second of ----------


def test_without_the_gate_binding_rule_the_other_commit_test_is_red(scratch, green):
    _assert_mutant(green, scratch, ANOTHER_COMMIT_TEST, (GATE_RULE, None, GATE_BINDING))


def test_without_the_gate_malformed_rule_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, MALFORMED_TEST, (GATE_RULE, None, GATE_MALFORMED))


def test_without_the_gate_fail_rule_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, FAIL_TEST, (GATE_RULE, None, GATE_FAIL))


def test_without_the_gate_no_waiver_rule_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, NO_WAIVER_TEST, (GATE_RULE, None, GATE_NO_WAIVER))


@pytest.mark.parametrize("test", GATE_REFUSAL_TESTS)
def test_with_the_gate_verdict_dropped_each_refusal_test_is_red(scratch, green, test):
    _assert_mutant(green, scratch, test, (EVALUATION, EVALUATION_FN, NOT_ADMITTED))


# --- the tip ---------------------------------------------------------------------


def test_with_a_live_trunk_tip_instead_of_the_landing_base_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, TRUNK_TEST, (EVALUATION, EVALUATION_FN, LANDED_BASE_TIP),
                   LIVE_TRUNK_TIP)


def test_with_the_record_own_base_as_the_tip_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, ANOTHER_TIP_TEST, (EVALUATION, EVALUATION_FN, LANDED_BASE_TIP),
                   RECORD_BASE_TIP)


# --- the refusals of the loader -------------------------------------------------


def test_without_the_verify_kind_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, VERIFY_KIND_TEST, (PLAN_FILE, "parse_plan", VERIFY_KIND))


def test_without_the_names_no_stage_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, NAMES_NO_STAGE_TEST,
                   (PLAN_FILE, "_parse_suite_record_spec", NAMES_NO_STAGE))


def test_without_the_existing_stage_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, EXISTING_STAGE_TEST,
                   (PLAN_FILE, "_parse_suite_record_spec", EXISTING_STAGE))


def test_without_the_command_refusal_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, COMMAND_TEST, (PLAN_FILE, "parse_plan", COMMAND))


# --- the event, the manual, the landed line ---------------------------------------


def test_with_the_event_written_without_its_verdict_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, EVENT_TEST, (FINAL_FILE, None, EVENT_VERDICT), EVENT_NO_VERDICT)


def test_without_the_manual_section_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, MANUAL_TEST, (MANUAL_FILE, None, MANUAL_HEADING))


def test_with_the_manual_naming_the_pre_approval_run_but_no_rule_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, MANUAL_TEST, (MANUAL_FILE, None, MANUAL_RULE), MANUAL_RULE_DROPPED)


@pytest.mark.parametrize("phrase", MANUAL_REFUSALS_AND_RULE)
def test_with_a_tracked_phrase_gone_from_the_manual_its_test_is_red(scratch, green, phrase):
    manual = scratch / MANUAL_FILE
    original = manual.read_text(encoding="utf-8")
    assert phrase in original, phrase
    try:
        manual.write_text(original.replace(phrase, ""), encoding="utf-8")
        assert _run(scratch, _node(MANUAL_TEST))[0] == {MANUAL_TEST}
    finally:
        manual.write_text(original, encoding="utf-8")


def test_without_the_landed_line_the_preserved_behaviour_test_is_red(scratch, green):
    _assert_mutant(green, scratch, LANDED_LINE_TEST, (FINAL_FILE, None, LANDED_LINE), LANDED_LINE_CUT)


# --- where the engine reads what a final check is about ---------------------------


@pytest.mark.parametrize("reader", list(READER_MUTANTS))
def test_where_the_engine_does_not_read_the_stage_of_the_check_its_test_is_red(scratch, green, reader):
    change, replacement = READER_MUTANTS[reader]
    _assert_mutant(green, scratch, f"{READER_TEST}[{reader}]", change, replacement)


def test_where_the_loader_does_not_read_the_stage_of_the_check_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, OPTIONAL_STAGE_TEST,
                   (PLAN_FILE, "_final_check_delivered_stage", STAGE_OF_THE_CHECK))


def test_where_a_plan_does_not_assert_its_landing_through_the_check_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, LANDING_TEST, (STATE_FILE, "asserts_landing", ASSERTS_LANDING),
                   ASSERTS_ONLY_LANDED)


def test_with_record_landing_closed_to_the_landed_check_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, PRODUCER_TEST,
                   (PRODUCER_FILE, "cmd_record_landing", READS_THE_LANDING), READS_ONLY_LANDED)


def test_with_the_freeze_closed_to_the_landed_check_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, FREEZE_GATE_TEST,
                   (PRODUCER_FILE, "_needs_delivered_head_freeze", FREEZE_GATE), FREEZE_GATE_LANDED_ONLY)


def test_with_a_new_delivery_token_keeping_the_landing_its_test_is_red(scratch, green):
    _assert_mutant(green, scratch, PROVIDER_TOKEN_TEST,
                   (PRODUCER_FILE, "_freeze_delivered_head", PROVIDER_BRANCH), PROVIDER_BRANCH_NO_CLEARING)


# --- nothing removed: the same tests run green --------------------------------------

def test_the_untouched_copy_runs_the_tests_green(scratch):
    failed, passed = _run(scratch, [TEST_FILE])
    assert not failed, OUTPUT[-1][-3000:]
    assert passed
