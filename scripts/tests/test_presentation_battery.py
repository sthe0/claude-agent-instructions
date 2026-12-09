"""The planview-redesign integration battery (stage 5, R5(a)-(d)): the whole
new presentation surface proven together on synthesized fixtures — a wide
plan whose mandated blocks alone exceed the 64 KiB inline cap rounds trip
through manifest pointers, the full-kind path is unchanged on a small plan,
and the r45e-class wide plan is presented AND approved through manifests end
to end with the premise plugin armed. The wide fixture is generated here, in
the test: no real session's plan content is committed (K1)."""
from __future__ import annotations

import hashlib
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli
from agentctl.plan import load_plan
from agentctl.render import render_plan_grants
from agentctl.state import PLAN_PRESENTATION_KIND_ESSENCE, PLAN_PRESENTATION_KIND_FULL
from conftest import declare_venue
from test_manifest_approve_gate import (
    _cover, _present, _rendering, _receipt, _to_plan_ready,
    armed_presentation, channel, delivery_home, home_store, ns,
)

WIDE_STAGE_COUNT = 44
RULES_PER_STAGE = 20
INLINE_CAP = 64 * 1024


def _wide_plan_text() -> str:
    """A synthesized 40+-stage plan whose mandated blocks exceed the 64 KiB
    inline cap: every stage declares a wide set of simple allow rules, so the
    compact grants projection and the grants manifest alone pass the cap."""
    stages = []
    for i in range(1, WIDE_STAGE_COUNT + 1):
        allow = ",\n  ".join(
            f'"Bash(python3 scripts/tests/wide-fixture/stage-{i:02d}/'
            f'check-{k:02d}-synthesized-battery-probe.py:*)"'
            for k in range(RULES_PER_STAGE)
        )
        stages.append(
            f"\n[[stage]]\n"
            f"index = {i}\n"
            f'title = "Wide fixture stage {i}"\n'
            f'executor = "in_thread"\n'
            f'expected_result_image = "stage {i} probe green"\n'
            f"criterion_type = \"measurable\"\n"
            f'done_criterion = "pytest green for the stage {i} probe"\n'
            f'means = "cap-run"\n'
            f'method = "run the synthesized stage {i} probe"\n'
            f'procedure = "(1) run the stage {i} probe (2) record the result"\n'
            f"depends_on = []\n"
            f"\n[stage.grants]\n"
            f"allow = [\n  {allow},\n]\n"
        )
    return (
        "[meta]\n"
        'weight_class = "small_change"\n'
        'task_id = "wide-battery-fixture"\n'
        'goal = "Exercise the pointer-form presentation past the inline cap"\n'
        'done_criterion = "presentation battery green"\n'
        'criterion_type = "measurable"\n'
        + "".join(stages)
    )


def _wide_plan(tmp_path) -> str:
    plans = tmp_path / "plans"
    plans.mkdir(exist_ok=True)
    plan = plans / "wide-battery.toml"
    plan.write_text(declare_venue(_wide_plan_text(), tmp_path), encoding="utf-8")
    return str(plan)


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")


