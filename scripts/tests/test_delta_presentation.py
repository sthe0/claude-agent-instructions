"""Delta presentation on substantive replan (planview redesign stage 4):
present-plan against a plan already approved in this order's boundary defaults
to a delta — changed stages surfaced through the pointer form's required lines,
the replan-delta line naming the superseded plan's digest and the unchanged-
stage count, and a grants-delta section INSIDE the grants manifest carrying the
grants-grown stages at pointer granularity. The first presentation of an
order's plan is never a delta, and the delta IS an essence-kind receipt so the
stage-3 approve-side containment gates it unchanged."""
from __future__ import annotations

import hashlib
from argparse import Namespace
from pathlib import Path

import pytest

from agentctl import cli, plugins_premise, presentation_manifests
from agentctl.plan import _structural_signature, load_plan, replan_changed_stages, replan_stage_delta
from agentctl.state import PLAN_PRESENTATION_KIND_ESSENCE, REPLAN_DELTA_LINE_FMT, SessionState
from conftest import declare_venue
from test_manifest_approve_gate import (
    _bag, _blockers, _cover, _receipt, _rendering, _to_plan_ready,
    armed_presentation, channel, delivery_home, home_store, ns,
)

PLAN_V1 = """\
[meta]
weight_class = "small_change"
task_id = "demo-delta"
goal = "Demonstrate the delta presentation"
done_criterion = "both stages PASSED"
criterion_type = "measurable"

[[stage]]
index = 1
title = "Scaffold module"
executor = "spawn:developer"
expected_result_image = "module file exists and imports cleanly"
criterion_type = "measurable"
done_criterion = "python -c 'import mod' exits 0"
depends_on = []
output_artifacts = ["mod.py"]

[[stage]]
index = 2
title = "Add tests"
executor = "spawn:developer"
expected_result_image = "pytest green for the new module"
criterion_type = "measurable"
done_criterion = "pytest tests/test_mod.py green"
depends_on = [1]
output_artifacts = ["tests/test_mod.py"]
"""

# The replan: stage 2 gains one output artifact. Its structural signature is
# byte-identical (output_artifacts are not a signature field) but the derived
# grant set grew (DR-O/DR-E) — the growth-only shape the changed-set must catch.
PLAN_V2 = PLAN_V1.replace('output_artifacts = ["tests/test_mod.py"]',
                          'output_artifacts = ["tests/test_mod.py", "out/newmod.py"]')

# A THIRD version, only ever written into the approved-snapshot file to move the
# live baseline after a delta presentation — never submitted.
PLAN_V3 = PLAN_V1.replace("python -c 'import mod' exits 0",
                          "python -c 'import mod' exits 0 (tightened)")


def _write_plan(tmp_path, text, name="demo-delta.toml") -> str:
    plans = tmp_path / "plans"
    plans.mkdir(exist_ok=True)
    p = plans / name
    p.write_text(declare_venue(text, tmp_path), encoding="utf-8")
    return str(p)


def _sha(text_or_bytes) -> str:
    data = text_or_bytes if isinstance(text_or_bytes, bytes) \
        else Path(text_or_bytes).read_bytes()
    return hashlib.sha256(data).hexdigest()


def _approved_baseline(store, sid, plan_path, tmp_path) -> str:
    """Simulate what approve leaves behind: the approved-plan snapshot file
    (holding plan v1's bytes) on state.plan_snapshot_path. submit-plan has
    already content-addressed v1 in the plan-version store, so a delta's old
    side resolves exactly as it does after a real approval."""
    snap = tmp_path / "approved-snapshot.toml"
    snap.write_bytes(Path(plan_path).read_bytes())
    state = store.load(sid)
    state.plan_snapshot_path = str(snap)
    state.plan_snapshot_hash = _sha(snap)
    store.save(state)
    return str(snap)


def _delta_ready(store, sid, tmp_path) -> tuple[str, str]:
    """Plan ready with the order covered, an approved v1 baseline recorded, and
    the plan file REPLANNED to v2 — the state present-plan sees on a substantive
    replan. Returns (plan_path, v1_digest)."""
    plan = _write_plan(tmp_path, PLAN_V1)
    _to_plan_ready(store, sid, plan)
    _cover(store, sid, id="O1", element="the order this plan answers")
    v1 = _sha(plan)
    _approved_baseline(store, sid, plan, tmp_path)
    Path(plan).write_text(declare_venue(PLAN_V2, tmp_path), encoding="utf-8")
    return plan, v1


