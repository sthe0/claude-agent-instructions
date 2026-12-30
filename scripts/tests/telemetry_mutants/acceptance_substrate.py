"""Mutants of the `substrate` mode of the acceptance command (lib/telemetry/acceptance_substrate.py),
of the reader of the fixture's rows it shares with the history mode
(lib/telemetry/acceptance_history.py) and of the command's own rows for the mode
(scripts/telemetry-acceptance.py): the threshold, the exit code, the spend and the numbers that
are no finite number read from the command's answer, what the reading found and what it owes,
each fact the control refuses on and each change or reading it must not take for a refusal, the
options a line is refused for and the numbers the line leaves out, and the place the command
gives the mode: delivered and owed.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_MODE = "scripts/lib/telemetry/acceptance_substrate.py"
_HISTORY = "scripts/lib/telemetry/acceptance_history.py"
_COMMAND = "scripts/telemetry-acceptance.py"
_T = "scripts/tests/test_telemetry_acceptance_substrate.py::"

_PLAN_LINE = _T + "test_substrate_answers_2_naming_the_live_evidence_the_plan_s_line_owes"
_RULES = _T + "test_substrate_names_what_the_readers_give_where_they_do_not_hold_a_rule"
_CONTROL = _T + "test_substrate_holds_the_calibration_to_the_order_s_numbers_and_its_control_to_the_place"
_HELD_TO = _T + "test_substrate_names_a_reading_that_differs_from_the_answer_it_is_held_to["
_FOUND = _T + "test_substrate_answers_1_naming_a_reading_that_found_a_defect"
_NO_BASELINE = _T + "test_substrate_answers_2_where_the_defect_leaves_its_control_no_baseline"
_ESCAPED = _T + "test_substrate_answers_2_for_a_fault_the_control_did_not_catch"
_NOT_MADE = _T + "test_substrate_control_is_no_refusal_for_a_change_the_fault_did_not_make["
_CENSUS = "\"the altered record's census differs from "
_BASELINE = _T + "test_substrate_control_is_no_refusal_for_a_baseline_it_does_not_read_as_the_fixture"
_AFTER = _T + "test_substrate_control_is_no_refusal_for_a_reading_after_the_fault_that_differs_otherwise"
_BY_HAND = _T + "test_substrate_control_is_no_refusal_for_a_census_that_differs_from_the_hand_count"
_REFUSED = _T + "test_substrate_refuses_the_options_it_cannot_read["
_CARRIED = _T + "test_substrate_asks_the_check_for_the_order_s_numbers_however_the_line_carries_them"
_OWED = _T + "test_substrate_owes_its_live_evidence_and_each_product_function_to_the_command"
_OWN = _T + "test_the_fixture_s_rows_are_read_as_its_own_whatever_order_the_report_lists_them_in"

_READING = '    if names and len(set(names)) == len(names) and set(names) <= own:\n'

MUTANTS = [
    # What is read of the command's answer: never the number that was asked for, never a unit
    # taken from the answer itself.
    {"name": "substrate_mode_threshold_asked_for_read_as_the_answer", "file": _MODE,
     "anchor": '"ties": payload["ties"], "threshold": payload.get("threshold", "not shown")}',
     "replacement": '"ties": payload["ties"], "threshold": threshold if threshold is not None '
                    'else payload.get("threshold", "not shown")}',
     "tests": [_HELD_TO + "threshold]"]},
    {"name": "substrate_mode_exit_code_unread", "file": _MODE,
     "anchor": '    return [f"{name} exits {code}, not 0" for read, code in codes.items() if code != 0]\n',
     "replacement": "    return []\n",
     "tests": [_HELD_TO + "refusal]"]},
    {"name": "substrate_mode_answer_read_behind_a_refusal", "file": _MODE,
     "anchor": "            answers[name] = _answer(given[name], at) if codes[name] == 0 else None\n",
     "replacement": "            answers[name] = _answer(given[name], at) if given[name] else None\n",
     "tests": [_HELD_TO + "refusal]"]},
    {"name": "substrate_mode_spend_unit_taken_from_the_answer", "file": _MODE,
     "anchor": "            if type(shown.get(place)) not in (int, float) or shown[place] != cost]\n",
     "replacement": "            if type(shown.get(place)) not in (int, float)]\n",
     "tests": [_HELD_TO + "spend]"]},
    {"name": "substrate_mode_unbounded_number_unread", "file": _MODE,
     "anchor": "    if isinstance(value, float) and not math.isfinite(value):\n",
     "replacement": "    if False:\n",
     "tests": [_HELD_TO + "unbounded]"]},
    # What the reading answers for what it found and for what the readers do not hold.
    {"name": "substrate_mode_positive_ignores_what_the_readings_found", "file": _MODE,
     "anchor": "    found = violations + not_held\n",
     "replacement": "    found = not_held\n",
     "tests": [_NO_BASELINE]},
    {"name": "substrate_mode_check_decisions_unread", "file": _MODE,
     "anchor": '            violations.append(f"the command\'s check {name} answers {decisions[name]}, not {wanted}")\n',
     "replacement": "            pass\n",
     "tests": [_FOUND]},
    {"name": "substrate_mode_rules_owed_left_out", "file": _MODE,
     "anchor": '        owed.append({"kind": "rule", "source": FAMILY.name, "obligation": case["rule"],\n',
     "replacement": '        if False:\n            owed.append({"kind": "rule", "source": FAMILY.name, '
                    '"obligation": case["rule"],\n',
     "tests": [_RULES, _PLAN_LINE]},
    # The control: a fault it did not catch and a reading it cannot say are never a refusal.
    {"name": "substrate_control_escape_answered_as_missing_evidence", "file": _MODE,
     "anchor": "        if spec.fault is not None:\n            return MISSING, {**report, \"ok\": False, \"escaped\": "
               "spec.fault, \"diagnostic\": run[\"diagnostic\"]}\n",
     "replacement": "        if False:\n            return MISSING, {**report, \"ok\": False, \"escaped\": spec.fault, "
                    "\"diagnostic\": run[\"diagnostic\"]}\n",
     "tests": [_ESCAPED]},
    {"name": "substrate_control_place_still_ranked_unread", "file": _MODE,
     "anchor": '        if PLACE in {row[0] for view in (library, last) for row in view["findings"]}:\n',
     "replacement": "        if False:\n",
     "tests": [_ESCAPED]},
    {"name": "substrate_control_rows_outside_the_fault_unread", "file": _MODE,
     "anchor": "    if moved != sorted(rows) or altered_beside or set(after) != set(before) "
               "or before_tasks != after_tasks:\n",
     "replacement": "    if False or altered_beside or set(after) != set(before) "
                    "or before_tasks != after_tasks:\n",
     "tests": [_NOT_MADE + "another-row]"]},
    {"name": "substrate_control_columns_beside_the_fault_unread", "file": _MODE,
     "anchor": "    if moved != sorted(rows) or altered_beside or set(after) != set(before) "
               "or before_tasks != after_tasks:\n",
     "replacement": "    if moved != sorted(rows) or False or set(after) != set(before) "
                    "or before_tasks != after_tasks:\n",
     "tests": [_NOT_MADE + "column-beside]"]},
    {"name": "substrate_control_rows_added_or_lost_unread", "file": _MODE,
     "anchor": "    if moved != sorted(rows) or altered_beside or set(after) != set(before) "
               "or before_tasks != after_tasks:\n",
     "replacement": "    if moved != sorted(rows) or altered_beside or False "
                    "or before_tasks != after_tasks:\n",
     "tests": [_NOT_MADE + "row-lost]"]},
    {"name": "substrate_control_tasks_unread", "file": _MODE,
     "anchor": "    if moved != sorted(rows) or altered_beside or set(after) != set(before) "
               "or before_tasks != after_tasks:\n",
     "replacement": "    if moved != sorted(rows) or altered_beside or set(after) != set(before) or False:\n",
     "tests": [_NOT_MADE + "task-added]"]},
    {"name": "substrate_control_census_after_the_readings_unread", "file": _MODE,
     "anchor": '        _only_the_fault(held, _census(record), stripped, "after the readings")\n',
     "replacement": "",
     "tests": [_NOT_MADE + "after-the-readings]"]},
    {"name": "substrate_control_baseline_unread", "file": _MODE,
     "anchor": "        if code != 0 or shown:\n",
     "replacement": "        if False:\n",
     "tests": [_BASELINE]},
    {"name": "substrate_control_reading_after_the_fault_unread", "file": _MODE,
     "anchor": "        if differences:\n",
     "replacement": "        if False:\n",
     "tests": [_AFTER]},
    {"name": "substrate_control_census_by_hand_unread", "file": _MODE,
     "anchor": "    if moved:\n        raise acceptance.ContractError(" + _CENSUS,
     "replacement": "    if False:\n        raise acceptance.ContractError(" + _CENSUS,
     "tests": [_BY_HAND]},
    {"name": "substrate_control_third_fact_left_unnamed", "file": _MODE,
     "anchor": '        f"{fault}: {len(stripped)} rows more are counted without a place and ranked nowhere: "\n'
               '        f"{reading[\'without_place\']}, not {IDENTITY[\'unplaced_counted_only\']}"],\n',
     "replacement": "        ],\n",
     "tests": [_CONTROL]},
    # The options a line is refused for and the numbers it leaves out.
    {"name": "substrate_mode_threshold_left_as_the_line_wrote_it", "file": _MODE,
     "anchor": '        fields["expect_threshold"] = asked_of(args)["expect_threshold"]\n',
     "replacement": "        pass\n",
     "tests": [_CARRIED]},
    {"name": "substrate_mode_own_number_replaced_by_an_absent_one", "file": _MODE,
     "anchor": "        if fields.get(name) is None:\n",
     "replacement": "        if False:\n",
     "tests": [_CARRIED]},
    {"name": "substrate_mode_number_without_calibration_read", "file": _MODE,
     "anchor": '        if asked[name] is not None and not asked["calibration"]:\n',
     "replacement": "        if False:\n",
     "tests": [_REFUSED + "threshold-without-calibration]", _REFUSED + "count-without-calibration]"]},
    {"name": "substrate_mode_another_threshold_read", "file": _MODE,
     "anchor": "    if threshold is not None and (isinstance(threshold, str) or threshold != _threshold()):\n",
     "replacement": "    if threshold is not None and isinstance(threshold, str):\n",
     "tests": [_REFUSED + "another-threshold]"]},
    {"name": "substrate_mode_no_count_read", "file": _MODE,
     "anchor": '    if asked["min_calibration_findings"] is not None and '
               'asked["min_calibration_findings"] < 1:\n',
     "replacement": "    if False:\n",
     "tests": [_REFUSED + "no-count]"]},
    # The command's rows for the mode.
    {"name": "substrate_mode_owed_rows_left_out_of_the_command", "file": _COMMAND,
     "anchor": "    rows += acceptance_substrate.owed(FAMILIES)\n",
     "replacement": "",
     "tests": [_OWED]},
    {"name": "substrate_mode_adapter_left_out_of_the_command", "file": _COMMAND,
     "anchor": '    "substrate": partial(acceptance_substrate.substrate, families=FAMILIES),\n',
     "replacement": "",
     "tests": [_OWED]},
    # The fixture's rows: read by what each row is, once, whatever place the report lists it in.
    {"name": "substrate_fixture_rows_read_by_their_place_in_the_report", "file": _HISTORY,
     "anchor": _READING, "replacement": "    if names and names == own:\n",
     "tests": [_OWN]},
    {"name": "substrate_fixture_row_held_twice_read_as_two_rows", "file": _HISTORY,
     "anchor": _READING, "replacement": "    if names and set(names) <= own:\n",
     "tests": [_OWN]},
]
