"""Unit tests for self-diagnose.py's three scans plus scan()/main() wiring.

oversized-index and dangling-pointer are exercised against crafted MEMORY.md
fixtures on disk (no mocking needed — they're pure filesystem reads).
ceiling-proximity is exercised against a stubbed lint-prose-length module
(monkeypatched onto _load_lint_prose_length) so the test never depends on the
real repo's byte/line counts drifting over time.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import resource_estimation_ledger  # noqa: E402

_SD_PATH = Path(__file__).resolve().parent.parent / "self-diagnose.py"
_spec = importlib.util.spec_from_file_location("self_diagnose", _SD_PATH)
sd = importlib.util.module_from_spec(_spec)
sys.modules["self_diagnose"] = sd
_spec.loader.exec_module(sd)


@pytest.fixture(autouse=True)
def _sealed_drift_ledger(tmp_path, monkeypatch):
    """Point the drift scanner at an empty ledger, whatever the test does.

    The clean-tree tests assert an empty finding list, but the drift scanner
    reads the real request-vs-fact ledger under $HOME when nothing overrides
    it — all three failed the day the machine's own developer drift crossed
    its threshold (2026-11-30), their verdict riding on whatever the live
    telemetry happened to hold. A test's verdict must not depend on machine
    state; tests that exercise the scanner itself pass an explicit
    ledger_file."""
    sealed = tmp_path / "sealed-resource-ledger.jsonl"
    sealed.write_text("", encoding="utf-8")
    monkeypatch.setenv(resource_estimation_ledger.LEDGER_ENV, str(sealed))


# ── scan_oversized_indexes ──────────────────────────────────────────────────

def test_oversized_index_flagged_over_threshold(tmp_path):
    (tmp_path / "MEMORY.md").write_text("\n".join(["line"] * 5), encoding="utf-8")
    findings = sd.scan_oversized_indexes(tmp_path, threshold=3)
    assert len(findings) == 1
    assert findings[0].kind == "oversized-index"
    assert findings[0].path == "MEMORY.md"


def test_index_under_threshold_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("\n".join(["line"] * 2), encoding="utf-8")
    assert sd.scan_oversized_indexes(tmp_path, threshold=3) == []


def test_oversized_index_missing_root_is_empty(tmp_path):
    assert sd.scan_oversized_indexes(tmp_path / "does-not-exist", threshold=3) == []


# ── scan_dangling_pointers ───────────────────────────────────────────────────

def test_dangling_pointer_flags_missing_local_target(tmp_path):
    (tmp_path / "MEMORY.md").write_text("[dead](leaves/missing.md)\n", encoding="utf-8")
    findings = sd.scan_dangling_pointers(tmp_path)
    assert len(findings) == 1
    assert findings[0].kind == "dangling-pointer"
    assert findings[0].detail == "leaves/missing.md"


def test_valid_pointer_not_flagged(tmp_path):
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "real.md").write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text("[ok](leaves/real.md)\n", encoding="utf-8")
    assert sd.scan_dangling_pointers(tmp_path) == []


def test_external_link_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("[site](https://example.com/missing.md)\n", encoding="utf-8")
    assert sd.scan_dangling_pointers(tmp_path) == []


def test_anchor_only_fragment_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("[section](#some-heading)\n", encoding="utf-8")
    assert sd.scan_dangling_pointers(tmp_path) == []


# ── scan_ceiling_proximity (lint-prose-length.py stubbed) ───────────────────

def _stub_lint_prose_length(monkeypatch, *, config, governed):
    fake_mod = types.SimpleNamespace(
        parse_config_md=lambda: config,
        check_level=lambda value, limit: (
            "fail" if value > limit else ("warn" if value >= limit * 0.9 else "ok")
        ),
        GOVERNED=governed,
    )
    monkeypatch.setattr(sd, "_load_lint_prose_length", lambda repo_root: fake_mod)


def test_ceiling_proximity_flags_claude_md_and_governed_file(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("x" * 95, encoding="utf-8")
    (tmp_path / "README.md").write_text("\n".join(["l"] * 5), encoding="utf-8")
    _stub_lint_prose_length(
        monkeypatch,
        config={"claude-md-max-chars": "100", "readme-max-lines": "5"},
        governed=[("README.md", "readme-max-lines")],
    )
    findings = sd.scan_ceiling_proximity(tmp_path)
    paths = {f.path for f in findings}
    assert "CLAUDE.md" in paths
    assert "README.md" in paths
    assert all(f.kind == "ceiling-proximity" for f in findings)


def test_ceiling_proximity_clean_when_well_under_limits(tmp_path, monkeypatch):
    (tmp_path / "CLAUDE.md").write_text("x" * 10, encoding="utf-8")
    (tmp_path / "README.md").write_text("l\n", encoding="utf-8")
    _stub_lint_prose_length(
        monkeypatch,
        config={"claude-md-max-chars": "10000", "readme-max-lines": "140"},
        governed=[("README.md", "readme-max-lines")],
    )
    assert sd.scan_ceiling_proximity(tmp_path) == []


def test_ceiling_proximity_missing_lint_module_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "_load_lint_prose_length", lambda repo_root: None)
    assert sd.scan_ceiling_proximity(tmp_path) == []


# ── scan() combined ─────────────────────────────────────────────────────────

def test_scan_combines_memory_roots_and_repo(tmp_path, monkeypatch):
    root = tmp_path / "mem"
    root.mkdir()
    (root / "MEMORY.md").write_text("\n".join(["line"] * 5), encoding="utf-8")
    (root / "MEMORY.md").write_text("[dead](missing.md)\n" + "\n".join(["l"] * 5), encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(sd, "_load_lint_prose_length", lambda repo_root: None)

    findings = sd.scan([root], repo, threshold=3)
    kinds = {f.kind for f in findings}
    assert "oversized-index" in kinds
    assert "dangling-pointer" in kinds


def test_scan_root_qualifies_relative_paths_and_leaves_absolute_ones_alone(tmp_path):
    """Downstream consumers key on, resolve, and print this path, so its shape is
    a contract and not a display detail.

    Every scanner but one reports memory-root-relative, and `scan` prefixes the
    root so one root's `leaves/x.md` is distinguishable from another's.
    `scan_orphans` is the exception: no-root-index names the ROOT itself, already
    absolute, and prefixing it with its own parent yielded
    `/…/mem//…/mem` — a path naming nothing, which the store then keys on and the
    advisory tier filter then resolves."""
    root = tmp_path / "mem"
    (root / "leaves").mkdir(parents=True)
    (root / "leaves" / "x.md").write_text("content\n", encoding="utf-8")

    findings = sd.scan([root], None, scan_hooks=False)

    no_root = [f for f in findings if f.kind == "no-root-index"]
    assert [f.path for f in no_root] == [str(root)]

    with_index = tmp_path / "mem2"
    (with_index / "leaves").mkdir(parents=True)
    (with_index / "MEMORY.md").write_text("no links here\n", encoding="utf-8")
    (with_index / "leaves" / "x.md").write_text("content\n", encoding="utf-8")

    orphans = [f for f in sd.scan([with_index], None, scan_hooks=False)
               if f.kind == "orphan-leaf"]
    assert [f.path for f in orphans] == [f"{with_index}/leaves/x.md"]


def test_scan_no_repo_skips_ceiling_scan(tmp_path):
    findings = sd.scan([], None, scan_hooks=False)
    assert findings == []


# ── main() CLI ───────────────────────────────────────────────────────────────

def test_main_clean_tree_returns_zero(tmp_path, capsys):
    memory_root = tmp_path / "mem"
    memory_root.mkdir()
    rc = sd.main(["--memory-root", str(memory_root), "--no-repo", "--no-hooks"])
    assert rc == 0
    assert capsys.readouterr().out == ""


def test_main_dirty_tree_returns_one_and_prints(tmp_path, capsys):
    memory_root = tmp_path / "mem"
    memory_root.mkdir()
    (memory_root / "MEMORY.md").write_text("[dead](missing.md)\n", encoding="utf-8")
    rc = sd.main(["--memory-root", str(memory_root), "--no-repo", "--no-hooks"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "dangling-pointer" in out


def test_main_json_mode(tmp_path, capsys):
    memory_root = tmp_path / "mem"
    memory_root.mkdir()
    (memory_root / "MEMORY.md").write_text("[dead](missing.md)\n", encoding="utf-8")
    rc = sd.main(["--memory-root", str(memory_root), "--no-repo", "--no-hooks", "--json"])
    assert rc == 1
    out = capsys.readouterr().out
    assert '"kind": "dangling-pointer"' in out


# ── scan_dangling_pointers false-positive fixes ─────────────────────────────

def test_link_inside_html_comment_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text(
        "real content\n<!-- [old](leaves/removed.md) was here -->\n", encoding="utf-8"
    )
    assert sd.scan_dangling_pointers(tmp_path) == []


def test_placeholder_slug_target_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text(
        "add a leaf in `leaves/` — see [template](leaves/<slug>.md)\n", encoding="utf-8"
    )
    assert sd.scan_dangling_pointers(tmp_path) == []


def test_real_dangling_still_flagged_alongside_false_positive_shapes(tmp_path):
    (tmp_path / "MEMORY.md").write_text(
        "<!-- [c](leaves/x.md) -->\n[t](leaves/<slug>.md)\n[dead](leaves/gone.md)\n",
        encoding="utf-8",
    )
    findings = sd.scan_dangling_pointers(tmp_path)
    assert [f.detail for f in findings] == ["leaves/gone.md"]


# ── scan_broken_hooks ───────────────────────────────────────────────────────

def _write_settings(path, commands):
    hooks = {"SessionStart": [{"hooks": [{"type": "command", "command": c} for c in commands]}]}
    path.write_text(__import__("json").dumps({"hooks": hooks}), encoding="utf-8")


def test_broken_hook_flags_missing_absolute_script(tmp_path):
    settings = tmp_path / "settings.json"
    _write_settings(settings, [str(tmp_path / "missing-hook.py")])
    findings = sd.scan_broken_hooks([settings])
    assert len(findings) == 1
    assert findings[0].kind == "broken-hook-registration"
    assert "missing-hook.py not found" in findings[0].detail


def test_broken_hook_clean_when_script_exists(tmp_path):
    script = tmp_path / "present-hook.py"
    script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    settings = tmp_path / "settings.json"
    _write_settings(settings, [str(script)])
    assert sd.scan_broken_hooks([settings]) == []


def test_bare_command_hook_not_flagged(tmp_path):
    settings = tmp_path / "settings.json"
    _write_settings(settings, ["jq '{hookSpecificOutput: 1}'", "bash -c 'echo hi'"])
    assert sd.scan_broken_hooks([settings]) == []


def test_absolute_interpreter_with_module_not_flagged(tmp_path):
    # Leading token is an existing interpreter path; the -m module is not a file.
    interp = tmp_path / "python"
    interp.write_text("", encoding="utf-8")
    settings = tmp_path / "settings.json"
    _write_settings(settings, [f"{interp} -m somepkg.main hook"])
    assert sd.scan_broken_hooks([settings]) == []


def test_interpreter_prefixed_missing_script_is_flagged(tmp_path):
    missing = tmp_path / "missing-hook.py"
    settings = tmp_path / "settings.json"
    _write_settings(settings, [f"python3 {missing}"])
    findings = sd.scan_broken_hooks([settings])
    assert len(findings) == 1
    assert findings[0].kind == "broken-hook-registration"
    assert "missing-hook.py not found" in findings[0].detail


def test_interpreter_prefixed_present_script_not_flagged(tmp_path):
    script = tmp_path / "present-hook.py"
    script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
    settings = tmp_path / "settings.json"
    _write_settings(settings, [f"python3 {script}"])
    assert sd.scan_broken_hooks([settings]) == []


def test_bash_c_inline_shell_text_not_flagged(tmp_path):
    settings = tmp_path / "settings.json"
    _write_settings(settings, ["bash -c 'echo hi'"])
    assert sd.scan_broken_hooks([settings]) == []


def test_bash_c_quoted_absolute_script_with_args_not_flagged(tmp_path):
    # The whitespace rule: a quoted payload containing spaces is never treated
    # as a path, even though it starts with '/' and the script inside it
    # exists — so this must NOT be flagged regardless of the script's state.
    script = tmp_path / "script.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    settings = tmp_path / "settings.json"
    _write_settings(settings, [f"bash -c '{script} arg1'"])
    assert sd.scan_broken_hooks([settings]) == []


def test_env_var_assignment_then_interpreter_missing_is_flagged(tmp_path):
    missing = tmp_path / "missing-hook.py"
    settings = tmp_path / "settings.json"
    _write_settings(settings, [f"env VAR=v python3 {missing}"])
    findings = sd.scan_broken_hooks([settings])
    assert len(findings) == 1
    assert findings[0].kind == "broken-hook-registration"


def test_broken_hook_missing_or_malformed_settings_skipped(tmp_path):
    missing = tmp_path / "nope.json"
    malformed = tmp_path / "bad.json"
    malformed.write_text("{ not json", encoding="utf-8")
    assert sd.scan_broken_hooks([missing, malformed]) == []


def test_default_settings_paths_dedups_by_resolved(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    real = home / ".claude" / "settings.json"
    real.write_text("{}", encoding="utf-8")
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    # Project settings.json symlinks to the user file → must be scanned once.
    (proj / ".claude" / "settings.json").symlink_to(real)
    monkeypatch.setattr(sd.Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    # No real agent-home settings file exists under `home`, but the live
    # environment may still export CLAUDE_AGENT_HOME/CLAUDE_CONFIG_DIR
    # pointing at a real machine settings.json — strip both so the dedup
    # set stays exactly the two paths this test seeds.
    monkeypatch.delenv("CLAUDE_AGENT_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    paths = sd.default_settings_paths()
    resolved = {p.resolve() for p in paths}
    assert resolved == {real.resolve()}


def test_default_settings_paths_includes_agent_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    agent_home = tmp_path / "agent-home"
    agent_home.mkdir()
    agent_settings = agent_home / "settings.json"
    agent_settings.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sd.Path, "home", staticmethod(lambda: home))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(agent_home))
    paths = sd.default_settings_paths()
    resolved = {p.resolve() for p in paths}
    assert agent_settings.resolve() in resolved


# ── scan_near_duplicates ─────────────────────────────────────────────────────

def _leaf(path, name, description):
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nbody\n", encoding="utf-8"
    )


def test_near_duplicate_flags_high_overlap_pair(tmp_path):
    _leaf(tmp_path / "a.md", "ssh-agent-hang", "stale forwarded ssh agent socket hangs git auth")
    _leaf(tmp_path / "b.md", "ssh-agent-hang-dup", "stale forwarded ssh agent socket hangs git auth again")
    findings = sd.scan_near_duplicates(tmp_path, threshold=0.6)
    assert len(findings) == 1
    assert findings[0].kind == "near-duplicate"


def test_distinct_leaves_not_flagged(tmp_path):
    _leaf(tmp_path / "a.md", "token-economy", "context engineering and cache aware spend reduction")
    _leaf(tmp_path / "b.md", "robot-acl", "cluster job robot identity read acl for humans")
    assert sd.scan_near_duplicates(tmp_path, threshold=0.6) == []


def test_near_duplicate_ignores_files_without_frontmatter(tmp_path):
    (tmp_path / "MEMORY.md").write_text("# index\n- pointer\n", encoding="utf-8")
    _leaf(tmp_path / "a.md", "solo-leaf", "a single leaf with no duplicate")
    assert sd.scan_near_duplicates(tmp_path, threshold=0.6) == []


# ── scan_orphans ─────────────────────────────────────────────────────────────

def test_orphan_leaf_flagged_when_unlinked(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- [linked](leaves/kept.md)\n", encoding="utf-8")
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "kept.md").write_text("x", encoding="utf-8")
    (tmp_path / "leaves" / "orphan.md").write_text("y", encoding="utf-8")
    findings = sd.scan_orphans(tmp_path)
    assert len(findings) == 1
    assert findings[0].kind == "orphan-leaf"
    assert findings[0].path == "leaves/orphan.md"


def test_reachable_via_subindex_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- [sub](sub/MEMORY.md)\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "MEMORY.md").write_text("- [leaf](deep.md)\n", encoding="utf-8")
    (tmp_path / "sub" / "deep.md").write_text("z", encoding="utf-8")
    assert sd.scan_orphans(tmp_path) == []


def test_wikilink_reachable_leaf_not_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- [[topic-slug]]\n", encoding="utf-8")
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "topic.md").write_text(
        "---\nname: topic-slug\ndescription: d\n---\nbody\n", encoding="utf-8"
    )
    assert sd.scan_orphans(tmp_path) == []


def test_wikilink_alias_and_anchor_resolve(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- [[topic-slug|подпись]]\n", encoding="utf-8")
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "topic.md").write_text(
        "---\nname: topic-slug\ndescription: d\n---\nbody\n", encoding="utf-8"
    )
    assert sd.scan_orphans(tmp_path) == []


def test_wikilink_unknown_slug_ignored_real_orphan_still_flagged(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- [[nope]]\n", encoding="utf-8")
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "orphan.md").write_text(
        "---\nname: real-orphan\ndescription: d\n---\nbody\n", encoding="utf-8"
    )
    findings = sd.scan_orphans(tmp_path)
    assert len(findings) == 1
    assert findings[0].kind == "orphan-leaf"
    assert findings[0].path == "leaves/orphan.md"


def test_orphan_index_kind_for_unlinked_memory_md(tmp_path):
    (tmp_path / "MEMORY.md").write_text("no links here\n", encoding="utf-8")
    (tmp_path / "island").mkdir()
    (tmp_path / "island" / "MEMORY.md").write_text("stranded sub-index\n", encoding="utf-8")
    findings = sd.scan_orphans(tmp_path)
    kinds = {f.kind for f in findings}
    assert "orphan-index" in kinds


def test_orphans_no_root_index_emits_single_finding(tmp_path):
    (tmp_path / "leaves").mkdir()
    (tmp_path / "leaves" / "a.md").write_text("x", encoding="utf-8")
    (tmp_path / "leaves" / "b.md").write_text("y", encoding="utf-8")
    findings = sd.scan_orphans(tmp_path)
    assert len(findings) == 1
    assert findings[0].kind == "no-root-index"


def test_orphans_missing_root_dir_is_empty(tmp_path):
    assert sd.scan_orphans(tmp_path / "does-not-exist") == []


# ── scan() wiring: all four classes present in a dirty tree, absent in clean ──

def test_scan_includes_new_classes_in_dirty_tree(tmp_path):
    root = tmp_path / "mem"
    (root / "leaves").mkdir(parents=True)
    (root / "MEMORY.md").write_text(
        "- [dup-a](leaves/dup_a.md)\n<!-- [x](leaves/commented.md) -->\n[t](leaves/<slug>.md)\n",
        encoding="utf-8",
    )
    _leaf(root / "leaves" / "dup_a.md", "dup-topic", "identical description tokens here")
    _leaf(root / "leaves" / "dup_b.md", "dup-topic-two", "identical description tokens here")

    settings = tmp_path / "settings.json"
    _write_settings(settings, [str(tmp_path / "gone-hook.py")])

    findings = sd.scan([root], None, settings_paths=[settings], near_dup_threshold=0.6)
    kinds = {f.kind for f in findings}
    assert "broken-hook-registration" in kinds
    assert "near-duplicate" in kinds
    assert "orphan-leaf" in kinds  # dup_b.md is unlinked
    # False-positive shapes suppressed: no dangling-pointer from comment/placeholder.
    assert "dangling-pointer" not in kinds


def test_scan_clean_tree_empty(tmp_path):
    root = tmp_path / "mem"
    (root / "leaves").mkdir(parents=True)
    (root / "MEMORY.md").write_text("- [only](leaves/only.md)\n", encoding="utf-8")
    _leaf(root / "leaves" / "only.md", "sole-topic", "the only leaf, reachable and unique")
    empty_settings = tmp_path / "settings.json"
    empty_settings.write_text("{}", encoding="utf-8")
    findings = sd.scan([root], None, settings_paths=[empty_settings], near_dup_threshold=0.6)
    assert findings == []


# ── scan_crutch_regressions (verify-semantic-gates.py stubbed) ──────────────
#
# Computed live: _load_verify_semantic_gates is monkeypatched onto a fake module
# exposing _load_inventory_module() and find_unguarded_hard_sinks(), and
# _load_claude_md_deferrals onto the deferral table, so these tests depend on
# neither the real tree nor the real CLAUDE_MD_OVERRIDES content.


def _stub_vsg(monkeypatch, deferrals, unguarded_ids):
    fake_vsg = types.SimpleNamespace(
        _load_inventory_module=lambda: object(),
        find_unguarded_hard_sinks=lambda inv, root: (unguarded_ids, {}),
    )
    monkeypatch.setattr(sd, "_load_verify_semantic_gates", lambda repo_root: fake_vsg)
    monkeypatch.setattr(sd, "_load_claude_md_deferrals", lambda repo_root: deferrals)


def _deferred_since(days_ago):
    """A deferred_since literal `days_ago` days in the past — mirrors how
    gen_crutch_registry.py authors the field (a literal date, never a live
    clock read at comparison time in production; here it's the test's own
    fixture input, not something scan_crutch_regressions computes)."""
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - days_ago * 86400))


def test_crutch_defer_overdue_flagged_when_deferred_since_old(tmp_path, monkeypatch):
    _stub_vsg(
        monkeypatch,
        deferrals={
            "eid1": {"file": "CLAUDE.md", "ground": "why deferred", "deferred_since": _deferred_since(100)}
        },
        unguarded_ids=[],
    )
    findings = sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json")
    overdue = [f for f in findings if f.kind == "crutch-defer-overdue"]
    assert len(overdue) == 1
    assert "eid1" in overdue[0].path
    assert "CLAUDE.md" in overdue[0].detail


def test_crutch_defer_horizon_is_a_parameter(tmp_path, monkeypatch):
    _stub_vsg(
        monkeypatch,
        deferrals={"eid1": {"file": "CLAUDE.md", "ground": "g", "deferred_since": _deferred_since(10)}},
        unguarded_ids=[],
    )
    hist = tmp_path / "hist.json"
    assert not sd.scan_crutch_regressions(tmp_path, history_path=hist, defer_horizon_days=90)
    assert sd.scan_crutch_regressions(tmp_path, history_path=hist, defer_horizon_days=5)


def test_crutch_defer_not_flagged_when_deferred_since_recent(tmp_path, monkeypatch):
    _stub_vsg(
        monkeypatch,
        deferrals={
            "eid1": {"file": "CLAUDE.md", "ground": "why deferred", "deferred_since": _deferred_since(0)}
        },
        unguarded_ids=[],
    )
    findings = sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json")
    assert not [f for f in findings if f.kind == "crutch-defer-overdue"]


def test_crutch_defer_not_flagged_when_deferred_since_missing(tmp_path, monkeypatch):
    """Fail-open: a defer entry with no (or unparsable) deferred_since must
    not be flagged, not crash the scanner."""
    _stub_vsg(
        monkeypatch,
        deferrals={"eid1": {"file": "CLAUDE.md", "ground": "why deferred", "deferred_since": None}},
        unguarded_ids=[],
    )
    findings = sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json")
    assert not [f for f in findings if f.kind == "crutch-defer-overdue"]


def test_load_claude_md_deferrals_reads_only_defer_entries_from_the_generator(tmp_path):
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "gen_crutch_registry.py").write_text(
        "CLAUDE_MD_OVERRIDES = {\n"
        "    'kept sentence': ('structural', 'keep', 'why kept'),\n"
        "    'deferred sentence': ('semantic', 'defer', 'why deferred', 'r', '2026-01-02'),\n"
        "}\n",
        encoding="utf-8",
    )
    (scripts_dir / "crutch_registry.toml").write_text("not [valid toml\n", encoding="utf-8")

    deferrals = sd._load_claude_md_deferrals(tmp_path)

    assert [(e["ground"], e["deferred_since"]) for e in deferrals.values()] == [("why deferred", "2026-01-02")]


def test_load_claude_md_deferrals_without_generator_is_empty(tmp_path):
    assert sd._load_claude_md_deferrals(tmp_path) == {}


def test_crutch_registry_drift_flagged_when_unguarded_count_rises(tmp_path, monkeypatch):
    _stub_vsg(monkeypatch, deferrals={}, unguarded_ids=["a", "b", "c"])
    history_path = tmp_path / "hist.json"
    history_path.write_text(json.dumps({"missing_count": 1}), encoding="utf-8")

    findings = sd.scan_crutch_regressions(tmp_path, history_path=history_path)
    drift = [f for f in findings if f.kind == "crutch-registry-drift"]
    assert len(drift) == 1
    assert "1 to 3" in drift[0].detail
    assert json.loads(history_path.read_text(encoding="utf-8"))["missing_count"] == 3


def test_crutch_registry_drift_not_flagged_when_count_falls_or_steady(tmp_path, monkeypatch):
    _stub_vsg(monkeypatch, deferrals={}, unguarded_ids=["a"])
    history_path = tmp_path / "hist.json"
    history_path.write_text(json.dumps({"missing_count": 5}), encoding="utf-8")

    findings = sd.scan_crutch_regressions(tmp_path, history_path=history_path)
    assert not [f for f in findings if f.kind == "crutch-registry-drift"]


def test_crutch_registry_drift_first_run_writes_history_without_flagging(tmp_path, monkeypatch):
    _stub_vsg(monkeypatch, deferrals={}, unguarded_ids=["a", "b"])
    history_path = tmp_path / "hist.json"
    assert not history_path.exists()

    findings = sd.scan_crutch_regressions(tmp_path, history_path=history_path)
    assert not [f for f in findings if f.kind == "crutch-registry-drift"]
    assert json.loads(history_path.read_text(encoding="utf-8"))["missing_count"] == 2


def test_crutch_regressions_without_gate_module_is_empty(tmp_path):
    assert sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json") == []


def test_crutch_regressions_missing_vsg_module_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(sd, "_load_verify_semantic_gates", lambda repo_root: None)
    assert sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json") == []


def _make_broken_vsg(tmp_path):
    """A genuinely broken verify-semantic-gates.py (real syntax error) at the
    real load path scripts/verify-semantic-gates.py — not a stub, so this
    exercises the actual spec/exec_module load in _load_verify_semantic_gates,
    the code should-fix 2 wraps in try/except."""
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "verify-semantic-gates.py").write_text("def broken(:\n", encoding="utf-8")


def test_load_verify_semantic_gates_returns_none_on_syntax_error(tmp_path):
    _make_broken_vsg(tmp_path)
    assert sd._load_verify_semantic_gates(tmp_path) is None


def test_crutch_regressions_survives_broken_verify_semantic_gates(tmp_path):
    _make_broken_vsg(tmp_path)
    assert sd.scan_crutch_regressions(tmp_path, history_path=tmp_path / "hist.json") == []


def test_scan_survives_broken_verify_semantic_gates_alongside_other_scanners(tmp_path):
    """self-diagnose's fail-open contract: a broken verify-semantic-gates.py
    must not take scan() down with it — the other scanners' findings (here,
    oversized-index) must still come back."""
    _make_broken_vsg(tmp_path)
    memory_root = tmp_path / "memory"
    memory_root.mkdir()
    (memory_root / "MEMORY.md").write_text("\n".join(["line"] * 5), encoding="utf-8")

    findings = sd.scan([memory_root], tmp_path, threshold=3, settings_paths=[], scan_hooks=False)
    assert any(f.kind == "oversized-index" for f in findings)
    assert not [f for f in findings if f.kind in ("crutch-defer-overdue", "crutch-registry-drift")]


def test_scan_wires_crutch_regressions_into_repo_root_scan(tmp_path, monkeypatch):
    _stub_vsg(
        monkeypatch,
        deferrals={"eid1": {"file": "CLAUDE.md", "ground": "why", "deferred_since": _deferred_since(100)}},
        unguarded_ids=[],
    )
    monkeypatch.setattr(sd, "_load_lint_prose_length", lambda repo_root: None)
    monkeypatch.setattr(sd, "CRUTCH_REGISTRY_HISTORY_PATH", tmp_path / "hist.json")
    findings = sd.scan([], tmp_path, settings_paths=[], scan_hooks=False)
    assert any(f.kind == "crutch-defer-overdue" for f in findings)


# ── scan_writer_gate_advisories ─────────────────────────────────────────────
#
# The published-text gate records each fail-open to a JSONL sink and then
# allows. Nothing read that sink, so a route the gate could not resolve went on
# passing unresolved publications invisibly. These tests pin the scan that turns
# the sink into a signal, and pin its fail-open behaviour: a scanner that raises
# on its own diagnostics file is worse than one that reports nothing.

def _advisory(kind="UNRESOLVED", shape=7, age_days=0.0):
    when = datetime.now(timezone.utc) - timedelta(days=age_days)
    return json.dumps({
        "kind": kind,
        "shape": shape,
        "command_sha256": "0" * 64,
        "timestamp": when.isoformat(),
    })


def test_writer_gate_advisory_in_window_is_flagged(tmp_path):
    sink = tmp_path / "advisories.jsonl"
    sink.write_text(_advisory() + "\n" + _advisory(shape=4) + "\n", encoding="utf-8")
    findings = sd.scan_writer_gate_advisories(sink=sink)
    assert len(findings) == 1
    assert findings[0].kind == "writer-gate-unresolved"
    assert findings[0].path == str(sink)
    assert "2 publication(s)" in findings[0].detail
    assert "shape 4×1" in findings[0].detail
    assert "shape 7×1" in findings[0].detail


def test_writer_gate_advisory_outside_window_is_not_flagged(tmp_path):
    sink = tmp_path / "advisories.jsonl"
    sink.write_text(_advisory(age_days=30) + "\n", encoding="utf-8")
    assert sd.scan_writer_gate_advisories(sink=sink, window_days=7) == []


def test_writer_gate_only_unresolved_kind_counts(tmp_path):
    """Control: the sink also carries the attachment-judge's fail-open records.
    Those are a different condition and must not inflate this count."""
    sink = tmp_path / "advisories.jsonl"
    sink.write_text(_advisory(kind="ATTACHMENT_JUDGE_FAIL_OPEN") + "\n", encoding="utf-8")
    assert sd.scan_writer_gate_advisories(sink=sink) == []


def test_writer_gate_missing_sink_is_clean(tmp_path):
    assert sd.scan_writer_gate_advisories(sink=tmp_path / "nope.jsonl") == []


def test_writer_gate_unparsable_lines_are_skipped_not_raised(tmp_path):
    sink = tmp_path / "advisories.jsonl"
    sink.write_text(
        "not json at all\n"
        + json.dumps({"kind": "UNRESOLVED", "timestamp": "not-a-timestamp"}) + "\n"
        + json.dumps({"kind": "UNRESOLVED"}) + "\n"
        + "\n"
        + _advisory() + "\n",
        encoding="utf-8",
    )
    findings = sd.scan_writer_gate_advisories(sink=sink)
    assert len(findings) == 1
    assert "1 publication(s)" in findings[0].detail


def test_writer_gate_null_shape_reports_unknown(tmp_path):
    sink = tmp_path / "advisories.jsonl"
    sink.write_text(_advisory(shape=None) + "\n", encoding="utf-8")
    findings = sd.scan_writer_gate_advisories(sink=sink)
    assert "shape unknown×1" in findings[0].detail


def test_scan_can_skip_the_advisory_scan(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(sd, "scan_writer_gate_advisories", lambda: called.append(True) or [])
    sd.scan([], None, scan_hooks=False, scan_advisories=False)
    assert called == []
    sd.scan([], None, scan_hooks=False, scan_advisories=True)
    assert called == [True]


# ── scan_oversized_leaves ───────────────────────────────────────────────────

def _dleaf(schema: str = "difficulty/v1", contexts: int = 1, filler: int = 0) -> str:
    body = "".join(f"### ctx {i}\n\ntext\n\n" for i in range(contexts))
    return (
        f"---\nname: x\ndescription: x\ntype: reference\nschema: {schema}\n---\n\n"
        f"## Difficulty\n\n{'x' * filler}\n\n## Contexts\n\n{body}## Cost\n\n### not a context\n"
    )


def _root_with(tmp_path, text: str, name: str = "big.md"):
    (tmp_path / "leaves" / "experience").mkdir(parents=True)
    (tmp_path / "leaves" / "experience" / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_oversized_leaf_bytes_over(tmp_path):
    root = _root_with(tmp_path, _dleaf(contexts=1, filler=5000))
    f = sd.scan_oversized_leaves(root, max_bytes=2000, max_contexts=50)
    assert [(d.kind, d.path) for d in f] == [("oversized-leaf", "leaves/experience/big.md")]


def test_oversized_leaf_contexts_over(tmp_path):
    root = _root_with(tmp_path, _dleaf(contexts=6))
    f = sd.scan_oversized_leaves(root, max_bytes=10**6, max_contexts=5)
    assert len(f) == 1 and "6 contexts (cap 5)" in f[0].detail
    assert sd.scan_oversized_leaves(root, max_bytes=10**6, max_contexts=6) == []


def test_oversized_leaf_under_(tmp_path):
    root = _root_with(tmp_path, _dleaf(contexts=2, filler=100))
    assert sd.scan_oversized_leaves(root, max_bytes=10**5, max_contexts=5) == []


def test_oversized_leaf_ignores_non_difficulty_(tmp_path):
    root = _root_with(tmp_path, _dleaf(schema="leaf/v1", contexts=9, filler=9000))
    assert sd.scan_oversized_leaves(root, max_bytes=100, max_contexts=1) == []


def test_oversized_leaf_detail_names_split_(tmp_path):
    root = _root_with(tmp_path, _dleaf(filler=5000))
    f = sd.scan_oversized_leaves(root, max_bytes=100, max_contexts=50)
    assert f[0].detail.endswith("action: curator split")


def test_measure_leaf_counts_only_contexts_section_headings():
    size, contexts = sd.measure_leaf(_dleaf(contexts=4))
    assert contexts == 4  # the `### ` under ## Cost is not a context
    assert size == len(_dleaf(contexts=4).encode("utf-8"))


def test_oversized_leaf_wired_into_scan_and_config_reader(tmp_path):
    root = _root_with(tmp_path, _dleaf(filler=5000))
    cfg =tmp_path / "config.md"
    cfg.write_text("| `memory-leaf-max-bytes` | `100` | x |\n", encoding="utf-8")
    assert sd.read_config_int("memory-leaf-max-bytes", 7, cfg) == 100
    assert sd.read_config_int("absent-key", 7, cfg) == 7
    kinds = {d.kind for d in sd.scan([root], None, scan_hooks=False, scan_advisories=False)}
    assert "oversized-leaf" not in kinds  # real config.md caps (74000) are not exceeded
    big = _root_with(tmp_path / "big", _dleaf(filler=80000))
    kinds = {d.kind for d in sd.scan([big], None, scan_hooks=False, scan_advisories=False)}
    assert "oversized-leaf" in kinds


def test_oversized_leaf_calibration_():
    import math
    import statistics

    repo = Path(__file__).resolve().parent.parent.parent
    d = json.loads((repo / "docs/operations/memory-leaf-size-calibration.json").read_text())
    rows = d["leaves"]
    assert len(rows) == d["n_leaves"]

    def fence(values):
        q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
        return math.exp(q3 + 3 * (q3 - q1))

    def log(x):
        return math.log(max(x, 1))

    bytes_fence = fence([log(r["bytes"]) for r in rows])
    ctx_fence = fence([log(r["contexts"]) for r in rows])
    promotion = d["principle_promotion_threshold"]
    max_bytes = math.ceil(round(bytes_fence, 6) / 1000) * 1000
    multiple = math.ceil(round(ctx_fence / promotion, 6))
    assert d["values"] == {
        "memory-leaf-max-bytes": max_bytes,
        "memory-leaf-max-contexts-multiple": multiple,
    }
    cfg = repo / "config.md"
    assert sd.read_config_int("memory-leaf-max-bytes", -1, cfg) == max_bytes
    assert sd.read_config_int("memory-leaf-max-contexts-multiple", -1, cfg) == multiple
    assert sd.read_config_int("principle-promotion-threshold", -1, cfg) == promotion
    assert (sd.OVERSIZED_LEAF_DEFAULT_MAX_BYTES, sd.OVERSIZED_LEAF_DEFAULT_CONTEXTS_MULTIPLE) == (
        max_bytes,
        multiple,
    )

    flagged = [r["bytes"] > max_bytes or r["contexts"] > multiple * promotion for r in rows]
    assert [r["flagged"] for r in rows] == flagged
    assert d["n_flagged"] == sum(flagged) == 1


def test_measure_leaf_ignores_fenced_lines_and_accepts_heading_suffix():
    text = (
        "---\nschema: difficulty/v1\n---\n\n## Contexts (3)\n\n### a\n\n```bash\n## comment\n### fenced\n```\n\n"
        "### b\n\n## Cost\n\n### not a context\n"
    )
    assert sd.measure_leaf(text)[1] == 2


@pytest.mark.parametrize("prefix,fm", [
    ("", 'schema: "difficulty/v1"'),
    ("", "schema: difficulty/v1  # note"),
    ("﻿", "schema: difficulty/v1"),
])
def test_is_difficulty_leaf_tolerates_quotes_comment_and_bom(prefix, fm):
    assert sd.is_difficulty_leaf(f"{prefix}---\n{fm}\n---\n")


def test_is_difficulty_leaf_rejects_other_schemas():
    assert not sd.is_difficulty_leaf("---\nschema: difficulty/v10\n---\n")
    assert not sd.is_difficulty_leaf("---\nschema: leaf/v1\n---\n")


def test_parse_config_int_matches_the_key_cell_only():
    cfg = (
        "| `other-key` | `5` | mentions `wanted-key` in prose |\n"
        "| `wanted-key` | `7` | meaning |\n"
    )
    assert sd.parse_config_int(cfg, "wanted-key") == 7
    assert sd.parse_config_int(cfg, "absent") is None


def test_default_caps_come_from_the_real_config_and_decide_the_boundary(tmp_path):
    cap_b = sd.read_config_int("memory-leaf-max-bytes", -1)
    multiple = sd.read_config_int("memory-leaf-max-contexts-multiple", -1)
    promotion = sd.read_config_int("principle-promotion-threshold", -1)
    cap_c = multiple * promotion
    assert (cap_b, multiple) == (74000, 27)

    at_cap = _root_with(tmp_path / "a", _dleaf(contexts=cap_c))
    over_ctx = _root_with(tmp_path / "b", _dleaf(contexts=cap_c + 1))
    assert sd.scan_oversized_leaves(at_cap) == []
    assert len(sd.scan_oversized_leaves(over_ctx)) == 1

    base = len(_dleaf(contexts=1).encode("utf-8"))
    just_under = _root_with(tmp_path / "c", _dleaf(contexts=1, filler=cap_b - base))
    just_over = _root_with(tmp_path / "d", _dleaf(contexts=1, filler=cap_b - base + 1))
    assert sd.scan_oversized_leaves(just_under) == []
    assert len(sd.scan_oversized_leaves(just_over)) == 1


# ── scan_resource_estimate_drift ─────────────────────────────────────────────

def _drift_row(task_id, kind, ts):
    return {"task_id": task_id, "stage": 1, "kind": kind, "ts": ts,
            "under": [{"class": "file", "text": f"/tmp/{task_id} (write)"}]}


def _drift_config(tmp_path, window_days):
    config = tmp_path / "config.md"
    config.write_text(
        "| `resource-estimate-drift-repeat` | `2` | test |\n"
        f"| `resource-estimate-drift-window-days` | `{window_days}` | test |\n",
        encoding="utf-8")
    return config


def test_drift_rows_outside_window_stop_counting(tmp_path):
    """The ledger is append-only; counting every row kept the finding firing
    forever, even after the flagged skill was fixed — the old rows never
    leave the file, so only a window lets the finding decay."""
    fresh = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(
        json.dumps(r) + "\n" for r in [
            _drift_row("old-1", "developer", "2020-01-01T00:00:00+0300"),
            _drift_row("old-2", "developer", "2020-01-02T00:00:00+0300"),
            _drift_row("fresh-1", "tech-writer", fresh),
            _drift_row("fresh-2", "tech-writer", fresh),
        ]), encoding="utf-8")

    findings = sd.scan_resource_estimate_drift(ledger, _drift_config(tmp_path, 30))

    assert [f.path for f in findings] == ["skills/specializations/tech-writer/SKILL.md"]


def test_drift_window_disabled_counts_all_rows(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(
        json.dumps(r) + "\n" for r in [
            _drift_row("old-1", "developer", "2020-01-01T00:00:00+0300"),
            _drift_row("old-2", "developer", "2020-01-02T00:00:00+0300"),
        ]), encoding="utf-8")

    findings = sd.scan_resource_estimate_drift(ledger, _drift_config(tmp_path, 0))

    assert [f.path for f in findings] == ["skills/specializations/developer/SKILL.md"]


def test_drift_row_with_unparseable_ts_stays_counted(tmp_path):
    """Fail toward firing: a torn ts must not silence a real under-estimate."""
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("".join(
        json.dumps(r) + "\n" for r in [
            _drift_row("bad-1", "developer", "not-a-ts"),
            _drift_row("bad-2", "developer", ""),
        ]), encoding="utf-8")

    assert [f.path for f in sd.scan_resource_estimate_drift(
        ledger, _drift_config(tmp_path, 30))] == [
        "skills/specializations/developer/SKILL.md"]
