"""Mutants of the `deliveries` mode of the acceptance command (lib/telemetry/acceptance_deliveries.py),
of the walk and the authorization rule it reads from the history module, and of the lines that
wire the mode and its family into the command.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red.
"""
from __future__ import annotations

_DELIVERIES = "scripts/lib/telemetry/acceptance_deliveries.py"
_HISTORY = "scripts/lib/telemetry/acceptance_history.py"
_COMMAND = "scripts/telemetry-acceptance.py"
_T = "scripts/tests/test_telemetry_acceptance_deliveries.py::"

_MODE = _T + "test_the_mode_names_the_live_evidence_it_does_not_take_and_answers_2"
_OPTIONS = _T + "test_options_that_are_not_the_order_s_are_refused_before_any_reading_is_taken"
_CONTRACT = _T + "test_the_contract_command_of_the_order_holds_the_reading_of_the_recorded_deliveries"
_FAULT = _T + "test_each_fault_is_refused_by_the_family_alone_and_names_itself_first"
_ROW = _T + "test_the_row_of_the_contract_command_names_each_option_the_command_takes"
_NAMES = _T + "test_a_record_names_a_commit_by_its_id_and_by_nothing_else"
_REF = _T + "test_a_ref_named_as_an_id_is_not_read_and_the_id_names_its_own_commit"
_SHALLOW = _T + "test_a_record_read_in_a_shallow_repository_is_refused_and_read_as_no_clean_history"
_PAIR = _T + "test_a_pair_that_is_no_range_of_the_history_is_refused_for_its_record_alone"
_SHORT = _T + "test_a_walk_that_leaves_commits_out_is_no_census_whatever_it_holds"
_EXTRA = _T + "test_a_walk_that_holds_a_commit_rev_list_does_not_name_is_no_census"
_SIZE = _T + "test_a_walk_of_the_size_of_the_history_over_other_commits_is_no_census"
_CHRONOLOGY = _T + "test_the_first_parents_are_read_newest_first_and_give_the_chronology_of_the_deliveries"
_RESULTS = _T + "test_a_result_that_is_no_passing_result_is_refused_for_its_commit_alone"
_AGREEMENT = _T + "test_the_agreement_reaches_a_missing_task_trailer_and_no_missing_check"
_SHAPE = _T + "test_a_record_of_another_shape_is_refused_by_its_fields_and_indexed_no_further"
_SIDE = _T + "test_a_side_delivery_without_a_task_trailer_is_refused_by_its_own_line"
_TRAILER = _T + "test_a_commit_carries_one_task_trailer_or_none"
# One parameter of a parametrized test, each read on its own.
_OWN_COMMIT = _RESULTS + "[a commit with its own Task trailer-a failed exit]"
_AGREED_MERGE = _RESULTS + "[the merge the agreement names-the exit False]"
_CLEAN_SIDE = _AGREEMENT + "[nothing-a side delivery with its own Task trailer]"
_AGREED_OVER_MERGE = _AGREEMENT + "[the merge-a side delivery with its own Task trailer]"