def _present(store, sid, rendering, **extra):
    """Present an essence the way the coordinator does: a rendering missing the
    required lines is refused once with them handed back verbatim; pasting them
    in (pointer lines, floor lines, the replan-delta line when a delta is due)
    and re-running stamps."""
    d = None
    for _ in range(3):
        d = cli.cmd_present_plan(
            ns(session=sid, kind=PLAN_PRESENTATION_KIND_ESSENCE,
               rendering_file=rendering, emit_skeleton=False, **extra),
            store=store,
        )
        if d.ok:
            return d
        data = d.data or {}
        lines = (list(data.get("pointer_lines") or [])
                 + list(data.get("floor_lines") or [])
                 + ([data["delta_line"]] if data.get("delta_line") else []))
        if not lines:
            return d
        p = Path(rendering)
        p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n"
                     + "\n".join(lines) + "\n", encoding="utf-8")
    return d


# --- the delta on a replan against an approved baseline ------------------------


def test_replan_against_approved_plan_defaults_to_delta(store, tmp_path,
                                                          armed_presentation):
    plan, v1 = _delta_ready(store, "dp1", tmp_path)
    rendering = _rendering(tmp_path, "Summary of the replan.", "dp1.txt")
    d = _present(store, "dp1", rendering)
    assert d.ok is True, d.detail
    delta = d.data.get("replan_delta")
    assert delta == {"superseded": v1, "changed_stages": [2], "unchanged_count": 1,
                     "grants_expanded": [2], "grants_reduced": [], "removed_stages": []}
    receipt = _receipt(store, "dp1")
    assert receipt.superseded_sha256 == v1
    expected = presentation_manifests.stage_floor_lines(load_plan(plan))
    assert [line for line in receipt.rendering_text.splitlines()
            if line.startswith("[stage-floor]")] == expected[1:]
    register = next(m for m in receipt.manifests if m["kind"] == "stages")
    assert register["count"] == 2 and register["sha256"] == _sha(register["path"])
    text = Path(register["path"]).read_text()
    assert all(floor in text for floor in expected)
    assert "Scaffold module" in text and "python -c 'import mod' exits 0" in text
    assert "Scaffold module" not in receipt.rendering_text
    # the delta line the rendering had to carry names both machine facts
    assert REPLAN_DELTA_LINE_FMT.format(superseded=v1[:12], count=1) \
        in receipt.rendering_text


def test_first_presentation_is_never_delta(store, fixtures_dir, tmp_path,
                                            armed_presentation):
    plan = _write_plan(tmp_path, PLAN_V1)
    _to_plan_ready(store, "dp2", plan)
    _cover(store, "dp2", id="O1", element="the order this plan answers")
    rendering = _rendering(tmp_path, "Summary of the plan.", "dp2.txt")
    d = _present(store, "dp2", rendering)
    assert d.ok is True, d.detail
    assert "replan_delta" not in (d.data or {})
    assert _receipt(store, "dp2").superseded_sha256 is None


def _preview(store, sid, **kwargs):
    return cli.cmd_present_plan(ns(session=sid, kind="essence", emit_lines=True, **kwargs),
                                store=store)


def test_partial_plan_allows_only_a_text_receipt_with_presentation_off(store, tmp_path, monkeypatch):
    plan = tmp_path / "partial.toml"
    plan.write_text("index = 1\n")
    sid = "partial"
    store.save(SessionState(session_id=sid, task_id="demo", weight_class="SUBSTANTIVE",
                            plan_path=str(plan), plan_verified=True))
    args = ns(session=sid, kind="essence",
              rendering_file=_rendering(tmp_path, "Partial plan", "partial.txt"))
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "1")
    for result in (_preview(store, sid), cli.cmd_present_plan(args, store=store)):
        assert not result.ok and "cannot load plan" in result.detail
    assert not store.load(sid).plan_presentations
    monkeypatch.setenv("AGENTCTL_PLAN_PRESENTATION", "0")
    assert not _preview(store, sid).ok
    assert cli.cmd_present_plan(args, store=store).ok
    receipt, = store.load(sid).plan_presentations
    assert receipt.grants_sha256 is None and not receipt.manifests


