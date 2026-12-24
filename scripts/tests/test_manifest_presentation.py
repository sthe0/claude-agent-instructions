"""Tests for the pointer-form presentation (planview redesign stage 2): the four
engine-generated blocks leave the essence for hash-bound manifest files under
the session's evidence area, one locale-neutral pointer line each plus one
stage-floor line per stage; regenerate-and-compare at stamp; locale threading
recorded on the receipt; the verbatim opt-out keeps the inline blocks."""
from __future__ import annotations

import hashlib
import os
import re
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, presentation_manifests
from agentctl.plan import load_plan
from agentctl.premise import OrderElement, render_coverage_block
from agentctl.render import render_plan_grants, render_grants_manifest
from agentctl.grounding_gate import overrides_block
from agentctl.state import PlanPresentation
from conftest import declare_venue, venue_plan


def ns(**kw) -> Namespace:
    return Namespace(**kw)


@pytest.fixture
def gate_on(monkeypatch):
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")


def _to_plan_ready(store, sid, plan) -> None:
    cli.cmd_start(
        ns(session=sid, task="demo", goal="", done_criterion="",
           criterion_type="measurable", recursion_depth=0),
        store=store,
    )
    cli.cmd_classify(
        ns(session=sid, chat=False, changed_lines=200, files=5, wall_clock_min=60,
           tracker_key=None, architectural=True, external_effect=False,
           new_dependency=False, public_api_change=False),
        store=store,
    )
    state = store.load(sid)
    state.order_agreement_armed = False
    state.order_agreement_exemption = ""
    store.save(state)
    cli.cmd_plan(ns(session=sid), store=store)
    cli.cmd_submit_plan(ns(session=sid, plan=plan), store=store)


def _declared_venue_plan(fixtures_dir, tmp_path) -> str:
    return str(venue_plan(fixtures_dir / "plan_two_stage.toml",
                          tmp_path / "declared-venue", tmp_path))


def _rendering(tmp_path, text, name="rendering.txt") -> str:
    p = tmp_path / name
    p.write_text(text + "\n", encoding="utf-8")
    return str(p)


def _present(store, sid, rendering, **extra):
    """Present an essence the way the coordinator does under the pointer form:
    a rendering missing the pointer/floor lines is refused once with the lines
    handed back verbatim; pasting them in and re-running stamps."""
    d = None
    for _ in range(3):
        d = cli.cmd_present_plan(
            ns(session=sid, kind="essence", rendering_file=rendering,
               emit_skeleton=False, **extra),
            store=store,
        )
        if d.ok:
            return d
        data = d.data or {}
        lines = list(data.get("pointer_lines") or []) + list(data.get("floor_lines") or [])
        if not lines:
            return d
        p = Path(rendering)
        p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n"
                     + "\n".join(lines) + "\n", encoding="utf-8")
    return d


def _receipt(store, sid) -> PlanPresentation:
    return [p for p in store.load(sid).plan_presentations if p.kind == "essence"][-1]


def _evidence_root() -> Path:
    return Path(os.environ["AGENTCTL_EVIDENCE_ROOT"])


def _presented(store, fixtures_dir, tmp_path, sid, **extra):
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, sid, plan)
    rendering = _rendering(tmp_path, "Summary of the plan.", f"{sid}.txt")
    d = _present(store, sid, rendering, **extra)
    assert d.ok is True
    return plan, rendering, _receipt(store, sid)


# --- the pointer lines and their binding ----------------------------------------


def test_pointer_lines_carry_path_sha256_and_counts(store, fixtures_dir, tmp_path, gate_on):
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp1")
    assert receipt.manifests, "pointer-form receipt must bind manifests"
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    assert len(grants["sha256"]) == 64 and int(grants["sha256"], 16) >= 0
    doc = load_plan(plan)
    assert grants["count"] == len(doc.stages)
    # every binding's bytes on disk hash to the stated sha256
    for m in receipt.manifests:
        assert hashlib.sha256(Path(m["path"]).read_bytes()).hexdigest() == m["sha256"]
        assert f"[manifest] kind={m['kind']} path={m['path']} " \
               f"sha256={m['sha256']} count={m['count']}" in receipt.rendering_text