def test_wide_plan_manifest_roundtrip(store, tmp_path, gate_on):
    """R5(a): a plan whose mandated blocks alone exceed the 64 KiB inline cap —
    unpresentable in the old verbatim form — round trips through the pointer
    form: manifest files carry the bytes, the essence carries the pointers."""
    plan = _wide_plan(tmp_path)
    _to_plan_ready(store, "bat1", plan)
    doc = load_plan(plan)
    compact = render_plan_grants(doc, fmt="compact")
    assert len(doc.stages) >= 40
    assert len(compact.encode("utf-8")) > INLINE_CAP, \
        "fixture must exceed the inline cap through its mandated blocks alone"

    # the old form could not present this plan: a full-kind rendering that
    # carries the blocks is refused by the unchanged 64 KiB full-kind cap
    full_text = (f"[stage {s.index}] {s.title}\nbody\n" for s in doc.stages)
    rendering = _rendering(tmp_path, "\n".join(full_text) + "\n"
                           + render_plan_grants(doc, fmt="full").strip(),
                           "bat1-full.txt")
    d = cli.cmd_present_plan(
        ns(session="bat1", kind=PLAN_PRESENTATION_KIND_FULL, rendering_file=rendering,
           emit_skeleton=False), store=store)
    assert d.ok is False and "cap" in d.detail

    # the pointer essence stamps: refusal hands the lines back, paste, stamp
    rendering = _rendering(tmp_path, "Wide plan essence.", "bat1.txt")
    d = _present(store, "bat1", rendering)
    assert d.ok is True, d.detail
    receipt = _receipt(store, "bat1")
    assert receipt.manifests, "the wide plan must take the pointer form"
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    assert grants["count"] == len(doc.stages)
    on_disk = Path(grants["path"]).read_bytes()
    assert len(on_disk) > INLINE_CAP, "the manifest carries the blocks the cap refused"
    assert hashlib.sha256(on_disk).hexdigest() == grants["sha256"]
    assert len(receipt.rendering_text.encode("utf-8")) < INLINE_CAP, \
        "the essence itself stays under the old inline cap"

    # re-presenting the same plan version regenerates byte-identical manifests
    for m in receipt.manifests:
        Path(m["path"]).unlink()
    rendering2 = _rendering(tmp_path, "Wide plan essence, re-presented.", "bat1-2.txt")
    d = _present(store, "bat1", rendering2)
    assert d.ok is True, d.detail
    receipt2 = _receipt(store, "bat1")
    grants2 = next(m for m in receipt2.manifests if m["kind"] == "grants")
    assert grants2["sha256"] == grants["sha256"]
    assert Path(grants2["path"]).read_bytes() == on_disk


def test_small_plan_full_rendering_unchanged(store, fixtures_dir, tmp_path, gate_on):
    """R5(c): the full-kind path is untouched by the pointer form — a small
    plan presents full with stage anchors plus the inline full grants block,
    exactly as before the redesign."""
    from test_manifest_approve_gate import _declared_venue_plan

    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "bat2", plan)
    doc = load_plan(plan)
    rendering = _rendering(
        tmp_path,
        "\n".join(f"[stage {s.index}] {s.title}\nbody{s.index}" for s in doc.stages)
        + "\n\n" + render_plan_grants(doc, fmt="full").strip(),
        "bat2.txt",
    )
    d = cli.cmd_present_plan(
        ns(session="bat2", kind=PLAN_PRESENTATION_KIND_FULL, rendering_file=rendering,
           emit_skeleton=False), store=store)
    assert d.ok is True, d.detail
    assert d.detail == (
        "presentation receipt recorded (kind=full); emit this exact rendering "
        "as the turn's FINAL text message so the delivery hook can verify it "
        "actually reached the user"
    )
    receipt = [p for p in store.load("bat2").plan_presentations][-1]
    assert receipt.kind == PLAN_PRESENTATION_KIND_FULL
    assert receipt.manifests is None, "the full kind never takes the pointer form"


def test_r45e_class_presented_and_approved_through_manifests(home_store, tmp_path,
                                                              armed_presentation,
                                                              channel):
    """R5(d): the r45e-class wide plan end to end — presented through manifest
    pointers with the premise plugin armed, then approved, the approve-side
    containment verifying every pointer against current state."""
    plan = _wide_plan(tmp_path)
    _to_plan_ready(home_store, "bat3", plan)
    _cover(home_store, "bat3", id="O1", element="the order this wide plan answers")
    rendering = _rendering(tmp_path, "Wide plan essence, for approval.", "bat3.txt")
    d = _present(home_store, "bat3", rendering)
    assert d.ok is True, d.detail
    receipt = _receipt(home_store, "bat3")
    assert receipt.manifests
    doc = load_plan(plan)
    assert {"grants", "coverage"} <= {m["kind"] for m in receipt.manifests}
    assert {m["kind"] for m in receipt.manifests} <= {"grants", "coverage",
                                                      "generalizations", "overrides"}
    for m in receipt.manifests:
        assert hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest() == m["sha256"]
        assert f"sha256={m['sha256']}" in receipt.rendering_text
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    assert len(Path(grants["path"]).read_bytes()) > INLINE_CAP
    assert len(receipt.rendering_text.encode("utf-8")) < INLINE_CAP

    d = cli.cmd_approve(ns(session="bat3", by="user"), store=home_store)
    assert d.ok is True, d.detail