def test_preview_reuses_delta_lines_without_a_receipt_or_delivery(home_store, tmp_path,
                                                                armed_presentation, channel):
    plan, _ = _delta_ready(home_store, "preview", tmp_path)
    state = home_store.path("preview")
    before = state.read_bytes()
    d = _preview(home_store, "preview")
    assert d.ok and d.action == "inspect", d
    data = d.data
    assert data["stage_count"] == 2 and data["plan_sha256"] == _sha(plan)
    assert data["replan_delta"]["changed_stages"] == [2]
    assert data["replan_delta"]["grants_expanded"] == [2]
    assert len(data["floor_lines"]) == 1
    assert state.read_bytes() == before and not (channel / "saved").exists()
    assert not _preview(home_store, "preview", rendering_file="unused").ok
    assert not _preview(home_store, "preview", blocks="verbatim").ok
    assert not _preview(home_store, "preview", emit_skeleton=True).ok
    lines = [*data["pointer_lines"], *data["floor_lines"], data["delta_line"]]
    rendering = _rendering(tmp_path, "Changed stage 2.\n" + "\n".join(lines), "preview.txt")
    result = cli.cmd_present_plan(ns(session="preview", kind="essence", rendering_file=rendering),
                                   store=home_store)
    assert result.ok and result.data["replan_delta"] == data["replan_delta"]
    assert len(home_store.load("preview").plan_presentations) == 1
    assert _blockers(home_store, "preview") == []
    entry = next(m for m in _receipt(home_store, "preview").manifests if m["kind"] == "stages")
    Path(entry["path"]).write_text("replaced")
    assert any("stages manifest" in b for b in _blockers(home_store, "preview"))
    assert not cli.cmd_approve(ns(session="preview", by="user"), store=home_store).ok


def test_delta_refuses_missing_changed_check_and_extraneous_old_floors(store, tmp_path,
                                                                     armed_presentation):
    plan, _ = _delta_ready(store, "missing", tmp_path)
    floors = presentation_manifests.stage_floor_lines(load_plan(plan))
    data = _preview(store, "missing").data
    required = [*data["pointer_lines"], data["delta_line"]]
    for extra in ([], floors, [floors[1], "[stage-floor] stage=1 check=legacy"],
                  [floors[1], "[replan-delta] superseded=stale unchanged=100"]):
        rendering = _rendering(tmp_path, "\n".join([*required, *extra]), "missing.txt")
        d = cli.cmd_present_plan(ns(session="missing", kind="essence", rendering_file=rendering),
                                 store=store)
        assert not d.ok and d.data["floor_lines"] == [floors[1]]
        assert d.data["replan_delta"]["unchanged_count"] == 1
    assert not store.load("missing").plan_presentations


def test_no_current_check_changed_when_only_a_stage_is_removed(store, tmp_path,
                                                               armed_presentation):
    plan, _ = _delta_ready(store, "removed", tmp_path)
    reduced = PLAN_V1.rsplit("[[stage]]", 1)[0].replace("both stages PASSED", "module ready")
    Path(plan).write_text(declare_venue(reduced, tmp_path))
    data = _preview(store, "removed").data
    assert data["floor_lines"] == []
    assert data["replan_delta"]["changed_stages"] == []
    assert data["replan_delta"]["removed_stages"] == [2]
    assert "unchanged=1 removed_stages=2" in data["delta_line"]
    assert _present(store, "removed", _rendering(tmp_path, "Stage 2 removed.", "removed.txt")).ok


def test_display_delta_includes_check_edits_without_grant_growth_and_grant_cuts(tmp_path):
    base = load_plan(_write_plan(tmp_path, PLAN_V2, "base.toml"))
    modified = load_plan(_write_plan(tmp_path, PLAN_V1, "modified.toml"))
    modified.stages[0].title += " updated"
    delta = replan_stage_delta(base, modified)
    assert delta["changed_stages"] == [1, 2]
    assert delta["grants_reduced"] == [2] and not delta["grants_expanded"]
    old = load_plan(_write_plan(tmp_path, PLAN_V1, "oldcheck.toml"))
    new = load_plan(_write_plan(tmp_path, PLAN_V1, "newcheck.toml"))
    old.stages[0].criterion.verify_command = "python3 -m pytest -q"
    new.stages[0].criterion.verify_command = None
    assert replan_changed_stages(old, new) == ({1}, set())


def test_large_replan_shows_one_floor_and_keeps_all_checks_in_the_register(tmp_path):
    import copy
    old = load_plan(_write_plan(tmp_path, PLAN_V1))
    template = old.stages[0]
    old.stages[:] = [copy.deepcopy(template) for _ in range(44)]
    for i, stage in enumerate(old.stages, 1):
        stage.index = i if i < 30 else i + 1
        stage.criterion.verify_command = "echo " + ("data " * 400)
    new = copy.deepcopy(old)
    new.stages[18].criterion.verify_command = "echo changed"
    delta = {"superseded": "a" * 64, **replan_stage_delta(old, new)}
    floors, entry, line = presentation_manifests.presentation_floor(new, delta)
    assert len(floors) == 1 and floors[0].startswith("[stage-floor] stage=19 ")
    assert len(floors[0]) < 120 and "unchanged=43" in line
    assert entry["count"] == 44 and entry["text"].count("[stage-floor]") == 44
    assert "echo changed" in entry["text"] and "stage=45 " in entry["text"]
    assert "data " not in str(floors) and "data " not in line


