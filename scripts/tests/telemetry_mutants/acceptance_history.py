"""Mutants of the contract families of the record's history (lib/telemetry/acceptance_history.py):
what the conservation of a merged record asks of each event a source held — the event the record
does not hold, the event it holds otherwise under the id of a source, the event no source held,
the count of the events and what a refusal may name of an event.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_PATH = "scripts/lib/telemetry/acceptance_history.py"
_T = "scripts/tests/test_telemetry_acceptance.py::"
_ORDERS = _T + "test_the_epoch_family_reads_each_event_a_source_held_in_both_merge_orders"
_CHANGED = _T + "test_the_epoch_family_names_a_changed_event_by_its_session_and_time_and_never_by_its_payload"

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
]