def test_stamp_refuses_manifest_hash_mismatch(store, fixtures_dir, tmp_path, gate_on,
                                              monkeypatch):
    """A concurrent writer between the manifest write and the read-back rehash
    (stood in for by a monkeypatched _write_bytes) must refuse the stamp."""
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp2")
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    Path(grants["path"]).unlink()
    monkeypatch.setattr(
        presentation_manifests, "_write_bytes",
        lambda path, data: path.write_bytes(data + b"concurrent-writer junk"))

    plan2 = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "mp2b", plan2)
    rendering2 = _rendering(tmp_path, "Second essence.", "mp2b.txt")
    d = _present(store, "mp2b", rendering2)
    assert d.ok is False
    assert "does not hash" in d.detail
    assert [p.kind for p in store.load("mp2b").plan_presentations] == []


def test_stamp_refuses_stale_manifest_content(store, fixtures_dir, tmp_path, gate_on):
    """A manifest file whose bytes are not the block regenerated for THIS plan
    version (stale or tampered) is never silently overwritten and stamped —
    re-presenting the SAME session after tampering must refuse."""
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp3")
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    Path(grants["path"]).write_text("stale content from an older rendering\n",
                                    encoding="utf-8")
    rendering2 = _rendering(tmp_path, "Second essence, same plan.", "mp3-2.txt")
    d = _present(store, "mp3", rendering2)
    assert d.ok is False
    assert "does not equal the block regenerated" in d.detail
    assert len(store.load("mp3").plan_presentations) == 1  # nothing new stamped


def test_manifest_bytes_deterministic_over_inputs(store, fixtures_dir, tmp_path, gate_on):
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp4")
    state = store.load("mp4")
    doc = load_plan(plan)
    plan_sha = hashlib.sha256(Path(plan).read_bytes()).hexdigest()
    first, _ = presentation_manifests.compose_manifests(
        state, state.plugins.get("premise"), doc, locale="en", plan_sha256=plan_sha)
    second, _ = presentation_manifests.compose_manifests(
        state, state.plugins.get("premise"), doc, locale="en", plan_sha256=plan_sha)
    assert [e["text"] for e in first] == [e["text"] for e in second]
    for entry in first:
        if entry["kind"] == "grants":
            assert "remote_head=" in entry["text"]
    # the composed bytes are exactly what is on disk for the same plan version
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    composed = next(e["text"] for e in first if e["kind"] == "grants")
    assert Path(grants["path"]).read_text(encoding="utf-8") == composed


def test_remote_head_move_makes_new_presentation(store, fixtures_dir, tmp_path, gate_on,
                                                 monkeypatch):
    from agentctl import render

    monkeypatch.setattr(render, "_remote_head_for", lambda doc, venue=None: "head-a")
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp5")
    assert receipt.remote_head == "head-a"
    sha_a = next(m["sha256"] for m in receipt.manifests if m["kind"] == "grants")

    monkeypatch.setattr(render, "_remote_head_for", lambda doc, venue=None: "head-b")
    plan2 = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "mp5b", plan2)
    rendering2 = _rendering(tmp_path, "Second essence.", "mp5b.txt")
    d = _present(store, "mp5b", rendering2)
    assert d.ok is True
    receipt_b = _receipt(store, "mp5b")
    assert receipt_b.remote_head == "head-b"
    sha_b = next(m["sha256"] for m in receipt_b.manifests if m["kind"] == "grants")
    assert sha_a != sha_b, "a moved head must bind new manifest bytes"


def test_generators_localize_labels_only(fixtures_dir, tmp_path):
    doc = load_plan(_declared_venue_plan(fixtures_dir, tmp_path))
    en = render_plan_grants(doc, fmt="compact")
    assert render_plan_grants(doc, fmt="compact", locale="en") == en
    ru = render_plan_grants(doc, fmt="compact", locale="ru")
    assert ru != en
    # every machine token — rule, DR-provenance tag, stage index — identical
    # (DR-O is the one this fixture actually derives, from output_artifacts)
    assert "DR-O=" in en and "DR-O=" in ru
    for rule in ("DR-O=", "DR-E=", "DR-V="):
        assert en.count(rule) == ru.count(rule)
    assert "[stage 1]" not in en  # compact form names stages inline; indexes stay
    for index in ("1", "2"):
        assert f"({index})" in ru or f" {index} " in ru or f"Stage {index}" in en

    elements = [OrderElement(id="r1", element="do the thing", disposition="covered", stage=1)]
    cov_en = render_coverage_block(elements, 1)
    cov_ru = render_coverage_block(elements, 1, locale="ru")
    assert cov_en != cov_ru
    assert "do the thing" in cov_en and "do the thing" in cov_ru
    assert "-> stage 1" in cov_en.splitlines()[1] and "шаг 1" in cov_ru.splitlines()[1]

    ov_en, ov_ru = overrides_block(doc), overrides_block(doc, locale="ru")
    assert ov_en != ov_ru
    assert overrides_block(doc, locale="unknown") == ov_en  # unknown collapses to en


