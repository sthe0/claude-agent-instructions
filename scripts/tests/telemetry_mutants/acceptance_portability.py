"""Mutants of the `portability` mode of the acceptance command (lib/telemetry/acceptance_portability.py):
its reading of an export against the record's own table, of a merge against the record and the
report of the merge, of the product's round trip for its space and its copies, of a second merge
and of a fill, of the time profile on the three paths of the fallback, and of what a reading found
where the rest of it cannot be read.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_portability.py"
_T = "scripts/tests/test_telemetry_acceptance_portability.py::"
_EVERY = _T + "test_portability_proves_each_reading_of_the_private_world"
_EXPORTED = _T + "test_portability_refuses_an_export_that_is_not_the_record["
_MERGED = _T + "test_portability_refuses_a_merge_at_fault["
_ROUND_TRIP = _T + "test_portability_refuses_a_round_trip_at_fault["
_PROFILED = _T + "test_portability_refuses_a_time_profile_at_fault["
_OWN = _T + "test_portability_refuses_the_record_s_own_round_trip_and_copy_at_fault["
_READABLE = _T + "test_portability_refuses_an_export_created_readable["
_LACKING = _T + "test_portability_names_each_option_of_the_line_a_run_lacks["
_KEPT = _T + "test_portability_keeps_what_a_reading_found_where_its_rest_cannot_be_read"
_INPUT = _T + "test_portability_asks_for_evidence_where_the_product_refused_an_input_of_the_stand["
_NO_NEED = _T + "test_portability_asks_for_evidence_where_the_round_trip_names_no_need"
_FAMILY = _T + "test_portability_answers_what_a_contract_family_finds["
_OWN_RECORD = _T + "test_portability_asks_for_evidence_where_the_stand_s_record_is_not_what_it_wrote["
_REFUSED = _T + "test_portability_under_another_heavy_operation_takes_no_reading["
_NO_SLOT = _T + "test_portability_with_no_test_slot_free_is_not_started_and_takes_no_reading"
_LACKS = _T + "test_portability_on_a_machine_that_lacks_what_the_readings_need_is_not_started["

MUTANTS = [
    # --- an export read against the record's own table ------------------------------------
    {"name": "portability_export_read_unread", "file": _PATH,
     "anchor": "    found = stand.findings(_against(export, stored, origin, False))\n",
     "replacement": "    found = stand.findings()\n",
     "tests": [_EXPORTED + "loses-a-row]", _EXPORTED + "row-under-another-origin]",
               _EXPORTED + "changed-column]"]},
    {"name": "portability_row_the_export_lacks_unnamed", "file": _PATH,
     "anchor": "                found.append(f\"{table} row {key} is {lost}\")\n",
     "replacement": "                pass\n",
     "tests": [_EXPORTED + "loses-a-row]", _EXPORTED + "adds-a-row]",
               _EXPORTED + "second-export-loses-a-row]", _EXPORTED + "opt-in-without-artifacts]"]},
    {"name": "portability_row_exported_under_another_origin_unread", "file": _PATH,
     "anchor": "            if carried[0] != origin:\n",
     "replacement": "            if False:\n",
     "tests": [_EXPORTED + "row-under-another-origin]"]},
    {"name": "portability_changed_column_unread", "file": _PATH,
     "anchor": "                if not _same(table, name, carried[1].get(name, _MISSING), "
               "row.get(name, _MISSING)):\n",
     "replacement": "                if False:\n",
     "tests": [_EXPORTED + "changed-column]", _EXPORTED + "note-in-a-default-export]",
               _EXPORTED + "opt-in-without-a-note]", _EXPORTED + "changed-payload]"]},
    {"name": "portability_column_left_out_read_as_none", "file": _PATH,
     "anchor": "carried[1].get(name, _MISSING), row.get(name, _MISSING)",
     "replacement": "carried[1].get(name), row.get(name)",
     "tests": [_EXPORTED + "column-left-out]"]},
    {"name": "portability_opt_in_of_the_header_unread", "file": _PATH,
     "anchor": "    if header.get(\"with_text\") is not with_text:\n",
     "replacement": "    if False:\n",
     "tests": [_EXPORTED + "header-states-an-opt-in-it-has-not]"]},
    {"name": "portability_default_export_expects_artifacts", "file": _PATH,
     "anchor": "    expected = set(stored) if with_text else set(stored) - {ARTIFACTS}\n",
     "replacement": "    expected = set(stored)\n",
     "tests": [_EVERY]},
    {"name": "portability_opt_in_export_expects_no_artifact", "file": _PATH,
     "anchor": "    expected = set(stored) if with_text else set(stored) - {ARTIFACTS}\n",
     "replacement": "    expected = set(stored) - {ARTIFACTS}\n",
     "tests": [_EXPORTED + "opt-in-without-artifacts]"]},
    {"name": "portability_row_standing_twice_unnamed", "file": _PATH,
     "anchor": "        if key in held.setdefault(table, {}):\n            twice.append((table, key))\n"
               "        else:\n            held[table][key] = (line[\"origin\"], line[\"row\"])\n",
     "replacement": "        if False:\n            pass\n"
                   "        held[table][key] = (line[\"origin\"], line[\"row\"])\n",
     "tests": [_EXPORTED + "row-twice]"]},
    {"name": "portability_default_export_expects_the_note", "file": _PATH,
     "anchor": "        return transfer.OMITTED_NOTE if value is not None else None\n",
     "replacement": "        return value\n",
     "tests": [_EVERY]},
    {"name": "portability_default_export_expects_the_opening", "file": _PATH,
     "anchor": "    return None if name in transfer.OPENING_COLUMNS.get(table, ()) else value\n",
     "replacement": "    return value\n",
     "tests": [_EVERY]},
    {"name": "portability_opt_in_export_read_as_a_default_one", "file": _PATH,
     "anchor": "    if with_text:\n        return value\n",
     "replacement": "    if False:\n        pass\n",
     "tests": [_EVERY]},
    # An event's payload is compared as read and as the record wrote it: the stand writes the
    # record with a spacing the export has not, and the export of another form of a number is
    # another value.
    {"name": "portability_changed_payload_read_as_the_same", "file": _PATH,
     "anchor": "            return _canonical(one) == _canonical(other)\n",
     "replacement": "            return True\n",
     "tests": [_EXPORTED + "changed-payload]"]},
    {"name": "portability_payload_writing_unread", "file": _PATH,
     "anchor": "            return _canonical(one) == _canonical(other)\n",
     "replacement": "            return one == other\n",
     "tests": [_EVERY]},
    {"name": "portability_payload_number_form_read_as_the_same", "file": _PATH,
     "anchor": "            return _canonical(one) == _canonical(other)\n",
     "replacement": "            return json.loads(one) == json.loads(other)\n",
     "tests": [_EXPORTED + "number-in-another-form]"]},
    {"name": "portability_payload_members_unordered", "file": _PATH,
     "anchor": "    return json.dumps(json.loads(text), sort_keys=True, separators=(\",\", \":\"))\n",
     "replacement": "    return json.dumps(json.loads(text), separators=(\",\", \":\"))\n",
     "tests": [_EVERY]},
    {"name": "portability_header_counts_unread", "file": _PATH,
     "anchor": "    if header[\"counts\"] != counted or set(counted) != set(MERGED):\n",
     "replacement": "    if False:\n",
     "tests": [_EXPORTED + "header-counts-its-own-lines-wrong]"]},
    {"name": "portability_header_origin_unread", "file": _PATH,
     "anchor": "    if header.get(\"origin\") != origin:\n",
     "replacement": "    if False:\n",
     "tests": [_EXPORTED + "header-names-another-record]"]},
    {"name": "portability_receiver_s_own_export_unread", "file": _PATH,
     "anchor": "    found += _against(_export(second.path, \"second-export\"), received, origin, False)\n",
     "replacement": "    pass\n",
     "tests": [_EXPORTED + "second-export-loses-a-row]"]},
    {"name": "portability_private_exports_unread", "file": _PATH,
     "anchor": "    found = stand.findings(_against(plain, stored, origin, False), "
               "_against(text, stored, origin, True))\n"
               "    default, opened = gzip.open(plain, \"rb\").read(), gzip.open(text, \"rb\").read()\n",
     "replacement": "    found = stand.findings()\n"
                    "    default, opened = gzip.open(plain, \"rb\").read(), gzip.open(text, \"rb\").read()\n",
     "tests": [_EXPORTED + "note-in-a-default-export]"]},
    {"name": "portability_repeat_exports_unread", "file": _PATH,
     "anchor": "    found = stand.findings(_against(plain, stored, origin, False), "
               "_against(text, stored, origin, True))\n"
               "    with contextlib.closing(_Receiver(root / \"twice.sqlite\")) as twice:\n",
     "replacement": "    found = stand.findings()\n"
                    "    with contextlib.closing(_Receiver(root / \"twice.sqlite\")) as twice:\n",
     "tests": [_EXPORTED + "note-in-a-default-export-on-repeat]"]},
    {"name": "portability_export_mode_unread", "file": _PATH,
     "anchor": "              for name, mode in modes.items() if mode != PRIVATE_MODE]\n",
     "replacement": "              for name, mode in modes.items() if False]\n",
     "tests": [_READABLE + "default]", _READABLE + "with-text]"]},
    {"name": "portability_note_in_a_default_export_unread", "file": _PATH,
     "anchor": "        if needle.encode(\"utf-8\") in default:\n",
     "replacement": "        if False:\n",
     "tests": [_EXPORTED + "note-in-a-default-header]"]},
    {"name": "portability_opt_in_export_read_for_text_as_the_default_one", "file": _PATH,
     "anchor": "    default, opened = gzip.open(plain, \"rb\").read(), gzip.open(text, \"rb\").read()\n",
     "replacement": "    default, opened = gzip.open(plain, \"rb\").read(), gzip.open(plain, \"rb\").read()\n",
     "tests": [_EVERY]},
    # --- a merge read in the record and in its report --------------------------------------
    {"name": "portability_unproven_note_accepted", "file": _PATH,
     "anchor": "        if refused is None or \"does not prove the stored binding\" not in refused:\n",
     "replacement": "        if False:\n",
     "tests": [_MERGED + "other-note-answered]"]},
    {"name": "portability_unproven_merge_writes_unread", "file": _PATH,
     "anchor": "        if withheld.held() != before:\n",
     "replacement": "        if False:\n",
     "tests": [_MERGED + "other-note-written]"]},
    {"name": "portability_filled_note_unread_in_the_record", "file": _PATH,
     "anchor": "        if filled != 1 or _cause(withheld.path)[0] != NOTE:\n",
     "replacement": "        if filled != 1:\n",
     "tests": [_MERGED + "fill-unfilled]"]},
    {"name": "portability_fill_count_unread", "file": _PATH,
     "anchor": "        if filled != 1 or _cause(withheld.path)[0] != NOTE:\n",
     "replacement": "        if _cause(withheld.path)[0] != NOTE:\n",
     "tests": [_MERGED + "fill-unreported]"]},
    {"name": "portability_merge_held_by_another_unread", "file": _PATH,
     "anchor": "        if \"another merge of the record\" not in (refused or \"\"):\n",
     "replacement": "        if False:\n",
     "tests": [_MERGED + "held-merge-answered]"]},
    {"name": "portability_held_merge_writes_unread", "file": _PATH,
     "anchor": "        if alone.held() != quiet:\n",
     "replacement": "        if False:\n",
     "tests": [_MERGED + "held-merge-written]"]},
    {"name": "portability_record_before_held_merge_not_read", "file": _PATH,
     "anchor": "        quiet = alone.held()\n",
     "replacement": "        quiet = {}\n",
     "tests": [_EVERY]},
    {"name": "portability_record_after_held_merge_unread", "file": _PATH,
     "anchor": "    found += _differ(_as_carried(stored), alone.held(), \"the record\", "
               "\"the record merged once the \"\n                     \"other merge ended\")\n",
     "replacement": "    pass\n",
     "tests": [_MERGED + "merge-after-held-merge-unwritten]"]},
    {"name": "portability_received_record_unread", "file": _PATH,
     "anchor": "    found += _differ(_as_carried(stored), received, \"the record\", "
               "\"the record of another origin\")\n",
     "replacement": "    pass\n",
     "tests": [_MERGED + "merge-alters-a-column]"]},
    {"name": "portability_received_column_unread", "file": _PATH,
     "anchor": "                if not _same(table, name, here.get(name, _MISSING), "
               "there.get(name, _MISSING)):\n",
     "replacement": "                if False:\n",
     "tests": [_MERGED + "merge-alters-a-column]"]},
    {"name": "portability_received_row_unread", "file": _PATH,
     "anchor": "            if here is None or there is None:\n"
               "                found.append(f\"{table} row {key} is held by "
               "{first if here is not None else second} alone\")\n"
               "                continue\n",
     "replacement": "            if here is None or there is None:\n                continue\n",
     "tests": [_MERGED + "first-record-unwritten]", _MERGED + "merge-after-held-merge-unwritten]"]},
    {"name": "portability_second_merge_report_unread", "file": _PATH,
     "anchor": "        if again.get(\"added\") or twice.held() != once:\n",
     "replacement": "        if twice.held() != once:\n",
     "tests": [_MERGED + "second-merge-reports-a-row]"]},
    {"name": "portability_second_merge_record_unread", "file": _PATH,
     "anchor": "        if again.get(\"added\") or twice.held() != once:\n",
     "replacement": "        if again.get(\"added\"):\n",
     "tests": [_MERGED + "second-merge-adds-a-row]"]},
    {"name": "portability_first_merge_record_unread", "file": _PATH,
     "anchor": "    found += _differ(_as_carried(stored), once, \"the record\", "
               "\"the record that received its default export\")\n",
     "replacement": "    pass\n",
     "tests": [_MERGED + "first-record-unwritten]"]},
    {"name": "portability_fill_of_a_repeat_unread", "file": _PATH,
     "anchor": "        if filled[first] != ([0, 1, 0] if first == \"default\" else [0, 0, 0]):\n",
     "replacement": "        if False:\n",
     "tests": [_MERGED + "fill-unreported-on-repeat]"]},
    {"name": "portability_record_after_three_merges_unread", "file": _PATH,
     "anchor": "            found += _differ(_content(stored), _content(second.held()), \"the record\", "
               "received)\n",
     "replacement": "            pass\n",
     "tests": [_MERGED + "fill-unfilled-on-repeat]"]},
    {"name": "portability_product_own_round_trip_unread", "file": _PATH,
     "anchor": "    if outcome[\"ok\"] is not True:\n",
     "replacement": "    if False:\n",
     "tests": [_OWN + "own-round-trip]"]},
    {"name": "portability_changed_copy_value_unread", "file": _PATH,
     "anchor": "    if named != [f\"stages row {key}: status is 'open' in the record and "
               "'passed' in its copy\"]:\n",
     "replacement": "    if False:\n",
     "tests": [_OWN + "copy-not-a-copy]"]},
    {"name": "portability_merge_refusal_read_as_taken", "file": _PATH,
     "anchor": "        if \"refused\" in outcome:\n",
     "replacement": "        if False:\n",
     "tests": [_INPUT + "refusing-merge]"]},
    {"name": "portability_stand_record_unwritten_accepted", "file": _PATH,
     "anchor": "            if held and store.merge_rows(conn, table, held, "
               "transfer.MERGE_KEYS[table], \"ignore\") != len(held):\n",
     "replacement": "            if False:\n",
     "tests": [_OWN_RECORD + "row-not-written]"]},
    {"name": "portability_stand_record_altered_accepted", "file": _PATH,
     "anchor": "    if lost:\n        raise Unreadable(f\"the record the stand made of {path.name} "
               "holds not what the stand wrote: {lost[0]}\")\n",
     "replacement": "    if False:\n        pass\n",
     "tests": [_OWN_RECORD + "column-not-kept]"]},
    {"name": "portability_unbound_note_accepted", "file": _PATH,
     "anchor": "    if note != NOTE or opening is None or binding is None:\n",
     "replacement": "    if False:\n",
     "tests": [_OWN_RECORD + "note-not-bound]"]},
    # --- the product's round trip for its space and its copies ----------------------------
    {"name": "portability_space_asked_unread", "file": _PATH,
     "anchor": "    if asks != (factor * _bytes(record), factor * _bytes(bigger)) or "
               "asks[1] <= asks[0]:\n",
     "replacement": "    if False:\n",
     "tests": [_ROUND_TRIP + "asking-one-need]"]},
    {"name": "portability_one_byte_short_unread", "file": _PATH,
     "anchor": "        if free < need and f\"needs {need} bytes free\" not in (refused or \"\"):\n",
     "replacement": "        if False:\n",
     "tests": [_ROUND_TRIP + "running-one-byte-short]"]},
    {"name": "portability_enough_space_unread", "file": _PATH,
     "anchor": "        if free == need and refused is not None:\n",
     "replacement": "        if False:\n",
     "tests": [_ROUND_TRIP + "refusing-with-the-need]"]},
    {"name": "portability_copy_outside_its_directory_unread", "file": _PATH,
     "anchor": "        self.stray.update(path for path in written "
               "if not path.startswith(f\"{workdir.name}/\"))\n",
     "replacement": "        self.stray.update()\n",
     "tests": [_ROUND_TRIP + "writing-outside-its-directory]"]},
    {"name": "portability_no_need_named_read_as_one", "file": _PATH,
     "anchor": "    if refused is None or marker not in refused:\n",
     "replacement": "    if False:\n",
     "tests": [_NO_NEED]},
    # --- the time profile on the three paths of the fallback --------------------------------
    {"name": "portability_profile_source_unread", "file": _PATH,
     "anchor": "        if answer != want:\n",
     "replacement": "        if False:\n",
     "tests": [_PROFILED + "another-source]"]},
    {"name": "portability_instructions_head_unread", "file": _PATH,
     "anchor": "for name in read if read[name][\"core_sha\"] != POLICY_HEAD]",
     "replacement": "for name in read if False]",
     "tests": [_PROFILED + "another-head]"]},
    {"name": "portability_record_created_unread", "file": _PATH,
     "anchor": "    if absent.exists():\n",
     "replacement": "    if False:\n",
     "tests": [_PROFILED + "creating-a-record]"]},
    {"name": "portability_policy_ledger_not_given", "file": _PATH,
     "anchor": "            judge_ledger_path=world.ledgers[\"judge\"], "
               "policy_ledger=world.ledgers[\"policy\"],\n",
     "replacement": "            judge_ledger_path=world.ledgers[\"judge\"], policy_ledger=None,\n",
     "tests": [_EVERY]},
    {"name": "portability_record_path_asked_as_forced", "file": _PATH,
     "anchor": "    read = {name: _profile(world, \"auto\" if name != \"forced\" else \"transcripts\", "
               "path)\n",
     "replacement": "    read = {name: _profile(world, \"transcripts\", path)\n",
     "tests": [_EVERY]},
    # --- what a reading found ---------------------------------------------------------------
    {"name": "portability_finding_of_a_step_unkept", "file": _PATH,
     "anchor": "        self._reading = [item for one in found for item in one]\n",
     "replacement": "        self._reading = []\n",
     "tests": [_KEPT]},
    {"name": "portability_unkept_finding_ignored", "file": _PATH,
     "anchor": "                if self._reading:\n",
     "replacement": "                if False:\n",
     "tests": [_KEPT]},
    {"name": "portability_unkept_finding_dropped", "file": _PATH,
     "anchor": "                    self.found += self._reading\n",
     "replacement": "                    pass\n",
     "tests": [_KEPT]},
    {"name": "portability_finding_in_an_unreadable_reading_unrejected", "file": _PATH,
     "anchor": "            if self.readings[name][\"found\"]:\n",
     "replacement": "            if False:\n",
     "tests": [_KEPT]},
    # --- what the run answers ---------------------------------------------------------------
    {"name": "portability_readings_findings_dropped", "file": _PATH,
     "anchor": "            found += stand.found\n",
     "replacement": "            pass\n",
     "tests": [_EXPORTED + "loses-a-row]"]},
    {"name": "portability_family_findings_dropped", "file": _PATH,
     "anchor": "            found += found_one\n",
     "replacement": "            pass\n",
     "tests": [_FAMILY + "a-finding]"]},
    {"name": "portability_family_unreadable_dropped", "file": _PATH,
     "anchor": "            unreadable += unreadable_one\n",
     "replacement": "            pass\n",
     "tests": [_FAMILY + "an-unreadable-reading]"]},
    {"name": "portability_lacking_option_unnamed", "file": _PATH,
     "anchor": "    lacking = [f\"--{name.replace('_', '-')}\" for name in LINE if not asked[name]]\n",
     "replacement": "    lacking = []\n",
     "tests": [_LACKING + "all-tables]"]},
    {"name": "portability_findings_answer_proved", "file": _PATH,
     "anchor": "    if found:\n        return REJECTED,",
     "replacement": "    if False:\n        return REJECTED,",
     "tests": [_EXPORTED + "loses-a-row]"]},
    # --- the machine the readings are asked of ----------------------------------------------
    {"name": "portability_contract_families_read_before_the_machine_admits_the_run", "file": _PATH,
     "anchor": "            with acceptance_suite.heavy_operation() as admitted:\n",
     "replacement": "            for option, family in FAMILY_FLAGS.items():\n"
                    "                if asked[option]:\n"
                    "                    read_family(report[\"readings\"][option], FAMILIES[family], option)\n"
                    "            with acceptance_suite.heavy_operation() as admitted:\n",
     "tests": [_REFUSED + "the-line-of-the-order]", _REFUSED + "one-family-flag]"]},
    {"name": "portability_started_on_a_machine_that_lacks_what_the_readings_need", "file": _PATH,
     "anchor": "                if busy:\n", "replacement": "                if False:\n",
     "tests": [_LACKS + "memory]", _LACKS + "disk]"]},
    {"name": "portability_run_the_machine_refused_read_as_ended_by_an_error", "file": _PATH,
     "anchor": "        except (*acceptance_suite.UNAVAILABLE, OSError) as error:\n"
               "            return acceptance_suite.unfinished(_untaken(report) if not started else report, started, error)",
     "replacement": "        except (*acceptance_suite.UNAVAILABLE, OSError) as error:\n            raise",
     "tests": [_REFUSED + "the-line-of-the-order]", _NO_SLOT]},
    {"name": "portability_readings_of_a_run_not_started_read_as_untouched", "file": _PATH,
     "anchor": "    readings = {name: {**entry, \"status\": \"not taken\"} if entry[\"asked\"] else entry\n"
               "                for name, entry in report[\"readings\"].items()}",
     "replacement": "    readings = report[\"readings\"]",
     "tests": [_REFUSED + "the-line-of-the-order]", _REFUSED + "one-family-flag]"]},
]
