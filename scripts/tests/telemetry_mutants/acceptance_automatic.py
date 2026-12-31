"""Mutants of the `automatic` mode of the acceptance command: the adapter
(lib/telemetry/acceptance_automatic.py) and the parts of the acceptance harness
(lib/telemetry/acceptance.py) it is the first user of: the guard a contract run is made
inside, the fault matrix that tells a fault which gave no verdict from one that escaped, and
a matrix the command line holds to one fault, the order's negative control.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_ADAPTER = "scripts/lib/telemetry/acceptance_automatic.py"
_HARNESS = "scripts/lib/telemetry/acceptance.py"
_T = "scripts/tests/test_telemetry_acceptance_automatic.py::"
_A = "scripts/tests/test_telemetry_acceptance.py::"


def _read(number: int, answer: str) -> str:
    """The parameter of the test of a git read that fails or cannot answer."""
    why = ("git could not be run", "git could not read whether a tracked path differs from the commit",
           "git could not read whether an untracked path under scripts/",
           "git could not read whether a tracked path is marked so git reports no change of it")
    return f"{number}-{answer}-{why[number]}"


_FAILED_READS = _T + "test_a_read_of_git_that_fails_or_cannot_answer_leaves_the_candidate_unidentified["
_PATHS = _T + "test_a_path_a_run_could_load_beside_the_commit_leaves_the_candidate_unidentified["
_MARKS = _T + "test_a_path_git_is_told_not_to_report_changes_of_is_not_read_as_unchanged["
_MOVED = _T + "test_a_tree_that_moved_while_the_run_read_it_leaves_no_verdict["
_HELD = _T + "test_the_order_s_negative_control_line_is_one_run_held_to_its_fault["
_UNFINISHED = _T + "test_the_negative_control_line_answers_2_on_a_stand_that_is_not_completed["

MUTANTS = [
    # How the candidate's tree is read.
    {"name": "automatic_commit_read_not_held_to_two_names", "file": _ADAPTER,
     "anchor": "    if code != 0 or len(ids.split()) != 2:", "replacement": "    if code != 0:",
     "tests": [_T + "test_a_commit_read_that_answers_no_commit_and_tree_is_not_read_as_one[one name]",
               _T + "test_a_commit_read_that_answers_no_commit_and_tree_is_not_read_as_one[three names]"]},
    {"name": "automatic_git_that_cannot_be_run_read_as_an_empty_answer", "file": _ADAPTER,
     "anchor": "    if code is None:", "replacement": "    if False:",
     "tests": [_T + "test_a_read_of_git_that_takes_too_long_is_not_waited_for", _FAILED_READS +
               _read(0, "raises") + "]"]},
    {"name": "automatic_untracked_paths_under_scripts_not_read", "file": _ADAPTER,
     "anchor": '                                           "scripts"), list),',
     "replacement": '                                           "no-such-directory"), list),',
     "tests": [_PATHS + "<lambda>-expected3]"]},
    {"name": "automatic_untracked_paths_read_as_tracked_differences", "file": _ADAPTER,
     "anchor": '("status", "--porcelain", "--untracked-files=no"),',
     "replacement": '("status", "--porcelain", "--untracked-files=all"),',
     "tests": [_T + "test_an_untracked_path_outside_scripts_changes_nothing_a_run_loads",
               _PATHS + "<lambda>-expected4]"]},
    {"name": "automatic_marks_not_read", "file": _ADAPTER,
     "anchor": '("ls-files", "-v"), _marked)):', "replacement": '("ls-files", "-v"), list)):',
     "tests": [_MARKS + "--assume-unchanged-assume-unchanged]", _MARKS + "--skip-worktree-skip-worktree]"]},
    {"name": "automatic_skip_worktree_read_by_one_letter", "file": _ADAPTER,
     "anchor": '                 + (["skip-worktree"] if tag in "Ss" else []))',
     "replacement": '                 + (["skip-worktree"] if tag == "S" else []))',
     "tests": [_T + "test_a_path_that_carries_both_marks_is_read_as_marked_with_both",
               _T + "test_a_tag_of_the_listing_is_read_by_what_it_tells_and_not_by_its_letter"]},
    {"name": "automatic_assume_unchanged_read_by_one_letter", "file": _ADAPTER,
     "anchor": '        marks = ((["assume-unchanged"] if tag.islower() else [])',
     "replacement": '        marks = ((["assume-unchanged"] if tag == "h" else [])',
     "tests": [_T + "test_a_path_that_carries_both_marks_is_read_as_marked_with_both",
               _T + "test_a_tag_of_the_listing_is_read_by_what_it_tells_and_not_by_its_letter"]},
    {"name": "automatic_marked_path_read_short", "file": _ADAPTER,
     "anchor": "marked.append(f\"{', '.join(marks)}: {line[2:]}\")",
     "replacement": "marked.append(f\"{', '.join(marks)}: {line[3:]}\")",
     "tests": [_MARKS + "--assume-unchanged-assume-unchanged]", _MARKS + "--skip-worktree-skip-worktree]",
               _T + "test_a_path_that_carries_both_marks_is_read_as_marked_with_both"]},
    {"name": "automatic_every_tracked_path_read_as_marked", "file": _ADAPTER,
     "anchor": "        if marks:", "replacement": "        if True:",
     "tests": [_T + "test_a_clean_checkout_is_identified_by_its_commit_and_its_tree"]},
    {"name": "automatic_read_that_fails_read_as_no_difference", "file": _ADAPTER,
     "anchor": "        if code != 0:\n            changes.append(f\"git could not read whether {difference}\")",
     "replacement": "        if False:\n            changes.append(f\"git could not read whether {difference}\")",
     "tests": [_FAILED_READS + _read(number, answer) + "]"
               for number in (1, 2, 3) for answer in ("raises", "no code")]},
    {"name": "automatic_differences_leave_the_candidate_identified", "file": _ADAPTER,
     "anchor": '    candidate["identified"] = not changes', "replacement": '    candidate["identified"] = True',
     "tests": [_PATHS + "<lambda>-expected0]", _PATHS + "<lambda>-expected3]",
               _MARKS + "--skip-worktree-skip-worktree]"]},
    {"name": "automatic_own_tree_read_somewhere_else", "file": _ADAPTER,
     "anchor": "    root = Path(tree) if tree is not None else acceptance.SCRIPTS.parent",
     "replacement": '    root = Path(tree) if tree is not None else Path("/")',
     "tests": [_T + "test_the_command_reads_its_own_tree_by_default"]},
    # How git is run.
    {"name": "automatic_repository_of_the_environment_kept", "file": _ADAPTER,
     "anchor": "                                   if not name.startswith(GIT_INHERITED)} | GIT_OWN)",
     "replacement": "                                   if True} | GIT_OWN)",
     "tests": [_T + "test_git_is_run_with_the_environment_of_the_run_minus_the_paths_it_names",
               _T + "test_a_repository_the_environment_names_is_not_read_in_place_of_the_tree"]},
    {"name": "automatic_optional_lock_left_to_the_environment", "file": _ADAPTER,
     "anchor": 'GIT_OWN = {"GIT_OPTIONAL_LOCKS": "0", ', "replacement": "GIT_OWN = {",
     "tests": [_T + "test_git_is_run_with_the_environment_of_the_run_minus_the_paths_it_names"]},
    # The pair is removed as a whole: this git takes the pair's presence alone as the switch and
    # reads no value, so a control that changes the value proves nothing.
    {"name": "automatic_replacement_refs_read", "file": _ADAPTER,
     "anchor": '"GIT_NO_REPLACE_OBJECTS": "1", ', "replacement": "",
     "tests": [_T + "test_a_replacement_ref_of_the_repository_is_no_part_of_the_candidate"]},
    {"name": "automatic_git_failure_raised", "file": _ADAPTER,
     "anchor": "                              check=False, timeout=GIT_TIMEOUT_S,",
     "replacement": "                              check=True, timeout=GIT_TIMEOUT_S,",
     "tests": [_T + "test_a_directory_that_is_no_repository_is_unidentified_and_no_refusal_is_raised",
               _T + "test_a_repository_with_no_commit_is_unidentified"]},
    {"name": "automatic_git_that_takes_too_long_not_caught", "file": _ADAPTER,
     "anchor": "    except (OSError, subprocess.TimeoutExpired) as error:",
     "replacement": "    except OSError as error:",
     "tests": [_T + "test_a_read_of_git_that_takes_too_long_is_not_waited_for"]},
    # The options.
    {"name": "automatic_no_meter_deadline_read_as_given", "file": _ADAPTER,
     "anchor": "    if deadline is None:", "replacement": "    if False:",
     "tests": [_T + "test_a_meter_deadline_that_is_no_ask_runs_no_family["
               "argv0-missing input: --meter-deadline-s is not given]",
               _T + "test_the_report_is_json_on_stdout"]},
    {"name": "automatic_zero_meter_deadline_read_as_given", "file": _ADAPTER,
     "anchor": "    if deadline <= 0:", "replacement": "    if deadline < 0:",
     "tests": [_T + "test_a_meter_deadline_that_is_no_ask_runs_no_family["
               "argv1-unrecognized option value: --meter-deadline-s 0 is no positive number of seconds]"]},
    {"name": "automatic_option_refusal_run_anyway", "file": _ADAPTER,
     "anchor": "    if refused:\n        return MISSING, {**report, ",
     "replacement": "    if False:\n        return MISSING, {**report, ",
     "tests": [_T + "test_a_meter_deadline_that_is_no_ask_runs_no_family["
               "argv0-missing input: --meter-deadline-s is not given]"]},
    # What the mode runs and owes.
    {"name": "automatic_owner_left_out_of_the_run", "file": _ADAPTER,
     "anchor": "    code, run = acceptance.run_guarded(spec, (*families, OWNER))",
     "replacement": "    code, run = acceptance.run_guarded(spec, tuple(families))",
     "tests": [_T + "test_the_owner_s_control_is_pending_while_the_delivery_holds_no_path_for_it"]},
    {"name": "automatic_families_not_enabled_owed_live_evidence", "file": _ADAPTER,
     "anchor": "    enabled = [family for family in (*families, OWNER) if spec.enabled(family)]",
     "replacement": "    enabled = [family for family in (*families, OWNER)]",
     "tests": [_T + "test_the_live_evidence_of_the_enabled_families_is_owed_unless_the_run_is_offline"]},
    {"name": "automatic_live_evidence_required_of_an_offline_run", "file": _ADAPTER,
     "anchor": "    if not spec.offline and owed_live:", "replacement": "    if owed_live:",
     "tests": [_T + "test_the_live_evidence_of_the_enabled_families_is_owed_unless_the_run_is_offline"]},
    {"name": "automatic_live_evidence_never_a_missing_input", "file": _ADAPTER,
     "anchor": "    if not spec.offline and owed_live:\n        return MISSING, {**report, ",
     "replacement": "    if False:\n        return MISSING, {**report, ",
     "tests": [_T + "test_the_live_evidence_of_the_enabled_families_is_owed_unless_the_run_is_offline"]},
    {"name": "automatic_owner_live_evidence_not_owed", "file": _ADAPTER,
     "anchor": "            for family in (*families, OWNER) for obligation in family.live]",
     "replacement": "            for family in tuple(families) for obligation in family.live]",
     "tests": [_T + "test_what_the_mode_owes_is_its_live_evidence_and_each_product_function_it_lacks"]},
    {"name": "automatic_functions_the_delivery_lacks_read_as_reached", "file": _ADAPTER,
     "anchor": "    return [reason for reason in (acceptance.unreached(entry) for entry in ENTRIES) if reason]",
     "replacement": "    return [reason for reason in (acceptance.unreached(entry) for entry in ENTRIES)]",
     "tests": [_T + "test_a_product_function_the_delivery_holds_is_not_owed",
               _T + "test_what_the_mode_owes_is_its_live_evidence_and_each_product_function_it_lacks",
               _T + "test_the_owner_s_control_is_pending_while_the_delivery_holds_no_path_for_it"]},
    # What a verdict says about the candidate.
    {"name": "automatic_only_a_proof_bound_to_the_candidate", "file": _ADAPTER,
     "anchor": "    if code in (PROVED, REJECTED):", "replacement": "    if code == PROVED:",
     "tests": [_T + "test_a_refusal_of_the_fault_on_a_tree_that_is_not_identified_is_no_negative_control",
               _T + "test_a_refusal_of_another_run_on_a_tree_that_is_not_identified_is_withdrawn_too"]},
    {"name": "automatic_verdicts_not_bound_to_the_candidate", "file": _ADAPTER,
     "anchor": "    if code in (PROVED, REJECTED):", "replacement": "    if False:",
     "tests": [_T + "test_a_proof_on_a_tree_that_is_not_identified_is_missing_evidence",
               _T + "test_a_refusal_of_the_fault_on_a_tree_that_is_not_identified_is_"
               "no_negative_control"]},
    {"name": "automatic_fault_refusal_read_as_the_control_on_any_tree", "file": _ADAPTER,
     "anchor": "    if code == REJECTED and fault is not None:", "replacement": "    if False:",
     "tests": [_T + "test_a_refusal_of_the_fault_on_a_tree_that_is_not_identified_is_no_negative_control"]},
    {"name": "automatic_differences_compared_in_the_order_read", "file": _ADAPTER,
     "anchor": "    moved = _moved(before, after)\n    if moved:",
     "replacement": "    moved = _moved(before, after) or (None if before == after else 'the lists differ')\n"
                    "    if moved:",
     "tests": [_T + "test_the_same_differences_read_in_another_order_are_no_move"]},
    {"name": "automatic_difference_read_after_the_run_unread", "file": _ADAPTER,
     "anchor": "    came = [change for change in after[\"changes\"] if change not in before[\"changes\"]]",
     "replacement": "    came = []",
     "tests": [_MOVED + "difference-appeared]"]},
    {"name": "automatic_tree_that_moved_read_as_still", "file": _ADAPTER,
     "anchor": "    if moved:\n        return f\"the delivery tree changed during the run: ",
     "replacement": "    if False:\n        return f\"the delivery tree changed during the run: ",
     "tests": [_MOVED + name + "]" for name in ("commit-landed", "commit-replaced",
                                                "difference-appeared", "difference-went-away")]},
    {"name": "automatic_tree_read_once", "file": _ADAPTER,
     "anchor": "    after = candidate_tree()\n", "replacement": "    after = before\n",
     "tests": [_MOVED + "commit-landed]", _MOVED + "difference-appeared]"]},
    {"name": "automatic_what_the_run_found_read_without_its_diagnostic", "file": _ADAPTER,
     "anchor": '            found = {"exit": code, "diagnostic": run.get("diagnostic")}',
     "replacement": '            found = {"exit": code, "diagnostic": None}',
     "tests": [_T + "test_a_refusal_of_the_fault_on_a_tree_that_is_not_identified_is_no_negative_control",
               _T + "test_a_refusal_of_another_run_on_a_tree_that_is_not_identified_is_withdrawn_too"]},
    {"name": "automatic_candidate_reported_from_before_the_run", "file": _ADAPTER,
     "anchor": '              "candidate": after}', "replacement": '              "candidate": before}',
     "tests": [_MOVED + "difference-appeared]", _MOVED + "commit-replaced]"]},
    # The guard and the matrix of the acceptance harness.
    {"name": "automatic_fault_that_gave_no_verdict_read_as_escaped", "file": _HARNESS,
     "anchor": "            if code == MISSING_EVIDENCE:\n                not_run.append(fault)",
     "replacement": "            if False:\n                not_run.append(fault)",
     "tests": [_A + "test_a_fault_whose_run_gave_no_verdict_is_neither_refused_nor_admitted"]},
    {"name": "automatic_faults_without_a_verdict_read_as_a_passing_matrix", "file": _HARNESS,
     "anchor": "    if not_run:\n        return EXIT_HARNESS_DEFECT, {**report, ",
     "replacement": "    if False:\n        return EXIT_HARNESS_DEFECT, {**report, ",
     "tests": [_A + "test_a_fault_whose_run_gave_no_verdict_is_neither_refused_nor_admitted",
               _T + "test_the_fault_matrix_names_the_owner_s_fault_as_unreachable_not_as_refused"]},
    {"name": "automatic_guard_passes_a_refused_write_on", "file": _HARNESS,
     "anchor": "            return run_contracts(spec, families)\n    except ContractError as err:\n"
               "        return EXIT_HARNESS_DEFECT, {\"ok\": False, ",
     "replacement": "            return run_contracts(spec, families)\n    except ContractError:\n        raise\n"
                    "    return EXIT_HARNESS_DEFECT, {\"ok\": False, ",
     "tests": [_T + "test_an_attempt_on_the_working_telemetry_fails_the_run_as_a_whole"]},
    # A matrix the command line holds to one fault, the order's negative control.
    {"name": "automatic_matrix_held_to_a_fault_exits_with_the_whole_matrix", "file": _HARNESS,
     "anchor": "                return (code, report) if spec.fault is None else _held_to(spec, families, report)",
     "replacement": "                return code, report",
     "tests": [_A + "test_a_matrix_held_to_one_fault_exits_with_that_fault_s_row", _HELD + "order0]",
               _HELD + "order1]"]},
    {"name": "automatic_fault_the_matrix_does_not_own_read_as_held", "file": _HARNESS,
     "anchor": "    if fault not in rows:", "replacement": "    if False:",
     "tests": [_A + "test_a_matrix_held_to_one_fault_exits_with_that_fault_s_row", _HELD + "order0]"]},
    {"name": "automatic_row_that_gave_no_verdict_read_as_refused", "file": _HARNESS,
     "anchor": "    return (rows[fault][\"exit\"],", "replacement": "    return (REJECTED,",
     "tests": [_A + "test_a_matrix_held_to_one_fault_exits_with_that_fault_s_row",
              _A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand"]},
    {"name": "automatic_held_to_fault_left_out_of_the_report", "file": _HARNESS,
     "anchor": "\"ok\": rows[fault][\"exit\"] == PROVED, \"held_to\": fault,",
     "replacement": "\"ok\": rows[fault][\"exit\"] == PROVED,",
     "tests": [_A + "test_a_matrix_held_to_one_fault_exits_with_that_fault_s_row", _HELD + "order0]"]},
    # The fault held to decides only on a completed stand.
    {"name": "automatic_stand_a_fault_gave_no_verdict_on_read_as_completed", "file": _HARNESS,
     "anchor": "    if unfinished or others:", "replacement": "    if others:",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand",
               _UNFINISHED + "order0]", _UNFINISHED + "order1]"]},
    {"name": "automatic_fault_escaped_beside_the_one_held_to_read_as_no_escaped", "file": _HARNESS,
     "anchor": "    if unfinished or others:", "replacement": "    if unfinished:",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand",
               _UNFINISHED + "order0]", _UNFINISHED + "order1]"]},
    {"name": "automatic_reason_a_held_to_stand_is_not_completed_by_is_swapped", "file": _HARNESS,
     "anchor": "        why = (report[\"diagnostic\"] if unfinished else", "replacement":
         "        why = (report[\"diagnostic\"] if others else",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand"]},
    {"name": "automatic_held_to_control_that_did_not_prove_read_as_proved", "file": _HARNESS,
     "anchor": "    if control.kind != \"proved\":", "replacement": "    if False:",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand",
               _UNFINISHED + "order0]", _UNFINISHED + "order1]"]},
    {"name": "automatic_family_with_no_positive_path_read_as_a_run_one", "file": _HARNESS,
     "anchor": "    if family.positive is None:\n        return Verdict(family.name, \"missing\", "
               "f\"family {family.name} names no positive path\")",
     "replacement": "    if False:\n        pass",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand", _T +
               "test_the_owner_s_control_is_pending_while_the_delivery_holds_no_path_for_it"]},
    # Two families name one fault: the family that decided the row is the one whose
    # positive mode is the control, not the first family that names the fault.
    {"name": "automatic_control_of_a_shared_fault_read_from_the_first_family_naming_it", "file": _HARNESS,
     "anchor": "    owner = next(family for family in families if family.name == rows[fault][\"family\"])",
     "replacement": "    owner = next(family for family in families if fault in family.faults)",
     "tests": [_A + "test_a_matrix_held_to_a_fault_decides_only_on_a_completed_stand"]},
]
