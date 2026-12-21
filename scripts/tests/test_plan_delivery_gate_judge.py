"""Reserved markers request a specific gate. For an unmarked question at
PLAN_READY the classifier still decides whether approval checks apply.
Exercise YES, NO, absent and timed-out classifiers without depending on one
for evidence of delivery.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from agentctl import delivery as delivery_mod
from conftest import path_without_model_cli
from lib import judge_ledger

from test_plan_delivery_gate_presentation import (
    HOOK,
    MARKER,
    RENDERING,
    _is_deny,
    _stamp,
    ask_payload,
    make_receipt,
    text_only_entry,
    user_prompt_entry,
    write_full_state,
    write_transcript,
)


def _ledger_path(config_dir: Path) -> Path:
    """Every test here gets its own config_dir (tmp_path), so keying the
    ledger file off it isolates one test's records from the next without a
    separate fixture -- same per-test isolation the suite-wide
    _isolate_judge_ledger autouse fixture gives in-process callers, applied
    here to a subprocess that does not inherit that fixture's monkeypatched
    env at all (env= below is a full replacement, not additive)."""
    return config_dir / "_ledger.jsonl"


def _ledger_records(config_dir: Path) -> list[dict]:
    return judge_ledger.read_records(_ledger_path(config_dir))


def _run_hook(payload: dict, config_dir: Path, *, bin_dir: Path | None) -> subprocess.CompletedProcess:
    """Like test_plan_delivery_gate_presentation.run_hook, but the caller
    controls what (if anything) PATH exposes as `claude` -- bin_dir=None
    reproduces the pre-Stage-8 default (no claude on PATH at all)."""
    leading = (str(bin_dir),) if bin_dir is not None else ()
    env = {
        "PATH": path_without_model_cli(*leading), "HOME": str(config_dir), "CLAUDE_CONFIG_DIR": str(config_dir),
        "AGENTCTL_JUDGE_LEDGER": str(_ledger_path(config_dir)),
    }
    return subprocess.run(
        [sys.executable, str(HOOK)], input=json.dumps(payload),
        capture_output=True, text=True, env=env,
    )


def _write_stub(bin_dir: Path, answer: str) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "claude"
    stub.write_text(f"#!/bin/sh\necho {answer}\n")
    stub.chmod(0o755)


def run_hook_answering(payload: dict, config_dir: Path, answer: str) -> subprocess.CompletedProcess:
    bin_dir = config_dir / "_fakebin"
    _write_stub(bin_dir, answer)
    return _run_hook(payload, config_dir, bin_dir=bin_dir)


def run_hook_no_claude(payload: dict, config_dir: Path) -> subprocess.CompletedProcess:
    return _run_hook(payload, config_dir, bin_dir=None)


# (a) an unrelated ask at PLAN_READY is allowed -------------------------------

def test_unrelated_ask_is_allowed_where_an_approval_ask_would_be_denied(tmp_path):
    # An unmarked, unrelated question passes even with no delivered essence.
    # The second boundary at 110 is what puts the submission (100) in an
    # earlier turn, so the same-turn check upstream cannot be what allows or
    # denies here.
    write_full_state(tmp_path, "u1", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(90.0), user_prompt_entry(110.0)])
    proc = run_hook_answering(ask_payload("u1", t, with_marker=False, question="Which color?"), tmp_path, "NO")
    assert not _is_deny(proc)
    assert _stamp(tmp_path, "u1") is None


def test_unrelated_ask_still_certifies_a_delivery_it_observed(tmp_path):
    # The other half of the same boundary: the classifier governs the DENY
    # verdict and NOTHING else. What the transcript shows -- the registered
    # rendering, landed after the receipt registered it -- has nothing to do
    # with which ask is in flight, so the certificate is issued here exactly as
    # it is for an ask judged YES (test_identified_approval_ask_with_verified_
    # delivery_stamps).
    write_full_state(tmp_path, "u2", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])
    proc = run_hook_answering(ask_payload("u2", t, with_marker=False, question="Which color?"), tmp_path, "NO")
    assert not _is_deny(proc)
    stamp = _stamp(tmp_path, "u2")
    assert stamp is not None
    assert stamp.source == delivery_mod.SOURCE_HOOK


# (b) an identified approval ask still fails every structural check ----------

def test_identified_approval_ask_same_turn_still_denies(tmp_path):
    write_full_state(tmp_path, "b1", plan_submitted_ts=105.0, last_user_prompt_ts=100.0,
                      plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(100.0)])  # no later boundary
    proc = run_hook_answering(ask_payload("b1", t), tmp_path, "YES")
    assert _is_deny(proc)
    assert "same" in json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def test_identified_approval_ask_no_receipt_still_denies(tmp_path):
    write_full_state(tmp_path, "b2", plan_presentations=[])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(90.0), text_only_entry(105.0, RENDERING), user_prompt_entry(110.0)])
    proc = run_hook_answering(ask_payload("b2", t), tmp_path, "YES")
    assert _is_deny(proc)
    assert "present-plan" in json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def test_identified_approval_ask_no_marker_still_denies(tmp_path):
    write_full_state(tmp_path, "b3", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(90.0), text_only_entry(105.0, RENDERING), user_prompt_entry(110.0)])
    proc = run_hook_answering(ask_payload("b3", t, with_marker=False), tmp_path, "YES")
    assert _is_deny(proc)
    assert MARKER in json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def test_identified_approval_ask_never_delivered_still_denies(tmp_path):
    write_full_state(tmp_path, "b4", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(90.0)])  # no assistant text at all
    proc = run_hook_answering(ask_payload("b4", t), tmp_path, "YES")
    assert _is_deny(proc)
    assert _stamp(tmp_path, "b4") is None


# (c) an absent runner allows, and still certifies what it saw ----------------

def test_absent_claude_binary_allows_and_still_certifies_the_delivery(tmp_path):
    # The measured failure this fix removes. With no `claude` reachable,
    # subprocess_runner raises inside the classifier, which fails open to "not
    # the approval ask" -- exactly what a judge TIMEOUT does on a live session.
    # The allow is correct; withholding the stamp was not. Receipt, marker and
    # a genuine delivery are all present and all observed without asking the
    # classifier anything, so the certificate must be issued: without it
    # `agentctl approve` goes on to refuse a delivery that did happen.
    write_full_state(tmp_path, "c1", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])
    proc = run_hook_no_claude(ask_payload("c1", t, with_marker=False), tmp_path)
    assert proc.returncode == 0
    assert not _is_deny(proc)
    stamp = _stamp(tmp_path, "c1")
    assert stamp is not None
    assert stamp.source == delivery_mod.SOURCE_HOOK


def test_absent_claude_binary_certifies_nothing_when_nothing_landed(tmp_path):
    # The guard on the test above: an unreachable classifier does not turn the
    # allow itself into proof. Same absent runner, same receipt, and a
    # transcript whose turns are all boundaries -- the rendering never landed.
    write_full_state(tmp_path, "c2", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(90.0), user_prompt_entry(110.0)])
    proc = run_hook_no_claude(ask_payload("c2", t, with_marker=False), tmp_path)
    assert proc.returncode == 0
    assert not _is_deny(proc)
    assert _stamp(tmp_path, "c2") is None


# (d) a judged approval ask with a verified delivery does stamp --------------

def test_identified_approval_ask_with_verified_delivery_stamps(tmp_path):
    write_full_state(tmp_path, "d1", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])
    proc = run_hook_answering(ask_payload("d1", t), tmp_path, "YES")
    assert proc.returncode == 0
    assert not _is_deny(proc)
    stamp = _stamp(tmp_path, "d1")
    assert stamp is not None
    assert stamp.source == delivery_mod.SOURCE_HOOK


# (e) the ledger records a judged invocation, and stays silent on one that
#     never reached the classifier -----------------------------------------

def test_judged_invocation_writes_entered_and_decided_for_approval_ask(tmp_path):
    """Same golden path as test_identified_approval_ask_with_verified_delivery_
    stamps -- node PLAN_READY, an active presentation -- but the assertion is
    on the ledger this Stage 8 pass adds, not on the hook's stdout/stamp."""
    write_full_state(tmp_path, "e1", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])
    proc = run_hook_answering(ask_payload("e1", t, with_marker=False), tmp_path, "YES")
    assert proc.returncode == 0

    records = _ledger_records(tmp_path)
    entered = [r for r in records if r["kind"] == "entered" and r["judge"] == "approval_ask"]
    decided = [r for r in records if r["kind"] == "decided" and r["judge"] == "approval_ask"]
    assert len(entered) == 1
    assert entered[0]["prefilter_fired"] is True
    assert len(decided) == 1
    assert decided[0]["stage"] == "call"
    assert decided[0]["verdict"] is True
    assert decided[0]["reason"] == ""