def test_receipt_records_presenting_locale_default_en(store, fixtures_dir, tmp_path, gate_on):
    _, _, receipt = _presented(store, fixtures_dir, tmp_path, "mp7")
    assert receipt.locale == "en"  # no --locale: collapses to en, never refuses
    _, _, receipt_ru = _presented(store, fixtures_dir, tmp_path, "mp7b", locale="ru")
    assert receipt_ru.locale == "ru"
    _, _, receipt_xx = _presented(store, fixtures_dir, tmp_path, "mp7c", locale="xx")
    assert receipt_xx.locale == "en"


def _floor_fingerprint(s) -> str:
    kind = "verify_command" if s.criterion.verify_command else "done_criterion"
    check = " ".join((s.criterion.verify_command or s.criterion.done_criterion).split())
    return (f"[stage-floor] stage={s.index} kind={kind} len={len(check)} "
            f"sha256={hashlib.sha256(check.encode('utf-8')).hexdigest()[:12]}")


def test_essence_floor_survives_pointer_granularity(store, fixtures_dir, tmp_path, gate_on):
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp8")
    doc = load_plan(plan)
    for s in doc.stages:
        assert _floor_fingerprint(s) in receipt.rendering_text
    # an essence with the pointer lines but WITHOUT the floor lines is refused
    plan2 = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "mp8b", plan2)
    bare = _rendering(tmp_path, "No floor.", "mp8b.txt")
    d1 = cli.cmd_present_plan(
        ns(session="mp8b", kind="essence", emit_skeleton=False, rendering_file=bare),
        store=store,
    )
    assert d1.ok is False
    with_pointers = _rendering(
        tmp_path,
        "No floor.\n" + "\n".join(d1.data["pointer_lines"]) + "\n", "mp8b2.txt")
    d = cli.cmd_present_plan(
        ns(session="mp8b", kind="essence", emit_skeleton=False,
           rendering_file=with_pointers),
        store=store,
    )
    assert d.ok is False
    assert d.data["missing_floor_lines"] and not d.data["missing_pointer_lines"]
    assert store.load("mp8b").plan_presentations == []


_FLOOR_FINGERPRINT_RE = re.compile(
    r"^\[stage-floor\] stage=\d+ kind=(verify_command|done_criterion) "
    r"len=\d+ sha256=[0-9a-f]{12}$")

# The stage whose floor line must stay bounded: a verify_command far longer
# than the bound the fingerprint buys.
_LONG_VERIFY_COMMAND = (
    "python3 -m pytest -q -p no:cacheprovider scripts/tests/test_manifest_presentation.py "
    "scripts/tests/test_presentation_caps.py scripts/tests/test_plan_presentation.py "
    "scripts/tests/test_order_coverage_essence.py scripts/tests/test_opencode_e2e.py "
    "--verbose --tb=short --maxfail=1 --strict-markers --durations=20"
)

_VERIFY_COMMAND_FLOOR_PLAN = f"""
[meta]
weight_class = "small_change"
task_id = "floor-fingerprint-fixture"
goal = "Pin the fingerprint form of a verify_command-bearing floor line"
done_criterion = "fingerprint asserted"
criterion_type = "measurable"

[[stage]]
index = 1
title = "Long verify_command stage"
executor = "in_thread"
expected_result_image = "battery green"
criterion_type = "measurable"
done_criterion = "battery green"
verify_command = "{_LONG_VERIFY_COMMAND}"
depends_on = []

[[stage]]
index = 2
title = "Done-criterion-only stage"
executor = "in_thread"
expected_result_image = "pytest green"
criterion_type = "measurable"
done_criterion = "pytest green"
depends_on = [1]
"""


