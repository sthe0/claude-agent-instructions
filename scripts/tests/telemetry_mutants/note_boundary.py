"""Mutants of the boundary of a cause's note (lib/telemetry/portability.py: _redacted and
_validate_note_line; lib/telemetry/cause.py: the binding of a note): what a transfer may carry
of a note, of the binding of a withheld note and of the opening that travels with text alone,
what a merge may do to a stored note, and what a binding holds a note to.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_FILE = "scripts/lib/telemetry/portability.py"
_CAUSE = "scripts/lib/telemetry/cause.py"
_T = "scripts/tests/test_telemetry_portability.py::"

_WITHHELD_OPENING = _T + "test_a_transfer_with_text_still_refuses_an_opening_beside_a_withheld_note"
_NO_NOTE_BINDING = _T + "test_a_first_delivery_refuses_a_binding_that_comes_without_a_note"
_LOST_BINDING = _T + "test_text_offered_to_a_stored_omission_whose_binding_was_lost_is_refused"
_FOREIGN_OPENING = _T + "test_text_under_a_foreign_opening_is_not_the_delivery_of_a_stored_real_note"
_REPLACED_BINDING = _T + "test_the_binding_of_a_stored_note_is_never_replaced"
_ALTERED_OPENING = _T + "test_merge_refuses_an_altered_opening"
_WRONG_VALUE = _T + "test_merge_refuses_a_wrong_value_under_correct_identifiers"
_REPLAY = _T + "test_merge_refuses_a_replay_of_a_cause_under_another_origin"
_ABSENT_NOTE = _T + "test_an_absent_note_is_never_filled_by_identifiers_alone"
_NEVER_REPLACED = _T + "test_a_stored_real_note_is_never_replaced"
_FIXTURE = _T + "test_merge_of_two_origins_keeps_235_fixture_causes"
_DEFAULT_EXPORT = _T + "test_default_export_carries_the_binding_not_the_text_or_the_opening"
_OPENING_TRANSFER = _T + "test_an_opening_crosses_only_in_a_transfer_that_opted_in_to_text"
_FIRST_DELIVERY = _T + "test_first_delivery_refuses_text_that_no_opening_proves"
_ANOTHER_ROW = _T + "test_a_first_delivery_is_refused_where_the_opening_belongs_to_another_row_or_origin"
_TWIN = _T + "test_the_opening_of_one_of_two_equal_notes_proves_nothing_for_the_other"
_RELOCATED = _T + "test_text_under_its_own_opening_proves_nothing_for_a_relocated_omission"
_WITHHELD = _T + "test_an_unavailable_opening_keeps_the_omission_withheld"
_CAPTURE = _T + "test_capture_binds_a_real_note_never_a_marker_or_an_absent_note"
_MIGRATION = _T + "test_an_interrupted_binding_migration_writes_nothing"
_FILL = _T + "test_enriched_merge_fills_the_stored_omission_once_and_leaks_nothing_after"


def _mutant(name, anchor, replacement, *tests, file=_FILE):
    return {"name": name, "file": file, "anchor": anchor, "replacement": replacement,
            "tests": list(tests)}


MUTANTS = [
    # --- what a transfer may carry --------------------------------------------------------
    _mutant("an_export_carries_the_opening_of_a_withheld_note",
            "    for column in OPENING_COLUMNS.get(table, ()):\n", "    for column in ():\n",
            _DEFAULT_EXPORT, _OPENING_TRANSFER),
    _mutant("a_line_carries_an_opening_without_text",
            "    if not offered and salt is not None:\n", "    if False:\n", _WITHHELD_OPENING),
    _mutant("a_first_delivery_carries_a_binding_without_a_note",
            "        if note is None and binding is not None:\n", "        if False:\n", _NO_NOTE_BINDING),
    # --- a line that reaches a row the record stores --------------------------------------
    _mutant("no_row_is_held_to_the_origin_it_is_stored_under",
            "    if line.get(\"origin\") != stored.get(\"origin\") and not shared_fixture:\n",
            "    if False:\n", _REPLAY),
    _mutant("every_line_is_the_fixture_row",
            "    shared_fixture = _same_fixture_row(stored, row)\n", "    shared_fixture = True\n", _REPLAY),
    _mutant("no_line_is_the_fixture_row",
            "    shared_fixture = _same_fixture_row(stored, row)\n", "    shared_fixture = False\n", _FIXTURE),
    _mutant("immutable_content_may_differ",
            "    if changed:\n", "    if False:\n", _FIXTURE),
    _mutant("an_absent_optional_note_is_filled_as_an_omission",
            '        raise Refused(f"{path}: cause {cause_id!r} holds an absent optional note, not an "\n'
            '                      f"omission; identifiers alone cannot fill it")\n',
            "        return\n", _ABSENT_NOTE),
    _mutant("a_stored_omission_without_a_binding_is_filled_under_any_proof",
            "                if stored_binding is None:\n", "                if False:\n", _LOST_BINDING),
    _mutant("the_opening_of_a_fill_is_not_checked",
            '                                  f"binding to prove the offered text")\n'
            '                reason = cause.verify_note_binding(note, salt, stored_binding, stored.get("origin"),\n'
            "                                                   cause_id)\n"
            "                if reason is not None:\n",
            '                                  f"binding to prove the offered text")\n'
            '                reason = cause.verify_note_binding(note, salt, stored_binding, stored.get("origin"),\n'
            "                                                   cause_id)\n"
            "                if False:\n", _ALTERED_OPENING, _WRONG_VALUE),
    # The origin of a fill's proof is the stored row's. A line that names another origin is
    # refused above unless it is the fixture row, and a fixture row carries no note, so a
    # mutant that reads that origin from the line is the same code on every reachable path.
    # The withheld case is the one that differs: text with no opening neither fills nor refuses.
    _mutant("text_without_an_opening_is_refused_instead_of_leaving_the_omission_withheld",
            "            if salt is None:\n", "            if False:\n", _WITHHELD),
    # --- the first delivery of a row, to a record that holds none yet -----------------------
    _mutant("a_first_delivery_is_not_proved_for_its_row_under_its_origin",
            '            reason = cause.verify_note_binding(note, salt, binding, line.get("origin"), cause_id)\n'
            "            if reason is not None:\n",
            '            reason = cause.verify_note_binding(note, salt, binding, line.get("origin"), cause_id)\n'
            "            if False:\n", _FIRST_DELIVERY, _ANOTHER_ROW),
    # --- what a binding holds the note to (lib/telemetry/cause.py) ---------------------------
    _mutant("a_binding_is_made_without_its_row_and_origin",
            "    return salt.hex(), note_binding_value(note, salt, note_binding_domain(origin, cause_id))\n",
            '    return salt.hex(), note_binding_value(note, salt, b"")\n',
            _CAPTURE, _MIGRATION, _FILL, file=_CAUSE),
    _mutant("a_binding_is_proved_without_its_row_and_origin",
            "    proven = note_binding_value(note, salt, note_binding_domain(origin, cause_id))\n",
            '    proven = note_binding_value(note, salt, b"")\n',
            _CAPTURE, _MIGRATION, _FILL, file=_CAUSE),
    _mutant("a_binding_is_proved_without_its_origin",
            "    proven = note_binding_value(note, salt, note_binding_domain(origin, cause_id))\n",
            '    proven = note_binding_value(note, salt, note_binding_domain("", cause_id))\n',
            _FILL, _RELOCATED, file=_CAUSE),
    _mutant("a_binding_is_proved_without_its_row",
            "    proven = note_binding_value(note, salt, note_binding_domain(origin, cause_id))\n",
            '    proven = note_binding_value(note, salt, note_binding_domain(origin, ""))\n',
            _FILL, _ANOTHER_ROW, _TWIN, file=_CAUSE),
    _mutant("the_opening_of_a_stored_real_note_is_not_checked",
            "            if salt is not None and stored_binding is not None:\n", "            if False:\n",
            _FOREIGN_OPENING),
    _mutant("a_stored_real_note_is_replaced",
            "            if note != stored_note:\n", "            if False:\n", _NEVER_REPLACED),
    _mutant("the_binding_of_a_stored_note_is_replaced",
            "    if binding is not None and stored_binding is not None and binding != stored_binding:\n",
            "    if False:\n", _REPLACED_BINDING),
]