def test_non_judged_invocation_writes_no_approval_ask_records(tmp_path):
    """A node other than PLAN_READY never reaches the classifier at all --
    decide() returns "allow" before the judge branch, mirroring
    gate_decision's own node != GATED_NODE early return. No claude stub is on
    PATH here on purpose: reaching the classifier at all would make this test
    depend on the stub instead of proving the call was skipped."""
    write_full_state(tmp_path, "e2", node="EXECUTING", approval_passed=True,
                      plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])
    proc = run_hook_no_claude(ask_payload("e2", t), tmp_path)
    assert proc.returncode == 0
    assert not _is_deny(proc)

    records = _ledger_records(tmp_path)
    assert [r for r in records if r.get("judge") == "approval_ask"] == []


# (f) a same-turn ask skips the classifier entirely ---------------------------

def test_same_turn_ask_skips_the_classifier_entirely(tmp_path):
    """decide()'s own same-turn early-out (mirroring gate_decision's, which
    denies on this before it ever looks at is_approval_ask) must stop the
    judge branch from running at all -- not merely let gate_decision's deny
    discard a verdict the judge already spent time computing. No claude stub
    is on PATH here on purpose: if the skip regressed, decide() would either
    need a stub to answer or fail loudly trying to invoke one, so the
    classifier's total absence from the ledger is the proof the call was
    skipped, not merely that it happened to run and lose."""
    write_full_state(tmp_path, "f1", plan_submitted_ts=105.0, last_user_prompt_ts=100.0,
                      plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(100.0)])  # no later boundary
    proc = run_hook_no_claude(ask_payload("f1", t), tmp_path)
    assert proc.returncode == 0
    assert _is_deny(proc)
    assert "same" in json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecisionReason"]

    records = _ledger_records(tmp_path)
    assert [r for r in records if r.get("judge") == "approval_ask"] == []


