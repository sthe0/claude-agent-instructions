"""Mutants of the `tokens` mode of the acceptance command: the path that judges the product's
reading of one task's tokens (lib/telemetry/acceptance_tokens.py) and the reconciliation of the
judge's dispatch attempts that it reads first (lib/telemetry/acceptance_attempts.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_tokens.py"
_ATTEMPTS = "scripts/lib/telemetry/acceptance_attempts.py"
_T = "scripts/tests/test_telemetry_acceptance_tokens.py::"


def _world(name: str) -> str:
    """The test of the world `name` of the matrix."""
    return _T + "test_each_world_answers_what_its_line_names[" + name.replace(" ", "-").replace("'", "") + "]"


_COVERING = _T + "test_an_inventory_covering_less_than_the_ledger_is_refused_never_read_as_none["


def _excuse(name: str) -> str:
    return _T + "test_an_exception_is_evidenced_by_its_reason_its_time_its_host_and_its_marker[" + name + "]"


MUTANTS = [
    # The verdict of the path.
    {"name": "tokens_reconciliation_outside_the_verdict", "file": _PATH,
     "anchor": '            found += attempts["refused"]', "replacement": "            pass",
     "tests": [_world("a line whose host nobody names"), _world("a line without a time"),
               _T + "test_a_line_the_product_excuses_is_refused_by_the_reconciliation_alone"]},
    {"name": "tokens_absent_source_read_as_a_pass", "file": _PATH,
     "anchor": "    found, unreadable, product, attempts = [], list(missing), {}, None",
     "replacement": "    found, unreadable, product, attempts = [], [], {}, None",
     "tests": [_T + "test_nothing_is_read_while_one_source_is_absent",
               _T + "test_the_mode_names_the_live_evidence_it_does_not_take_and_answers_2"]},
    {"name": "tokens_product_verdict_left_out", "file": _PATH,
     "anchor": "                if code == REJECTED:", "replacement": "                if False:",
     "tests": [_world("a line with neither usage nor a reason"),
               _world("no compaction of the task's context in the record"), _world("a token row of the record lost")]},
    {"name": "tokens_holds_left_out_of_the_verdict", "file": _PATH,
     "anchor": "                        found += _lines(*holds[route](world, code, reading, stderr))",
     "replacement": "                        pass",
     "tests": [_T + "test_a_passing_reading_that_differs_from_the_world_is_a_rejection_of_the_path"]},
    {"name": "tokens_cells_not_held_against_the_world", "file": _PATH,
     "anchor": '        _differs("the cells by role and phase", reading["cells"], _cells(world.messages)),',
     "replacement": "        None,",
     "tests": [_T + "test_what_the_product_read_is_held_against_the_tables_of_the_world[cells]"]},
    {"name": "tokens_ledger_observation_dropped", "file": _PATH,
     "anchor": '        _differs("the judge lines read", judge.get("lines"), len(world.ledger_lines)),',
     "replacement": "        None,",
     "tests": [_T + "test_what_the_product_read_is_held_against_the_tables_of_the_world[ledger-lines]"]},
    {"name": "tokens_landing_lag_not_judged", "file": _PATH,
     "anchor": "    if not first <= landed <= first + timedelta(seconds=report.LANDED_AT_MAX_LAG_S):",
     "replacement": "    if False:",
     "tests": [_world("a landing record later than the record's landing event allows")]},
    {"name": "tokens_delivery_not_compared", "file": _PATH,
     "anchor": '    if not unreadable and asked.get("bound_pr") is not None and asked["bound_pr"] != world.delivery:',
     "replacement": "    if False:",
     "tests": [_world("the landing record of another delivery"), _world("another delivery asked")]},
    # The fixture is judged as much as the product.
    {"name": "tokens_fixture_defect_read_as_a_verdict", "file": _PATH,
     "anchor": '        if (result["exit"], given) != (exit, named):', "replacement": "        if False:",
     "tests": [_T + "test_a_world_answering_otherwise_than_its_line_is_a_defect_of_the_fixture"]},
    {"name": "tokens_matrix_defect_answered_with_the_profile", "file": _PATH,
     "anchor": '    if matrix["defects"]:', "replacement": "    if False:",
     "tests": [_T + "test_a_world_answering_otherwise_than_its_line_is_a_defect_of_the_fixture"]},
    {"name": "tokens_option_value_given_a_meaning", "file": _PATH,
     "anchor": '    if asked["bound_pr"] is not None and asked["bound_pr"] <= 0:', "replacement": "    if False:",
     "tests": [_T + "test_a_value_the_order_gives_no_meaning_is_refused_before_any_world_is_read"]},
    {"name": "tokens_live_obligations_dropped", "file": _PATH,
     "anchor": '    return MISSING, {**report, "ok": False, "missing_inputs": owed,',
     "replacement": '    return MISSING, {**report, "ok": False, "missing_inputs": [],',
     "tests": [_T + "test_the_mode_names_the_live_evidence_it_does_not_take_and_answers_2"]},
    # An attempt outside what the inventory covers is unknown, never none.
    {"name": "attempts_outside_the_inventory_scope_read_as_none", "file": _ATTEMPTS,
     "anchor": '    elif any(item["when"] is not None and not scope[0] <= item["when"] <= scope[1] '
                'for item in attempts):',
     "replacement": "    elif False:",
     "tests": [_world("an inventory whose scope ends before the last attempt"),
               _COVERING + "scope-ends-early]"]},
    {"name": "inventory_without_a_scope_read_as_complete", "file": _ATTEMPTS,
     "anchor": '        refused.append("the inventory states no scope: the coverage of attempts is unknown")',
     "replacement": "        pass",
     "tests": [_world("an inventory without a scope"),
               _COVERING + "no-scope]"]},
    {"name": "attempt_the_inventory_omits_read_as_none", "file": _ATTEMPTS,
     "anchor": "        if not substituted:", "replacement": "        if False:",
     "tests": [_world("an attempt the inventory does not list"), _COVERING + "attempt-not-listed]"]},
    {"name": "attempt_of_the_inventory_no_line_names_ignored", "file": _ATTEMPTS,
     "anchor": 'refused.append(f"an attempt of the inventory no ledger line names: {attempt[\'attempt\']}")',
     "replacement": "pass",
     "tests": [_world("an attempt of the inventory no line names")]},
    {"name": "attempt_listed_twice_read_as_one", "file": _ATTEMPTS,
     "anchor": '                if sum(other["attempt"] == name for other in attempts) > 1]',
     "replacement": "                if False]",
     "tests": [_world("an attempt the inventory lists twice")]},
    {"name": "one_attempt_substituted_for_another_read_as_none", "file": _ATTEMPTS,
     "anchor": "            elif len(here) == len(there):", "replacement": "            elif False:",
     "tests": [_world("a line carrying the invocation of another attempt")]},
    # A line without a correct time is refused once, and its exception is not judged.
    {"name": "line_without_a_correct_time_not_refused", "file": _ATTEMPTS,
     "anchor": '                for line in lines if line["when"] is None]',
     "replacement": "                for line in lines if False]",
     "tests": [_world("a line without a time"), _world("a line whose time has no offset")]},
    {"name": "inventory_attempt_without_a_correct_time_not_refused", "file": _ATTEMPTS,
     "anchor": '                for attempt in attempts if attempt["when"] is None]',
     "replacement": "                for attempt in attempts if False]",
     "tests": [_world("a line whose time has no offset")]},
    {"name": "line_without_a_correct_time_judged_twice", "file": _ATTEMPTS,
     "anchor": '        if line["usage"] is not None or line["when"] is None:',
     "replacement": '        if line["usage"] is not None:',
     "tests": [_world("a line whose time has no offset")]},
    {"name": "time_without_an_offset_taken_as_a_time", "file": _ATTEMPTS,
     "anchor": "        return found if found.tzinfo else None", "replacement": "        return found",
     "tests": [_T + "test_a_time_is_taken_only_with_its_offset[no-offset]",
               _world("a line whose time has no offset")]},
    {"name": "pending_read_of_the_ledger_ignored", "file": _ATTEMPTS,
     "anchor": "    if pending:", "replacement": "    if False:",
     "tests": [_world("a line appended after the committed read")]},
    # An exception is evidenced by its reason, its time, its host and its marker.
    {"name": "line_without_a_reason_read_as_excused", "file": _ATTEMPTS,
     "anchor": "    if reason is None:", "replacement": "    if False:",
     "tests": [_world("a line with neither usage nor a reason"), _excuse("no-reason")]},
    {"name": "host_nobody_names_read_as_evidenced", "file": _ATTEMPTS,
     "anchor": 'reason[len(HOST_PREFIX):] in HOSTS)', "replacement": "True)",
     "tests": [_world("a line whose host nobody names"), _excuse("unnamed-host")]},
    {"name": "line_marked_by_the_fixed_writer_read_as_excused", "file": _ATTEMPTS,
     "anchor": "    if line[\"marked\"]:", "replacement": "    if False:",
     "tests": [_world("a line marked by the fixed writer"),
               _world("every line without usage marked by the fixed writer"), _excuse("marked")]},
    {"name": "excused_line_placed_by_no_landing_record", "file": _ATTEMPTS,
     "anchor": "    if bound is None:", "replacement": "    if False:",
     "tests": [_world("a landing record later than the record's landing event allows"), _excuse("no-landing-record")]},
    {"name": "excused_line_after_the_landing_read_as_before", "file": _ATTEMPTS,
     "anchor": "    return (BEFORE_FIX if line[\"when\"] < bound else PRE_FIX_WRITER), None",
     "replacement": "    return BEFORE_FIX, None",
     "tests": [_excuse("at-the-landing"), _excuse("after-the-landing")]},
    # The invocations the order pins: rows apart from invocations.
    {"name": "pinned_rows_counted_as_invocations", "file": _ATTEMPTS,
     "anchor": '            pinned["rows"] += 1',
     "replacement": '            pinned["rows"] += line["invocation"] not in pinned["invocations"]',
     "tests": [_T + "test_two_lines_of_one_pinned_invocation_are_two_rows_and_one_invocation"]},
    {"name": "known_invocation_no_line_carries_not_refused", "file": _ATTEMPTS,
     "anchor": '    if pinned["known_without_line"]:', "replacement": "    if False:",
     "tests": [_world("a pinned invocation no excused line carries")]},
    # The ledger, the record and the transcripts name one attempt alike.
    {"name": "line_no_judge_event_names_not_refused", "file": _ATTEMPTS,
     "anchor": 'refused.append(f"a ledger line no judge event names: the line at byte {line[\'offset\']}")',
     "replacement": "pass",
     "tests": [_world("a line no judge event names")]},
    {"name": "events_naming_one_line_not_refused", "file": _ATTEMPTS,
     "anchor": "        elif count > 1:", "replacement": "        elif False:",
     "tests": [_world("two judge events naming one line")]},
    {"name": "invocation_of_a_judge_event_not_compared", "file": _ATTEMPTS,
     "anchor": '                if given != by_row[backref]["invocation"]:', "replacement": "                if False:",
     "tests": [_world("a line carrying the invocation of another attempt")]},
    {"name": "child_session_two_attempts_name_not_refused", "file": _ATTEMPTS,
     "anchor": 'refused.append(f"a child session two attempts name: {child}")', "replacement": "pass",
     "tests": [_world("two attempts whose events name one child session")]},
    {"name": "transcript_usage_not_compared_with_the_ledger", "file": _ATTEMPTS,
     "anchor": '        if held[0] and line is not None and line["usage"] is not None and dict(zip(COLUMNS, held[1:])) '
                '!= line["usage"]:',
     "replacement": "        if False:",
     "tests": [_world("a judge attempt its ledger line and a transcript report differently"),
               _world("explicit zeros in a transcript against a line with usage")]},
]
