#!/usr/bin/env python3
"""Mutation catalogue for the reaper framework: proves its tests discriminate.

Difficulty removed: a safety test that no wrong implementation can turn red is decoration.
Each catalogue entry is one wrong version of a production line, applied by an exact textual
substitution to a scratch copy of scripts/, plus the test ids that must fail on it.

  python3 scripts/tests/reaper_mutation_control.py --mutant NAME   apply one mutant, run its tests
  python3 scripts/tests/reaper_mutation_control.py --control        run every listed test, unmutated
  python3 scripts/tests/reaper_mutation_control.py --list

Exit codes of --mutant:
  1  killed: the anchor matched exactly once and every listed id was collected once and
     FAILED in its call phase
  0  survived: every listed id was collected once, none errored or skipped, but at least one passed
  3  the anchor did not match exactly once (the production line moved)
  4  collection / import error in the child pytest
  5  a listed id was collected zero or several times, errored, or was skipped
  6  unhandled exception in this script
  2  usage (argparse); with a glob, no mutant matches the pattern
NAME may also be a glob (fnmatch) over the catalogue. An exact catalogue name keeps the
single-mutant codes above; a glob runs every matching mutant, each on its own scratch copy,
and exits 0 only when all of them are killed — any survivor or failure returns its code
(survived counts as 1, so a survivor never reads as success).
Exit codes of --control: 0 all listed ids green on the unmutated copy, 7 otherwise.

The child pytest runs only the listed ids, serially, with REAPER_MUTATION_CHILD=1 so the
in-suite catalogue test does not recurse.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
RUNNER = "reaper/runner.py"
GIT_WORKTREES = "reaper/builtin/git_worktrees.py"
CONTRACT = "reaper/contract.py"
SCOPE_REGISTRY = "session_scope/registry.py"
T_RUNNER = "tests/test_reaper_runner.py"
T_GIT = "tests/test_reaper_git_worktrees.py"
AGENTCTL_STATE = "reaper/builtin/agentctl_state.py"
T_STATE = "tests/test_reaper_agentctl_state.py"
PYTEST_BASETEMP = "reaper/builtin/pytest_basetemp.py"
T_BASETEMP = "tests/test_reaper_pytest_basetemp.py"
T_PRESSURE = "tests/test_reaper_pressure.py"
HOOK_BACKUP = "hook-branch-backup.py"
T_HOOK = "tests/test_hook_branch_backup.py"
LIVENESS = "reaper/liveness.py"
TEMP_RESIDUE = "reaper/builtin/temp_residue.py"
T_LIVENESS = "tests/test_reaper_liveness.py"
T_RESIDUE = "tests/test_reaper_temp_residue.py"
T_HOLDERS = "tests/test_reaper_holders.py"
CORE_STATE = "reaper/builtin/core_session_state.py"
T_CORE_STATE = "tests/test_reaper_core_session_state.py"
OPENCODE_PROBE_ROOTS = "reaper/builtin/opencode_probe_roots.py"
T_OPR = "tests/test_reaper_opencode_probe_roots.py"
CLI_SESSION = "agentctl/cli_session.py"
T_REOPEN = "tests/test_agentctl_reopen_evidence.py"
BROKEN_MEMORY_LINKS = "reaper/builtin/broken_memory_links.py"
T_BML = "tests/test_reaper_broken_memory_links.py"
SCRATCH_RESIDUE = "reaper/builtin/scratch_residue.py"
T_SR = "tests/test_reaper_scratch_residue.py"
WATCH = "reaper/watch.py"
T_WATCH = "tests/test_reaper_watch.py"
SHARP_FALL_IDS = tuple(
    f"test_a_sharp_fall_is_reported_within_two_minutes_of_the_halving[{day}]"
    for day in ("29-october", "6-november", "18-december", "4-november", "11-november"))

TIMER_SCRIPT = "install-reaper-timer.sh"
OPT_IN = "reaper/opt_in.py"
GUARD = "test_no_trigger_command_line_carries_an_explicit_invocation_control"
GATE_MATRIX = "test_a_gated_reaper_is_due_only_in_a_fresh_interactive_top_level_start"
PLANTED_HOLDERS = "test_each_holder_kind_in_a_planted_proc_root_is_found_under_its_own_kind"

KILLED, SURVIVED, ANCHOR_MISS, COLLECT_ERROR, BAD_ID, CRASH = 1, 0, 3, 4, 5, 6
CONTROL_RED = 7


@dataclass(frozen=True)
class Mutant:
    relpath: str
    anchor: str
    replacement: str
    ids: "tuple[str, ...]"


def _ids(module: str, *names: str) -> "tuple[str, ...]":
    return tuple(f"{module}::{name}" for name in names)


CATALOGUE: "dict[str, Mutant]" = {
    "keep-wins": Mutant(
        RUNNER, "if v.action == KEEP\n", 'if v.action == "never"\n',
        _ids(
            T_RUNNER,
            "test_keep_wins_over_a_remove_on_the_same_path",
            "test_keep_from_a_reaper_that_is_not_due_still_vetoes",
            "test_dry_run_prints_an_overridden_remove_as_keep_naming_the_vetoer",
        ),
    ),
    "error-isolation": Mutant(
        RUNNER,
        "        except Exception as exc:\n            failed_removals.add(reaper.name)",
        "        except KeyboardInterrupt as exc:\n            failed_removals.add(reaper.name)",
        _ids(
            T_RUNNER,
            "test_remove_exception_keeps_the_path_and_leaves_only_that_stamp_behind",
            "test_remove_returning_false_is_a_failure",
        ),
    ),
    "error-isolation-scan": Mutant(
        RUNNER,
        "        except Exception as exc:\n            scanned[reaper.name] = []",
        "        except KeyboardInterrupt as exc:\n            scanned[reaper.name] = []",
        _ids(
            T_RUNNER,
            "test_scan_exception_cancels_every_removal_and_advances_no_stamp",
            "test_session_start_mode_exits_zero_whatever_a_reaper_does",
            "test_invalid_verdict_action_counts_as_a_failed_scan",
        ),
    ),
    "removal-log-before-remove": Mutant(
        RUNNER,
        '            _append_removal_log(log_path, now, reaper, verdict, provenance)\n'
        '            logged = True\n'
        '            if reaper.module.remove(verdict.path, ctx) is False:\n'
        '                raise RuntimeError("remove() returned False")\n',
        '            if reaper.module.remove(verdict.path, ctx) is False:\n'
        '                raise RuntimeError("remove() returned False")\n'
        '            _append_removal_log(log_path, now, reaper, verdict, provenance)\n'
        '            logged = True\n',
        _ids(T_RUNNER, "test_removal_is_logged_before_remove_runs"),
    ),
    "removal-outcome-logged": Mutant(
        RUNNER,
        "        _append_outcome_log(log_path, now, reaper, verdict, provenance, OUTCOME_REMOVED, verdict.reason, err)\n",
        "",
        _ids(T_RUNNER, "test_each_attempt_is_followed_by_its_outcome_row"),
    ),
    "removal-refused-not-an-error": Mutant(
        RUNNER,
        "        except RemovalRefused as exc:\n",
        "        except KeyboardInterrupt as exc:\n",
        _ids(T_RUNNER, "test_a_refused_removal_is_kept_with_its_reason_and_is_not_an_error"),
    ),
    "realpath": Mutant(
        RUNNER, "joined.setdefault(os.path.realpath(verdict.path), [])", "joined.setdefault(verdict.path, [])",
        _ids(T_RUNNER, "test_verdicts_are_joined_by_realpath"),
    ),
    "realpath-temp-root": Mutant(
        GIT_WORKTREES, "root = os.path.realpath(root)", "root = root",
        _ids(T_GIT, "test_symlinked_temp_root_matches_the_resolved_worktree_path"),
    ),
    "realpath-owner": Mutant(
        CONTRACT, "_at_or_inside(wanted, resolve(held))", "_at_or_inside(wanted, held)",
        _ids(T_GIT, "test_owner_record_spelled_through_a_symlink_still_owns_the_worktree"),
    ),
    "landed-check": Mutant(
        GIT_WORKTREES, 'line.startswith("+")', 'line.startswith("+") and False',
        _ids(
            T_GIT,
            "test_unlanded_branch_worktree_is_kept_with_the_commit_count",
            "test_summary_names_a_stale_unlanded_worktree_older_than_a_week",
        ),
    ),
    "landed-check-patch-equivalence": Mutant(
        GIT_WORKTREES, 'line.startswith("+")', 'line.startswith(("+", "-"))',
        _ids(T_GIT, "test_rebase_landed_branch_worktree_is_removed"),
    ),
    "worktree-remove-force": Mutant(
        GIT_WORKTREES,
        '# Unforced on purpose: git itself refuses a worktree that turned dirty since the scan.\n'
        '    _git_checked(repo, "worktree", "remove", entry.path)',
        '# Unforced on purpose: git itself refuses a worktree that turned dirty since the scan.\n'
        '    _git_checked(repo, "worktree", "remove", "--force", entry.path)',
        _ids(
            T_GIT,
            "test_remove_refuses_a_worktree_that_turned_dirty_after_the_scan",
            "test_detached_worktree_that_turned_dirty_after_the_scan_survives_the_pass",
        ),
    ),
    "detached-trunk-ancestor": Mutant(
        GIT_WORKTREES, "if verdict == REMOVE and not head_in_trunk(wt.path):", "if False:",
        _ids(T_GIT, "test_detached_worktree_with_a_commit_not_in_trunk_is_kept"),
    ),
    "scope-registry-fail-open": Mutant(
        RUNNER, "if ctx.scope_registry_error:", "if False:",
        _ids(
            T_RUNNER,
            "test_unreadable_scope_registry_cancels_every_removal_and_advances_no_stamp",
            "test_unreadable_scope_registry_shows_as_keep_in_a_dry_run",
        ),
    ),
    "scope-registry-lenient-load": Mutant(
        RUNNER, "strict=True)", "strict=False)",
        _ids(T_RUNNER, "test_main_removes_nothing_when_one_scope_record_is_corrupt"),
    ),
    "scope-registry-strict-ignored": Mutant(
        SCOPE_REGISTRY, "            if strict:\n                raise\n", "",
        _ids(
            T_RUNNER,
            "test_main_removes_nothing_when_one_scope_record_is_corrupt",
            "test_load_all_skips_a_corrupt_record_by_default_and_raises_when_strict",
        ),
    ),
    "skipped-module-ignored": Mutant(
        RUNNER, "if skipped_modules:", "if False:",
        _ids(
            T_RUNNER,
            "test_a_module_skipped_at_discovery_cancels_every_removal_but_still_prints",
            "test_main_removes_nothing_when_discovery_skipped_a_module",
        ),
    ),
    "keep-containment": Mutant(
        RUNNER,
        "return os.path.commonpath([real_a, real_b]) in (real_a, real_b)",
        "return real_a == real_b",
        _ids(
            T_RUNNER,
            "test_keep_on_a_directory_vetoes_a_remove_of_a_path_inside_it",
            "test_keep_on_a_path_vetoes_a_remove_of_a_directory_containing_it",
        ),
    ),
    "state-node-filter": Mutant(
        AGENTCTL_STATE, "if node != RESIDUE_NODE:", "if node is None:",
        _ids(
            T_STATE,
            "test_scan_proposes_only_the_old_unowned_classified_plain_file",
            "test_pass_removes_exactly_the_residue_file_and_logs_it",
            "test_dry_run_removes_nothing_and_prints_the_removal",
        ),
    ),
    "state-age-floor": Mutant(
        AGENTCTL_STATE, "if age_days < MIN_AGE_DAYS:", "if age_days < 0:",
        _ids(
            T_STATE,
            "test_scan_proposes_only_the_old_unowned_classified_plain_file",
            "test_fresh_classified_file_is_kept_below_the_age_floor",
            "test_pass_removes_exactly_the_residue_file_and_logs_it",
        ),
    ),
    "state-suffix-filter": Mutant(
        AGENTCTL_STATE, 're.compile(r"[0-9A-Za-z_-]+\\.json")', 're.compile(r".+\\.json")',
        _ids(
            T_STATE,
            "test_scan_never_looks_at_a_name_outside_the_plain_session_pattern",
            "test_pass_removes_exactly_the_residue_file_and_logs_it",
            "test_remove_refuses_a_name_outside_the_plain_session_pattern",
        ),
    ),
    "state-name-fullmatch": Mutant(
        AGENTCTL_STATE, "if STATE_FILE_NAME.fullmatch(name)]", "if re.match(r\"[0-9A-Za-z_-]+\\.json$\", name)]",
        _ids(T_STATE, "test_a_name_with_a_trailing_newline_is_not_a_state_file"),
    ),
    "state-symlink": Mutant(
        AGENTCTL_STATE, "if path.is_symlink():", "if False:",
        _ids(T_STATE, "test_a_symlinked_state_name_is_kept_in_scan_and_in_remove"),
    ),
    "state-session-owner": Mutant(
        AGENTCTL_STATE, "if ctx.owned_session(", "if False and ctx.owned_session(",
        _ids(
            T_STATE,
            "test_scan_proposes_only_the_old_unowned_classified_plain_file",
            "test_pass_removes_exactly_the_residue_file_and_logs_it",
        ),
    ),
    "session-owner-liveness": Mutant(
        CONTRACT,
        "registry._safe(rec.session_id) == wanted and _record_alive(rec, now_ts, ttl_s)",
        "registry._safe(rec.session_id) == wanted",
        _ids(T_STATE, "test_session_owned_by_live_pid_or_fresh_heartbeat_and_by_sanitized_id",
             "test_session_ownership_ends_when_the_heartbeat_passes_the_ttl"),
    ),
    "backup-push-duty": Mutant(
        GIT_WORKTREES, "return backup_push(worktrees[0].path, ctx)", "return []",
        _ids(T_GIT, "test_unpushed_branch_is_pushed", "test_new_branch_gets_a_remote_ref"),
    ),
    "backup-never-force": Mutant(
        GIT_WORKTREES,
        'refspec = f"refs/heads/{branch}:refs/heads/{branch}"',
        'refspec = f"+refs/heads/{branch}:refs/heads/{branch}"',
        _ids(
            T_GIT,
            "test_remote_that_moved_on_is_rejected_not_overwritten",
            "test_push_argv_is_the_plain_refspec_form",
        ),
    ),
    "backup-trunk-excluded": Mutant(
        GIT_WORKTREES,
        'return name in ("main", "master") or name.startswith(("release-", "release/"))',
        "return False",
        _ids(T_GIT, "test_trunk_named_branches_are_never_pushed"),
    ),
    "backup-skip-backed-up": Mutant(
        GIT_WORKTREES, "if _is_ancestor(repo, sha, remote):\n        return None", "if False:\n        return None",
        _ids(T_GIT, "test_backed_up_branch_is_not_pushed_again"),
    ),
    "backup-dry-run": Mutant(
        GIT_WORKTREES, 'if ctx.dry_run:\n        return "would-push", ""', 'if False:\n        return "would-push", ""',
        _ids(T_GIT, "test_dry_run_pushes_nothing_logs_nothing_and_reports_the_partition"),
    ),
    "backup-fail-open": Mutant(
        GIT_WORKTREES,
        'except Exception as exc:\n            outcome, detail = "error", f"{type(exc).__name__}: {exc}"',
        'except KeyboardInterrupt as exc:\n            outcome, detail = "error", f"{type(exc).__name__}: {exc}"',
        _ids(T_GIT, "test_one_branch_failing_does_not_stop_the_others"),
    ),
    "gwu-opt-in-removed": Mutant(
        GIT_WORKTREES,
        "if ahead and unlanded_enabled():",
        "if ahead:",
        _ids(T_GIT, "test_opt_in_absent_unlanded_worktree_is_kept_and_remove_refuses"),
    ),
    "gwu-branch-deleted": Mutant(
        GIT_WORKTREES,
        "verdict = _judge_unlanded(entry, ctx, repo, ahead, True)\n"
        "    if verdict.action != REMOVE:\n"
        "        raise RemovalRefused(verdict.reason)\n"
        "    _git_checked(repo, \"worktree\", \"remove\", entry.path)",
        "verdict = _judge_unlanded(entry, ctx, repo, ahead, True)\n"
        "    if verdict.action != REMOVE:\n"
        "        raise RemovalRefused(verdict.reason)\n"
        "    _git_checked(repo, \"worktree\", \"remove\", entry.path)\n"
        "    _git_checked(repo, \"branch\", \"-D\", branch)",
        _ids(T_GIT, "test_opt_in_on_all_conditions_met_unlanded_worktree_is_removed_with_branch_intact"),
    ),
    "gwu-mount-removed": Mutant(
        GIT_WORKTREES,
        "if facts.mount_inside is not None:",
        "if False:",
        _ids(T_GIT, "test_mount_inside_keeps_and_is_never_sized"),
    ),
    "gwu-ignored-allowed": Mutant(
        GIT_WORKTREES,
        "if inventory.ignored and not (override is not None and override.allow_ignored):",
        "if False:",
        _ids(T_GIT, "test_non_cache_ignored_file_keeps_and_allow_ignored_removes"),
    ),
    "gwu-untracked-clean": Mutant(
        GIT_WORKTREES,
        "if inventory.uncommitted or inventory.untracked:\n"
        "        return Verdict(",
        "if inventory.uncommitted:\n"
        "        return Verdict(",
        _ids(T_GIT, "test_untracked_only_unlanded_worktree_is_kept"),
    ),
    "gwu-idle-git-pointer": Mutant(
        GIT_WORKTREES,
        "if entry.name == \".git\" and current == root:",
        "if False:",
        _ids(T_GIT, "test_idle_clock_ignores_the_git_pointer"),
    ),
    "gwu-publish-no-read-back": Mutant(
        GIT_WORKTREES,
        "if read_back != head:",
        "if False:",
        _ids(T_GIT, "test_publication_without_read_back_is_refused"),
    ),
    "gwu-seam-unset-ignored": Mutant(
        GIT_WORKTREES,
        "seam = secrets_check_command()\n"
        "    if seam is None:\n"
        "        raise RemovalRefused(\"secrets check not configured for this machine\")",
        "seam = secrets_check_command() or \"true\"",
        _ids(T_GIT, "test_publication_seam_unset_is_refused"),
    ),
    "gwu-secrets-gate-ignored": Mutant(
        GIT_WORKTREES,
        "code, detail = _run_gate(shlex.split(seam), patch, entry.path, CHECK_TIMEOUT_S)\n"
        "    if code != 0:\n"
        "        raise RemovalRefused(f\"secrets gate failed ({code}): {detail or 'no output'}\")",
        "code, detail = _run_gate(shlex.split(seam), patch, entry.path, CHECK_TIMEOUT_S)\n"
        "    if False:\n"
        "        raise RemovalRefused(f\"secrets gate failed ({code}): {detail or 'no output'}\")",
        _ids(T_GIT, "test_publication_with_a_failing_seams_gate_is_refused"),
    ),
    "gwu-org-gate-ignored": Mutant(
        GIT_WORKTREES,
        "code, detail = _run_gate([sys.executable or \"python3\", checker, \"-\"],\n"
        "                             patch, entry.path, CHECK_TIMEOUT_S)\n"
        "    if code != 0:\n"
        "        raise RemovalRefused(\"org-neutral gate failed\" if code == 1 else f\"checker error: {detail}\")",
        "code, detail = _run_gate([sys.executable or \"python3\", checker, \"-\"],\n"
        "                             patch, entry.path, CHECK_TIMEOUT_S)\n"
        "    if False:\n"
        "        raise RemovalRefused(\"org-neutral gate failed\" if code == 1 else f\"checker error: {detail}\")",
        _ids(T_GIT, "test_publication_with_a_failing_org_gate_is_refused"),
    ),
    "basetemp-live-lock": Mutant(
        PYTEST_BASETEMP, "if pid_alive(pid):", "if False:",
        _ids(T_BASETEMP, "test_dir_with_a_live_lock_pid_is_kept",
             "test_remove_keeps_a_dir_whose_lock_became_live_after_the_scan"),
    ),
    "basetemp-age-floor": Mutant(
        PYTEST_BASETEMP, "if age_hours < SHORT_FLOOR_HOURS:", "if age_hours < 0:",
        _ids(T_BASETEMP, "test_dir_with_a_dead_pid_lock_younger_than_the_floor_is_kept",
             "test_a_fresh_lock_keeps_an_old_directory",
             "test_old_lockless_dir_is_removed_and_fresh_lockless_dir_is_kept"),
    ),
    "basetemp-name-filter": Mutant(
        PYTEST_BASETEMP, 'NUMBERED_DIR = re.compile(r"pytest-[0-9]+")', 'NUMBERED_DIR = re.compile(r"pytest-.*")',
        _ids(T_BASETEMP, "test_names_other_than_numbered_pytest_dirs_get_no_verdict",
             "test_remove_refuses_a_path_that_is_not_a_direct_child_of_the_root"),
    ),
    "basetemp-cwd-holder": Mutant(
        PYTEST_BASETEMP, "if any(_inside(real, held) for held in holders):", "if False:",
        _ids(T_BASETEMP, "test_a_process_with_its_cwd_inside_the_dir_keeps_it",
             "test_remove_keeps_a_dir_a_process_entered_after_the_scan"),
    ),
    "basetemp-holders-unavailable": Mutant(
        PYTEST_BASETEMP, 'return _keep(path, "cwd scan unavailable")', "pass",
        _ids(T_BASETEMP, "test_an_unavailable_cwd_scan_keeps_every_dir"),
    ),
    "basetemp-symlink": Mutant(
        PYTEST_BASETEMP, "st = os.lstat(path)", "st = os.stat(path)",
        _ids(T_BASETEMP, "test_a_symlink_named_like_a_numbered_dir_is_kept"),
    ),
    "basetemp-foreign-uid": Mutant(
        PYTEST_BASETEMP, "if st.st_uid != _current_uid():", "if False:",
        _ids(T_BASETEMP, "test_a_dir_of_another_uid_is_kept"),
    ),
    "basetemp-owned-scope": Mutant(
        PYTEST_BASETEMP, "if ctx.owned_path(str(path)):", "if False:",
        _ids(T_BASETEMP, "test_a_dir_owned_by_a_live_scope_record_is_kept"),
    ),
    "basetemp-remove-rejudge": Mutant(
        PYTEST_BASETEMP, "if judge(target, ctx, _holders_or_none()).action != REMOVE:", "if False:",
        _ids(T_BASETEMP, "test_remove_keeps_a_dir_whose_lock_became_live_after_the_scan",
             "test_remove_keeps_a_dir_a_process_entered_after_the_scan",
             "test_an_error_while_judging_one_dir_keeps_only_that_dir"),
    ),
    "pressure-threshold": Mutant(
        RUNNER, "if free >= _limit(threshold):", "if free > _limit(threshold):",
        _ids(T_PRESSURE, "test_equal_to_threshold_is_not_due"),
    ),
    "pressure-bytes-include-reserve": Mutant(
        RUNNER, "usage.f_bavail * usage.f_frsize", "usage.f_bfree * usage.f_frsize",
        _ids(T_PRESSURE, "test_least_available_bytes_decide_and_the_hint_uses_that_filesystem"),
    ),
    "pressure-machine-limit-ignored": Mutant(
        RUNNER, "gib = opt_in.pressure_free_gib()", "gib = None",
        _ids(T_PRESSURE, "test_machine_limit_overrides_percentage_and_drives_the_watch"),
    ),
    "pressure-keeps-veto": Mutant(
        RUNNER,
        "_normalize(reaper.module.scan(scan_ctx))",
        "(_normalize(reaper.module.scan(scan_ctx)) if reaper.name in due else [])",
        _ids(T_PRESSURE, "test_non_due_keep_vetoes_pressured_removal",
             "test_every_reaper_scans_in_a_pressure_pass_but_only_the_pressured_one_is_due"),
    ),
    "pressure-cooldown": Mutant(
        RUNNER,
        "elapsed = ignore_cooldown or prev is None or (ctx.now - prev) >= delay",
        "elapsed = True",
        _ids(T_PRESSURE, "test_cooldown_not_elapsed_is_not_due",
             "test_a_second_pass_inside_the_cooldown_does_not_run"),
    ),
    "pressure-no-throttle-stamp": Mutant(
        RUNNER,
        "manual = dry_run or force_run or only is not None or pressured is not None",
        "manual = dry_run or force_run or only is not None",
        _ids(T_PRESSURE, "test_a_pressure_pass_writes_no_throttle_stamp"),
    ),
    "last-resort-runs-first": Mutant(
        RUNNER,
        "last = frozenset(r.name for r in reapers if r.name in due and _last_resort(r))",
        "last = frozenset()",
        _ids(T_PRESSURE, "test_a_last_resort_reaper_runs_after_the_ordinary_ones",
             "test_a_last_resort_reaper_is_skipped_when_the_others_freed_enough"),
    ),
    "last-resort-no-remeasure": Mutant(
        RUNNER,
        'run_last = frozenset(name for name in last if name in after and after[name].status == "due")',
        "run_last = last",
        _ids(T_PRESSURE, "test_a_last_resort_reaper_is_skipped_when_the_others_freed_enough"),
    ),
    "last-resort-skip-unrecorded": Mutant(
        RUNNER,
        'record["last_resort_skipped"] = sorted(skipped)',
        'record["last_resort_skipped"] = []',
        _ids(T_PRESSURE, "test_a_skipped_last_resort_is_recorded_with_the_free_space_after_the_others"),
    ),
    "last-resort-skip-stamps": Mutant(
        RUNNER, "for name in due - skipped:", "for name in due:",
        _ids(T_PRESSURE, "test_a_skipped_last_resort_gets_no_cooldown_stamp"),
    ),
    "last-resort-never-runs": Mutant(
        RUNNER, "        if run_last:\n", "        if False:\n",
        _ids(T_PRESSURE, "test_a_last_resort_reaper_runs_when_free_space_is_still_short",
             "test_a_last_resort_reaper_alone_runs_without_a_second_reading"),
    ),
    "last-resort-dryrun-no-order": Mutant(
        RUNNER,
        'print(f"order: {name} (last resort: only if free space is still below {_limit_label(threshold)} after the others)", file=out)',
        "pass",
        _ids(T_PRESSURE, "test_dry_run_prints_the_run_order_with_the_last_resort_marked_conditional"),
    ),
    "last-resort-scheduled-honours-flag": Mutant(
        RUNNER,
        "and _throttle_elapsed(r, stamps, now)\n",
        "and _throttle_elapsed(r, stamps, now) and not _last_resort(r)\n",
        _ids(T_PRESSURE, "test_a_scheduled_pass_runs_a_last_resort_reaper_like_any_other"),
    ),
    "pressure-disarm-on-bad-row": Mutant(
        RUNNER, "return value if 0.0 < value < 100.0 else None", "return value",
        _ids(T_PRESSURE, "test_a_row_that_is_missing_or_not_a_percentage_disarms",
             "test_main_disarms_on_a_bad_row_and_runs_nothing"),
    ),
    "pressure-hook-spawn": Mutant(
        HOOK_BACKUP, "        spawn_pressure()\n", "        pass\n",
        _ids(T_HOOK, "test_it_starts_the_pressure_check_detached_beside_the_upkeep",
             "test_the_pressure_check_starts_for_a_stop_payload"),
    ),
    "unit-trigger-without-marker": Mutant(
        RUNNER, "    if unit and invocation:\n        return unit, invocation\n",
        '    if invocation:\n        return unit or "", invocation\n',
        _ids(T_RUNNER,
             "test_an_inherited_invocation_id_without_the_unit_marker_is_not_a_unit_pass",
             "test_an_inherited_invocation_id_without_the_unit_marker_writes_no_observation"),
    ),
    "residue-idle-floor": Mutant(
        LIVENESS,
        "        idle = now - facts.newest\n        if idle < floor_s:",
        "        idle = now - facts.newest\n        if idle < 0:",
        _ids(T_LIVENESS, "test_a_tree_younger_than_the_idle_floor_is_kept",
             "test_the_idle_floor_is_exact_at_the_newest_time_in_the_tree",
             "test_a_fresh_file_deep_in_the_tree_keeps_it")
        + _ids(T_RESIDUE, "test_a_candidate_inside_the_idle_floor_is_kept_with_the_idle_floor_slug"),
    ),
    "residue-holder-cwd": Mutant(
        LIVENESS, 'for kind in ("cwd", "exe"):', 'for kind in ("exe",):',
        _ids(T_LIVENESS, PLANTED_HOLDERS, "test_a_process_with_its_cwd_inside_the_tree_is_found"),
    ),
    "residue-holder-exe": Mutant(
        LIVENESS, 'for kind in ("cwd", "exe"):', 'for kind in ("cwd",):',
        _ids(T_LIVENESS, PLANTED_HOLDERS, "test_a_process_running_an_executable_inside_the_tree_is_found"),
    ),
    "residue-holder-fd": Mutant(
        LIVENESS, '        held["fd"].update(_fd_targets(pid_dir, failures, readlink_fn))\n', "        pass\n",
        _ids(T_LIVENESS, PLANTED_HOLDERS, "test_a_process_with_an_open_file_inside_the_tree_is_found",
             "test_a_deleted_suffix_pipes_and_spaces_in_proc_targets_are_read_correctly"),
    ),
    "residue-holder-maps": Mutant(
        LIVENESS, '        held["maps"].update(_map_paths(pid_dir, failures))\n', "        pass\n",
        _ids(T_LIVENESS, PLANTED_HOLDERS, "test_a_process_with_a_mapped_file_inside_the_tree_is_found_under_the_maps_kind",
             "test_a_deleted_suffix_pipes_and_spaces_in_proc_targets_are_read_correctly"),
    ),
    "residue-session-owned": Mutant(
        LIVENESS,
        '        if owned(path):\n            return protected(SESSION_OWNED, "a live session-scope record owns it")',
        '        if False:\n            return protected(SESSION_OWNED, "a live session-scope record owns it")',
        _ids(T_LIVENESS, "test_a_candidate_owned_by_a_live_session_is_kept")
        + _ids(T_RESIDUE, "test_a_candidate_of_a_live_session_is_kept_session_owned"),
    ),
    "residue-owner-uid": Mutant(
        LIVENESS,
        "        if top.st_uid != uid:\n            return _keep(FOREIGN_OWNER, f\"owned by uid {top.st_uid}, not {uid}\")",
        "        if False:\n            return _keep(FOREIGN_OWNER, f\"owned by uid {top.st_uid}, not {uid}\")",
        _ids(T_LIVENESS, "test_a_candidate_of_another_uid_is_kept"),
    ),
    "residue-proc-unreadable-keeps": Mutant(
        LIVENESS,
        "        if sweep.incomplete:\n            return protected(HOLDER_SWEEP_INCOMPLETE, sweep.incomplete)",
        "        if False:\n            return protected(HOLDER_SWEEP_INCOMPLETE, sweep.incomplete)",
        _ids(T_LIVENESS, "test_an_incomplete_sweep_keeps_every_candidate_with_its_own_slug")
        + _ids(T_RESIDUE, "test_an_incomplete_sweep_keeps_every_candidate"),
    ),
    "residue-mount-keep": Mutant(
        LIVENESS, "if facts.crossed_device or mounted_inside(path, mounts):", "if False:",
        _ids(T_LIVENESS, "test_a_mount_point_inside_the_tree_keeps_it",
             "test_an_entry_on_another_filesystem_is_not_entered_and_keeps_the_tree"),
    ),
    "residue-nested-git": Mutant(
        LIVENESS,
        "if facts.git_entries and not (git_exemption is not None and git_exemption(path, facts.git_entries)):",
        "if False:",
        _ids(T_LIVENESS, "test_a_nested_git_directory_or_file_keeps_the_tree")
        + _ids(T_RESIDUE, "test_a_local_commit_that_the_alternate_does_not_hold_keeps_the_sandbox",
               "test_a_full_clone_without_alternates_keeps_the_sandbox"),
    ),
    "residue-skip-unreadable-same-uid": Mutant(
        LIVENESS, "    sweep.mark_incomplete(_cause(entry, facts.name, shown, where, error))\n", "    pass\n",
        _ids(T_LIVENESS, "test_a_same_uid_process_whose_links_cannot_be_read_makes_the_sweep_incomplete",
             "test_a_same_uid_process_with_unreadable_links_keeps_the_candidate"),
    ),
    "residue-skip-every-process": Mutant(
        LIVENESS, "if uid not in facts.uids:", "if True:",
        _ids(T_LIVENESS, PLANTED_HOLDERS, "test_a_process_with_its_cwd_inside_the_tree_is_found",
             "test_a_process_of_this_uid_by_its_status_is_swept_whoever_owns_its_proc_entry"),
    ),
    "residue-skip-no-process": Mutant(
        LIVENESS, "if uid not in facts.uids:", "if False:",
        _ids(T_LIVENESS, "test_a_process_proven_by_its_status_uid_to_be_another_users_is_skipped_and_counted"),
    ),
    "residue-status-uid-first-only": Mutant(
        LIVENESS, "if uid not in facts.uids:", "if uid != min(facts.uids):",
        _ids(T_LIVENESS, "test_any_of_the_four_uids_in_the_status_line_counts_as_this_uid"),
    ),
    "residue-owner-unreadable-keeps": Mutant(
        LIVENESS,
        '                sweep.mark_incomplete(_cause(entry, None, None, f"{pid_dir}/status: owner unreadable", exc))\n',
        "                pass\n",
        _ids(T_LIVENESS, "test_an_entry_whose_owner_cannot_be_read_makes_the_sweep_incomplete"),
    ),
    "residue-no-uid-line-keeps": Mutant(
        LIVENESS,
        '            sweep.mark_incomplete(_cause(entry, facts.name, None, f"{pid_dir}/status: owner unreadable: no Uid line", None))\n',
        "            pass\n",
        _ids(T_LIVENESS, "test_a_status_without_a_uid_line_makes_the_sweep_incomplete"),
    ),
    "residue-helper-allowlist-empty": Mutant(
        LIVENESS, "    pair = (proc.name, proc.argv0)\n", "    return False\n",
        _ids(T_LIVENESS, "test_a_known_helper_with_unreadable_links_is_skipped_and_counted[manager-by-mainpid]",
             "test_a_known_helper_with_unreadable_links_is_skipped_and_counted[sshd-session-process]",
             "test_a_known_helper_with_unreadable_links_is_skipped_and_counted[fusermount]",
             "test_the_seventeen_unreadable_processes_seen_on_a_real_machine_leave_the_sweep_complete"),
    ),
    "residue-helper-allowlist-open": Mutant(
        LIVENESS, "    return pair in HELPER_PAIRS\n", "    return True\n",
        _ids(T_LIVENESS, "test_an_unreadable_same_uid_process_that_is_not_on_the_list_makes_the_sweep_incomplete",
             "test_the_cause_names_the_pid_the_status_name_the_raw_argv0_and_the_errno"),
    ),
    "residue-helper-name-or-argv0": Mutant(
        LIVENESS, "    return pair in HELPER_PAIRS\n",
        "    return proc.name in {n for n, _ in HELPER_PAIRS} or proc.argv0 in {a for _, a in HELPER_PAIRS}\n",
        _ids(T_LIVENESS, "test_a_helper_needs_both_its_name_and_its_argv0_token_to_match_one_pair[listed-name-other-argv0]",
             "test_a_helper_needs_both_its_name_and_its_argv0_token_to_match_one_pair[other-name-listed-argv0]",
             "test_a_helper_needs_both_its_name_and_its_argv0_token_to_match_one_pair[two-different-listed-names]",
             "test_a_helper_needs_both_its_name_and_its_argv0_token_to_match_one_pair[spaced-path-token-differs]"),
    ),
    "residue-helper-manager-not-mainpid": Mutant(
        LIVENESS, "return main is not None and proc.pid == main", "return main is not None",
        _ids(T_LIVENESS, "test_the_manager_name_is_exempt_only_as_the_mainpid_of_the_user_manager"),
    ),
    "residue-helper-manager-query-fails-open": Mutant(
        LIVENESS, "return main is not None and proc.pid == main", "return main is None or proc.pid == main",
        _ids(T_LIVENESS,
             "test_a_manager_query_that_gave_no_pid_exempts_neither_the_manager_nor_its_sd_pam[query-failed-or-timed-out]",
             "test_a_manager_query_that_gave_no_pid_exempts_neither_the_manager_nor_its_sd_pam[mainpid-zero]"),
    ),
    "residue-helper-sdpam-parent": Mutant(
        LIVENESS, "return main is not None and proc.ppid == main", "return True",
        _ids(T_LIVENESS, "test_sd_pam_is_exempt_only_when_its_parent_is_the_manager"),
    ),
    "residue-helper-readable-exempt": Mutant(
        LIVENESS, "        if failures:\n", "        if failures or facts.name in {n for n, _ in HELPER_PAIRS}:\n",
        _ids(T_LIVENESS, "test_a_readable_helper_is_swept_like_any_process_and_not_counted"),
    ),
    "residue-vanished-incomplete": Mutant(
        LIVENESS,
        "            if exc.errno not in _VANISHED:\n                sweep.mark_incomplete(_cause(entry, None, None,",
        "            if True:\n                sweep.mark_incomplete(_cause(entry, None, None,",
        _ids(T_LIVENESS, "test_a_process_whose_status_disappears_between_listing_and_reading_leaves_the_sweep_complete",
             "test_a_status_that_is_denied_is_incomplete_with_its_errno_and_a_gone_status_is_not"),
    ),
    "residue-proc-owner-from-dir-stat": Mutant(
        LIVENESS, "if uid not in facts.uids:", "if os.lstat(pid_dir).st_uid != uid:",
        _ids(T_LIVENESS, "test_a_process_proven_by_its_status_uid_to_be_another_users_is_skipped_and_counted",
             "test_any_of_the_four_uids_in_the_status_line_counts_as_this_uid"),
    ),
    "residue-vanished-fd-skips-process": Mutant(
        LIVENESS,
        '        target = _absolute(_readlink(os.path.join(pid_dir, "fd", name), failures, readlink_fn))\n        if target:\n',
        '        raw = _readlink(os.path.join(pid_dir, "fd", name), failures, readlink_fn)\n'
        "        if raw is None:\n            break\n        target = _absolute(raw)\n        if target:\n",
        _ids(T_LIVENESS, "test_a_vanished_fd_skips_only_that_entry_and_a_later_fd_still_holds_the_candidate"),
    ),
    "residue-snapshot-reason-slug": Mutant(
        RUNNER, '"reason": reason, "detail": detail,', '"reason": detail, "detail": detail,',
        _ids(T_RUNNER, "test_a_keep_verdicts_reason_tag_is_the_entry_slug_and_its_text_is_the_detail")
        + _ids(T_RESIDUE, "test_an_incomplete_sweep_reaches_the_snapshot_as_a_slug_with_the_cause_as_detail"),
    ),
    "residue-snapshot-helpers-count": Mutant(
        TEMP_RESIDUE, 'extra = {"unreadable_helpers_skipped": max(skipped, default=0)}',
        'extra = {"unreadable_helpers_skipped": 0}',
        _ids(T_RESIDUE, "test_the_snapshot_counts_the_unreadable_helpers_the_sweep_skipped"),
    ),
    "residue-dry-run-cause": Mutant(
        TEMP_RESIDUE, 'return [f"{NAME}: holder sweep incomplete, first cause: {verdict.reason[len(marker):]}"]',
        "return []",
        _ids(T_RESIDUE, "test_the_dry_run_note_is_the_first_incomplete_cause_and_only_that",
             "test_the_dry_run_cli_names_the_process_behind_an_incomplete_sweep_and_keeps_stdout_closed"),
    ),
    "residue-clone-own-objects-unchecked": Mutant(
        TEMP_RESIDUE, '    return counts.get("count") == "0" and counts.get("in-pack") == "0" and counts.get("garbage") == "0"\n',
        "    return True\n",
        _ids(T_RESIDUE, "test_a_local_commit_that_the_alternate_does_not_hold_keeps_the_sandbox",
             "test_a_branch_with_a_commit_the_alternate_does_not_hold_keeps_the_sandbox_though_head_is_held",
             "test_a_commit_only_the_reflog_reaches_keeps_the_sandbox_after_a_reset",
             "test_a_detached_commit_left_by_checking_back_out_keeps_the_sandbox",
             "test_a_deleted_branch_that_had_a_commit_keeps_the_sandbox",
             "test_a_dropped_stash_entry_keeps_the_sandbox"),
    ),
    "residue-clone-loose-objects-unchecked": Mutant(
        TEMP_RESIDUE, '    return counts.get("count") == "0" and counts.get("in-pack") == "0" and counts.get("garbage") == "0"\n',
        '    return counts.get("in-pack") == "0" and counts.get("garbage") == "0"\n',
        _ids(T_RESIDUE, "test_a_commit_only_the_reflog_reaches_keeps_the_sandbox_after_a_reset",
             "test_a_detached_commit_left_by_checking_back_out_keeps_the_sandbox"),
    ),
    "residue-clone-packed-objects-unchecked": Mutant(
        TEMP_RESIDUE, '    return counts.get("count") == "0" and counts.get("in-pack") == "0" and counts.get("garbage") == "0"\n',
        '    return counts.get("count") == "0" and counts.get("garbage") == "0"\n',
        _ids(T_RESIDUE, "test_an_own_commit_that_was_packed_keeps_the_sandbox"),
    ),
    "residue-clone-linked-worktrees-unchecked": Mutant(
        TEMP_RESIDUE, 'not _empty_or_absent(git_dir, "worktrees")', "False",
        _ids(T_RESIDUE, "test_a_linked_worktree_that_holds_no_commit_still_keeps_the_sandbox"),
    ),
    "residue-clone-garbage-unchecked": Mutant(
        TEMP_RESIDUE, ' and counts.get("garbage") == "0"\n', "\n",
        _ids(T_RESIDUE, "test_a_packfile_without_its_index_keeps_the_sandbox"),
    ),
    "residue-clone-modules-unchecked": Mutant(
        TEMP_RESIDUE, 'or not _empty_or_absent(git_dir, "modules")', "or False",
        _ids(T_RESIDUE, "test_a_submodule_git_directory_keeps_the_sandbox"),
    ),
    "residue-clone-operation-unchecked": Mutant(
        TEMP_RESIDUE, "if not _no_operation_in_progress(git_dir):", "if False:",
        _ids(T_RESIDUE, "test_a_stopped_am_keeps_the_sandbox",
             "test_every_operation_in_progress_marker_keeps_the_sandbox"),
    ),
    "residue-clone-status-cache-settings": Mutant(
        TEMP_RESIDUE,
        '        "-c", "core.untrackedCache=false", "-c", "core.checkStat=default", "-c", "core.trustctime=true",\n', "",
        _ids(T_RESIDUE, "test_status_runs_without_the_clones_untracked_cache_and_stat_settings"),
    ),
    "residue-clone-dirty-ignored": Mutant(
        TEMP_RESIDUE,
        '    for entry in filter(None, out.split("\\0")):\n'
        '        if not entry.startswith("!! ") or not _disposable_ignored(work_tree, entry[3:]):\n'
        "            return False\n"
        "    return True\n",
        "    return True\n",
        _ids(T_RESIDUE, "test_a_modified_tracked_file_keeps_the_sandbox", "test_an_untracked_file_keeps_the_sandbox"),
    ),
    "residue-clone-status-defaults": Mutant(
        TEMP_RESIDUE,
        '        "-c", "status.showUntrackedFiles=all", "--git-dir", git_dir, "--work-tree", work_tree,\n'
        '        "status", "--porcelain", "-z", "--untracked-files=all", "--ignored=matching",\n',
        '        "--git-dir", git_dir, "--work-tree", work_tree, "status", "--porcelain", "-z",\n',
        _ids(T_RESIDUE, "test_an_untracked_file_is_seen_though_the_clones_config_hides_untracked_files",
             "test_an_ignored_file_keeps_the_sandbox",
             "test_a_file_excluded_through_the_clones_own_exclude_file_keeps_the_sandbox"),
    ),
    "residue-clone-ignored-unseen": Mutant(
        TEMP_RESIDUE, '"--ignored=matching",', '"--ignored=no",',
        _ids(T_RESIDUE, "test_an_ignored_file_keeps_the_sandbox",
             "test_a_file_excluded_through_the_clones_own_exclude_file_keeps_the_sandbox"),
    ),
    "residue-clone-ignored-any": Mutant(
        TEMP_RESIDUE,
        '        if not entry.startswith("!! ") or not _disposable_ignored(work_tree, entry[3:]):\n',
        '        if not entry.startswith("!! "):\n',
        _ids(T_RESIDUE, "test_an_ignored_file_keeps_the_sandbox",
             "test_a_file_excluded_through_the_clones_own_exclude_file_keeps_the_sandbox",
             "test_a_pycache_directory_holding_anything_but_bytecode_keeps_the_sandbox"),
    ),
    "residue-clone-pycache-contents": Mutant(
        TEMP_RESIDUE, '== BYTECODE_DIR and _only_bytecode(full)', "== BYTECODE_DIR",
        _ids(T_RESIDUE, "test_a_pycache_directory_holding_anything_but_bytecode_keeps_the_sandbox"),
    ),
    "residue-clone-pycache-symlink": Mutant(
        TEMP_RESIDUE,
        "        if any(os.path.islink(os.path.join(here, name)) for name in dirs + files):\n            return False\n", "",
        _ids(T_RESIDUE, "test_a_pycache_directory_holding_anything_but_bytecode_keeps_the_sandbox"),
    ),
    "residue-clone-assume-unchanged": Mutant(
        TEMP_RESIDUE, 'tag[:1].islower() or tag[:1] == "S"', 'tag[:1] == "S"',
        _ids(T_RESIDUE, "test_an_assume_unchanged_edit_keeps_the_sandbox"),
    ),
    "residue-clone-skip-worktree": Mutant(
        TEMP_RESIDUE, 'tag[:1].islower() or tag[:1] == "S"', "tag[:1].islower()",
        _ids(T_RESIDUE, "test_a_skip_worktree_edit_keeps_the_sandbox"),
    ),
    "residue-git-fsmonitor": Mutant(
        TEMP_RESIDUE, '"-c", "core.fsmonitor=false", ', "",
        _ids(T_RESIDUE, "test_a_program_the_clones_own_config_names_is_not_started_by_judging"),
    ),
    "residue-clone-no-alternates": Mutant(
        TEMP_RESIDUE, "    except OSError:\n        return []\n    repos = []", "    except OSError:\n        return [git_dir]\n    repos = []",
        _ids(T_RESIDUE, "test_a_repository_with_no_alternates_and_no_objects_keeps_the_sandbox"),
    ),
    "residue-clone-alternate-inside": Mutant(
        TEMP_RESIDUE, "        if repo == candidate or repo.startswith(candidate + os.sep):\n            return []\n", "",
        _ids(T_RESIDUE, "test_an_alternate_repository_inside_the_candidate_keeps_the_sandbox"),
    ),
    "residue-clone-second-git": Mutant(
        TEMP_RESIDUE, "if git_entries != [git_dir] or not", "if git_dir not in git_entries or not",
        _ids(T_RESIDUE, "test_a_second_git_entry_elsewhere_in_the_candidate_keeps_the_sandbox"),
    ),
    "residue-clone-any-kind": Mutant(
        TEMP_RESIDUE, "git_exemption=disposable_shared_clone if source.kind == SANDBOX_KIND else None,",
        "git_exemption=disposable_shared_clone,",
        _ids(T_RESIDUE, "test_the_exemption_is_for_the_instruction_sandbox_kind_only"),
    ),
    "residue-git-failure-keeps": Mutant(
        TEMP_RESIDUE, "    return done.stdout if done.returncode == 0 else None", "    return done.stdout",
        _ids(T_RESIDUE, "test_a_git_that_exits_non_zero_keeps_the_sandbox"),
    ),
    "residue-git-exceptions": Mutant(
        TEMP_RESIDUE, "    except (OSError, subprocess.SubprocessError, ValueError):", "    except ValueError:",
        _ids(T_RESIDUE, "test_git_that_times_out_or_cannot_start_yields_no_answer"),
    ),
    "residue-git-env-scrubbed": Mutant(
        TEMP_RESIDUE, "env=_git_env(), timeout=GIT_TIMEOUT_S, check=False,", "env=None, timeout=GIT_TIMEOUT_S, check=False,",
        _ids(T_RESIDUE, "test_git_runs_with_a_scrubbed_environment_and_a_timeout"),
    ),
    "residue-git-timeout": Mutant(
        TEMP_RESIDUE, "env=_git_env(), timeout=GIT_TIMEOUT_S, check=False,", "env=_git_env(), check=False,",
        _ids(T_RESIDUE, "test_git_runs_with_a_scrubbed_environment_and_a_timeout"),
    ),
    "residue-remove-candidate-check": Mutant(
        TEMP_RESIDUE, "    elif parent != source.base:\n        return False\n", "",
        _ids(T_RESIDUE, "test_remove_refuses_a_path_that_is_not_a_current_candidate"),
    ),
    "residue-failed-scan-no-snapshot": Mutant(
        RUNNER, "if reaper.name not in due or reaper.name in failed_scans:", "if reaper.name not in due:",
        _ids(T_RUNNER, "test_a_reaper_whose_scan_failed_gets_no_kept_snapshot_while_the_others_do"),
    ),
    "residue-refused-removal-reason": Mutant(
        RUNNER, "elif verdict.path in failed_paths:", "elif False:",
        _ids(T_RUNNER, "test_a_removal_that_returned_false_is_snapshotted_as_failed_with_its_remove_reason",
             "test_a_removal_that_raised_is_snapshotted_as_failed"),
    ),
    "residue-symlink": Mutant(
        LIVENESS, "child = lstat_fn(entry.path)", "child = os.stat(entry.path)",
        _ids(T_LIVENESS, "test_a_symlink_inside_the_tree_is_not_followed_and_its_target_is_not_read"),
    ),
    "residue-one-fs": Mutant(
        LIVENESS, "if child.st_dev != root_dev:", "if False:",
        _ids(T_LIVENESS, "test_an_entry_on_another_filesystem_is_not_entered_and_keeps_the_tree"),
    ),
    "residue-root-realpath": Mutant(
        TEMP_RESIDUE, "real = os.path.realpath(raw)", "real = os.path.abspath(raw)",
        _ids(T_RESIDUE, "test_a_symlinked_session_root_is_scanned_once_at_its_resolved_path",
             "test_a_session_root_that_is_a_symlink_to_the_sandbox_root_is_one_root"),
    ),
    "residue-opt-in": Mutant(
        TEMP_RESIDUE, "if not ctx.dry_run and not enabled:", "if False:",
        _ids(T_RESIDUE, "test_without_opt_in_a_live_pass_keeps_what_it_would_remove_and_says_why"),
    ),
    "residue-opt-in-remove": Mutant(
        TEMP_RESIDUE,
        "    if not opt_in.enabled(NAME):\n"
        "        raise RemovalRefused(f\"{OPT_IN_OFF}: {NAME} is not true in the machine's reaper opt-in file\")\n",
        "",
        _ids(T_RESIDUE, "test_remove_refuses_without_opt_in_even_for_a_dead_candidate"),
    ),
    "residue-remove-rejudge": Mutant(
        TEMP_RESIDUE,
        "    if judgment.action != REMOVE:",
        "    if False:",
        _ids(T_RESIDUE, "test_remove_judges_again_and_refuses_what_became_held_or_fresh"),
    ),
    "residue-error-keeps": Mutant(
        LIVENESS,
        '        return Judgment(REMOVE, "removable", f"no holder, idle {idle / 3600.0:.0f}h", facts.size)\n'
        '    except Exception as exc:\n'
        '        return Judgment(KEEP, OS_ERROR, f"{type(exc).__name__}: {exc}")',
        '        return Judgment(REMOVE, "removable", f"no holder, idle {idle / 3600.0:.0f}h", facts.size)\n'
        '    except KeyboardInterrupt as exc:\n'
        '        return Judgment(KEEP, OS_ERROR, f"{type(exc).__name__}: {exc}")',
        _ids(T_LIVENESS, "test_an_os_error_while_judging_keeps_with_the_error_as_reason",
             "test_a_vanished_candidate_resolves_to_keep"),
    ),
    "residue-dry-run-no-write": Mutant(
        RUNNER, "    if dry_run:\n        for reaper in selected:\n", "    if False:\n        for reaper in selected:\n",
        _ids(T_RUNNER, "test_a_dry_run_writes_no_kept_snapshot_and_no_removal_row")
        + _ids(T_RESIDUE, "test_a_dry_run_through_the_runner_writes_no_stamp_snapshot_or_removal_row"),
    ),
    "residue-summary-format": Mutant(
        TEMP_RESIDUE, 'f"{NAME} kind={kind} removable=', 'f"{NAME} kind:{kind} removable=',
        _ids(T_RESIDUE, "test_the_summary_has_root_lines_every_kind_line_and_slug_only_reason_lines",
             "test_the_dry_run_prints_remove_lines_and_the_summary_and_writes_nothing"),
    ),
    "kept-snapshot-written": Mutant(
        RUNNER,
        "            _write_kept(kept_dir, reaper.name, now, provenance, keeps, _snapshot_extra(reaper, scanned[reaper.name], err))\n",
        "            pass\n",
        _ids(T_RUNNER, "test_the_kept_snapshot_lists_every_keep_with_reason_and_bytes_and_none_of_the_removals")
        + _ids(T_RESIDUE, "test_the_snapshot_lists_every_keep_with_a_reason_when_the_machine_has_not_opted_in"),
    ),
    "residue-pressure-paths": Mutant(
        TEMP_RESIDUE, "    return list(dict.fromkeys(s.base for s in _sources()))", "    return []",
        _ids(T_RESIDUE, "test_the_pressure_paths_are_the_resolved_existing_roots_without_duplicates",
             "test_a_pressure_pass_through_the_runner_removes_dead_candidates_and_never_a_held_one"),
    ),
    "pressure-hook-stop-only": Mutant(
        HOOK_BACKUP,
        "        sys.stdin.read()\n    except Exception:\n        pass\n"
        "    try:\n        spawn_upkeep()\n    except Exception:\n        pass\n"
        "    try:\n        spawn_pressure()\n",
        "        raw = sys.stdin.read()\n    except Exception:\n        raw = \"\"\n"
        "    try:\n        spawn_upkeep()\n    except Exception:\n        pass\n"
        "    try:\n        if \"Stop\" in raw:\n            spawn_pressure()\n",
        _ids(T_HOOK, "test_the_pressure_check_starts_for_a_session_start_payload"),
    ),
    "session-gate-ignored": Mutant(
        RUNNER, '            if session_admits(getattr(r.module, "SESSION_SOURCES", None), ctx.session)\n', "            if True\n",
        _ids(T_RUNNER, GATE_MATRIX + "[cli-0-compact]", GATE_MATRIX + "[sdk-cli-0-startup]", GATE_MATRIX + "[cli-1-startup]",
             "test_a_gated_reaper_is_never_due_without_a_usable_payload[None]"),
    ),
    "session-gate-stamps": Mutant(
        RUNNER, "        for name in due - failed_removals:\n", "        for name in {r.name for r in selected} - failed_removals:\n",
        _ids(T_RUNNER, GATE_MATRIX + "[cli-0-compact]", GATE_MATRIX + "[sdk-cli-0-startup]",
             "test_a_gated_reaper_is_never_due_without_a_usable_payload[None]"),
    ),
    "session-gate-child": Mutant(
        RUNNER, "session[0] in sources and session[1] and session[2]", "session[0] in sources and session[2]",
        _ids(T_RUNNER, GATE_MATRIX + "[cli-1-startup]"),
    ),
    "session-gate-noninteractive": Mutant(
        RUNNER, "session[0] in sources and session[1] and session[2]", "session[0] in sources and session[1]",
        _ids(T_RUNNER, GATE_MATRIX + "[sdk-cli-0-startup]"),
    ),
    "session-gate-manual": Mutant(
        RUNNER,
        "    elif dry_run or force_run:\n        due = {r.name for r in selected}\n",
        "    elif dry_run or force_run:\n"
        '        due = {r.name for r in selected if session_admits(getattr(r.module, "SESSION_SOURCES", None), ctx.session)}\n',
        _ids(T_RUNNER, "test_manual_modes_ignore_the_gate[argv0]", "test_manual_modes_ignore_the_gate[argv1]"),
    ),
    "holders-scope-ignored": Mutant(
        LIVENESS,
        "        record = next(\n"
        "            (found for spelling in spellings\n"
        "             if (found := owning_record(spelling, ctx.scope_records, ctx.now, ctx.heartbeat_ttl_hours, resolve_outside))),\n"
        "            None,\n"
        "        )\n",
        "        record = None\n",
        _ids(T_HOLDERS, "test_a_live_scope_record_inside_the_path_holds_it_and_a_sibling_stays_free",
             "test_a_scope_record_with_a_repo_root_at_the_path_holds_it"),
    ),
    "holders-engine-ignored": Mutant(
        LIVENESS,
        "        task = next((t for t in tasks if any(_inside(s, resolve_outside(root)) for s in spellings for root in t.roots)), None)\n",
        "        task = None\n",
        _ids(T_HOLDERS, "test_an_unresolved_engine_task_holds_the_path_and_names_session_and_task[repo_root]",
             "test_an_unresolved_engine_task_holds_the_path_and_names_session_and_task[delivery_worktree]",
             "test_holders_exits_three_when_a_path_is_held_and_names_who"),
    ),
    "holders-engine-resolved-held": Mutant(
        LIVENESS, "        if node in (RESOLVED_NODE, CLOSED_NODE):\n            continue\n", "        if False:\n            continue\n",
        _ids(T_HOLDERS, "test_a_resolved_engine_task_holds_nothing"),
    ),
    "holders-process-ignored": Mutant(
        LIVENESS, "        process = next((kind for s in spellings if (kind := sweep.holder_of(s))), None)\n", "        process = None\n",
        _ids(T_HOLDERS, "test_a_process_with_its_cwd_inside_the_path_holds_it",
             "test_a_held_path_is_held_even_when_the_sweep_was_incomplete"),
    ),
    "holders-unknown-as-free": Mutant(
        LIVENESS, "        elif unreadable:\n", "        elif False:\n",
        _ids(T_HOLDERS, "test_an_incomplete_process_sweep_gives_unknown", "test_an_unreadable_scope_registry_gives_unknown",
             "test_an_engine_store_that_is_not_a_directory_gives_unknown",
             "test_holders_exits_four_when_any_path_is_unknown_even_if_another_is_held"),
    ),
    "holders-empty-state-unknown": Mutant(
        LIVENESS, "            if not text:\n                continue\n", "            if False:\n                continue\n",
        _ids(T_HOLDERS, "test_a_zero_byte_engine_state_records_nothing_and_does_not_make_the_answer_unknown"),
    ),
    "holders-realpath": Mutant(
        LIVENESS, "    return os.path.normpath(os.path.abspath(path))\n", "    return os.path.realpath(path)\n",
        _ids(T_HOLDERS, "test_nothing_under_a_queried_path_is_stat_ed_resolved_or_walked"),
    ),
    "holders-zombie-unknown": Mutant(
        LIVENESS, "        if facts.state in _RELEASED_STATES:\n", "        if False:\n",
        _ids(T_HOLDERS, "test_zombie_with_unreadable_entries_holds_nothing"),
    ),
    "holders-symlink-queried": Mutant(
        LIVENESS, "        spellings = [wanted] if real == wanted else [wanted, real]\n", "        spellings = [wanted]\n",
        _ids(T_HOLDERS, "test_a_queried_symlink_to_a_held_directory_is_held_by_a_scope_record",
             "test_an_engine_task_holds_a_path_across_a_symlinked_spelling[False]",
             "test_a_process_holding_the_real_path_holds_a_queried_symlink_to_it"),
    ),
    "holders-symlink-holder": Mutant(
        LIVENESS, "        return root if any(_inside(path, root) for path in queried) else resolve(root)\n", "        return root\n",
        _ids(T_HOLDERS, "test_a_scope_record_spelled_through_a_symlink_holds_the_real_path",
             "test_an_engine_task_holds_a_path_across_a_symlinked_spelling[True]"),
    ),
    "holders-resolve-inside": Mutant(
        LIVENESS, "        return root if any(_inside(path, root) for path in queried) else resolve(root)\n", "        return resolve(root)\n",
        _ids(T_HOLDERS, "test_nothing_under_a_queried_path_is_stat_ed_resolved_or_walked"),
    ),
    "holders-detail-unescaped": Mutant(
        RUNNER, "_one_field(answer.report())", "answer.report()",
        _ids(T_HOLDERS, "test_holders_keeps_one_line_and_three_fields_when_a_detail_carries_a_tab_or_newline"),
    ),
    "session-payload-read-always": Mutant(
        RUNNER, " and _throttle_elapsed(r, stamp_dir(), now) for r in reapers\n", " for r in reapers\n",
        _ids(T_RUNNER, "test_a_start_where_every_gated_reaper_is_inside_its_throttle_does_not_read_stdin"),
    ),
    "runner-threshold-flag-ignored": Mutant(
        RUNNER,
        "threshold = _configured_threshold() if threshold_override is None else threshold_override",
        "threshold = _configured_threshold()",
        _ids(
            T_RUNNER,
            "test_the_threshold_flag_makes_a_reaper_due_above_the_config_threshold_and_is_recorded",
            "test_the_threshold_flag_works_when_the_config_row_is_missing",
        ),
    ),
    "runner-pressure-only-ignored": Mutant(
        RUNNER, 'if r.status == "due" and only in (None, r.name))', 'if r.status == "due")',
        _ids(T_RUNNER, "test_only_under_pressure_runs_only_that_reaper"),
    ),
    "runner-pressure-force-writes-stamp": Mutant(
        RUNNER, "    if not force:\n        for name in due - skipped:", "    if True:\n        for name in due - skipped:",
        _ids(
            T_RUNNER,
            "test_force_run_under_pressure_ignores_the_cooldown_and_writes_no_stamp",
            "test_force_run_under_pressure_leaves_no_stamp_where_there_was_none",
        ),
    ),
    "runner-param-not-passed": Mutant(
        RUNNER,
        "ctx = dataclasses.replace(ctx, params=params, param_sources=param_sources)",
        "ctx = dataclasses.replace(ctx)",
        _ids(
            T_RUNNER,
            "test_a_param_is_laid_over_the_opt_in_table_and_reaches_a_dry_run_with_its_source",
            "test_a_table_value_reaches_a_pass_with_param_source_table",
            "test_a_param_is_passed_to_a_pressure_pass",
        ),
    ),
    "runner-param-persisted": Mutant(
        RUNNER,
        "        params, param_sources = resolve_params([r.name for r in reapers], cli_params)\n",
        "        params, param_sources = resolve_params([r.name for r in reapers], cli_params)\n"
        "        (config_root.agent_home() / 'reaper').mkdir(parents=True, exist_ok=True)\n"
        "        (config_root.agent_home() / 'reaper' / 'params.json').write_text(json.dumps(params))\n",
        _ids(T_RUNNER, "test_a_param_value_is_written_to_no_file_by_a_live_pass"),
    ),
    "runner-pressure-row-no-provenance": Mutant(
        RUNNER, "        **_provenance(pressured=True, manual=False),\n    }", "    }",
        _ids(
            T_RUNNER,
            "test_a_pressure_row_names_its_trigger",
            "test_a_pressure_row_under_a_reaper_unit_carries_the_trigger_unit_and_the_invocation_id",
        ),
    ),
    "unit-carries-override": Mutant(
        TIMER_SCRIPT, "ExecStart=$PYTHON $HOOK --on-pressure\n", "ExecStart=$PYTHON $HOOK --on-pressure --pressure-threshold 99\n",
        _ids(T_RUNNER, GUARD),
    ),
    "hook-carries-override": Mutant(
        HOOK_BACKUP, '_spawn_detached("pressure.log", "--on-pressure")',
        '_spawn_detached("pressure.log", "--on-pressure", "--pressure-threshold", "99")',
        _ids(T_RUNNER, GUARD),
    ),
    "runner-force-honours-cooldown": Mutant(
        RUNNER, "free_percent, ignore_cooldown=force)", "free_percent)",
        _ids(T_RUNNER, "test_force_run_under_pressure_ignores_the_cooldown_and_writes_no_stamp"),
    ),
    "runner-flag-validation-dropped": Mutant(
        RUNNER,
        '    if args.pressure_threshold is not None and not args.on_pressure:\n'
        '        parser.error("--pressure-threshold needs --on-pressure")\n'
        '    if args.param and (args.list or args.upkeep_only or args.holders):\n'
        '        parser.error("--param does not combine with --list, --upkeep-only or --holders")\n',
        "",
        _ids(
            T_RUNNER,
            "test_a_threshold_flag_without_on_pressure_exits_two",
            "test_a_param_with_list_exits_two",
        ),
    ),
    "runner-param-source-lost": Mutant(
        RUNNER, '{key: "cli" for key in given}', '{key: "table" for key in given}',
        _ids(
            T_RUNNER,
            "test_a_param_is_laid_over_the_opt_in_table_and_reaches_a_dry_run_with_its_source",
            "test_a_param_is_passed_to_a_pressure_pass",
        ),
    ),
    "opt-in-params-table-disables": Mutant(
        OPT_IN, "        return tomllib.load(handle)\n",
        "        data = tomllib.load(handle)\n"
        "        if any(isinstance(v, dict) for v in data.values()):\n"
        "            raise ValueError('table')\n"
        "        return data\n",
        _ids(
            T_RUNNER,
            "test_an_opt_in_file_with_a_params_table_keeps_every_boolean_reaper_enabled",
            "test_a_param_is_laid_over_the_opt_in_table_and_reaches_a_dry_run_with_its_source",
        ),
    ),
    "unit-carries-pressure-only": Mutant(
        TIMER_SCRIPT, "ExecStart=$PYTHON $HOOK --on-pressure\n", "ExecStart=$PYTHON $HOOK --on-pressure --only temp-residue\n",
        _ids(T_RUNNER, GUARD),
    ),
    "unit-carries-pressure-force": Mutant(
        TIMER_SCRIPT, "ExecStart=$PYTHON $HOOK --force-run\n", "ExecStart=$PYTHON $HOOK --force-run --on-pressure\n",
        _ids(T_RUNNER, GUARD),
    ),
    "core-state-no-session-removed": Mutant(
        CORE_STATE, "    if not tied:\n", "    if False:\n",
        _ids(T_CORE_STATE, "test_an_entry_no_state_names_is_kept_untied"),
    ),
    "core-state-unresolved-removed": Mutant(
        CORE_STATE, '    if root_state.get("node") != RESOLVED_NODE:\n', "    if False:\n",
        _ids(T_CORE_STATE, "test_a_lineage_root_that_is_not_resolved_keeps_the_entry"),
    ),
    "core-state-retention-ignored": Mutant(
        CORE_STATE, "    if idle < retention_s:\n", "    if False:\n",
        _ids(
            T_CORE_STATE,
            "test_a_lineage_younger_than_the_retention_is_kept",
            "test_the_end_of_a_child_run_counts_as_the_lineage_age",
        ),
    ),
    "core-state-retention-floor": Mutant(
        CORE_STATE, "    if value < RETENTION_FLOOR_DAYS:\n", "    if value < 1:\n",
        _ids(T_CORE_STATE, "test_a_retention_below_the_floor_keeps_and_the_floor_itself_is_accepted"),
    ),
    "core-state-ancestor-live-ignored": Mutant(
        CORE_STATE, "    for member in tree.members:\n", "    for member in tree.members & {entry}:\n",
        _ids(T_CORE_STATE, "test_a_live_run_of_an_ancestor_holds_the_descendants_entries"),
    ),
    "core-state-child-open-ignored": Mutant(
        CORE_STATE,
        '    return run.get("ended") is None and child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        "    return False\n",
        _ids(
            T_CORE_STATE,
            "test_a_running_child_holds_the_resolved_root_and_every_session_of_the_lineage",
            "test_a_live_run_of_an_ancestor_holds_the_descendants_entries",
        ),
    ),
    "core-state-child-must-resolve": Mutant(
        CORE_STATE, "    root_state = world.states[tree.root] or {}\n", "    root_state = world.states[name] or {}\n",
        _ids(T_CORE_STATE, "test_a_child_is_judged_by_its_lineage_root_not_by_its_own_node"),
    ),
    "core-state-ended-child-holds": Mutant(
        CORE_STATE,
        '    return run.get("ended") is None and child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        '    return child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        _ids(T_CORE_STATE, "test_a_run_with_ended_set_releases_even_under_a_living_dispatcher"),
    ),
    "core-state-closed-dead-holds": Mutant(
        CORE_STATE,
        '    return run.get("ended") is None and child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        '    return run.get("ended") is not None or child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        _ids(T_CORE_STATE, "test_a_closed_run_under_a_dead_dispatcher_releases"),
    ),
    "core-state-dead-dispatcher-holds": Mutant(
        CORE_STATE,
        '    return run.get("ended") is None and child_runs.pid_alive(run.get("dispatcher_pid"))\n',
        '    return run.get("ended") is None\n',
        _ids(T_CORE_STATE, "test_an_open_run_under_a_dead_dispatcher_releases"),
    ),
    "core-state-reaper-writes-state": Mutant(
        CORE_STATE, "    pending = [tree.root]\n",
        '    (world.state_dir / f"{tree.root}.json").touch()\n    pending = [tree.root]\n',
        _ids(T_CORE_STATE, "test_the_reaper_reads_engine_state_and_never_writes_it"),
    ),
    "core-state-lineage-not-transitive": Mutant(
        CORE_STATE, "        pending.extend(kids)\n", "        pending.extend(kids if member == tree.root else ())\n",
        _ids(T_CORE_STATE, "test_a_running_child_holds_the_resolved_root_and_every_session_of_the_lineage"),
    ),
    "core-state-lineage-unreadable-removes": Mutant(
        CORE_STATE, "    if tree.unreadable:\n", "    if False:\n",
        _ids(T_CORE_STATE, "test_a_lineage_that_cannot_be_read_in_full_keeps_every_entry_of_it"),
    ),
    "core-state-k1-holder-ignored": Mutant(
        CORE_STATE, "sweep=world.sweep", "sweep=liveness.HolderSweep()",
        _ids(T_CORE_STATE, "test_a_process_holding_the_entry_keeps_it"),
    ),
    "core-state-k1-floor-not-retention": Mutant(
        CORE_STATE, "floor_s=retention_s", "floor_s=3 * 86400.0",
        _ids(T_CORE_STATE, "test_fresh_content_keeps_the_entry_for_the_retention_not_for_a_shorter_floor"),
    ),
    "core-state-k1-idle-floor-ignored": Mutant(
        CORE_STATE, "floor_s=retention_s", "floor_s=0.0",
        _ids(T_CORE_STATE, "test_fresh_content_keeps_the_entry_for_the_retention_not_for_a_shorter_floor"),
    ),
    "core-state-reader-guard-blind": Mutant(
        TEMP_RESIDUE, 'SANDBOX_KIND = "instruction-sandbox"\n', 'SANDBOX_KIND = "instruction-sandbox"\nSTRAY = "agent-reviews"\n',
        _ids(T_CORE_STATE, "test_no_script_outside_the_in_session_readers_names_the_evidence_resolver_path_or_agent_reviews"),
    ),
    "core-state-retention-unset-removes": Mutant(
        CORE_STATE, "        return None, RETENTION_UNSET\n", "        return RETENTION_FLOOR_DAYS, None\n",
        _ids(T_CORE_STATE, "test_without_a_retention_nothing_is_removable_and_the_slug_says_why"),
    ),
    "core-state-remove-no-rejudge": Mutant(
        CORE_STATE, "    if judgment.action != REMOVE:\n", "    if False:\n",
        _ids(T_CORE_STATE, "test_remove_judges_again_and_refuses_what_became_held_or_young"),
    ),
    "core-state-follows-symlink": Mutant(
        CORE_STATE,
        "    return [os.path.join(store.base, name) for name in names]\n",
        "    return [os.path.realpath(os.path.join(store.base, name)) for name in names]\n",
        _ids(T_CORE_STATE, "test_a_symlink_in_a_store_is_not_followed_and_one_inside_an_entry_is_not_entered"),
    ),
    "core-state-crosses-filesystem": Mutant(
        CORE_STATE, "root_dev=store.dev,", "root_dev=-1,",
        _ids(T_CORE_STATE, "test_a_directory_on_another_filesystem_is_not_walked_into"),
    ),
    "core-state-optin": Mutant(
        CORE_STATE, "    enabled = opt_in.enabled(NAME)\n", "    enabled = True\n",
        _ids(T_CORE_STATE, "test_without_the_opt_in_a_live_pass_keeps_what_it_would_remove_and_a_dry_run_shows_remove"),
    ),
    "core-state-pressure-paths": Mutant(
        CORE_STATE, "    return [s.base for s in _stores()]\n", "    return []\n",
        _ids(
            T_CORE_STATE,
            "test_the_pressure_paths_are_the_existing_store_roots",
            "test_a_pressure_pass_removes_the_removable_entries_and_nothing_else",
        ),
    ),
    "opr-name-filter": Mutant(
        OPENCODE_PROBE_ROOTS, 'if not name.startswith("root."):\n            continue\n',
        'if not (name.startswith("root.") and False):\n            continue\n',
        _ids(
            T_OPR,
            "test_a_stale_marked_root_is_removed",
            "test_non_root_names_get_no_verdict",
            "test_a_full_live_pass_through_the_runner_removes_only_the_stale_root",
        ),
    ),
    "opr-marker-blind": Mutant(
        OPENCODE_PROBE_ROOTS, 'if not (path / MARKER).is_file():\n',
        "if False:\n",
        _ids(T_OPR, "test_a_root_without_the_marker_is_kept"),
    ),
    "opr-state-override-ignored": Mutant(
        OPENCODE_PROBE_ROOTS, '    override = os.environ.get("AGENT_OPENCODE_PROBE_STATE")\n',
        "    override = None\n",
        _ids(T_OPR, "test_the_state_dir_override_decides_where_to_scan"),
    ),
    "opr-symlink-followed": Mutant(
        OPENCODE_PROBE_ROOTS, "        real = os.path.realpath(path)\n        if real != str(path):\n",
        "        real = str(path)\n        if False:\n",
        _ids(T_OPR, "test_a_symlinked_root_is_kept"),
    ),
    "opr-retention-floor": Mutant(
        OPENCODE_PROBE_ROOTS, "    if value < RETENTION_FLOOR_DAYS:\n        return None, RETENTION_BELOW_FLOOR\n",
        "    if value < RETENTION_FLOOR_DAYS:\n        return float(max(value, 0)), None\n",
        _ids(T_OPR, "test_a_retention_below_the_floor_keeps"),
    ),
    "opr-retention-unset-removes": Mutant(
        OPENCODE_PROBE_ROOTS,
        "    if isinstance(value, bool) or not isinstance(value, int):\n        return None, RETENTION_UNSET\n",
        "    if isinstance(value, bool) or not isinstance(value, int):\n        return RETENTION_FLOOR_DAYS, None\n",
        _ids(T_OPR, "test_without_a_retention_nothing_is_removable"),
    ),
    "opr-opt-in-ignored": Mutant(
        OPENCODE_PROBE_ROOTS, "        if not ctx.dry_run and not opt_in.enabled(NAME):\n",
        "        if not ctx.dry_run and not True:\n",
        _ids(T_OPR, "test_without_the_opt_in_a_live_pass_keeps_and_a_dry_run_shows"),
    ),
    "opr-remove-no-rejudge": Mutant(
        OPENCODE_PROBE_ROOTS,
        "    verdict = _judge(target, ctx) if (target / MARKER).is_file() else _keep(target, NO_MARKER, \"no probe-run marker\")\n"
        "    if verdict.action != REMOVE:\n        return False\n",
        "    if True:\n        pass\n",
        _ids(
            T_OPR,
            "test_remove_rejudges_and_refuses_a_live_root",
            "test_remove_refuses_a_root_without_the_marker",
        ),
    ),
    "opr-remove-outside-runs": Mutant(
        OPENCODE_PROBE_ROOTS, "    if os.path.dirname(real) != str(runs_dir()) or os.path.basename(real) != target.name:\n        return False\n",
        "    if False:\n        return False\n",
        _ids(T_OPR, "test_remove_refuses_a_path_outside_the_runs_dir"),
    ),
    "opr-pressure-paths": Mutant(
        OPENCODE_PROBE_ROOTS, "    return [str(runs_dir())]\n", "    return []\n",
        _ids(T_OPR, "test_the_pressure_paths_are_the_runs_dir"),
    ),
    # ── broken-memory-links (reaper/builtin/broken_memory_links.py) ──────────
    "bml-optin": Mutant(
        BROKEN_MEMORY_LINKS, "        if not ctx.dry_run and not enabled:", "        if False:",
        _ids(T_BML, "test_without_opt_in_a_live_pass_keeps_what_it_would_remove"),
    ),
    "bml-remove-optin": Mutant(
        BROKEN_MEMORY_LINKS, "    if not opt_in.enabled(NAME):", "    if False:",
        _ids(T_BML, "test_remove_refuses_without_opt_in"),
    ),
    "bml-roots-filter": Mutant(
        BROKEN_MEMORY_LINKS,
        'def _candidates() -> "Iterator[str]":\n    for root in config_root.projects_roots():',
        'def _candidates() -> "Iterator[str]":\n    for root in config_root.projects_roots()[:1]:',
        _ids(T_BML, "test_a_broken_link_under_each_memory_root_is_found"),
    ),
    "bml-memory-filter": Mutant(
        BROKEN_MEMORY_LINKS,
        "        if len(parts) >= 2 and parts[1] == MEMORY_DIR:\n            return True",
        "        if len(parts) >= 1:\n            return True",
        _ids(T_BML, "test_remove_re_judges_every_clause_before_unlinking"),
    ),
    "bml-foreign-owner": Mutant(
        BROKEN_MEMORY_LINKS,
        '        if not stat.S_ISLNK(top.st_mode):\n'
        '            return _keep(path, NOT_A_SYMLINK, "a real entry took the link\'s place", size)\n'
        "        if top.st_uid != os.getuid():",
        '        if not stat.S_ISLNK(top.st_mode):\n'
        '            return _keep(path, NOT_A_SYMLINK, "a real entry took the link\'s place", size)\n'
        "        if False:",
        _ids(T_BML, "test_a_link_of_a_foreign_uid_is_kept_foreign_owner"),
    ),
    "bml-target-missing": Mutant(
        BROKEN_MEMORY_LINKS, "        missing = _target_missing(path)", "        missing = False",
        _ids(T_BML, "test_the_previous_snapshot_first_seen_is_carried_forward",
             "test_a_dry_run_still_shows_remove_without_opt_in",
             "test_the_first_live_pass_seeds_first_seen_from_the_sweep_pending_tsv",
             "test_without_opt_in_a_live_pass_keeps_what_it_would_remove"),
    ),
    "bml-first-seen-floor": Mutant(
        BROKEN_MEMORY_LINKS,
        "        age = ctx.now - first_seen\n        if age < grace_s:",
        "        age = ctx.now - first_seen\n        if False:",
        _ids(T_BML, "test_a_new_broken_link_is_kept_pending_grace_and_stamped_now",
             "test_the_previous_snapshot_first_seen_is_carried_forward",
             "test_the_default_grace_is_three_days_and_only_the_param_moves_it",
             "test_the_first_live_pass_seeds_first_seen_from_the_sweep_pending_tsv",
             "test_once_a_snapshot_exists_the_seed_is_not_used_again"),
    ),
    "bml-stamp-now": Mutant(
        BROKEN_MEMORY_LINKS, "        first_seen = known.get(path, ctx.now)", "        first_seen = known.get(path, 0.0)",
        _ids(T_BML, "test_a_new_broken_link_is_kept_pending_grace_and_stamped_now"),
    ),
    "bml-seed-category": Mutant(
        BROKEN_MEMORY_LINKS,
        "        if category.strip() != SEED_CATEGORY:\n            continue",
        "        if False:\n            continue",
        _ids(T_BML, "test_the_first_live_pass_seeds_first_seen_from_the_sweep_pending_tsv"),
    ),
    "bml-seed-once": Mutant(
        BROKEN_MEMORY_LINKS,
        "    previous, had_state = _previous_first_seen()\n    return previous if had_state else _seed_first_seen()",
        "    return _seed_first_seen()",
        _ids(T_BML, "test_once_a_snapshot_exists_the_seed_is_not_used_again"),
    ),
    "bml-unlink-parent-fd": Mutant(
        BROKEN_MEMORY_LINKS, "        os.unlink(name, dir_fd=parent_fd)", "        os.unlink(name)",
        _ids(T_BML, "test_remove_deletes_the_link_itself_and_never_what_it_names"),
    ),
    # ── scratch-residue (reaper/builtin/scratch_residue.py) ─────────────────
    "sr-optin": Mutant(
        SCRATCH_RESIDUE, "                if not ctx.dry_run and not enabled:", "                if False:",
        _ids(T_SR, "test_without_opt_in_a_live_pass_keeps_what_it_would_remove"),
    ),
    "sr-remove-optin": Mutant(
        SCRATCH_RESIDUE, "    if not opt_in.enabled(NAME):", "    if False:",
        _ids(T_SR, "test_remove_refuses_without_opt_in"),
    ),
    "sr-cc-root": Mutant(
        SCRATCH_RESIDUE, "        sources.append((KIND_CC, root, None, st.st_dev))", "        pass",
        _ids(T_SR, "test_the_entries_directly_under_each_root_are_candidates",
             "test_a_stale_directory_and_file_of_each_root_are_removed_in_a_dry_run"),
    ),
    "sr-pad-walk": Mutant(
        SCRATCH_RESIDUE,
        "                if prefix and not entry.name.startswith(prefix):",
        "                if False:",
        _ids(T_SR, "test_a_scratchpad_shape_under_a_prefix_less_dir_is_not_scanned"),
    ),
    "sr-session-owned": Mutant(
        SCRATCH_RESIDUE,
        "        return ctx.owned_path(candidate) or (session is not None and ctx.owned_session(session))",
        "        return ctx.owned_path(candidate)",
        _ids(T_SR, "test_a_scratchpad_of_a_live_session_is_kept_whole_whatever_its_age"),
    ),
    "sr-file-floor": Mutant(
        SCRATCH_RESIDUE,
        "    return liveness.judge_file(path, now=ctx.now, floor_s=floor_s, sweep=sweep, owned=owned)",
        "    return liveness.judge_file(path, now=ctx.now, floor_s=-86400.0, sweep=sweep, owned=owned)",
        _ids(T_SR, "test_a_fresh_entry_of_each_type_is_kept_at_the_idle_floor"),
    ),
    "sr-dir-floor": Mutant(
        SCRATCH_RESIDUE,
        "            path, root_dev=dev, now=ctx.now, floor_s=floor_s, sweep=sweep, mounts=mounts, owned=owned,",
        "            path, root_dev=dev, now=ctx.now, floor_s=0.0, sweep=sweep, mounts=mounts, owned=owned,",
        _ids(T_SR, "test_a_fresh_entry_of_each_type_is_kept_at_the_idle_floor",
             "test_the_default_retention_is_fourteen_days_and_only_the_param_moves_it"),
    ),
    "sr-remove-recheck": Mutant(
        SCRATCH_RESIDUE,
        '    if judgment.action != REMOVE:\n        raise RemovalRefused(f"{judgment.slug}: {judgment.detail}")',
        '    if False:\n        raise RemovalRefused(f"{judgment.slug}: {judgment.detail}")',
        _ids(T_SR, "test_remove_re_judges_the_entry_before_deleting"),
    ),
    "sr-not-a-candidate": Mutant(
        SCRATCH_RESIDUE,
        "        if os.path.dirname(path) == parent:\n            return kind, session, dev",
        "        if True:\n            return kind, session, dev",
        _ids(T_SR, "test_remove_refuses_a_path_that_is_not_a_candidate"),
    ),
    "sr-retention-floor": Mutant(
        SCRATCH_RESIDUE,
        "    if value < RETENTION_FLOOR_DAYS:\n        return None, RETENTION_BELOW_FLOOR",
        "    if False:\n        return None, RETENTION_BELOW_FLOOR",
        _ids(T_SR, "test_a_retention_that_is_not_an_integer_of_at_least_one_keeps_everything[0]",
             "test_a_retention_that_is_not_an_integer_of_at_least_one_keeps_everything[-14]"),
    ),
    "sr-budget": Mutant(
        SCRATCH_RESIDUE,
        'def _subdirs(parent: str, dev: int, budget: Budget, prefix: str = "") -> "list[str]":\n'
        '    """Real directories directly under ``parent``, on ``dev``; empty once the budget is spent."""\n'
        "    if budget.spent():\n        return []",
        'def _subdirs(parent: str, dev: int, budget: Budget, prefix: str = "") -> "list[str]":\n'
        '    """Real directories directly under ``parent``, on ``dev``; empty once the budget is spent."""\n'
        "    if False:\n        return []",
        _ids(T_SR, "test_a_spent_budget_stops_the_walk_and_leaves_the_rest_for_the_next_run"),
    ),
    "sr-pressure-paths": Mutant(
        SCRATCH_RESIDUE, "    return list(dict.fromkeys([_scratch_root(), _temp_root()]))", "    return []",
        _ids(T_SR, "test_the_pressure_paths_are_the_two_roots"),
    ),
    # ── liveness.judge_file (reaper/liveness.py) ─────────────────────────────
    "jf-not-regular": Mutant(
        LIVENESS, "        if not stat.S_ISREG(top.st_mode):", "        if False:",
        _ids(T_LIVENESS, "test_a_symlink_candidate_is_refused_and_never_read_through",
             "test_a_directory_candidate_is_refused"),
    ),
    "jf-owner-uid": Mutant(
        LIVENESS,
        '        if top.st_uid != uid:\n            return _keep(FOREIGN_OWNER, f"owned by uid {top.st_uid}, not {uid}", size)',
        '        if False:\n            return _keep(FOREIGN_OWNER, f"owned by uid {top.st_uid}, not {uid}", size)',
        _ids(T_LIVENESS, "test_a_file_of_another_uid_is_kept"),
    ),
    "jf-session-owned": Mutant(
        LIVENESS,
        '        if owned(path):\n            return _keep(SESSION_OWNED, "a live session-scope record owns it", size)',
        '        if False:\n            return _keep(SESSION_OWNED, "a live session-scope record owns it", size)',
        _ids(T_LIVENESS, "test_a_file_owned_by_a_live_session_is_kept"),
    ),
    "jf-held": Mutant(
        LIVENESS,
        '        if holder:\n            return _keep(HELD, f"a process holds it ({holder})", size)',
        '        if False:\n            return _keep(HELD, f"a process holds it ({holder})", size)',
        _ids(T_LIVENESS, "test_a_file_with_a_process_holding_an_open_fd_is_kept"),
    ),
    "jf-sweep-incomplete": Mutant(
        LIVENESS,
        "        if sweep.incomplete:\n            return _keep(HOLDER_SWEEP_INCOMPLETE, sweep.incomplete, size)",
        "        if False:\n            return _keep(HOLDER_SWEEP_INCOMPLETE, sweep.incomplete, size)",
        _ids(T_LIVENESS, "test_an_incomplete_sweep_keeps_the_file"),
    ),
    "jf-floor": Mutant(
        LIVENESS,
        "        idle = now - max(top.st_mtime, top.st_ctime)\n        if idle < floor_s:",
        "        idle = now - max(top.st_mtime, top.st_ctime)\n        if idle < 0:",
        _ids(T_LIVENESS, "test_a_file_younger_than_the_idle_floor_is_kept",
             "test_the_file_floor_is_exact_at_the_newest_of_mtime_and_ctime"),
    ),
    # ── disk watch (reaper/watch.py and its runner wiring) ────────────────────
    "watch-optin-ignored": Mutant(
        WATCH, "    if not opt_in.enabled(OPT_IN_KEY, opt_in_path):\n", "    if False:\n",
        _ids(T_WATCH, "test_key_off_does_nothing"),
    ),
    "watch-below-since-ignored": Mutant(
        WATCH, "    if now - start <= DAY:\n", "    if False:\n",
        _ids(T_WATCH, "test_no_send_before_24_hours_below",
             "test_no_send_at_exactly_24_hours_below"),
    ),
    "watch-last-sent-ignored": Mutant(
        WATCH,
        "    if last_send is not None and now - last_send < DAY:\n",
        "    if False:\n",
        _ids(T_WATCH, "test_second_run_within_24_hours_sends_nothing"),
    ),
    "watch-recurrence-lost": Mutant(
        WATCH,
        "    if last_send is not None and now - last_send < DAY:\n",
        "    if last_send is not None:\n",
        _ids(T_WATCH, "test_a_message_a_day_while_the_shortage_lasts"),
    ),
    "watch-recovered-not-reset": Mutant(
        WATCH, '        state.pop("below_since", None)\n', "        pass\n",
        _ids(T_WATCH, "test_recovery_clears_the_shortage_start"),
    ),
    "watch-old-row-dates-shortage": Mutant(
        WATCH,
        "        qualifying = [ts for ts, _ in below if ts > last_above]\n",
        "        qualifying = [ts for ts, _ in below]\n",
        _ids(T_WATCH, "test_row_before_the_last_recovery_is_ignored"),
    ),
    "watch-empty-state-barrier-dropped": Mutant(
        WATCH,
        "        barrier = max(\n"
        "            (ts for ts, free, threshold in (window or []) if free >= threshold), default=None)\n"
        "        qualifying = [ts for ts, _ in below if barrier is None or ts > barrier]\n",
        "        barrier = None\n"
        "        qualifying = [ts for ts, _ in below]\n",
        _ids(T_WATCH, "test_empty_state_dates_after_the_barrier_row"),
    ),
    "watch-removed-count-zero": Mutant(
        WATCH,
        "        counts[reaper] = counts.get(reaper, 0) + 1\n",
        "        counts[reaper] = 0\n",
        _ids(T_WATCH, "test_cleanup_part_counts_outcome_rows"),
    ),
    "watch-log-gap-silent": Mutant(
        WATCH,
        '        return "cleanup: removal log unavailable, removed count unknown"\n',
        '        return "cleanup: the automatic cleanup removed nothing in the last 24 h"\n',
        _ids(T_WATCH, "test_unreadable_removal_log_states_the_gap"),
    ),
    "watch-consumers-empty": Mutant(
        WATCH,
        '        parts.append(f"consumers: largest rows of the report of {date}: {joined}")\n',
        '        parts.append(f"consumers: the report of {date} has no rows")\n',
        _ids(T_WATCH, "test_consumers_part_names_the_largest_rows"),
    ),
    "watch-byhand-empty": Mutant(
        WATCH,
        '    loose = [row for row in rows if row.get("reaper_status") != "reclaimed"]\n',
        "    loose = []\n",
        _ids(T_WATCH, "test_byhand_part_names_non_reclaimed_rows"),
    ),
    "watch-file-notifier-counts": Mutant(
        WATCH,
        "    sent = delivery.ok and delivery.notifier != notifiers.FILE_NOTIFIER\n",
        "    sent = delivery.ok\n",
        _ids(T_WATCH, "test_file_fallback_is_a_failed_attempt"),
    ),
    "watch-error-not-isolated": Mutant(
        RUNNER,
        "        except Exception as exc:\n"
        '            watch.note_failure(parent / "disk-watch.json", exc)\n',
        "        except KeyboardInterrupt as exc:\n"
        '            watch.note_failure(parent / "disk-watch.json", exc)\n',
        _ids(T_WATCH, "test_unwritable_state_path_leaves_the_pass_completed",
             "test_watch_error_recorded_in_state_and_on_stderr"),
    ),
    "watch-fast-sharp-blind": Mutant(
        WATCH, "    if free > peak_free / 2:\n", "    if True:\n",
        _ids(T_WATCH, *SHARP_FALL_IDS, "test_the_fall_of_18_december_is_reported_eight_minutes_after_its_peak"),
    ),
    "watch-fast-critical-blind": Mutant(
        WATCH, '    if free < CRITICAL and "last_critical" not in state:\n', "    if False:\n",
        _ids(T_WATCH,
             "test_a_fall_below_two_percent_sends_one_critical_message_and_no_second_while_the_level_stays_low",
             "test_a_new_fall_below_two_percent_after_a_recovery_speaks_again",
             "test_a_fall_below_two_percent_that_is_also_a_halving_sends_the_critical_message_only"),
    ),
    "watch-fast-recent-peak-ignored": Mutant(
        WATCH, "    for ts, free in readings:\n", "    for ts, free in readings[:-30]:\n",
        _ids(T_WATCH, "test_the_fall_of_18_december_is_reported_eight_minutes_after_its_peak"),
    ),
    "watch-fast-reading-not-kept": Mutant(
        WATCH, "    kept.append([now, free])\n", "    pass\n",
        _ids(T_WATCH, *SHARP_FALL_IDS, "test_the_fall_of_18_december_is_reported_eight_minutes_after_its_peak"),
    ),
    "watch-fast-critical-unmarked": Mutant(
        WATCH, '        state["last_critical"] = _iso(now)\n', "        pass\n",
        _ids(T_WATCH,
             "test_a_fall_below_two_percent_sends_one_critical_message_and_no_second_while_the_level_stays_low"),
    ),
    "watch-fast-daily-hour-shared": Mutant(
        WATCH, '    last_fast = _epoch(state.get("last_fast"))\n',
        '    last_fast = _epoch(state.get("last_fast")) or _epoch(state.get("last_attempt"))\n',
        _ids(T_WATCH,
             "test_a_sharp_fall_in_the_hour_after_a_daily_attempt_is_reported_at_once"),
    ),
    "watch-call-site-dropped": Mutant(
        RUNNER, "    if routine and readings:\n", "    if False and readings:\n",
        _ids(T_WATCH, "test_pressure_pass_runs_the_watch",
             "test_pressure_pass_hands_the_watch_the_real_delivery"),
    ),
}


# The reopen case reaches the whole CLI through its real reset and resolution tests.
# It runs as a separate pytest case with full dependency tracing. The standalone
# runner still lists and executes both sets.
REOPEN_MUTANTS = {
    "reopen-absence-silent": Mutant(
        CLI_SESSION, "    absent = _absent_evidence_dir(args.session) if reopening else None\n", "    absent = None\n",
        _ids(T_REOPEN, "test_a_reopen_whose_evidence_directory_is_gone_reports_the_path_and_still_reopens"),
    ),
}
ALL_MUTANTS = {**CATALOGUE, **REOPEN_MUTANTS}


def _junit_status(xml_path: Path) -> "dict[tuple[str, str], list[str]]":
    """(module stem, test name) -> statuses seen: failure | error | skipped | passed."""
    seen: "dict[tuple[str, str], list[str]]" = {}
    for case in ET.parse(xml_path).getroot().iter("testcase"):
        stem = case.get("classname", "").rsplit(".", 1)[-1]
        status = "passed"
        for tag in ("failure", "error", "skipped"):
            if case.find(tag) is not None:
                status = tag
                break
        seen.setdefault((stem, case.get("name", "")), []).append(status)
    return seen


def _run_child(subject: Path, ids: "tuple[str, ...]", xml_path: Path) -> int:
    env = dict(os.environ)
    env.update(PYTHONPATH=str(subject), REAPER_MUTATION_CHILD="1", PYTHONDONTWRITEBYTECODE="1",
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.pop("PYTEST_ADDOPTS", None)
    command = [
        sys.executable, "-m", "pytest", "-p", "no:xdist", "-p", "no:cacheprovider", "-q", "--tb=no",
        f"--junitxml={xml_path}", *ids,
    ]
    return subprocess.run(command, cwd=subject, env=env, capture_output=True, text=True).returncode


def _copy_subject(parent: Path) -> Path:
    subject = parent / "scripts"
    shutil.copytree(SCRIPTS_DIR, subject, symlinks=True, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    shutil.copy2(SCRIPTS_DIR.parent / "config.md", parent / "config.md")
    return subject


def _classify(ids: "tuple[str, ...]", xml_path: Path, child_rc: int) -> "tuple[str, int | None]":
    """Return (description, early exit code or None). None means every id passed or failed cleanly."""
    if child_rc in (2, 3, 4) or not xml_path.exists():
        return f"pytest rc {child_rc}: collection or usage error", COLLECT_ERROR
    seen = _junit_status(xml_path)
    outcomes = []
    for node in ids:
        path, name = node.split("::")
        statuses = seen.get((Path(path).stem, name), [])
        if len(statuses) != 1:
            return f"{node} collected {len(statuses)} times", BAD_ID
        if statuses[0] in ("error", "skipped"):
            return f"{node} {statuses[0]}", BAD_ID
        outcomes.append(statuses[0])
    return ",".join(outcomes), None


def run_mutant(name: str) -> int:
    mutant = ALL_MUTANTS[name]
    try:
        with tempfile.TemporaryDirectory(prefix="reaper-mutant-") as tmp:
            subject = _copy_subject(Path(tmp))
            target = subject / mutant.relpath
            source = target.read_text(encoding="utf-8")
            if source.count(mutant.anchor) != 1:
                print(f"{name}: anchor matched {source.count(mutant.anchor)} times in {mutant.relpath}", file=sys.stderr)
                return ANCHOR_MISS
            target.write_text(source.replace(mutant.anchor, mutant.replacement), encoding="utf-8")
            xml_path = Path(tmp) / "result.xml"
            rc = _run_child(subject, mutant.ids, xml_path)
            description, early = _classify(mutant.ids, xml_path, rc)
            if early is not None:
                print(f"{name}: {description}", file=sys.stderr)
                return early
            return KILLED if all(s == "failure" for s in description.split(",")) else SURVIVED
    except Exception as exc:
        print(f"{name}: unhandled {type(exc).__name__}: {exc}", file=sys.stderr)
        return CRASH


def run_control(mutants=ALL_MUTANTS) -> int:
    ids = tuple(dict.fromkeys(i for m in mutants.values() for i in m.ids))
    with tempfile.TemporaryDirectory(prefix="reaper-control-") as tmp:
        subject = _copy_subject(Path(tmp))
        xml_path = Path(tmp) / "result.xml"
        rc = _run_child(subject, ids, xml_path)
        description, early = _classify(ids, xml_path, rc)
        if early is not None:
            print(f"control: {description}", file=sys.stderr)
            return CONTROL_RED
        failing = [node for node, status in zip(ids, description.split(",")) if status != "passed"]
        for node in failing:
            print(f"control: {node} did not pass", file=sys.stderr)
        return CONTROL_RED if failing else 0


def rewritten_files() -> "list[str]":
    """Repository-relative files rewritten by the registered reaper test."""
    return sorted({f"scripts/{m.relpath}" for m in CATALOGUE.values()})


def named_tests() -> "list[str]":
    """Repository-relative test ids for the registered reaper test."""
    return sorted({f"scripts/{i}" for m in CATALOGUE.values() for i in m.ids})


def run_mutants(pattern: str) -> int:
    """One mutant by exact name (its own exit code), or every match of a glob: 0 only when all are killed."""
    if pattern in ALL_MUTANTS:
        return run_mutant(pattern)
    names = [name for name in sorted(ALL_MUTANTS) if fnmatch.fnmatch(name, pattern)]
    if not names:
        print(f"{pattern}: no mutant in the catalogue matches", file=sys.stderr)
        return 2
    for name in names:
        code = run_mutant(name)
        print(f"{name}: exit {code} ({'killed' if code == KILLED else 'not killed'})")
        if code != KILLED:
            return code or KILLED
    return 0


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--mutant", metavar="NAME-OR-PATTERN")
    group.add_argument("--control", action="store_true")
    group.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    if args.list:
        for name, mutant in ALL_MUTANTS.items():
            print(f"{name} {mutant.relpath} {len(mutant.ids)} ids")
        return 0
    if args.control:
        return run_control()
    return run_mutants(args.mutant)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:
        print(f"unhandled {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(CRASH)
