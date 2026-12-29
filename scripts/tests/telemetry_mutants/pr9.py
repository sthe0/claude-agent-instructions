"""Mutants of PR 9: a transcript deleted between listing and reading (lib/telemetry/tokens.py,
lib/telemetry/snapshot.py), the CPU clock of the recording-cost benchmark (telemetry-bench.py),
the sync's materialize outside the write transaction and its sync.end row
(lib/telemetry/sync.py, lib/telemetry/store.py), and
check-latency's lock-contention window and judged-session floor (lib/telemetry/report.py,
scripts/telemetry.py).

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_TOKENS = "scripts/lib/telemetry/tokens.py"
_SNAPSHOT = "scripts/lib/telemetry/snapshot.py"
_BENCH = "scripts/telemetry-bench.py"
_K = "scripts/tests/test_telemetry_tokens.py::"
_B = "scripts/tests/test_telemetry_bench.py::"
_SYNC = "scripts/lib/telemetry/sync.py"
_STORE = "scripts/lib/telemetry/store.py"
_REPORT = "scripts/lib/telemetry/report.py"
_CLI = "scripts/telemetry.py"
_S = "scripts/tests/test_telemetry_sync_scale.py::"
_L = "scripts/tests/test_telemetry_live_shape.py::"
_UNCHANGED = "return events <= stored[0] and spawns <= stored[1] and tasks <= stored[2] and keyed <= stored[3]"
_HOLD_END = "outcome[\"value\"] = work(conn)\n                _commit(conn)\n"
_CONTENTION = "tuple(report.outage_end_from_landing(conn, _as_dict(f)) for f in contention)"

_COVERAGE_CATCH = ("            verdict = _transcript_coverage(conn, path, session)\n"
                   "        except FileNotFoundError:\n")
_CHECK_CATCH = ("            lines = list(_usage_lines(path, session, limit))\n"
                "        except FileNotFoundError:\n")
_SNAPSHOT_CATCH = "        except FileNotFoundError as err:\n"

MUTANTS = [
    # a transcript deleted between listing and reading
    {"name": "vanished_transcript_raises_in_coverage", "file": _TOKENS, "anchor": _COVERAGE_CATCH,
     "replacement": _COVERAGE_CATCH + "            raise\n",
     "tests": [_K + "test_check_imported_coverage_counts_transcript_vanished_after_listing",
               _K + "test_check_tokens_cli_reports_vanished"]},
    {"name": "vanished_transcript_raises_in_check_tokens", "file": _TOKENS, "anchor": _CHECK_CATCH,
     "replacement": _CHECK_CATCH + "            raise\n",
     "tests": [_K + "test_check_tokens_counts_transcript_vanished_after_listing"]},
    {"name": "vanished_transcript_raises_in_snapshot", "file": _SNAPSHOT, "anchor": _SNAPSHOT_CATCH,
     "replacement": _SNAPSHOT_CATCH + "            raise\n",
     "tests": [_K + "test_snapshot_skips_transcript_vanished_after_listing"]},

    # the benchmark's clock
    {"name": "bench_hook_judges_wall_clock", "file": _BENCH,
     "anchor": "    hook = p95([cpu for cpu, _ in hooks])",
     "replacement": "    hook = p95([wall for _, wall in hooks])",
     "tests": [_B + "test_bench_judges_hook_cpu_time_not_wall_clock"]},
    {"name": "bench_command_judges_wall_clock", "file": _BENCH,
     "anchor": "commands[name] = p95(excesses)",
     "replacement": "commands[name] = p95(walls)",
     "tests": [_B + "test_bench_judges_command_cpu_excess_not_wall_clock"]},
    {"name": "bench_times_recording_off_against_recording_off", "file": _BENCH,
     "anchor": ("    if not live.enabled():\n"
                "        raise ValueError(f\"recording is off in this environment ({OFF_ENV}=off): the "
                "recording-on side \"\n"
                "                         \"would run with recording off as well, and nothing of the recording "
                "would be timed\")\n"),
     "replacement": "",
     "tests": [_B + "test_bench_refuses_an_environment_with_recording_off"]},

    # the benchmark's target: a run is timed only when its command did its work
    {"name": "bench_times_a_command_that_names_no_session", "file": _BENCH,
     "anchor": "SEQUENCE = ((\"status\", \"--session\", BENCH_SESSION),",
     "replacement": "SEQUENCE = ((\"status\",),",
     "tests": [_B + "test_no_command_of_the_bench_acts_on_the_callers_session",
               _B + "test_every_command_of_the_sequence_names_the_bench_session"]},
    {"name": "bench_pair_ignores_the_node_a_run_left", "file": _BENCH,
     "anchor": "        if run[\"node\"] != expected:",
     "replacement": "        if False:",
     "tests": [_B + "test_a_recording_off_run_that_did_not_reach_the_node_is_not_timed",
               _B + "test_a_run_that_exited_zero_on_a_session_without_state_is_not_timed"]},
    {"name": "bench_pair_times_a_run_that_recorded_nothing", "file": _BENCH,
     "anchor": "    if len(recorded) != 1 or len(commands) != len(recorded):",
     "replacement": "    if False:",
     "tests": [_B + "test_a_pair_whose_recording_on_run_recorded_nothing_is_not_timed"]},

    # the sync: reads outside the write transaction, waiting marks, sync.end
    {"name": "materialize_reads_inside_write_transaction", "file": _SYNC,
     "anchor": "reads[session] = _read_outside(step is file_rows, session)",
     "replacement": "reads[session] = None",
     "tests": [_S + "test_materialize_reads_sessions_outside_write_transaction",
               _S + "test_writer_with_short_deadline_commits_while_materialize_files_large_session"]},
    {"name": "materialize_rereads_unchanged_waiting_session", "file": _SYNC,
     "anchor": _UNCHANGED, "replacement": "return False",
     "tests": [_S + "test_materialize_skips_waiting_session_unchanged_since_last_try"]},
    {"name": "materialize_skips_waiting_session_after_task_row", "file": _SYNC,
     "anchor": _UNCHANGED,
     "replacement": "return events <= stored[0] and spawns <= stored[1] and keyed <= stored[3]",
     "tests": [_S + "test_materialize_rereads_waiting_session_after_task_row_arrives"]},
    {"name": "waiting_mark_ignores_session_key_update", "file": _SYNC,
     "anchor": _UNCHANGED,
     "replacement": "return events <= stored[0] and spawns <= stored[1] and tasks <= stored[2]",
     "tests": [_S + "test_materialize_rereads_waiting_session_after_session_key_set_by_update"]},
    {"name": "waiting_mark_ignores_parent_spawn_event", "file": _SYNC,
     "anchor": _UNCHANGED,
     "replacement": "return events <= stored[0] and tasks <= stored[2] and keyed <= stored[3]",
     "tests": [_S + "test_materialize_rereads_waiting_session_after_parent_spawn_event_arrives"]},
    {"name": "sync_materialize_failure_not_recorded", "file": _SYNC,
     "anchor": "filed = _materialize_recording_failure([s for s in stems if s not in deferred])",
     "replacement": "filed = materialize([s for s in stems if s not in deferred])",
     "tests": [_S + "test_materialize_failure_in_sync_recorded_as_deferred"]},
    {"name": "sync_end_hold_carries_earlier_sync", "file": _SYNC,
     "anchor": "    store.reset_lock_hold()\n    store.replay(SYNC_SESSION)",
     "replacement": "    store.replay(SYNC_SESSION)",
     "tests": [_S + "test_sync_end_hold_is_this_syncs_not_an_earlier_syncs_in_the_same_process"]},
    {"name": "sync_end_hold_misses_materialize", "file": _STORE,
     "anchor": _HOLD_END,
     "replacement": "outcome[\"value\"] = work(conn)\n                conn.execute(\"COMMIT\")\n",
     "tests": [_S + "test_sync_end_records_max_lock_hold_including_materialize"]},

    # check-latency: the lock-contention window, the judged-session floor
    {"name": "lock_contention_window_unbounded", "file": _REPORT,
     "anchor": "lock_contention[0] <= first < lock_contention[1]:",
     "replacement": "lock_contention[0] <= first:",
     "tests": [_L + "test_lock_contention_window_names_late_session_in_window"]},
    {"name": "lock_contention_landing_unchecked", "file": _CLI,
     "anchor": _CONTENTION,
     "replacement": "tuple(sync.parse_time(_as_dict(f).get(\"landed_at\")) for f in contention)",
     "tests": [_L + "test_lock_contention_landing_bound_to_land_event"]},
    {"name": "min_judged_floor_ignored", "file": _REPORT,
     "anchor": "result[\"ok\"] = result[\"ok\"] and count >= floor",
     "replacement": "result[\"ok\"] = result[\"ok\"]",
     "tests": [_L + "test_min_judged_after_landing_fails_below_floor"]},
    {"name": "min_judged_below_one_accepted", "file": _CLI,
     "anchor": "args.min_judged is not None and args.min_judged < 1:",
     "replacement": "args.min_judged is not None and args.min_judged < 0:",
     "tests": [_L + "test_min_judged_below_one_refused"]},
    {"name": "deferred_after_landing_excused", "file": _REPORT,
     "anchor": "> DEFERRED_JUDGED_AFTER_S):",
     "replacement": "> DEFERRED_JUDGED_AFTER_S and False):",
     "tests": [_L + "test_deferred_after_until_landing_judged_late_past_ceiling"]},
]
