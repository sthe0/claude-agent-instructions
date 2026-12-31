"""Mutants of the per-Core-version report and its verification tools: the record readers and the
core-version view (lib/telemetry/report.py), check-events and check-latency (scripts/telemetry.py),
the live-versus-transcript comparison (scripts/telemetry-compare.py), the synthetic driver and the
benchmark, and the first-line key the importer and the token collector share.

Each mutant is `{name, file, anchor, replacement, tests}`: `anchor` occurs exactly once in
`file` (a path under the repo root), `replacement` keeps the module importable, `tests` are
the pytest node ids that must go red. The catalogue test checks the anchors and the ids.
"""
from __future__ import annotations

_IMPORTER = "scripts/lib/telemetry/importer.py"
_REPORT = "scripts/lib/telemetry/report.py"
_SYNC = "scripts/lib/telemetry/sync.py"
_TOKENS = "scripts/lib/telemetry/tokens.py"
_K = "scripts/tests/test_telemetry_tokens.py::"
_I = "scripts/tests/test_telemetry_importer.py::"
_R = "scripts/tests/test_core_version_report.py::"
_SHAPE = "scripts/tests/test_telemetry_live_shape.py::"
_COMPARE = "scripts/telemetry-compare.py"
_DRIVER = "scripts/telemetry-synthetic-task.py"
_BENCH = "scripts/telemetry-bench.py"
_C = "scripts/tests/test_telemetry_compare.py::"

_LAST_EVENT = 'sync.parse_time(conn.execute("SELECT MAX(time) FROM events WHERE session_id = ?", (session,)).fetchone()[0])'
_SYNC_COMMITS = ('[t for t in _times(conn, "SELECT time FROM events WHERE kind = ? AND json_extract(fields, \'$.session\') = ?", '
                 '(SYNC_COMMIT, session_id)) if t >= end]')