# (g) the whole-invocation judge budget --------------------------------------
#
# Driven in-process (unlike (a)-(f) above): a subprocess test has no cheap way
# to control time.monotonic() readings, and the budget path is a timing
# decision, not a text/state one. Mirrors test_deferring_disposition_gate.py's
# _FakeTime convention exactly.

class _FakeTime:
    """Stand-in for the hook's module-level `time` import: `.monotonic()`
    returns values from `sequence` in call order (holding the last value once
    exhausted), so the budget test below is deterministic and instant -- it
    never actually sleeps for 13s."""

    def __init__(self, sequence):
        self._values = list(sequence)
        self._i = 0

    def monotonic(self):
        value = self._values[self._i]
        if self._i < len(self._values) - 1:
            self._i += 1
        return value


def _load_module_fresh():
    spec = importlib.util.spec_from_file_location("hook_plan_delivery_gate_budget", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_budget_exhausted_before_the_call_fails_open_and_logs_stage_budget(tmp_path, monkeypatch):
    """Finding 1's fix: decide() opens its JudgeBudget as the very first
    statement, so a deadline already spent by the time remaining_and_timeout
    is read must skip the judge call and record the fail-open outcome as
    stage="budget" -- not attempt a doomed call. Same golden-path fixture as
    test_judged_invocation_writes_entered_and_decided_for_approval_ask (node
    PLAN_READY, an active presentation with a fired prefilter), but with the
    module's own `time` replaced by a clock that has already spent the whole
    13s budget by the time the budget object takes its first reading."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    # The suite-wide _plan_presentation_gate_off_by_default autouse fixture sets
    # AGENTCTL_PLAN_PRESENTATION=0; subprocess tests in this file never inherit
    # it (their env= is a full replacement), but this test calls decide() in the
    # same process, so it must re-enable the gate explicitly -- same accommodation
    # test_plan_presentation.py makes for the same reason.
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")
    write_full_state(tmp_path, "g1", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [
        user_prompt_entry(90.0),
        text_only_entry(105.0, RENDERING),
        user_prompt_entry(110.0),
    ])

    mod = _load_module_fresh()
    # deadline reading -> 0.0 (deadline = 13.0); remaining_and_timeout's single
    # reading -> 20.0 (remaining = -7.0, well under the 11s floor).
    monkeypatch.setattr(mod, "time", _FakeTime([0.0, 20.0]))

    decision, reason, sp, receipt = mod.decide(ask_payload("g1", t, with_marker=False))
    assert decision == "allow"
    assert reason == ""
    # The fail-open allow carries the certificate, because the delivery was
    # observed before the budget question ever arose -- an exhausted budget
    # costs us the CLASSIFICATION, not the observation. The unobserved case is
    # covered by test_absent_claude_binary_certifies_nothing_when_nothing_landed.
    assert receipt is not None

    records = judge_ledger.read_records()
    entered = [r for r in records if r["kind"] == "entered" and r["judge"] == "approval_ask"]
    decided = [r for r in records if r["kind"] == "decided" and r["judge"] == "approval_ask"]
    assert len(entered) == 1
    assert len(decided) == 1
    assert decided[0]["stage"] == "budget"
    assert decided[0]["verdict"] is False


def test_marked_ask_needs_proof_even_when_model_disagrees_or_is_absent(tmp_path):
    write_full_state(tmp_path, "det", plan_presentations=[make_receipt(RENDERING, presented_ts=100.0)])
    t = write_transcript(tmp_path / "t.jsonl", [user_prompt_entry(110.0)])
    payload = ask_payload("det", t)
    assert _is_deny(run_hook_answering(payload, tmp_path, "NO"))
    assert _is_deny(run_hook_no_claude(payload, tmp_path))
    assert _stamp(tmp_path, "det") is None
    assert not [r for r in _ledger_records(tmp_path) if r.get("judge") == "approval_ask"]
