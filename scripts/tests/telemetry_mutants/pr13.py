"""Mutants of PR 13: the checkpoint runner's pacing (lib/telemetry/store.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.

The two properties, pinned by the PR 13 invariant test in test_telemetry_sync_scale.py on the
live failure shape (a WAL accumulated to hundreds of pages under a reader that blocks every
reset): while a sync runs with the runner active, the count of checkpoint passes whose I/O
window overlaps the sync's write phase is bounded by the period (a pass at most every
CHECKPOINT_PERIOD_S of the chosen candidate) — the disk-I/O coupling the pacing removes, the
lock-level claim of PR 12 being true but not the whole story — and checkpointing still runs
within the period after the syncs end (stop() always yields one final pass). The first mutant
collapses the period back to 0 (a pass on every wait wake-up, so the passes land dense inside
the sync's write phase), so the pacing bound breaks. The second mutant never runs a pass at
all (the runner loops without checking), so no pass ever lands and both the pass count on
sync.end and the spacing assertion break: each property is discriminated by its own mutant,
not only asserted.
"""
from __future__ import annotations

_STORE = "scripts/lib/telemetry/store.py"
_S = "scripts/tests/test_telemetry_sync_scale.py::"
_PACING = _S + "test_pacing_bounds_pass_overlap_with_a_syncs_write_phase"

MUTANTS = [
    {"name": "pacing_bounds_pass_overlap", "file": _STORE,
     "anchor": ("            while not self._one_pass():\n"
                "                self._stop_event.wait(CHECKPOINT_PERIOD_S)"),
     "replacement": ("            while not self._one_pass():\n"
                     "                self._stop_event.wait(0)"),
     "tests": [_PACING]},
    {"name": "checkpointing_still_runs_after_pacing", "file": _STORE,
     "anchor": "            while not self._one_pass():",
     "replacement": "            while False:\n                self._one_pass()",
     "tests": [_PACING]},
]