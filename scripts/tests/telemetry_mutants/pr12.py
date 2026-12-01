"""Mutants of PR 12: the checkpoint pass out of the write transaction (lib/telemetry/store.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.

The two properties, pinned by the load-shape tests in test_telemetry_sync_scale.py on the
live failure shape (a WAL accumulated to hundreds of pages): the in-COMMIT checkpoint pass is
off — a sync's hold stays inside the 5000 ms acceptance bound where the control configuration
(wal_autocheckpoint=200, the pr11 bound this PR replaced) breaks it — and checkpointing still
runs out of the transaction: the runner's passes land on sync.end and the accumulated pages
really reach the record. The first mutant restores the pre-PR 12 configuration wholesale (the
constant back to 200: every COMMIT runs the pass again, and the runner — gated on the same
constant — does nothing), so the production half of the hold test breaks its bound. The second
mutant leaves the constant at 0 but never starts the runner, so no pass ever runs and the
copy test sees zero passes on sync.end: each property is discriminated by its own mutant,
not only asserted.
"""
from __future__ import annotations

_STORE = "scripts/lib/telemetry/store.py"
_S = "scripts/tests/test_telemetry_sync_scale.py::"
_HOLD_BOUND = _S + "test_sync_hold_on_accumulated_wal_stays_inside_the_bound_where_control_breaks_it"
_COPIES = _S + "test_checkpoint_runner_copies_the_accumulated_wal_into_the_record"

MUTANTS = [
    {"name": "checkpoint_out_of_transaction", "file": _STORE,
     "anchor": "WAL_AUTOCHECKPOINT_PAGES = 0\n\n_clock = time.monotonic",
     "replacement": "WAL_AUTOCHECKPOINT_PAGES = 200\n\n_clock = time.monotonic",
     "tests": [_HOLD_BOUND]},
    {"name": "checkpointing_still_runs", "file": _STORE,
     "anchor": ("    def start_if_active(self) -> None:\n"
                "        if self.active:\n"
                "            self.start()\n"
                "            self._launch_count += 1"),
     "replacement": "    def start_if_active(self) -> None:\n        pass",
     "tests": [_COPIES]},
]
