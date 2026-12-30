"""Mutants of the versioned allowlist of a transfer (lib/telemetry/allowlist.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_ALLOWLIST = "scripts/lib/telemetry/allowlist.py"
_P = "scripts/tests/test_telemetry_portability.py::"
_A = "scripts/tests/test_telemetry_allowlist.py::"
_C = "scripts/tests/test_telemetry_cause.py::"

_CARRIED = '        carried[name] = (OMITTED_NOTE if isinstance(value, str) and not with_text else value) \\\n'
_MERGE_BOUNDARY = "test_merge_refuses_a_critique_event_that_breaks_the_text_boundary"
_PROJECTED = "test_projection_withholds_text_once_and_leaves_an_absent_value_absent"


def _mutant(name, anchor, replacement, *tests):
    return {"name": name, "file": _ALLOWLIST, "anchor": anchor, "replacement": replacement,
            "tests": list(tests)}


MUTANTS = [
    # --- the one JSON reader of every text a transfer may carry -------------------------
    _mutant("json_reader_keeps_the_last_of_one_name",
            "        if name in names:\n            raise RepeatedName(name)\n",
            "        if False:\n            raise RepeatedName(name)\n",
            _A + "test_the_one_json_reader_refuses_a_name_twice_and_every_number_that_is_not_finite",
            _P + "test_the_usage_of_a_session_crosses_both_sides_as_the_sync_writes_it"),
    _mutant("json_reader_admits_a_number_that_is_not_finite",
            '    raise ValueError(f"{name} is no JSON value")\n',
            "    return name\n",
            _A + "test_the_one_json_reader_refuses_a_name_twice_and_every_number_that_is_not_finite"),
    # --- the payload of an event, read by kind, member, class and text mode --------------
    _mutant("payload_accepts_a_member_nobody_classified",
            '    if unclassified:\n        return f"carries field(s) {unclassified!r} payload version '
            '{PAYLOAD_VERSION} does not classify"\n',
            '    if False:\n        return f"carries field(s) {unclassified!r} payload version '
            '{PAYLOAD_VERSION} does not classify"\n',
            _P + "test_an_export_refuses_a_member_the_allowlist_does_not_classify",
            _P + _MERGE_BOUNDARY,
            _A + "test_a_payload_is_read_by_kind_member_class_and_text_mode"),
    _mutant("payload_accepts_a_kind_nobody_classified",
            '    if not classified_kind(kind):\n        return f"is of kind {kind!r}, which payload version '
            '{PAYLOAD_VERSION} does not classify"\n',
            '    if False:\n        return f"is of kind {kind!r}, which payload version '
            '{PAYLOAD_VERSION} does not classify"\n',
            _A + "test_a_payload_is_read_by_kind_member_class_and_text_mode",
            _P + "test_a_note_inside_a_critique_event_counts_as_a_leak"),
    _mutant("payload_accepts_text_in_a_transfer_that_did_not_opt_in",
            '            if not with_text and not cause.is_omitted(value):\n                return f"carries its '
            'text in {name!r} in a transfer that did not opt in to text"\n',
            '            if False:\n                return f"carries its text in {name!r} in a transfer '
            'that did not opt in to text"\n',
            _P + _MERGE_BOUNDARY,
            _A + "test_a_payload_is_read_by_kind_member_class_and_text_mode"),
    _mutant("projection_drops_a_classified_member",
            "        cls = member_class(kind, name)\n" + _CARRIED,
            '        if name == "difficulty_index":\n            continue\n'
            "        cls = member_class(kind, name)\n" + _CARRIED,
            _P + "test_a_default_export_withholds_the_note_a_critique_event_carries",
            _C + "test_every_member_of_a_live_critique_event_is_one_a_transfer_classifies"),
    _mutant("projection_marks_an_absent_value_as_withheld",
            _CARRIED,
            '        carried[name] = (OMITTED_NOTE if not with_text else value) \\\n',
            _P + "test_a_default_export_keeps_the_absent_note_of_a_critique_event_absent",
            _A + _PROJECTED),
    _mutant("projection_carries_text_whatever_the_transfer_opted_in",
            _CARRIED,
            "        carried[name] = (OMITTED_NOTE if isinstance(value, str) and with_text else value) \\\n",
            _P + "test_a_default_export_withholds_the_note_a_critique_event_carries",
            _P + "test_an_opt_in_export_carries_the_note_in_both_of_its_places",
            _A + _PROJECTED),
    _mutant("projection_withholds_no_text",
            "            if cls is not None and cls.text else value\n    return carried\n",
            "            if False else value\n    return carried\n",
            _P + "test_a_default_export_withholds_the_note_a_critique_event_carries",
            _A + _PROJECTED),
    _mutant("critique_leaves_one_member_of_a_live_event_unclassified",
            'cause.NOTE_FIELD: TEXT, "difficulty_index": NUMBER,',
            "cause.NOTE_FIELD: TEXT,",
            _C + "test_every_member_of_a_live_critique_event_is_one_a_transfer_classifies",
            _P + "test_a_default_export_withholds_the_note_a_critique_event_carries"),
    # --- a column of a merged table -------------------------------------------------------
    _mutant("column_nobody_classified_is_read_as_an_identifier",
            '    if column not in COLUMNS.get(table, ()):\n        return None\n',
            "    if False:\n        return None\n",
            _P + "test_merge_refuses_an_unknown_column_before_writing",
            _P + "test_a_note_inside_a_critique_event_counts_as_a_leak"),
    _mutant("column_text_crosses_without_the_opt_in",
            '        if not with_text and not cause.is_omitted(value):\n            return f"{table}.{column} '
            'carries its text in a transfer that did not opt in to text"\n',
            '        if False:\n            return f"{table}.{column} carries its text in a transfer that did '
            'not opt in to text"\n',
            _A + "test_a_refusal_names_the_position_and_never_the_value",
            _P + _MERGE_BOUNDARY),
    _mutant("column_opening_crosses_without_the_opt_in",
            "    if cls.opening and not with_text:\n",
            "    if False:\n",
            _A + "test_a_refusal_names_the_position_and_never_the_value",
            _P + "test_an_opening_crosses_only_in_a_transfer_that_opted_in_to_text"),
    _mutant("column_accepts_an_omission_marker_of_an_unknown_version",
            '        if cause.unknown_omission(value):\n            return f"{table}.{column} holds an omission '
            'marker of a version this Core does not hold"\n',
            '        if False:\n            return f"{table}.{column} holds an omission marker of a version '
            'this Core does not hold"\n',
            _P + "test_an_omission_marker_of_a_version_this_core_does_not_hold_is_refused"),
    _mutant("flag_admits_any_value_equal_to_one_or_zero",
            '    return isinstance(value, bool) or (type(value) is int and value in (0, 1))\n',
            "    return value in (0, 1)\n",
            _A + "test_a_class_admits_its_shape_and_refuses_the_rest"),
]