def test_changed_set_includes_grants_grown_stage(tmp_path):
    old_doc = load_plan(_write_plan(tmp_path, PLAN_V1, "old.toml"))
    new_doc = load_plan(_write_plan(tmp_path, PLAN_V2, "new.toml"))
    # the growth-only shape, pinned: stage 2's structural signature is identical
    assert (_structural_signature(old_doc)["stages"][2]
            == _structural_signature(new_doc)["stages"][2])
    changed, grown = replan_changed_stages(old_doc, new_doc)
    assert changed == {2}
    assert grown == {2}  # never folded into 'unchanged' despite the equal signature


def test_grants_grown_stage_at_pointer_granularity(store, tmp_path,
                                                    armed_presentation):
    plan, v1 = _delta_ready(store, "dp4", tmp_path)
    rendering = _rendering(tmp_path, "Summary of the replan.", "dp4.txt")
    d = _present(store, "dp4", rendering)
    assert d.ok is True, d.detail
    grants = next(m for m in _receipt(store, "dp4").manifests
                  if m["kind"] == "grants")
    text = Path(grants["path"]).read_text(encoding="utf-8")
    assert f"superseded={v1[:12]}" in text          # header names the baseline
    assert "[grants-delta]" in text                  # the section is INSIDE the manifest
    assert "stage 2" in text                        # the grown stage is named
    assert "Bash(python3 out/newmod.py:*)" in text  # at added-rule granularity


def test_delta_names_superseded_digest_and_unchanged_count(store, tmp_path,
                                                           armed_presentation):
    plan, v1 = _delta_ready(store, "dp5", tmp_path)
    rendering = _rendering(tmp_path, "Summary of the replan.", "dp5.txt")
    # paste pointer and floor lines but NOT the delta line: the refusal must
    # name exactly the missing delta line with both of its machine facts
    first = cli.cmd_present_plan(
        ns(session="dp5", kind=PLAN_PRESENTATION_KIND_ESSENCE,
           rendering_file=rendering, emit_skeleton=False), store=store)
    assert first.ok is False
    data = first.data or {}
    p = Path(rendering)
    p.write_text(p.read_text(encoding="utf-8").rstrip("\n") + "\n"
                 + "\n".join(list(data.get("pointer_lines") or [])
                             + list(data.get("floor_lines") or [])) + "\n",
                 encoding="utf-8")
    second = cli.cmd_present_plan(
        ns(session="dp5", kind=PLAN_PRESENTATION_KIND_ESSENCE,
           rendering_file=rendering, emit_skeleton=False), store=store)
    assert second.ok is False
    assert "replan-delta" in second.detail
    delta_line = (second.data or {}).get("delta_line")
    assert delta_line == REPLAN_DELTA_LINE_FMT.format(superseded=v1[:12], count=1) + " grants_expanded=2"
    assert "superseded=%s" % v1[:12] in delta_line
    assert "unchanged=1" in delta_line
    d = _present(store, "dp5", rendering)
    assert d.ok is True, d.detail


def test_delta_receipt_is_essence_kind_and_gates_approve(home_store, tmp_path,
                                                           armed_presentation,
                                                           channel):
    plan, v1 = _delta_ready(home_store, "dp6", tmp_path)
    rendering = _rendering(tmp_path, "Summary of the replan.", "dp6.txt")
    d = _present(home_store, "dp6", rendering)
    assert d.ok is True, d.detail
    receipt = _receipt(home_store, "dp6")
    assert receipt.kind == PLAN_PRESENTATION_KIND_ESSENCE
    assert receipt.manifests and receipt.superseded_sha256 == v1

    # the live baseline moves after the presentation (a later approval cycle
    # re-snapshots): a re-present must reproduce the SAME grants-delta bytes
    # from the receipt's recorded superseded digest — never a present-turn
    # read of the moved snapshot — or bind_manifests refuses the drift
    snap = home_store.load("dp6").plan_snapshot_path
    Path(snap).write_text(declare_venue(PLAN_V3, tmp_path), encoding="utf-8")
    rendering2 = _rendering(tmp_path, "Re-presented essence.", "dp6-2.txt")
    d2 = _present(home_store, "dp6", rendering2)
    assert d2.ok is True, d2.detail

    # and the delta receipt gates the REAL approve-side containment: the
    # premise plugin re-hashes the grants-delta manifest on disk and the
    # coverage manifest regenerates from the live bag, all against an
    # essence-kind receipt, including the complete stage register
    assert _blockers(home_store, "dp6") == []
    d3 = cli.cmd_approve(ns(session="dp6", by="user"), store=home_store)
    assert d3.ok is True, d3.detail
