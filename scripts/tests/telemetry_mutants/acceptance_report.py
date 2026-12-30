"""Mutants of the `report` mode of the acceptance command (lib/telemetry/acceptance_report.py),
of its comparison of both populations (lib/telemetry/acceptance_coverage.py) and of the command's
own rows for the mode (scripts/telemetry-acceptance.py): the options a line is refused for, the
numbers of the order as the least or the most a line may ask, the live evidence the mode owes, the
exits it takes, each reading of the comparison and of its paired controls, and the place the mode
gives the family of the pinned judge rows: enabled, run and owed.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_MODE = "scripts/lib/telemetry/acceptance_report.py"
_COMPARISON = "scripts/lib/telemetry/acceptance_coverage.py"
_COMMAND = "scripts/telemetry-acceptance.py"
_T = "scripts/tests/test_telemetry_acceptance_report.py::"

_LEFT_OUT = _T + "test_report_refuses_the_order_s_line_with_a_number_left_out["
_BOUNDED = _T + "test_report_refuses_a_reading_asked_without_the_numbers_it_is_bounded_by["
_BELOW = _T + "test_report_refuses_a_number_that_asks_less_than_the_order["
_NAMED = _T + "test_report_comparison_names_each_way_an_answer_leaves_its_record["
_DEFECT = _T + "test_report_comparison_names_a_defect_the_product_s_comparison_shows["
_CONTROL = _T + "test_report_refuses_each_way_a_report_can_break_a_reading["
_READING = _T + "test_report_comparison_reads_both_populations_of_each_private_record"
_PLAN_LINE = _T + "test_report_answers_2_naming_the_live_evidence_the_plan_s_line_owes"
_HOURS_23 = _BELOW + "--hours-23-unrecognized option value: --hours 23 is below the order's 24]"
_SESSIONS_49 = _BELOW + "--sessions-49-unrecognized option value: --sessions 49 is below the order's 50]"
_DEADLINE_601 = _BELOW + "--deadline-s-601-unrecognized option value: --deadline-s 601 is above the order's 600]"
_HOLD_5001 = _BELOW + "--hold-ms-5001-unrecognized option value: --hold-ms 5001 is above the order's 5000]"
_DEADLINE_0 = _BELOW + "--deadline-s-0-unrecognized option value: --deadline-s 0 is no bound above zero]"
_HOLD_0 = _BELOW + "--hold-ms-0-unrecognized option value: --hold-ms 0 is no bound above zero]"
_NEEDS = 'NEEDS = {PILOT: ("hours", "sessions", "deadline_s", "hold_ms"), COVERAGE: ("hours", "sessions")}'
_FLOOR_RETURN = '        return 2, {**answer, "live": {**live, "tasks": 1, "ok": False,\n'
_READING_RETURN = ('    modes["role_breakdown"] = "the command reports no breakdown of either population by '
                   'role"\n'
                   '    return {"ok": not violations, "diagnostic": violations[0] if violations else None, '
                   '**modes}\n')
_RECORD_VIOLATIONS = ('            violations += [f"{name}: {reason}" for reason in '
                      '_report_rejections(world, code, answer)]\n')
_SHARE_VIOLATIONS = ('                violations += [f"{name}: {reason}" for reason in '
                     '_agreement_rejections(answer["live"], BEYOND)]\n')

MUTANTS = [
    # The options a line is refused for, before any reading runs.
    {"name": "report_mode_refused_options_run_on", "file": _MODE,
     "anchor": "    if refused:\n", "replacement": "    if False:\n",
     "tests": [_T + "test_report_names_the_first_missing_number_first"]},
    {"name": "report_mode_diagnostic_names_the_last_refusal", "file": _MODE,
     "anchor": '"diagnostic": refused[0]}', "replacement": '"diagnostic": refused[-1]}',
     "tests": [_T + "test_report_names_the_first_missing_number_first"]},
    {"name": "report_mode_population_without_its_minimum_read", "file": _MODE,
     "anchor": "        if asked[minimum] is None:\n", "replacement": "        if False:\n",
     "tests": [_T + "test_report_refuses_a_population_asked_without_its_minimum["
                    "live---live---min-tasks]"]},
    {"name": "report_mode_line_without_population_read", "file": _MODE,
     "anchor": '    refused = [] if sides else ["unrecognized options: one of --live and '
               '--historical is required"]\n',
     "replacement": "    refused = []\n",
     "tests": [_T + "test_report_refuses_a_line_that_asks_for_no_population"]},
    {"name": "report_mode_number_left_out_read", "file": _MODE,
     "anchor": "                missing.setdefault(name, asking[0])\n", "replacement": "                pass\n",
     "tests": [_LEFT_OUT + "--hours---recheck-pilot]", _BOUNDED + "words0-refused0]"]},
    {"name": "report_mode_cohort_asked_by_its_hours_alone", "file": _MODE,
     "anchor": _NEEDS,
     "replacement": 'NEEDS = {PILOT: ("hours", "sessions", "deadline_s", "hold_ms"), '
                    'COVERAGE: ("hours",)}',
     "tests": [_BOUNDED + "words0-refused0]"]},
    {"name": "report_mode_pilot_read_without_its_cohort", "file": _MODE,
     "anchor": _NEEDS,
     "replacement": 'NEEDS = {PILOT: ("deadline_s", "hold_ms"), COVERAGE: ("hours", "sessions")}',
     "tests": [_LEFT_OUT + "--hours---recheck-pilot]", _BOUNDED + "words2-refused2]"]},
    # The numbers of the order: the least a line may ask and the most.
    {"name": "report_mode_hours_bounded_above", "file": _MODE,
     "anchor": 'MINIMA = {"min_tasks": 5, "min_historical_tasks": 5, "sessions": 50, "hours": 24}\n'
               'BOUNDS = {"deadline_s": 600, "hold_ms": 5000}\n',
     "replacement": 'MINIMA = {"min_tasks": 5, "min_historical_tasks": 5, "sessions": 50}\n'
                    'BOUNDS = {"deadline_s": 600, "hold_ms": 5000, "hours": 24}\n',
     "tests": [_T + "test_report_reads_the_hours_as_the_least_continuous_admission"]},
    {"name": "report_mode_cohort_floor_lowered", "file": _MODE,
     "anchor": '"sessions": 50, "hours": 24}', "replacement": '"sessions": 49, "hours": 23}',
     "tests": [_T + "test_report_reads_the_hours_as_the_least_continuous_admission", _HOURS_23]},
    {"name": "report_mode_minimum_below_order_read", "file": _MODE,
     "anchor": "        if asked[name] is not None and asked[name] < floor:\n",
     "replacement": "        if False:\n",
     "tests": [_HOURS_23, _SESSIONS_49]},
    {"name": "report_mode_bound_ceiling_raised", "file": _MODE,
     "anchor": 'BOUNDS = {"deadline_s": 600, "hold_ms": 5000}',
     "replacement": 'BOUNDS = {"deadline_s": 601, "hold_ms": 5001}',
     "tests": [_DEADLINE_601, _HOLD_5001]},
    {"name": "report_mode_bound_above_order_read", "file": _MODE,
     "anchor": "        elif asked[name] > ceiling:\n", "replacement": "        elif False:\n",
     "tests": [_DEADLINE_601, _HOLD_5001]},
    {"name": "report_mode_zero_bound_read", "file": _MODE,
     "anchor": "        if not asked[name] > 0:\n", "replacement": "        if False:\n",
     "tests": [_DEADLINE_0, _HOLD_0]},
    # What the mode owes.
    {"name": "report_mode_reading_owed_unasked", "file": _MODE,
     "anchor": "    return source in ALWAYS or any(asked[name] for name, holder in ASKS.items() "
               "if holder == source)\n",
     "replacement": "    return True\n",
     "tests": [_T + "test_report_owes_a_reading_only_where_an_option_asks_for_it["
                    "the working record's resumed ends-asking4-held4]"]},
    {"name": "report_mode_always_readings_unowed", "file": _MODE,
     "anchor": "    return source in ALWAYS or any(", "replacement": "    return False or any(",
     "tests": [_T + "test_report_owes_a_reading_only_where_an_option_asks_for_it["
                    "the working record's explicit task terminations-asking3-held3]"]},
    {"name": "report_mode_family_obligations_dropped", "file": _MODE,
     "anchor": '    rows = [{"source": family.name, "obligation": obligation}\n'
               '            for family in families if spec.enabled(family) for obligation in '
               'family.live]\n',
     "replacement": "    rows = []\n",
     "tests": [_PLAN_LINE]},
    {"name": "report_mode_role_of_sessions_unowed", "file": _MODE,
     "anchor": '    rows += [{"source": REPORT_FAMILY.name, "obligation": REPORT_ROLE}]\n',
     "replacement": "    pass\n",
     "tests": [_T + "test_report_owes_the_population_a_side_asks_for_and_no_other[live-words0]"]},
    {"name": "report_mode_population_unasked_side_owed", "file": _MODE,
     "anchor": "             for side, obligation in REPORT_POPULATIONS.items() if asked[side]]\n",
     "replacement": "             for side, obligation in REPORT_POPULATIONS.items()]\n",
     "tests": [_T + "test_report_owes_the_population_a_side_asks_for_and_no_other[historical-words1]"]},
    {"name": "report_mode_owed_readings_dropped", "file": _MODE,
     "anchor": '    rows += [{"mode": COMMAND, "kind": "live evidence", "source": source, '
               '"obligation": LIVE[source]}\n'
               '             for source in LIVE]\n',
     "replacement": "    rows += []\n",
     "tests": [_T + "test_report_owes_its_live_evidence_to_the_command"]},
    {"name": "report_mode_unreached_entry_not_owed", "file": _MODE,
     "anchor": "            for reason in (acceptance.unreached(entry),) if reason]\n",
     "replacement": "            for reason in ()]\n",
     "tests": [_T + "test_report_owes_each_product_function_a_family_names_and_the_delivery_lacks"]},
    {"name": "report_mode_owed_families_narrowed", "file": _MODE,
     "anchor": "    return [family for family in families if set(family.flags) & set(FAMILY_FLAGS)] "
               "+ [REPORT_FAMILY,\n"
               + " " * 87 + "PINNED_FAMILY]\n",
     "replacement": "    return [REPORT_FAMILY]\n",
     "tests": [_T + "test_the_family_flags_the_report_reads_are_those_of_its_own_row"]},
    {"name": "report_mode_pinned_family_unenabled", "file": _MODE,
     "anchor": " " * 87 + "PINNED_FAMILY]\n", "replacement": " " * 87 + "REPORT_FAMILY]\n",
     "tests": [_T + "test_the_family_flags_the_report_reads_are_those_of_its_own_row"]},
    {"name": "report_mode_pinned_rows_unrun", "file": _MODE,
     "anchor": "    code, run = acceptance.run_guarded(spec, (*families, REPORT_FAMILY, PINNED_FAMILY))\n",
     "replacement": "    code, run = acceptance.run_guarded(spec, (*families, REPORT_FAMILY))\n",
     "tests": [_T + "test_report_proves_the_pinned_judge_rows_with_each_of_its_paired_controls"]},
    {"name": "report_mode_pinned_rows_unowed", "file": _MODE,
     "anchor": "    rows += [{\"source\": PINNED_FAMILY.name, \"obligation\": obligation} for obligation in "
               "PINNED_FAMILY.live]\n",
     "replacement": "    rows += []\n",
     "tests": [_T + "test_report_owes_the_rows_of_the_pinned_judge_key_it_cannot_check"]},
    {"name": "report_mode_family_flag_unread", "file": _MODE,
     "anchor": 'FAMILY_FLAGS = ("deadline_scope", "require_class_coverage", "verify_common_mask",\n'
               '                "verify_phase_weights", "verify_populations")',
     "replacement": 'FAMILY_FLAGS = ("deadline_scope", "require_class_coverage", "verify_common_mask",\n'
                    '                "verify_phase_weights")',
     "tests": [_T + "test_the_family_flags_the_report_reads_are_those_of_its_own_row"]},
    # The exits the mode takes.
    {"name": "report_mode_defect_exits_two", "file": _MODE,
     "anchor": "    return code, report\n",
     "replacement": "    return (MISSING if code == acceptance.REJECTED else code), report\n",
     "tests": [_T + "test_report_answers_1_naming_a_reading_that_found_a_defect",
               _T + "test_report_answers_1_naming_a_control_that_escapes"]},
    {"name": "report_mode_clean_run_exits_zero", "file": _MODE,
     "anchor": '        return MISSING, {**report, "ok": False,\n',
     "replacement": '        return PROVED, {**report, "ok": True,\n',
     "tests": [_T + "test_report_proves_the_comparison_with_each_of_its_paired_controls"]},
    {"name": "report_mode_controls_unpaired", "file": _MODE,
     "anchor": '"require_positive_and_negative": True}',
     "replacement": '"require_positive_and_negative": False}',
     "tests": [_T + "test_report_proves_the_comparison_with_each_of_its_paired_controls"]},
    # The command's rows for the mode.
    {"name": "report_mode_adapter_unbound", "file": _COMMAND,
     "anchor": '                  "report": partial(acceptance_report.report, families=FAMILIES),\n',
     "replacement": '                  "report": None,\n',
     "tests": [_T + "test_report_refuses_a_line_that_asks_for_no_population"]},
    {"name": "report_mode_owed_rows_dropped_by_command", "file": _COMMAND,
     "anchor": "    rows += acceptance_automatic.owed(FAMILIES) + acceptance_report.owed(FAMILIES)\n",
     "replacement": "    rows += acceptance_automatic.owed(FAMILIES)\n",
     "tests": [_T + "test_report_owes_its_live_evidence_to_the_command"]},
    {"name": "report_mode_option_dropped_from_the_row", "file": _COMMAND,
     "anchor": '"--min-historical-tasks# --min-tasks# --recheck-pilot ',
     "replacement": '"--min-historical-tasks# --min-tasks# ',
     "tests": [_PLAN_LINE]},
    # The reading of the comparison on both its decisions.
    {"name": "report_comparison_population_count_unread", "file": _COMPARISON,
     "anchor": '        if given.get("tasks") != len(real):\n', "replacement": "        if False:\n",
     "tests": [_NAMED + "live-count-changed]"]},
    {"name": "report_comparison_hidden_exclusion_unread", "file": _COMPARISON,
     "anchor": "        if counted != world.excluded[side]:\n", "replacement": "        if False:\n",
     "tests": [_NAMED + "hidden-exclusion]"]},
    {"name": "report_comparison_short_population_compared", "file": _COMPARISON,
     "anchor": '            if given.get("error") != f"{len(real)} {short_of}, fewer than 5" '
               'or "phases" in given:\n',
     "replacement": "            if False:\n",
     "tests": [_NAMED + "short-named-otherwise]"]},
    {"name": "report_comparison_refused_population_read", "file": _COMPARISON,
     "anchor": '        if given.get("error") or "phases" not in given:\n',
     "replacement": "        if False:\n",
     "tests": [_NAMED + "five-refused]"]},
    {"name": "report_comparison_hidden_difference_unread", "file": _COMPARISON,
     "anchor": '        if given.get("ok") is not agreed:\n', "replacement": "        if False:\n",
     "tests": [_NAMED + "agrees-on-difference]", _NAMED + "differs-on-agreement]"]},
    {"name": "report_comparison_partial_comparison_read", "file": _COMPARISON,
     "anchor": '        if missing or set(given["phases"]) != set(BEYOND):\n',
     "replacement": "        if False:\n",
     "tests": [_NAMED + "no-phase]"]},
    {"name": "report_comparison_synthesized_epoch_read", "file": _COMPARISON,
     "anchor": '    if answer["live"].get("synthesized") != 0:\n', "replacement": "    if False:\n",
     "tests": [_NAMED + "synthesized-joined]"]},
    {"name": "report_comparison_exit_unread", "file": _COMPARISON,
     "anchor": "    if code != worst:\n", "replacement": "    if False:\n",
     "tests": [_NAMED + "exit-raised]"]},
    {"name": "report_comparison_worst_of_short_lowered", "file": _COMPARISON,
     "anchor": "        worst = max(worst, 2)\n", "replacement": "        worst = max(worst, 1)\n",
     "tests": [_NAMED + "exit-lowered-on-short]"]},
    {"name": "report_comparison_difference_unread_in_worst", "file": _COMPARISON,
     "anchor": '        worst = max(worst, 0 if given.get("ok") else 1)\n',
     "replacement": "        worst = max(worst, 0)\n",
     "tests": [_NAMED + "differs-with-exit-kept]"]},
    {"name": "report_comparison_one_population_read", "file": _COMPARISON,
     "anchor": '    if set(answer) != {"historical", "live"}:\n', "replacement": "    if False:\n",
     "tests": [_NAMED + "one-population]"]},
    # The paired controls: each changes the one reading it is the control of.
    {"name": "report_comparison_pooled_control_unchanged", "file": _COMPARISON,
     "anchor": '        return code, {**answer, "live": {**live, "tasks": 6}, '
               '"historical": {**historical, "tasks": 6}}\n',
     "replacement": "        return code, answer\n",
     "tests": [_CONTROL + "pooled-population]"]},
    {"name": "report_comparison_floor_control_unchanged", "file": _COMPARISON,
     "anchor": _FLOOR_RETURN + '                                      "error": "1 live task(s) under head h1, '
                                'fewer than 5"}}\n',
     "replacement": "        return code, answer\n",
     "tests": [_CONTROL + "per-version-floor]"]},
    {"name": "report_comparison_floor_control_keeps_exit", "file": _COMPARISON,
     "anchor": _FLOOR_RETURN, "replacement": '        return code, {**answer, "live": {**live, "tasks": 1, '
                                               '"ok": False,\n',
     "tests": [_CONTROL + "per-version-floor]"]},
    {"name": "report_comparison_hidden_exclusion_control_unchanged", "file": _COMPARISON,
     "anchor": '        return code, {**answer, "live": {**live, "live_tasks_without_transcript": 0}}\n',
     "replacement": "        return code, answer\n",
     "tests": [_CONTROL + "hidden-exclusion]"]},
    {"name": "report_comparison_filler_control_unchanged", "file": _COMPARISON,
     "anchor": '        return 2, {**answer, "live": {**live, "tasks": 5, "synthesized": 1}}\n',
     "replacement": "        return code, answer\n",
     "tests": [_CONTROL + "synthetic-filler]"]},
    {"name": "report_comparison_difference_control_unchanged", "file": _COMPARISON,
     "anchor": '    return 0, {**answer, "live": {**live, "ok": True}}\n',
     "replacement": "    return code, answer\n",
     "tests": [_CONTROL + "difference-hidden]"]},
    {"name": "report_comparison_control_runs_on_unread_record", "file": _COMPARISON,
     "anchor": '    if accepted:\n        raise ContractError(f"{fault}: the control\'s own record is not read '
               'as laid out: {accepted[0]}")\n',
     "replacement": '    if False:\n        raise ContractError(f"{fault}: the control\'s own record is not '
                    'read as laid out: {accepted[0]}")\n',
     "tests": [_T + "test_report_control_does_not_run_on_a_record_it_does_not_read_as_laid_out"]},
    {"name": "report_comparison_unknown_fault_read", "file": _COMPARISON,
     "anchor": '    if fault not in REPORT_FAULTS:\n        raise ContractError(f"the report family '
               'knows no fault {fault!r}")\n',
     "replacement": '    if False:\n        raise ContractError(f"the report family knows no fault '
                    '{fault!r}")\n',
     "tests": [_T + "test_report_names_a_fault_it_does_not_know"]},
    {"name": "report_comparison_fault_record_misnamed", "file": _COMPARISON,
     "anchor": '"hidden-exclusion": "unmatched"', "replacement": '"hidden-exclusion": "agreeing"',
     "tests": [_CONTROL + "hidden-exclusion]"]},
    # The reading of the comparison as a whole.
    {"name": "report_comparison_synthetic_delivery_unlocked", "file": _COMPARISON,
     "anchor": '    with mock.patch.object(compare, "load_driver", side_effect=AssertionError('
               '"a synthetic top-up started")):\n',
     "replacement": "    with contextlib.nullcontext():\n",
     "tests": [_T + "test_report_comparison_starts_no_synthetic_top_up"]},
    {"name": "report_comparison_record_answers_with_a_top_up", "file": _COMPARISON,
     "anchor": '"--premises", str(self.premises),\n',
     "replacement": '"--premises", str(self.premises), "--synthesize",\n',
     "tests": [_READING]},
    {"name": "report_comparison_role_unnamed", "file": _COMPARISON,
     "anchor": '    modes["role_breakdown"] = "the command reports no breakdown of either population '
               'by role"\n',
     "replacement": "    pass\n",
     "tests": [_READING]},
    {"name": "report_comparison_answer_read_as_laid_out", "file": _COMPARISON,
     "anchor": _RECORD_VIOLATIONS, "replacement": "            violations += []\n",
     "tests": [_DEFECT + "difference-laid-out-as-none]"]},
    {"name": "report_comparison_violation_names_no_record", "file": _COMPARISON,
     "anchor": _RECORD_VIOLATIONS,
     "replacement": "            violations += [reason for reason in _report_rejections(world, code, "
                    "answer)]\n",
     "tests": [_DEFECT + "difference-laid-out-as-none]"]},
    {"name": "report_comparison_laid_out_shares_unread", "file": _COMPARISON,
     "anchor": _SHARE_VIOLATIONS, "replacement": "                pass\n",
     "tests": [_DEFECT + "share-of-a-phase-changed]"]},
    {"name": "report_comparison_shares_names_no_record", "file": _COMPARISON,
     "anchor": _SHARE_VIOLATIONS,
     "replacement": "                violations += _agreement_rejections(answer[\"live\"], BEYOND)\n",
     "tests": [_DEFECT + "share-of-a-phase-changed]"]},
    {"name": "report_comparison_defect_not_found", "file": _COMPARISON,
     "anchor": _READING_RETURN,
     "replacement": '    modes["role_breakdown"] = "the command reports no breakdown of either '
                    'population by role"\n'
                    '    return {"ok": True, "diagnostic": violations[0] if violations else None, '
                    '**modes}\n',
     "tests": [_DEFECT + "difference-laid-out-as-none]"]},
]