MUTANTS = [
    # the core-version view and its readers
    {"name": "flake_counts_two", "file": _REPORT,
     "anchor": "            flaky.add(group)",
     "replacement": "            flaky.add((group, len(flaky)))\n            seen_red.discard(group)",
     "tests": [_R + "test_red_then_green_on_same_digest_and_ref_is_one_flake"]},
    {"name": "report_reads_transcripts", "file": _REPORT,
     "anchor": '"spend_usd": _spend(conn, key),',
     "replacement": '"spend_usd": _spend(conn, key) + sum(transcript_cost.price_weighted_usd(transcript_cost.usage_rows(p)) '
                    'for r in config_root.projects_roots() for p in r.rglob("*.jsonl")),',
     "tests": [_R + "test_report_built_from_record_opens_no_transcript"]},
    {"name": "weight_class_not_normalized", "file": _REPORT,
     "anchor": "    count = len(group)", "replacement": "    count = all_tasks",
     "tests": [_R + "test_columns_per_head_normalized_by_weight_class"]},
    {"name": "synthetic_included_in_report", "file": _REPORT,
     "anchor": "if row[5] and not include_synthetic:", "replacement": "if False:",
     "tests": [_R + "test_synthetic_tasks_excluded_by_default"]},
    {"name": "other_dropped_when_zero", "file": _REPORT,
     "anchor": "return ({name: by_category.get(name, 0) for name in categories},",
     "replacement": 'return ({name: by_category.get(name, 0) for name in categories if name != "other" or by_category.get(name)},',
     "tests": [_R + "test_other_category_counted_per_head", _R + "test_zero_count_categories_are_written"]},
    {"name": "self_cost_check_always_passes", "file": _REPORT,
     "anchor": 'status = 1 if payload["self_cost_failures"] else status', "replacement": "status = status",
     "tests": [_R + "test_check_self_cost_fails_without_overhead_landing_minutes_or_attempts"]},
    {"name": "land_attempts_counted_once", "file": _REPORT,
     "anchor": '"land_attempts": sum(1 for _, s, _, _ in rows if s == "land:attempt"),',
     "replacement": '"land_attempts": int(any(s == "land:attempt" for _, s, _, _ in rows)),',
     "tests": [_R + "test_land_attempts_counted_from_landing_events"]},
    {"name": "unresolved_events_dropped", "file": _REPORT,
     "anchor": "target[source_key] = target.get(source_key, 0) + count", "replacement": "pass",
     "tests": [_R + "test_every_event_resolves_to_one_registry_entry_or_is_counted_unresolved"]},
    {"name": "landing_minutes_whole_task", "file": _REPORT,
     "anchor": 'landing_ms = sum(i["end"] - i["start"] for i in intervals if i["start"] is not None and i["end"] is not None)',
     "replacement": 'landing_ms = (max(i["end"] for i in intervals) - min(i["start"] for i in intervals)) if intervals else 0',
     "tests": [_R + "test_landing_minutes_sum_per_pr_intervals"]},
    {"name": "imported_unresolved_fails_check", "file": _REPORT,
     "anchor": 'if args.check and payload["failures"]:',
     "replacement": 'if args.check and (payload["failures"] or payload["imported_unresolved_source_keys"]):',
     "tests": [_R + "test_imported_unresolved_source_keys_counted_not_failed"]},
    {"name": "spend_priced_at_one_model", "file": _REPORT,
     "anchor": '"cache_read_input_tokens": r[3] or 0}, r[4])',
     "replacement": '"cache_read_input_tokens": r[3] or 0}, None)',
     "tests": [_R + "test_spend_usd_prices_each_row_by_its_model_on_a_mixed_model_fixture"]},
    {"name": "null_alignment_causes_dropped", "file": _REPORT,
     "anchor": "unaligned.append(row)", "replacement": "pass",
     "tests": [_R + "test_readers_return_the_declared_fields"]},
    # check-events
    {"name": "check_events_ignores_gates", "file": _REPORT,
     "anchor": "if row.get(\"gate\"):",
     "replacement": "if False:",
     "tests": [_R + "test_check_events_fails_on_a_missing_event_row"]},
    {"name": "unrecorded_window_ignored", "file": _REPORT,
     "anchor": "elif bounds and ms is not None and bounds[0] <= ms <= bounds[1]:", "replacement": "elif False:",
     "tests": [_R + "test_check_events_excuses_acts_in_the_declared_unrecorded_window"]},
    {"name": "partial_start_is_no_act", "file": _REPORT,
     "anchor": "return None if held else live.act_key(verb)",
     "replacement": "return None",
     "tests": [_SHAPE + "test_check_events_reads_a_partial_start_a_refusal_and_a_run_as_acts_of_their_commands"]},
    {"name": "attempt_held_by_a_result_past_the_next_attempt", "file": _REPORT,
     "anchor": "for later in history[index + 1:end])",
     "replacement": "for later in history[index + 1:])",
     "tests": [_SHAPE + "test_check_events_reads_a_partial_start_a_refusal_and_a_run_as_acts_of_their_commands"]},
    {"name": "refused_run_of_a_dispatch_counted_twice", "file": _REPORT,
     "anchor": "held = (event == \"dispatch_refused\" and before.get(\"event\") == \"dispatch\"",
     "replacement": "held = (False and before.get(\"event\") == \"dispatch\"",
     "tests": [_SHAPE + "test_check_events_reads_a_partial_start_a_refusal_and_a_run_as_acts_of_their_commands"]},
    {"name": "known_loss_left_unused_unnoticed", "file": _REPORT,
     "anchor": "if len(excused_by) != len(unused):",
     "replacement": "if False:",
     "tests": [_SHAPE + "test_known_loss_entry_left_unused_is_refused"]},
    {"name": "known_loss_excuses_the_first_act_in_time", "file": _REPORT,
     "anchor": "return {m: n for m, n in first_of_act.items() if first_of_entry[n][1] == m}",
     "replacement": "return first_of_act",
     "tests": [_SHAPE + "test_known_loss_excuses_the_act_nearest_to_its_ts",
               _SHAPE + "test_known_losses_two_acts_two_seconds_apart_take_the_entry_of_each"]},
    {"name": "known_loss_alike_near_excuses_one_act", "file": _REPORT,
     "anchor": "first_of_entry[n] = (distance, None)",
     "replacement": "first_of_entry[n] = (distance, m)",
     "tests": [_SHAPE + "test_known_loss_two_acts_alike_near_one_entry_excuse_neither"]},
    # check-latency
    {"name": "latency_from_last_event", "file": _REPORT,
     "anchor": "else (commit - first).total_seconds()",
     "replacement": f"else (commit - {_LAST_EVENT}).total_seconds()",
     "tests": [_R + "test_check_latency_measures_from_first_recorded_trigger_start_after_eligibility"]},
    {"name": "latency_from_eligibility", "file": _SYNC,
     "anchor": "first = next((t for t in starts if t >= end), None)",
     "replacement": "first = end",
     "tests": [_R + "test_check_latency_measures_from_first_recorded_trigger_start_after_eligibility"]},
    {"name": "latency_uses_last_commit", "file": _SYNC,
     "anchor": "(SYNC_COMMIT, session_id), skipped) if t >= end), None)",
     "replacement": f"(SYNC_COMMIT, session_id), skipped) if t >= end), None) and ({_SYNC_COMMITS} or [None])[-1]",
     "tests": [_R + "test_timely_first_commit_followed_by_commits_past_S_is_not_late"]},
    {"name": "latency_ttl_counts_sync_events", "file": _SYNC,
     "anchor": 'last = _times(conn, "SELECT event_id, time FROM events WHERE session_id = ?", (session_id,), skipped)',
     "replacement": 'last = _times(conn, "SELECT event_id, time FROM events WHERE session_id = ? '
                    'OR json_extract(fields, \'$.session\') = ?", (session_id, session_id), skipped)',
     "tests": [_R + "test_killed_session_E_unchanged_across_repeated_sweeps"]},
    {"name": "latency_appearance_requires_commit_after_T1", "file": _REPORT,
     "anchor": "seconds = 0.0 if first is None or commit < first else",
     "replacement": 'seconds = float("inf") if first is not None and commit < first else 0.0 if first is None else',
     "tests": [_R + "test_check_latency_ttl_boundary_race_commit_between_E_and_T1_is_not_late"]},
    {"name": "latency_waiting_never_fails", "file": _REPORT,
     "anchor": "elif first is None and commit is None:", "replacement": "elif commit is None:",
     "tests": [_R + "test_check_latency_fails_when_a_later_trigger_opportunity_passed"]},
    {"name": "latency_passes_empty_population", "file": _REPORT,
     "anchor": 'ok = not late and any(r["A"] for r in rows)', "replacement": "ok = not late",
     "tests": [_R + "test_check_latency_fails_on_an_empty_population"]},
    {"name": "latency_in_flight_counted_late", "file": _REPORT,
     "anchor": 'status = "in_flight"', "replacement": 'status = "late"',
     "tests": [_R + "test_check_latency_lists_an_in_flight_sync_younger_than_the_bound"]},
    {"name": "deferred_sync_counted_as_late", "file": _REPORT,
     "anchor": 'status = "sync_deferred"', "replacement": 'status = "late"',
     "tests": [_R + "test_check_latency_lists_deferred_sync_rows_as_named_loss_not_late"]},

    {"name": "tolerance_includes_se", "file": _COMPARE,
     "anchor": 'reconstruction_half_width(stat["lo"], stat["hi"]))',
     "replacement": 'reconstruction_half_width(stat["lo"], stat["hi"]) + stat["se"])',
     "tests": [_C + "test_tolerance_is_max_of_two_points_and_reconstruction_half_width"]},

    {"name": "bench_ignores_bound", "file": _BENCH,
     "anchor": "for name, ms in commands.items() if ms > command_bound_ms]",
     "replacement": "for name, ms in commands.items() if False]",
     "tests": [_C + "test_bench_fails_when_a_bound_is_exceeded"]},

    {"name": "trace_counts_hooks_as_command_path", "file": _DRIVER,
     "anchor": "return HOOK_PATH if any(",
     "replacement": "return COMMAND_PATH if any(",
     "tests": [_C + "test_trace_classifies_hook_and_command_path_processes"]},

    {"name": "compare_ignores_snapshot_sha", "file": _COMPARE,
     "anchor": "if actual != expected:",
     "replacement": "if False:",
     "tests": [_C + "test_compare_refuses_a_snapshot_with_another_sha256"]},

    {"name": "historical_transcript_side_reads_frozen_aggregate", "file": _COMPARE,
     "anchor": ("    calls = snapshot_calls(snapshot, stems & {s for by in windows_of.values() for s in by})\n"
                "    paths = Paths(conn, lambda s: calls.get(s, ([], 0)))"),
     "replacement": ("    calls = {s: file_calls(p) for s, p in local_transcripts().items()}\n"
                     "    paths = Paths(conn, lambda s: calls.get(s, ([], 0)))"),
     "tests": [_C + "test_historical_transcript_side_computed_over_the_record_side_task_set"]},

    {"name": "historical_snapshot_holds_parsed_lines", "file": _COMPARE,
     "anchor": ("            collector = collectors.setdefault(stem, _CallCollector())\n"
                "            for obj in _parsed(tar.extractfile(member)):\n"
                "                collector.feed(obj)\n"
                "    return {stem: collector.finish() for stem, collector in collectors.items()}"),
     "replacement": ("            collectors.setdefault(stem, []).extend(_parsed(tar.extractfile(member)))\n"
                     "    return {stem: (transcript_calls(lines), sum(o is _UNREADABLE for o in lines)) "
                     "for stem, lines in collectors.items()}"),
     "tests": [_C + "test_historical_snapshot_reading_peak_memory_is_bounded_by_calls_not_lines"]},

    {"name": "historical_snapshot_holds_one_member_parsed", "file": _COMPARE,
     "anchor": "            for obj in _parsed(tar.extractfile(member)):",
     "replacement": "            for obj in list(_parsed(tar.extractfile(member))):",
     "tests": [_C + "test_historical_snapshot_reading_peak_memory_is_bounded_by_calls_not_lines"]},

    {"name": "historical_missing_task_kept_on_record_side", "file": _COMPARE,
     "anchor": "if any(s not in stems for s in required):",
     "replacement": "if False:",
     "tests": [_C + "test_historical_task_missing_from_the_snapshot_left_out_of_both_sides"]},

    {"name": "historical_passes_on_empty_join", "file": _COMPARE,
     "anchor": 'return EXIT_PREMISE, {**payload, "ok": False, "error": f"{count} {what}, fewer than {min_tasks}"}',
     "replacement": 'return EXIT_OK, {**payload, "ok": True, "error": f"{count} {what}, fewer than {min_tasks}"}',
     "tests": [_C + "test_historical_side_fails_when_no_task_joins_the_snapshot",
               _C + "test_an_epoch_left_without_common_time_is_counted_before_the_tasks_are"]},
    {"name": "too_few_task_sample_without_error", "file": _COMPARE,
     "anchor": '"ok": False, "error": f"{count} {what}, fewer than {min_tasks}"',
     "replacement": '"error": f"{count} {what}, fewer than {min_tasks}"',
     "tests": [_C + "test_historical_side_fails_when_no_task_joins_the_snapshot"]},

    {"name": "historical_transcript_side_counts_whole_session", "file": _COMPARE,
     "anchor": "_add(total, masked_phase_ms(spans, *view[name]))",
     "replacement": '_add(total, masked_phase_ms([(window[0], 2**62)] if name != "record" else spans, *view[name]))',
     "tests": [_C + "test_historical_transcript_side_splits_a_session_at_task_boundaries"]},

    # the common time mask
    {"name": "mask_keeps_epoch_overlap", "file": _COMPARE,
     "anchor": "kept = _outside([(lo, hi)], others)",
     "replacement": "kept = [(lo, hi)] if lo < hi else []",
     "tests": [_C + "test_time_another_epoch_of_the_session_covers_is_dropped_once_on_every_path",
               _C + "test_historical_side_drops_the_same_time_from_the_same_windows"]},
    {"name": "mask_keeps_time_one_path_lacks", "file": _COMPARE,
     "anchor": "kept = _outside(kept, spans)",
     "replacement": "kept = kept",
     "tests": [_C + "test_time_before_one_path_s_first_point_is_dropped_from_all_three",
               _C + "test_a_point_without_a_time_makes_the_time_around_it_unknown_on_every_path"]},
    {"name": "landing_overlap_counted_twice", "file": _COMPARE,
     "anchor": "inside = sum(b2 - a2 for a2, b2 in _union(",
     "replacement": "inside = sum(b2 - a2 for a2, b2 in (",
     "tests": [_C + "test_landing_time_is_the_union_of_its_intervals_and_only_in_the_time_that_remains"]},
    {"name": "live_zero_time_epoch_counted_as_task", "file": _COMPARE,
     "anchor": 'elif not _has_common_time(key, windows, by_session, paths):\n            reason = "live_tasks_without_common_time"',
     "replacement": 'elif False:\n            reason = "live_tasks_without_common_time"',
     "tests": [_C + "test_an_epoch_left_without_common_time_is_counted_before_the_tasks_are",
               _C + "test_touching_and_concurrent_windows_keep_their_time_and_a_covered_epoch_keeps_none"]},
    {"name": "historical_zero_time_epoch_counted_as_task", "file": _COMPARE,
     "anchor": 'elif not _has_common_time(key, windows, by_session, paths):\n            counts["historical_tasks_without_common_time"] += 1',
     "replacement": 'elif False:\n            counts["historical_tasks_without_common_time"] += 1',
     "tests": [_C + "test_an_epoch_left_without_common_time_is_counted_before_the_tasks_are"]},

    # the shares: time weighs, exact ratios, missing evidence apart
    {"name": "share_weighs_tasks_equally", "file": _COMPARE,
     "anchor": "a, b, archive = at_use.get(phase, _NO_SHARE), at_result.get(phase, _NO_SHARE), _ratio(rec.get(phase, _NO_SHARE))",
     "replacement": ("a, b, archive = at_use.get(phase, _NO_SHARE), at_result.get(phase, _NO_SHARE), "
                     "sum((Fraction(p.get(phase, 0), sum(p.values())) for p in record if sum(p.values())), Fraction(0)) "
                     "/ max(len([p for p in record if sum(p.values())]), 1)"),
     "tests": [_C + "test_shares_are_weighed_by_time_and_come_with_the_exact_ms_they_are_made_of"]},
    {"name": "tolerance_excludes_its_edge", "file": _COMPARE,
     "anchor": "passed = stat[\"difference\"] <= stat[\"tolerance\"]",
     "replacement": "passed = stat[\"difference\"] < stat[\"tolerance\"]",
     "tests": [_C + "test_a_difference_past_the_tolerance_fails_and_one_exactly_on_it_passes"]},
    {"name": "missing_time_read_as_difference", "file": _COMPARE,
     "anchor": 'if "error" in result:\n        return EXIT_PREMISE',
     "replacement": 'if "error" in result:\n        return EXIT_DIFFER',
     "tests": [_C + "test_no_classified_time_is_missing_evidence_not_a_difference"]},
    {"name": "no_classified_time_loses_its_reason", "file": _COMPARE,
     "anchor": 'return {"ok": False, "error": NO_TIME, "phases": {}}',
     "replacement": 'return {"ok": False, "phases": {}}',
     "tests": [_C + "test_no_classified_time_is_missing_evidence_not_a_difference"]},

    # unreadable evidence leaves a task out under its own count, or is missing evidence
    {"name": "unreadable_line_ignored", "file": _COMPARE,
     "anchor": "if obj is _UNREADABLE:\n            self.unreadable += 1\n            return",
     "replacement": "if obj is _UNREADABLE:\n            return",
     "tests": [_C + "test_a_transcript_line_no_reader_parses_leaves_its_task_out_under_its_own_count",
               _C + "test_historical_task_whose_snapshot_member_holds_an_unreadable_line_is_left_out"]},
    {"name": "call_without_result_gets_its_call_time", "file": _COMPARE,
     "anchor": 'call = [obj.get("timestamp"), None, importer._bash_fields(',
     "replacement": 'call = [obj.get("timestamp"), obj.get("timestamp"), importer._bash_fields(',
     "tests": [_C + "test_a_call_that_never_got_its_result_leaves_its_time_unknown_at_result_time"]},
    {"name": "transcript_drops_a_verb_no_table_names", "file": _COMPARE,
     "anchor": 'if f.get("program") == "agentctl-cli.py" and f.get("verb")]',
     "replacement": 'if f.get("program") == "agentctl-cli.py" and f.get("verb") in phases.VERB_NODE]',
     "tests": [_C + "test_a_timed_node_no_table_names_counts_as_other_on_the_record_and_the_transcript"]},

    {"name": "historical_partially_recorded_task_kept", "file": _COMPARE,
     "anchor": "elif _partially_recorded(conn, windows):",
     "replacement": "elif False:",
     "tests": [_C + "test_historical_task_with_partially_recorded_session_left_out_of_both_sides"]},

    {"name": "historical_unimported_transcript_task_kept", "file": _COMPARE,
     "anchor": "elif any(not _has_rows(conn, s, RECORDED) for s in required):",
     "replacement": "elif False:",
     "tests": [_C + "test_historical_task_with_unimported_transcript_left_out_of_both_sides"]},

    {"name": "historical_judge_contour_requires_transcript", "file": _COMPARE,
     "anchor": "required = [s for s in contours if roles.get(s) != JUDGE_ROLE]",
     "replacement": "required = list(contours)",
     "tests": [_C + "test_historical_task_with_transcriptless_judge_contour_stays_in_both_sides"]},

    {"name": "live_partially_recorded_task_kept", "file": _COMPARE,
     "anchor": "elif _partially_recorded(conn, sessions):",
     "replacement": "elif False:",
     "tests": [_C + "test_live_side_excludes_partially_recorded_and_open_tasks"]},

    {"name": "live_imported_task_kept", "file": _COMPARE,
     "anchor": "if not windows:",
     "replacement": "if False:",
     "tests": [_C + "test_live_side_excludes_imported_only_tasks"]},

    {"name": "live_mixed_provenance_task_kept", "file": _COMPARE,
     "anchor": "elif any(_transcript_derived(conn, s) for s in sessions):",
     "replacement": "elif False:",
     "tests": [_C + "test_live_side_excludes_tasks_with_an_imported_session"]},

    {"name": "live_task_without_transcript_kept", "file": _COMPARE,
     "anchor": "elif any(s not in transcripts for s in needs):",
     "replacement": "elif False:",
     "tests": [_C + "test_live_task_without_transcript_left_out_of_both_sides"]},

    {"name": "judge_contour_requires_transcript", "file": _COMPARE,
     "anchor": "needs = [s for s in sessions if roles.get(s) != JUDGE_ROLE]",
     "replacement": "needs = list(sessions)",
     "tests": [_C + "test_task_with_transcriptless_judge_contour_stays_in_the_live_set"]},

    {"name": "synthesize_ignores_min_tasks", "file": _COMPARE,
     "anchor": "wanted = min(max(min_tasks - len(chosen), 0), max_synthetic)",
     "replacement": "wanted = max_synthetic",
     "tests": [_C + "test_synthesize_tops_up_to_min_tasks"]},

    {"name": "driver_omits_synthetic_env", "file": _DRIVER,
     "anchor": 'env[live.SYNTHETIC_ENV] = "1"',
     "replacement": "env.pop(live.SYNTHETIC_ENV, None)",
     "tests": [_C + "test_driver_run_task_reads_synthetic_true"]},
    # the child walks the engine sequence, not just classify and status
    {"name": "driver_runs_status_only", "file": _DRIVER,
     "anchor": 'code = run_task(task_prompt(Path(scratch) / "state", plan), child_env(), trace_log)',
     "replacement": ("code = run_task(\"Run `python3 ~/claude-agent-instructions/scripts/agentctl-cli.py classify "
                     "--title synthetic` and then `agentctl-cli.py status`, and stop.\", child_env(), trace_log)"),
     "tests": [_C + "test_driver_prompt_walks_the_engine_against_an_isolated_state_root"]},

    {"name": "oversized_first_line_skipped", "file": _IMPORTER,
     "anchor": 'return raw if raw.endswith(b"\\n") or len(raw) == FIRST_LINE_MAX else None',
     "replacement": 'return raw if raw.endswith(b"\\n") else None',
     "tests": [_K + "test_oversized_first_line_transcript_is_collected",
               _I + "test_transcript_with_oversized_first_line_gets_transcript_events"]},

    # the importer and the collector open the record under their batch deadline, not the command path's
    {"name": "import_opens_under_command_path_deadline", "file": _IMPORTER,
     "anchor": "boot = store.open_record(BATCH_DEADLINE_S)",
     "replacement": "boot = store.open_record()",
     "tests": [_I + "test_import_completes_when_creating_the_record_outlasts_the_command_path_deadline"]},
    {"name": "collect_opens_under_command_path_deadline", "file": _TOKENS,
     "anchor": "boot = store.open_record(deadline_s)",
     "replacement": "boot = store.open_record()",
     "tests": [_K + "test_collect_on_a_fresh_record_survives_a_bootstrap_past_the_command_path_deadline"]},
    {"name": "root_acts_outside_their_bindings_not_counted", "file": _REPORT,
     "anchor": "            for reason in sync.unbound_session_acts(conn, session).values():\n                acts[reason] += 1",
     "replacement": "            for reason in sync.unbound_session_acts(conn, session).values():\n                pass",
     "tests": [_R + "test_unattributed_acts_count_the_acts_a_root_recorded_outside_its_bindings"]},
    {"name": "roots_without_a_task_left_out_of_the_unattributed_count", "file": _REPORT,
     "anchor": "        if epochs is None or epoch is None or epoch in epochs:",
     "replacement": "        if epochs is None or epoch in epochs:",
     "tests": [_R + "test_acts_of_a_root_that_attached_to_no_task_are_counted_in_every_reading"]},
]