MUTANTS = [
    # What a record may name a commit by.
    {"name": "deliveries_id_form_unread", "file": _DELIVERIES,
     "anchor": '    if not re.fullmatch(r"[0-9a-f]{4,40}", named):', "replacement": "    if False:",
     "tests": [_NAMES]},
    {"name": "deliveries_id_of_other_kind_read", "file": _DELIVERIES,
     "anchor": '    if kind != "commit":', "replacement": "    if False:",
     "tests": [_NAMES + "[the tree of the commit]"]},
    {"name": "deliveries_id_read_as_a_ref", "file": _DELIVERIES,
     "anchor": 'history.git_read(repo, "rev-parse", f"--disambiguate={named}").split()',
     "replacement": 'history.git_read(repo, "rev-parse", "--verify", "--end-of-options", named).split()',
     "tests": [_REF]},
    # The census of the history between a pair.
    {"name": "deliveries_census_by_count", "file": _DELIVERIES,
     "anchor": "    missed = sorted(listed - set(walked))\n    extra = sorted(set(walked) - listed)",
     "replacement": "    missed = sorted(listed - set(walked)) if len(listed) != len(walked) else []\n"
                    "    extra = sorted(set(walked) - listed) if len(walked) != len(listed) else []",
     "tests": [_SIZE]},
    {"name": "deliveries_census_misses_unread", "file": _DELIVERIES, "anchor": "    if missed:",
     "replacement": "    if False:", "tests": [_SHORT + "[the side delivery]"]},
    {"name": "deliveries_census_extra_unread", "file": _DELIVERIES, "anchor": "    if extra:",
     "replacement": "    if False:", "tests": [_EXTRA]},
    # The per-commit results.
    {"name": "deliveries_result_exit_unread", "file": _DELIVERIES,
     "anchor": '    return isinstance(result, dict) and type(result.get("exit")) is int and result["exit"] == 0',
     "replacement": '    return isinstance(result, dict) and type(result.get("exit")) is int', "tests": [_OWN_COMMIT]},
    {"name": "deliveries_result_exit_type_unread", "file": _DELIVERIES,
     "anchor": '    return isinstance(result, dict) and type(result.get("exit")) is int and result["exit"] == 0',
     "replacement": '    return isinstance(result, dict) and isinstance(result.get("exit"), int) and result["exit"] == 0',
     "tests": [_AGREED_MERGE]},
    {"name": "deliveries_failed_results_unread", "file": _DELIVERIES,
     "anchor": "    failed = sorted(commit for commit in walked if commit in recorded and not passed(recorded[commit]))",
     "replacement": "    failed = []", "tests": [_OWN_COMMIT]},
    {"name": "history_missing_result_unread", "file": _HISTORY, "anchor": "        if missing:",
     "replacement": "        if False:", "tests": [_CLEAN_SIDE]},
    {"name": "history_extra_result_unread", "file": _HISTORY, "anchor": "        if extra:",
     "replacement": "        if False:",
     "tests": [_T + "test_a_result_that_names_a_commit_outside_the_walk_is_refused_on_its_own"]},
    {"name": "history_results_optional", "file": _HISTORY, "anchor": "    if recorded is not None:",
     "replacement": "    if False:", "tests": [_CLEAN_SIDE]},
    # The shape of a record and the reading taken of one.
    {"name": "deliveries_empty_name_read", "file": _DELIVERIES,
     "anchor": '    if not (isinstance(record.get("name"), str) and record["name"]):',
     "replacement": '    if not isinstance(record.get("name"), str):', "tests": [_SHAPE + "[empty-name]"]},
    {"name": "deliveries_record_base_unread", "file": _DELIVERIES, "anchor": '    for field in ("base", "head"):',
     "replacement": '    for field in ("head",):', "tests": [_SHAPE + "[base-number]"]},
    {"name": "deliveries_record_results_shape_unread", "file": _DELIVERIES,
     "anchor": "    if results is not None and not isinstance(results, dict):", "replacement": "    if False:",
     "tests": [_SHAPE + "[results-list]"]},
    {"name": "deliveries_record_shape_indexed", "file": _DELIVERIES,
     "anchor": '    if refusals:\n        reading["refusals"] = refusals\n        return reading',
     "replacement": '    if False:\n        reading["refusals"] = refusals\n        return reading',
     "tests": [_SHAPE + "[record-list]"]},
    {"name": "deliveries_equal_pair_read", "file": _DELIVERIES, "anchor": "        if base == head:",
     "replacement": "        if False:", "tests": [_PAIR]},
    {"name": "deliveries_ancestry_unread", "file": _DELIVERIES,
     "anchor": "        if not history.is_ancestor(repo, base, head):", "replacement": "        if False:",
     "tests": [_PAIR]},
    {"name": "deliveries_refusal_unnumbered", "file": _DELIVERIES,
     "anchor": "f\"record {reading['position']}: {line}\"", "replacement": 'f"{line}"', "tests": [_SHALLOW]},
    {"name": "deliveries_records_shape_unread", "file": _DELIVERIES,
     "anchor": "    if not isinstance(deliveries, (list, tuple)):", "replacement": "    if False:",
     "tests": [_T + "test_records_that_are_no_list_are_refused_and_read_as_no_record"]},
    # The chronology of the first parents and the counts of the reading.
    {"name": "deliveries_first_parents_oldest_first", "file": _DELIVERIES,
     "anchor": "        walked = history.walked_trailers(repo, base, head)\n"
               '        first = history.git_read(repo, "rev-list", "--first-parent", f"{base}..{head}").split()',
     "replacement": "        walked = history.walked_trailers(repo, base, head)\n"
                    '        first = history.git_read(repo, "rev-list", "--first-parent", f"{base}..{head}").split()[::-1]',
     "tests": [_CHRONOLOGY]},
    {"name": "deliveries_distinct_commits_unread", "file": _DELIVERIES,
     "anchor": '            "commits": len(set().union(*walked)) if walked else 0,', "replacement": '            "commits": 0,',
     "tests": [_CHRONOLOGY]},
    {"name": "deliveries_first_parent_count_unread", "file": _DELIVERIES,
     "anchor": '            "first_parents": len(set().union(*first)) if first else 0,',
     "replacement": '            "first_parents": 0,', "tests": [_CHRONOLOGY]},
    # The agreement and the rule it reaches.
    {"name": "deliveries_results_dropped_for_agreed", "file": _DELIVERIES,
     "anchor": "+ history.chain_refusals(walked, recorded, agreed)",
     "replacement": "+ history.chain_refusals(\n"
                    "                        walked, {commit: result for commit, result in recorded.items() if commit not in agreed}, agreed)",
     "tests": [_AGREED_OVER_MERGE]},
    {"name": "deliveries_agreement_unread", "file": _DELIVERIES, "anchor": "+ history.chain_refusals(walked, recorded, agreed)",
     "replacement": "+ history.chain_refusals(walked, recorded)", "tests": [_AGREED_OVER_MERGE]},
    {"name": "history_trailer_rule_unread", "file": _HISTORY,
     "anchor": "for commit in sorted(walked) if commit not in agreed and not walked[commit])",
     "replacement": "for commit in sorted(walked) if False)", "tests": [_SIDE + "[no trailer-a merge with its own Task trailer]"]},
    {"name": "history_agreement_unread", "file": _HISTORY,
     "anchor": "for commit in sorted(walked) if commit not in agreed and not walked[commit])",
     "replacement": "for commit in sorted(walked) if not walked[commit])", "tests": [_AGREED_OVER_MERGE]},
    # The trailer of a commit message and the complete walk.
    {"name": "history_empty_task_trailer_read", "file": _HISTORY,
     "anchor": "    return values[0] if len(values) == 1 and values[0] else None",
     "replacement": "    return values[0] if len(values) == 1 else None", "tests": [_TRAILER + "[empty-trailer]"]},
    {"name": "history_two_task_trailers_read", "file": _HISTORY,
     "anchor": "    return values[0] if len(values) == 1 and values[0] else None",
     "replacement": "    return values[0] if values else None", "tests": [_TRAILER + "[two-trailers]"]},
    {"name": "history_task_key_case_unread", "file": _HISTORY, "anchor": 'if key == "Task"]',
     "replacement": 'if key.lower() == "task"]', "tests": [_TRAILER + "[lower-case-key]"]},
    {"name": "history_walk_first_parent_only", "file": _HISTORY,
     "anchor": '_git_bytes(repo, "log", "--format=%H%x01%B%x00", f"{base}..{head}")',
     "replacement": '_git_bytes(repo, "log", "--first-parent", "--format=%H%x01%B%x00", f"{base}..{head}")',
     "tests": [_CHRONOLOGY]},
    {"name": "history_walk_path_filtered", "file": _HISTORY,
     "anchor": '_git_bytes(repo, "log", "--format=%H%x01%B%x00", f"{base}..{head}")',
     "replacement": '_git_bytes(repo, "log", "--format=%H%x01%B%x00", f"{base}..{head}", "--", "second.txt")',
     "tests": [_CHRONOLOGY]},
    {"name": "history_shallow_read_as_complete", "file": _HISTORY,
     "anchor": '    if _git(repo, "rev-parse", "--is-shallow-repository") != "false":', "replacement": "    if False:",
     "tests": [_SHALLOW]},
    # The options of the mode and what it answers.
    {"name": "deliveries_switch_unread", "file": _DELIVERIES,
     "anchor": '    refused = [] if asked["require_agreed_k1"] else ["unrecognized options: --require-agreed-k1 is not asked"]',
     "replacement": "    refused = []", "tests": [_OPTIONS + "[no switch]"]},
    {"name": "deliveries_task_unread", "file": _DELIVERIES, "anchor": "        elif given != value:",
     "replacement": "        elif False:", "tests": [_OPTIONS + "[another task]"]},
    {"name": "deliveries_no_delivery_read", "file": _DELIVERIES,
     "anchor": "        if given is None or (isinstance(given, int) and given <= 0):", "replacement": "        if given is None:",
     "tests": [_OPTIONS + "[no delivery]"]},
    {"name": "deliveries_live_owed_unnamed", "file": _DELIVERIES,
     "anchor": "    live = [(FAMILY.name, obligation) for obligation in FAMILY.live] + list(LIVE.items())",
     "replacement": "    live = [(FAMILY.name, obligation) for obligation in FAMILY.live]", "tests": [_MODE]},
    {"name": "deliveries_private_reading_stands_for_records", "file": _DELIVERIES, "anchor": "    if code == PROVED:",
     "replacement": "    if False:", "tests": [_MODE]},
    {"name": "deliveries_owed_source_unnamed", "file": _DELIVERIES,
     "anchor": "f\"missing input: live evidence for {first['source']}: {first['obligation']}\"",
     "replacement": '"missing input: live evidence"', "tests": [_MODE]},
    {"name": "deliveries_family_on_its_own_switch_alone", "file": _DELIVERIES,
     "anchor": '    "delivery-chain", ("require_agreed_k1", "verify_authorization_chain"), delivery_chain_positive,',
     "replacement": '    "delivery-chain", ("require_agreed_k1",), delivery_chain_positive,', "tests": [_CONTRACT]},
    # The lines that wire the mode and its family into the command.
    {"name": "deliveries_family_unwired_from_the_command", "file": _COMMAND, "anchor": "*acceptance_deliveries.FAMILIES)",
     "replacement": ")", "tests": [_CONTRACT]},
    {"name": "deliveries_switch_absent_from_the_contract_row", "file": _COMMAND,
     "anchor": '"--meter-deadline-s# --offline --require-agreed-k1 --require-class-coverage "',
     "replacement": '"--meter-deadline-s# --offline --require-class-coverage "',
     "tests": [_ROW]},
    # The switch itself is removed from the families' table, so the parser of the contract
    # command no longer takes it: the row of the table names an option the command refuses.
    {"name": "deliveries_switch_undeclared", "file": _COMMAND, "anchor": '"require_agreed_k1": "--require-agreed-k1",',
     "replacement": "", "tests": [_ROW, _FAULT + "[short-census-its own switch]"]},
    {"name": "deliveries_mode_unwired", "file": _COMMAND, "anchor": '"deliveries": acceptance_deliveries.deliveries,',
     "replacement": '"deliveries-none": acceptance_deliveries.deliveries,', "tests": [_MODE]},
]
