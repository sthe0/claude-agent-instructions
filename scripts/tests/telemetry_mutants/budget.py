"""Mutants of the recording-cost mode of the acceptance command (lib/telemetry/acceptance_modes.py)
and of the reading of one hook emission it judges (telemetry-bench.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_MODES = "scripts/lib/telemetry/acceptance_modes.py"
_BENCH = "scripts/telemetry-bench.py"
_A = "scripts/tests/test_telemetry_acceptance.py::"
_B = "scripts/tests/test_telemetry_bench.py::"

_FAILED_CHILD = _A + "test_a_hook_child_that_failed_is_refused_though_it_printed_a_time"
_UNTIMED = _A + "test_a_hook_emission_whose_time_is_not_a_finite_number_is_refused"
_LOST_LINE = _A + "test_one_hook_emission_that_left_no_line_of_its_own_is_refused"
_REFUSED_LOCK_WAIT = _A + "test_a_lock_wait_outside_the_bound_is_refused"

MUTANTS = [
    {"name": "bench_times_a_hook_child_that_failed", "file": _BENCH,
     "anchor": "    if done.returncode != 0:\n        return math.inf, math.inf\n",
     "replacement": "",
     "tests": [_B + "test_a_hook_child_that_failed_is_not_timed_though_it_printed_a_time", _FAILED_CHILD]},
    {"name": "bench_times_a_hook_child_whose_emitter_appended_nothing", "file": _BENCH,
     "anchor": "    if appended != \"True\":\n        return math.inf, math.inf\n",
     "replacement": "",
     "tests": [_B + "test_a_hook_child_whose_emitter_appended_nothing_is_not_timed"]},
    {"name": "bench_ignores_a_hook_emission_that_gave_no_time", "file": _BENCH,
     "anchor": "    failures += [f\"{untimed} of the {hook_runs} hook emission(s) gave no time\"] * (untimed > 0)\n",
     "replacement": "",
     "tests": [_B + "test_bench_fails_when_one_hook_emission_of_many_gave_no_time", _FAILED_CHILD]},
    {"name": "budget_counts_a_hook_emission_that_gave_no_time", "file": _MODES,
     "anchor": "    if untimed:",
     "replacement": "    if False:",
     "tests": [_FAILED_CHILD, _UNTIMED]},
    {"name": "budget_counts_a_hook_emission_without_a_line_of_its_own", "file": _MODES,
     "anchor": '    if counted["other"]:',
     "replacement": "    if False:",
     "tests": [_LOST_LINE]},
    {"name": "budget_counts_a_hook_line_an_earlier_emission_left", "file": _MODES,
     "anchor": '    if counted["repeated"]:',
     "replacement": "    if False:",
     "tests": [_LOST_LINE]},
    {"name": "budget_asks_the_bench_which_commands_to_time", "file": _MODES,
     "anchor": "    for name in REQUIRED_COMMANDS:",
     "replacement": "    for name in ():",
     "tests": [_A + "test_a_command_the_order_asks_for_that_the_bench_did_not_run_is_refused"]},
    {"name": "budget_does_not_judge_a_real_wait_which_ends_in_giving_up", "file": _MODES,
     "anchor": '        for case, call in (("held elsewhere", held), ("let go in time", released)):\n',
     "replacement": '        for case, call in (("let go in time", released),):\n',
     "tests": [_REFUSED_LOCK_WAIT]},
    {"name": "budget_does_not_judge_a_real_wait_which_ends_in_getting_the_lock", "file": _MODES,
     "anchor": '        for case, call in (("held elsewhere", held), ("let go in time", released)):\n',
     "replacement": '        for case, call in (("held elsewhere", held),):\n',
     "tests": [_REFUSED_LOCK_WAIT]},
    {"name": "budget_does_not_judge_the_waits_asked_of_sqlite", "file": _MODES,
     "anchor": "            for into_call_ms, busy_ms in call[\"busy\"]:\n",
     "replacement": "            for into_call_ms, busy_ms in ():\n",
     "tests": [_REFUSED_LOCK_WAIT]},
    {"name": "budget_does_not_read_the_deadline_the_product_gives_a_call", "file": _MODES,
     "anchor": "    if deadlines and max(deadlines) > lock_wait_ms:\n",
     "replacement": "    if False:",
     "tests": [_REFUSED_LOCK_WAIT,
               _A + "test_a_product_with_a_deadline_longer_than_the_bound_is_refused_as_read"]},
    {"name": "budget_widens_the_bound_for_the_product_s_own_clock", "file": _MODES,
     "anchor": "            if own[\"left_waits_at_ms\"] > lock_wait_ms:",
     "replacement": "            if own[\"left_waits_at_ms\"] > lock_wait_ms * 1.2:",
     "tests": [_REFUSED_LOCK_WAIT]},
    {"name": "budget_counts_a_lock_let_go_after_the_product_gave_up_as_let_go_in_time", "file": _MODES,
     "anchor": "        elif _measured(deadline_ms) and let_go_at_ms > deadline_ms:\n",
     "replacement": "        elif False:\n",
     "tests": [_A + "test_a_lock_let_go_only_after_the_product_gives_up_is_no_control_of_one_let_go_in_time"]},
    {"name": "budget_counts_a_lock_let_go_in_time_and_not_taken_as_let_go_in_time", "file": _MODES,
     "anchor": "        elif _measured(deadline_ms) and not _applied_in_full(released[\"answer\"]):\n",
     "replacement": "        elif False:\n",
     "tests": [_A + "test_a_lock_let_go_only_after_the_product_gives_up_is_no_control_of_one_let_go_in_time"]},
    {"name": "budget_does_not_read_the_moment_a_lock_is_let_go_at", "file": _MODES,
     "anchor": "        if not _measured(let_go_at_ms):\n",
     "replacement": "        if False:\n",
     "tests": [_A + "test_a_lock_wait_which_was_not_measured_is_missing_evidence",
               _A + "test_a_refusal_read_from_a_measurement_is_not_hidden_by_a_reading_which_is_missing"]},
    {"name": "budget_refuses_a_line_left_for_later_once_the_lock_is_let_go", "file": _MODES,
     "anchor": "        if not (_applied_in_full(released[\"answer\"]) or "
               "_left_for_later(released[\"answer\"])):\n",
     "replacement": "        if not _applied_in_full(released[\"answer\"]):\n",
     "tests": [_A + "test_a_lock_let_go_only_after_the_product_gives_up_is_no_control_of_one_let_go_in_time"]},
    {"name": "budget_lets_a_missing_reading_hide_a_refusal", "file": _MODES,
     "anchor": "    if gaps or unmeasured:\n        if refusals:\n",
     "replacement": "    if gaps or unmeasured:\n        if False:\n",
     "tests": [_A + "test_a_refusal_read_from_a_measurement_is_not_hidden_by_a_reading_which_is_missing"]},
    {"name": "budget_reports_a_lock_wait_which_could_not_be_measured_and_nothing_else", "file": _MODES,
     "anchor": "            waits, unmeasured = [], f\"{type(error).__name__}: {error}\"\n",
     "replacement": "            return MISSING, {**report, \"ok\": False, \"diagnostic\": \"the lock waits could not "
                    "be measured\"}\n",
     "tests": [_A + "test_what_the_bench_measured_is_refused_though_the_lock_waits_could_not_be_measured"]},
    {"name": "budget_holder_pipes_left_open_once_the_lock_is_let_go", "file": _MODES,
     "anchor": "                finally:\n                    # Closed whether the holder ended or not: with its pipe closed it "
               "reads an\n                    # end and ends.\n                    self._close_pipes()\n",
     "replacement": "                finally:\n                    # Closed whether the holder ended or not: with its pipe closed it "
                    "reads an\n                    # end and ends.\n                    pass\n",
     "tests": [_A + "test_the_record_s_lock_holder_closes_its_pipes_once_it_has_ended"]},
    {"name": "budget_holder_pipes_left_open_once_it_could_not_take_the_lock", "file": _MODES,
     "anchor": "            self._holder.wait()\n            self._close_pipes()\n",
     "replacement": "            self._holder.wait()\n            pass\n",
     "tests": [_A + "test_the_record_s_lock_holder_closes_its_pipes_once_it_has_ended"]},
    {"name": "budget_holder_pipes_never_closed", "file": _MODES,
     "anchor": "        self._holder.stdin.close()\n        self._holder.stdout.close()\n",
     "replacement": "        pass\n",
     "tests": [_A + "test_the_record_s_lock_holder_closes_its_pipes_once_it_has_ended"]},
]