def test_floor_lines_are_fingerprints_not_quotations(store, fixtures_dir, tmp_path, gate_on):
    """The floor line names the stage's check by kind/len/digest, never by
    quotation: every line matches the fingerprint format, carries no raw
    command bytes and stays bounded no matter how long the check is — a
    verify_command far longer than the bound still renders one bounded line."""
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp10")
    doc = load_plan(plan)
    lines = [line for line in receipt.rendering_text.splitlines()
             if line.startswith("[stage-floor]")]
    assert len(lines) == len(doc.stages)
    for s, line in zip(doc.stages, lines):
        assert _FLOOR_FINGERPRINT_RE.match(line)
        assert line == _floor_fingerprint(s)
        check = s.criterion.verify_command or s.criterion.done_criterion
        assert " ".join(check.split()) not in line
        assert len(line) < 120

    # the kind=verify_command arm: a plan whose stage 1 declares a
    # verify_command (far longer than 120 chars) and whose stage 2 has only a
    # done criterion renders exactly one line per stage, both kinds present,
    # and the long command's fingerprint stays bounded with no raw bytes
    vplan = tmp_path / "floor_fingerprint_verify.toml"
    vplan.write_text(declare_venue(_VERIFY_COMMAND_FLOOR_PLAN.strip(), tmp_path),
                     encoding="utf-8")
    _to_plan_ready(store, "mp10b", str(vplan))
    d = _present(store, "mp10b",
                 _rendering(tmp_path, "Long verify_command essence.", "mp10b.txt"))
    assert d.ok is True
    receipt_v = _receipt(store, "mp10b")
    doc_v = load_plan(str(vplan))
    floor_v = [line for line in receipt_v.rendering_text.splitlines()
               if line.startswith("[stage-floor]")]
    assert len(floor_v) == len(doc_v.stages)
    for line in floor_v:
        assert _FLOOR_FINGERPRINT_RE.match(line)
    kinds = {_FLOOR_FINGERPRINT_RE.match(line).group(1) for line in floor_v}
    assert kinds == {"verify_command", "done_criterion"}
    long_stage = next(s for s in doc_v.stages if s.criterion.verify_command)
    collapsed = " ".join(long_stage.criterion.verify_command.split())
    assert len(collapsed) >= 120  # the bound is doing real work here
    long_line = next(line for line in floor_v
                     if line.startswith(f"[stage-floor] stage={long_stage.index} "))
    assert long_line == _floor_fingerprint(long_stage)
    assert collapsed not in long_line
    assert len(long_line) < 120


def test_legacy_full_text_floor_receipt_still_approves(fixtures_dir, tmp_path,
                                                        gate_on, monkeypatch):
    """R2 backwards direction: a receipt stamped while the floor lines still
    carried the check's full text (the pre-fingerprint engine) still approves
    byte-identically under the fingerprint engine — the approve path reads
    manifests and pointer lines, never floor lines."""
    # a home-rooted store (the confirm-delivery sidecar resolves through
    # CLAUDE_AGENT_HOME, not the store's own root)
    home = tmp_path / "agent-home"
    monkeypatch.setenv("CLAUDE_AGENT_HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    from agentctl.store import FileStateStore
    store = FileStateStore(home / "agentctl" / "state")

    def _old_full_text_floor_lines(doc):
        return [f"[stage-floor] stage={s.index} check="
                + " ".join((s.criterion.verify_command or s.criterion.done_criterion).split())
                for s in doc.stages]

    original = presentation_manifests.stage_floor_lines
    monkeypatch.setattr(presentation_manifests, "stage_floor_lines",
                        _old_full_text_floor_lines)
    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "mp13", plan)
    cli.cmd_order_raise(ns(session="mp13", id="O1", element="the order this plan answers"),
                        store=store)
    cli.cmd_order_dispose(ns(session="mp13", id="O1", as_="covered", stage=1, reason=""),
                          store=store)
    rendering = _rendering(tmp_path, "Summary of the plan.", "mp13.txt")
    d = _present(store, "mp13", rendering)
    assert d.ok is True
    receipt = _receipt(store, "mp13")
    assert "check=" in receipt.rendering_text  # the old shape really was stamped
    # restore through the same fixture (NOT monkeypatch.undo(), which would also
    # roll back the suite's autouse live-judge kill-switches): the live
    # generator is the fingerprint again
    monkeypatch.setattr(presentation_manifests, "stage_floor_lines", original)
    from agentctl import delivery
    d_cd = cli.cmd_confirm_delivery(
        ns(session="mp13", by="fedor", note="harness test: hook not installed",
           escape_reason=delivery.ESCAPE_HOOK_NOT_INSTALLED),
        store=store,
    )
    assert d_cd.ok is True, d_cd.detail
    d = cli.cmd_approve(ns(session="mp13", by="user"), store=store)
    assert d.ok is True, d.data.get("blockers")


