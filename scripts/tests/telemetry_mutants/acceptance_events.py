"""Mutants of the `events` mode of the acceptance command (lib/telemetry/acceptance_events.py):
its reconciliation of an act with a live row and a spool line, its reading of the losses and of
the known losses, its control of the sealed cut, its reading of the stage history, and the exits
and options it takes.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_events.py"
_T = "scripts/tests/test_telemetry_acceptance_events.py::"
_WHOLE = _T + "test_events_proves_each_reading_of_the_private_world_and_names_the_live_evidence_it_owes"
_NOSPOOL = _T + "test_events_refuses_a_live_row_that_no_spool_line_holds_though_every_count_agrees["
_NOROW = _T + "test_events_names_an_act_that_has_no_live_row_of_its_own[not-written]"
_TWO = _T + "test_events_keeps_each_of_two_acts_two_seconds_apart_on_its_own_row"
_UNREAD = _T + "test_events_cannot_count_losses_where_an_act_may_be_unread["
_AFTER = _T + "test_events_names_what_happened_after_the_cut["
_BELOW = _T + "test_events_names_a_spool_line_below_the_offset_that_the_record_no_longer_holds["
_RAISED = _T + "test_events_names_whose_error_left_a_reading_unread["
_OFFSET = _T + "test_events_names_an_offset_that_does_not_end_a_line["
_TORN = _T + "test_events_names_a_line_that_carries_no_event["
_ESCAPE = _T + "test_events_answers_2_naming_each_control_that_escapes"

MUTANTS = [
    # What a reading found reaches the exit code.
    {"name": "events_findings_dropped", "file": _PATH,
     "anchor": "        self.found += found\n", "replacement": "        pass\n",
     "tests": [_T + "test_events_answers_1_naming_what_the_whole_world_differs_by"]},
    {"name": "events_finding_exits_zero", "file": _PATH,
     "anchor": "        return REJECTED, {**report, \"ok\": False, \"refused\": whole.found, "
               "\"diagnostic\": whole.found[0]}\n",
     "replacement": "        return PROVED, {**report, \"ok\": True, \"refused\": whole.found, "
                    "\"diagnostic\": whole.found[0]}\n",
     "tests": [_T + "test_events_answers_1_naming_what_the_whole_world_differs_by"]},
    {"name": "events_clean_run_exits_zero", "file": _PATH,
     "anchor": "    return MISSING, {**report, \"ok\": False, \"missing_inputs\": owed,\n",
     "replacement": "    return PROVED, {**report, \"ok\": True, \"missing_inputs\": owed,\n",
     "tests": [_WHOLE, _ESCAPE]},
    # The reconciliation: one act, one row, one spool line.
    {"name": "events_row_no_spool_holds_accepted", "file": _PATH,
     "anchor": "    replaced = sorted(event_id for event_id in rows if event_id not in lines)\n",
     "replacement": "    replaced = []\n",
     "tests": [_NOSPOOL + "replaced-by-another-at-a-near-time]",
              _NOSPOOL + "second-copy-beside-a-missing-row]"]},
    {"name": "events_act_without_a_row_accepted", "file": _PATH,
     "anchor": "    if unrowed:\n        found.append(",
     "replacement": "    if False:\n        found.append(",
     "tests": [_NOROW, _TWO]},
    {"name": "events_known_loss_excuse_ignored", "file": _PATH,
     "anchor": "    unrowed = _listed(_spelled(counted - excused))\n    found = []\n",
     "replacement": "    unrowed = _listed(_spelled(counted))\n    found = []\n",
     "tests": [_T + "test_events_reconciles_an_act_through_the_known_loss_entry_that_excuses_it"]},
    {"name": "events_unexcused_read_as_excused", "file": _PATH,
     "anchor": "    unrowed = _listed(_spelled(counted - excused))\n    found = []\n",
     "replacement": "    unrowed = []\n    found = []\n",
     "tests": [_NOROW, _TWO]},
    {"name": "events_two_acts_one_second_glued", "file": _PATH,
     "anchor": "    free = dict(acts)\n", "replacement": "    free = dict.fromkeys(acts, 1)\n",
     "tests": [_T + "test_events_counts_two_acts_of_one_second_as_two"]},
    {"name": "events_repeated_line_read_as_lost", "file": _PATH,
     "anchor": "        elif event_id in rows:\n            self.held += 1\n",
     "replacement": "        elif event_id in rows and event_id not in self.first:\n            self.held += 1\n",
     "tests": [_T + "test_events_takes_a_line_delivered_twice_unchanged_as_one_event"]},
    {"name": "events_conflicting_line_accepted", "file": _PATH,
     "anchor": "    for finding in (_conflict(spools), _apart_finding(spools)):\n        if finding:\n",
     "replacement": "    for finding in (_apart_finding(spools),):\n        if finding:\n",
     "tests": [_T + "test_events_names_a_line_sharing_an_event_id_and_disagreeing_with_the_first"]},
    {"name": "events_second_row_accepted", "file": _PATH,
     "anchor": "    if twice:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_a_second_live_row_of_one_act"]},
    {"name": "events_row_no_act_holds_accepted", "file": _PATH,
     "anchor": "    if unheld:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_a_live_row_written_outside_the_tolerance_of_every_act"]},
    {"name": "events_tolerance_widened", "file": _PATH,
     "anchor": "TOLERANCE_MS = SLACK_S * 1000\n",
     "replacement": "TOLERANCE_MS = SLACK_S * 1000 + 1000\n",
     "tests": [_T + "test_events_names_a_live_row_written_outside_the_tolerance_of_every_act"]},
    {"name": "events_act_covered_by_another_call_accepted", "file": _PATH,
     "anchor": "    if covered:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_an_act_the_product_covers_by_another_command_as_unreconciled"]},
    {"name": "events_matched_count_trusted", "file": _PATH,
     "anchor": "    if matched != held:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_reads_the_products_count_of_matched_acts_against_the_world"]},
    {"name": "events_loss_named_where_a_row_is_held_accepted", "file": _PATH,
     "anchor": "    if unseen:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_a_loss_the_product_reports_for_an_act_that_has_its_row"]},
    {"name": "events_superseded_import_left_accepted", "file": _PATH,
     "anchor": "    if left:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_an_imported_row_a_live_row_supersedes_left_in_the_record"]},
    # The losses.
    {"name": "events_unreadable_engine_state_read", "file": _PATH,
     "anchor": "    if None in states.values():\n", "replacement": "    if False:\n",
     "tests": [_UNREAD + "engine-state-unreadable]", _UNREAD + "engine-state-absent]"]},
    {"name": "events_absent_gate_log_read", "file": _PATH,
     "anchor": "    if gates and not world.gate.exists():\n", "replacement": "    if False:\n",
     "tests": [_UNREAD + "gate-log-absent]"]},
    {"name": "events_loss_classes_trusted", "file": _PATH,
     "anchor": "    if reported != later:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_a_loss_the_product_covers_by_another_command"]},
    {"name": "events_acts_before_the_first_row_not_counted_apart", "file": _PATH,
     "anchor": "    if counted[\"lost_before_first_live\"] != len(earlier):\n", "replacement": "    if False:\n",
     "tests": [_T + "test_events_names_a_loss_before_the_first_live_row_the_record_does_not_hold"]},
    {"name": "events_which_act_an_entry_excuses_trusted", "file": _PATH,
     "anchor": "    if world.losses() is not None and excused != world.excused():\n        found.append(",
     "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_a_known_loss_entry_excusing_an_act_it_does_not_name"]},
    {"name": "events_losses_measured_where_the_product_differs", "file": _PATH,
     "anchor": "    measured = (\"measured_zero\" if not losses else {\"measured\": losses}) if not found \\\n"
               "        else {\"product\": losses, \"world\": len(unrowed)}\n",
     "replacement": "    measured = (\"measured_zero\" if not losses else {\"measured\": losses})\n",
     "tests": [_T + "test_events_names_a_loss_the_product_covers_by_another_command"]},
    # The sealed cut.
    {"name": "events_queued_bytes_read_as_none", "file": _PATH,
     "anchor": "        self.waiting_bytes = max(0, position - offset)\n",
     "replacement": "        self.waiting_bytes = 0\n",
     "tests": [_T + "test_events_names_bytes_of_the_task_queued_after_the_cut", _OFFSET + "an-offset-inside-a-line]"]},
    {"name": "events_queued_lines_unread", "file": _PATH,
     "anchor": "    if waiting:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_T + "test_events_names_bytes_of_the_task_queued_after_the_cut", _OFFSET + "an-offset-inside-a-line]"]},
    {"name": "events_unfinished_line_read_as_ended", "file": _PATH,
     "anchor": "    if tails:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_OFFSET + "an-unfinished-line-ending-a-spool]", _OFFSET + "a-cursor-inside-the-unfinished-line]"]},
    {"name": "events_offset_inside_a_line_read_as_ended", "file": _PATH,
     "anchor": "    if unlined:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_OFFSET + "an-offset-inside-a-line]", _OFFSET + "a-cursor-inside-the-unfinished-line]"]},
    {"name": "events_torn_line_accepted", "file": _PATH,
     "anchor": "    if in_spools or in_record:\n", "replacement": "    if False:\n",
     "tests": [_TORN + "counted-by-the-record]", _TORN + "no-longer-counted]"]},
    {"name": "events_records_count_of_torn_lines_not_read", "file": _PATH,
     "anchor": "    in_spools, in_record = sum(len(spool.rejected) for spool in spools.values()), "
               "sum(counted.values())\n",
     "replacement": "    in_spools = sum(len(spool.rejected) for spool in spools.values())\n    in_record = in_spools\n",
     "tests": [_TORN + "no-longer-counted]"]},
    {"name": "events_line_in_no_row_read_as_held", "file": _PATH,
     "anchor": "    if lost:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_BELOW + "an-offset-ahead-of-the-record]", _BELOW + "a-row-replaced-after-the-replay]"]},
    {"name": "events_live_row_apart_from_its_line_accepted", "file": _PATH,
     "anchor": "    apart = _apart(spools)\n    if not apart:\n        return None\n",
     "replacement": "    return None\n    apart = _apart(spools)\n    if not apart:\n        return None\n",
     "tests": [_T + "test_events_names_a_live_row_that_differs_from_the_line_of_its_event_id"]},
    {"name": "events_conflicting_line_read_as_sealed", "file": _PATH,
     "anchor": "    for finding in (_apart_finding(spools), _conflict(spools)):\n        if finding:\n",
     "replacement": "    for finding in (_apart_finding(spools),):\n        if finding:\n",
     "tests": [_T + "test_events_names_a_line_sharing_an_event_id_and_disagreeing_with_the_first"]},
    {"name": "events_what_happened_after_the_cut_accepted", "file": _PATH,
     "anchor": "    if late or acts_after:\n        found.append(", "replacement": "    if False:\n        found.append(",
     "tests": [_AFTER + "a-live-row]", _AFTER + "an-act]"]},
    {"name": "events_cut_taken_an_hour_later", "file": _PATH,
     "anchor": "    cut = _clock(timezone.utc)\n",
     "replacement": "    cut = _clock(timezone.utc) + timedelta(hours=1)\n",
     "tests": [_AFTER + "a-live-row]", _AFTER + "an-act]"]},
    # The stage history.
    {"name": "events_transition_rows_unread", "file": _PATH,
     "anchor": "        if held_rows[session] != len(transitions):\n            found.append(",
     "replacement": "        if False:\n            found.append(",
     "tests": [_T + "test_events_names_a_transition_row_its_history_does_not_hold"]},
    {"name": "events_current_stage_unread", "file": _PATH,
     "anchor": "        if isinstance(current, int) and (not transitions or current != transitions[-1]):\n",
     "replacement": "        if False:\n",
     "tests": [_T + "test_events_names_a_current_stage_the_history_of_its_session_does_not_hold"]},
    {"name": "events_stage_outside_unread", "file": _PATH,
     "anchor": "        if outside:\n            found.append(", "replacement": "        if False:\n            found.append(",
     "tests": [_T + "test_events_names_an_act_that_names_a_stage_its_session_never_entered"]},
    # An escaped control, a reading whose path raised, and an option the mode cannot take.
    {"name": "events_escaped_control_not_named", "file": _PATH,
     "anchor": "                escapes.append(f\"{name}: {escaped}\")\n", "replacement": "                pass\n",
     "tests": [_ESCAPE]},
    {"name": "events_stand_error_laid_to_the_product", "file": _PATH,
     "anchor": "    return f\"{'the stand' if own else 'a path the stand called'} raised {type(error).__name__}: {error}\"\n",
     "replacement": "    return f\"the product raised {type(error).__name__}: {error}\"\n",
     "tests": [_RAISED + "in-the-stand]", _RAISED + "in-a-path-it-called]"]},
    {"name": "events_raised_reading_crashes", "file": _PATH,
     "anchor": "            self.unreadable.append(f\"{name}: {_raised(error)}\")\n"
               "            entry.update(status=\"unreadable\", why=_raised(error))\n"
               "            return\n",
     "replacement": "            raise\n",
     "tests": [_RAISED + "in-the-stand]", _RAISED + "in-a-path-it-called]"]},
    {"name": "events_unnamed_task_read", "file": _PATH,
     "anchor": "    if refused:\n        return MISSING, {**report, \"ok\": False, \"refused\": refused, "
               "\"diagnostic\": refused[0]}\n",
     "replacement": "    pass\n",
     "tests": [_T + "test_events_refuses_a_task_that_is_not_named_before_any_world_is_read[blank]"]},
]
