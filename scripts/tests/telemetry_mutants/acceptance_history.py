"""Mutants of the contract families of the record's history (lib/telemetry/acceptance_history.py):
what the conservation of a merged record asks of each event a source held — the event the record
does not hold, the event it holds otherwise under the id of a source, the event no source held,
the count of the events and what a refusal may name of an event — and what the reading of a
pinned merge asks of the delivery its task receipt names.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_history.py"
_T = "scripts/tests/test_telemetry_acceptance.py::"
_ORDERS = _T + "test_the_epoch_family_reads_each_event_a_source_held_in_both_merge_orders"
_CHANGED = _T + "test_the_epoch_family_names_a_changed_event_by_its_session_and_time_and_never_by_its_payload"
_H = "scripts/tests/test_telemetry_acceptance_history.py::"
_ENVIRONMENT = _H + "test_git_acts_on_the_private_repository_alone_and_no_command_is_waited_for_beyond_one_limit"
_UNTOUCHED = _H + "test_a_repository_the_environment_names_is_left_as_it_was_while_a_private_chain_is_built_and_read"
_REPLACEMENT = _H + "test_a_replacement_ref_of_the_private_repository_changes_nothing_the_walk_reads"
_GRAFT = _H + "test_a_graft_file_of_the_private_repository_cuts_no_commit_out_of_the_walk"
_LIMIT = _H + "test_a_command_of_git_that_cannot_be_run_or_does_not_end_in_time_is_no_reading"
_TRAILERS = _H + "test_trailers_are_read_as_git_reads_them_by_default_whatever_the_repository_of_the_run_configures"
_SECOND_PARENT = _H + "test_a_merge_whose_second_parent_is_the_base_is_read_inside_the_delivery"
_BELOW = _H + "test_a_merge_that_took_no_base_in_is_read_inside_the_delivery_below_the_merge_that_did"
_OTHER = _H + "test_a_receipt_naming_another_pair_or_a_tag_is_refused_for_that_pair_alone"
_NAMED = _H + "test_the_refusal_of_a_merge_outside_names_the_delivery_the_receipt_names"

MUTANTS = [
    # An event a source held that the merged record does not hold.
    {"name": "epoch_lost_event_not_named", "file": _PATH,
     "anchor": "            if event_id not in held:\n", "replacement": "            if False:\n",
     "tests": [_ORDERS]},
    # An event the merged record holds otherwise under the id a source held it by.
    {"name": "epoch_changed_event_not_named", "file": _PATH,
     "anchor": "            elif held[event_id] != event:\n", "replacement": "            elif False:\n",
     "tests": [_CHANGED]},
    # An event no source held.
    {"name": "epoch_foreign_event_not_named", "file": _PATH,
     "anchor": "        if event_id not in source_of:\n", "replacement": "        if False:\n",
     "tests": [_ORDERS]},
    # The count of the events, asked apart from the identity of each.
    {"name": "epoch_event_count_not_compared", "file": _PATH,
     "anchor": "    if len(held) != len(source_of):\n", "replacement": "    if False:\n",
     "tests": [_ORDERS]},
    # What a refusal names of an event: never a member of its payload.
    {"name": "epoch_refusal_carries_the_payload", "file": _PATH,
     "anchor": "    return f\"event {event_id} of {event[0]} at {event[4]}\"\n",
     "replacement": "    return f\"event {event_id} of {event[0]} at {event[4]} {event[-1]}\"\n",
     "tests": [_CHANGED]},
    # How the history reads git: in a private repository alone, as the objects hold it and within
    # one limit of time.
    {"name": "history_git_reads_the_environment_of_the_run", "file": _PATH,
     "anchor": "           if not name.startswith(\"GIT_\") and name != \"SSH_AUTH_SOCK\"}",
     "replacement": "           if name != \"SSH_AUTH_SOCK\"}",
     "tests": [_ENVIRONMENT, _UNTOUCHED]},
    # The pair is removed as a whole: this git takes the pair's presence alone as the switch and
    # reads no value, so a control that changes the value proves nothing.
    {"name": "history_replacement_refs_read", "file": _PATH,
     "anchor": "\"GIT_NO_REPLACE_OBJECTS\": \"1\",\n", "replacement": "",
     "tests": [_REPLACEMENT]},
    {"name": "history_graft_file_read", "file": _PATH,
     "anchor": "\"GIT_GRAFT_FILE\": os.devnull,\n", "replacement": "",
     "tests": [_GRAFT]},
    {"name": "history_git_waited_for_without_a_limit", "file": _PATH,
     "anchor": "capture_output=True, env=env, timeout=GIT_LIMIT_S, text=text,",
     "replacement": "capture_output=True, env=env, text=text,",
     "tests": [_LIMIT]},
    {"name": "history_trailer_parse_in_the_repository_of_the_run", "file": _PATH,
     "anchor": "_git_env() | {\"GIT_DIR\": NO_REPOSITORY}", "replacement": "_git_env()",
     "tests": [_TRAILERS]},
    # What the reading of a pinned merge asks of the delivery its task receipt names: that
    # the pair is a range and that the commit is reachable from the head and from the base not.
    {"name": "history_merge_pair_unchecked", "file": _PATH,
     "anchor": "    is_range = delivery is not None and _ancestor(repo, delivery[0], delivery[1], objects)\n",
     "replacement": "    is_range = delivery is not None\n",
     "tests": [_SECOND_PARENT, _OTHER]},
    {"name": "history_merge_head_unread", "file": _PATH,
     "anchor": "    in_range = (is_range and _ancestor(repo, full, delivery[1], objects)\n",
     "replacement": "    in_range = (is_range and True\n",
     "tests": [_OTHER]},
    # The rule the reading had before: the base of the delivery taken as an ancestor of the
    # commit, which the third pinned merge fails.
    {"name": "history_merge_base_taken_as_required", "file": _PATH,
     "anchor": "    in_range = (is_range and _ancestor(repo, full, delivery[1], objects)\n",
     "replacement": "    in_range = (is_range and _ancestor(repo, delivery[0], full, objects) and True\n",
     "tests": [_SECOND_PARENT, _BELOW]},
    {"name": "history_merge_base_unread", "file": _PATH,
     "anchor": "                and not _ancestor(repo, full, delivery[0], objects))\n",
     "replacement": "                and True)\n",
     "tests": [_OTHER]},
    {"name": "history_merge_delivery_uncompared", "file": _PATH,
     "anchor": "    elif reading[\"delivery\"] != delivery:\n", "replacement": "    elif False:\n",
     "tests": [_SECOND_PARENT]},
    {"name": "history_merge_receipt_tag_peeled", "file": _PATH,
     "anchor": "        return _git(repo, \"cat-file\", \"-t\", value, objects=objects) == \"commit\"\n",
     "replacement": "        _git(repo, \"rev-parse\", \"--verify\", f\"{value}^{{commit}}\", objects=objects)\n"
                    "        return True\n",
     "tests": [_OTHER]},
    # The refusals of the range name the pair the receipt named, and a receipt without a
    # pair is not judged on the pin's pair.
    {"name": "history_merge_range_named_by_the_pin", "file": _PATH,
     "anchor": "the commit lies outside the delivery {named[0][:12]}..{named[1][:12]}",
     "replacement": "the commit lies outside the delivery {delivery[0][:12]}..{delivery[1][:12]}",
     "tests": [_NAMED]},
    {"name": "history_merge_absent_pair_judged", "file": _PATH,
     "anchor": "    if named is not None:\n", "replacement": "    if True:\n",
     "tests": [_OTHER]},
]