def test_verbatim_opt_out_renders_old_blocks(store, fixtures_dir, tmp_path, gate_on):
    from agentctl.render import render_plan_grants as rpg

    plan = _declared_venue_plan(fixtures_dir, tmp_path)
    _to_plan_ready(store, "mp9", plan)
    doc = load_plan(plan)
    text = "Summary.\n\n" + rpg(doc, fmt="compact").strip() + "\n"
    rendering = _rendering(tmp_path, text, "mp9.txt")
    d = _present(store, "mp9", rendering, blocks="verbatim")
    assert d.ok is True
    receipt = _receipt(store, "mp9")
    assert receipt.manifests is None  # verbatim: no manifests bound
    assert receipt.remote_head is None
    # and nothing was written under the evidence root
    assert not list(_evidence_root().rglob("presentations"))
    # an essence without the inline grants block is still refused, verbatim
    _to_plan_ready(store, "mp9b", plan)
    d = cli.cmd_present_plan(
        ns(session="mp9b", kind="essence", emit_skeleton=False, blocks="verbatim",
           rendering_file=_rendering(tmp_path, "Summary only.", "mp9b.txt")),
        store=store,
    )
    assert d.ok is False
    assert "omits the grants block" in d.detail
    assert store.load("mp9b").plan_presentations == []


_GRANTS_PROCEDURE_PLAN = """
[meta]
weight_class = "small_change"
task_id = "grants-procedure-fixture"
goal = "Pair declared grants to procedure steps in the grants manifest"
done_criterion = "manifest structure asserted"
criterion_type = "measurable"

[[stage]]
index = 1
title = "Probe stage"
executor = "in_thread"
expected_result_image = "manifest pairs grants to steps"
criterion_type = "measurable"
done_criterion = "pytest green"
means = "cap-run"
method = "run the capped check"
procedure = "(1) run scripts/cap-run.sh over the suite (2) commit the result"
conditions = "EXECUTING node"
invariants = "none"
depends_on = []

[stage.grants]
allow = ["Bash(scripts/cap-run.sh:*)"]
"""


def test_manifest_structures_grants_with_procedure_steps(tmp_path):
    plan = tmp_path / "grants_procedure.toml"
    plan.write_text(_GRANTS_PROCEDURE_PLAN.lstrip(), encoding="utf-8")
    doc = load_plan(str(plan))
    text, head = render_grants_manifest(doc, "en", "a" * 64)
    assert "[stage 1] Probe stage" in text
    assert "procedure step 1: Bash(scripts/cap-run.sh:*)" in text
    assert "declared allow=[" not in text, "compact projection must not be duplicated"
    assert "remote_head=" in text


def test_manifest_closes_with_counts(store, fixtures_dir, tmp_path, gate_on):
    from agentctl import premise

    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp11")
    grants = next(m for m in receipt.manifests if m["kind"] == "grants")
    grants_text = Path(grants["path"]).read_text(encoding="utf-8")
    assert grants_text.rstrip("\n").splitlines()[-1].startswith("[manifest-close] ")
    assert f"stages={len(load_plan(plan).stages)}" in grants_text

    # the coverage manifest: block + why lines + closing counts
    doc = load_plan(plan)
    bag = {"order_elements": [{"id": "r1", "element": "do the thing",
                               "disposition": "covered", "stage": 1}]}
    block = premise.render_coverage_block(
        premise.order_elements_from_dicts(bag["order_elements"]), 1)
    coverage = presentation_manifests._coverage_manifest(block, doc, bag)
    assert coverage.rstrip("\n").splitlines()[-1] == \
        "[manifest-close] elements=1 covered=1 cut=0 accepted_risks=0"
    assert "- why: stage 1" in coverage

    # the generalizations and overrides manifests carry closing counts too
    gen = presentation_manifests._generalizations_manifest(
        "New generalizations (for approval):\n- none: nothing staged\n")
    assert gen.rstrip("\n").splitlines()[-1] == "[manifest-close] generalizations=0"
    from agentctl import grounding_gate
    ov = presentation_manifests._overrides_manifest(doc, grounding_gate, "en")
    assert ov.rstrip("\n").splitlines()[-1].startswith("[manifest-close] overrides=")
    assert "(source:" in ov or "- none:" in ov


def test_manifests_live_in_session_evidence_dir(store, fixtures_dir, tmp_path, gate_on):
    plan, rendering, receipt = _presented(store, fixtures_dir, tmp_path, "mp12")
    root = _evidence_root()
    for m in receipt.manifests:
        path = Path(m["path"])
        assert path.is_relative_to(root)
        assert "presentations" in path.parts
        assert ".claude-agent" not in path.parts and "plans" not in path.parts
