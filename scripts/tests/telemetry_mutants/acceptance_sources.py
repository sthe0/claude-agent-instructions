"""Mutants of the `history` mode of the acceptance command (lib/telemetry/acceptance_sources.py):
its reading of a landing record, its control of the cut, its reading of a copy and of the slice
since a landing, of an idle repetition, of the reconcile, of the fixture's causes, and the bounds
and options it refuses.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_sources.py"
_T = "scripts/tests/test_telemetry_acceptance_history.py::"
_EVERY = _T + "test_history_proves_each_reading_of_the_private_world_and_names_the_live_evidence_it_owes"
_LATER = _T + "test_history_reads_the_bytes_after_the_snapshot_against_the_sources_themselves["
_NOT_IDLE = _T + "test_history_refuses_a_repetition_that_is_not_idle_though_it_reports_no_row["
_CAUSES = _T + "test_history_refuses_cause_rows_not_filed_as_the_fixture_rows["
_LANDING = _T + "test_history_cannot_read_a_slice_since_a_landing_no_record_holds["
_LINES = _T + "test_history_imports_the_full_source_once_and_the_slice_twice["
_CHECK_9 = _T + "test_history_reads_the_slice_since_the_first_delivery_on_the_line_of_final_check_9"
_OPTIONS = _T + "test_history_refuses_options_it_cannot_run_and_takes_no_reading["
_SLICE_BOUND = _T + "test_history_refuses_a_slice_import_beyond_the_memory_bound["
_RAISED = _T + "test_history_names_whose_error_left_a_reading_unread["

MUTANTS = [
    # What a reading found reaches the exit code.
    {"name": "history_findings_dropped", "file": _PATH,
     "anchor": "        self.found += found\n", "replacement": "        pass\n",
     "tests": [_T + "test_history_refuses_a_count_the_record_does_not_hold"]},
    # The landing record of the delivery the slice is counted since.
    {"name": "history_landing_record_not_read", "file": _PATH,
     "anchor": "        landed = phases._ms(load_script(\"telemetry\")._read_json_file(str(record), \"landed_at\"))\n",
     "replacement": "        landed = 1\n",
     "tests": [_LANDING + "absent]", _LANDING + "not-an-object]"]},
    {"name": "history_landing_time_unread", "file": _PATH,
     "anchor": "    if landed is None:\n"
               "        raise _Unreadable(f\"{record.name} names no time of landing the product reads\")\n",
     "replacement": "    pass\n",
     "tests": [_LANDING + "unreadable-time]"]},
    {"name": "history_slice_imported_without_a_proven_landing", "file": _PATH,
     "anchor": "        self.reading(\"slice\", _slice, needs=(\"landing_record\",))\n",
     "replacement": "        self.reading(\"slice\", _slice)\n",
     "tests": [_LANDING + "absent]"]},
    # The control of the cut.
    {"name": "history_cut_source_listed_as_copied_unread", "file": _PATH,
     "anchor": "            found.append(f\"{cut_source} is {'named skipped while snapshot-sources exits 0' if named "
               "else 'neither listed as copied nor named skipped'}: {name}\")\n    return found, observed\n",
     "replacement": "            pass\n    return found, observed\n",
     "tests": [_T + "test_history_refuses_a_cut_source_the_product_drops_without_naming_it"]},
    {"name": "history_cut_source_listed_unread", "file": _PATH,
     "anchor": "            found.append(f\"{cut_source} is listed as copied, of {entry['size']} bytes: {name}\")\n",
     "replacement": "            continue\n",
     "tests": [_T + "test_history_refuses_a_short_copy_the_product_lists_as_whole"]},
    # A copy read as the source of the world.
    {"name": "history_copy_compared_by_name_only", "file": _PATH,
     "anchor": "        if copy != source:\n", "replacement": "        if False:\n",
     "tests": [_T + "test_history_refuses_a_copy_that_is_not_the_source_and_reads_no_record_of_it"]},
    {"name": "history_rows_read_other_than_counted", "file": _PATH,
     "anchor": "            for name, count in sorted(expected.items()) if read.get(name, 0) != count]\n",
     "replacement": "            for name, count in sorted(expected.items()) if False]\n",
     "tests": [_T + "test_history_refuses_rows_the_product_reads_other_than_the_world_counts"]},
    # The reconcile.
    {"name": "history_missing_rows_unread", "file": _PATH,
     "anchor": "             f\"from the record\" for kind, detail in sorted(kinds.items()) if detail[\"missing\"]]\n",
     "replacement": "             f\"from the record\" for kind, detail in sorted(kinds.items()) if False]\n",
     "tests": [_T + "test_history_refuses_a_row_of_the_copy_missing_from_the_record",
               _T + "test_history_refuses_a_row_of_the_slice_missing_from_the_record"]},
    {"name": "history_slice_not_reconciled", "file": _PATH,
     "anchor": "                                   \"the import of the slice\")) if stand.readings[entry[1]][\"asked\"]]\n",
     "replacement": "                                   \"the import of the slice\")) if stand.readings[entry[1]][\"asked\"] "
                    "and entry[0] != \"slice\"]\n",
     "tests": [_T + "test_history_refuses_a_row_of_the_slice_missing_from_the_record",
               _LINES + "stage-17-line]"]},
    {"name": "history_horizon_clock_unread", "file": _PATH,
     "anchor": "    if result[\"retention_now\"] != (started.get(\"started_at\") or started.get(\"taken_at\")):\n",
     "replacement": "    if False:\n",
     "tests": [_T + "test_history_refuses_a_horizon_judged_at_the_clock_of_the_check"]},
    {"name": "history_later_bytes_report_unread", "file": _PATH,
     "anchor": "    if (result[\"later_bytes\"], sorted(result[\"later_unknown\"])) != (written, sorted(unread)):\n",
     "replacement": "    if False:\n",
     "tests": [_LATER + "gone-sums_none]", _LATER + "shorter-zero]"]},
    {"name": "history_shorter_source_counted_whole", "file": _PATH,
     "anchor": "        if size < entry[\"size\"]:\n            unread.append(entry[\"live\"])\n"
               "        else:\n            later += size - entry[\"size\"]\n",
     "replacement": "        later += max(0, size - entry[\"size\"])\n",
     "tests": [_LATER + "shorter-None]"]},
    # A repetition judged by the rows the product reports alone.
    {"name": "history_repetition_rows_added_unread", "file": _PATH,
     "anchor": "    if second[\"rows_added\"] or added:\n", "replacement": "    if False:\n",
     "tests": [_T + "test_history_refuses_a_repetition_that_reports_a_row_added"]},
    {"name": "history_repetition_tables_unread", "file": _PATH,
     "anchor": "    changed = sorted(table for table in set(held) | set(after) if held.get(table) != after.get(table))\n",
     "replacement": "    changed = []\n",
     "tests": [_NOT_IDLE + "field-changed-copy]", _NOT_IDLE + "row-added-slice]"]},
    {"name": "history_run_journal_compared", "file": _PATH,
     "anchor": "        f\" WHERE kind != '{JOURNAL[1]}'\" if table == JOURNAL[0] else \"\")), key=repr)\n",
     "replacement": "        \"\")), key=repr)\n",
     "tests": [_EVERY]},
    # What each line of the order imports: the full source once, the slice twice and only since
    # a landing on record, no copy of every source on the line of stage 17.
    {"name": "history_slice_read_once_on_the_line_of_final_check_9", "file": _PATH,
     "anchor": "             \"repeat\": asked[\"repeat\"] or _delivery(asked) is not None}\n",
     "replacement": "             \"repeat\": asked[\"repeat\"]}\n",
     "tests": [_LINES + "check-9-line]", _CHECK_9]},
    {"name": "history_copy_imported_where_the_order_reads_none", "file": _PATH,
     "anchor": "    copy = any(asked[name] for name in OF_IMPORT) or (not world[\"slice\"] and (asked[\"reconcile\"] "
               "or asked[\"repeat\"]))\n",
     "replacement": "    copy = True\n",
     "tests": [_LINES + "stage-17-line]",
               _T + "test_history_reads_only_what_is_asked_and_owes_the_rest[stage-17-line]"]},
    {"name": "history_slice_defaulted_to_no_delivery", "file": _PATH,
     "anchor": "    return FIRST_DELIVERY if asked[\"require_slice\"] else None\n", "replacement": "    return None\n",
     "tests": [_CHECK_9, _LINES + "check-9-line]"]},
    # The causes of the fixture.
    {"name": "history_cause_labels_unread", "file": _PATH,
     "anchor": "        others = [name for n, (name, path) in enumerate(KEPT) if row[3 + n] != _at(want, path)]\n",
     "replacement": "        others = []\n",
     "tests": [_CAUSES + "two-labels-permuted]"]},
    {"name": "history_cause_digest_unread", "file": _PATH,
     "anchor": "        if row[1] != digest:\n            others.append(\"fixture_sha256\")\n",
     "replacement": "        pass\n",
     "tests": [_CAUSES + "one-digest-for-all]"]},
    {"name": "history_cause_indexes_unread", "file": _PATH,
     "anchor": "    if len(rows) != len(pinned) or once != sorted(pinned):\n", "replacement": "    if False:\n",
     "tests": [_CAUSES + "one-index-twice]"]},
    {"name": "history_product_count_unread", "file": _PATH,
     "anchor": "    if not result[\"ok\"]:\n", "replacement": "    if False:\n",
     "tests": [_T + "test_history_refuses_a_count_the_record_does_not_hold"]},
    # The bounds of an import and the options.
    {"name": "history_memory_bound_unread", "file": _PATH,
     "anchor": "    if asked[\"max_rss_mib\"] is not None and imported[\"peak_rss_mib\"] > asked[\"max_rss_mib\"]:\n",
     "replacement": "    if False:\n",
     "tests": [_T + "test_history_refuses_a_full_import_beyond_its_bounds[peak_rss_mib-9999.0-"
                "peak RSS 9999.0 MiB passes the bound]",
                _SLICE_BOUND + "stage-17-line]", _SLICE_BOUND + "check-9-line]"]},
    {"name": "history_time_bound_unread", "file": _PATH,
     "anchor": "    if asked[\"timeout_s\"] is not None and imported[\"elapsed_s\"] > asked[\"timeout_s\"]:\n",
     "replacement": "    if False:\n",
     "tests": [_T + "test_history_refuses_a_full_import_beyond_its_bounds[elapsed_s-90000.0-"
                "took 90000.0 s where the bound is]"]},
    {"name": "history_slice_bounds_unread", "file": _PATH,
     "anchor": "    found += _beyond(first, stand.asked, \"the first import of the slice\")\n",
     "replacement": "    pass\n",
     "tests": [_SLICE_BOUND + "stage-17-line]", _SLICE_BOUND + "check-9-line]"]},
    {"name": "history_slice_peak_read_apart_from_nothing", "file": _PATH,
     "anchor": "    _apart(before, stand.asked, \"the first import of the slice\")\n", "replacement": "    pass\n",
     "tests": [_T + "test_history_cannot_read_the_memory_of_an_import_the_stand_already_outgrew"]},
    {"name": "history_unbounded_full_import_accepted", "file": _PATH,
     "anchor": "                refused.append(f\"missing input: --full-once bounds no {what}: {option} is not given\")\n",
     "replacement": "                pass\n",
     "tests": [_OPTIONS + "no-bound]", _OPTIONS + "no-time-bound]"]},
    {"name": "history_zero_delivery_accepted", "file": _PATH,
     "anchor": "    if asked[\"slice_after_pr\"] is not None and asked[\"slice_after_pr\"] <= 0:\n",
     "replacement": "    if False:\n",
     "tests": [_OPTIONS + "zero-landing]"]},
    # A reading whose path raised.
    {"name": "history_stand_error_laid_to_the_product", "file": _PATH,
     "anchor": "    return f\"{'the stand' if own else 'the product'} raised {type(error).__name__}: {error}\"\n",
     "replacement": "    return f\"the product raised {type(error).__name__}: {error}\"\n",
     "tests": [_RAISED + "stand]"]},
    {"name": "history_raised_reading_crashes", "file": _PATH,
     "anchor": "            self.unreadable.append(f\"{name}: {_raised(error)}\")\n"
               "            entry.update(status=\"unreadable\", why=_raised(error))\n"
               "            return\n",
     "replacement": "            raise\n",
     "tests": [_RAISED + "stand]", _RAISED + "product]"]},
]
