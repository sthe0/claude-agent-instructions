"""Mutants of the `suite` mode of the acceptance command (lib/telemetry/acceptance_suite.py):
how a node is read as executed, how the report is read whole, what the tree and the audited
baseline ask of a run, how the subjects of the order are met, what leaves a run without a
verdict, when a run is not started, and how a command that the supervisor of the machine refused to
start or ended is read.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_SUITE = "scripts/lib/telemetry/acceptance_suite.py"
_T = "scripts/tests/test_telemetry_acceptance_suite.py::"

_STATE = _T + "test_a_node_is_executed_only_by_one_passed_report_of_each_phase"
_REPORT = _T + "test_a_report_that_cannot_be_read_whole_is_a_defect_and_no_result"
_UNFINISHED = _T + "test_a_run_that_did_not_end_by_itself_has_no_result"
_JUDGED = _T + "test_what_the_run_collected_is_judged_against_the_tree_and_the_baseline"
_SUBJECT = _T + "test_a_subject_is_met_by_its_named_tests_and_refused_for_a_control_not_run_or_a_part_owed"
_LISTING = _T + "test_the_collection_of_the_report_is_held_against_pytest_s_own_listing"
_NO_RUN = _T + "test_a_second_competitor_whose_slot_is_taken_is_not_started_and_takes_nothing"
_ARGV = _T + "test_no_command_of_the_mode_is_given_addopts_a_session_or_the_report_of_another_run"
_OPTIONS = _T + "test_the_options_that_make_the_check_are_required_and_no_run_starts_without_them"
_END = _T + "test_what_a_run_leaves_behind_it_is_ended_with_it"
_KEPT = _T + "test_a_command_keeps_the_slot_and_the_reservation_where_the_mode_ends_before_it_does"
_GIVEN = _T + "test_each_command_of_the_mode_is_given_the_slot_and_the_reservation["
_ANOTHER = _T + "test_another_heavy_operation_keeps_the_mode_out_though_a_slot_is_free"
_REFUSED_DIR = _T + "test_a_slot_directory_that_is_not_this_users_own_refuses_the_mode_before_anything_is_taken["
_ALONE = _T + "test_the_reservation_alone_is_not_made_in_a_slot_directory_that_is_a_link"
_MOVED = _T + "test_a_slot_directory_that_became_a_link_while_a_slot_was_taken_refuses_the_reservation["
_SUPERVISOR = "scripts/lib/cap_own_tasks.py"
_GUARDED = _T + "test_why_a_guard_ended_a_command_is_read_from_its_own_line_with_its_own_exit["
_LISTED = _T + "test_a_listing_that_the_real_supervisor_ends_for_a_guard_is_read_as_started_and_ended"
_STARTED = _T + "test_a_listing_that_was_started_however_it_ended_is_no_run_that_was_not_started["
_REFUSED_REAL = _T + "test_a_command_that_the_real_supervisor_refuses_before_its_start_is_a_run_that_was_not_started"
_REFUSED = _T + "test_only_a_log_that_is_one_line_saying_nothing_was_started_is_read_as_a_refusal["

MUTANTS = [
    # A node is executed only by one passed report of each of the three phases, after its collection.
    {"name": "suite_node_read_as_executed_without_a_collection",
     "file": _SUITE, "anchor": 'and set(seen) == {"collected", *PHASES}:', "replacement": "and True:",
     "tests": [_STATE + "[never-collected]"]},
    {"name": "suite_phase_that_failed_or_was_skipped_read_as_a_missing_report",
     "file": _SUITE, "anchor": 'return f"{seen[phase]} in {phase}"', "replacement": 'return f"{seen[phase]} in call"',
     "tests": [_STATE + "[failed-in-call]", _STATE + "[skipped-in-setup]"]},
    # Nothing is concluded from a report that holds a defect.
    {"name": "suite_a_defect_of_the_report_read_as_nothing",
     "file": _SUITE, "anchor": "    if defects:\n        executed, failed = frozenset(), []",
     "replacement": "    if False:\n        executed, failed = frozenset(), []",
     "tests": [_REPORT + "[call-twice]", _REPORT + "[setup-after-teardown]"]},
    {"name": "suite_json_key_given_twice_read_as_its_last_value",
     "file": _SUITE, "anchor": "line = json.loads(raw, object_pairs_hook=_object)", "replacement": "line = json.loads(raw)",
     "tests": [_REPORT + "[key-given-twice]"]},
    {"name": "suite_line_that_is_no_object_read_as_one",
     "file": _SUITE, "anchor": '                defects.append(f"line {number}: not an object")',
     "replacement": "                pass",
     "tests": [_REPORT + "[not-an-object]"]},
    {"name": "suite_line_that_is_neither_a_collection_nor_a_report_read_as_one",
     "file": _SUITE,
     "anchor": '                defects.append(f"line {number}: neither a collection nor a report of one node")',
     "replacement": "                pass", "tests": [_REPORT + "[neither]"]},
    {"name": "suite_node_collected_twice_read_as_once",
     "file": _SUITE, "anchor": '                    defects.append(f"{node}: collected twice")',
     "replacement": "                    pass",
     "tests": [_REPORT + "[collected-twice]"]},
    {"name": "suite_phase_or_outcome_the_reader_does_not_know_read_as_known",
     "file": _SUITE, "anchor": "            if when not in PHASES or outcome not in OUTCOMES:",
     "replacement": "            if False:",
     "tests": [_REPORT + "[unknown-phase]", _REPORT + "[unknown-outcome]"]},
    {"name": "suite_report_for_a_node_never_collected_read_as_a_report",
     "file": _SUITE,
     "anchor": '                defects.append(f"{node}: reported for a node the run never collected")',
     "replacement": "                pass", "tests": [_REPORT + "[never-collected]"]},
    {"name": "suite_phase_reported_twice_read_as_once",
     "file": _SUITE, "anchor": '                defects.append(f"{node}: {when} reported twice")',
     "replacement": "                pass",
     "tests": [_REPORT + "[call-twice]"]},
    {"name": "suite_phase_reported_out_of_its_order_read_as_in_order",
     "file": _SUITE, "anchor": '                defects.append(f"{node}: {when} reported after {PHASES[last[node]]}")',
     "replacement": "                pass", "tests": [_REPORT + "[setup-after-teardown]"]},
    # What the tree defines and the baseline audited is asked of the run, never read from its report.
    {"name": "suite_test_the_tree_defines_and_the_run_did_not_collect_read_as_executed",
     "file": _SUITE,
     "anchor": '    rejected += [f"{name} is defined by the tree and was not collected" '
               'for name in sorted(set(expected) - stems)]',
     "replacement": "    rejected += []", "tests": [_JUDGED]},
    {"name": "suite_audited_node_the_run_did_not_execute_read_as_executed",
     "file": _SUITE, "anchor": '        rejected += [f"an audited node was not executed: {node}" for node in absent[:5]]',
     "replacement": "        rejected += []", "tests": [_JUDGED]},
    {"name": "suite_audited_file_gone_from_the_tree_read_as_present",
     "file": _SUITE, "anchor": '        rejected += [f"the audited file {file} is gone from the tree" for file in lost]',
     "replacement": "        rejected += []", "tests": [_JUDGED]},
    # How the collection of the report is held against pytest's own listing.
    {"name": "suite_listing_that_ended_badly_read_as_whole",
     "file": _SUITE, "anchor": '    if listing["exit"] != 0:', "replacement": "    if False:", "tests": [_LISTING]},
    {"name": "suite_listing_that_did_not_end_read_as_whole",
     "file": _SUITE, "anchor": '    if listing["timed_out"]:', "replacement": "    if False:", "tests": [_LISTING]},
    {"name": "suite_collection_of_the_report_not_held_against_pytest_s_listing",
     "file": _SUITE, "anchor": "    if listed != held:", "replacement": "    if False:", "tests": [_LISTING]},
    # How a subject is met: by its named tests, each executed, and never while a part is owed.
    {"name": "suite_control_named_with_a_parameter_read_as_undefined_by_the_tree",
     "file": _SUITE, "anchor": "    in_the_tree = [name for name, _ in full if _stem(name) in defined]",
     "replacement": "    in_the_tree = [name for name, _ in full if name in defined]", "tests": [_SUBJECT]},
    {"name": "suite_control_defined_and_not_executed_read_as_executed",
     "file": _SUITE, "anchor": "                for name in in_the_tree if name not in met]",
     "replacement": "                for name in ()]",
     "tests": [_SUBJECT]},
    {"name": "suite_control_executed_only_by_a_variant_read_as_not_executed",
     "file": _SUITE, "anchor": "    met = [name for name, _ in full if name in executed or name in stems]",
     "replacement": "    met = [name for name, _ in full if name in executed]", "tests": [_SUBJECT]},
    {"name": "suite_part_owed_by_a_subject_read_as_proved",
     "file": _SUITE, "anchor": '    refused += [f"the subject {subject[0]} is owed: {part}" for part in owed]',
     "replacement": "    refused += []",
     "tests": [_SUBJECT, _T + "test_a_part_of_a_subject_that_no_test_proves_refuses_the_run_whatever_else_passed"]},
    {"name": "suite_parametrized_name_executed_by_another_variant",
     "file": _SUITE, "anchor": 'if name not in executed and ("[" in name or _stem(name) not in stems)})',
     "replacement": 'if name not in executed and ("[" not in name and _stem(name) not in stems)})',
     "tests": [_T + "test_a_name_with_a_parameter_is_executed_only_by_that_node_and_a_bare_name_by_its_function"]},
    {"name": "suite_controls_of_the_shared_roots_not_read_when_asked_for",
     "file": _SUITE,
     "anchor": "    subjects = CONTROLS[:ALWAYS_SUBJECTS if not args.require_shared_root_controls "
               "else len(CONTROLS)]",
     "replacement": "    subjects = CONTROLS[:ALWAYS_SUBJECTS]",
     "tests": [_T + "test_a_debt_of_the_last_four_subjects_is_read_only_when_their_controls_are_asked_for"]},
    # What leaves a run without a verdict of its own.
    {"name": "suite_run_ended_by_the_mode_read_as_ended_by_itself",
     "file": _SUITE, "anchor": '    if run["timed_out"]:', "replacement": "    if False:",
     "tests": [_UNFINISHED + "[ended-by-mode]"]},
    {"name": "suite_run_ended_by_a_signal_read_as_ended_by_itself",
     "file": _SUITE, "anchor": '    if run["exit"] < 0:', "replacement": "    if False:",
     "tests": [_UNFINISHED + "[terminated]"]},
    {"name": "suite_run_ended_by_the_limit_read_as_ended_by_itself",
     "file": _SUITE, "anchor": '    if run["exit"] == 124:', "replacement": "    if False:",
     "tests": [_UNFINISHED + "[ended-by-limit]"]},
    {"name": "suite_run_killed_read_as_ended_by_itself",
     "file": _SUITE, "anchor": '    if run["exit"] == 137:', "replacement": "    if False:",
     "tests": [_UNFINISHED + "[killed]"]},
    {"name": "suite_exit_of_the_run_its_report_does_not_explain_read_as_a_result",
     "file": _SUITE, "anchor": '    if run["exit"] != 0 and not verdict.failed:', "replacement": "    if False:",
     "tests": [_T + "test_an_exit_of_the_run_that_its_report_does_not_explain_is_no_verdict"]},
    {"name": "suite_tree_at_another_commit_after_the_run_read_as_the_same_tree",
     "file": _SUITE, "anchor": '    if after["head"] != before["head"] or after["tree"] != before["tree"]:',
     "replacement": "    if False:", "tests": [_T + "test_a_tree_that_moved_while_the_run_went_is_named"]},
    {"name": "suite_tree_no_longer_identified_after_the_run_read_as_identified",
     "file": _SUITE, "anchor": '    if not after["identified"]:', "replacement": "    if False:",
     "tests": [_T + "test_a_tree_that_moved_while_the_run_read_it_leaves_no_verdict",
              _T + "test_a_tree_that_moved_while_the_run_went_is_named"]},
    {"name": "suite_tree_not_identified_by_its_commit_certified",
     "file": _SUITE, "anchor": '    if not candidate["identified"]:', "replacement": "    if False:",
     "tests": [_T + "test_a_tree_that_is_not_identified_by_its_commit_is_not_certified_and_no_run_starts"]},
    {"name": "suite_run_made_without_the_options_the_order_requires",
     "file": _SUITE, "anchor": "        if not getattr(args, option):", "replacement": "        if False:",
     "tests": [_OPTIONS]},
    # When a run is not started, and what it is given from outside.
    {"name": "suite_slot_taken_and_never_given_back",
     "file": _SUITE, "anchor": "    finally:\n        held.release()", "replacement": "    finally:\n        pass",
     "tests": [_T + "test_the_mode_takes_one_shared_slot_and_gives_it_back"]},
    {"name": "suite_run_not_started_for_want_of_a_slot_read_as_a_rejection_of_the_tree",
     "file": _SUITE, "anchor": '    return MISSING, {**report, "ok": False, "not_started": str(why),',
     "replacement": '    return REJECTED, {**report, "ok": False, "not_started": str(why),',
     "tests": [_NO_RUN]},
    {"name": "suite_machine_without_the_memory_a_run_needs_read_as_ready",
     "file": _SUITE, "anchor": "    if memory < MIN_FREE_MEMORY_GB:", "replacement": "    if False:",
     "tests": [_T + "test_when_the_machine_lacks_what_the_run_needs_the_slot_is_given_back_at_once[memory]"]},
    {"name": "suite_machine_without_the_disk_a_run_needs_read_as_ready",
     "file": _SUITE, "anchor": "    if disk < MIN_FREE_DISK_GB:", "replacement": "    if False:",
     "tests": [_T + "test_when_the_machine_lacks_what_the_run_needs_the_slot_is_given_back_at_once[disk]"]},
    {"name": "suite_run_started_on_a_machine_that_lacks_what_it_needs",
     "file": _SUITE, "anchor": "                    if busy:\n                        return not_started(report, busy)",
     "replacement": "                    if False:\n                        return not_started(report, busy)",
     "tests": [_T + "test_when_the_machine_lacks_what_the_run_needs_the_slot_is_given_back_at_once[memory]"]},
    {"name": "suite_slot_this_mode_took_not_given_to_the_run",
     "file": _SUITE, "anchor": "    if held is not None and held.source == test_slots.ACQUIRED:",
     "replacement": "    if False:",
     "tests": [_ARGV]},
    {"name": "suite_report_of_another_run_given_to_the_commands_of_the_mode",
     "file": _SUITE, "anchor": 'DROP_ENV = ("CORE_TEST_REPORT", "CLAUDE_CODE_SESSION_ID")',
     "replacement": 'DROP_ENV = ("CLAUDE_CODE_SESSION_ID",)',
     "tests": [_T + "test_the_report_of_another_run_reaches_no_command_of_the_mode"]},
    # What a run leaves behind it is ended with it.
    {"name": "suite_group_a_run_left_behind_read_as_ended",
     "file": _SUITE, "anchor": "    if not left():\n        return", "replacement": "    if True:\n        return",
     "tests": [_END + "[ends-on-request]", _END + "[ignores-the-request]"]},
    {"name": "suite_group_a_run_left_behind_ended_by_its_leader_alone",
     "file": _SUITE, "anchor": "    try:\n        os.killpg(child.pid, signal.SIGKILL)",
     "replacement": "    try:\n        child.send_signal(signal.SIGKILL)",
     "tests": [_END + "[ignores-the-request]"]},
    # What keeps one heavy operation at a time.
    {"name": "suite_reservation_read_as_held_by_the_one_that_was_refused",
     "file": _SUITE, "anchor": "            kept.close()\n            raise HeavyBusy",
     "replacement": "            pass\n            raise HeavyBusy", "tests": [_KEPT]},
    {"name": "suite_reservation_of_the_heavy_operation_never_taken",
     "file": _SUITE, "anchor": "            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)",
     "replacement": "            pass", "tests": [_ANOTHER]},
    {"name": "suite_reservation_not_given_to_the_commands_of_the_mode",
     "file": _SUITE, "anchor": "        return (*self.held.fds, self.lock)", "replacement": "        return (*self.held.fds,)",
     "tests": [_GIVEN + "own-slot]", _GIVEN + "started-under-slots]", _KEPT]},
    {"name": "suite_slot_not_given_to_the_commands_of_the_mode",
     "file": _SUITE, "anchor": "        return (*self.held.fds, self.lock)", "replacement": "        return (self.lock,)",
     "tests": [_GIVEN + "own-slot]", _KEPT]},
    # Where the heavy reservation is made: in a directory of the shared test slots the slot library
    # admits, as well on slots a run inherited as on its own.
    {"name": "suite_reservation_made_in_a_slot_directory_the_slot_library_refuses",
     "file": _SUITE, "anchor": "        return test_slots._private_dir(test_slots.configured().directory)",
     "replacement": "        return test_slots.configured().directory", "tests": [_ALONE]},
    {"name": "suite_slot_directory_of_the_inherited_slots_read_as_checked_by_the_acquisition",
     "file": _SUITE, "anchor": "    _slot_directory()\n    try:\n"
                              "        held = test_slots.acquire(1, limits=limits, on_wait=_waiting)",
     "replacement": "    try:\n        held = test_slots.acquire(1, limits=limits, on_wait=_waiting)",
     "tests": [_REFUSED_DIR + "a-link-own-slot]", _REFUSED_DIR + "another-user-own-slot]"]},
    {"name": "suite_reservation_made_in_a_slot_directory_that_became_a_link_after_the_slot_was_taken",
     "file": _SUITE, "anchor": "    directory = _slot_directory()\n",
     "replacement": "    directory = test_slots.configured().directory\n",
     "tests": [_MOVED + "own-slot]", _MOVED + "inherited-slot]", _ALONE]},
    # What a command of the mode takes of the machine while it goes on: bounded by the guards its
    # command is given, with the floors of its admission.
    {"name": "suite_commands_of_the_mode_run_without_the_guards_of_the_machine",
     "file": _SUITE, "anchor": "*_guards(), \"--\",\n", "replacement": "\"--\",\n",
     "tests": [_ARGV]},
    {"name": "suite_commands_of_the_mode_run_without_the_floors_of_their_admission",
     "file": _SUITE,
     "anchor": "\"--min-free-memory-gb\", str(MIN_FREE_MEMORY_GB), "
               "\"--min-free-disk-gb\", str(MIN_FREE_DISK_GB),\n",
     "replacement": "",
     "tests": [_ARGV]},
    # How a command that was started and ended by the supervisor, or refused by it, is read.
    {"name": "suite_run_ended_by_a_guard_read_as_one_that_ended_by_itself",
     "file": _SUITE, "anchor": "\"timeout_s\": timeout_s, \"guard\": _ended_by_guard(code, log)}",
     "replacement": "\"timeout_s\": timeout_s, \"guard\": None}", "tests": [_GUARDED + "said-by-the-supervisor]"]},
    {"name": "suite_listing_ended_by_a_guard_read_as_one_that_ended_by_itself",
     "file": _SUITE, "anchor": "\"guard\": _ended_by_guard(code, log), \"refused\"",
     "replacement": "\"guard\": None, \"refused\"", "tests": [_LISTED]},
    {"name": "suite_listing_ended_by_a_guard_read_as_a_fault_of_the_collection",
     "file": _SUITE, "anchor": "    if listing.get(\"guard\") is not None:\n", "replacement": "    if False:\n",
     "tests": [_LISTED, _STARTED + "ended-by-a-guard]"]},
    {"name": "suite_refusal_of_the_listing_read_as_a_listing_that_was_made",
     "file": _SUITE, "anchor": "if listing.get(\"refused\") is not None:", "replacement": "if False:",
     "tests": [_REFUSED_REAL]},
    {"name": "suite_refusal_read_from_the_last_line_of_a_log_that_holds_more",
     "file": _SUITE,
     "anchor": "    if code == 2 and len(said) == 1 and _of_supervisor(said[0]) "
               "and said[0].endswith(cap_own_tasks.NOTHING_STARTED):\n"
               "        return said[0]\n",
     "replacement": "    if code == 2 and said and _of_supervisor(said[-1]) "
                    "and said[-1].endswith(cap_own_tasks.NOTHING_STARTED):\n"
                    "        return said[-1]\n",
     "tests": [_REFUSED + "a-nested-launch-refused-after-the-measure]"]},
    {"name": "suite_refusal_read_from_a_line_that_does_not_say_nothing_is_started",
     "file": _SUITE, "anchor": " and said[0].endswith(cap_own_tasks.NOTHING_STARTED)", "replacement": "",
     "tests": [_REFUSED + "a-tree-that-ended-in-silence]"]},
    {"name": "suite_refusal_read_whatever_the_exit_beside_it",
     "file": _SUITE, "anchor": "if code == 2 and len(said) == 1 and _of_supervisor(said[0])",
     "replacement": "if len(said) == 1 and _of_supervisor(said[0])", "tests": [_REFUSED + "not-the-code-of-a-refusal]"]},
    {"name": "suite_supervisor_refuses_without_saying_that_nothing_is_started",
     "file": _SUPERVISOR, "anchor": "print(f\"cap_own_tasks: {why}; {NOTHING_STARTED}\", file=sys.stderr, flush=True)",
     "replacement": "print(f\"cap_own_tasks: {why}\", file=sys.stderr, flush=True)", "tests": [_REFUSED_REAL]},
    {"name": "suite_run_without_an_exit_read_as_one_ended_by_a_signal",
     "file": _SUITE, "anchor": "    if run[\"exit\"] is None:\n"
                                "        return \"the run's exit is not known and it has no result of its own\"\n",
     "replacement": "", "tests": [_T + "test_a_run_that_did_not_end_by_itself_has_no_result[no-exit]"]},
]
